from __future__ import annotations

import os
import sqlite3
from typing import Any

import resend
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from market_agent.core import (
    AUTO_REPLY_LOCAL_PARTS as _AUTO_REPLY_LOCAL_PARTS,
    AUTO_REPLY_PRECEDENCE_VALUES as _AUTO_REPLY_PRECEDENCE_VALUES,
    MAX_WEBHOOK_BODY_BYTES,
    extract_email_address,
    is_auto_reply_headers,
    normalize_headers as _normalize_headers,
)
from market_agent.db import (
    init_db,
    is_email_processed,
    record_webhook_event,
    resolve_user_for_inbound,
)
from market_agent.dispatcher import MultiUserDispatcher
from market_agent.schemas import ResendWebhookData, ResendWebhookEvent


class _PayloadTooLargeError(Exception):
    pass


async def _read_bounded_body(request: Request, max_bytes: int = MAX_WEBHOOK_BODY_BYTES) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length.strip())
        except ValueError:
            declared = -1
        if declared > max_bytes:
            raise _PayloadTooLargeError("Declared Content-Length exceeds maximum allowed size.")

    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            raise _PayloadTooLargeError("Request body exceeds maximum allowed size.")
        buf.extend(chunk)
    return bytes(buf)


async def _read_and_decode_payload(request: Request) -> str | JSONResponse:
    try:
        raw_bytes = await _read_bounded_body(request, MAX_WEBHOOK_BODY_BYTES)
    except _PayloadTooLargeError:
        return JSONResponse(
            {"error": f"Webhook payload exceeds maximum size of {MAX_WEBHOOK_BODY_BYTES} bytes."},
            status_code=413,
        )
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return JSONResponse({"error": "Webhook payload must be valid UTF-8."}, status_code=400)


def _extract_svix_headers(request: Request) -> tuple[str, str, str] | None:
    svix_id = (request.headers.get("svix-id") or "").strip()
    svix_timestamp = (request.headers.get("svix-timestamp") or "").strip()
    svix_signature = (request.headers.get("svix-signature") or "").strip()
    if not svix_id or not svix_timestamp or not svix_signature:
        return None
    return svix_id, svix_timestamp, svix_signature


def _verify_and_parse_event(
    request: Request,
    raw_payload: str,
    secret: str,
) -> tuple[str, dict[str, Any], ResendWebhookEvent] | JSONResponse:
    svix = _extract_svix_headers(request)
    if svix is None:
        return JSONResponse(
            {"error": "Missing required Svix headers (svix-id, svix-timestamp, svix-signature)."},
            status_code=400,
        )
    svix_id, svix_timestamp, svix_signature = svix
    try:
        event = resend.Webhooks.verify(
            {
                "payload": raw_payload,
                "headers": {"id": svix_id, "timestamp": svix_timestamp, "signature": svix_signature},
                "webhook_secret": secret,
            }
        )
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid webhook signature: {exc}"}, status_code=400)
    if not isinstance(event, dict):
        return JSONResponse({"error": "Invalid webhook payload: expected JSON object."}, status_code=400)
    try:
        parsed_event = ResendWebhookEvent.model_validate(event)
    except ValidationError as exc:
        return JSONResponse(
            {"error": f"Invalid webhook payload schema: {exc.errors(include_url=False)}"},
            status_code=400,
        )
    return svix_id, event, parsed_event


def _dedup_and_filter_event(svix_id: str, parsed_event: ResendWebhookEvent) -> JSONResponse | None:
    event_type = parsed_event.type
    try:
        is_new_event = record_webhook_event(svix_id, event_type)
    except ValueError as exc:
        return JSONResponse({"error": f"Invalid svix-id: {exc}"}, status_code=400)
    except sqlite3.Error:
        return JSONResponse({"error": "Database error recording webhook event."}, status_code=500)
    if not is_new_event:
        return JSONResponse({"status": "duplicate", "svix_id": svix_id}, status_code=200)
    if event_type != "email.received":
        return JSONResponse({"status": "ignored", "type": event_type}, status_code=200)
    return None


def _dispatch_inbound_email(
    dispatcher: MultiUserDispatcher,
    email_id: str,
    from_address: str,
    to_addresses: list[str],
) -> JSONResponse:
    try:
        user_id = resolve_user_for_inbound(to_addresses=to_addresses, from_address=from_address)
    except sqlite3.Error:
        return JSONResponse({"error": "Database error resolving inbound recipient."}, status_code=500)
    if not user_id:
        return JSONResponse({"status": "unmatched_user", "email_id": email_id, "to": to_addresses}, status_code=200)
    try:
        already_done = is_email_processed(email_id, user_id=user_id)
    except sqlite3.Error:
        return JSONResponse({"error": "Database error checking processed email state."}, status_code=500)
    if already_done:
        return JSONResponse({"status": "already_processed", "user_id": user_id, "email_id": email_id}, status_code=200)
    dispatched_now = dispatcher.dispatch_user(
        user_id,
        reason="webhook:email.received",
        email_ids=[email_id],
        skip_inbox_poll=True,
    )
    status = "dispatched" if dispatched_now else "queued"
    return JSONResponse({"status": status, "user_id": user_id, "email_id": email_id}, status_code=200)


def _handle_email_received(
    event: dict[str, Any],
    parsed_event: ResendWebhookEvent,
    dispatcher: MultiUserDispatcher,
) -> JSONResponse:
    email_id = parsed_event.data.email_id.strip()
    if not email_id:
        return JSONResponse({"error": "Missing data.email_id in email.received event."}, status_code=400)
    raw_data = event.get("data")
    event_headers = parsed_event.data.headers
    if event_headers is None and isinstance(raw_data, dict):
        event_headers = raw_data.get("headers")
    from_address = str(parsed_event.data.from_ or "")
    if is_auto_reply_headers(event_headers, sender=from_address):
        return JSONResponse({"status": "ignored", "reason": "auto_reply", "email_id": email_id}, status_code=200)
    return _dispatch_inbound_email(dispatcher, email_id, from_address, list(parsed_event.data.all_to_addresses()))


async def _handle_resend_webhook(
    request: Request,
    dispatcher: MultiUserDispatcher,
    webhook_secret: str | None,
) -> JSONResponse:
    secret = (webhook_secret or os.getenv("RESEND_WEBHOOK_SECRET", "")).strip()
    if not secret:
        return JSONResponse({"error": "RESEND_WEBHOOK_SECRET is not configured on the server."}, status_code=503)
    raw_payload = await _read_and_decode_payload(request)
    if isinstance(raw_payload, JSONResponse):
        return raw_payload
    verified = _verify_and_parse_event(request, raw_payload, secret)
    if isinstance(verified, JSONResponse):
        return verified
    svix_id, event, parsed_event = verified
    short_circuit = _dedup_and_filter_event(svix_id, parsed_event)
    if short_circuit is not None:
        return short_circuit
    return _handle_email_received(event, parsed_event, dispatcher)


def create_webhook_app(
    dispatcher: MultiUserDispatcher,
    *,
    webhook_secret: str | None = None,
) -> Starlette:
    init_db()

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "in_flight_count": len(dispatcher.in_flight_users())})

    async def resend_webhook(request: Request) -> JSONResponse:
        return await _handle_resend_webhook(request, dispatcher, webhook_secret)

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/webhooks/resend", resend_webhook, methods=["POST"]),
        ]
    )


__all__ = [
    "MAX_WEBHOOK_BODY_BYTES",
    "ResendWebhookData",
    "ResendWebhookEvent",
    "_AUTO_REPLY_LOCAL_PARTS",
    "_AUTO_REPLY_PRECEDENCE_VALUES",
    "_PayloadTooLargeError",
    "_normalize_headers",
    "_read_bounded_body",
    "create_webhook_app",
    "extract_email_address",
    "is_auto_reply_headers",
]

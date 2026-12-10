from __future__ import annotations

import os
import time
from typing import Any

import resend
from resend.exceptions import ResendError

from market_agent.config_store import get_profile_path
from market_agent.core.mail_headers import build_reply_headers, extract_email_address
from market_agent.db import (
    DEFAULT_USER_ID,
    OUTBOUND_DAILY_LIMIT,
    check_and_record_rate_limit,
)
from market_agent.email_renderer import sanitize_subject
from market_agent.tools.context import (
    _HEADER_CTRL_RE,
    _RATE_LIMIT_DAY_SECONDS,
    _ensure_resend_api_key,
    _sanitize_error,
    resolve_tool_attr,
)
from market_agent.tools.threading_utils import (
    _record_thread_message,
    _sanitize_header_id,
    _strip_reply_prefix,
)


def _try_fetch_sent_message_id(resend_mod: Any, email_id: str) -> str:
    try:
        info = resend_mod.Emails.get(email_id)
    except ResendError:
        return ""
    if not isinstance(info, dict):
        return ""
    return _sanitize_header_id(info.get("message_id") or "")


def _fetch_sent_message_id(email_id: str, retries: int = 3, delay_seconds: float = 0.8) -> str:
    if not email_id:
        return ""
    resend_mod = resolve_tool_attr("resend", resend)
    time_mod = resolve_tool_attr("time", time)
    for attempt in range(retries):
        msg_id = _try_fetch_sent_message_id(resend_mod, email_id)
        if msg_id:
            return msg_id
        if attempt < retries - 1:
            time_mod.sleep(delay_seconds)
    return ""


def _resolve_recipient_and_thread(
    uid: str,
    profile: dict[str, Any],
    subject_candidate: str,
    *,
    use_thread: bool,
) -> tuple[str, str, str, dict[str, str]]:
    fallback_to = os.getenv("EMAIL_TO", "").strip() if uid == DEFAULT_USER_ID else ""
    fallback_reply_to = os.getenv("EMAIL_REPLY_TO", "").strip() if uid == DEFAULT_USER_ID else ""
    recipient = extract_email_address(
        (profile.get("user", {}).get("email") or "").strip() or fallback_to
    )
    resolved_reply_to = extract_email_address(
        (profile.get("inbox", {}).get("reply_to") or "").strip() or fallback_reply_to
    )
    if use_thread:
        resolved_subject, thread_headers = build_reply_headers(
            (profile.get("inbox") or {}).get("thread"),
            fallback_subject=subject_candidate,
        )
    else:
        resolved_subject = sanitize_subject(subject_candidate)
        thread_headers = {}
    return recipient, resolved_reply_to, resolved_subject, thread_headers


def _write_email_preview(uid: str, html_body: str) -> None:
    profile_path_fn = resolve_tool_attr("get_profile_path", get_profile_path)
    preview_path = profile_path_fn().parent / "previews" / uid / "last-email.html"
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    preview_path.write_text(html_body, encoding="utf-8")


def _build_resend_payload(
    *,
    sender: str,
    recipient: str,
    resolved_reply_to: str,
    resolved_subject: str,
    html_body: str,
    plain_text: str,
    thread_headers: dict[str, str],
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "from": sender,
        "to": [recipient],
        "subject": resolved_subject,
        "html": html_body,
    }
    if plain_text:
        payload["text"] = plain_text
    if resolved_reply_to:
        payload["reply_to"] = [resolved_reply_to]
    if thread_headers:
        payload["headers"] = thread_headers
    return payload


def _clean_idempotency_key(idempotency_key: str | None) -> str | None:
    if isinstance(idempotency_key, str) and idempotency_key.strip():
        return _HEADER_CTRL_RE.sub("", idempotency_key.strip())[:256]
    return None


def _preview_saved_response(
    *,
    effective_dry_run: bool,
    sender: str,
    recipient: str,
    resolved_reply_to: str,
    resolved_subject: str,
    thread_headers: dict[str, str],
) -> dict[str, Any]:
    return {
        "status": "preview_saved",
        "reason": "dry_run requested" if effective_dry_run else "RESEND_API_KEY not set",
        "subject": resolved_subject,
        "from": sender,
        "to": recipient,
        "reply_to": resolved_reply_to or None,
        "headers": thread_headers or None,
    }


def _send_via_resend(
    payload: dict[str, Any],
    *,
    clean_idem: str | None,
    uid: str,
    resolved_subject: str,
    use_thread: bool,
    sender: str,
    recipient: str,
    resolved_reply_to: str,
    thread_headers: dict[str, str],
) -> dict[str, Any]:
    resend_mod = resolve_tool_attr("resend", resend)
    fetch_mid_fn = resolve_tool_attr("_fetch_sent_message_id", _fetch_sent_message_id)
    record_thread_fn = resolve_tool_attr("_record_thread_message", _record_thread_message)
    try:
        if clean_idem:
            response = resend_mod.Emails.send(payload, options={"idempotency_key": clean_idem})
        else:
            response = resend_mod.Emails.send(payload)
        email_id = response.get("id") if isinstance(response, dict) else str(response)
        sent_message_id = ""
        if use_thread:
            sent_message_id = fetch_mid_fn(email_id)
            record_thread_fn(
                message_id=sent_message_id,
                subject=_strip_reply_prefix(resolved_subject),
                user_id=uid,
            )
        return {
            "status": "sent",
            "email_id": email_id,
            "message_id": sent_message_id or None,
            "from": sender,
            "to": recipient,
            "reply_to": resolved_reply_to or None,
            "subject": resolved_subject,
            "threaded": bool(thread_headers),
        }
    except ResendError as exc:
        return {"status": "error", "error": _sanitize_error(exc)}


def _dispatch_validated_email(
    *,
    uid: str,
    recipient: str,
    resolved_reply_to: str,
    resolved_subject: str,
    html_body: str,
    plain_text: str,
    thread_headers: dict[str, str],
    idempotency_key: str | None,
    use_thread: bool,
    effective_dry_run: bool,
    count_rate_limit: bool,
) -> dict[str, Any]:
    sender = os.getenv("EMAIL_FROM", "onboarding@resend.dev").strip()
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    preview_fn = resolve_tool_attr("_write_email_preview", _write_email_preview)
    if effective_dry_run or not api_key:
        preview_fn(uid, html_body)
        return _preview_saved_response(
            effective_dry_run=effective_dry_run, sender=sender, recipient=recipient,
            resolved_reply_to=resolved_reply_to, resolved_subject=resolved_subject,
            thread_headers=thread_headers,
        )
    rate_fn = resolve_tool_attr("check_and_record_rate_limit", check_and_record_rate_limit)
    if count_rate_limit and not rate_fn(uid, "outbound_email", OUTBOUND_DAILY_LIMIT, _RATE_LIMIT_DAY_SECONDS):
        return {
            "status": "rate_limited",
            "error": f"Daily outbound email limit ({OUTBOUND_DAILY_LIMIT}/day) exceeded.",
        }
    preview_fn(uid, html_body)
    resolve_tool_attr("_ensure_resend_api_key", _ensure_resend_api_key)(api_key)
    payload = _build_resend_payload(
        sender=sender, recipient=recipient, resolved_reply_to=resolved_reply_to,
        resolved_subject=resolved_subject, html_body=html_body,
        plain_text=plain_text, thread_headers=thread_headers,
    )
    return _send_via_resend(
        payload, clean_idem=_clean_idempotency_key(idempotency_key), uid=uid,
        resolved_subject=resolved_subject, use_thread=use_thread, sender=sender,
        recipient=recipient, resolved_reply_to=resolved_reply_to, thread_headers=thread_headers,
    )

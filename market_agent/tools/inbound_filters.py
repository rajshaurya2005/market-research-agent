from __future__ import annotations

import os
from typing import Any

import resend
from resend.exceptions import ResendError

from market_agent.core.mail_headers import (
    extract_email_address,
    has_failed_email_auth,
    is_auto_reply_headers,
    normalize_headers,
)
from market_agent.db import DEFAULT_USER_ID, mark_email_status
from market_agent.jev_guard import INBOUND_BODY_MAX_CHARS
from market_agent.tools.context import _sanitize_error, resolve_tool_attr
from market_agent.tools.threading_utils import _sanitize_header_id


def _combine_recipients(item: dict[str, Any]) -> list[str]:
    addresses: list[str] = []
    for key in ("to", "received_for"):
        raw = item.get(key)
        if isinstance(raw, str) and raw.strip():
            addresses.append(raw.strip())
        elif isinstance(raw, (list, tuple)):
            addresses.extend(
                entry.strip() for entry in raw if isinstance(entry, str) and entry.strip()
            )
    return addresses


def _belongs_to_user(
    *,
    to_list: list[str],
    from_raw: str,
    user_email: str,
    user_reply_to: str,
    user_id: str,
) -> bool:
    norm_to = {
        addr
        for raw in (to_list or [])
        if isinstance(raw, str) and (addr := extract_email_address(raw))
    }
    norm_from = extract_email_address(from_raw)
    norm_user_email = extract_email_address(user_email)
    norm_reply_to = extract_email_address(user_reply_to)
    if not norm_user_email or not norm_reply_to:
        return False
    return (norm_reply_to in norm_to) and (norm_from == norm_user_email)


def _normalize_headers_map(
    headers: dict[str, Any] | list[dict[str, Any]] | None,
) -> dict[str, list[str]]:
    return normalize_headers(headers)


def _has_failed_email_auth(full: dict[str, Any]) -> bool:
    return has_failed_email_auth(full)


def _is_auto_reply(
    headers: dict[str, Any] | list[dict[str, Any]] | None,
    sender: str = "",
) -> bool:
    return is_auto_reply_headers(headers, sender=sender)


def _normalize_inbox_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        return 20
    try:
        return max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        return 20


def _resolve_user_inbox_addresses(uid: str, profile: dict[str, Any]) -> tuple[str, str]:
    user_email = (profile.get("user", {}).get("email") or "").strip()
    user_reply_to = (profile.get("inbox", {}).get("reply_to") or "").strip()
    if uid == DEFAULT_USER_ID:
        user_email = user_email or os.getenv("EMAIL_TO", "").strip()
        user_reply_to = user_reply_to or os.getenv("EMAIL_REPLY_TO", "").strip()
    return user_email, user_reply_to


def _extract_explicit_ids(email_ids: Any) -> tuple[list[str], str | None]:
    if not isinstance(email_ids, (list, tuple)):
        return [], "email_ids must be a list of email ID strings."
    deduped = list(
        dict.fromkeys(eid.strip() for eid in email_ids if isinstance(eid, str) and eid.strip())
    )
    return deduped, None


def _item_matches_inbox(
    item: Any,
    *,
    include_processed: bool,
    processed_ids: set[str],
    user_email: str,
    user_reply_to: str,
    uid: str,
) -> str:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return ""
    eid = item["id"].strip()
    if not eid or (not include_processed and eid in processed_ids):
        return ""
    belongs_fn = resolve_tool_attr("_belongs_to_user", _belongs_to_user)
    matched = belongs_fn(
        to_list=_combine_recipients(item),
        from_raw=item.get("from") or "",
        user_email=user_email,
        user_reply_to=user_reply_to,
        user_id=uid,
    )
    return eid if matched else ""


def _collect_candidate_ids(
    email_ids: list[str] | None,
    *,
    safe_limit: int,
    include_processed: bool,
    processed_ids: set[str],
    user_email: str,
    user_reply_to: str,
    uid: str,
) -> tuple[list[str], str | None]:
    if email_ids is not None:
        return _extract_explicit_ids(email_ids)
    resend_mod = resolve_tool_attr("resend", resend)
    try:
        listing = resend_mod.Emails.Receiving.list(params={"limit": safe_limit})
    except ResendError as exc:
        return [], _sanitize_error(exc)
    raw_items = listing.get("data", []) if isinstance(listing, dict) else []
    candidate_ids: list[str] = []
    for item in raw_items:
        eid = _item_matches_inbox(
            item,
            include_processed=include_processed,
            processed_ids=processed_ids,
            user_email=user_email,
            user_reply_to=user_reply_to,
            uid=uid,
        )
        if eid:
            candidate_ids.append(eid)
    return candidate_ids, None


def _build_inbound_record(
    email_id: str,
    full: dict[str, Any],
    *,
    recipients: list[str],
    sender_raw: str,
    already_done: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    body_text = (full.get("text") or "").strip()[:INBOUND_BODY_MAX_CHARS]
    body_html = (full.get("html") or "").strip()[:INBOUND_BODY_MAX_CHARS]
    body = (body_text if body_text else body_html)[:INBOUND_BODY_MAX_CHARS]
    public_msg: dict[str, Any] = {
        "id": email_id,
        "message_id": _sanitize_header_id(full.get("message_id") or ""),
        "from": sender_raw,
        "to": recipients,
        "subject": str(full.get("subject") or ""),
        "created_at": str(full.get("created_at") or ""),
        "body": body,
        "already_processed": already_done,
    }
    screen_payload: dict[str, Any] = {
        "from": sender_raw,
        "subject": public_msg["subject"],
        "body": body,
        "body_text": body_text,
        "body_html": body_html,
    }
    return public_msg, screen_payload


def _filtered_out_by_headers(
    email_id: str,
    full: dict[str, Any],
    *,
    uid: str,
    sender_raw: str,
    quarantined_ids: list[str],
    auto_reply_ids: list[str],
) -> bool:
    mark_fn = resolve_tool_attr("mark_email_status", mark_email_status)
    if resolve_tool_attr("_has_failed_email_auth", _has_failed_email_auth)(full):
        mark_fn(uid, email_id, status="quarantined")
        quarantined_ids.append(email_id)
        return True
    if resolve_tool_attr("_is_auto_reply", _is_auto_reply)(full.get("headers"), sender=sender_raw):
        mark_fn(uid, email_id, status="processed")
        auto_reply_ids.append(email_id)
        return True
    return False


def _fetch_single_inbound_email(
    email_id: str,
    *,
    uid: str,
    user_email: str,
    user_reply_to: str,
    processed_ids: set[str],
    quarantined_ids: list[str],
    auto_reply_ids: list[str],
    errors: list[str],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    resend_mod = resolve_tool_attr("resend", resend)
    try:
        full = resend_mod.Emails.Receiving.get(email_id=email_id)
    except ResendError as exc:
        errors.append(_sanitize_error(f"{email_id}: {exc}"))
        return None
    if not isinstance(full, dict):
        return None
    recipients = _combine_recipients(full)
    sender_raw = full.get("from") or ""
    if not resolve_tool_attr("_belongs_to_user", _belongs_to_user)(
        to_list=recipients,
        from_raw=sender_raw,
        user_email=user_email,
        user_reply_to=user_reply_to,
        user_id=uid,
    ):
        return None
    already_done = email_id in processed_ids
    if not already_done and _filtered_out_by_headers(
        email_id,
        full,
        uid=uid,
        sender_raw=sender_raw,
        quarantined_ids=quarantined_ids,
        auto_reply_ids=auto_reply_ids,
    ):
        return None
    return _build_inbound_record(
        email_id, full, recipients=recipients, sender_raw=sender_raw, already_done=already_done
    )

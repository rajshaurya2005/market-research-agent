from __future__ import annotations

from email.utils import getaddresses, parseaddr
import os
import re
from typing import Any, Iterable

from market_agent.core.constants import (
    AUTO_REPLY_LOCAL_PARTS,
    AUTO_REPLY_PRECEDENCE_VALUES,
    EMAIL_AUTH_FAIL_VALUES,
    MAX_SUBJECT_LENGTH,
    MAX_THREAD_REFERENCES,
)

_LINE_BREAK_RE = re.compile(r"[\r\n\t\u0085\u2028\u2029]+")
_ASCII_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")
_HEADER_CTRL_RE = re.compile(r"[\r\n\x00-\x1f\x7f]+")
_REPLY_PREFIX_RE = re.compile(r"^(?:\s*(?:re|fwd?)\s*:\s*)+", re.IGNORECASE)
_AUTH_RESULTS_FAIL_RE = re.compile(r"\b(?:spf|dkim|dmarc)\s*=\s*(?:fail|softfail)\b", re.IGNORECASE)
_RECEIVED_SPF_FAIL_RE = re.compile(r"^\s*(?:fail|softfail)\b", re.IGNORECASE)


def _has_ctrl(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _has_space_or_ctrl(text: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _is_valid_bare_email(addr: str) -> bool:
    if not addr or _has_space_or_ctrl(addr) or addr.count("@") != 1:
        return False
    local, domain = addr.split("@", 1)
    return bool(local and domain)


def extract_email_address(raw: str) -> str:
    text = (raw or "").strip()
    if not text or _has_ctrl(text):
        return ""
    pairs = getaddresses([text])
    if len(pairs) != 1:
        return ""
    _, parsed_addr = parseaddr(text)
    addr = (parsed_addr or "").strip().lower()
    if addr != (pairs[0][1] or "").strip().lower():
        return ""
    return addr if _is_valid_bare_email(addr) else ""


def sanitize_subject(subject: str | None) -> str:
    if subject is None:
        return ""
    text = subject if isinstance(subject, str) else str(subject)
    text = _LINE_BREAK_RE.sub(" ", text)
    text = _ASCII_CTRL_RE.sub("", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > MAX_SUBJECT_LENGTH:
        text = text[:MAX_SUBJECT_LENGTH].rstrip()
    return text


def strip_reply_prefix(subject: str) -> str:
    return _REPLY_PREFIX_RE.sub("", sanitize_subject(subject)).strip()


def sanitize_header_id(value: str) -> str:
    return _HEADER_CTRL_RE.sub("", (value or "").strip()).strip()


def normalize_references(
    root_id: str,
    refs: list[str],
    *,
    max_references: int = MAX_THREAD_REFERENCES,
) -> list[str]:
    clean_root = sanitize_header_id(root_id)
    deduped: list[str] = []
    for mid in refs:
        clean = sanitize_header_id(mid)
        if clean and clean not in deduped:
            deduped.append(clean)
    if clean_root and clean_root not in deduped:
        deduped.insert(0, clean_root)
    if len(deduped) > max_references:
        head = [deduped[0]]
        tail = [m for m in deduped[-(max_references - 1) :] if m != deduped[0]]
        deduped = head + tail
    return deduped


def build_reply_headers(
    thread: dict[str, Any] | None,
    *,
    fallback_subject: str = "",
) -> tuple[str, dict[str, str]]:
    resolved_subject = sanitize_subject(fallback_subject)
    thread_data = thread if isinstance(thread, dict) else {}
    thread_subject = strip_reply_prefix(str(thread_data.get("subject") or ""))
    if thread_subject:
        resolved_subject = sanitize_subject(f"Re: {thread_subject}")

    last_mid = sanitize_header_id(str(thread_data.get("last_message_id") or ""))
    root_mid = sanitize_header_id(str(thread_data.get("root_message_id") or ""))
    refs = normalize_references(root_mid, list(thread_data.get("references") or []))

    headers: dict[str, str] = {}
    if last_mid:
        headers["In-Reply-To"] = last_mid
        if last_mid not in refs:
            refs.append(last_mid)
        headers["References"] = " ".join(refs)
    return resolved_subject, headers


def _append_header_values(
    normalized: dict[str, list[str]],
    raw_name: Any,
    raw_val: Any,
) -> None:
    if not isinstance(raw_name, str) or raw_val is None:
        return
    key = raw_name.strip().lower()
    if not key:
        return
    values = raw_val if isinstance(raw_val, (list, tuple)) else [raw_val]
    bucket = normalized.setdefault(key, [])
    for item in values:
        if item is not None:
            bucket.append(item.strip() if isinstance(item, str) else str(item).strip())


def normalize_headers(
    headers: dict[str, Any] | list[dict[str, Any]] | None,
) -> dict[str, list[str]]:
    normalized: dict[str, list[str]] = {}
    if isinstance(headers, dict):
        for raw_key, raw_val in headers.items():
            _append_header_values(normalized, raw_key, raw_val)
        return normalized
    if isinstance(headers, list):
        for entry in headers:
            if isinstance(entry, dict):
                _append_header_values(normalized, entry.get("name"), entry.get("value"))
    return normalized


def extract_header_values(
    headers: dict[str, Any] | list[dict[str, Any]] | None,
    name: str,
) -> list[str]:
    key = (name or "").strip().lower()
    if not key:
        return []
    return list(normalize_headers(headers).get(key, []))


def _has_auto_reply_header(norm: dict[str, list[str]]) -> bool:
    if any((val.strip().lower() not in {"", "no"}) for val in norm.get("auto-submitted", [])):
        return True
    if any((val.strip().lower() in AUTO_REPLY_PRECEDENCE_VALUES) for val in norm.get("precedence", [])):
        return True
    if any((val.strip().lower() not in {"", "none"}) for val in norm.get("x-auto-response-suppress", [])):
        return True
    return any(val.strip() == "<>" for val in norm.get("return-path", []))


def _resolve_sender_candidates(sender: str, norm: dict[str, list[str]]) -> list[str]:
    extracted_sender = extract_email_address(sender)
    if extracted_sender:
        return [extracted_sender]
    return [
        extracted
        for from_val in norm.get("from", [])
        if (extracted := extract_email_address(from_val))
    ]


def _resolve_self_addresses(self_addresses: Iterable[str] | None) -> set[str]:
    raw_sources: Iterable[str] = (
        (os.getenv("EMAIL_FROM", ""), os.getenv("EMAIL_REPLY_TO", ""))
        if self_addresses is None
        else self_addresses
    )
    return {
        addr
        for raw in raw_sources
        if (addr := extract_email_address(raw))
    }


def is_auto_reply_headers(
    headers: dict[str, Any] | list[dict[str, Any]] | None,
    sender: str = "",
    *,
    self_addresses: Iterable[str] | None = None,
) -> bool:
    norm = normalize_headers(headers)
    if _has_auto_reply_header(norm):
        return True

    sender_candidates = _resolve_sender_candidates(sender, norm)
    if not sender_candidates:
        return False

    resolved_self = _resolve_self_addresses(self_addresses)
    for addr in sender_candidates:
        if addr in resolved_self:
            return True
        local_part = addr.split("@", 1)[0] if "@" in addr else addr
        if local_part in AUTO_REPLY_LOCAL_PARTS:
            return True
    return False


def is_auto_reply_message(
    msg: dict[str, Any],
    *,
    self_addresses: Iterable[str] | None = None,
) -> bool:
    return is_auto_reply_headers(
        msg.get("headers"),
        sender=str(msg.get("from") or ""),
        self_addresses=self_addresses,
    )


def _auth_container_failed(container: Any) -> bool:
    if not isinstance(container, dict):
        return False
    for key in ("spf", "dkim", "dmarc"):
        val = container.get(key)
        if isinstance(val, str) and val.strip().lower() in EMAIL_AUTH_FAIL_VALUES:
            return True
        if isinstance(val, dict):
            status = str(val.get("status") or val.get("result") or "").strip().lower()
            if status in EMAIL_AUTH_FAIL_VALUES:
                return True
    return False


def has_failed_email_auth(full: dict[str, Any]) -> bool:
    if _auth_container_failed(full):
        return True
    if any(_auth_container_failed(full.get(k)) for k in ("auth", "authentication")):
        return True
    raw_auth_res = full.get("authentication_results")
    if isinstance(raw_auth_res, str) and _AUTH_RESULTS_FAIL_RE.search(raw_auth_res):
        return True
    norm_headers = normalize_headers(full.get("headers"))
    if any(_AUTH_RESULTS_FAIL_RE.search(val) for val in norm_headers.get("authentication-results", [])):
        return True
    return any(_RECEIVED_SPF_FAIL_RE.match(val) for val in norm_headers.get("received-spf", []))


__all__ = [
    "build_reply_headers",
    "extract_email_address",
    "extract_header_values",
    "has_failed_email_auth",
    "is_auto_reply_headers",
    "is_auto_reply_message",
    "normalize_headers",
    "normalize_references",
    "sanitize_header_id",
    "sanitize_subject",
    "strip_reply_prefix",
]

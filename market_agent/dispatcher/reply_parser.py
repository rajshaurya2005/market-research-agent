from __future__ import annotations

import html as html_mod
import re
from typing import Any

from market_agent.core import (
    AUTO_REPLY_LOCAL_PARTS,
    AUTO_REPLY_PRECEDENCE_VALUES,
    QUICK_COMMAND_TOKENS,
    is_auto_reply_message,
    normalize_headers,
)

_AUTO_REPLY_PRECEDENCE_VALUES = AUTO_REPLY_PRECEDENCE_VALUES
_AUTO_REPLY_LOCAL_PARTS = AUTO_REPLY_LOCAL_PARTS

_DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_STYLE_SCRIPT_RE = re.compile(
    r"<(?:style|script)\b[^>]*>.*?</(?:style|script)>",
    re.IGNORECASE | re.DOTALL,
)
_BLOCKQUOTE_RE = re.compile(r"<blockquote\b[^>]*>.*?</blockquote>", re.IGNORECASE | re.DOTALL)
_BLOCK_BREAK_RE = re.compile(
    r"</?(?:br|p|div|li|tr|h[1-6]|hr)\b[^>]*>",
    re.IGNORECASE,
)
_KNOWN_HTML_TAG_RE = re.compile(
    r"</?(?:html|head|body|title|meta|link|span|a|b|i|u|strong|em|small|sub|sup|font|table|thead|tbody|tfoot|td|th|ul|ol|pre|code|blockquote|img|section|article|header|footer|main)\b[^>]*>",
    re.IGNORECASE,
)
_HTML_TAG_RE = _KNOWN_HTML_TAG_RE
_SIG_DELIM_RE = re.compile(r"^(?:--\s*|___+\s*|---+\s*)$")
_MOBILE_SIG_RE = re.compile(
    r"^(?:sent from my (?:iphone|ipad|android|galaxy|pixel|mobile|phone|blackberry)|get outlook for )",
    re.IGNORECASE,
)
_ON_WROTE_RE = re.compile(r"^on\s+.+\s+wrote:\s*$", re.IGNORECASE)
_ON_START_RE = re.compile(r"^on\s+.+$", re.IGNORECASE)
_WROTE_END_RE = re.compile(r"wrote:\s*$", re.IGNORECASE)
_ORIG_MSG_RE = re.compile(
    r"^-{2,}\s*(?:original message|forwarded message|begin forwarded message)\s*-{2,}$",
    re.IGNORECASE,
)
_HEADER_LINE_RE = re.compile(r"^(?:from|sent|date|to|cc|subject):\s+\S", re.IGNORECASE)
_SINGLE_CMD_RE = re.compile(r"^([A-Za-z]+)[.!?]*$")

_HTML_DETECT_PATTERNS = (
    _DOCTYPE_RE,
    _HTML_COMMENT_RE,
    _STYLE_SCRIPT_RE,
    _BLOCKQUOTE_RE,
    _BLOCK_BREAK_RE,
    _KNOWN_HTML_TAG_RE,
)


def _normalize_headers_map(headers: Any) -> dict[str, list[str]]:
    return normalize_headers(headers)


def _is_auto_reply_message(msg: dict[str, Any]) -> bool:
    return is_auto_reply_message(msg)


def _strip_html_if_present(raw: str) -> str:
    text = raw or ""
    if "<" not in text or not any(pat.search(text) for pat in _HTML_DETECT_PATTERNS):
        return text
    text = _DOCTYPE_RE.sub("", text)
    text = _HTML_COMMENT_RE.sub("", text)
    text = _STYLE_SCRIPT_RE.sub("", text)
    text = _BLOCKQUOTE_RE.sub("", text)
    text = _BLOCK_BREAK_RE.sub("\n", text)
    text = _KNOWN_HTML_TAG_RE.sub("", text)
    return html_mod.unescape(text)


def _extract_raw_body(msg: dict[str, Any]) -> str:
    for key in ("text", "body_text", "body", "html", "body_html"):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def _is_quote_cutoff(lines: list[str], idx: int, stripped: str) -> bool:
    if _SIG_DELIM_RE.match(stripped) or _ORIG_MSG_RE.match(stripped) or _ON_WROTE_RE.match(stripped):
        return True
    if idx + 1 >= len(lines):
        return False
    next_stripped = lines[idx + 1].strip()
    if _ON_START_RE.match(stripped) and _WROTE_END_RE.search(next_stripped):
        return True
    return bool(_HEADER_LINE_RE.match(stripped) and _HEADER_LINE_RE.match(next_stripped))


def extract_clean_reply_text(msg: dict[str, Any]) -> str:
    raw = _extract_raw_body(msg)
    if not raw:
        return ""

    plain = _strip_html_if_present(raw).replace("\r\n", "\n").replace("\r", "\n")
    lines = plain.split("\n")
    kept: list[str] = []

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if _is_quote_cutoff(lines, idx, stripped):
            break
        if _MOBILE_SIG_RE.match(stripped) or stripped.startswith(">"):
            continue
        if stripped:
            kept.append(stripped)

    return "\n".join(kept).strip()


def parse_quick_command(cleaned_text: str) -> str | None:
    normalized = " ".join((cleaned_text or "").split()).strip()
    if not normalized:
        return None
    match = _SINGLE_CMD_RE.match(normalized)
    if not match:
        return None
    token = match.group(1).upper()
    return token if token in QUICK_COMMAND_TOKENS else None


__all__ = [
    "_AUTO_REPLY_LOCAL_PARTS",
    "_AUTO_REPLY_PRECEDENCE_VALUES",
    "_BLOCKQUOTE_RE",
    "_BLOCK_BREAK_RE",
    "_DOCTYPE_RE",
    "_HEADER_LINE_RE",
    "_HTML_COMMENT_RE",
    "_HTML_TAG_RE",
    "_KNOWN_HTML_TAG_RE",
    "_MOBILE_SIG_RE",
    "_ON_START_RE",
    "_ON_WROTE_RE",
    "_ORIG_MSG_RE",
    "_SIG_DELIM_RE",
    "_SINGLE_CMD_RE",
    "_STYLE_SCRIPT_RE",
    "_WROTE_END_RE",
    "_is_auto_reply_message",
    "_normalize_headers_map",
    "_strip_html_if_present",
    "extract_clean_reply_text",
    "parse_quick_command",
]

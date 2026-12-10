from __future__ import annotations

import re

from market_agent.core.constants import (
    DEFAULT_AGENT_NAME,
    MAX_AGENT_NAME_LENGTH,
    MAX_SUBJECT_LENGTH,
    MAX_URL_LENGTH,
    QUICK_COMMANDS,
)
from market_agent.core.mail_headers import sanitize_subject

NON_ADVICE_DISCLAIMER = (
    "Informational research only - not personalized financial, investment, tax, or legal advice. "
    "Verify market prices independently and consult a qualified advisor before acting."
)

_LINE_BREAK_RE = re.compile(r"[\r\n\t\u0085\u2028\u2029]+")
_ASCII_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_WHITESPACE_RE = re.compile(r"\s+")

_STYLE_WRAPPER = (
    "margin:0;padding:16px;background-color:rgb(241,245,249);"
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
    "color:rgb(15,23,42);line-height:1.5;"
)
_STYLE_CARD = (
    "max-width:640px;margin:0 auto;background-color:rgb(255,255,255);"
    "border:1px solid rgb(226,232,240);border-radius:10px;overflow:hidden;"
)
_STYLE_HEADER = (
    "background-color:rgb(15,23,42);color:rgb(248,250,252);"
    "padding:16px 24px;font-size:14px;font-weight:600;letter-spacing:0.3px;"
)
_STYLE_BODY = "padding:24px;"
_STYLE_H1 = "margin:0 0 6px 0;font-size:22px;line-height:1.3;color:rgb(15,23,42);"
_STYLE_SUBTITLE = "margin:0 0 16px 0;font-size:14px;color:rgb(100,116,139);"
_STYLE_SUMMARY = (
    "margin:16px 0;padding:12px 16px;background-color:rgb(248,250,252);"
    "border-left:4px solid rgb(37,99,235);border-radius:4px;font-size:14px;color:rgb(30,41,59);"
)
_STYLE_TABLE = "width:100%;border-collapse:collapse;margin:16px 0;font-size:14px;"
_STYLE_TH = (
    "text-align:left;padding:8px 10px;border-bottom:2px solid rgb(203,213,225);"
    "color:rgb(71,85,105);font-size:12px;text-transform:uppercase;letter-spacing:0.4px;"
)
_STYLE_TH_RIGHT = (
    "text-align:right;padding:8px 10px;border-bottom:2px solid rgb(203,213,225);"
    "color:rgb(71,85,105);font-size:12px;text-transform:uppercase;letter-spacing:0.4px;"
)
_STYLE_TD_LABEL = "padding:8px 10px;border-bottom:1px solid rgb(226,232,240);font-weight:600;color:rgb(15,23,42);"
_STYLE_TD_VALUE = "padding:8px 10px;border-bottom:1px solid rgb(226,232,240);text-align:right;color:rgb(15,23,42);"
_STYLE_TD_CHANGE_POS = (
    "padding:8px 10px;border-bottom:1px solid rgb(226,232,240);"
    "text-align:right;font-weight:600;color:rgb(22,163,74);"
)
_STYLE_TD_CHANGE_NEG = (
    "padding:8px 10px;border-bottom:1px solid rgb(226,232,240);"
    "text-align:right;font-weight:600;color:rgb(220,38,38);"
)
_STYLE_TD_CHANGE_NEUTRAL = (
    "padding:8px 10px;border-bottom:1px solid rgb(226,232,240);"
    "text-align:right;color:rgb(100,116,139);"
)
_STYLE_SECTION = "margin:20px 0 0 0;"
_STYLE_H2 = (
    "margin:0 0 8px 0;font-size:16px;line-height:1.35;color:rgb(15,23,42);"
    "border-bottom:1px solid rgb(226,232,240);padding-bottom:4px;"
)
_STYLE_UL = "margin:8px 0;padding-left:20px;font-size:14px;color:rgb(30,41,59);"
_STYLE_LI = "margin:0 0 6px 0;"
_STYLE_NOTE = "margin:8px 0 0 0;font-size:13px;color:rgb(71,85,105);"
_STYLE_LINK = "color:rgb(37,99,235);text-decoration:underline;word-break:break-word;"
_STYLE_FOOTER = (
    "background-color:rgb(248,250,252);border-top:1px solid rgb(226,232,240);"
    "padding:16px 24px;font-size:12px;color:rgb(71,85,105);"
)
_STYLE_DISCLAIMER = "margin:0 0 8px 0;line-height:1.45;"
_STYLE_COMMANDS = "margin:0;font-weight:600;color:rgb(51,65,85);"


def _resolve_agent_name(agent_name: str | None) -> str:
    cleaned = sanitize_subject(agent_name)
    if not cleaned:
        return DEFAULT_AGENT_NAME
    return cleaned[:MAX_AGENT_NAME_LENGTH].rstrip() or DEFAULT_AGENT_NAME


def _truncate(text: str, max_len: int) -> str:
    cleaned = _WHITESPACE_RE.sub(
        " ",
        _ASCII_CTRL_RE.sub(" ", _LINE_BREAK_RE.sub(" ", text)),
    ).strip()
    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 3:
        return cleaned[:max_len]
    return cleaned[: max_len - 3].rstrip() + "..."


def _change_cell_style(change: str) -> str:
    if change.startswith("+"):
        return _STYLE_TD_CHANGE_POS
    if change.startswith("-"):
        return _STYLE_TD_CHANGE_NEG
    return _STYLE_TD_CHANGE_NEUTRAL


__all__ = [
    "DEFAULT_AGENT_NAME",
    "MAX_AGENT_NAME_LENGTH",
    "MAX_SUBJECT_LENGTH",
    "MAX_URL_LENGTH",
    "NON_ADVICE_DISCLAIMER",
    "QUICK_COMMANDS",
    "_ASCII_CTRL_RE",
    "_LINE_BREAK_RE",
    "_STYLE_BODY",
    "_STYLE_CARD",
    "_STYLE_COMMANDS",
    "_STYLE_DISCLAIMER",
    "_STYLE_FOOTER",
    "_STYLE_H1",
    "_STYLE_H2",
    "_STYLE_HEADER",
    "_STYLE_LI",
    "_STYLE_LINK",
    "_STYLE_NOTE",
    "_STYLE_SECTION",
    "_STYLE_SUBTITLE",
    "_STYLE_SUMMARY",
    "_STYLE_TABLE",
    "_STYLE_TD_CHANGE_NEG",
    "_STYLE_TD_CHANGE_NEUTRAL",
    "_STYLE_TD_CHANGE_POS",
    "_STYLE_TD_LABEL",
    "_STYLE_TD_VALUE",
    "_STYLE_TH",
    "_STYLE_TH_RIGHT",
    "_STYLE_UL",
    "_STYLE_WRAPPER",
    "_WHITESPACE_RE",
    "_change_cell_style",
    "_resolve_agent_name",
    "_truncate",
]

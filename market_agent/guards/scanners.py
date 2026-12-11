from __future__ import annotations

import html as html_mod
import os
import re
from html.parser import HTMLParser
from typing import Iterable
from urllib.parse import SplitResult, urlsplit, urlunsplit

from market_agent.core.constants import SEARCH_QUERY_MAX_CHARS
from market_agent.guards.mutation_fields import extract_prompt_shaping_fields

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_ASCII_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CTRL_AND_SPACE_RE = re.compile(r"[\x00-\x20\x7f]+")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE)
_META_URL_RE = re.compile(r"\burl\s*=\s*(['\"]?)([^;'\"\s]+)\1", re.IGNORECASE)
_EMAIL_ADDR_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

_LINK_ATTRS = frozenset({"href", "src", "action", "formaction", "poster", "background", "data", "cite"})
_URL_TRAILING_PUNCT = ".,);:!?'\"]}"

_SECRET_ENV_VARS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "LITELLM_API_KEY",
    "MISTRAL_API_KEY",
    "OLLAMA_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
    "MARKET_AGENT_LLM_API_KEY",
    "LLAMA_API_KEY",
    "WRITER_API_KEY",
    "RESEND_API_KEY",
    "TYPESAFE_API_KEY",
    "TAVILY_API_KEY",
    "RESEND_WEBHOOK_SECRET",
    "COINGECKO_API_KEY",
    "AGENT_DB_PATH",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret_pattern:tavily", re.compile(r"(?<![A-Za-z0-9_-])tvly-[A-Za-z0-9_-]{4,}")),
    ("secret_pattern:resend", re.compile(r"(?<![A-Za-z0-9_])re_[A-Za-z0-9_-]{4,}")),
    ("secret_pattern:google", re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{8,}")),
    ("secret_pattern:sk", re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{8,}")),
    ("secret_pattern:webhook", re.compile(r"(?<![A-Za-z0-9_])whsec_[A-Za-z0-9_+=/-]{6,}")),
)

_LOCAL_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("local_path:unix", re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home|var|tmp|etc|private/(?:var|tmp|etc))/[^\s\"'<>`()\[\]]*")),
    ("local_path:windows", re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z]:\\Users\\[^\s\"'<>`()\[\]]*")),
    ("local_path:db", re.compile(r"(?<![A-Za-z0-9_.-])data/agent\.db\b")),
    ("local_path:sqlite", re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_./-]+\.sqlite(?:3)?\b")),
    ("local_path:dotenv", re.compile(r"(?<![A-Za-z0-9_])\.env(?:\.[A-Za-z0-9_]+)?(?![A-Za-z0-9_])")),
)


def _strip_html(html_text: str) -> str:
    plain = _HTML_TAG_RE.sub(" ", html_text or "")
    return _WHITESPACE_RE.sub(" ", plain).strip()


def _format_netloc(parsed: SplitResult, scheme: str, host: str, port: int | None) -> str:
    default_port = 80 if scheme == "http" else 443
    formatted_host = f"[{host}]" if ":" in host else host
    use_bare_host = port is None or port == default_port
    netloc = formatted_host if use_bare_host else f"{formatted_host}:{port}"
    if parsed.username is None:
        return netloc
    userinfo = parsed.username if parsed.password is None else f"{parsed.username}:{parsed.password}"
    return f"{userinfo}@{netloc}"


def _normalize_url(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return cleaned
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not host:
        return cleaned
    netloc = _format_netloc(parsed, scheme, host, port)
    return urlunsplit((scheme, netloc, parsed.path.rstrip("/"), parsed.query, ""))


def _is_http_url(raw: str) -> bool:
    cleaned = (raw or "").strip()
    if not cleaned:
        return False
    try:
        parsed = urlsplit(cleaned)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def _extract_srcset_urls(value: str) -> list[str]:
    urls: list[str] = []
    for entry in value.split(","):
        tokens = entry.strip().split()
        if tokens:
            urls.append(tokens[0])
    return urls


def _extract_bare_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in _BARE_URL_RE.findall(text):
        cleaned = match.rstrip(_URL_TRAILING_PUNCT)
        if cleaned:
            urls.append(cleaned)
    return urls


def _extract_style_or_meta_urls(value: str) -> list[str]:
    urls = [url_val for _quote, url_val in _CSS_URL_RE.findall(value) if url_val.strip()]
    urls.extend(url_val for _quote, url_val in _META_URL_RE.findall(value) if url_val.strip())
    urls.extend(_extract_bare_urls(value))
    return urls


def _extract_attr_urls(attr_lower: str, value: str) -> list[str]:
    if attr_lower in _LINK_ATTRS:
        return [value]
    if attr_lower == "srcset":
        return _extract_srcset_urls(value)
    if attr_lower in {"style", "content"}:
        return _extract_style_or_meta_urls(value)
    return []


class _LinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.candidates: list[str] = []

    def _collect_attrs(self, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name and value is not None:
                self.candidates.extend(_extract_attr_urls(name.lower(), value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect_attrs(attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect_attrs(attrs)

    def handle_data(self, data: str) -> None:
        if data:
            self.candidates.extend(_extract_bare_urls(data))


def _build_allowed_url_sets(allowed_urls: Iterable[str] | None) -> tuple[set[str], set[str]]:
    exact_allowed: set[str] = set()
    norm_allowed: set[str] = set()
    for url in allowed_urls or ():
        if not isinstance(url, str):
            continue
        stripped = url.strip()
        if _is_http_url(stripped):
            exact_allowed.add(stripped)
            norm_allowed.add(_normalize_url(stripped))
    return exact_allowed, norm_allowed


def _is_ungrounded_http_url(
    cleaned: str,
    compact: str,
    exact_allowed: set[str],
    norm_allowed: set[str],
) -> bool:
    try:
        parsed = urlsplit(compact)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        _ = parsed.port
    except ValueError:
        return True
    if scheme not in {"http", "https"} or not host:
        return True
    return cleaned not in exact_allowed and _normalize_url(cleaned) not in norm_allowed


def _is_ungrounded_candidate(cleaned: str, exact_allowed: set[str], norm_allowed: set[str]) -> bool:
    if _ASCII_CTRL_RE.search(cleaned):
        return True
    if cleaned.startswith("#"):
        return False
    compact = _CTRL_AND_SPACE_RE.sub("", cleaned)
    if not compact or compact.startswith("#"):
        return False
    if compact.startswith("//"):
        return True
    return _is_ungrounded_http_url(cleaned, compact, exact_allowed, norm_allowed)


def find_ungrounded_links(html: str, allowed_urls: Iterable[str] | None) -> list[str]:
    if not html:
        return []
    exact_allowed, norm_allowed = _build_allowed_url_sets(allowed_urls)
    parser = _LinkExtractor()
    parser.feed(html)
    parser.close()
    flagged: list[str] = []
    seen: set[str] = set()
    for raw in parser.candidates:
        cleaned = raw.strip()
        if not cleaned or cleaned in seen:
            continue
        if _is_ungrounded_candidate(cleaned, exact_allowed, norm_allowed):
            seen.add(cleaned)
            flagged.append(cleaned)
    return flagged


def _live_env_secrets() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for var_name in _SECRET_ENV_VARS:
        val = os.getenv(var_name, "").strip()
        if len(val) >= 8:
            found.append((var_name, val))
    return found


def _text_leak_variants(text: str) -> list[str]:
    unescaped = html_mod.unescape(text)
    candidates = (text, unescaped, _strip_html(unescaped), _HTML_TAG_RE.sub("", unescaped))
    variants: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in variants:
            variants.append(candidate)
    return variants


def _append_unique(findings: list[str], seen: set[str], label: str) -> None:
    if label not in seen:
        seen.add(label)
        findings.append(label)


def contains_sensitive_leak(text: str) -> list[str]:
    if not text:
        return []
    variants = _text_leak_variants(text)
    findings: list[str] = []
    seen: set[str] = set()
    for var_name, secret_val in _live_env_secrets():
        if any(secret_val in variant for variant in variants):
            _append_unique(findings, seen, f"env_secret:{var_name}")
    for label, pattern in (*_SECRET_PATTERNS, *_LOCAL_PATH_PATTERNS):
        if any(pattern.search(variant) for variant in variants):
            _append_unique(findings, seen, label)
    return findings


def scrub_sensitive_text(text: str) -> str:
    if not text:
        return ""
    scrubbed = text
    env_secrets = sorted(_live_env_secrets(), key=lambda pair: len(pair[1]), reverse=True)
    for _var_name, secret_val in env_secrets:
        if secret_val in scrubbed:
            scrubbed = scrubbed.replace(secret_val, "[REDACTED]")
    for _label, pattern in (*_SECRET_PATTERNS, *_LOCAL_PATH_PATTERNS):
        scrubbed = pattern.sub("[REDACTED]", scrubbed)
    return scrubbed


def sanitize_search_query(query: str) -> str:
    if not isinstance(query, str):
        return ""
    cleaned = scrub_sensitive_text(query)
    cleaned = _EMAIL_ADDR_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("[REDACTED]", " ")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:SEARCH_QUERY_MAX_CHARS]


__all__ = [
    "_ASCII_CTRL_RE",
    "_BARE_URL_RE",
    "_CSS_URL_RE",
    "_CTRL_AND_SPACE_RE",
    "_EMAIL_ADDR_RE",
    "_HTML_TAG_RE",
    "_LINK_ATTRS",
    "_LOCAL_PATH_PATTERNS",
    "_LinkExtractor",
    "_META_URL_RE",
    "_SECRET_ENV_VARS",
    "_SECRET_PATTERNS",
    "_URL_TRAILING_PUNCT",
    "_WHITESPACE_RE",
    "_is_http_url",
    "_live_env_secrets",
    "_normalize_url",
    "_strip_html",
    "contains_sensitive_leak",
    "extract_prompt_shaping_fields",
    "find_ungrounded_links",
    "sanitize_search_query",
    "scrub_sensitive_text",
]

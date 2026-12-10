from __future__ import annotations

from html.parser import HTMLParser
import re
from urllib.parse import SplitResult, urlsplit, urlunsplit

from market_agent.core.constants import MAX_URL_LENGTH
from market_agent.core.mail_headers import sanitize_subject

_ANY_WHITESPACE_OR_CTRL_RE = re.compile(r"[\x00-\x20\x7f\u0085\u2028\u2029]+")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_HEX_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")
_DEFAULT_SCHEME_PORTS: dict[str, int] = {"http": 80, "https": 443}

_BANNED_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "iframe",
        "object",
        "embed",
        "form",
        "input",
        "button",
        "style",
        "link",
        "meta",
        "base",
        "svg",
        "applet",
        "math",
        "template",
        "noscript",
    }
)

_BANNED_ATTRS: frozenset[str] = frozenset(
    {
        "srcdoc",
        "background",
        "dynsrc",
        "lowsrc",
        "formaction",
    }
)

_URI_ATTRS: frozenset[str] = frozenset(
    {
        "href",
        "src",
        "action",
        "formaction",
        "poster",
        "xlink:href",
        "cite",
        "data",
        "codebase",
    }
)

_BANNED_URI_SCHEMES: tuple[str, ...] = (
    "javascript:",
    "data:",
    "vbscript:",
    "file:",
)

_BANNED_CSS_TOKENS: tuple[str, ...] = (
    "url(",
    "expression(",
    "@import",
    "behavior:",
    "-moz-binding",
    "javascript:",
    "vbscript:",
    "data:",
    "file:",
)


def _validate_parsed_http_url(parsed: SplitResult) -> None:
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("URL must use http or https scheme.")
    if not parsed.hostname:
        raise ValueError("URL must include a non-empty hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain embedded credentials.")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("URL contains an invalid port.") from exc


def _validate_http_url(url: str, *, max_length: int = MAX_URL_LENGTH) -> str:
    if not isinstance(url, str):
        raise ValueError("URL must be a string.")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL must not be empty.")
    if len(cleaned) > max_length:
        raise ValueError(f"URL exceeds maximum length of {max_length} characters.")
    if _ANY_WHITESPACE_OR_CTRL_RE.search(cleaned):
        raise ValueError("URL must not contain whitespace or control characters.")
    _validate_parsed_http_url(urlsplit(cleaned))
    return cleaned


def _is_incomplete_or_credentialed(parsed: SplitResult, scheme: str, host: str) -> bool:
    if not scheme or not host:
        return True
    return parsed.username is not None or parsed.password is not None


def _format_normalized_netloc(host: str, port: int | None) -> str:
    is_bare_ipv6 = ":" in host and not host.startswith("[")
    host_fmt = f"[{host}]" if is_bare_ipv6 else host
    return f"{host_fmt}:{port}" if port is not None else host_fmt


def _normalize_url_for_match(url: str) -> str:
    cleaned = url.strip()
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return cleaned
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if _is_incomplete_or_credentialed(parsed, scheme, host):
        return cleaned
    if port is not None and _DEFAULT_SCHEME_PORTS.get(scheme) == port:
        port = None
    netloc = _format_normalized_netloc(host, port)
    return urlunsplit((scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _normalize_allowed_urls(allowed_urls: set[str] | None) -> set[str] | None:
    if allowed_urls is None:
        return None
    return {
        _normalize_url_for_match(url)
        for url in allowed_urls
        if isinstance(url, str) and url.strip()
    }


def _replace_css_hex_escape(match: re.Match[str]) -> str:
    try:
        codepoint = int(match.group(1), 16)
    except ValueError:
        return ""
    if 0 < codepoint <= 0x10FFFF:
        return chr(codepoint)
    return ""


def _decode_css_escapes(value: str) -> str:
    decoded = _CSS_HEX_ESCAPE_RE.sub(_replace_css_hex_escape, value)
    return decoded.replace("\\", "")


def _normalize_uri_for_scheme_check(value: str) -> str:
    return _ANY_WHITESPACE_OR_CTRL_RE.sub("", value).lower()


def _normalize_css_for_check(value: str) -> str:
    no_comments = _CSS_COMMENT_RE.sub("", value)
    decoded = _decode_css_escapes(no_comments)
    return _ANY_WHITESPACE_OR_CTRL_RE.sub("", decoded).lower()


def _is_valid_http_uri_for_allowlist(stripped_uri: str) -> bool:
    if not stripped_uri or stripped_uri.startswith("//"):
        return False
    if _ANY_WHITESPACE_OR_CTRL_RE.search(stripped_uri):
        return False
    try:
        parsed = urlsplit(stripped_uri)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    return parsed.username is None and parsed.password is None


class _HtmlSafetyParser(HTMLParser):
    def __init__(self, *, allowed_urls: set[str] | None) -> None:
        super().__init__(convert_charrefs=True)
        self.allowed_urls = _normalize_allowed_urls(allowed_urls)
        self.violations: list[str] = []

    def _add_violation(self, code: str) -> None:
        if code not in self.violations:
            self.violations.append(code)

    def _check_style_attr(self, attr_val: str) -> None:
        norm_css = _normalize_css_for_check(attr_val)
        for token in _BANNED_CSS_TOKENS:
            if token in norm_css:
                self._add_violation(f"banned_style_token:{token}")

    def _check_uri_attr(self, attr_val: str) -> None:
        norm_uri = _normalize_uri_for_scheme_check(attr_val)
        for scheme in _BANNED_URI_SCHEMES:
            if norm_uri.startswith(scheme):
                self._add_violation(f"banned_uri_scheme:{scheme[:-1]}")

    def _check_allowed_url_attr(self, attr_name: str, attr_val: str) -> None:
        if self.allowed_urls is None or attr_name not in {"href", "src"}:
            return
        stripped_uri = attr_val.strip()
        if not _is_valid_http_uri_for_allowlist(stripped_uri):
            self._add_violation(f"disallowed_{attr_name}_scheme:{stripped_uri}")
            return
        if _normalize_url_for_match(stripped_uri) not in self.allowed_urls:
            self._add_violation(f"unverified_url:{stripped_uri}")

    def _check_attr(self, raw_name: str, raw_val: str | None) -> None:
        attr_name = (raw_name or "").strip().lower()
        attr_val = raw_val or ""
        if attr_name.startswith("on"):
            self._add_violation(f"banned_event_attr:{attr_name}")
        if attr_name in _BANNED_ATTRS:
            self._add_violation(f"banned_attr:{attr_name}")
        if attr_name == "style":
            self._check_style_attr(attr_val)
        if attr_name in _URI_ATTRS:
            self._check_uri_attr(attr_val)
        self._check_allowed_url_attr(attr_name, attr_val)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in _BANNED_TAGS:
            self._add_violation(f"banned_tag:{tag_lower}")
        for raw_name, raw_val in attrs:
            self._check_attr(raw_name, raw_val)


def validate_rendered_html(
    html: str,
    *,
    allowed_urls: set[str] | None = None,
) -> list[str]:
    if not isinstance(html, str):
        return ["invalid_html_type"]
    parser = _HtmlSafetyParser(allowed_urls=allowed_urls)
    parser.feed(html)
    parser.close()
    return parser.violations


__all__ = [
    "_ANY_WHITESPACE_OR_CTRL_RE",
    "_BANNED_ATTRS",
    "_BANNED_CSS_TOKENS",
    "_BANNED_TAGS",
    "_BANNED_URI_SCHEMES",
    "_CSS_COMMENT_RE",
    "_CSS_HEX_ESCAPE_RE",
    "_HtmlSafetyParser",
    "_URI_ATTRS",
    "_decode_css_escapes",
    "_normalize_allowed_urls",
    "_normalize_css_for_check",
    "_normalize_uri_for_scheme_check",
    "_normalize_url_for_match",
    "_validate_http_url",
    "sanitize_subject",
    "validate_rendered_html",
]

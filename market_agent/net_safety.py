from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx

from market_agent.core.constants import MAX_FETCH_BYTES, MAX_URL_LENGTH, SPOT_METAL_CODES

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".localhost.localdomain")
_NUMERIC_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class UnsafeURLError(ValueError):
    pass


class ResponseTooLargeError(ValueError):
    pass


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def validate_spot_metal_code(code: str) -> str:
    if not isinstance(code, str):
        raise ValueError("Spot metal code must be a string.")
    normalized = code.strip().upper()
    if normalized not in SPOT_METAL_CODES:
        allowed = ", ".join(sorted(SPOT_METAL_CODES))
        raise ValueError(f"Unsupported spot metal code '{code}'. Allowed codes: {allowed}.")
    return normalized


def _embedded_ipv4_addrs(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    addrs: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        addrs.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        addrs.append(ip.sixtofour)
    if ip.teredo is not None:
        addrs.extend(ip.teredo)
    return addrs


def _is_disallowed_ipv6(ip: ipaddress.IPv6Address) -> bool:
    if any(_is_disallowed_ip(v4) for v4 in _embedded_ipv4_addrs(ip)):
        return True
    return ip in _NAT64_NET or ip in _NAT64_LOCAL_NET or ip.is_site_local


def _has_restricted_ip_flags(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any((
        not ip.is_global, ip.is_private, ip.is_loopback, ip.is_link_local,
        ip.is_multicast, ip.is_reserved, ip.is_unspecified,
    ))


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and _is_disallowed_ipv6(ip):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True
    return _has_restricted_ip_flags(ip)


def _looks_like_noncanonical_ip(host: str) -> bool:
    labels = host.split(".")
    return bool(labels) and all(_NUMERIC_LABEL_RE.fullmatch(lbl) is not None for lbl in labels)


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _validate_dns_hostname(host: str) -> str:
    if _looks_like_noncanonical_ip(host):
        raise UnsafeURLError(f"URL uses a non-canonical numeric IP hostname: {host}.")
    if "." not in host:
        raise UnsafeURLError(f"URL hostname '{host}' must be a public FQDN or public IP.")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UnsafeURLError(f"URL hostname '{host}' is in a restricted local domain.")
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise UnsafeURLError(f"Invalid internationalized hostname '{host}'.") from exc
    if len(ascii_host) > 253:
        raise UnsafeURLError("URL hostname exceeds 253 characters.")
    if any(not _DNS_LABEL_RE.fullmatch(lbl) for lbl in ascii_host.split(".")):
        raise UnsafeURLError(f"URL hostname '{host}' contains invalid DNS labels.")
    return ascii_host


def _validate_hostname(raw_host: str) -> tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    if not raw_host or "%" in raw_host:
        raise UnsafeURLError("URL hostname is empty or contains a forbidden zone identifier.")
    host = raw_host.lower().removesuffix(".")
    if not host:
        raise UnsafeURLError("URL hostname is empty.")
    ip_literal = _parse_ip_literal(host)
    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise UnsafeURLError(f"URL points to a disallowed IP address: {ip_literal}.")
        return host, ip_literal
    return _validate_dns_hostname(host), None


def _clean_raw_url(url: str, *, max_length: int) -> str:
    if not isinstance(url, str):
        raise UnsafeURLError("URL must be a string.")
    if _has_control_chars(url):
        raise UnsafeURLError("URL must not contain control characters.")
    cleaned = url.strip()
    if not cleaned:
        raise UnsafeURLError("URL must not be empty.")
    if len(cleaned) > max_length:
        raise UnsafeURLError(f"URL length {len(cleaned)} exceeds max_length {max_length}.")
    if any(ch.isspace() for ch in cleaned):
        raise UnsafeURLError("URL must not contain whitespace.")
    return cleaned


def _validate_url_port(parsed: SplitResult) -> int | None:
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeURLError("URL contains an invalid port.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise UnsafeURLError(f"URL port {port} is out of valid range 1..65535.")
    return port


def _validate_url_authority(parsed: SplitResult, *, allow_http: bool) -> tuple[str, int | None]:
    scheme = parsed.scheme.lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        expected = "http or https" if allow_http else "https"
        raise UnsafeURLError(f"URL scheme '{scheme}' is not allowed; expected {expected}.")
    if not parsed.netloc:
        raise UnsafeURLError("URL must include a network host.")
    if "\\" in parsed.netloc:
        raise UnsafeURLError("URL authority must not contain backslashes.")
    if any(("@" in parsed.netloc, parsed.username is not None, parsed.password is not None)):
        raise UnsafeURLError("URL must not contain embedded credentials.")
    return scheme, _validate_url_port(parsed)


def _resolve_and_verify_dns(ascii_host: str, target_port: int) -> None:
    try:
        addrinfos = socket.getaddrinfo(ascii_host, target_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeURLError(f"DNS resolution failed for host '{ascii_host}': {exc}") from exc
    if not addrinfos:
        raise UnsafeURLError(f"DNS resolution returned no addresses for host '{ascii_host}'.")
    for info in addrinfos:
        raw_addr = str(info[4][0]).split("%", 1)[0]
        resolved_ip = _parse_ip_literal(raw_addr)
        if resolved_ip is None or _is_disallowed_ip(resolved_ip):
            raise UnsafeURLError(f"Host '{ascii_host}' resolved to a disallowed IP address: {raw_addr}.")


def validate_public_https_url(
    url: str, *, allow_http: bool = False, max_length: int = MAX_URL_LENGTH, resolve_dns: bool = True,
) -> str:
    cleaned = _clean_raw_url(url, max_length=max_length)
    parsed = urlsplit(cleaned)
    scheme, port = _validate_url_authority(parsed, allow_http=allow_http)
    ascii_host, ip_literal = _validate_hostname(parsed.hostname or "")
    if ip_literal is None and resolve_dns:
        _resolve_and_verify_dns(ascii_host, port or (443 if scheme == "https" else 80))
    return cleaned


def sanitize_result_url(url: str | None, *, max_length: int = MAX_URL_LENGTH) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        return validate_public_https_url(url, allow_http=True, max_length=max_length, resolve_dns=False)
    except UnsafeURLError:
        return None


def _resolve_redirect_target(
    current_url: str, resp: httpx.Response, *, hops: int, max_redirects: int, allow_http: bool,
) -> str:
    if hops >= max_redirects:
        raise UnsafeURLError(f"Exceeded maximum redirects ({max_redirects}).")
    raw_location = resp.headers.get("location")
    if raw_location is None:
        raise UnsafeURLError("Redirect response missing Location header.")
    if _has_control_chars(raw_location):
        raise UnsafeURLError("Redirect Location header contains control characters.")
    location = raw_location.strip()
    if not location:
        raise UnsafeURLError("Redirect response missing Location header.")
    return validate_public_https_url(urljoin(current_url, location), allow_http=allow_http, resolve_dns=True)


def _check_declared_content_length(resp: httpx.Response, max_bytes: int) -> None:
    raw_cl = resp.headers.get("content-length")
    if raw_cl is None:
        return
    try:
        declared_size = int(raw_cl.strip())
    except ValueError:
        return
    if declared_size > max_bytes:
        raise ResponseTooLargeError(f"Response Content-Length {declared_size} exceeds cap of {max_bytes} bytes.")


def _read_bounded_response(resp: httpx.Response, max_bytes: int) -> bytes:
    buf = bytearray()
    for chunk in resp.iter_bytes():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            raise ResponseTooLargeError(f"Response body exceeded cap of {max_bytes} bytes.")
        buf.extend(chunk)
    return bytes(buf)


def _fetch_once(
    client: httpx.Client,
    current_url: str,
    *,
    hops: int,
    max_redirects: int,
    max_bytes: int,
    allow_http: bool,
) -> tuple[bytes | None, str]:
    with client.stream("GET", current_url) as resp:
        if resp.status_code in _REDIRECT_STATUSES:
            next_url = _resolve_redirect_target(
                current_url, resp, hops=hops, max_redirects=max_redirects, allow_http=allow_http
            )
            return None, next_url
        resp.raise_for_status()
        _check_declared_content_length(resp, max_bytes)
        return _read_bounded_response(resp, max_bytes), current_url


def _fetch_loop(
    client: httpx.Client, initial_url: str, *, max_bytes: int, max_redirects: int, allow_http: bool,
) -> tuple[bytes, str]:
    current_url = initial_url
    hops = 0
    while True:
        data, target_url = _fetch_once(
            client, current_url, hops=hops, max_redirects=max_redirects, max_bytes=max_bytes, allow_http=allow_http
        )
        if data is not None:
            return data, target_url
        current_url = target_url
        hops += 1


def safe_fetch_bytes(
    url: str,
    *,
    timeout: float = 10.0,
    max_bytes: int = MAX_FETCH_BYTES,
    max_redirects: int = 3,
    headers: dict[str, str] | None = None,
    allow_http: bool = False,
) -> tuple[bytes, str]:
    if isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer.")
    if isinstance(max_redirects, bool) or max_redirects < 0:
        raise ValueError("max_redirects must be a non-negative integer.")
    initial_url = validate_public_https_url(url, allow_http=allow_http, resolve_dns=True)
    with httpx.Client(follow_redirects=False, timeout=timeout, headers=headers) as client:
        return _fetch_loop(
            client, initial_url, max_bytes=max_bytes, max_redirects=max_redirects, allow_http=allow_http
        )

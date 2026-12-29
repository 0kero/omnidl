"""Hardened HTTP(S) client with SSRF protection, strict scheme/redirect guards & header hygiene."""

from __future__ import annotations

import ipaddress
import socket
import ssl
import urllib.request
from typing import Any
from urllib.parse import urlparse

import certifi

_LOCAL_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard IPv4/IPv6 as well as integer/hex/octal IPv4 obfuscations."""
    clean = host.strip().strip("[]")
    if not clean:
        return None
    try:
        return ipaddress.ip_address(clean)
    except ValueError:
        pass
    # Catch decimal/hex integer IPv4 (e.g. 2130706433 or 0x7f000001) & shorthand like 127.1
    try:
        packed = socket.inet_aton(clean)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (not ip.is_global) or ip.is_multicast


def _host_in_allowlist(host: str, allowed_hosts: tuple[str, ...]) -> bool:
    low = host.lower().rstrip(".")
    return any(low == h or low.endswith(f".{h}") for h in allowed_hosts)


def validate_http_url(
    url: str,
    *,
    https_only: bool = False,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
    resolve_dns: bool = True,
) -> str:
    """Validate URL scheme, host allowlist, and block SSRF to loopback/private/link-local IPs."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    allowed_schemes = ("https",) if https_only else ("http", "https")
    if scheme not in allowed_schemes:
        raise ValueError(
            f"Blocked URL with unsupported scheme '{scheme or 'unknown'}' "
            f"(allowed: {', '.join(allowed_schemes)})."
        )

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Blocked URL with empty hostname.")

    if allowed_hosts and not _host_in_allowlist(host, allowed_hosts):
        raise ValueError(f"Blocked request to disallowed host '{host}'.")

    if not allow_private:
        if host in _LOCAL_HOSTNAMES or host.endswith((".localhost", ".local")):
            raise ValueError(f"Blocked request to local hostname '{host}'.")

        ip_literal = _parse_ip_literal(host)
        if ip_literal is not None:
            if _is_disallowed_ip(ip_literal):
                raise ValueError(f"Blocked SSRF request to private/local IP '{host}'.")
        elif resolve_dns:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            except OSError:
                infos = []
            for info in infos:
                addr_str = str(info[4][0])
                resolved_ip = _parse_ip_literal(addr_str)
                if resolved_ip is not None and _is_disallowed_ip(resolved_ip):
                    raise ValueError(
                        f"Blocked SSRF request: '{host}' resolved to private/local IP '{addr_str}'."
                    )

    return url


def _origin_tuple(url: str) -> tuple[str, str, int]:
    p = urlparse(url)
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    port = p.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every redirect hop and strip Authorization/Cookie headers on cross-origin hops."""

    def __init__(
        self,
        *,
        https_only: bool = False,
        allow_private: bool = False,
        allowed_hosts: tuple[str, ...] | None = None,
        resolve_dns: bool = True,
    ) -> None:
        super().__init__()
        self._https_only = https_only
        self._allow_private = allow_private
        self._allowed_hosts = allowed_hosts
        self._resolve_dns = resolve_dns

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        validate_http_url(
            newurl,
            https_only=self._https_only,
            allow_private=self._allow_private,
            allowed_hosts=self._allowed_hosts,
            resolve_dns=self._resolve_dns,
        )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and _origin_tuple(req.full_url) != _origin_tuple(newurl):
            for hdr_dict in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_dict.keys()):
                    if key.lower() in ("authorization", "cookie", "proxy-authorization"):
                        hdr_dict.pop(key, None)
        return new_req


class SafeOpenerDirector(urllib.request.OpenerDirector):
    """OpenerDirector that removes file:// / ftp:// / data:// handlers and validates initial URLs."""

    def __init__(
        self,
        *,
        https_only: bool = False,
        allow_private: bool = False,
        allowed_hosts: tuple[str, ...] | None = None,
        resolve_dns: bool = True,
    ) -> None:
        super().__init__()
        self._https_only = https_only
        self._allow_private = allow_private
        self._allowed_hosts = allowed_hosts
        self._resolve_dns = resolve_dns

    def open(
        self,
        fullurl: str | urllib.request.Request,
        data: Any = None,
        timeout: float | None = None,
    ) -> Any:
        url_str = fullurl.full_url if isinstance(fullurl, urllib.request.Request) else str(fullurl)
        validate_http_url(
            url_str,
            https_only=self._https_only,
            allow_private=self._allow_private,
            allowed_hosts=self._allowed_hosts,
            resolve_dns=self._resolve_dns,
        )
        if timeout is None:
            return super().open(fullurl, data=data)
        return super().open(fullurl, data=data, timeout=timeout)


def build_safe_opener(
    *,
    proxy: str | None = None,
    https_only: bool = False,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
) -> SafeOpenerDirector:
    """Build a certifi-verified HTTP(S)-only opener without FileHandler/FTPHandler/DataHandler."""
    # When an explicit proxy is configured, DNS resolves on the proxy host, not locally
    resolve_dns = not bool(proxy)
    opener = SafeOpenerDirector(
        https_only=https_only,
        allow_private=allow_private,
        allowed_hosts=allowed_hosts,
        resolve_dns=resolve_dns,
    )
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(
        _SafeRedirectHandler(
            https_only=https_only,
            allow_private=allow_private,
            allowed_hosts=allowed_hosts,
            resolve_dns=resolve_dns,
        )
    )
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    if proxy:
        opener.add_handler(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        # Respect OS / Windows system proxy and HTTP_PROXY / HTTPS_PROXY env vars
        opener.add_handler(urllib.request.ProxyHandler())
    if not https_only:
        opener.add_handler(urllib.request.HTTPHandler())
    opener.add_handler(
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where()))
    )
    return opener

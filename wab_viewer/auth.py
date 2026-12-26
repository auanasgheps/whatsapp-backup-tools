"""Opt-in reverse-proxy forward-auth enforcement and IdP login redirects."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

if TYPE_CHECKING:
    from flask import Flask, Request

DEFAULT_AUTH_HEADER = "Remote-User"
PEER_ADDR_ENVIRON_KEY = "wab.peer_addr"
_AUTH_HEADER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True, slots=True)
class AuthConfig:
    """Validated external forward-auth configuration."""

    header: str
    login_url: str
    trusted_proxies: tuple[IpNetwork, ...]


class PeerAddrMiddleware:
    """Capture the raw TCP peer REMOTE_ADDR before ProxyFix rewrites it."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        environ[PEER_ADDR_ENVIRON_KEY] = environ.get("REMOTE_ADDR", "")
        return self.wsgi_app(environ, start_response)


def parse_trusted_proxies(raw_trusted_proxies: str) -> tuple[IpNetwork, ...]:
    """Parse a comma-separated list of IP addresses or CIDR ranges."""
    cleaned = raw_trusted_proxies.strip()
    if not cleaned:
        return ()

    networks: list[IpNetwork] = []
    for raw_item in cleaned.split(","):
        item = raw_item.strip()
        if not item:
            raise ValueError(
                f"Invalid trusted proxy list {raw_trusted_proxies!r}: empty entry between commas."
            )
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise ValueError(
                f"Invalid trusted proxy IP/CIDR {item!r}: expected an IPv4/IPv6 address or CIDR."
            ) from exc
    return tuple(networks)


def validate_auth_config(
    auth_header: str, auth_login_url: str, auth_trusted_proxies: str
) -> AuthConfig | None:
    """Validate forward-auth settings and return AuthConfig, or None when disabled."""
    header = auth_header.strip()
    login_url = auth_login_url.strip()
    trusted_proxies = parse_trusted_proxies(auth_trusted_proxies)

    if not header and not login_url:
        if trusted_proxies:
            raise ValueError(
                "--auth-trusted-proxies / WAB_AUTH_TRUSTED_PROXIES requires "
                "--auth-header or --auth-login-url to be set."
            )
        return None

    if not header:
        header = DEFAULT_AUTH_HEADER

    if not _AUTH_HEADER_RE.fullmatch(header):
        raise ValueError(
            f"Invalid auth header name {header!r}: expected ASCII letters, digits, '-' or '_'."
        )

    if login_url:
        if _CONTROL_CHAR_RE.search(login_url):
            raise ValueError("Invalid auth login URL: control characters are not allowed.")
        parsed = urlsplit(login_url)
        if "{url}" in parsed.scheme or "{url}" in parsed.netloc:
            raise ValueError(
                "Invalid auth login URL: '{url}' placeholder is only allowed in the query, "
                "path, or fragment of a fixed http(s):// or root-relative URL."
            )
        is_http_url = parsed.scheme in ("http", "https") and bool(parsed.netloc)
        is_root_relative = (
            parsed.scheme == ""
            and parsed.netloc == ""
            and parsed.path.startswith("/")
            and not parsed.path.startswith(("//", "/\\"))
        )
        if not (is_http_url or is_root_relative):
            raise ValueError(
                f"Invalid auth login URL {login_url!r}: expected an http(s):// URL "
                "or a root-relative path starting with '/'."
            )

    return AuthConfig(header=header, login_url=login_url, trusted_proxies=trusted_proxies)


def is_trusted_peer(peer_addr: str, trusted_proxies: tuple[IpNetwork, ...]) -> bool:
    """Return True if trusted_proxies is empty or peer_addr belongs to a configured CIDR."""
    if not trusted_proxies:
        return True
    cleaned = peer_addr.strip()
    if not cleaned:
        return False
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False

    candidates = [addr]
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        candidates.append(addr.ipv4_mapped)

    return any(candidate in net for candidate in candidates for net in trusted_proxies)


def build_login_redirect_url(login_url_template: str, request_url: str) -> str:
    """Expand an optional {url} placeholder with the URL-encoded target request URL."""
    if "{url}" in login_url_template:
        return login_url_template.replace("{url}", quote(request_url, safe=""))
    return login_url_template


def is_exempt_path(path: str) -> bool:
    """Return True for endpoints that stay unauthenticated (liveness probes)."""
    return path == "/api/health"


def is_api_or_non_navigation_request(req: Request) -> bool:
    """Return True when the request should receive 401 JSON instead of a 302 redirect."""
    path = req.path
    if (
        path.startswith("/api/")
        or path.startswith("/media/")
        or path.startswith("/static/")
        or path == "/favicon.ico"
    ):
        return True
    if req.method not in ("GET", "HEAD"):
        return True
    if req.headers.get("X-Requested-With", "").strip().lower() == "xmlhttprequest":
        return True
    sec_fetch_dest = req.headers.get("Sec-Fetch-Dest", "").strip().lower()
    return bool(sec_fetch_dest and sec_fetch_dest != "document")


def register_auth_guard(app: Flask, auth_config: AuthConfig) -> None:
    """Register Flask before/after_request hooks enforcing the configured forward-auth header."""
    from flask import g, jsonify, make_response, redirect, request

    @app.before_request
    def _enforce_external_auth():
        if is_exempt_path(request.path):
            return None

        peer_addr = request.environ.get(PEER_ADDR_ENVIRON_KEY, request.remote_addr or "")
        if is_trusted_peer(peer_addr, auth_config.trusted_proxies):
            remote_user = (request.headers.get(auth_config.header) or "").strip()
            if remote_user:
                g.remote_user = remote_user
                return None

        target_url = (
            build_login_redirect_url(auth_config.login_url, request.url)
            if auth_config.login_url
            else ""
        )

        if is_api_or_non_navigation_request(request):
            payload: dict[str, str] = {"error": "Authentication required"}
            if target_url:
                payload["login_url"] = target_url
            resp = jsonify(payload)
            resp.status_code = 401
            resp.headers["Cache-Control"] = "no-store"
            return resp

        if target_url:
            resp = redirect(target_url, code=302)
            resp.headers["Cache-Control"] = "no-store"
            return resp

        resp = make_response(
            "Authentication required. Access this viewer through your configured reverse proxy.",
            401,
        )
        resp.headers["Content-Type"] = "text/plain; charset=utf-8"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.after_request
    def _add_auth_vary_header(response):
        if not is_exempt_path(request.path):
            response.vary.add(auth_config.header)
        return response

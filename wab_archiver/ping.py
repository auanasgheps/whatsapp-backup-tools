"""
Report the outcome of an archive run to a push URL (``--ping-url``).

Meant for scheduled runs: an Uptime Kuma or Healthchecks.io push URL turns a
missing or failure ping into an alert when the archiver fails or never
completes. Only the status and the exit code are sent, never archive data. A
failed ping is logged and never changes the exit code.
"""

import http.client
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 15
_MAX_RETRIES = 2
_RETRY_DELAY_SECONDS = 1.0
_TRANSIENT_4XX_CODES = frozenset({408, 429})


def _build_uptime_kuma_url(url: str, code: int) -> str:
    """Upsert ``status`` and ``msg`` query parameters for Uptime Kuma."""
    status = "up" if code == 0 else "down"
    msg = "OK" if code == 0 else f"wab-archiver exit {code}"
    parts = urllib.parse.urlsplit(url)
    params = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k not in ("status", "msg")
    ]
    params.extend([("status", status), ("msg", msg)])
    query = urllib.parse.urlencode(params)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _build_healthchecks_url(url: str, code: int) -> str:
    """Return *url* on success, or append ``/<exit_code>`` (or ``/fail``) for Healthchecks.io."""
    if code == 0:
        return url
    parts = urllib.parse.urlsplit(url)
    suffix = str(code) if 1 <= code <= 255 else "fail"
    path = f"{parts.path.rstrip('/')}/{suffix}"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


PING_FORMATS = {
    "uptime-kuma": _build_uptime_kuma_url,
    "healthchecks": _build_healthchecks_url,
}


def validate_url(url: str) -> None:
    """Validate that *url* is an ``http`` or ``https`` URL with a host and no whitespace/control chars."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("URL must not contain whitespace or control characters")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme {parts.scheme!r}, expected http or https")
    if not parts.hostname:
        raise ValueError("URL must include a host")


class _HttpOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow HTTP redirects only to validated ``http`` or ``https`` targets."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        try:
            validate_url(resolved)
        except ValueError as exc:
            raise urllib.error.URLError(f"blocked redirect: {exc}") from exc
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _build_http_opener() -> urllib.request.OpenerDirector:
    """Create an opener restricted strictly to HTTP/HTTPS requests and redirects."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _HttpOnlyRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


_OPENER = _build_http_opener()


def _is_permanent_http_error(exc: BaseException) -> bool:
    """Return True for non-retryable 4xx HTTP errors (excluding 408 and 429)."""
    return (
        isinstance(exc, urllib.error.HTTPError)
        and 400 <= exc.code < 500
        and exc.code not in _TRANSIENT_4XX_CODES
    )


def _summarize_error(exc: BaseException) -> str:
    """Return a sanitized error summary that never leaks URLs or push tokens."""
    if isinstance(exc, urllib.error.HTTPError):
        reason = str(exc.reason).strip() if exc.reason else ""
        if reason and "://" not in reason and "/" not in reason:
            return f"HTTP {exc.code} {reason}"
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, BaseException):
            return f"URLError ({type(exc.reason).__name__})"
        return "URLError"
    return type(exc).__name__


def build_url(url: str, code: int, fmt: str) -> str:
    """Format *url* for exit *code* according to *fmt* (``uptime-kuma`` or ``healthchecks``)."""
    validate_url(url)
    builder = PING_FORMATS.get(fmt)
    if builder is None:
        raise ValueError(
            f"unsupported ping format {fmt!r}, expected one of {', '.join(PING_FORMATS)}"
        )
    return builder(url, code)


def send(url: str, code: int, fmt: str, logger: logging.Logger) -> bool:
    """GET the push URL for exit *code*. Returns False (and logs) on any failure."""
    try:
        target = build_url(url, code, fmt)
    except ValueError as e:
        logger.warning(f"Ping to the --ping-url endpoint failed: {e}")
        return False

    for attempt in range(_MAX_RETRIES + 1):
        try:
            with _OPENER.open(target, timeout=TIMEOUT) as r:
                logger.info(f"Ping {'up' if code == 0 else 'down'} sent (HTTP {r.status}).")
            return True
        except (OSError, http.client.HTTPException) as e:
            summary = _summarize_error(e)
            if _is_permanent_http_error(e):
                logger.warning(f"Ping to the --ping-url endpoint failed: {summary}")
                return False
            if attempt < _MAX_RETRIES:
                logger.warning(
                    f"Ping attempt {attempt + 1}/{_MAX_RETRIES + 1} failed ({summary}); retrying..."
                )
                time.sleep(_RETRY_DELAY_SECONDS)
            else:
                logger.warning(f"Ping to the --ping-url endpoint failed: {summary}")
                return False
    return False


def exit_code(exc: BaseException | None) -> int:
    """Exit code a run ends with: 0, a SystemExit code, or 1 for any other error."""
    if exc is None:
        return 0
    if isinstance(exc, SystemExit):
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    return 1

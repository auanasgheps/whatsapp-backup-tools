"""
Report the outcome of an archive run to a push URL (``--ping-url``).

Meant for scheduled runs: an Uptime Kuma or Healthchecks.io push URL turns a
missing or failure ping into an alert when the archiver fails or never
completes. Only the status and the exit code are sent, never archive data. A
failed ping is logged and never changes the exit code.
"""

import http.client
import logging
import urllib.parse
import urllib.request

TIMEOUT = 15


def _build_uptime_kuma_url(url: str, code: int) -> str:
    """Append ``status`` and ``msg`` query parameters for Uptime Kuma."""
    status = "up" if code == 0 else "down"
    msg = "OK" if code == 0 else f"wab-archiver exit {code}"
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{urllib.parse.urlencode({'status': status, 'msg': msg})}"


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
    """Validate that *url* is an ``http`` or ``https`` URL with a host."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme {parts.scheme!r}, expected http or https")
    if not parts.netloc:
        raise ValueError("URL must include a host")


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
        with urllib.request.urlopen(target, timeout=TIMEOUT) as r:
            logger.info(f"Ping {'up' if code == 0 else 'down'} sent (HTTP {r.status}).")
        return True
    except (OSError, ValueError, http.client.HTTPException) as e:
        logger.warning(f"Ping to the --ping-url endpoint failed: {e}")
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

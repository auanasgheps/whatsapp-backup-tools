"""Configuration, endpoint resolution, redirect-safe HTTP openers, and connection probing."""

from __future__ import annotations

import http.client
import json
import sqlite3
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from ..db_cache import validate_endpoint_url
from ..transcription_scheduler import parse_schedule_days

_MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024


class TranscriptionError(RuntimeError):
    """Actionable error raised during STT or LLM cleanup."""

    def __init__(self, message: str, *, is_connection_error: bool = False) -> None:
        super().__init__(message)
        self.is_connection_error = is_connection_error


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate redirect targets and strip Authorization headers across origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Validate redirect target URL against SSRF rules and strip cross-origin auth."""
        err = validate_endpoint_url(newurl)
        if err:
            raise urllib.error.HTTPError(newurl, code, f"Blocked redirect: {err}", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_p = urlparse(req.full_url)
            new_p = urlparse(newurl)
            if (orig_p.scheme.lower(), orig_p.netloc.lower()) != (
                new_p.scheme.lower(),
                new_p.netloc.lower(),
            ):
                new_req.headers.pop("Authorization", None)
                new_req.unredirected_hdrs.pop("Authorization", None)
        return new_req


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects on sensitive POST endpoints."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Block all HTTP redirects on sensitive transcription/cleanup POST endpoints."""
        raise urllib.error.HTTPError(
            newurl,
            code,
            "Redirects are not permitted on transcription/cleanup endpoints",
            headers,
            fp,
        )


_ORIG_URLOPEN = urllib.request.urlopen


def _build_redirect_safe_opener() -> urllib.request.OpenerDirector:
    """Create a urllib opener enforcing SSRF redirect validation."""
    return urllib.request.build_opener(_SafeRedirectHandler())


def _build_no_redirect_opener() -> urllib.request.OpenerDirector:
    """Create a urllib opener that rejects all HTTP redirects."""
    return urllib.request.build_opener(_NoRedirectHandler())


def _open_redirect_safe(req: urllib.request.Request, timeout: int):
    """Open an HTTP request with SSRF-validated redirect handling."""
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _build_redirect_safe_opener().open(req, timeout=timeout)


def _open_no_redirect(req: urllib.request.Request, timeout: int):
    """Open an HTTP request with redirects disabled."""
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _build_no_redirect_opener().open(req, timeout=timeout)


def get_vt_config(cache_conn: sqlite3.Connection) -> dict[str, Any]:
    """Read voice transcription preferences from user_preferences with defaults."""
    rows = cache_conn.execute(
        "SELECT key, value FROM user_preferences WHERE key LIKE 'vt_%'"
    ).fetchall()
    raw = {r["key"]: r["value"] for r in rows}
    try:
        timeout = int(raw.get("vt_timeout") or 300)
    except (ValueError, TypeError):
        timeout = 300
    timeout = max(5, min(3600, timeout))
    return {
        "enabled": raw.get("vt_enabled") == "1",
        "stt_url": (raw.get("vt_stt_url") or "").strip(),
        "stt_api_key": (raw.get("vt_stt_api_key") or "").strip(),
        "stt_model": (raw.get("vt_stt_model") or "").strip(),
        "language": (raw.get("vt_language") or "auto").strip() or "auto",
        "prompt": (raw.get("vt_prompt") or "").strip(),
        "replacements": (raw.get("vt_replacements") or "").strip(),
        "convert_wav": (raw.get("vt_convert_wav") or "auto").strip() or "auto",
        "stream_enabled": raw.get("vt_stream_enabled") == "1",
        "timeout": timeout,
        "cleanup_enabled": raw.get("vt_cleanup_enabled") == "1",
        "llm_url": (raw.get("vt_llm_url") or "").strip(),
        "llm_api_key": (raw.get("vt_llm_api_key") or "").strip(),
        "llm_model": (raw.get("vt_llm_model") or "").strip(),
        "schedule_enabled": raw.get("vt_schedule_enabled") == "1",
        "schedule_start": (raw.get("vt_schedule_start") or "02:00").strip() or "02:00",
        "schedule_end": (raw.get("vt_schedule_end") or "06:00").strip() or "06:00",
        "schedule_days": parse_schedule_days(raw.get("vt_schedule_days")),
    }


def get_chat_vt_prefs(
    cache_conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Read per-chat transcription overrides from chat_transcription_prefs."""
    row = cache_conn.execute(
        "SELECT auto_cleanup, auto_transcribe, language, prompt, replacements "
        "FROM chat_transcription_prefs WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchone()
    if row is None:
        return {
            "auto_cleanup": False,
            "auto_transcribe": False,
            "language": None,
            "prompt": None,
            "replacements": None,
        }
    return {
        "auto_cleanup": bool(row["auto_cleanup"]),
        "auto_transcribe": bool(row["auto_transcribe"]),
        "language": row["language"],
        "prompt": row["prompt"],
        "replacements": row["replacements"],
    }


def resolve_stt_endpoint(raw_url: str) -> str:
    """Resolve base URL or full endpoint URL for STT."""
    url = raw_url.strip().rstrip("/")
    parsed = urlparse(url)
    path = parsed.path or ""
    if not path or path == "/":
        return f"{url}/v1/audio/transcriptions"
    if path.rstrip("/") == "/v1":
        return f"{url}/audio/transcriptions"
    return url


def resolve_llm_endpoint(raw_url: str) -> str:
    """Resolve base URL or full endpoint URL for LLM chat completions."""
    url = raw_url.strip().rstrip("/")
    parsed = urlparse(url)
    path = parsed.path or ""
    if not path or path == "/":
        return f"{url}/v1/chat/completions"
    if path.rstrip("/") == "/v1":
        return f"{url}/chat/completions"
    return url


def _format_connection_error(url: str, exc: Exception) -> str:
    """Format an actionable connection error message, hinting at Docker host routing."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    msg = str(exc)
    if host in ("localhost", "127.0.0.1", "::1") and (
        "refused" in msg.lower() or "10061" in msg or "errno 111" in msg.lower()
    ):
        return (
            f"Connection refused at {url}. If wab_viewer is running inside Docker, "
            "use http://host.docker.internal:<port> instead of localhost."
        )
    return f"Could not reach {url}: {msg}"


def _build_probe_urls(raw_url: str) -> list[str]:
    """Build candidate health/models probe URLs preserving non-endpoint path prefixes."""
    parsed = urlparse(raw_url.strip().rstrip("/"))
    path = parsed.path or ""
    is_inference = path.endswith("/inference")
    for suffix in (
        "/v1/audio/transcriptions",
        "/v1/chat/completions",
        "/inference",
        "/v1",
    ):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    base = f"{parsed.scheme}://{parsed.netloc}{path.rstrip('/')}"
    if is_inference:
        return [f"{base}/health", f"{base}/v1/models"]
    return [f"{base}/v1/models", f"{base}/health"]


def test_endpoint_connection(
    kind: str, raw_url: str, api_key: str, model: str, timeout: int = 10
) -> dict[str, Any]:
    """Probe /v1/models first, then fall back to /health (for whisper.cpp).

    When ``model`` is non-empty and the server lists its models, fail if ``model`` is not listed.
    """
    err = validate_endpoint_url(raw_url)
    if err:
        return {"ok": False, "error": err}
    url = raw_url.strip().rstrip("/")
    if not url:
        return {"ok": False, "error": "Server URL is required"}

    probe_urls = _build_probe_urls(url)

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_err = ""
    for probe_url in probe_urls:
        req = urllib.request.Request(probe_url, headers=headers, method="GET")
        try:
            with _open_redirect_safe(req, min(timeout, 15)) as resp:
                body = resp.read(65536).decode("utf-8", errors="replace").strip()
                models: list[str] = []
                all_model_ids: list[str] = []
                is_models_probe = probe_url.endswith("/v1/models")
                try:
                    data = json.loads(body)
                except json.JSONDecodeError:
                    data = None
                if is_models_probe:
                    if not isinstance(data, (dict, list)):
                        last_err = f"Non-JSON response from {probe_url}"
                        continue
                    if isinstance(data, dict) and isinstance(data.get("data"), list):
                        all_model_ids = [
                            str(m.get("id"))
                            for m in data["data"]
                            if isinstance(m, dict) and m.get("id")
                        ]
                        models = all_model_ids[:20]
                else:
                    lowered = body.lower()
                    if isinstance(data, dict):
                        pass
                    elif lowered.startswith("<") or len(body) > 128:
                        last_err = f"Unexpected non-JSON response from {probe_url}"
                        continue
                wanted_model = model.strip()
                if wanted_model and all_model_ids and wanted_model not in all_model_ids:
                    return {
                        "ok": False,
                        "error": (
                            f"Model '{wanted_model}' not found on server. "
                            f"Available models: {', '.join(all_model_ids)}"
                        ),
                    }
                return {"ok": True, "probed": probe_url, "models": models, "kind": kind}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {
                    "ok": False,
                    "error": f"Authentication failed (HTTP {e.code}) at {probe_url}",
                }
            last_err = f"HTTP {e.code} from {probe_url}"
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
            last_err = _format_connection_error(probe_url, e)
    return {"ok": False, "error": last_err or f"Connection test failed for {url}"}

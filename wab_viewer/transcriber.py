"""External OpenAI-compatible voice note transcription & cleanup engine."""

from __future__ import annotations

import difflib
import http.client
import json
import mimetypes
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from .context import _discover_allowed_media_roots
from .db_cache import validate_endpoint_url
from .fts import (
    delete_transcription_fts_entry,
    effective_transcription_text,
    resolve_old_transcription_fts_text,
)
from .transcription_scheduler import (
    finalize_task_entry,
    is_within_schedule_window,
    parse_schedule_days,
    update_task_progress,
)

if TYPE_CHECKING:
    from .context import ViewerContext

_CONTRACTION_SUFFIXES = frozenset({"'s", "'t", "'re", "'ve", "'ll", "'d", "'m", "n't"})
_ELISION_PREFIXES = frozenset({"l'", "d'", "qu'", "j'", "m'", "t'", "s'", "c'", "n'", "un'"})
_PUNCT_STRIP_RE = re.compile(r"^[^\w]+|[^\w]+$", re.UNICODE)
_MAX_SUBWORD_MERGE = 12
_RESYNC_WINDOW = 6
_MAX_ALIGN_WORD_LEN = 40
_CHUNK_WORD_LIMIT = 1200
_CHUNK_TARGET_WORDS = 900
_CIRCUIT_BREAKER_THRESHOLD = 3
_MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_REPLACEMENT_RULES = 500
_MAX_REPLACEMENT_CHARS = 32768
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_AUDIO_MIME_TYPES: dict[str, str] = {
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".amr": "audio/amr",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}


class TranscriptionError(RuntimeError):
    """Actionable error raised during STT or LLM cleanup."""

    def __init__(self, message: str, *, is_connection_error: bool = False) -> None:
        super().__init__(message)
        self.is_connection_error = is_connection_error


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate redirect targets and strip Authorization headers across origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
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
        raise urllib.error.HTTPError(
            newurl,
            code,
            "Redirects are not permitted on transcription/cleanup endpoints",
            headers,
            fp,
        )


_ORIG_URLOPEN = urllib.request.urlopen


def _open_redirect_safe(req: urllib.request.Request, timeout: int):
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _build_redirect_safe_opener().open(req, timeout=timeout)


def _open_no_redirect(req: urllib.request.Request, timeout: int):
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


def _build_redirect_safe_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_SafeRedirectHandler())


def _build_no_redirect_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirectHandler())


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


def _build_multipart_body(
    fields: list[tuple[str, str]],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> tuple[bytes, str]:
    boundary = f"----WABViewerBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, val in fields:
        parts.append(f"--{boundary}\r\n".encode("ascii"))
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(val.encode("utf-8"))
        parts.append(b"\r\n")

    safe_name = filename.replace('"', "_")
    parts.append(f"--{boundary}\r\n".encode("ascii"))
    parts.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode()
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("ascii"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def normalize_words(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize word tokens, merge split contractions, and enforce monotonic bounds."""
    merged: list[dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        w = str(item.get("w") if "w" in item else item.get("word", "")).strip()
        if not w:
            continue
        raw_s = item.get("s") if "s" in item else item.get("start")
        raw_e = item.get("e") if "e" in item else item.get("end")
        try:
            s = max(0.0, float(raw_s if raw_s is not None else 0.0))
            e = max(s, float(raw_e if raw_e is not None else s))
        except (ValueError, TypeError):
            continue
        w_norm = w.replace("\u2019", "'").lower()
        prev_elision = (
            bool(merged) and merged[-1]["w"].replace("\u2019", "'").lower() in _ELISION_PREFIXES
        )
        if merged and (
            prev_elision
            or w_norm in _CONTRACTION_SUFFIXES
            or (w_norm.startswith("'") and len(w_norm) <= 4)
            or w in {".", ",", "!", "?", ";", ":"}
        ):
            merged[-1]["w"] = merged[-1]["w"] + w
            merged[-1]["e"] = max(merged[-1]["e"], e)
        else:
            merged.append({"w": w, "s": s, "e": e})

    prev_s = 0.0
    out: list[dict[str, Any]] = []
    for tok in merged:
        s = round(max(prev_s, tok["s"]), 3)
        e = round(max(s, tok["e"]), 3)
        prev_s = s
        out.append({"w": tok["w"], "s": s, "e": e})
    return out


def _extract_word_tokens(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract stripped word tokens alongside leading-whitespace flags and numeric bounds."""
    tokens: list[dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        raw_str = str(item.get("w") if "w" in item else item.get("word", ""))
        w = raw_str.strip()
        if not w:
            continue
        raw_s = item.get("s") if "s" in item else item.get("start")
        raw_e = item.get("e") if "e" in item else item.get("end")
        try:
            s = max(0.0, float(raw_s if raw_s is not None else 0.0))
            e = max(s, float(raw_e if raw_e is not None else s))
        except (ValueError, TypeError):
            continue
        tokens.append({"w": w, "s": s, "e": e, "lead_ws": raw_str != raw_str.lstrip()})
    return tokens


def _has_leading_space_boundaries(tokens: list[dict[str, Any]]) -> bool:
    """Return True when tokens after index 0 mix leading-space starts and bare continuations."""
    if len(tokens) < 2:
        return False
    tail = tokens[1:]
    return any(t["lead_ws"] for t in tail) and any(not t["lead_ws"] for t in tail)


def _merge_by_leading_space(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge continuation tokens lacking leading whitespace into the preceding word."""
    if not tokens:
        return []
    merged: list[dict[str, Any]] = [{"w": tokens[0]["w"], "s": tokens[0]["s"], "e": tokens[0]["e"]}]
    for tok in tokens[1:]:
        if not tok["lead_ws"]:
            merged[-1]["w"] += tok["w"]
            merged[-1]["e"] = max(merged[-1]["e"], tok["e"])
        else:
            merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
    return merged


def _compare_token_key(text: str) -> str:
    return text.replace("\u2019", "'").lower()


def _strip_edge_punct(text: str) -> str:
    return _PUNCT_STRIP_RE.sub("", text)


def _match_subword_span(tokens: list[dict[str, Any]], start_idx: int, target: str) -> int | None:
    """Return token count >= 1 starting at start_idx that reconstructs target, or None."""
    if start_idx >= len(tokens) or len(target) > _MAX_ALIGN_WORD_LEN:
        return None
    if " " in tokens[start_idx]["w"]:
        return None

    target_key = _compare_token_key(target)
    target_bare = _strip_edge_punct(target_key)
    combined_key = ""
    limit = min(_MAX_SUBWORD_MERGE, len(tokens) - start_idx)

    for k in range(1, limit + 1):
        piece = tokens[start_idx + k - 1]["w"]
        if k > 1 and " " in piece:
            break
        combined_key += _compare_token_key(piece)
        if combined_key == target_key:
            return k

        combined_bare = _strip_edge_punct(combined_key)
        if target_bare and combined_bare == target_bare:
            if start_idx + k < len(tokens):
                next_key = _compare_token_key(tokens[start_idx + k]["w"])
                if target_key.startswith(combined_key + next_key):
                    continue
            return k

        is_exact_prefix = target_key.startswith(combined_key)
        is_bare_prefix = bool(target_bare) and target_bare.startswith(combined_bare)
        if not is_exact_prefix and not is_bare_prefix:
            break

    return None


def _find_resync_offsets(
    tokens: list[dict[str, Any]],
    tok_idx: int,
    target_words: list[str],
    word_idx: int,
) -> tuple[int, int] | None:
    """Find smallest (di, dj) within _RESYNC_WINDOW where tokens and target_words realign."""
    max_di = min(_RESYNC_WINDOW, len(tokens) - tok_idx - 1)
    max_dj = min(_RESYNC_WINDOW, len(target_words) - word_idx - 1)
    if max_di < 0 or max_dj < 0:
        return None
    for dist in range(1, max_di + max_dj + 1):
        for di in range(0, min(dist, max_di) + 1):
            dj = dist - di
            if dj > max_dj:
                continue
            if _match_subword_span(tokens, tok_idx + di, target_words[word_idx + dj]) is not None:
                return di, dj
    return None


def _merge_subword_tokens(raw_words: list[dict[str, Any]], raw_text: str) -> list[dict[str, Any]]:
    """Reconstruct whole words from BPE subword tokens using raw_text or leading spaces."""
    tokens = _extract_word_tokens(raw_words)
    if not tokens:
        return []

    use_lead_ws = _has_leading_space_boundaries(tokens)
    target_words = raw_text.split() if raw_text else []
    if not target_words:
        if use_lead_ws:
            return _merge_by_leading_space(tokens)
        return [{"w": t["w"], "s": t["s"], "e": t["e"]} for t in tokens]

    merged: list[dict[str, Any]] = []
    i = 0
    j = 0
    while i < len(tokens) and j < len(target_words):
        tok = tokens[i]
        if " " in tok["w"]:
            parts = tok["w"].split()
            if j + len(parts) <= len(target_words) and [
                _strip_edge_punct(_compare_token_key(p)) for p in parts
            ] == [
                _strip_edge_punct(_compare_token_key(tw)) for tw in target_words[j : j + len(parts)]
            ]:
                merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
                i += 1
                j += len(parts)
                continue

        span = _match_subword_span(tokens, i, target_words[j])
        if span is not None:
            group = tokens[i : i + span]
            merged.append(
                {
                    "w": "".join(g["w"] for g in group),
                    "s": group[0]["s"],
                    "e": group[-1]["e"],
                }
            )
            i += span
            j += 1
            continue

        resync = _find_resync_offsets(tokens, i, target_words, j)
        if resync is not None:
            di, dj = resync
            if di > 0:
                skipped = tokens[i : i + di]
                if use_lead_ws:
                    merged.extend(_merge_by_leading_space(skipped))
                else:
                    merged.extend({"w": t["w"], "s": t["s"], "e": t["e"]} for t in skipped)
            i += di
            j += dj
            continue

        merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
        i += 1
        j += 1

    if i < len(tokens):
        tail = tokens[i:]
        if use_lead_ws:
            merged.extend(_merge_by_leading_space(tail))
        else:
            merged.extend({"w": t["w"], "s": t["s"], "e": t["e"]} for t in tail)

    return merged


def _finalize_word_tokens(
    raw_items: list[dict[str, Any]], raw_text: str
) -> tuple[str, list[dict[str, Any]], str] | None:
    """Merge subword tokens, normalize contractions/bounds, and synthesize text if missing."""
    merged = _merge_subword_tokens(raw_items, raw_text)
    words = normalize_words(merged)
    if not words:
        return None
    final_text = raw_text or " ".join(w["w"] for w in words)
    return final_text, words, "word"


def parse_stt_response(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str]:
    """Parse OpenAI verbose_json / whisper.cpp STT response into (text, words, timing_kind)."""
    raw_text = str(payload.get("text") or "").strip()

    # 1. Top-level words
    top_words = payload.get("words")
    if isinstance(top_words, list) and top_words:
        result = _finalize_word_tokens(top_words, raw_text)
        if result is not None:
            return result

    # 2. Nested segments[*].words
    segments = payload.get("segments")
    if isinstance(segments, list) and segments:
        nested: list[dict[str, Any]] = []
        for seg in segments:
            if isinstance(seg, dict) and isinstance(seg.get("words"), list):
                nested.extend(seg["words"])
        if nested:
            result = _finalize_word_tokens(nested, raw_text)
            if result is not None:
                return result

        # 3. Segment-level fallback
        seg_words: list[dict[str, Any]] = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            seg_text = str(seg.get("text") or "").strip()
            if not seg_text:
                continue
            try:
                s = max(0.0, float(seg.get("start", 0.0)))
                e = max(s, float(seg.get("end", s)))
            except (ValueError, TypeError):
                continue
            seg_words.append({"w": seg_text, "s": s, "e": e})
        if seg_words:
            norm_segs = normalize_words(seg_words)
            if not raw_text:
                raw_text = " ".join(w["w"] for w in norm_segs)
            return raw_text, norm_segs, "segment"

    return raw_text, [], "none"


def _validate_replacement_template(pat: re.Pattern[str], dst: str) -> None:
    """Validate that replacement template dst is valid for pat's capturing groups."""
    if pat.groups > 100:
        return
    idx_to_name = {idx: name for name, idx in pat.groupindex.items()}
    dummy_parts = [
        f"(?P<{idx_to_name[i]}>)" if i in idx_to_name else "()" for i in range(1, pat.groups + 1)
    ]
    re.compile("".join(dummy_parts)).sub(dst, "")


def parse_replacement_rules(raw_rules: str) -> list[tuple[re.Pattern[str], str]]:
    """Parse and compile newline-separated 'from -> to' or 're:pattern -> to' rules."""
    if not raw_rules or not raw_rules.strip():
        return []
    if len(raw_rules) > _MAX_REPLACEMENT_CHARS:
        raise ValueError(
            f"Replacement rules exceed maximum length of {_MAX_REPLACEMENT_CHARS} characters"
        )
    compiled: list[tuple[re.Pattern[str], str]] = []
    for line_no, raw_line in enumerate(raw_rules.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "->" not in line:
            raise ValueError(f"Line {line_no}: expected 'pattern -> replacement'")
        left, right = line.split("->", 1)
        src = left.strip()
        dst = right.strip()
        if not src:
            raise ValueError(f"Line {line_no}: pattern before '->' cannot be empty")
        if len(compiled) >= _MAX_REPLACEMENT_RULES:
            raise ValueError(f"Too many replacement rules (maximum {_MAX_REPLACEMENT_RULES})")
        if src.startswith("re:"):
            pattern_str = src[3:].strip()
            if not pattern_str:
                raise ValueError(f"Line {line_no}: regex pattern after 're:' cannot be empty")
            try:
                pat = re.compile(pattern_str)
            except re.error as e:
                raise ValueError(f"Line {line_no}: invalid regex ({e})") from e
        else:
            escaped = re.escape(src)
            if re.match(r"^\w", src):
                escaped = rf"\b{escaped}"
            if re.search(r"\w$", src):
                escaped = rf"{escaped}\b"
            pat = re.compile(escaped, re.IGNORECASE)
        try:
            _validate_replacement_template(pat, dst)
        except (re.error, IndexError) as e:
            raise ValueError(f"Line {line_no}: invalid replacement template ({e})") from e
        compiled.append((pat, dst))
    return compiled


def apply_replacement_rules(text: str, rules: list[tuple[re.Pattern[str], str]]) -> str:
    """Apply compiled deterministic replacement rules sequentially to text."""
    if not text or not rules:
        return text
    result = text
    for pat, dst in rules:
        try:
            result = pat.sub(dst, result)
        except (re.error, IndexError) as e:
            raise ValueError(f"Invalid replacement template {dst!r}: {e}") from e
    if result != text:
        result = re.sub(r" {2,}", " ", result).strip()
    return result


def _apply_rules_or_raise(text: str, rules: list[tuple[re.Pattern[str], str]]) -> str:
    """Apply replacement rules, translating template errors into TranscriptionError."""
    try:
        return apply_replacement_rules(text, rules)
    except ValueError as e:
        raise TranscriptionError(f"Invalid replacement rule: {e}") from e


def _load_effective_replacement_rules(
    cfg: dict[str, Any], chat_prefs: dict[str, Any]
) -> list[tuple[re.Pattern[str], str]]:
    """Compile global rules followed by per-chat override rules."""
    rules: list[tuple[re.Pattern[str], str]] = []
    for raw_rules in (cfg.get("replacements") or "", chat_prefs.get("replacements") or ""):
        if raw_rules.strip():
            try:
                rules.extend(parse_replacement_rules(raw_rules))
            except ValueError as e:
                raise TranscriptionError(f"Invalid replacement rule: {e}") from e
    return rules


def _trailing_repetition_cut_index(text: str) -> int | None:
    """Return word start index of a trailing n-gram repetition loop, or None."""
    words = text.split()
    n_tok = len(words)
    if n_tok < 16:
        return None
    norm = [t.lower().strip(".,!?;:\"'()[]{}") for t in words]
    for n in range(1, 7):
        threshold = 8 if n == 1 else 6
        if n_tok < n * threshold:
            continue
        gram = tuple(norm[n_tok - n :])
        if not any(gram):
            continue
        streak = 1
        pos = n_tok - n
        while pos - n >= 0 and tuple(norm[pos - n : pos]) == gram:
            streak += 1
            pos -= n
        if streak >= threshold:
            return pos
    return None


def strip_hallucinated_tail(text: str) -> str:
    """Trim a trailing Whisper repetition loop while preserving legitimate speech before it."""
    cut = _trailing_repetition_cut_index(text)
    if cut is not None and cut >= 6:
        return " ".join(text.split()[:cut])
    return text


def is_hallucinated_repetition(text: str) -> bool:
    """Detect extreme Whisper silence-hallucination repetition loops."""
    tokens = [t.lower() for t in re.findall(r"\b\w+\b", text)]
    n_tok = len(tokens)
    if n_tok < 20:
        return False

    if len(set(tokens)) / n_tok < 0.15 and n_tok >= 30:
        return True

    for n in range(1, 7):
        if n_tok < n * 6:
            continue
        streak = 1
        prev_gram = tuple(tokens[:n])
        i = n
        while i + n <= n_tok:
            gram = tuple(tokens[i : i + n])
            if gram == prev_gram:
                streak += 1
                threshold = 8 if n == 1 else 6
                if streak >= threshold:
                    return True
            else:
                prev_gram = gram
                streak = 1
            i += n
    return False


def _norm_token(tok: str) -> str:
    return _PUNCT_STRIP_RE.sub("", tok.lower())


def _expand_segment_tokens(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand multi-word segment entries into proportional per-word timings."""
    if not any(" " in str(w.get("w") or "") for w in raw_words):
        return raw_words
    expanded: list[dict[str, Any]] = []
    for entry in raw_words:
        text = str(entry.get("w") or "").strip()
        if not text:
            continue
        s = float(entry.get("s", 0.0))
        e = max(s, float(entry.get("e", s)))
        parts = text.split()
        if len(parts) <= 1:
            expanded.append({"w": text, "s": s, "e": e})
            continue
        weights = [max(1, len(p)) for p in parts]
        total_weight = sum(weights)
        dur = e - s
        cur_s = s
        for part, wt in zip(parts, weights, strict=True):
            frac = wt / total_weight
            cur_e = round(cur_s + dur * frac, 3)
            expanded.append({"w": part, "s": round(cur_s, 3), "e": max(round(cur_s, 3), cur_e)})
            cur_s = cur_e
    return expanded


def align_cleaned_words(raw_words: list[dict[str, Any]], cleaned_text: str) -> list[dict[str, Any]]:
    """Align timestamps from raw_words onto cleaned_text via difflib.SequenceMatcher."""
    cleaned_tokens = cleaned_text.split()
    if not raw_words or not cleaned_tokens:
        return []

    expanded_raw = _expand_segment_tokens(raw_words)
    raw_norm = [_norm_token(w["w"]) for w in expanded_raw]
    clean_norm = [_norm_token(t) for t in cleaned_tokens]

    matcher = difflib.SequenceMatcher(None, raw_norm, clean_norm, autojunk=False)
    aligned: list[dict[str, Any]] = [{"w": tok, "s": 0.0, "e": 0.0} for tok in cleaned_tokens]

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(j2 - j1):
                rw = expanded_raw[i1 + offset]
                aligned[j1 + offset]["s"] = rw["s"]
                aligned[j1 + offset]["e"] = rw["e"]
        elif tag in ("replace", "insert") and j2 > j1:
            if i1 > 0:
                span_start = expanded_raw[i1 - 1]["e"]
            elif i1 < len(expanded_raw):
                span_start = expanded_raw[i1]["s"]
            else:
                span_start = 0.0

            if i2 < len(expanded_raw):
                span_end = expanded_raw[i2]["s"]
            elif i2 > 0:
                span_end = expanded_raw[i2 - 1]["e"]
            else:
                span_end = span_start

            span_end = max(span_start, span_end)
            count = j2 - j1
            step = (span_end - span_start) / count if count > 0 else 0.0
            for k in range(count):
                ws = span_start + k * step
                we = span_start + (k + 1) * step
                aligned[j1 + k]["s"] = ws
                aligned[j1 + k]["e"] = max(ws, we)

    prev_s = 0.0
    for item in aligned:
        s = round(max(prev_s, item["s"]), 3)
        e = round(max(s, item["e"]), 3)
        prev_s = s
        item["s"] = s
        item["e"] = e
    return aligned


_MAX_CACHED_ENDPOINTS = 256
_WAV_ONLY_ENDPOINTS: set[str] = set()
_WAV_ONLY_LOCK = threading.Lock()
_NON_STREAMING_ENDPOINTS: set[str] = set()
_NON_STREAMING_LOCK = threading.Lock()


def _is_wav_only_endpoint(endpoint: str) -> bool:
    with _WAV_ONLY_LOCK:
        return endpoint in _WAV_ONLY_ENDPOINTS


def _mark_wav_only_endpoint(endpoint: str) -> None:
    with _WAV_ONLY_LOCK:
        if len(_WAV_ONLY_ENDPOINTS) >= _MAX_CACHED_ENDPOINTS:
            _WAV_ONLY_ENDPOINTS.clear()
        _WAV_ONLY_ENDPOINTS.add(endpoint)


def _is_non_streaming_endpoint(endpoint: str) -> bool:
    with _NON_STREAMING_LOCK:
        return endpoint in _NON_STREAMING_ENDPOINTS


def _mark_non_streaming_endpoint(endpoint: str) -> None:
    with _NON_STREAMING_LOCK:
        if len(_NON_STREAMING_ENDPOINTS) >= _MAX_CACHED_ENDPOINTS:
            _NON_STREAMING_ENDPOINTS.clear()
        _NON_STREAMING_ENDPOINTS.add(endpoint)


def convert_audio_to_wav(audio_path: Path, timeout: int) -> bytes:
    """Transcode a non-WAV audio file to 16 kHz mono 16-bit PCM WAV via ffmpeg."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise TranscriptionError(
            "ffmpeg was not found on PATH; install ffmpeg to convert non-WAV audio for this STT server"
        )
    conv_timeout = max(15, min(timeout, 120))
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": conv_timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryDirectory(prefix="wab_vt_") as tmp_dir:
        wav_path = Path(tmp_dir) / f"{audio_path.stem}.wav"
        cmd = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(audio_path),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ]
        try:
            proc = subprocess.run(cmd, **kwargs)
        except subprocess.TimeoutExpired as e:
            raise TranscriptionError(
                f"ffmpeg timed out converting {audio_path.name} to WAV after {conv_timeout}s"
            ) from e
        except OSError as e:
            raise TranscriptionError(f"Failed to run ffmpeg for {audio_path.name}: {e}") from e
        if proc.returncode != 0:
            err_detail = (proc.stderr or "").strip()[:300]
            raise TranscriptionError(
                f"ffmpeg failed converting {audio_path.name} to WAV (exit {proc.returncode})"
                + (f": {err_detail}" if err_detail else "")
            )
        if not wav_path.is_file() or wav_path.stat().st_size <= 44:
            raise TranscriptionError(f"ffmpeg produced an empty WAV file for {audio_path.name}")
        return wav_path.read_bytes()


def _safe_float(val: Any, default: float) -> float:
    """Parse val as a finite float, returning default on invalid or non-finite values."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return num


def _iter_sse_events(resp: Any) -> Iterator[tuple[str, str]]:
    """Yield (event_name, data_str) pairs from an HTTP text/event-stream response."""
    total_bytes = 0
    event_name = ""
    data_lines: list[str] = []

    def _read_lines() -> Iterator[bytes]:
        if hasattr(resp, "readline"):
            pending = bytearray()
            while True:
                chunk = resp.readline(65536)
                if not chunk:
                    if pending:
                        yield bytes(pending)
                    break
                if total_bytes + len(pending) + len(chunk) > _MAX_HTTP_RESPONSE_BYTES:
                    raise TranscriptionError("STT streaming response exceeded 16 MiB limit")
                pending.extend(chunk)
                while True:
                    nl_pos = pending.find(b"\n")
                    if nl_pos == -1:
                        break
                    yield bytes(pending[: nl_pos + 1])
                    del pending[: nl_pos + 1]
            return
        raw_all = resp.read(_MAX_HTTP_RESPONSE_BYTES + 1)
        if raw_all:
            yield from raw_all.splitlines(keepends=True)

    for raw_line in _read_lines():
        total_bytes += len(raw_line)
        if total_bytes > _MAX_HTTP_RESPONSE_BYTES:
            raise TranscriptionError("STT streaming response exceeded 16 MiB limit")
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
                event_name = ""
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event_name = value.strip()
        elif field == "data":
            data_lines.append(value)

    if data_lines:
        yield event_name, "\n".join(data_lines)


def _format_sse_error(err_obj: Any, fallback: str) -> str:
    """Extract a readable error message from an SSE error payload."""
    if isinstance(err_obj, dict):
        msg = err_obj.get("message") or err_obj.get("detail") or err_obj.get("error")
        if msg:
            return str(msg)
    elif err_obj:
        return str(err_obj)
    return fallback


def _consume_stt_sse_stream(
    resp: Any,
    on_text_chunk: Callable[[str], None] | None,
) -> dict[str, Any]:
    """Consume an OpenAI/Speaches STT SSE stream and return an assembled payload dict."""
    delta_parts: list[str] = []
    chunk_texts: list[str] = []
    chunk_segments: list[dict[str, Any]] = []
    chunk_words: list[dict[str, Any]] = []
    last_seg_end = -1.0
    last_snapshot_text = ""
    final_payload: dict[str, Any] | None = None
    last_emitted = ""

    def _emit_if_changed(text: str) -> None:
        nonlocal last_emitted
        cleaned = text.strip()
        if cleaned and cleaned != last_emitted:
            last_emitted = cleaned
            if on_text_chunk is not None:
                on_text_chunk(cleaned)

    def _current_chunk_text() -> str:
        if chunk_texts == [last_snapshot_text] and last_snapshot_text:
            return last_snapshot_text
        return " ".join(p.strip() for p in chunk_texts if p.strip())

    for event_name, raw_data in _iter_sse_events(resp):
        stripped = raw_data.strip()
        if not stripped or stripped == "[DONE]":
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as e:
            if event_name == "error":
                raise TranscriptionError(f"STT streaming error: {stripped[:300]}") from e
            continue

        if not isinstance(payload, dict):
            continue
        if event_name == "error" or "error" in payload:
            msg = _format_sse_error(payload.get("error"), stripped[:300])
            raise TranscriptionError(f"STT server streaming error: {msg}")

        ev_type = str(payload.get("type") or event_name or "").strip()
        if ev_type == "transcript.text.delta" or (
            isinstance(payload.get("delta"), str) and ev_type != "transcript.text.done"
        ):
            delta_parts.append(str(payload.get("delta") or ""))
            _emit_if_changed("".join(delta_parts))
            continue

        if ev_type == "transcript.text.done":
            final_payload = payload
            done_text = str(payload.get("text") or "").strip()
            if done_text:
                _emit_if_changed(done_text)
            continue

        segs = payload.get("segments")
        words = payload.get("words")
        chunk_text = str(payload.get("text") or "")

        if isinstance(segs, list) and segs:
            dict_segs = [s for s in segs if isinstance(s, dict)]
            if dict_segs:
                first_s = _safe_float(dict_segs[0].get("start"), 0.0)
                last_e = _safe_float(dict_segs[-1].get("end"), first_s)
                is_cumulative = (
                    last_seg_end >= 0.0
                    and first_s < max(0.0, last_seg_end - 0.15)
                    and len(dict_segs) >= len(chunk_segments)
                )
                if is_cumulative:
                    chunk_segments = dict_segs
                    chunk_words = (
                        [w for w in words if isinstance(w, dict)] if isinstance(words, list) else []
                    )
                    last_snapshot_text = chunk_text
                    chunk_texts = [chunk_text] if chunk_text else []
                    last_seg_end = max(
                        (_safe_float(s.get("end"), 0.0) for s in dict_segs),
                        default=last_seg_end,
                    )
                else:
                    chunk_segments.extend(dict_segs)
                    if isinstance(words, list):
                        chunk_words.extend(w for w in words if isinstance(w, dict))
                    last_seg_end = max(last_seg_end, last_e)
                    seg_piece = chunk_text or " ".join(
                        str(s.get("text") or "").strip() for s in dict_segs
                    )
                    if seg_piece.strip():
                        chunk_texts.append(seg_piece.strip())
                _emit_if_changed(_current_chunk_text())
                continue

        if chunk_text:
            if (
                last_snapshot_text
                and chunk_text.startswith(last_snapshot_text)
                and len(chunk_text) >= len(last_snapshot_text)
            ):
                last_snapshot_text = chunk_text
                chunk_texts = [chunk_text]
            else:
                chunk_texts.append(chunk_text)
            _emit_if_changed(_current_chunk_text())

    if final_payload is not None:
        return final_payload
    if delta_parts:
        return {
            "text": "".join(delta_parts).strip(),
            "segments": chunk_segments,
            "words": chunk_words,
        }
    return {
        "text": _current_chunk_text().strip(),
        "segments": chunk_segments,
        "words": chunk_words,
    }


def _post_stt_multipart(
    endpoint: str,
    api_key: str,
    model: str,
    language: str,
    prompt: str,
    timeout: int,
    upload_name: str,
    file_bytes: bytes,
    ctype: str,
    *,
    stream: bool = False,
    on_text_chunk: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """POST multipart audio payload to /v1/audio/transcriptions and return parsed payload dict."""
    fields: list[tuple[str, str]] = [
        ("model", model.strip() or "whisper-1"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
        ("vad_filter", "true"),
    ]
    if stream:
        fields.append(("stream", "true"))
    if language and language != "auto":
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt))

    body, content_type = _build_multipart_body(fields, "file", upload_name, file_bytes, ctype)
    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
        "Accept": "text/event-stream, application/json" if stream else "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with _open_no_redirect(req, timeout) as resp:
        resp_headers = getattr(resp, "headers", None)
        ctype_hdr = str(resp_headers.get("Content-Type") or "").lower() if resp_headers else ""
        if stream and "text/event-stream" in ctype_hdr:
            return _consume_stt_sse_stream(resp, on_text_chunk)
        resp_body = resp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")

    try:
        payload = json.loads(resp_body)
    except json.JSONDecodeError as e:
        raise TranscriptionError(f"Invalid JSON from STT server: {e}") from e
    if not isinstance(payload, dict):
        raise TranscriptionError("Unexpected non-object JSON response from STT server")
    return payload


def call_stt_api(
    audio_path: Path,
    stt_url: str,
    api_key: str,
    model: str,
    language: str,
    prompt: str,
    timeout: int,
    *,
    convert_wav: str = "auto",
    stream: bool = False,
    on_text_chunk: Callable[[str], None] | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Send audio file to OpenAI-compatible /v1/audio/transcriptions endpoint."""
    err = validate_endpoint_url(stt_url)
    if err:
        raise TranscriptionError(err)
    endpoint = resolve_stt_endpoint(stt_url)
    if not audio_path.is_file():
        raise TranscriptionError(f"Audio file not found: {audio_path}")

    ext = audio_path.suffix.lower()
    mode = convert_wav if convert_wav in ("off", "auto", "always") else "auto"
    should_preconvert = ext != ".wav" and (
        mode == "always" or (mode == "auto" and _is_wav_only_endpoint(endpoint))
    )

    if should_preconvert:
        file_bytes = convert_audio_to_wav(audio_path, timeout)
        upload_name = f"{audio_path.stem}.wav"
        ctype = "audio/wav"
        converted = True
    else:
        try:
            file_bytes = audio_path.read_bytes()
        except OSError as e:
            raise TranscriptionError(f"Could not read audio file {audio_path.name}: {e}") from e
        if not file_bytes:
            raise TranscriptionError("Audio file is empty (0 bytes)")
        upload_name = audio_path.name
        ctype = _AUDIO_MIME_TYPES.get(ext)
        if not ctype:
            ctype, _ = mimetypes.guess_type(str(audio_path))
        if not ctype:
            ctype = "application/octet-stream"
        converted = False

    use_stream = bool(stream) and not _is_non_streaming_endpoint(endpoint)

    def _read_http_err_detail(err_exc: urllib.error.HTTPError) -> str:
        try:
            return err_exc.read(65536).decode("utf-8", errors="replace")[:300]
        except Exception:
            return ""

    payload: dict[str, Any] = {}
    try:
        payload = _post_stt_multipart(
            endpoint,
            api_key,
            model,
            language,
            prompt,
            timeout,
            upload_name,
            file_bytes,
            ctype,
            stream=use_stream,
            on_text_chunk=on_text_chunk,
        )
    except urllib.error.HTTPError as e:
        detail = _read_http_err_detail(e)
        can_wav_retry = (
            e.code in (400, 415)
            and mode == "auto"
            and not converted
            and ext != ".wav"
            and bool(shutil.which("ffmpeg"))
        )
        # If the server explicitly rejected `stream`, retry without stream before transcoding.
        if (
            use_stream
            and e.code in (400, 422)
            and ("stream" in detail.lower() or not can_wav_retry)
        ):
            try:
                payload = _post_stt_multipart(
                    endpoint,
                    api_key,
                    model,
                    language,
                    prompt,
                    timeout,
                    upload_name,
                    file_bytes,
                    ctype,
                    stream=False,
                    on_text_chunk=None,
                )
            except urllib.error.HTTPError as retry_err:
                e = retry_err
                detail = _read_http_err_detail(retry_err)
                can_wav_retry = (
                    e.code in (400, 415)
                    and mode == "auto"
                    and not converted
                    and ext != ".wav"
                    and bool(shutil.which("ffmpeg"))
                )
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                OSError,
                TimeoutError,
            ) as retry_conn_err:
                raise TranscriptionError(
                    _format_connection_error(endpoint, retry_conn_err), is_connection_error=True
                ) from retry_conn_err
            else:
                _mark_non_streaming_endpoint(endpoint)
                e = None
                can_wav_retry = False

        if e is not None and can_wav_retry:
            wav_bytes = convert_audio_to_wav(audio_path, timeout)
            wav_name = f"{audio_path.stem}.wav"
            try:
                payload = _post_stt_multipart(
                    endpoint,
                    api_key,
                    model,
                    language,
                    prompt,
                    timeout,
                    wav_name,
                    wav_bytes,
                    "audio/wav",
                    stream=use_stream,
                    on_text_chunk=on_text_chunk,
                )
            except urllib.error.HTTPError as retry_err:
                e = retry_err
                detail = _read_http_err_detail(retry_err)
                if use_stream and retry_err.code in (400, 422):
                    try:
                        payload = _post_stt_multipart(
                            endpoint,
                            api_key,
                            model,
                            language,
                            prompt,
                            timeout,
                            wav_name,
                            wav_bytes,
                            "audio/wav",
                            stream=False,
                            on_text_chunk=None,
                        )
                    except urllib.error.HTTPError as retry2_err:
                        e = retry2_err
                        detail = _read_http_err_detail(retry2_err)
                    except (
                        urllib.error.URLError,
                        http.client.HTTPException,
                        OSError,
                        TimeoutError,
                    ) as retry2_conn_err:
                        raise TranscriptionError(
                            _format_connection_error(endpoint, retry2_conn_err),
                            is_connection_error=True,
                        ) from retry2_conn_err
                    else:
                        _mark_non_streaming_endpoint(endpoint)
                        _mark_wav_only_endpoint(endpoint)
                        e = None
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                OSError,
                TimeoutError,
            ) as retry_conn_err:
                raise TranscriptionError(
                    _format_connection_error(endpoint, retry_conn_err), is_connection_error=True
                ) from retry_conn_err
            else:
                _mark_wav_only_endpoint(endpoint)
                e = None
        if e is not None:
            if e.code in (400, 415):
                opus_hint = ""
                if ext in (".opus", ".ogg", ".oga"):
                    if shutil.which("ffmpeg"):
                        opus_hint = " For .opus/.ogg voice notes, use Speaches or whisper.cpp built with WHISPER_FFMPEG=ON."
                    else:
                        opus_hint = (
                            " Install ffmpeg on PATH for automatic WAV conversion, or use Speaches"
                            " or whisper.cpp built with WHISPER_FFMPEG=ON."
                        )
                raise TranscriptionError(
                    f"STT server rejected {audio_path.suffix} audio (HTTP {e.code}): {detail}.{opus_hint}"
                ) from e
            is_conn = e.code >= 500 or e.code in (401, 403, 404)
            raise TranscriptionError(
                f"STT server returned HTTP {e.code}: {detail}",
                is_connection_error=is_conn,
            ) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
        raise TranscriptionError(
            _format_connection_error(endpoint, e), is_connection_error=True
        ) from e

    raw_text, words, timing_kind = parse_stt_response(payload)
    if raw_text:
        trimmed = strip_hallucinated_tail(raw_text)
        if trimmed != raw_text:
            raw_text = trimmed
            if timing_kind == "word":
                words = words[: len(trimmed.split())]
        if is_hallucinated_repetition(raw_text):
            raise TranscriptionError(
                "STT server produced a repetition loop "
                "(try a larger model or set the chat language explicitly)"
            )
    return raw_text, words, timing_kind


def _is_sentence_end(token: str) -> bool:
    stripped = token.rstrip("\"'”’)]}")
    return stripped.endswith((".", "!", "?", "。", "！", "？"))


def _split_text_for_cleanup(raw_text: str, raw_words: list[dict[str, Any]] | None) -> list[str]:
    """Split long transcripts (> ~1200 words) on pause or sentence boundaries, with a hard cap."""
    words_list = raw_text.split()
    if len(words_list) <= _CHUNK_WORD_LIMIT:
        return [raw_text]

    if raw_words and len(raw_words) > _CHUNK_WORD_LIMIT:
        chunks: list[str] = []
        current: list[str] = []
        for idx, tok in enumerate(raw_words):
            current.append(tok["w"])
            gap = raw_words[idx + 1]["s"] - tok["e"] if idx + 1 < len(raw_words) else 0.0
            if len(current) >= _CHUNK_WORD_LIMIT or (
                len(current) >= _CHUNK_TARGET_WORDS and (gap >= 0.8 or _is_sentence_end(tok["w"]))
            ):
                chunks.append(" ".join(current))
                current = []
        if current:
            chunks.append(" ".join(current))
        if chunks:
            return chunks

    chunks = []
    cur: list[str] = []
    for w in words_list:
        cur.append(w)
        if len(cur) >= _CHUNK_WORD_LIMIT or (
            len(cur) >= _CHUNK_TARGET_WORDS and _is_sentence_end(w)
        ):
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def call_llm_cleanup(
    raw_text: str,
    llm_url: str,
    api_key: str,
    model: str,
    timeout: int,
    raw_words: list[dict[str, Any]] | None = None,
) -> str:
    """Clean up filler words and stutters via OpenAI-compatible /v1/chat/completions."""
    if not raw_text.strip():
        return ""
    err = validate_endpoint_url(llm_url)
    if err:
        raise TranscriptionError(err)
    if not model.strip():
        raise TranscriptionError("Cleanup LLM model name is required")
    endpoint = resolve_llm_endpoint(llm_url)

    system_prompt = (
        "You clean up speech-to-text voice message transcripts. "
        "Remove filler words, stutters, false starts, and obvious transcription artifacts while "
        "preserving the exact meaning, tone, names, and slang. "
        "Keep the output in the exact same language as the input. "
        "Do NOT summarize, translate, add commentary, or include any preamble. "
        "Return ONLY the cleaned transcript text."
    )

    chunks = _split_text_for_cleanup(raw_text, raw_words)
    cleaned_parts: list[str] = []

    for chunk in chunks:
        payload = json.dumps(
            {
                "model": model.strip(),
                "temperature": 0.1,
                "top_p": 0.8,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": chunk},
                ],
            }
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        try:
            with _open_no_redirect(req, timeout) as resp:
                resp_body = resp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read(65536).decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise TranscriptionError(
                f"Cleanup LLM returned HTTP {e.code}: {detail}",
                is_connection_error=(e.code >= 500 or e.code in (401, 403, 404)),
            ) from e
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
            raise TranscriptionError(
                _format_connection_error(endpoint, e), is_connection_error=True
            ) from e

        try:
            data = json.loads(resp_body)
            raw_content = data["choices"][0]["message"]["content"]
            if not isinstance(raw_content, str):
                raise TypeError("message content is not a string")
            content = raw_content.strip()
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise TranscriptionError(f"Unexpected response from cleanup LLM: {e}") from e

        content = _THINK_TAG_RE.sub("", content).strip()
        cleaned_parts.append(content)

    cleaned = " ".join(p for p in cleaned_parts if p).strip()
    if not cleaned:
        raise TranscriptionError("Cleanup LLM returned empty output")
    if len(raw_text) >= 40:
        ratio = len(cleaned) / len(raw_text)
        if ratio < 0.40 or ratio > 1.50:
            raise TranscriptionError(
                f"Cleanup output rejected by length-ratio guard ({ratio:.0%} of original)"
            )
    return cleaned


@contextmanager
def _locked_cache_tx(ctx: ViewerContext, cache_conn: sqlite3.Connection) -> Generator[None]:
    """Serialize write operations under ctx.cache_write_lock with commit/rollback."""
    with ctx.cache_write_lock:
        try:
            yield
            cache_conn.commit()
        except Exception:
            if cache_conn.in_transaction:
                cache_conn.rollback()
            raise


def sync_transcription_fts(
    cache_conn: sqlite3.Connection,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
    effective_text: str,
    was_fts_indexed: int,
    old_fts_text: str | None = None,
) -> tuple[int, str | None]:
    """Update a single transcription's FTS5 entry directly without rebuilding the index."""
    new_text = effective_text.strip()
    if was_fts_indexed:
        old_text = (old_fts_text or "").strip()
        if new_text and old_text == new_text:
            exists = cache_conn.execute(
                "SELECT 1 FROM message_index_fts WHERE rowid = ?",
                (msg_id,),
            ).fetchone()
            if exists is not None:
                return 1, new_text
        delete_transcription_fts_entry(cache_conn, msg_id, old_text)

    if not new_text:
        return 0, None
    existing_fts = cache_conn.execute(
        "SELECT 1 FROM message_index_fts WHERE rowid = ?",
        (msg_id,),
    ).fetchone()
    if existing_fts is not None:
        return 0, None
    cache_conn.execute(
        "INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms) "
        "VALUES (?, ?, ?, ?)",
        (msg_id, chat_id, chat_type, timestamp_ms),
    )
    cache_conn.execute(
        "INSERT INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
        (msg_id, new_text),
    )
    return 1, new_text


def resolve_audio_disk_path(
    output_root: Path,
    archive_path: str,
    allowed_roots: list[Path] | None = None,
) -> Path | None:
    """Resolve an archive_path relative to output_root safely, returning Path if it exists."""
    if not archive_path or "\x00" in archive_path:
        return None
    norm = archive_path.replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p]
    if not parts or ".." in parts or "." in parts:
        return None
    try:
        candidate = (output_root / norm).resolve()
        roots = (
            allowed_roots
            if allowed_roots is not None
            else _discover_allowed_media_roots(output_root)
        )
        if not any(candidate.is_relative_to(r) for r in roots):
            return None
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def find_dedup_transcription(
    cache_conn: sqlite3.Connection,
    archive_path: str,
    stt_model: str,
    language: str,
) -> sqlite3.Row | None:
    """Find an existing completed transcription matching archive_path + (stt_model, language)."""
    if not archive_path:
        return None
    return cache_conn.execute(
        """
        SELECT raw_text, cleaned_text, raw_words_json, clean_words_json,
               timing_kind, language, stt_model, cleanup_model
        FROM voice_transcriptions
        WHERE archive_path = ?
          AND status = 'done'
          AND COALESCE(stt_model, '') = ?
          AND COALESCE(language, '') = ?
        LIMIT 1
        """,
        (archive_path, stt_model, language),
    ).fetchone()


def save_transcription_row(
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    raw_text: str,
    cleaned_text: str | None,
    raw_words_json: str | None,
    clean_words_json: str | None,
    timing_kind: str,
    language: str,
    stt_model: str,
    cleanup_model: str | None,
    status: str,
    error_msg: str | None,
    fts_indexed: int,
    fts_text: str | None,
) -> None:
    """Persist a voice_transcriptions row inside the caller's transaction."""
    now = int(time.time())
    existing = cache_conn.execute(
        "SELECT created_at FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    created_at = int(existing["created_at"]) if existing else now
    cache_conn.execute(
        """
        INSERT INTO voice_transcriptions (
            msg_id, chat_id, chat_type, archive_path, raw_text, cleaned_text,
            raw_words_json, clean_words_json, timing_kind, language, stt_model,
            cleanup_model, status, error_msg, fts_indexed, fts_text, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(msg_id, chat_id, chat_type) DO UPDATE SET
            archive_path = excluded.archive_path,
            raw_text = excluded.raw_text,
            cleaned_text = excluded.cleaned_text,
            raw_words_json = excluded.raw_words_json,
            clean_words_json = excluded.clean_words_json,
            timing_kind = excluded.timing_kind,
            language = excluded.language,
            stt_model = excluded.stt_model,
            cleanup_model = excluded.cleanup_model,
            status = excluded.status,
            error_msg = excluded.error_msg,
            fts_indexed = excluded.fts_indexed,
            fts_text = excluded.fts_text,
            updated_at = excluded.updated_at
        """,
        (
            msg_id,
            chat_id,
            chat_type,
            archive_path,
            raw_text,
            cleaned_text,
            raw_words_json,
            clean_words_json,
            timing_kind,
            language,
            stt_model,
            cleanup_model,
            status,
            error_msg,
            fts_indexed,
            fts_text,
            created_at,
            now,
        ),
    )


def _transcribe_single_core(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    timestamp_ms: int,
    overwrite: bool = False,
    stream: bool = False,
    on_stage1_text: Callable[[str], None] | None = None,
    on_stage2_start: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Transcribe a single message and return the persisted row dict."""
    cfg = get_vt_config(cache_conn)
    if not cfg["enabled"]:
        raise TranscriptionError("Voice transcription is disabled in Settings")
    if not cfg["stt_url"]:
        raise TranscriptionError("STT Server URL is not configured in Settings")

    existing = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    if existing and existing["status"] == "done" and not overwrite:
        return dict(existing)

    chat_prefs = get_chat_vt_prefs(cache_conn, chat_id, chat_type)
    eff_lang = chat_prefs["language"] or cfg["language"] or "auto"
    eff_prompt = chat_prefs["prompt"] or cfg["prompt"] or ""
    eff_model = cfg["stt_model"] or "whisper-1"
    eff_rules = _load_effective_replacement_rules(cfg, chat_prefs)

    disk_path = resolve_audio_disk_path(ctx.output_root, archive_path, ctx.allowed_media_roots)
    if disk_path is None:
        raise TranscriptionError("Audio file is missing on disk")

    dedup = (
        None
        if (overwrite or chat_prefs["replacements"])
        else find_dedup_transcription(cache_conn, archive_path, eff_model, eff_lang)
    )
    words: list[dict[str, Any]] = []
    if dedup is not None:
        raw_text = dedup["raw_text"]
        raw_words_json = dedup["raw_words_json"]
        timing_kind = dedup["timing_kind"]
        cleaned_text = dedup["cleaned_text"]
        clean_words_json = dedup["clean_words_json"]
        cleanup_model = dedup["cleanup_model"]
        if raw_words_json:
            try:
                words = json.loads(raw_words_json)
            except json.JSONDecodeError:
                words = []
        if raw_text and eff_rules:
            replaced = _apply_rules_or_raise(raw_text, eff_rules)
            if replaced != raw_text:
                raw_text = replaced
                if timing_kind in ("word", "segment") and words:
                    words = align_cleaned_words(words, raw_text)
                    raw_words_json = json.dumps(words, ensure_ascii=False, separators=(",", ":"))
                cleaned_text = None
                clean_words_json = None
                cleanup_model = None
    else:
        stt_kwargs: dict[str, Any] = {"convert_wav": cfg["convert_wav"]}
        if stream and cfg["stream_enabled"]:
            stt_kwargs["stream"] = True
            stt_kwargs["on_text_chunk"] = on_stage1_text
        raw_text, words, timing_kind = call_stt_api(
            disk_path,
            cfg["stt_url"],
            cfg["stt_api_key"],
            eff_model,
            eff_lang,
            eff_prompt,
            cfg["timeout"],
            **stt_kwargs,
        )
        if raw_text and eff_rules:
            replaced = _apply_rules_or_raise(raw_text, eff_rules)
            if replaced != raw_text:
                raw_text = replaced
                if timing_kind in ("word", "segment") and words:
                    words = align_cleaned_words(words, raw_text)
        raw_words_json = json.dumps(words, ensure_ascii=False, separators=(",", ":"))
        cleaned_text = None
        clean_words_json = None
        cleanup_model = None

    if (
        raw_text
        and not cleaned_text
        and cfg["cleanup_enabled"]
        and chat_prefs["auto_cleanup"]
        and cfg["llm_url"]
        and cfg["llm_model"]
    ):
        if on_stage2_start is not None:
            on_stage2_start()
        try:
            cleaned_text = call_llm_cleanup(
                raw_text,
                cfg["llm_url"],
                cfg["llm_api_key"],
                cfg["llm_model"],
                cfg["timeout"],
                raw_words=words,
            )
            if cleaned_text and eff_rules:
                cleaned_text = _apply_rules_or_raise(cleaned_text, eff_rules)
            aligned = align_cleaned_words(words, cleaned_text)
            clean_words_json = json.dumps(aligned, ensure_ascii=False, separators=(",", ":"))
            cleanup_model = cfg["llm_model"]
        except TranscriptionError:
            cleaned_text = None
            clean_words_json = None
            cleanup_model = None

    effective_text = effective_transcription_text(raw_text, cleaned_text)
    with _locked_cache_tx(ctx, cache_conn):
        cur_row = cache_conn.execute(
            "SELECT fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
            "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
            (msg_id, chat_id, chat_type),
        ).fetchone()
        was_fts = int(cur_row["fts_indexed"]) if cur_row else 0
        old_fts_text = resolve_old_transcription_fts_text(cur_row)
        new_fts, new_fts_text = sync_transcription_fts(
            cache_conn,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            effective_text,
            was_fts,
            old_fts_text,
        )
        save_transcription_row(
            cache_conn,
            msg_id=msg_id,
            chat_id=chat_id,
            chat_type=chat_type,
            archive_path=archive_path,
            raw_text=raw_text,
            cleaned_text=cleaned_text,
            raw_words_json=raw_words_json,
            clean_words_json=clean_words_json,
            timing_kind=timing_kind,
            language=eff_lang,
            stt_model=eff_model,
            cleanup_model=cleanup_model,
            status="done",
            error_msg=None,
            fts_indexed=new_fts,
            fts_text=new_fts_text,
        )

    row = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    return dict(row) if row else {}


def transcribe_single_message(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    archive_path: str,
    timestamp_ms: int,
    overwrite: bool = False,
    stream: bool = False,
    on_stage1_text: Callable[[str], None] | None = None,
    on_stage2_start: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Transcribe a single message (Stage 1 STT + optional per-chat auto-cleanup)."""
    return _transcribe_single_core(
        ctx,
        cache_conn,
        msg_id=msg_id,
        chat_id=chat_id,
        chat_type=chat_type,
        archive_path=archive_path,
        timestamp_ms=timestamp_ms,
        overwrite=overwrite,
        stream=stream,
        on_stage1_text=on_stage1_text,
        on_stage2_start=on_stage2_start,
    )


def _cleanup_single_core(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
) -> dict[str, Any]:
    """Run Stage 2 LLM cleanup on a single message and return the persisted row dict."""
    cfg = get_vt_config(cache_conn)
    if not cfg["cleanup_enabled"]:
        raise TranscriptionError("Transcript cleanup is disabled in Settings")
    if not cfg["llm_url"] or not cfg["llm_model"]:
        raise TranscriptionError("Cleanup LLM URL and model must be configured in Settings")

    existing = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    if existing is None or existing["status"] != "done":
        raise TranscriptionError("No completed transcription found for this message")
    raw_text = existing["raw_text"] or ""
    if not raw_text.strip():
        raise TranscriptionError("Transcript is empty (no speech detected)")

    raw_words: list[dict[str, Any]] = []
    if existing["raw_words_json"]:
        try:
            raw_words = json.loads(existing["raw_words_json"])
        except json.JSONDecodeError:
            raw_words = []

    chat_prefs = get_chat_vt_prefs(cache_conn, chat_id, chat_type)
    eff_rules = _load_effective_replacement_rules(cfg, chat_prefs)

    cleaned_text = call_llm_cleanup(
        raw_text,
        cfg["llm_url"],
        cfg["llm_api_key"],
        cfg["llm_model"],
        cfg["timeout"],
        raw_words=raw_words,
    )
    if cleaned_text and eff_rules:
        cleaned_text = _apply_rules_or_raise(cleaned_text, eff_rules)
    aligned = align_cleaned_words(raw_words, cleaned_text)
    clean_words_json = json.dumps(aligned, ensure_ascii=False, separators=(",", ":"))

    with _locked_cache_tx(ctx, cache_conn):
        cur_row = cache_conn.execute(
            "SELECT fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
            "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
            (msg_id, chat_id, chat_type),
        ).fetchone()
        was_fts = int(cur_row["fts_indexed"]) if cur_row else 0
        old_fts_text = resolve_old_transcription_fts_text(cur_row)
        new_fts, new_fts_text = sync_transcription_fts(
            cache_conn,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            cleaned_text,
            was_fts,
            old_fts_text,
        )
        cache_conn.execute(
            """
            UPDATE voice_transcriptions
            SET cleaned_text = ?, clean_words_json = ?, cleanup_model = ?,
                fts_indexed = ?, fts_text = ?, updated_at = ?
            WHERE msg_id = ? AND chat_id = ? AND chat_type = ?
            """,
            (
                cleaned_text,
                clean_words_json,
                cfg["llm_model"],
                new_fts,
                new_fts_text,
                int(time.time()),
                msg_id,
                chat_id,
                chat_type,
            ),
        )

    row = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    return dict(row) if row else {}


def cleanup_single_message(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    *,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
) -> dict[str, Any]:
    """Run Stage 2 LLM cleanup on an existing voice transcription."""
    return _cleanup_single_core(
        ctx,
        cache_conn,
        msg_id=msg_id,
        chat_id=chat_id,
        chat_type=chat_type,
        timestamp_ms=timestamp_ms,
    )


def _wait_if_paused(
    ctx: ViewerContext,
    cache_conn: sqlite3.Connection,
    task_id: int | None,
) -> bool:
    """Block while batch is paused, returning True if cancelled while waiting."""
    was_paused = False
    while True:
        with ctx.vt_lock:
            if ctx.vt_state.get("cancel_requested"):
                return True
            is_paused = bool(ctx.vt_state.get("paused"))
            completed = int(ctx.vt_state.get("completed") or 0)
            failed = int(ctx.vt_state.get("failed") or 0)
            skipped = int(ctx.vt_state.get("skipped_missing") or 0)
        if not is_paused:
            if was_paused and task_id:
                update_task_progress(
                    ctx,
                    cache_conn,
                    task_id,
                    status="running",
                    completed=completed,
                    failed=failed,
                    skipped_missing=skipped,
                )
            return False
        if not was_paused:
            was_paused = True
            if task_id:
                update_task_progress(
                    ctx,
                    cache_conn,
                    task_id,
                    status="paused",
                    completed=completed,
                    failed=failed,
                    skipped_missing=skipped,
                )
        ctx.vt_pause_event.wait(0.25)


def run_chat_transcription_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
    overwrite: bool,
    *,
    task_id: int | None = None,
    enforce_schedule_window: bool = False,
) -> None:
    """Background daemon worker for per-chat voice note transcription."""
    cache_conn = sqlite3.connect(str(ctx.cache_db_path))
    cache_conn.row_factory = sqlite3.Row
    cache_conn.execute("PRAGMA busy_timeout = 5000")
    cache_conn.execute("PRAGMA synchronous = NORMAL")

    consecutive_conn_errors = 0
    failed_msg_ids: list[int] = []
    window_closed = False
    cancelled = False
    circuit_tripped = False
    crashed = False
    try:
        for item in items:
            if _wait_if_paused(ctx, cache_conn, task_id):
                cancelled = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                break

            cfg = get_vt_config(cache_conn)
            if (
                enforce_schedule_window
                and cfg["schedule_enabled"]
                and not is_within_schedule_window(cfg)
            ):
                window_closed = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Paused: outside schedule window"
                break

            msg_id = int(item["msg_id"])
            archive_path = str(item.get("archive_path") or "")
            ts_ms = int(item.get("timestamp_ms") or 0)
            disk_path = resolve_audio_disk_path(
                ctx.output_root, archive_path, ctx.allowed_media_roots
            )
            if disk_path is None:
                with ctx.vt_lock:
                    ctx.vt_state["skipped_missing"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                continue

            try:
                stream_item = bool(cfg["stream_enabled"]) and ctx.is_vt_msg_displayed(
                    chat_id, chat_type, msg_id
                )

                def _on_batch_stage1_text(
                    text: str,
                    _mid: int = msg_id,
                    _cid: str = chat_id,
                    _ctype: str = chat_type,
                ) -> None:
                    with ctx.vt_lock:
                        ctx.vt_state["active_stream"] = {
                            "msg_id": _mid,
                            "chat_id": _cid,
                            "chat_type": _ctype,
                            "text": text,
                            "stage": "transcribing",
                        }

                def _on_batch_stage2_start(
                    _mid: int = msg_id,
                    _cid: str = chat_id,
                    _ctype: str = chat_type,
                ) -> None:
                    with ctx.vt_lock:
                        cur_stream = ctx.vt_state.get("active_stream")
                        cur_text = (
                            str(cur_stream.get("text") or "")
                            if isinstance(cur_stream, dict)
                            and int(cur_stream.get("msg_id") or 0) == _mid
                            else ""
                        )
                        ctx.vt_state["active_stream"] = {
                            "msg_id": _mid,
                            "chat_id": _cid,
                            "chat_type": _ctype,
                            "text": cur_text,
                            "stage": "cleaning_up",
                        }

                try:
                    result = _transcribe_single_core(
                        ctx,
                        cache_conn,
                        msg_id=msg_id,
                        chat_id=chat_id,
                        chat_type=chat_type,
                        archive_path=archive_path,
                        timestamp_ms=ts_ms,
                        overwrite=overwrite,
                        stream=stream_item,
                        on_stage1_text=_on_batch_stage1_text if stream_item else None,
                        on_stage2_start=_on_batch_stage2_start if stream_item else None,
                    )
                finally:
                    with ctx.vt_lock:
                        ctx.vt_state["active_stream"] = None
                consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["completed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    ctx.vt_state["recent_results"].append(result)
                    if len(ctx.vt_state["recent_results"]) > 50:
                        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
            except TranscriptionError as e:
                failed_msg_ids.append(msg_id)
                err_row_dict: dict[str, Any] = {
                    "msg_id": msg_id,
                    "chat_id": chat_id,
                    "chat_type": chat_type,
                    "raw_text": "",
                    "cleaned_text": None,
                    "raw_words_json": None,
                    "clean_words_json": None,
                    "timing_kind": "none",
                    "language": "",
                    "stt_model": "",
                    "cleanup_model": None,
                    "status": "error",
                    "error_msg": str(e),
                }
                with _locked_cache_tx(ctx, cache_conn):
                    cur_row = cache_conn.execute(
                        "SELECT fts_indexed, fts_text, raw_text, cleaned_text FROM voice_transcriptions "
                        "WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
                        (msg_id, chat_id, chat_type),
                    ).fetchone()
                    if cur_row and cur_row["fts_indexed"]:
                        delete_transcription_fts_entry(
                            cache_conn, msg_id, resolve_old_transcription_fts_text(cur_row)
                        )
                    save_transcription_row(
                        cache_conn,
                        msg_id=msg_id,
                        chat_id=chat_id,
                        chat_type=chat_type,
                        archive_path=archive_path,
                        raw_text="",
                        cleaned_text=None,
                        raw_words_json=None,
                        clean_words_json=None,
                        timing_kind="none",
                        language="",
                        stt_model="",
                        cleanup_model=None,
                        status="error",
                        error_msg=str(e),
                        fts_indexed=0,
                        fts_text=None,
                    )
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    ctx.vt_state["recent_results"].append(err_row_dict)
                    if len(ctx.vt_state["recent_results"]) > 50:
                        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    circuit_tripped = True
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    except Exception as e:
        crashed = True
        print(f"[wab_viewer] Transcription batch worker crashed:\n{traceback.format_exc()}")
        with ctx.vt_lock:
            ctx.vt_state["aborted_reason"] = f"Unexpected worker error: {e}"
    finally:
        with ctx.vt_lock:
            comp = int(ctx.vt_state["completed"])
            fail = int(ctx.vt_state["failed"])
            skip = int(ctx.vt_state["skipped_missing"])
            aborted = ctx.vt_state.get("aborted_reason")
        if task_id:
            if cancelled:
                final_status = "cancelled"
            elif crashed or (circuit_tripped and comp == 0) or (fail > 0 and comp == 0):
                final_status = "failed"
            elif window_closed or circuit_tripped or fail > 0:
                final_status = "partial"
            else:
                final_status = "completed"
            err_summary = aborted
            if not err_summary and fail > 0:
                err_summary = f"{fail} voice note(s) failed to transcribe"
            finalize_task_entry(
                ctx,
                cache_conn,
                task_id,
                status=final_status,
                completed=comp,
                failed=fail,
                skipped_missing=skip,
                error_msg=err_summary,
                failed_msg_ids=failed_msg_ids,
            )
        cache_conn.close()
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
            ctx.vt_state["paused"] = False
            ctx.vt_state["active_stream"] = None
            ctx.vt_pause_event.set()


def run_chat_cleanup_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
    *,
    task_id: int | None = None,
) -> None:
    """Background daemon worker for per-chat Stage 2 LLM cleanup."""
    cache_conn = sqlite3.connect(str(ctx.cache_db_path))
    cache_conn.row_factory = sqlite3.Row
    cache_conn.execute("PRAGMA busy_timeout = 5000")
    cache_conn.execute("PRAGMA synchronous = NORMAL")

    consecutive_conn_errors = 0
    failed_msg_ids: list[int] = []
    cancelled = False
    circuit_tripped = False
    crashed = False
    try:
        for item in items:
            if _wait_if_paused(ctx, cache_conn, task_id):
                cancelled = True
                with ctx.vt_lock:
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                break

            msg_id = int(item["msg_id"])
            ts_ms = int(item.get("timestamp_ms") or 0)
            try:
                result = _cleanup_single_core(
                    ctx,
                    cache_conn,
                    msg_id=msg_id,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    timestamp_ms=ts_ms,
                )
                consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["completed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                    ctx.vt_state["recent_results"].append(result)
                    if len(ctx.vt_state["recent_results"]) > 50:
                        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
            except TranscriptionError as e:
                failed_msg_ids.append(msg_id)
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                    comp = int(ctx.vt_state["completed"])
                    fail = int(ctx.vt_state["failed"])
                    skip = int(ctx.vt_state["skipped_missing"])
                if task_id:
                    update_task_progress(
                        ctx,
                        cache_conn,
                        task_id,
                        status="running",
                        completed=comp,
                        failed=fail,
                        skipped_missing=skip,
                    )
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    circuit_tripped = True
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    except Exception as e:
        crashed = True
        print(f"[wab_viewer] Cleanup batch worker crashed:\n{traceback.format_exc()}")
        with ctx.vt_lock:
            ctx.vt_state["aborted_reason"] = f"Unexpected worker error: {e}"
    finally:
        with ctx.vt_lock:
            comp = int(ctx.vt_state["completed"])
            fail = int(ctx.vt_state["failed"])
            skip = int(ctx.vt_state["skipped_missing"])
            aborted = ctx.vt_state.get("aborted_reason")
        if task_id:
            if cancelled:
                final_status = "cancelled"
            elif crashed or (circuit_tripped and comp == 0) or (fail > 0 and comp == 0):
                final_status = "failed"
            elif circuit_tripped or fail > 0:
                final_status = "partial"
            else:
                final_status = "completed"
            err_summary = aborted
            if not err_summary and fail > 0:
                err_summary = f"{fail} transcript(s) failed cleanup"
            finalize_task_entry(
                ctx,
                cache_conn,
                task_id,
                status=final_status,
                completed=comp,
                failed=fail,
                skipped_missing=skip,
                error_msg=err_summary,
                failed_msg_ids=failed_msg_ids,
            )
        cache_conn.close()
        with ctx.vt_lock:
            ctx.vt_state["running"] = False
            ctx.vt_state["paused"] = False
            ctx.vt_state["active_stream"] = None
            ctx.vt_pause_event.set()

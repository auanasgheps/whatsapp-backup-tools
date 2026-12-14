"""External OpenAI-compatible voice note transcription & cleanup engine."""

from __future__ import annotations

import difflib
import http.client
import json
import mimetypes
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from .db_cache import validate_endpoint_url

if TYPE_CHECKING:
    from .context import ViewerContext

_CONTRACTION_SUFFIXES = frozenset({"'s", "'t", "'re", "'ve", "'ll", "'d", "'m", "n't"})
_PUNCT_STRIP_RE = re.compile(r"^[^\w]+|[^\w]+$", re.UNICODE)
_CHUNK_WORD_LIMIT = 1200
_CHUNK_TARGET_WORDS = 900
_CIRCUIT_BREAKER_THRESHOLD = 3


class TranscriptionError(RuntimeError):
    """Actionable error raised during STT or LLM cleanup."""

    def __init__(self, message: str, *, is_connection_error: bool = False) -> None:
        super().__init__(message)
        self.is_connection_error = is_connection_error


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
        "timeout": timeout,
        "cleanup_enabled": raw.get("vt_cleanup_enabled") == "1",
        "llm_url": (raw.get("vt_llm_url") or "").strip(),
        "llm_api_key": (raw.get("vt_llm_api_key") or "").strip(),
        "llm_model": (raw.get("vt_llm_model") or "").strip(),
    }


def get_chat_vt_prefs(
    cache_conn: sqlite3.Connection, chat_id: str, chat_type: str
) -> dict[str, Any]:
    """Read per-chat transcription overrides from chat_transcription_prefs."""
    row = cache_conn.execute(
        "SELECT auto_cleanup, language, prompt FROM chat_transcription_prefs "
        "WHERE chat_id = ? AND chat_type = ?",
        (chat_id, chat_type),
    ).fetchone()
    if row is None:
        return {"auto_cleanup": False, "language": None, "prompt": None}
    return {
        "auto_cleanup": bool(row["auto_cleanup"]),
        "language": row["language"],
        "prompt": row["prompt"],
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


def test_endpoint_connection(
    kind: str, raw_url: str, api_key: str, timeout: int = 10
) -> dict[str, Any]:
    """Probe /v1/models first, then fall back to /health (for whisper.cpp)."""
    err = validate_endpoint_url(raw_url)
    if err:
        return {"ok": False, "error": err}
    url = raw_url.strip().rstrip("/")
    if not url:
        return {"ok": False, "error": "Server URL is required"}

    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    probe_urls = [f"{origin}/v1/models", f"{origin}/health"]

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_err = ""
    for probe_url in probe_urls:
        req = urllib.request.Request(probe_url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, 15)) as resp:
                body = resp.read(65536).decode("utf-8", errors="replace")
                models: list[str] = []
                try:
                    data = json.loads(body)
                    if isinstance(data, dict) and isinstance(data.get("data"), list):
                        models = [
                            str(m.get("id"))
                            for m in data["data"]
                            if isinstance(m, dict) and m.get("id")
                        ][:20]
                except json.JSONDecodeError:
                    pass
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
        if merged and (
            w.lower() in _CONTRACTION_SUFFIXES
            or (w.startswith("'") and len(w) <= 4)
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


def parse_stt_response(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str]:
    """Parse OpenAI verbose_json / whisper.cpp STT response into (text, words, timing_kind)."""
    raw_text = str(payload.get("text") or "").strip()

    # 1. Top-level words
    top_words = payload.get("words")
    if isinstance(top_words, list) and top_words:
        words = normalize_words(top_words)
        if words:
            if not raw_text:
                raw_text = " ".join(w["w"] for w in words)
            return raw_text, words, "word"

    # 2. Nested segments[*].words
    segments = payload.get("segments")
    if isinstance(segments, list) and segments:
        nested: list[dict[str, Any]] = []
        for seg in segments:
            if isinstance(seg, dict) and isinstance(seg.get("words"), list):
                nested.extend(seg["words"])
        if nested:
            words = normalize_words(nested)
            if words:
                if not raw_text:
                    raw_text = " ".join(w["w"] for w in words)
                return raw_text, words, "word"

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


def align_cleaned_words(raw_words: list[dict[str, Any]], cleaned_text: str) -> list[dict[str, Any]]:
    """Align timestamps from raw_words onto cleaned_text via difflib.SequenceMatcher."""
    cleaned_tokens = cleaned_text.split()
    if not raw_words or not cleaned_tokens:
        return []

    raw_norm = [_norm_token(w["w"]) for w in raw_words]
    clean_norm = [_norm_token(t) for t in cleaned_tokens]

    matcher = difflib.SequenceMatcher(None, raw_norm, clean_norm, autojunk=False)
    aligned: list[dict[str, Any]] = [{"w": tok, "s": 0.0, "e": 0.0} for tok in cleaned_tokens]
    matched_flags = [False] * len(cleaned_tokens)

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(j2 - j1):
                rw = raw_words[i1 + offset]
                aligned[j1 + offset]["s"] = rw["s"]
                aligned[j1 + offset]["e"] = rw["e"]
                matched_flags[j1 + offset] = True
        elif tag in ("replace", "insert") and j2 > j1:
            if i1 > 0:
                span_start = raw_words[i1 - 1]["e"]
            elif i1 < len(raw_words):
                span_start = raw_words[i1]["s"]
            else:
                span_start = 0.0

            if i2 < len(raw_words):
                span_end = raw_words[i2]["s"]
            elif i2 > 0:
                span_end = raw_words[i2 - 1]["e"]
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
                matched_flags[j1 + k] = True

    prev_s = 0.0
    for item in aligned:
        s = round(max(prev_s, item["s"]), 3)
        e = round(max(s, item["e"]), 3)
        prev_s = s
        item["s"] = s
        item["e"] = e
    return aligned


def call_stt_api(
    audio_path: Path,
    stt_url: str,
    api_key: str,
    model: str,
    language: str,
    prompt: str,
    timeout: int,
) -> tuple[str, list[dict[str, Any]], str]:
    """Send audio file to OpenAI-compatible /v1/audio/transcriptions endpoint."""
    err = validate_endpoint_url(stt_url)
    if err:
        raise TranscriptionError(err)
    endpoint = resolve_stt_endpoint(stt_url)
    if not audio_path.is_file():
        raise TranscriptionError(f"Audio file not found: {audio_path}")

    file_bytes = audio_path.read_bytes()
    ctype, _ = mimetypes.guess_type(str(audio_path))
    if audio_path.suffix.lower() == ".opus":
        ctype = "audio/ogg"
    elif not ctype:
        ctype = "application/octet-stream"

    fields: list[tuple[str, str]] = [
        ("model", model.strip() or "whisper-1"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
        ("vad_filter", "true"),
    ]
    if language and language != "auto":
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt))

    body, content_type = _build_multipart_body(fields, "file", audio_path.name, file_bytes, ctype)
    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        if e.code in (400, 415):
            raise TranscriptionError(
                f"STT server rejected {audio_path.suffix} audio (HTTP {e.code}). "
                "For .opus voice notes, use Speaches or whisper.cpp built with WHISPER_FFMPEG=ON. "
                f"Details: {detail}"
            ) from e
        is_conn = e.code >= 500
        raise TranscriptionError(
            f"STT server returned HTTP {e.code}: {detail}",
            is_connection_error=is_conn,
        ) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
        raise TranscriptionError(
            _format_connection_error(endpoint, e), is_connection_error=True
        ) from e

    try:
        payload = json.loads(resp_body)
    except json.JSONDecodeError as e:
        raise TranscriptionError(f"Invalid JSON from STT server: {e}") from e

    raw_text, words, timing_kind = parse_stt_response(payload)
    if raw_text and is_hallucinated_repetition(raw_text):
        return "", [], "none"
    return raw_text, words, timing_kind


def _split_text_for_cleanup(raw_text: str, raw_words: list[dict[str, Any]] | None) -> list[str]:
    """Split long transcripts (> ~1200 words) on pause or sentence boundaries."""
    words_list = raw_text.split()
    if len(words_list) <= _CHUNK_WORD_LIMIT:
        return [raw_text]

    if raw_words and len(raw_words) > _CHUNK_WORD_LIMIT:
        chunks: list[str] = []
        current: list[str] = []
        for idx, tok in enumerate(raw_words):
            current.append(tok["w"])
            gap = raw_words[idx + 1]["s"] - tok["e"] if idx + 1 < len(raw_words) else 0.0
            if len(current) >= _CHUNK_TARGET_WORDS and (
                gap >= 0.8 or tok["w"].endswith((".", "!", "?"))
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
        if len(cur) >= _CHUNK_TARGET_WORDS and w.endswith((".", "!", "?")):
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
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise TranscriptionError(
                f"Cleanup LLM returned HTTP {e.code}: {detail}",
                is_connection_error=(e.code >= 500),
            ) from e
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
            raise TranscriptionError(
                _format_connection_error(endpoint, e), is_connection_error=True
            ) from e

        try:
            data = json.loads(resp_body)
            content = str(data["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise TranscriptionError(f"Unexpected response from cleanup LLM: {e}") from e

        cleaned_parts.append(content)

    cleaned = " ".join(p for p in cleaned_parts if p).strip()
    if len(raw_text) >= 40:
        ratio = len(cleaned) / len(raw_text)
        if ratio < 0.40 or ratio > 1.50:
            raise TranscriptionError(
                f"Cleanup output rejected by length-ratio guard ({ratio:.0%} of original)"
            )
    return cleaned


def sync_transcription_fts(
    cache_conn: sqlite3.Connection,
    indexing_lock: threading.Lock,
    msg_id: int,
    chat_id: str,
    chat_type: str,
    timestamp_ms: int,
    effective_text: str,
    was_fts_indexed: int,
) -> int:
    """Index a new transcription into FTS5 or flag fts_needs_rebuild on update."""
    if was_fts_indexed:
        cache_conn.execute(
            "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('fts_needs_rebuild', '1')"
        )
        return 1
    if not effective_text.strip():
        return 0
    with indexing_lock:
        cache_conn.execute(
            "INSERT OR IGNORE INTO message_index (rowid, chat_id, chat_type, timestamp_ms) "
            "VALUES (?, ?, ?, ?)",
            (msg_id, chat_id, chat_type, timestamp_ms),
        )
        cache_conn.execute(
            "INSERT OR IGNORE INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
            (msg_id, effective_text),
        )
    return 1


def resolve_audio_disk_path(output_root: Path, archive_path: str) -> Path | None:
    """Resolve an archive_path relative to output_root safely, returning Path if it exists."""
    if not archive_path:
        return None
    norm = archive_path.replace("\\", "/").lstrip("/")
    candidate = (output_root / norm).resolve()
    try:
        root_resolved = output_root.resolve()
        if not candidate.is_relative_to(root_resolved):
            # Allow symlinked/junctioned Contacts or Groups containers
            first_part = Path(norm).parts[0] if Path(norm).parts else ""
            if first_part not in ("Contacts", "Groups"):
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
            cleanup_model, status, error_msg, fts_indexed, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            created_at,
            now,
        ),
    )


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
) -> dict[str, Any]:
    """Transcribe a single message (Stage 1 STT + optional per-chat auto-cleanup)."""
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

    disk_path = resolve_audio_disk_path(ctx.output_root, archive_path)
    if disk_path is None:
        raise TranscriptionError("Audio file is missing on disk")

    was_fts = int(existing["fts_indexed"]) if existing else 0

    dedup = (
        None
        if overwrite
        else find_dedup_transcription(cache_conn, archive_path, eff_model, eff_lang)
    )
    if dedup is not None:
        raw_text = dedup["raw_text"]
        raw_words_json = dedup["raw_words_json"]
        timing_kind = dedup["timing_kind"]
        cleaned_text = dedup["cleaned_text"]
        clean_words_json = dedup["clean_words_json"]
        cleanup_model = dedup["cleanup_model"]
    else:
        raw_text, words, timing_kind = call_stt_api(
            disk_path,
            cfg["stt_url"],
            cfg["stt_api_key"],
            eff_model,
            eff_lang,
            eff_prompt,
            cfg["timeout"],
        )
        raw_words_json = json.dumps(words, ensure_ascii=False, separators=(",", ":"))
        cleaned_text = None
        clean_words_json = None
        cleanup_model = None

        if (
            raw_text
            and cfg["cleanup_enabled"]
            and chat_prefs["auto_cleanup"]
            and cfg["llm_url"]
            and cfg["llm_model"]
        ):
            try:
                cleaned_text = call_llm_cleanup(
                    raw_text,
                    cfg["llm_url"],
                    cfg["llm_api_key"],
                    cfg["llm_model"],
                    cfg["timeout"],
                    raw_words=words,
                )
                aligned = align_cleaned_words(words, cleaned_text)
                clean_words_json = json.dumps(aligned, ensure_ascii=False, separators=(",", ":"))
                cleanup_model = cfg["llm_model"]
            except TranscriptionError:
                cleaned_text = None
                clean_words_json = None
                cleanup_model = None

    effective_text = cleaned_text if cleaned_text else raw_text
    with ctx.cache_write_lock:
        new_fts = sync_transcription_fts(
            cache_conn,
            ctx.indexing_lock,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            effective_text,
            was_fts,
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
        )
        cache_conn.commit()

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

    cleaned_text = call_llm_cleanup(
        raw_text,
        cfg["llm_url"],
        cfg["llm_api_key"],
        cfg["llm_model"],
        cfg["timeout"],
        raw_words=raw_words,
    )
    aligned = align_cleaned_words(raw_words, cleaned_text)
    clean_words_json = json.dumps(aligned, ensure_ascii=False, separators=(",", ":"))

    with ctx.cache_write_lock:
        new_fts = sync_transcription_fts(
            cache_conn,
            ctx.indexing_lock,
            msg_id,
            chat_id,
            chat_type,
            timestamp_ms,
            cleaned_text,
            int(existing["fts_indexed"]),
        )
        cache_conn.execute(
            """
            UPDATE voice_transcriptions
            SET cleaned_text = ?, clean_words_json = ?, cleanup_model = ?,
                fts_indexed = ?, updated_at = ?
            WHERE msg_id = ? AND chat_id = ? AND chat_type = ?
            """,
            (
                cleaned_text,
                clean_words_json,
                cfg["llm_model"],
                new_fts,
                int(time.time()),
                msg_id,
                chat_id,
                chat_type,
            ),
        )
        cache_conn.commit()

    row = cache_conn.execute(
        "SELECT * FROM voice_transcriptions WHERE msg_id = ? AND chat_id = ? AND chat_type = ?",
        (msg_id, chat_id, chat_type),
    ).fetchone()
    return dict(row) if row else {}


def run_chat_transcription_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
    overwrite: bool,
) -> None:
    """Background daemon worker for per-chat voice note transcription."""
    cache_conn = sqlite3.connect(str(ctx.cache_db_path))
    cache_conn.row_factory = sqlite3.Row
    cache_conn.execute("PRAGMA busy_timeout = 5000")
    cache_conn.execute("PRAGMA journal_mode = WAL")
    cache_conn.execute("PRAGMA synchronous = NORMAL")

    consecutive_conn_errors = 0
    try:
        for item in items:
            with ctx.vt_lock:
                if ctx.vt_state.get("cancel_requested"):
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                    break

            msg_id = int(item["msg_id"])
            archive_path = str(item.get("archive_path") or "")
            ts_ms = int(item.get("timestamp_ms") or 0)
            disk_path = resolve_audio_disk_path(ctx.output_root, archive_path)
            if disk_path is None:
                with ctx.vt_lock:
                    ctx.vt_state["skipped_missing"] += 1
                    ctx.vt_state["processed"] += 1
                continue

            try:
                result = transcribe_single_message(
                    ctx,
                    cache_conn,
                    msg_id=msg_id,
                    chat_id=chat_id,
                    chat_type=chat_type,
                    archive_path=archive_path,
                    timestamp_ms=ts_ms,
                    overwrite=overwrite,
                )
                consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["completed"] += 1
                    ctx.vt_state["processed"] += 1
                    ctx.vt_state["recent_results"].append(result)
                    if len(ctx.vt_state["recent_results"]) > 50:
                        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]
            except TranscriptionError as e:
                with ctx.cache_write_lock:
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
                    )
                    cache_conn.commit()
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    finally:
        cache_conn.close()
        with ctx.vt_lock:
            ctx.vt_state["running"] = False


def run_chat_cleanup_batch(
    ctx: ViewerContext,
    chat_id: str,
    chat_type: str,
    items: list[dict[str, Any]],
) -> None:
    """Background daemon worker for per-chat Stage 2 LLM cleanup."""
    cache_conn = sqlite3.connect(str(ctx.cache_db_path))
    cache_conn.row_factory = sqlite3.Row
    cache_conn.execute("PRAGMA busy_timeout = 5000")
    cache_conn.execute("PRAGMA journal_mode = WAL")
    cache_conn.execute("PRAGMA synchronous = NORMAL")

    consecutive_conn_errors = 0
    try:
        for item in items:
            with ctx.vt_lock:
                if ctx.vt_state.get("cancel_requested"):
                    ctx.vt_state["aborted_reason"] = "Cancelled by user"
                    break

            msg_id = int(item["msg_id"])
            ts_ms = int(item.get("timestamp_ms") or 0)
            try:
                result = cleanup_single_message(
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
                    ctx.vt_state["recent_results"].append(result)
                    if len(ctx.vt_state["recent_results"]) > 50:
                        ctx.vt_state["recent_results"] = ctx.vt_state["recent_results"][-50:]
            except TranscriptionError as e:
                if e.is_connection_error:
                    consecutive_conn_errors += 1
                else:
                    consecutive_conn_errors = 0
                with ctx.vt_lock:
                    ctx.vt_state["failed"] += 1
                    ctx.vt_state["processed"] += 1
                if consecutive_conn_errors >= _CIRCUIT_BREAKER_THRESHOLD:
                    with ctx.vt_lock:
                        ctx.vt_state["aborted_reason"] = (
                            f"Aborted after {_CIRCUIT_BREAKER_THRESHOLD} consecutive server errors: {e}"
                        )
                    break
    finally:
        cache_conn.close()
        with ctx.vt_lock:
            ctx.vt_state["running"] = False

"""Server-Sent Events (SSE) stream parsing for OpenAI/Speaches STT endpoints."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

from .config import _MAX_HTTP_RESPONSE_BYTES, TranscriptionError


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

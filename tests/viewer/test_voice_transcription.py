"""Tests for external voice message transcription, cleanup, FTS5, and routes."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.conftest import make_preserved_db
from tests.viewer.conftest import _make_android_app
from wab_viewer import db_cache as viewer_db_cache
from wab_viewer.fts import _build_fts_chat, _clear_fts_index
from wab_viewer.transcriber import (
    TranscriptionError,
    align_cleaned_words,
    call_llm_cleanup,
    call_stt_api,
    is_hallucinated_repetition,
    normalize_words,
    parse_stt_response,
    resolve_audio_disk_path,
    resolve_llm_endpoint,
    resolve_stt_endpoint,
    strip_hallucinated_tail,
    transcribe_single_message,
)
from wab_viewer.transcriber import (
    test_endpoint_connection as probe_endpoint_connection,
)


def test_parse_stt_response_priority_and_normalization():
    # 1. Top-level words
    payload_top = {
        "text": "Hello world, isn't it?",
        "words": [
            {"word": " Hello ", "start": 0.1, "end": 0.4},
            {"word": "world", "start": 0.35, "end": 0.8},
            {"word": "is", "start": 0.9, "end": 1.0},
            {"word": "n't", "start": 1.0, "end": 1.15},
            {"word": "it", "start": 1.2, "end": 1.4},
            {"word": "?", "start": 1.4, "end": 1.42},
        ],
    }
    text, words, kind = parse_stt_response(payload_top)
    assert kind == "word"
    assert text == "Hello world, isn't it?"
    assert [w["w"] for w in words] == ["Hello", "world", "isn't", "it?"]
    # Monotonic non-negative
    for i in range(1, len(words)):
        assert words[i]["s"] >= words[i - 1]["s"]
        assert words[i]["e"] >= words[i]["s"]

    # 2. Nested segments[*].words
    payload_nested = {
        "text": "Good morning",
        "segments": [
            {"words": [{"word": "Good", "start": 0.0, "end": 0.3}]},
            {"words": [{"word": "morning", "start": 0.35, "end": 0.7}]},
        ],
    }
    _, n_words, n_kind = parse_stt_response(payload_nested)
    assert n_kind == "word"
    assert [w["w"] for w in n_words] == ["Good", "morning"]

    # 3. Segment fallback
    payload_seg = {
        "text": "First part. Second part.",
        "segments": [
            {"start": 0.0, "end": 1.5, "text": "First part."},
            {"start": 1.6, "end": 3.0, "text": "Second part."},
        ],
    }
    _, s_words, s_kind = parse_stt_response(payload_seg)
    assert s_kind == "segment"
    assert len(s_words) == 2

    # 4. None fallback
    _, e_words, e_kind = parse_stt_response({"text": "Plain text only"})
    assert e_kind == "none"
    assert e_words == []


def test_normalize_words_negative_and_out_of_order():
    norm = normalize_words(
        [
            {"w": "a", "s": -0.5, "e": 0.2},
            {"w": "b", "s": 0.1, "e": 0.05},
        ]
    )
    assert norm[0] == {"w": "a", "s": 0.0, "e": 0.2}
    assert norm[1] == {"w": "b", "s": 0.1, "e": 0.1}


def test_parse_stt_response_merges_bpe_subwords_with_and_without_spaces():
    # 1. Leading-space BPE subwords in nested segments[*].words (whisper.cpp style)
    payload_bpe = {
        "text": "Diciamo che puoi provare, però l'uomo risponde.",
        "segments": [
            {
                "words": [
                    {"word": " D", "start": 0.0, "end": 0.1},
                    {"word": "ic", "start": 0.1, "end": 0.25},
                    {"word": "iamo", "start": 0.25, "end": 0.45},
                    {"word": " che", "start": 0.45, "end": 0.6},
                    {"word": " pu", "start": 0.6, "end": 0.72},
                    {"word": "oi", "start": 0.72, "end": 0.9},
                    {"word": " pro", "start": 0.9, "end": 1.05},
                    {"word": "vare", "start": 1.05, "end": 1.3},
                    {"word": ",", "start": 1.3, "end": 1.32},
                ]
            },
            {
                "words": [
                    {"word": " per", "start": 1.4, "end": 1.55},
                    {"word": "ò", "start": 1.55, "end": 1.7},
                    {"word": " l", "start": 1.7, "end": 1.8},
                    {"word": "'", "start": 1.8, "end": 1.85},
                    {"word": "u", "start": 1.85, "end": 1.95},
                    {"word": "omo", "start": 1.95, "end": 2.15},
                    {"word": " ris", "start": 2.2, "end": 2.35},
                    {"word": "p", "start": 2.35, "end": 2.45},
                    {"word": "onde", "start": 2.45, "end": 2.7},
                    {"word": ".", "start": 2.7, "end": 2.75},
                ]
            },
        ],
    }
    text, words, kind = parse_stt_response(payload_bpe)
    assert kind == "word"
    assert text == "Diciamo che puoi provare, però l'uomo risponde."
    assert [w["w"] for w in words] == [
        "Diciamo",
        "che",
        "puoi",
        "provare,",
        "però",
        "l'uomo",
        "risponde.",
    ]
    assert words[0] == {"w": "Diciamo", "s": 0.0, "e": 0.45}
    assert words[3] == {"w": "provare,", "s": 0.9, "e": 1.32}
    assert words[5] == {"w": "l'uomo", "s": 1.7, "e": 2.15}

    # 2. Pre-stripped subword tokens still reconstruct using raw_text
    payload_stripped = {
        "text": "Diciamo ciao!",
        "words": [
            {"word": "D", "start": 0.0, "end": 0.1},
            {"word": "ic", "start": 0.1, "end": 0.2},
            {"word": "iamo", "start": 0.2, "end": 0.4},
            {"word": "ci", "start": 0.5, "end": 0.6},
            {"word": "ao", "start": 0.6, "end": 0.8},
            {"word": "!", "start": 0.8, "end": 0.82},
        ],
    }
    _, s_words, s_kind = parse_stt_response(payload_stripped)
    assert s_kind == "word"
    assert [w["w"] for w in s_words] == ["Diciamo", "ciao!"]

    # 3. Empty raw_text falls back to leading-space boundary merging
    no_text_text, nt_words, nt_kind = parse_stt_response(
        {
            "text": "",
            "words": [
                {"word": " D", "start": 0.0, "end": 0.1},
                {"word": "ic", "start": 0.1, "end": 0.2},
                {"word": "iamo", "start": 0.2, "end": 0.4},
                {"word": " ci", "start": 0.5, "end": 0.6},
                {"word": "ao", "start": 0.6, "end": 0.8},
            ],
        }
    )
    assert nt_kind == "word"
    assert no_text_text == "Diciamo ciao"
    assert [w["w"] for w in nt_words] == ["Diciamo", "ciao"]

    # 4. Resyncs cleanly if raw_text and words diverge mid-utterance
    _, r_words, _ = parse_stt_response(
        {
            "text": "Ciao 100% mondo",
            "words": [
                {"word": " Ci", "start": 0.0, "end": 0.1},
                {"word": "ao", "start": 0.1, "end": 0.3},
                {"word": " cen", "start": 0.35, "end": 0.5},
                {"word": "to", "start": 0.5, "end": 0.7},
                {"word": " per", "start": 0.7, "end": 0.85},
                {"word": " cen", "start": 0.85, "end": 1.0},
                {"word": "to", "start": 1.0, "end": 1.2},
                {"word": " mon", "start": 1.3, "end": 1.5},
                {"word": "do", "start": 1.5, "end": 1.7},
            ],
        }
    )
    assert r_words[0]["w"] == "Ciao"
    assert r_words[-1]["w"] == "mondo"
    assert r_words[-1]["s"] == 1.3 and r_words[-1]["e"] == 1.7

    # 5. Distinct short whole words must not merge
    _, d_words, _ = parse_stt_response(
        {
            "text": "a b c",
            "words": [
                {"word": "a", "start": 0.0, "end": 0.1},
                {"word": "b", "start": 0.2, "end": 0.3},
                {"word": "c", "start": 0.4, "end": 0.5},
            ],
        }
    )
    assert [w["w"] for w in d_words] == ["a", "b", "c"]


def test_align_cleaned_words_preserves_and_bounds():
    raw_words = [
        {"w": "Um", "s": 0.0, "e": 0.3},
        {"w": "hey", "s": 0.4, "e": 0.6},
        {"w": "Alice,", "s": 0.7, "e": 1.0},
        {"w": "uh", "s": 1.1, "e": 1.3},
        {"w": "see", "s": 1.4, "e": 1.6},
        {"w": "you", "s": 1.6, "e": 1.8},
        {"w": "tomorrow", "s": 1.9, "e": 2.4},
    ]
    aligned = align_cleaned_words(raw_words, "Hey Alice, I'll see you tomorrow!")
    assert [w["w"] for w in aligned] == ["Hey", "Alice,", "I'll", "see", "you", "tomorrow!"]
    assert aligned[0]["s"] == 0.4 and aligned[0]["e"] == 0.6
    assert aligned[1]["s"] == 0.7 and aligned[1]["e"] == 1.0
    # Inserted "I'll" is bounded between Alice (1.0) and see (1.4)
    assert 1.0 <= aligned[2]["s"] <= aligned[2]["e"] <= 1.4
    assert aligned[5]["s"] == 1.9 and aligned[5]["e"] == 2.4


def test_align_cleaned_words_trailing_insert_on_segment_entries():
    # One multi-word segment expands to 4 tokens; a trailing cleaned word must not index past raw_words.
    segs = [{"w": "hello big world today", "s": 0.0, "e": 4.0}]
    aligned = align_cleaned_words(segs, "hello big world today friend")
    assert [w["w"] for w in aligned] == ["hello", "big", "world", "today", "friend"]
    assert aligned[-1]["s"] == aligned[-1]["e"] == 4.0


def test_hallucination_repetition_guard():
    assert is_hallucinated_repetition("yeah yeah") is False
    assert is_hallucinated_repetition("Okay, sounds good, I will call you later today.") is False
    loop = " ".join(["Thank you."] * 12)
    assert is_hallucinated_repetition(loop) is True


def test_endpoint_resolution_and_security():
    assert (
        resolve_stt_endpoint("http://localhost:8000")
        == "http://localhost:8000/v1/audio/transcriptions"
    )
    assert (
        resolve_stt_endpoint("http://localhost:8080/inference") == "http://localhost:8080/inference"
    )
    assert (
        resolve_llm_endpoint("http://localhost:11434")
        == "http://localhost:11434/v1/chat/completions"
    )
    assert viewer_db_cache.validate_endpoint_url("http://169.254.169.254/latest") is not None
    assert viewer_db_cache.validate_endpoint_url("file:///etc/passwd") is not None
    assert viewer_db_cache.validate_endpoint_url("http://localhost:8000") is None


def test_llm_cleanup_chunked_and_length_ratio_guard(monkeypatch):
    # Long text (> 1200 words) triggers chunking
    long_text = " ".join(["Hello world."] * 700)  # 1400 words
    calls = []

    class _FakeResp:
        def __init__(self, content: str):
            self._data = json.dumps({"choices": [{"message": {"content": content}}]}).encode(
                "utf-8"
            )

        def read(self, n=-1):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=300):
        body = json.loads(req.data.decode("utf-8"))
        assert body["temperature"] == 0.2
        assert body["top_p"] == 0.85
        user_msg = body["messages"][1]["content"]
        calls.append(user_msg)
        return _FakeResp(user_msg[:200])

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    out = call_llm_cleanup(long_text, "http://localhost:11434", "", "llama3.2", 30)
    assert len(calls) >= 3  # 2+ chunks plus final synthesis pass
    assert out

    # Concise summary (< 40% of original) is accepted
    def fake_short_urlopen(req, timeout=300):
        return _FakeResp("Brief summary.")

    monkeypatch.setattr("urllib.request.urlopen", fake_short_urlopen)
    short_out = call_llm_cleanup(
        "This is a fairly long voice message with plenty of words that should be summarized concisely into a short digest.",
        "http://localhost:11434",
        "",
        "llama3.2",
        30,
    )
    assert short_out == "Brief summary."

    # Length-ratio guard rejects runaway expansion (> 125% of original)
    long_input = (
        "This is a fairly long voice message with plenty of words that should be summarized concisely "
        "without expanding into a much longer wall of text."
    )

    def fake_expanded_urlopen(req, timeout=300):
        return _FakeResp(long_input * 2)

    monkeypatch.setattr("urllib.request.urlopen", fake_expanded_urlopen)
    with pytest.raises(TranscriptionError, match="length-ratio guard"):
        call_llm_cleanup(
            long_input,
            "http://localhost:11434",
            "",
            "llama3.2",
            30,
        )


def _seed_voice_note(wa_conn: sqlite3.Connection, archive_conn: sqlite3.Connection, tmp_path: Path):
    rel1 = "Contacts/Alice/Voice Notes/Sent/PTT-001.opus"
    rel2 = "Contacts/Alice/Voice Notes/Received/PTT-002.opus"
    for rel in (rel1, rel2):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"OggS-fake-opus-data")

    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path) VALUES (100, ?)",
        (rel1,),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (100, 10, 1, 1, 1700000100000, NULL, 2)"
    )
    # Second message pointing to same archive_path to test dedup
    wa_conn.execute(
        "INSERT INTO message_media (message_row_id, file_path) VALUES (101, ?)",
        (rel1,),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (101, 10, 0, 1, 1700000200000, NULL, 2)"
    )
    archive_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)", (rel1, rel1)
    )
    wa_conn.commit()
    archive_conn.commit()


def test_db_v3_migration_and_api_end_to_end(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    # Check user_version == 5
    cache_conn = viewer_db_cache._open_cache_db(tmp_path)
    assert cache_conn.execute("PRAGMA user_version").fetchone()[0] == 5
    cache_conn.close()

    # Configure preferences including secret masking
    assert (
        client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"}).status_code == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_stt_api_key", "value": "secret-token-123"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_llm_model", "value": "llama3.2"}
        ).status_code
        == 200
    )

    # SSRF / bad URL rejected
    bad_url = client.post(
        "/api/preferences", json={"key": "vt_stt_url", "value": "http://169.254.169.254/meta"}
    )
    assert bad_url.status_code == 400

    # Secret masked on GET
    prefs_resp = client.get("/api/preferences").get_json()
    assert prefs_resp["vt_stt_api_key"] == viewer_db_cache.MASKED_SECRET_PLACEHOLDER

    # Single-message transcription + dedup
    stt_mock_return = (
        "Um hello Alice",
        [
            {"w": "Um", "s": 0.0, "e": 0.2},
            {"w": "hello", "s": 0.3, "e": 0.6},
            {"w": "Alice", "s": 0.7, "e": 1.1},
        ],
        "word",
    )
    with patch(
        "wab_viewer.transcriber.single.call_stt_api", return_value=stt_mock_return
    ) as mock_stt:
        r1 = client.post(
            "/api/transcribe/message",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert r1.status_code == 200
        d1 = r1.get_json()
        assert d1["ok"] is True
        assert d1["transcription"]["raw_text"] == "Um hello Alice"
        assert mock_stt.call_count == 1

        # Dedup: msg 101 has identical archive_path, should NOT call STT again
        r2 = client.post(
            "/api/transcribe/message",
            json={"msg_id": 101, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert r2.status_code == 200
        assert r2.get_json()["transcription"]["raw_text"] == "Um hello Alice"
        assert mock_stt.call_count == 1

    # Stage 2 skips short transcripts (< 120 chars / < 20 words)
    rc_short = client.post(
        "/api/transcribe/cleanup",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
    )
    assert rc_short.status_code == 400
    assert "too short" in rc_short.get_json()["error"].lower()

    # Stage 2 summary on a longer transcript
    long_raw = (
        "Hey Alice, just wanted to let you know that the quarterly planning meeting "
        "has been moved to Thursday afternoon at three o'clock in the main conference room."
    )
    long_stt_return = (
        long_raw,
        [{"w": tok, "s": float(i), "e": float(i) + 0.5} for i, tok in enumerate(long_raw.split())],
        "word",
    )
    with patch("wab_viewer.transcriber.single.call_stt_api", return_value=long_stt_return):
        ro = client.post(
            "/api/transcribe/message",
            json={
                "msg_id": 100,
                "chat_id": "123456789",
                "chat_type": "contact",
                "overwrite": True,
            },
        )
        assert ro.status_code == 200

    with patch(
        "wab_viewer.transcriber.single.call_llm_cleanup",
        return_value="Planning meeting moved to Thursday 3 PM.",
    ):
        rc = client.post(
            "/api/transcribe/cleanup",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert rc.status_code == 200
        tc = rc.get_json()["transcription"]
        assert tc["cleaned_text"] == "Planning meeting moved to Thursday 3 PM."
        assert tc["clean_words"] == []

    # Hydration in /api/messages
    msgs = client.get("/api/messages?chat_id=123456789&chat_type=contact").get_json()
    m100 = next(m for m in msgs if m["msg_id"] == 100)
    assert m100["transcription"]["cleaned_text"] == "Planning meeting moved to Thursday 3 PM."

    # FTS5 search & clear/rebuild preservation (both raw and summary terms are indexed)
    ctx = app.extensions["viewer"]
    cache = ctx.get_cache()
    _clear_fts_index(cache)
    assert (
        cache.execute("SELECT fts_indexed FROM voice_transcriptions WHERE msg_id = 100").fetchone()[
            0
        ]
        == 0
    )
    _build_fts_chat(cache, "android", ctx.wa_db_path, "123456789", "contact")
    assert (
        cache.execute("SELECT fts_indexed FROM voice_transcriptions WHERE msg_id = 100").fetchone()[
            0
        ]
        == 1
    )

    search_raw = client.get("/api/search?q=conference").get_json()
    assert any(r["msg_id"] == 100 for r in search_raw["results"])
    search_sum = client.get("/api/search?q=Thursday").get_json()
    hit = next((r for r in search_sum["results"] if r["msg_id"] == 100), None)
    assert hit is not None
    assert "Planning meeting moved to Thursday 3 PM." in hit["text_body"]

    # Chat prefs GET/POST
    cp_post = client.post(
        "/api/transcribe/chat-prefs",
        json={
            "chat_id": "123456789",
            "chat_type": "contact",
            "auto_cleanup": True,
            "language": "de",
            "prompt": "Alice, Bob",
        },
    )
    assert cp_post.status_code == 200
    cp_get = client.get("/api/transcribe/chat-prefs?chat_id=123456789&chat_type=contact").get_json()
    assert cp_get["auto_cleanup"] is True
    assert cp_get["language"] == "de"
    assert cp_get["summary"]["done"] == 2

    # Delete transcription
    del_res = client.delete(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
    )
    assert del_res.status_code == 200


def test_negative_preserved_msg_id_transcription(tmp_path: Path):
    pres_path = tmp_path / "preserved_messages.db"
    pres_conn = make_preserved_db(pres_path)
    rel = "Contacts/Alice/Voice Notes/Received/PTT-PRES.opus"
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"OggS-preserved")

    pres_conn.execute(
        """
        INSERT INTO preserved_messages (
            chat_id, chat_type, stanza_id, msg_id, timestamp_ms, sender,
            from_me, text_body, media_type, archive_path, original_path,
            preserved_at, preservation_reason, source_platform
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "123456789",
            "contact",
            "st-pres-1",
            901,
            1700000300000,
            "Alice",
            0,
            "",
            "audio",
            rel,
            rel,
            "2024-01-01T00:00:00Z",
            "deleted_on_phone",
            "android",
        ),
    )
    pres_conn.commit()
    pres_conn.close()

    app = _make_android_app(tmp_path)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    with patch(
        "wab_viewer.transcriber.single.call_stt_api",
        return_value=("Preserved voice note", [{"w": "Preserved", "s": 0.0, "e": 0.5}], "word"),
    ):
        res = client.post(
            "/api/transcribe/message",
            json={"msg_id": -1, "chat_id": "123456789", "chat_type": "contact"},
        )
    assert res.status_code == 200
    assert res.get_json()["transcription"]["raw_text"] == "Preserved voice note"
    assert res.get_json()["transcription"]["msg_id"] == -1


def test_connection_probe_reports_model_mismatch(monkeypatch):
    class _ModelsResp:
        def read(self, n=-1):
            return b'{"data":[{"id":"gemma-3-4b-it"},{"id":"whisper-1"}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=10: _ModelsResp())
    bad = probe_endpoint_connection("llm", "http://localhost:8080", "", "gemma3-4b-it")
    assert bad["ok"] is False
    assert "gemma3-4b-it" in bad["error"] and "gemma-3-4b-it" in bad["error"]
    good = probe_endpoint_connection("llm", "http://localhost:8080", "", "gemma-3-4b-it")
    assert good["ok"] is True


def test_connection_probe_and_batch_chat_transcription(tmp_path: Path, monkeypatch):
    import email.message
    import io
    import time
    import urllib.error

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post(
        "/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8080/inference"}
    )

    # Probe /v1/models 404 -> falls back to /health 200 (whisper.cpp pattern)
    class _HealthResp:
        def read(self, n=-1):
            return b'{"status":"ok"}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_probe(req, timeout=10):
        if req.full_url.endswith("/v1/models"):
            raise urllib.error.HTTPError(
                req.full_url, 404, "Not Found", email.message.Message(), io.BytesIO(b"")
            )
        return _HealthResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_probe)
    test_res = client.post(
        "/api/transcribe/test",
        json={"kind": "stt", "url": "http://localhost:8080/inference", "api_key": ""},
    )
    assert test_res.status_code == 200
    assert test_res.get_json()["probed"].endswith("/health")

    # Batch transcription for chat
    with patch(
        "wab_viewer.transcriber.single.call_stt_api",
        return_value=("Batch note", [{"w": "Batch", "s": 0.0, "e": 0.4}], "word"),
    ):
        batch_res = client.post(
            "/api/transcribe/chat",
            json={"chat_id": "123456789", "chat_type": "contact", "overwrite": False},
        )
        assert batch_res.status_code == 200
        assert batch_res.get_json()["total"] == 2

        for _ in range(40):
            prog = client.get("/api/transcribe/progress").get_json()
            if not prog["running"]:
                break
            time.sleep(0.05)

    prog = client.get("/api/transcribe/progress").get_json()
    assert prog["running"] is False
    assert prog["completed"] == 2
    assert prog["failed"] == 0


def test_clear_chat_and_clear_all_transcriptions(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        cache.execute(
            """
            INSERT INTO voice_transcriptions
                (msg_id, chat_id, chat_type, archive_path, raw_text, status, fts_indexed, created_at, updated_at)
            VALUES
                (1, '123456789', 'contact', 'Media/a.opus', 'hello world', 'done', 1, 100, 100),
                (2, '999999999', 'group', 'Media/b.opus', 'other chat', 'done', 0, 100, 100)
            """
        )
        cache.commit()

        # Clear single chat -> immediate FTS5 rebuild clears fts_needs_rebuild and indexed hits
        res_chat = client.delete(
            "/api/transcribe/chat",
            json={"chat_id": "123456789", "chat_type": "contact"},
        )
        assert res_chat.status_code == 200
        assert res_chat.get_json()["deleted"] == 1
        remaining = cache.execute("SELECT msg_id, chat_id FROM voice_transcriptions").fetchall()
        assert len(remaining) == 1
        assert remaining[0]["chat_id"] == "999999999"
        flag = cache.execute(
            "SELECT value FROM sync_meta WHERE key = 'fts_needs_rebuild'"
        ).fetchone()
        assert flag is None

        # Clear all remaining transcriptions
        res_all = client.delete("/api/transcribe/all")
        assert res_all.status_code == 200
        assert res_all.get_json()["deleted"] == 1
        assert cache.execute("SELECT COUNT(*) FROM voice_transcriptions").fetchone()[0] == 0
    finally:
        cache.close()


def test_resolve_audio_disk_path_blocks_traversal_and_allows_roots(tmp_path: Path):
    media_file = tmp_path / "Contacts" / "Alice" / "Media" / "vn.opus"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"OggS")
    secret = tmp_path.parent / "outside.opus"
    secret.write_bytes(b"secret")

    assert resolve_audio_disk_path(tmp_path, "Contacts/Alice/Media/vn.opus") == media_file.resolve()
    assert resolve_audio_disk_path(tmp_path, "Contacts/../../outside.opus") is None
    assert resolve_audio_disk_path(tmp_path, "Contacts/Alice/\x00vn.opus") is None
    assert resolve_audio_disk_path(tmp_path, "../outside.opus") is None


def test_security_masked_key_origin_and_non_json_rejected(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_stt_api_key", "value": "secret-token"})

    # Reject masked placeholder when URL differs from saved URL
    res = client.post(
        "/api/transcribe/test",
        json={
            "kind": "stt",
            "url": "http://localhost:9999",
            "api_key": viewer_db_cache.MASKED_SECRET_PLACEHOLDER,
        },
    )
    assert res.status_code == 400
    assert "re-enter" in res.get_json()["error"].lower()

    # Reject cross-origin text/plain CSRF attempts
    res_plain = client.post(
        "/api/transcribe/message",
        data='{"msg_id": 1, "chat_id": "123456789", "chat_type": "contact"}',
        content_type="text/plain",
    )
    assert res_plain.status_code == 400


def test_ssrf_ipv4_mapped_and_redirect_blocked(tmp_path: Path):
    import email.message
    import io
    import urllib.error
    import urllib.request

    from wab_viewer.transcriber import _NoRedirectHandler, _SafeRedirectHandler

    assert (
        viewer_db_cache.validate_endpoint_url("http://[::ffff:169.254.169.254]/latest") is not None
    )
    assert viewer_db_cache.validate_endpoint_url("http://localhost:8000") is None
    assert viewer_db_cache.validate_endpoint_url("http://192.168.1.50:11434") is None

    handler = _SafeRedirectHandler()
    req = urllib.request.Request(
        "http://localhost:8000/v1/models", headers={"Authorization": "Bearer secret"}
    )
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(
            req,
            io.BytesIO(b""),
            302,
            "Found",
            email.message.Message(),
            "http://169.254.169.254/latest",
        )

    post_handler = _NoRedirectHandler()
    with pytest.raises(urllib.error.HTTPError):
        post_handler.redirect_request(
            req, io.BytesIO(b""), 302, "Found", email.message.Message(), "http://localhost:8001/v1"
        )


def test_immediate_fts5_rebuild_on_update_and_delete(tmp_path: Path, monkeypatch):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"})
    client.post("/api/preferences", json={"key": "vt_llm_model", "value": "llama3"})

    class _FakeResp:
        def __init__(self, data: dict):
            self._data = json.dumps(data).encode("utf-8")

        def read(self, n=-1):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    long_alpha = (
        "um alpha original phrase with enough words to exceed the minimum length "
        "threshold for stage two summarization in this test case"
    )

    def fake_urlopen(req, timeout=30):
        if req.full_url.endswith("/v1/audio/transcriptions"):
            return _FakeResp({"text": long_alpha})
        return _FakeResp({"choices": [{"message": {"content": "beta summary phrase"}}]})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    # Transcribe, then index the chat
    res1 = client.post(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
    )
    assert res1.status_code == 200

    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        _build_fts_chat(cache, "android", str(tmp_path / "msgstore.db"), "123456789", "contact")
        hits_alpha = cache.execute(
            "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'alpha'"
        ).fetchall()
        assert [r[0] for r in hits_alpha] == [100]

        # Summary updates FTS5 -> both alpha (raw) and beta (summary) are searchable
        res2 = client.post(
            "/api/transcribe/cleanup",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res2.status_code == 200
        hits_alpha_after = cache.execute(
            "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'alpha'"
        ).fetchall()
        assert [r[0] for r in hits_alpha_after] == [100]
        hits_beta = cache.execute(
            "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'beta'"
        ).fetchall()
        assert [r[0] for r in hits_beta] == [100]

        # Delete transcription -> immediate rebuild purges beta
        res_del = client.delete(
            "/api/transcribe/message",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res_del.status_code == 200
        assert (
            cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'beta'"
            ).fetchall()
            == []
        )
    finally:
        cache.close()


def test_segment_alignment_think_tags_tail_trim_and_0byte_guard(tmp_path: Path, monkeypatch):
    # Segment-level multi-word alignment
    segs = [{"w": "hello world today", "s": 0.0, "e": 3.0}]
    aligned = align_cleaned_words(segs, "hello world today")
    assert len(aligned) == 3
    assert aligned[0]["s"] == 0.0
    assert aligned[2]["e"] == 3.0
    assert aligned[1]["s"] > 0.0

    # Hallucinated tail trimming preserves legitimate speech before repetition loop
    mixed = "We should meet tomorrow at noon near the station " + " ".join(["thanks"] * 10)
    trimmed = strip_hallucinated_tail(mixed)
    assert trimmed.startswith("We should meet tomorrow")
    assert "thanks" not in trimmed

    # 0-byte audio file raises TranscriptionError
    empty_audio = tmp_path / "empty.opus"
    empty_audio.write_bytes(b"")
    with pytest.raises(TranscriptionError, match="0 bytes"):
        call_stt_api(empty_audio, "http://localhost:8000", "", "whisper-1", "en", "", 10)

    # Repetition-loop STT output raises a clear TranscriptionError instead of empty "no speech"
    loop_audio = tmp_path / "loop.opus"
    loop_audio.write_bytes(b"OggS\x00\x02")

    class _LoopResp:
        def read(self, n=-1):
            return json.dumps({"text": " ".join(["Thank you."] * 12)}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=30: _LoopResp())
    with pytest.raises(TranscriptionError, match="repetition loop"):
        call_stt_api(loop_audio, "http://localhost:8000", "", "whisper-1", "en", "", 10)

    # <think>...</think> reasoning block stripped from LLM cleanup output
    class _ThinkResp:
        def read(self, n=-1):
            return json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "<think>internal reasoning</think>Clean result here."
                            }
                        }
                    ]
                }
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=30: _ThinkResp())
    cleaned = call_llm_cleanup(
        "uh clean result here",
        "http://localhost:11434",
        "",
        "qwen3",
        10,
    )
    assert cleaned == "Clean result here."


def test_probe_rejects_html_and_lookup_enforces_chat_scope(tmp_path: Path, monkeypatch):
    class _HtmlResp:
        def read(self, n=-1):
            return b"<html><body>Not an API</body></html>"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=10: _HtmlResp())
    probe = probe_endpoint_connection("stt", "http://localhost:3000", "", "")
    assert probe["ok"] is False

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    res = client.post(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "999999999", "chat_type": "group"},
    )
    assert res.status_code == 404


def test_dedup_triggers_auto_cleanup_and_cancel_route(tmp_path: Path, monkeypatch):
    from wab_viewer.context import get_viewer_context

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"})
    client.post("/api/preferences", json={"key": "vt_llm_model", "value": "llama3"})

    class _LlmResp:
        def read(self, n=-1):
            return json.dumps(
                {"choices": [{"message": {"content": "Cleaned deduplicated text."}}]}
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=30: _LlmResp())

    with app.app_context():
        ctx = get_viewer_context()
        cache = ctx.get_cache()
        # Seed a completed dedup row without summary (long enough to trigger Stage 2)
        dedup_raw = (
            "uh deduplicated raw text here with plenty of words so stage two summary "
            "automatically runs when a matching dedup row is reused"
        )
        cache.execute(
            """
            INSERT INTO voice_transcriptions
                (msg_id, chat_id, chat_type, archive_path, raw_text, cleaned_text,
                 raw_words_json, clean_words_json, timing_kind, language, stt_model,
                 cleanup_model, status, fts_indexed, created_at, updated_at)
            VALUES
                (99, 'other', 'contact', 'Contacts/Alice/Voice Notes/Sent/PTT-001.opus', ?,
                 NULL, '[{"w":"uh","s":0.0,"e":0.2}]', NULL, 'word', 'auto', 'whisper-1',
                 NULL, 'done', 0, 100, 100)
            """,
            (dedup_raw,),
        )
        cache.execute(
            "INSERT INTO chat_transcription_prefs (chat_id, chat_type, auto_cleanup) VALUES ('123456789', 'contact', 1)"
        )
        cache.commit()
        row = transcribe_single_message(
            ctx,
            cache,
            msg_id=100,
            chat_id="123456789",
            chat_type="contact",
            archive_path="Contacts/Alice/Voice Notes/Sent/PTT-001.opus",
            timestamp_ms=1700000000000,
        )
        assert row["cleaned_text"] == "Cleaned deduplicated text."

    cancel_res = client.post("/api/transcribe/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.get_json()["ok"] is True


def test_schedule_window_evaluation_daytime_overnight_and_days():
    from datetime import datetime

    from wab_viewer.transcription_scheduler import is_within_schedule_window

    # Daytime window 02:00 - 06:00 on Mon (0) and Wed (2)
    cfg_day = {
        "schedule_start": "02:00",
        "schedule_end": "06:00",
        "schedule_days": [0, 2],
    }
    # 2026-01-05 is Monday (weekday=0)
    assert is_within_schedule_window(cfg_day, datetime(2026, 1, 5, 2, 0)) is True
    assert is_within_schedule_window(cfg_day, datetime(2026, 1, 5, 5, 59)) is True
    assert is_within_schedule_window(cfg_day, datetime(2026, 1, 5, 6, 0)) is False
    assert is_within_schedule_window(cfg_day, datetime(2026, 1, 5, 1, 59)) is False
    # Tuesday (weekday=1) is not in [0, 2]
    assert is_within_schedule_window(cfg_day, datetime(2026, 1, 6, 3, 0)) is False

    # Overnight wrap-around window 22:00 - 06:00 on Monday (0) only
    cfg_night = {
        "schedule_start": "22:00",
        "schedule_end": "06:00",
        "schedule_days": [0],
    }
    assert is_within_schedule_window(cfg_night, datetime(2026, 1, 5, 22, 30)) is True
    # Tuesday 03:00 is part of Monday night's overnight window
    assert is_within_schedule_window(cfg_night, datetime(2026, 1, 6, 3, 0)) is True
    # Tuesday 06:00 is outside
    assert is_within_schedule_window(cfg_night, datetime(2026, 1, 6, 6, 0)) is False
    # Tuesday 23:00 is outside because Tuesday is not enabled
    assert is_within_schedule_window(cfg_night, datetime(2026, 1, 6, 23, 0)) is False

    # Equal start & end => all 24h on selected days
    cfg_all = {"schedule_start": "00:00", "schedule_end": "00:00", "schedule_days": [0]}
    assert is_within_schedule_window(cfg_all, datetime(2026, 1, 5, 14, 0)) is True
    assert is_within_schedule_window(cfg_all, datetime(2026, 1, 6, 14, 0)) is False


def test_schedule_preference_validation(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_enabled", "value": "1"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_start", "value": "23:15"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_end", "value": "05:30"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_days", "value": "0,2,4"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_start", "value": "25:00"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_schedule_days", "value": "0,9"}
        ).status_code
        == 400
    )

    prefs = client.get("/api/preferences").get_json()
    assert prefs["vt_schedule_enabled"] == "1"
    assert prefs["vt_schedule_start"] == "23:15"
    assert prefs["vt_schedule_end"] == "05:30"
    assert prefs["vt_schedule_days"] == "0,2,4"


def test_schema_v3_migration_adds_auto_transcribe_and_tasks_table(tmp_path: Path):
    cache_path = viewer_db_cache.get_cache_db_path(tmp_path)
    conn = sqlite3.connect(str(cache_path))
    conn.executescript(
        """
        CREATE TABLE chat_transcription_prefs (
            chat_id      TEXT NOT NULL,
            chat_type    TEXT NOT NULL,
            auto_cleanup INTEGER NOT NULL DEFAULT 0,
            language     TEXT,
            prompt       TEXT,
            PRIMARY KEY (chat_id, chat_type)
        );
        PRAGMA user_version = 2;
        """
    )
    conn.commit()
    conn.close()

    migrated = viewer_db_cache._open_cache_db(tmp_path)
    try:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == 5
        cols = {
            r[1] for r in migrated.execute("PRAGMA table_info(chat_transcription_prefs)").fetchall()
        }
        assert "auto_transcribe" in cols
        assert "replacements" in cols
        vt_cols = {
            r[1] for r in migrated.execute("PRAGMA table_info(voice_transcriptions)").fetchall()
        }
        assert "fts_text" in vt_cols
        has_tasks = migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcription_tasks'"
        ).fetchone()
        assert has_tasks is not None
    finally:
        migrated.close()


def _seed_multiple_voice_notes(conn, arch_conn, output_root: Path):
    """Seed 2 distinct archived voice notes + 1 unarchived (missing on disk) voice note."""
    rel1 = "Contacts/Alice/Voice Notes/Sent/PTT-001.opus"
    rel2 = "Contacts/Alice/Voice Notes/Received/PTT-002.opus"
    rel3 = "Contacts/Alice/Voice Notes/Received/PTT-003-missing.opus"
    for rel in (rel1, rel2):
        p = output_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"OggS-fake-opus-data-" + rel.encode())

    conn.execute("INSERT INTO message_media (message_row_id, file_path) VALUES (100, ?)", (rel1,))
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (100, 10, 1, 1, 1700000100000, NULL, 2)"
    )
    conn.execute("INSERT INTO message_media (message_row_id, file_path) VALUES (101, ?)", (rel2,))
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (101, 10, 0, 1, 1700000200000, NULL, 2)"
    )
    # 3rd voice note has NO file on disk (theoretical only)
    conn.execute("INSERT INTO message_media (message_row_id, file_path) VALUES (102, ?)", (rel3,))
    conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (102, 10, 0, 1, 1700000300000, NULL, 2)"
    )
    arch_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)", (rel1, rel1)
    )
    arch_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)", (rel2, rel2)
    )
    conn.commit()
    arch_conn.commit()


def test_archived_counts_pause_resume_and_task_log_retry(tmp_path: Path, monkeypatch):
    import threading
    import time

    from wab_viewer.context import get_viewer_context
    from wab_viewer.transcription_scheduler import mark_interrupted_tasks_failed

    app = _make_android_app(tmp_path, seed_fn=_seed_multiple_voice_notes)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    # 1. Summary accurately separates archived (2) from theoretical total (3) and missing (1)
    prefs_res = client.get("/api/transcribe/chat-prefs?chat_id=123456789&chat_type=contact")
    assert prefs_res.status_code == 200
    summary = prefs_res.get_json()["summary"]
    assert summary["total"] == 3
    assert summary["archived"] == 2
    assert summary["pending"] == 2
    assert summary["missing"] == 1
    assert summary["done"] == 0
    assert summary["failed"] == 0

    # 2. Pause & resume during a batch run
    first_started = threading.Event()
    release_first = threading.Event()
    calls: list[int] = []

    def _fake_stt(audio_path, *args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            first_started.set()
            release_first.wait(timeout=5.0)
            return "First message", [{"w": "First", "s": 0.0, "e": 0.4}], "word"
        # Fail the second message once so we can test task log retry!
        if len(calls) == 2:
            raise TranscriptionError("Transient decode failure")
        return "Second message retried", [{"w": "Second", "s": 0.0, "e": 0.4}], "word"

    monkeypatch.setattr("wab_viewer.transcriber.single.call_stt_api", _fake_stt)

    start_res = client.post(
        "/api/transcribe/chat",
        json={"chat_id": "123456789", "chat_type": "contact"},
    )
    assert start_res.status_code == 200
    start_body = start_res.get_json()
    assert start_body["total"] == 2
    assert start_body["archived_total"] == 2
    task_id = start_body["task_id"]
    assert task_id > 0

    assert first_started.wait(timeout=3.0)
    # Pause while first item is finishing
    pause_res = client.post("/api/transcribe/pause")
    assert pause_res.status_code == 200
    assert pause_res.get_json()["paused"] is True
    release_first.set()

    # Wait briefly and verify worker paused before starting second item
    time.sleep(0.25)
    prog = client.get("/api/transcribe/progress").get_json()
    assert prog["running"] is True
    assert prog["paused"] is True
    assert prog["processed"] == 1
    assert len(calls) == 1

    # Resume and let second item fail
    resume_res = client.post("/api/transcribe/resume")
    assert resume_res.status_code == 200
    assert resume_res.get_json()["paused"] is False

    deadline = time.time() + 5.0
    while time.time() < deadline:
        st = client.get("/api/transcribe/progress").get_json()
        if not st["running"]:
            break
        time.sleep(0.05)

    # Task log should record 'partial' (1 completed, 1 failed) with retry enabled
    tasks_res = client.get("/api/transcribe/tasks").get_json()
    assert len(tasks_res["tasks"]) >= 1
    latest = tasks_res["tasks"][0]
    assert latest["id"] == task_id
    assert latest["status"] == "partial"
    assert latest["completed"] == 1
    assert latest["failed"] == 1
    assert latest["can_retry"] is True
    assert latest["failed_msg_ids"] == [101]

    # Retry the partial task
    retry_res = client.post(f"/api/transcribe/tasks/{task_id}/retry")
    assert retry_res.status_code == 200
    assert retry_res.get_json()["total"] == 1

    deadline = time.time() + 5.0
    while time.time() < deadline:
        st = client.get("/api/transcribe/progress").get_json()
        if not st["running"]:
            break
        time.sleep(0.05)

    tasks_after = client.get("/api/transcribe/tasks").get_json()["tasks"]
    assert tasks_after[0]["trigger"] == "retry"
    assert tasks_after[0]["status"] == "completed"
    assert tasks_after[0]["completed"] == 1

    # Verify interrupted task recovery helper
    with app.app_context():
        ctx = get_viewer_context()
        cache = ctx.get_cache()
        cache.execute(
            """
            INSERT INTO transcription_tasks
                (trigger, mode, chat_id, chat_type, chat_name, status, total, started_at)
            VALUES ('scheduled', 'transcribe', '123456789', 'contact', 'Alice', 'running', 5, 100)
            """
        )
        cache.commit()
        recovered = mark_interrupted_tasks_failed(ctx)
        assert recovered == 1

    # Clear finished tasks
    clr = client.delete("/api/transcribe/tasks").get_json()
    assert clr["ok"] is True
    assert clr["deleted"] >= 2


def test_auto_transcribe_sweep_respects_schedule_and_transcribes_new_messages(
    tmp_path: Path, monkeypatch
):
    from wab_viewer.context import get_viewer_context
    from wab_viewer.transcription_scheduler import run_auto_transcribe_sweep

    app = _make_android_app(tmp_path, seed_fn=_seed_multiple_voice_notes)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    # Flag chat for automatic transcription
    res = client.post(
        "/api/transcribe/chat-prefs",
        json={"chat_id": "123456789", "chat_type": "contact", "auto_transcribe": True},
    )
    assert res.status_code == 200
    assert (
        client.get("/api/transcribe/chat-prefs?chat_id=123456789&chat_type=contact").get_json()[
            "auto_transcribe"
        ]
        is True
    )

    monkeypatch.setattr(
        "wab_viewer.transcriber.single.call_stt_api",
        lambda *args, **kwargs: ("Auto transcribed", [{"w": "Auto", "s": 0.0, "e": 0.3}], "word"),
    )

    # Enable schedule and force outside window -> sweep should do nothing
    client.post("/api/preferences", json={"key": "vt_schedule_enabled", "value": "1"})
    monkeypatch.setattr(
        "wab_viewer.transcription_scheduler.runner.is_within_schedule_window",
        lambda cfg, now=None: False,
    )
    with app.app_context():
        ctx = get_viewer_context()
        assert run_auto_transcribe_sweep(ctx, trigger="scheduled", ignore_schedule=False) == 0

    # Now inside window -> sweep transcribes the 2 archived voice notes (skipping missing #102)
    monkeypatch.setattr(
        "wab_viewer.transcription_scheduler.runner.is_within_schedule_window",
        lambda cfg, now=None: True,
    )
    monkeypatch.setattr(
        "wab_viewer.transcriber.batch.is_within_schedule_window",
        lambda cfg, now=None: True,
    )
    with app.app_context():
        ctx = get_viewer_context()
        assert run_auto_transcribe_sweep(ctx, trigger="scheduled", ignore_schedule=False) == 1

    summary = client.get(
        "/api/transcribe/chat-prefs?chat_id=123456789&chat_type=contact"
    ).get_json()["summary"]
    assert summary["done"] == 2
    assert summary["pending"] == 0
    assert summary["archived"] == 2
    assert summary["missing"] == 1


def test_parse_and_apply_replacement_rules():
    import pytest
    from wab_viewer.transcriber import apply_replacement_rules, parse_replacement_rules

    raw = """
    # Comment line should be ignored

    jon -> John
    new yorker -> NewYorker
    k8s -> Kubernetes cluster
    re:\\b([Vv])\\s?2\\b -> \\g<1>2
    """
    rules = parse_replacement_rules(raw)
    assert len(rules) == 4

    out = apply_replacement_rules(
        "jon and Jonathan read the New Yorker on k8s v 2",
        rules,
    )
    assert out == "John and Jonathan read the NewYorker on Kubernetes cluster v2"

    with pytest.raises(ValueError, match="Line 1"):
        parse_replacement_rules("missing separator")
    with pytest.raises(ValueError, match="Line 1"):
        parse_replacement_rules("re:[unclosed -> oops")


def test_replacement_preferences_validation_and_persistence(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    # Global valid & invalid
    assert (
        client.post(
            "/api/preferences",
            json={"key": "vt_replacements", "value": "jon -> John\nre:\\bk8s\\b -> Kubernetes"},
        ).status_code
        == 200
    )
    bad_global = client.post(
        "/api/preferences",
        json={"key": "vt_replacements", "value": "re:[bad -> test"},
    )
    assert bad_global.status_code == 400
    assert "Line 1" in bad_global.get_json()["error"]

    prefs = client.get("/api/preferences").get_json()
    assert "jon -> John" in prefs["vt_replacements"]

    # Per-chat valid & invalid
    assert (
        client.post(
            "/api/transcribe/chat-prefs",
            json={
                "chat_id": "123456789",
                "chat_type": "contact",
                "replacements": "alice -> Alicia",
            },
        ).status_code
        == 200
    )
    bad_chat = client.post(
        "/api/transcribe/chat-prefs",
        json={
            "chat_id": "123456789",
            "chat_type": "contact",
            "replacements": "no arrow here",
        },
    )
    assert bad_chat.status_code == 400
    chat_prefs = client.get(
        "/api/transcribe/chat-prefs?chat_id=123456789&chat_type=contact"
    ).get_json()
    assert chat_prefs["replacements"] == "alice -> Alicia"


def test_transcribe_and_cleanup_apply_replacement_rules(tmp_path: Path, monkeypatch):
    from wab_viewer.context import get_viewer_context
    from wab_viewer.transcriber import cleanup_single_message, transcribe_single_message

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"})
    client.post("/api/preferences", json={"key": "vt_llm_model", "value": "qwen2.5:7b"})
    client.post(
        "/api/preferences",
        json={"key": "vt_replacements", "value": "k8s -> Kubernetes cluster"},
    )
    client.post(
        "/api/transcribe/chat-prefs",
        json={
            "chat_id": "123456789",
            "chat_type": "contact",
            "auto_cleanup": True,
            "replacements": "jon -> John",
        },
    )

    long_stt = (
        "um jon uses k8s for all the production workloads and we should check "
        "whether the staging deployment needs to be updated before Friday afternoon"
    )
    monkeypatch.setattr(
        "wab_viewer.transcriber.single.call_stt_api",
        lambda *args, **kwargs: (
            long_stt,
            [
                {"w": tok, "s": float(i) * 0.3, "e": float(i) * 0.3 + 0.25}
                for i, tok in enumerate(long_stt.split())
            ],
            "word",
        ),
    )
    # Simulate an LLM summary that accidentally uses 'jon' and 'k8s'
    monkeypatch.setattr(
        "wab_viewer.transcriber.single.call_llm_cleanup",
        lambda raw_text, *args, **kwargs: "jon uses k8s for production.",
    )

    with app.app_context():
        ctx = get_viewer_context()
        cache_conn = ctx.get_cache()
        row = transcribe_single_message(
            ctx,
            cache_conn,
            msg_id=100,
            chat_id="123456789",
            chat_type="contact",
            archive_path="Contacts/Alice/Voice Notes/Sent/PTT-001.opus",
            timestamp_ms=1700000100000,
        )
        assert row["raw_text"].startswith("um John uses Kubernetes cluster")
        assert row["cleaned_text"] == "John uses Kubernetes cluster for production."
        raw_words = json.loads(row["raw_words_json"])
        assert [w["w"] for w in raw_words[:5]] == ["um", "John", "uses", "Kubernetes", "cluster"]
        clean_words = json.loads(row["clean_words_json"])
        assert clean_words == []

        # Re-running summary alone should also enforce the rules
        cleaned_row = cleanup_single_message(
            ctx,
            cache_conn,
            msg_id=100,
            chat_id="123456789",
            chat_type="contact",
            timestamp_ms=1700000100000,
        )
        assert cleaned_row["cleaned_text"] == "John uses Kubernetes cluster for production."


def test_convert_audio_to_wav_missing_ffmpeg(tmp_path: Path, monkeypatch):
    from wab_viewer.transcriber import convert_audio_to_wav

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: None)
    with pytest.raises(TranscriptionError, match="ffmpeg was not found"):
        convert_audio_to_wav(opus, 30)


def test_convert_audio_to_wav_ffmpeg_failure(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    from wab_viewer.transcriber import convert_audio_to_wav

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: "ffmpeg")

    def _fake_run(*_args, **_kwargs):
        return SimpleNamespace(returncode=1, stderr="Invalid data found")

    monkeypatch.setattr("wab_viewer.transcriber.subprocess.run", _fake_run)
    with pytest.raises(TranscriptionError, match="Invalid data found"):
        convert_audio_to_wav(opus, 30)


def test_convert_audio_to_wav_success(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    from wab_viewer.transcriber import convert_audio_to_wav

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: "ffmpeg")
    fake_wav = b"RIFF" + (b"\x00" * 40) + b"\x01\x02\x03\x04"

    def _fake_run(cmd, **_kwargs):
        Path(cmd[-1]).write_bytes(fake_wav)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("wab_viewer.transcriber.subprocess.run", _fake_run)
    assert convert_audio_to_wav(opus, 30) == fake_wav


def test_call_stt_api_auto_converts_on_400_and_caches_endpoint(tmp_path: Path, monkeypatch):
    import email.message
    import io
    import urllib.error

    from wab_viewer import transcriber

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    fake_wav = b"RIFF" + (b"\x00" * 40) + b"\x01\x02\x03\x04"

    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: "ffmpeg")
    monkeypatch.setattr(
        "wab_viewer.transcriber.stt_client.convert_audio_to_wav", lambda _p, _t: fake_wav
    )
    with transcriber._WAV_ONLY_LOCK:
        transcriber._WAV_ONLY_ENDPOINTS.clear()

    uploaded_bodies: list[bytes] = []

    class _FakeResp:
        def __init__(self, text: str) -> None:
            self._data = text.encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _n: int = -1) -> bytes:
            return self._data

    def _fake_urlopen(req, timeout=30):
        uploaded_bodies.append(req.data)
        if b'filename="PTT-001.opus"' in req.data:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                email.message.Message(),
                io.BytesIO(b"Only WAV supported"),
            )
        return _FakeResp('{"text":"hello","words":[{"word":"hello","start":0.0,"end":0.4}]}')

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    text, _words, _kind = call_stt_api(
        opus, "http://127.0.0.1:8080", "", "parakeet", "en", "", 30, convert_wav="auto"
    )
    assert text == "hello"
    assert len(uploaded_bodies) == 2
    assert b'filename="PTT-001.opus"' in uploaded_bodies[0]
    assert b'filename="PTT-001.wav"' in uploaded_bodies[1]
    assert b"Content-Type: audio/wav" in uploaded_bodies[1]

    # Second call to the same endpoint should pre-convert directly without a failed .opus attempt
    uploaded_bodies.clear()
    text2, _w2, _k2 = call_stt_api(
        opus, "http://127.0.0.1:8080", "", "parakeet", "en", "", 30, convert_wav="auto"
    )
    assert text2 == "hello"
    assert len(uploaded_bodies) == 1
    assert b'filename="PTT-001.wav"' in uploaded_bodies[0]

    with transcriber._WAV_ONLY_LOCK:
        transcriber._WAV_ONLY_ENDPOINTS.clear()


def test_call_stt_api_auto_does_not_cache_when_retry_fails(tmp_path: Path, monkeypatch):
    import email.message
    import io
    import urllib.error

    from wab_viewer import transcriber

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    fake_wav = b"RIFF" + (b"\x00" * 40) + b"\x01\x02\x03\x04"

    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: "ffmpeg")
    monkeypatch.setattr(
        "wab_viewer.transcriber.stt_client.convert_audio_to_wav", lambda _p, _t: fake_wav
    )
    with transcriber._WAV_ONLY_LOCK:
        transcriber._WAV_ONLY_ENDPOINTS.clear()

    def _always_400(req, timeout=30):
        raise urllib.error.HTTPError(
            req.full_url, 400, "Bad Request", email.message.Message(), io.BytesIO(b"Invalid model")
        )

    monkeypatch.setattr("urllib.request.urlopen", _always_400)
    with pytest.raises(TranscriptionError, match="Invalid model"):
        call_stt_api(
            opus, "http://127.0.0.1:8081", "", "bad-model", "en", "", 30, convert_wav="auto"
        )
    with transcriber._WAV_ONLY_LOCK:
        assert (
            "http://127.0.0.1:8081/v1/audio/transcriptions" not in transcriber._WAV_ONLY_ENDPOINTS
        )


def test_call_stt_api_off_mode_skips_ffmpeg(tmp_path: Path, monkeypatch):
    import email.message
    import io
    import urllib.error

    opus = tmp_path / "PTT-001.opus"
    opus.write_bytes(b"OggS\x00\x02")
    monkeypatch.setattr("wab_viewer.transcriber.shutil.which", lambda _name: "ffmpeg")

    def _always_415(req, timeout=30):
        raise urllib.error.HTTPError(
            req.full_url,
            415,
            "Unsupported Media Type",
            email.message.Message(),
            io.BytesIO(b"WAV only"),
        )

    monkeypatch.setattr("urllib.request.urlopen", _always_415)
    with pytest.raises(TranscriptionError, match="HTTP 415"):
        call_stt_api(opus, "http://127.0.0.1:8082", "", "parakeet", "en", "", 30, convert_wav="off")


def test_vt_convert_wav_pref_and_ffmpeg_status(tmp_path: Path):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    for val in ("auto", "always", "off"):
        res = client.post("/api/preferences", json={"key": "vt_convert_wav", "value": val})
        assert res.status_code == 200
    bad = client.post("/api/preferences", json={"key": "vt_convert_wav", "value": "invalid"})
    assert bad.status_code == 400
    tasks_res = client.get("/api/transcribe/tasks")
    assert tasks_res.status_code == 200
    assert isinstance(tasks_res.get_json()["ffmpeg_available"], bool)


class _FakeSseResponse:
    """Minimal line-oriented SSE mock response compatible with urllib.request."""

    def __init__(self, lines: list[bytes], content_type: str = "text/event-stream; charset=utf-8"):
        import io

        self._buf = io.BytesIO(b"".join(lines))
        self.headers = {"Content-Type": content_type}

    def readline(self, limit: int = -1) -> bytes:
        return self._buf.readline(limit)

    def read(self, limit: int = -1) -> bytes:
        return self._buf.read(limit)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_call_stt_api_streams_openai_and_speaches_sse(tmp_path: Path, monkeypatch):
    audio = tmp_path / "vn.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 44)

    # 1. OpenAI transcript.text.delta / transcript.text.done
    openai_sse = [
        b"event: transcript.text.delta\n",
        b'data: {"type":"transcript.text.delta","delta":"Hello"}\n',
        b"\n",
        b"event: transcript.text.delta\n",
        b'data: {"type":"transcript.text.delta","delta":" world"}\n',
        b"\n",
        b"event: transcript.text.done\n",
        b'data: {"type":"transcript.text.done","text":"Hello world!"}\n',
        b"\n",
        b"data: [DONE]\n\n",
    ]
    seen_req_bodies: list[bytes] = []

    def _openai_urlopen(req, timeout=30):
        seen_req_bodies.append(req.data or b"")
        return _FakeSseResponse(openai_sse)

    monkeypatch.setattr("urllib.request.urlopen", _openai_urlopen)
    chunks: list[str] = []
    text, words, kind = call_stt_api(
        audio,
        "http://127.0.0.1:8090",
        "",
        "gpt-4o-transcribe",
        "en",
        "",
        30,
        stream=True,
        on_text_chunk=chunks.append,
    )
    assert chunks == ["Hello", "Hello world", "Hello world!"]
    assert text == "Hello world!"
    assert words == []
    assert kind == "none"
    assert b'name="stream"\r\n\r\ntrue' in seen_req_bodies[0]

    # 2. Speaches incremental segment SSE with word timestamps
    speaches_sse = [
        b'data: {"text":"First part.","segments":[{"start":0.0,"end":1.0,"text":"First part.","words":[{"word":"First","start":0.0,"end":0.4},{"word":"part.","start":0.5,"end":1.0}]}]}\n\n',
        b'data: {"text":"Second part.","segments":[{"start":1.1,"end":2.0,"text":"Second part.","words":[{"word":"Second","start":1.1,"end":1.5},{"word":"part.","start":1.6,"end":2.0}]}]}\n\n',
    ]
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=30: _FakeSseResponse(speaches_sse)
    )
    chunks2: list[str] = []
    text2, words2, kind2 = call_stt_api(
        audio,
        "http://127.0.0.1:8091",
        "",
        "whisper-1",
        "en",
        "",
        30,
        stream=True,
        on_text_chunk=chunks2.append,
    )
    assert chunks2 == ["First part.", "First part. Second part."]
    assert text2 == "First part. Second part."
    assert kind2 == "word"
    assert [w["w"] for w in words2] == ["First", "part.", "Second", "part."]

    # 3. Cumulative snapshot SSE
    cumulative_sse = [
        b'data: {"text":"One","segments":[{"start":0.0,"end":0.5,"text":"One"}]}\n\n',
        b'data: {"text":"One two","segments":[{"start":0.0,"end":0.5,"text":"One"},{"start":0.6,"end":1.1,"text":"two"}]}\n\n',
    ]
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=30: _FakeSseResponse(cumulative_sse)
    )
    chunks3: list[str] = []
    text3, words3, kind3 = call_stt_api(
        audio,
        "http://127.0.0.1:8092",
        "",
        "whisper-1",
        "en",
        "",
        30,
        stream=True,
        on_text_chunk=chunks3.append,
    )
    assert chunks3 == ["One", "One two"]
    assert text3 == "One two"
    assert kind3 == "segment"
    assert len(words3) == 2


def test_call_stt_api_stream_fallback_on_json_and_400_rejection(tmp_path: Path, monkeypatch):
    import email.message
    import io
    import urllib.error

    from wab_viewer import transcriber

    audio = tmp_path / "vn.wav"
    audio.write_bytes(b"RIFF" + b"\x00" * 44)

    with transcriber._NON_STREAMING_LOCK:
        transcriber._NON_STREAMING_ENDPOINTS.clear()

    # 1. Server ignores stream=true and returns application/json
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=30: _FakeSseResponse(
            [b'{"text":"Plain json reply","words":[{"word":"Plain","start":0.0,"end":0.3}]}'],
            content_type="application/json",
        ),
    )
    text, words, kind = call_stt_api(
        audio, "http://127.0.0.1:8093", "", "whisper-1", "en", "", 30, stream=True
    )
    assert text == "Plain json reply"
    assert kind == "word"
    assert len(words) == 1

    # 2. Server rejects stream=true with HTTP 400 -> retries without stream and caches endpoint
    seen_bodies: list[bytes] = []

    def _reject_stream(req, timeout=30):
        body = req.data or b""
        seen_bodies.append(body)
        if b'name="stream"' in body:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                email.message.Message(),
                io.BytesIO(b"Unsupported parameter: stream"),
            )
        return _FakeSseResponse(
            [b'{"text":"Fallback ok"}'],
            content_type="application/json",
        )

    monkeypatch.setattr("urllib.request.urlopen", _reject_stream)
    try:
        t1, _, _ = call_stt_api(
            audio, "http://127.0.0.1:8094", "", "whisper-1", "en", "", 30, stream=True
        )
        assert t1 == "Fallback ok"
        assert len(seen_bodies) == 2
        assert b'name="stream"' in seen_bodies[0]
        assert b'name="stream"' not in seen_bodies[1]

        seen_bodies.clear()
        t2, _, _ = call_stt_api(
            audio, "http://127.0.0.1:8094", "", "whisper-1", "en", "", 30, stream=True
        )
        assert t2 == "Fallback ok"
        assert len(seen_bodies) == 1
        assert b'name="stream"' not in seen_bodies[0]
    finally:
        with transcriber._NON_STREAMING_LOCK:
            transcriber._NON_STREAMING_ENDPOINTS.clear()

    # 3. SSE error event raises TranscriptionError
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=30: _FakeSseResponse(
            [b"event: error\n", b'data: {"error":{"message":"Audio decode failed"}}\n\n']
        ),
    )
    with pytest.raises(TranscriptionError, match="Audio decode failed"):
        call_stt_api(audio, "http://127.0.0.1:8095", "", "whisper-1", "en", "", 30, stream=True)


def test_route_transcribe_message_sse_stream_and_validation(tmp_path: Path, monkeypatch):
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    # Disabled upfront -> 400 JSON before streaming
    res_disabled = client.post(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact", "stream": True},
    )
    assert res_disabled.status_code == 400
    assert res_disabled.is_json

    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"})
    client.post("/api/preferences", json={"key": "vt_llm_model", "value": "llama3"})
    client.post(
        "/api/transcribe/chat-prefs",
        json={"chat_id": "123456789", "chat_type": "contact", "auto_cleanup": True},
    )

    sse_full_text = (
        "um hello Alice, I wanted to share a quick update about the project timeline "
        "and confirm our meeting schedule for Thursday afternoon"
    )
    sse_lines = [
        b'data: {"type":"transcript.text.delta","delta":"um hello"}\n\n',
        b'data: {"type":"transcript.text.delta","delta":" Alice"}\n\n',
        (
            f"data: {json.dumps({'type': 'transcript.text.done', 'text': sse_full_text})}\n\n"
        ).encode(),
    ]

    class _CleanupResp:
        def read(self, n=-1):
            return json.dumps({"choices": [{"message": {"content": "Hello Alice"}}]}).encode(
                "utf-8"
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=30):
        if req.full_url.endswith("/v1/audio/transcriptions"):
            return _FakeSseResponse(sse_lines)
        return _CleanupResp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    res = client.post(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact", "stream": True},
    )
    assert res.status_code == 200
    assert "text/event-stream" in res.content_type
    raw_sse = res.get_data(as_text=True)
    assert "event: delta" in raw_sse
    assert '"um hello"' in raw_sse
    assert '"um hello Alice, I wanted to share' in raw_sse
    assert "event: status" in raw_sse
    assert '"cleaning_up"' in raw_sse
    assert "event: done" in raw_sse
    assert '"Hello Alice"' in raw_sse

    # Verify DB persistence after SSE stream finished
    msgs = client.get("/api/messages?chat_id=123456789&chat_type=contact").get_json()
    vn = next(m for m in msgs if m["msg_id"] == 100)
    assert vn["transcription"]["raw_text"] == sse_full_text
    assert vn["transcription"]["cleaned_text"] == "Hello Alice"


def test_batch_streaming_only_when_message_is_displayed(tmp_path: Path, monkeypatch):
    import threading
    import time

    app = _make_android_app(tmp_path, seed_fn=_seed_multiple_voice_notes)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    # Mark ONLY msg 100 as currently displayed (msg 101 is not displayed)
    init_prog = client.get(
        "/api/transcribe/progress?chat_id=123456789&chat_type=contact&visible_ids=100"
    )
    assert init_prog.status_code == 200

    first_streaming = threading.Event()
    release_first = threading.Event()
    recorded_calls: list[tuple[str, bool]] = []

    def _fake_stt(audio_path, *args, **kwargs):
        is_stream = bool(kwargs.get("stream", False))
        cb = kwargs.get("on_text_chunk")
        recorded_calls.append((audio_path.name, is_stream))
        if audio_path.name == "PTT-001.opus":
            if cb is not None:
                cb("Partial live text")
            first_streaming.set()
            release_first.wait(timeout=5.0)
            return "Partial live text complete", [], "none"
        return "Offscreen note", [{"w": "Offscreen", "s": 0.0, "e": 0.4}], "word"

    monkeypatch.setattr("wab_viewer.transcriber.single.call_stt_api", _fake_stt)

    res = client.post(
        "/api/transcribe/chat",
        json={"chat_id": "123456789", "chat_type": "contact"},
    )
    assert res.status_code == 200
    assert first_streaming.wait(timeout=5.0)

    # Progress poll WITHOUT visible_ids or for a different message hides active_stream
    prog_no_vis = client.get("/api/transcribe/progress").get_json()
    assert prog_no_vis["active_stream"] is None
    prog_other = client.get(
        "/api/transcribe/progress?chat_id=123456789&chat_type=contact&visible_ids=101"
    ).get_json()
    assert prog_other["active_stream"] is None

    # Progress poll WITH msg 100 displayed surfaces active_stream
    prog_vis = client.get(
        "/api/transcribe/progress?chat_id=123456789&chat_type=contact&visible_ids=100"
    ).get_json()
    assert prog_vis["active_stream"] == {
        "msg_id": 100,
        "chat_id": "123456789",
        "chat_type": "contact",
        "text": "Partial live text",
        "stage": "transcribing",
    }

    release_first.set()
    for _ in range(40):
        prog = client.get("/api/transcribe/progress").get_json()
        if not prog["running"]:
            break
        time.sleep(0.05)

    assert recorded_calls == [("PTT-001.opus", True), ("PTT-002.opus", False)]


def test_vt_stream_disabled_by_default_in_message_and_batch(tmp_path: Path, monkeypatch):
    import time

    from wab_viewer.transcriber import get_vt_config

    app = _make_android_app(tmp_path, seed_fn=_seed_multiple_voice_notes)
    client = app.test_client()
    ctx = app.extensions["viewer"]

    # Default config has stream_enabled=False
    assert get_vt_config(ctx.get_cache())["stream_enabled"] is False

    # Preference validation accepts "0"/"1" and rejects invalid values
    assert (
        client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "1"}).status_code
        == 200
    )
    assert get_vt_config(ctx.get_cache())["stream_enabled"] is True
    assert (
        client.post("/api/preferences", json={"key": "vt_stream_enabled", "value": "0"}).status_code
        == 200
    )
    assert get_vt_config(ctx.get_cache())["stream_enabled"] is False
    assert (
        client.post(
            "/api/preferences", json={"key": "vt_stream_enabled", "value": "invalid"}
        ).status_code
        == 400
    )

    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    # Mark msg 100 as visible in the viewport
    client.get("/api/transcribe/progress?chat_id=123456789&chat_type=contact&visible_ids=100")

    seen_calls: list[tuple[str, bool]] = []

    def _fake_stt(audio_path, *args, **kwargs):
        seen_calls.append((audio_path.name, bool(kwargs.get("stream", False))))
        return f"Transcript for {audio_path.name}", [], "none"

    monkeypatch.setattr("wab_viewer.transcriber.single.call_stt_api", _fake_stt)

    # Single-message request with stream=True still runs non-streaming JSON when vt_stream_enabled='0'
    res_msg = client.post(
        "/api/transcribe/message",
        json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact", "stream": True},
    )
    assert res_msg.status_code == 200
    assert res_msg.is_json
    assert "text/event-stream" not in res_msg.content_type
    assert res_msg.get_json()["transcription"]["raw_text"] == "Transcript for PTT-001.opus"
    assert seen_calls == [("PTT-001.opus", False)]

    seen_calls.clear()
    # Batch transcription also does not stream displayed messages when vt_stream_enabled='0'
    res_batch = client.post(
        "/api/transcribe/chat",
        json={"chat_id": "123456789", "chat_type": "contact", "overwrite": True},
    )
    assert res_batch.status_code == 200
    for _ in range(40):
        prog = client.get(
            "/api/transcribe/progress?chat_id=123456789&chat_type=contact&visible_ids=100"
        ).get_json()
        assert prog["active_stream"] is None
        if not prog["running"]:
            break
        time.sleep(0.05)

    assert seen_calls == [("PTT-001.opus", False), ("PTT-002.opus", False)]


def test_delete_and_update_transcription_do_not_rebuild_fts_index(tmp_path: Path, monkeypatch):
    """Deleting or updating a single transcription mutates only its FTS5 row without rebuilding."""
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_cleanup_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_llm_url", "value": "http://localhost:11434"})
    client.post("/api/preferences", json={"key": "vt_llm_model", "value": "llama3"})

    long_unique_raw = (
        "uniquealpha transcript with enough words to exceed the minimum length "
        "threshold for stage two AI summary generation in this test"
    )
    with patch(
        "wab_viewer.transcriber.single.call_stt_api",
        return_value=(long_unique_raw, [], "none"),
    ):
        res = client.post(
            "/api/transcribe/message",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res.status_code == 200

    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        _build_fts_chat(cache, "android", str(tmp_path / "msgstore.db"), "123456789", "contact")
        # Seed additional indexed chats and unrelated FTS entries that must remain untouched.
        for idx in range(1, 15):
            cid = f"999000{idx}"
            rowid = 9000 + idx
            cache.execute(
                "INSERT INTO indexed_chats (chat_id, chat_type) VALUES (?, 'contact')",
                (cid,),
            )
            cache.execute(
                "INSERT INTO message_index (rowid, chat_id, chat_type, timestamp_ms) "
                "VALUES (?, ?, 'contact', 1700000000000)",
                (rowid, cid),
            )
            cache.execute(
                "INSERT INTO message_index_fts (rowid, text_body) VALUES (?, ?)",
                (rowid, f"untouchedchat{idx}"),
            )
        cache.commit()

        # Guard: full FTS rebuild/clear must NEVER be invoked.
        monkeypatch.setattr(
            "wab_viewer.fts.rebuild_indexed_fts",
            lambda *a, **kw: pytest.fail("rebuild_indexed_fts should not be called"),
        )
        monkeypatch.setattr(
            "wab_viewer.fts._clear_fts_index",
            lambda *a, **kw: pytest.fail("_clear_fts_index should not be called"),
        )

        # Stage 2 cleanup updates only msg 100 in FTS5
        with patch(
            "wab_viewer.transcriber.single.call_llm_cleanup",
            return_value="uniquebeta cleaned",
        ):
            res_clean = client.post(
                "/api/transcribe/cleanup",
                json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
            )
            assert res_clean.status_code == 200

        assert [
            r[0]
            for r in cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'uniquealpha'"
            ).fetchall()
        ] == [100]
        assert [
            r[0]
            for r in cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'uniquebeta'"
            ).fetchall()
        ] == [100]

        # Delete removes only msg 100 from FTS5, keeps all 15 indexed_chats and integrity intact
        res_del = client.delete(
            "/api/transcribe/message",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res_del.status_code == 200
        assert (
            cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'uniquebeta'"
            ).fetchall()
            == []
        )
        assert cache.execute("SELECT COUNT(*) FROM indexed_chats").fetchone()[0] == 15
        for idx in range(1, 15):
            assert [
                r[0]
                for r in cache.execute(
                    f"SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'untouchedchat{idx}'"
                ).fetchall()
            ] == [9000 + idx]
        # FTS5 integrity-check must succeed cleanly (no negative/orphaned docsize entries)
        cache.execute("INSERT INTO message_index_fts(message_index_fts) VALUES('integrity-check')")
    finally:
        cache.close()


def test_legacy_v4_transcription_delete_without_fts_text(tmp_path: Path):
    """Migrated v4 rows with fts_indexed=1 and fts_text=NULL still purge cleanly from FTS5."""
    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        cache.execute(
            "INSERT INTO message_index (rowid, chat_id, chat_type, timestamp_ms) "
            "VALUES (100, '123456789', 'contact', 1700000100000)"
        )
        cache.execute(
            "INSERT INTO message_index_fts (rowid, text_body) VALUES (100, 'legacyphrase')"
        )
        cache.execute(
            """
            INSERT INTO voice_transcriptions (
                msg_id, chat_id, chat_type, archive_path, raw_text,
                status, fts_indexed, fts_text, created_at, updated_at
            ) VALUES (100, '123456789', 'contact', 'Media/a.opus', 'legacyphrase', 'done', 1, NULL, 100, 100)
            """
        )
        cache.commit()

        res = client.delete(
            "/api/transcribe/message",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res.status_code == 200
        assert (
            cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'legacyphrase'"
            ).fetchall()
            == []
        )
        cache.execute("INSERT INTO message_index_fts(message_index_fts) VALUES('integrity-check')")
    finally:
        cache.close()


def test_iter_sse_events_handles_lines_over_64k():
    """SSE lines exceeding 64 KiB readline chunk size are reassembled before decoding."""
    from wab_viewer.transcriber import _iter_sse_events

    big_text = "x" * 70000
    full_line = (f'data: {{"text": "{big_text}"}}\n\n').encode()

    class _ChunkedResp:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._pos = 0

        def readline(self, limit: int = 65536) -> bytes:
            if self._pos >= len(self._data):
                return b""
            nl = self._data.find(b"\n", self._pos)
            end = len(self._data) if nl == -1 else nl + 1
            end = min(end, self._pos + limit)
            chunk = self._data[self._pos : end]
            self._pos = end
            return chunk

    events = list(_iter_sse_events(_ChunkedResp(full_line)))
    assert len(events) == 1
    payload = json.loads(events[0][1])
    assert payload["text"] == big_text


def test_replacement_template_validation_and_trailing_dot_ssrf(tmp_path: Path):
    """Invalid replacement templates fail validation (400) and trailing-dot metadata hosts are blocked."""
    from wab_viewer.transcriber import parse_replacement_rules

    for bad_rule in (r"foo -> \1", r"re:(a) -> \2", r"re:(?P<x>a) -> \g<missing>", r"foo -> \x"):
        with pytest.raises(ValueError, match="invalid replacement template"):
            parse_replacement_rules(bad_rule)

    assert viewer_db_cache.validate_endpoint_url("http://metadata.google.internal./") is not None
    assert viewer_db_cache.validate_endpoint_url("http://metadata./") is not None

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()

    r1 = client.post("/api/preferences", json={"key": "vt_replacements", "value": r"foo -> \1"})
    assert r1.status_code == 400

    r2 = client.post(
        "/api/transcribe/chat-prefs",
        json={
            "chat_id": "123456789",
            "chat_type": "contact",
            "replacements": r"re:(a) -> \g<nope>",
        },
    )
    assert r2.status_code == 400

    # Malformed port in /api/transcribe/test must return 400, not raise ValueError 500
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})
    client.post("/api/preferences", json={"key": "vt_stt_api_key", "value": "secret-token"})
    r3 = client.post(
        "/api/transcribe/test",
        json={"kind": "stt", "url": "http://localhost:99999", "api_key": "__WAB_SECRET_SET__"},
    )
    assert r3.status_code == 400


def test_call_llm_cleanup_rejects_null_and_empty_short_output():
    """LLM cleanup rejects null content or empty strings even on short raw text."""

    class _Resp:
        def __init__(self, body: dict) -> None:
            self._raw = json.dumps(body).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _n: int = -1) -> bytes:
            return self._raw

    with patch(
        "wab_viewer.transcriber.cleanup._open_no_redirect",
        return_value=_Resp({"choices": [{"message": {"content": None}}]}),
    ):
        with pytest.raises(TranscriptionError, match="Unexpected response from summary LLM"):
            call_llm_cleanup("hi", "http://127.0.0.1:8080", "", "test-model", 15)

    with patch(
        "wab_viewer.transcriber.cleanup._open_no_redirect",
        return_value=_Resp({"choices": [{"message": {"content": "<think>hmm</think>   "}}]}),
    ):
        with pytest.raises(TranscriptionError, match="empty output"):
            call_llm_cleanup("short note", "http://127.0.0.1:8080", "", "test-model", 15)


def test_sweep_reservation_blocks_concurrent_retry_and_run_scheduled(tmp_path: Path):
    """Reserve/release sweep prevents concurrent batch launches across retry-failed and run-scheduled."""
    from wab_viewer.context import get_viewer_context
    from wab_viewer.transcription_scheduler import release_vt_sweep, reserve_vt_sweep

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    client = app.test_client()
    with app.app_context():
        ctx = get_viewer_context()

    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://127.0.0.1:8000"})

    assert reserve_vt_sweep(ctx, "retry") is True
    try:
        res_sched = client.post("/api/transcribe/run-scheduled")
        assert res_sched.status_code == 409
        res_retry = client.post("/api/transcribe/tasks/retry-failed")
        assert res_retry.status_code == 409
    finally:
        release_vt_sweep(ctx)


def test_scheduler_loop_preserves_fingerprint_on_abort(tmp_path: Path):
    """Aborted auto-transcribe sweep must not mark vt_last_fingerprint as completed."""
    from wab_viewer.context import get_viewer_context
    from wab_viewer.transcription_scheduler import _scheduler_loop

    app = _make_android_app(tmp_path, seed_fn=_seed_voice_note)
    with app.app_context():
        ctx = get_viewer_context()
    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        cache.execute(
            "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('vt_enabled', '1')"
        )
        cache.execute(
            "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('vt_stt_url', 'http://127.0.0.1:8000')"
        )
        cache.execute(
            "INSERT INTO chat_transcription_prefs (chat_id, chat_type, auto_transcribe) VALUES ('123456789', 'contact', 1)"
        )
        cache.commit()
    finally:
        cache.close()

    def _aborted_sweep(c, **_kw):
        with c.vt_lock:
            c.vt_state["aborted_reason"] = "Circuit breaker tripped"
        c.vt_scheduler_stop.set()
        return 1

    with (
        patch(
            "wab_viewer.transcription_scheduler.runner.run_auto_transcribe_sweep",
            side_effect=_aborted_sweep,
        ),
        patch.object(ctx.vt_scheduler_stop, "wait", return_value=False),
    ):
        _scheduler_loop(ctx, poll_interval=0.1)

    cache = viewer_db_cache._open_cache_db(tmp_path)
    try:
        row = cache.execute(
            "SELECT value FROM sync_meta WHERE key = 'vt_last_fingerprint'"
        ).fetchone()
        assert row is None
    finally:
        cache.close()

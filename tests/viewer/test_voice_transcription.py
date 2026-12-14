"""Tests for external voice message transcription, cleanup, FTS5, and routes."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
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
        user_msg = body["messages"][1]["content"]
        calls.append(user_msg)
        return _FakeResp(user_msg)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    out = call_llm_cleanup(long_text, "http://localhost:11434", "", "llama3.2", 30)
    assert len(calls) >= 2
    assert len(out) > 1000

    # Length-ratio guard rejects overly short output
    def fake_short_urlopen(req, timeout=300):
        return _FakeResp("Too short")

    monkeypatch.setattr("urllib.request.urlopen", fake_short_urlopen)
    with pytest.raises(TranscriptionError, match="length-ratio guard"):
        call_llm_cleanup(
            "This is a fairly long voice message with plenty of words that should not be summarized.",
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

    # Check user_version == 3
    cache_conn = viewer_db_cache._open_cache_db(tmp_path)
    assert cache_conn.execute("PRAGMA user_version").fetchone()[0] == 3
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
    with patch("wab_viewer.transcriber.call_stt_api", return_value=stt_mock_return) as mock_stt:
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

    # Stage 2 cleanup
    with patch("wab_viewer.transcriber.call_llm_cleanup", return_value="Hello Alice."):
        rc = client.post(
            "/api/transcribe/cleanup",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert rc.status_code == 200
        tc = rc.get_json()["transcription"]
        assert tc["cleaned_text"] == "Hello Alice."
        assert len(tc["clean_words"]) == 2

    # Hydration in /api/messages
    msgs = client.get("/api/messages?chat_id=123456789&chat_type=contact").get_json()
    m100 = next(m for m in msgs if m["msg_id"] == 100)
    assert m100["transcription"]["cleaned_text"] == "Hello Alice."

    # FTS5 search & clear/rebuild preservation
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

    search_res = client.get("/api/search?q=Alice").get_json()
    hit = next((r for r in search_res["results"] if r["msg_id"] == 100), None)
    assert hit is not None
    assert hit["text_body"] == "Hello Alice."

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
    pres_conn = sqlite3.connect(str(pres_path))
    pres_conn.execute(
        """
        CREATE TABLE preserved_messages (
            chat_id TEXT NOT NULL,
            chat_type TEXT NOT NULL,
            chat_display_name TEXT,
            sender_name TEXT,
            from_me INTEGER NOT NULL DEFAULT 0,
            timestamp_ms INTEGER NOT NULL,
            message_type INTEGER,
            media_type TEXT,
            text_body TEXT,
            archive_path TEXT,
            original_path TEXT,
            source_platform TEXT,
            deleted_detected_at INTEGER
        )
        """
    )
    rel = "Contacts/Alice/Voice Notes/Received/PTT-PRES.opus"
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"OggS-preserved")

    pres_conn.execute(
        """
        INSERT INTO preserved_messages (
            chat_id, chat_type, chat_display_name, sender_name, from_me,
            timestamp_ms, message_type, media_type, text_body, archive_path,
            original_path, source_platform, deleted_detected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "123456789",
            "contact",
            "Alice",
            "Alice",
            0,
            1700000300000,
            2,
            "audio",
            None,
            rel,
            rel,
            "android",
            1700000400000,
        ),
    )
    pres_conn.commit()
    pres_conn.close()

    app = _make_android_app(tmp_path)
    client = app.test_client()
    client.post("/api/preferences", json={"key": "vt_enabled", "value": "1"})
    client.post("/api/preferences", json={"key": "vt_stt_url", "value": "http://localhost:8000"})

    with patch(
        "wab_viewer.transcriber.call_stt_api",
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
        "wab_viewer.transcriber.call_stt_api",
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

    def fake_urlopen(req, timeout=30):
        if req.full_url.endswith("/v1/audio/transcriptions"):
            return _FakeResp({"text": "um alpha original phrase"})
        return _FakeResp({"choices": [{"message": {"content": "beta cleaned phrase"}}]})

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

        # Cleanup updates text -> immediate rebuild replaces alpha with beta
        res2 = client.post(
            "/api/transcribe/cleanup",
            json={"msg_id": 100, "chat_id": "123456789", "chat_type": "contact"},
        )
        assert res2.status_code == 200
        assert (
            cache.execute(
                "SELECT rowid FROM message_index_fts WHERE message_index_fts MATCH 'alpha'"
            ).fetchall()
            == []
        )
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
        # Seed a completed dedup row without cleanup
        cache.execute(
            """
            INSERT INTO voice_transcriptions
                (msg_id, chat_id, chat_type, archive_path, raw_text, cleaned_text,
                 raw_words_json, clean_words_json, timing_kind, language, stt_model,
                 cleanup_model, status, fts_indexed, created_at, updated_at)
            VALUES
                (99, 'other', 'contact', 'Contacts/Alice/Voice Notes/Sent/PTT-001.opus', 'uh deduplicated raw text here',
                 NULL, '[{"w":"uh","s":0.0,"e":0.2}]', NULL, 'word', 'auto', 'whisper-1',
                 NULL, 'done', 0, 100, 100)
            """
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

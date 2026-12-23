"""Unit tests for wab_viewer.export.fetcher edge cases, media estimation, and reactions."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.conftest import make_archive_db, make_ios_db, make_preserved_db
from tests.viewer.conftest import _make_android_app
from wab_viewer import main as viewer
from wab_viewer.context import get_app_viewer_context
from wab_viewer.export import fetcher
from wab_viewer.queries.sql_builder import _APPLE_EPOCH_OFFSET


def test_resolve_export_media_path_guards(tmp_path: Path) -> None:
    """Empty, missing, or directory archive paths resolve to None; real files resolve cleanly."""
    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)

    assert fetcher.resolve_export_media_path(ctx, None) is None
    assert fetcher.resolve_export_media_path(ctx, "") is None
    assert fetcher.resolve_export_media_path(ctx, "missing/photo.jpg") is None

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    assert fetcher.resolve_export_media_path(ctx, "subdir") is None

    real_file = tmp_path / "photo.jpg"
    real_file.write_bytes(b"\xff\xd8\xff\xe0synthetic")
    assert fetcher.resolve_export_media_path(ctx, "photo.jpg") == real_file


def test_build_time_filter_sql_android_and_ios() -> None:
    """Verify Android ms bounds and iOS Apple-epoch offset conversion."""
    assert fetcher._build_time_filter_sql("android", "m.timestamp", None, None) == ("", [])

    sql_and, params_and = fetcher._build_time_filter_sql("android", "m.timestamp", 1000, 5000)
    assert "m.timestamp >= ?" in sql_and
    assert "m.timestamp <= ?" in sql_and
    assert params_and == [1000, 5000]

    start_ms = 1_700_000_010_000
    end_ms = 1_700_000_050_000
    sql_ios, params_ios = fetcher._build_time_filter_sql("ios", "m.ZMESSAGEDATE", start_ms, end_ms)
    assert "m.ZMESSAGEDATE" in sql_ios
    assert len(params_ios) == 2
    assert params_ios[0] == (start_ms / 1000.0) - _APPLE_EPOCH_OFFSET
    assert params_ios[1] == pytest.approx(
        ((end_ms / 1000.0) - _APPLE_EPOCH_OFFSET) + 0.001, abs=1e-6
    )


def test_estimate_chat_export_media_and_preserved_stats(tmp_path: Path) -> None:
    """Aggregate real on-disk image/video sizes and preserved_messages totals without double counting."""

    def _seed(wa_conn, archive_conn, root: Path) -> None:
        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (40, '15550140')")
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
            "VALUES (40, 40, NULL, 0, 1700000040000, 403)"
        )
        # Image present on disk
        img_rel = "Alice/img1.jpg"
        (root / "Alice").mkdir(parents=True, exist_ok=True)
        (root / "Alice" / "img1.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"a" * 96)
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (401, 40, 0, 40, 1700000010000, 'Photo note', 1)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (401, ?, 'img1.jpg', 'image/jpeg')",
            (img_rel,),
        )
        archive_conn.execute(
            "INSERT INTO files (original_path, md5) VALUES (?, x'deadbeef')",
            (img_rel,),
        )
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            (img_rel, img_rel),
        )
        # Video present on disk
        vid_rel = "Alice/vid1.mp4"
        (root / "Alice" / "vid1.mp4").write_bytes(b"\x00\x00\x00\x18ftyp" + b"v" * 190)
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (402, 40, 0, 40, 1700000020000, 'Video note', 3)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (402, ?, 'vid1.mp4', 'video/mp4')",
            (vid_rel,),
        )
        archive_conn.execute(
            "INSERT INTO files (original_path, md5) VALUES (?, x'cafebabe')",
            (vid_rel,),
        )
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            (vid_rel, vid_rel),
        )
        # Missing on disk (must be skipped in byte/count totals)
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (403, 40, 1, 40, 1700000030000, 'Missing file', 1)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (403, 'Alice/missing.jpg', 'missing.jpg', 'image/jpeg')"
        )
        wa_conn.commit()
        archive_conn.commit()

    pres_conn = make_preserved_db(tmp_path / "preserved_messages.db")
    pres_conn.execute(
        """
        INSERT INTO preserved_messages
        (chat_id, chat_type, stanza_id, msg_id, timestamp_ms, sender, sender_jid, from_me,
         text_body, media_type, archive_path, preserved_at, preservation_reason, source_platform)
        VALUES ('40', 'contact', 'p-1', 9001, 1700000005000, 'Alice', '15550140@s.whatsapp.net', 0,
                'Earlier deleted message', 'text', NULL, '2026-01-01T00:00:00Z', 'deleted', 'android')
        """
    )
    pres_conn.commit()
    pres_conn.close()

    app = _make_android_app(tmp_path, _seed)
    ctx = get_app_viewer_context(app)

    est = fetcher.estimate_chat_export(ctx, "40", "contact", 1700000000000, 1700000050000)
    assert est["message_count"] == 4
    assert est["media_count"] == 2
    assert est["video_count"] == 1
    assert est["media_bytes"] == 298
    assert est["video_bytes"] == 198
    assert est["first_ts_ms"] == 1700000005000
    assert est["last_ts_ms"] == 1700000030000
    assert est["estimated_md_words"] > 0


def test_attach_reactions_readonly_android_cache_and_wa_fallback(tmp_path: Path) -> None:
    """Android readonly reaction loader combines reactions_cache and WA DB without mutating cache."""

    def _seed(wa_conn, archive_conn, root: Path) -> None:
        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (50, '15550150')")
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
            "VALUES (50, 50, NULL, 0, 1700000020000, 502)"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (501, 50, 0, 50, 1700000010000, 'Cached rx', 0)"
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (502, 50, 0, 50, 1700000020000, 'Uncached rx', 0)"
        )
        wa_conn.execute(
            "CREATE TABLE IF NOT EXISTS message_add_on ("
            "_id INTEGER PRIMARY KEY, parent_message_row_id INTEGER, message_add_on_type INTEGER)"
        )
        wa_conn.execute(
            "CREATE TABLE IF NOT EXISTS message_add_on_reaction ("
            "message_add_on_row_id INTEGER, reaction TEXT)"
        )
        wa_conn.execute("INSERT INTO message_add_on VALUES (1, 502, 56)")
        wa_conn.execute("INSERT INTO message_add_on_reaction VALUES (1, '❤️')")
        archive_conn.execute(
            "INSERT INTO reactions_cache (chat_id, msg_id, reactions) VALUES ('50', 501, '👍')"
        )
        wa_conn.commit()
        archive_conn.commit()

    app = _make_android_app(tmp_path, _seed)
    ctx = get_app_viewer_context(app)
    wa_conn = ctx.get_wa()
    arch_conn = ctx.get_archive()
    assert wa_conn is not None

    rows = [{"msg_id": 501}, {"msg_id": 502}]
    fetcher._attach_reactions_readonly(rows, ctx, wa_conn, arch_conn, "50")
    assert rows[0]["reactions"] == "👍"
    assert rows[1]["reactions"] == "❤️"

    # Must NOT write back into reactions_cache
    cached = arch_conn.execute(
        "SELECT COUNT(*) FROM reactions_cache WHERE chat_id = '50' AND msg_id = 502"
    ).fetchone()[0]
    assert cached == 0


def test_iter_chat_messages_batched_preserved_only_fallback(tmp_path: Path) -> None:
    """When WA DB is absent, yield preserved messages and calls across batches."""
    pres_conn = make_preserved_db(tmp_path / "preserved_messages.db")
    for idx in range(3):
        pres_conn.execute(
            """
            INSERT INTO preserved_messages
            (chat_id, chat_type, stanza_id, msg_id, timestamp_ms, sender, sender_jid, from_me,
             text_body, media_type, archive_path, preserved_at, preservation_reason, source_platform)
            VALUES ('77', 'contact', ?, ?, ?, 'Alice', '15550177@s.whatsapp.net', 0,
                    ?, 'text', NULL, '2026-01-01T00:00:00Z', 'deleted', 'android')
            """,
            (f"pm-{idx}", 9100 + idx, 1700000001000 + idx * 1000, f"Preserved {idx}"),
        )
    pres_conn.commit()
    pres_conn.close()

    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)

    with patch.object(ctx, "get_wa", return_value=None):
        batches = list(
            fetcher.iter_chat_messages_batched(ctx, "77", "contact", None, None, batch_size=2)
        )
    assert [len(b) for b in batches] == [2, 1]
    texts = [m["text_body"] for b in batches for m in b]
    assert texts == ["Preserved 0", "Preserved 1", "Preserved 2"]


def test_iter_chat_messages_batched_preserved_only_chat_with_active_wa_conn(tmp_path: Path) -> None:
    """Preserved-only chats with an active WA DB must export in ASC order with rowid tie-breaking."""
    pres_conn = make_preserved_db(tmp_path / "preserved_messages.db")
    rows = [
        ("pm-0", 9100, 1700000001000, "First"),
        ("pm-1", 9101, 1700000002000, "Same TS A"),
        ("pm-2", 9102, 1700000002000, "Same TS B"),
        ("pm-3", 9103, 1700000003000, "Last"),
        # Empty preserved stub should be filtered out
        ("pm-empty", 9104, 1700000002500, ""),
    ]
    for stanza, msg_id, ts, body in rows:
        pres_conn.execute(
            """
            INSERT INTO preserved_messages
            (chat_id, chat_type, stanza_id, msg_id, timestamp_ms, sender, sender_jid, from_me,
             text_body, media_type, archive_path, preserved_at, preservation_reason, source_platform)
            VALUES ('77', 'contact', ?, ?, ?, 'Alice', '15550177@s.whatsapp.net', 0,
                    ?, 'text', NULL, '2026-01-01T00:00:00Z', 'deleted', 'android')
            """,
            (stanza, msg_id, ts, body),
        )
    pres_conn.commit()
    pres_conn.close()

    app = _make_android_app(tmp_path)
    ctx = get_app_viewer_context(app)

    # Active WA DB present (0 live messages for chat '77')
    batches_live_db = list(
        fetcher.iter_chat_messages_batched(ctx, "77", "contact", None, None, batch_size=10)
    )
    texts_live_db = [m["text_body"] for b in batches_live_db for m in b]
    assert texts_live_db == ["First", "Same TS A", "Same TS B", "Last"]

    # Fallback when WA DB is absent should match identical order and stub filtering
    with patch.object(ctx, "get_wa", return_value=None):
        batches_no_db = list(
            fetcher.iter_chat_messages_batched(ctx, "77", "contact", None, None, batch_size=2)
        )
    assert [len(b) for b in batches_no_db] == [2, 2]
    texts_no_db = [m["text_body"] for b in batches_no_db for m in b]
    assert texts_no_db == ["First", "Same TS A", "Same TS B", "Last"]


def test_ios_export_estimate_reactions_and_pagination(tmp_path: Path) -> None:
    """Exercise iOS estimation, Apple-epoch keyset pagination, and readonly reaction attachment."""
    ios_db_path = tmp_path / "ChatStorage.sqlite"
    ios_conn = make_ios_db(ios_db_path)
    ios_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE) "
        "VALUES (1, '15550160@s.whatsapp.net', 'Alice', 721737605.0)"
    )
    for idx in range(5):
        ios_conn.execute(
            "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
            "VALUES (?, 1, ?, ?, ?, 0)",
            (idx + 1, idx % 2, 721737600.0 + idx, f"iOS msg {idx}"),
        )
    ios_conn.commit()
    ios_conn.close()

    archive_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    archive_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    ctx = get_app_viewer_context(app)

    est = fetcher.estimate_chat_export(ctx, "1", "contact", None, None)
    assert est["message_count"] == 5

    batches = list(
        fetcher.iter_chat_messages_batched(ctx, "1", "contact", None, None, batch_size=2)
    )
    assert [len(b) for b in batches] == [2, 2, 1]
    assert [m["text_body"] for b in batches for m in b] == [f"iOS msg {i}" for i in range(5)]

    # Verify iOS reaction formatting branch
    wa_conn = ctx.get_wa()
    arch_conn = ctx.get_archive()
    assert wa_conn is not None
    rows = [{"msg_id": 1}, {"msg_id": 2}]
    with (
        patch.object(ctx, "caps", replace(ctx.caps, has_ios_reactions=True)),
        patch.object(
            fetcher,
            "_ios_reactions",
            return_value={1: [("15550160@s.whatsapp.net", "🔥", 0), ("me", "👍", 1)]},
        ),
    ):
        fetcher._attach_reactions_readonly(rows, ctx, wa_conn, arch_conn, "1")
    assert rows[0]["reactions"] == "🔥,👍"
    assert rows[0]["reactions_from_me"] == "0,1"
    assert rows[1]["reactions"] is None

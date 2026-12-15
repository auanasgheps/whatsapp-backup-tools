"""Unit tests for LLM-optimized Markdown chat export."""

from __future__ import annotations

from pathlib import Path

from tests.viewer.conftest import _make_android_app
from wab_viewer.context import get_app_viewer_context
from wab_viewer.export.fetcher import ExportOptions
from wab_viewer.export.markdown import export_chat_markdown, whatsapp_to_markdown


def test_whatsapp_to_markdown_formatting():
    assert (
        whatsapp_to_markdown("*bold* and _italic_ and ~strike~")
        == "**bold** and *italic* and ~~strike~~"
    )
    # Preserve inline code and fenced code blocks untouched
    assert (
        whatsapp_to_markdown("Run `*not bold*` and ```_not italic_```")
        == "Run `*not bold*` and ```_not italic_```"
    )


def test_export_markdown_excludes_system_events_and_reactions(tmp_path: Path):
    def _seed(wa_conn, archive_conn, root):
        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (20, '5550101')")
        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (29, '123456@g.us')")
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
            "VALUES (2, 29, 'Test Group', 0, 1700000100000, 204)"
        )
        # Regular message with WA formatting
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (201, 2, 0, 20, 1700000010000, 'Hello *world* _test_', 0)"
        )
        # System event (message_type=7 in group) — should be excluded
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (202, 2, 0, 20, 1700000020000, 'System event', 7)"
        )
        # Document message — filename should be preserved
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (203, 2, 1, 20, 1700000030000, '', 9)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (203, 'WhatsApp/Media/WhatsApp Documents/report_v2.pdf', 'report_v2.pdf', 'application/pdf')"
        )
        # Image message — auto-filename should NOT appear
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (204, 2, 0, 20, 1700000040000, 'Look at this', 1)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (204, 'WhatsApp/Media/WhatsApp Images/IMG-20231114-WA0001.jpg', 'IMG-20231114-WA0001.jpg', 'image/jpeg')"
        )
        wa_conn.commit()

    app = _make_android_app(tmp_path, _seed)
    ctx = get_app_viewer_context(app)
    dest = tmp_path / "out.md"
    res = export_chat_markdown(
        ctx,
        ExportOptions(
            chat_id="2",
            chat_type="group",
            export_format="md",
            include_media=False,
            include_videos=False,
            start_ms=None,
            end_ms=None,
        ),
        dest,
    )
    content = dest.read_text(encoding="utf-8")
    assert res["message_count"] == 3
    assert "**world** *test*" in content
    assert "System event" not in content
    assert "*[Document: report_v2.pdf]*" in content
    assert "*[Photo]* Look at this" in content
    assert "IMG-20231114-WA0001.jpg" not in content


def test_export_markdown_time_span_filter(tmp_path: Path):
    def _seed(wa_conn, archive_conn, root):
        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (21, '5550102')")
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
            "VALUES (3, 21, NULL, 0, 1700000050000, 303)"
        )
        for mid, ts, txt in [
            (301, 1700000010000, "First early"),
            (302, 1700000030000, "Middle target"),
            (303, 1700000050000, "Last late"),
        ]:
            wa_conn.execute(
                "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
                "VALUES (?, 3, 0, 21, ?, ?, 0)",
                (mid, ts, txt),
            )
        wa_conn.commit()

    app = _make_android_app(tmp_path, _seed)
    ctx = get_app_viewer_context(app)
    dest = tmp_path / "filtered.md"
    res = export_chat_markdown(
        ctx,
        ExportOptions(
            chat_id="3",
            chat_type="contact",
            export_format="md",
            include_media=False,
            include_videos=False,
            start_ms=1700000020000,
            end_ms=1700000040000,
        ),
        dest,
    )
    content = dest.read_text(encoding="utf-8")
    assert res["message_count"] == 1
    assert "Middle target" in content
    assert "First early" not in content
    assert "Last late" not in content


def test_export_markdown_formats_sender_quote_poll_call_location_vcard():
    from wab_viewer.export.markdown import _format_message_block

    poll_row = {
        "media_type": "poll",
        "timestamp_ms": 1700000010000,
        "from_me": 0,
        "sender": "Alice",
        "chat_type": "group",
        "text_body": "Lunch?",
        "poll": {
            "question": "Lunch?",
            "options": [{"name": "Pizza", "vote_count": 3}, {"name": "Sushi", "vote_count": 1}],
        },
    }
    poll_md = _format_message_block(poll_row, "Friends")
    assert poll_md is not None
    assert "**[1700000010" not in poll_md  # formatted HH:MM
    assert "Alice:**" in poll_md
    assert "*[Poll: Lunch?]* Options: Pizza (3), Sushi (1)" in poll_md

    call_row = {
        "media_type": "call",
        "timestamp_ms": 1700000020000,
        "from_me": 1,
        "chat_type": "contact",
        "call": {"video": True, "duration_sec": 125, "outcome": "connected"},
    }
    call_md = _format_message_block(call_row, "Alice")
    assert call_md is not None
    assert "*[Video call 2:05]*" in call_md

    loc_row = {
        "media_type": "location",
        "timestamp_ms": 1700000030000,
        "from_me": 0,
        "sender": "Bob",
        "chat_type": "group",
        "location_name": "Central Park",
        "latitude": 40.78509,
        "longitude": -73.96829,
        "quoted_text": "Where?",
        "quoted_from_me": 0,
        "quoted_sender": "Alice",
    }
    loc_md = _format_message_block(loc_row, "Friends")
    assert loc_md is not None
    assert "> Alice: Where?\n\n**[" in loc_md
    assert "*[Location: Central Park (40.78509, -73.96829)]*" in loc_md

    vcard_row = {
        "media_type": "vcard",
        "timestamp_ms": 1700000040000,
        "from_me": 0,
        "sender": "Alice",
        "chat_type": "contact",
        "text_body": "Dr. Smith",
    }
    vcard_md = _format_message_block(vcard_row, "Alice")
    assert vcard_md is not None
    assert "*[Contact: Dr. Smith]*" in vcard_md
    assert vcard_md.count("Dr. Smith") == 1

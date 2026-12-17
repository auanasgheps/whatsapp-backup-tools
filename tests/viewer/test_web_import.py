"""Stage 3 backend tests for WhatsApp Web bundle import, storage, merging, and avatar serving."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.conftest import make_android_db, make_archive_db, make_ios_db
from wab_viewer import db_cache as viewer_db_cache
from wab_viewer import main as viewer
from wab_viewer.web_enrichment import get_avatars_dir


def _build_bundle_bytes(
    manifest: dict,
    avatars: dict[str, bytes],
) -> bytes:
    """Create an in-memory WhatsApp Web export .zip archive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        for arc_name, raw in avatars.items():
            zf.writestr(arc_name, raw)
    return buf.getvalue()


def test_idempotent_migration_keeps_user_version_5(tmp_path: Path) -> None:
    """Existing v5 .wa_viewer.db gets web_enrichment tables without bumping PRAGMA user_version."""
    cache_path = tmp_path / ".wa_viewer.db"
    conn = sqlite3.connect(str(cache_path))
    conn.execute("CREATE TABLE sync_meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()

    migrated = viewer_db_cache._open_cache_db(tmp_path)
    try:
        version = migrated.execute("PRAGMA user_version").fetchone()[0]
        assert version == 5
        tables = {
            r[0]
            for r in migrated.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "web_enrichment" in tables
        assert "web_lid_mappings" in tables
        indexes = {
            r[0]
            for r in migrated.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_web_lid_phone" in indexes
    finally:
        migrated.close()


def test_upload_validation_zip_slip_bad_image_and_size_limit(tmp_path: Path) -> None:
    """Upload rejects Zip Slip paths, corrupt image payloads, and allows >16 MiB on upload route."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True

    with app.test_request_context("/api/web-import/upload", method="POST"):
        from flask import request

        assert request.max_content_length == 256 * 1024 * 1024
    with app.test_request_context("/api/preferences", method="POST"):
        from flask import request

        assert request.max_content_length == 16 * 1024 * 1024

    with app.test_client() as client:
        # 1. Zip Slip rejection
        slip_zip = _build_bundle_bytes(
            {
                "schema_version": 1,
                "contacts": [],
                "groups": [],
                "lid_mappings": [],
            },
            {"../evil.jpg": b"\xff\xd8\xff\xd9"},
        )
        r = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(slip_zip), "slip.zip")},
            content_type="multipart/form-data",
        )
        assert r.status_code == 400
        assert "Path traversal" in r.get_json()["error"]

        # 2. Corrupt non-image payload masquerading as JPEG
        bad_img_zip = _build_bundle_bytes(
            {
                "schema_version": 1,
                "contacts": [
                    {
                        "entity_type": "contact",
                        "entity_id": "15550101",
                        "avatar_file": "avatars/fake.jpg",
                    }
                ],
                "groups": [],
                "lid_mappings": [],
            },
            {"avatars/fake.jpg": b"<html>not a jpeg</html>"},
        )
        r2 = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(bad_img_zip), "bad.zip")},
            content_type="multipart/form-data",
        )
        assert r2.status_code == 400
        assert "valid JPEG/PNG/WebP" in r2.get_json()["error"]

        # 3. Missing manifest.json
        no_manifest = _build_bundle_bytes({"other": 1}, {})
        with zipfile.ZipFile(io.BytesIO(), "w"):
            pass
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("other.json", b"{}")
        r3 = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(buf.getvalue()), "no_manifest.zip")},
            content_type="multipart/form-data",
        )
        assert r3.status_code == 400
        assert no_manifest is not None


def test_incremental_merge_atomic_rollback_and_clear(tmp_path: Path) -> None:
    """Imports merge incrementally, clean up staged avatars on rollback, GC orphans, and clear cleanly."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    # Seed 6 contacts so a mismatched import triggers low_overlap_warning.
    for i in range(6):
        jid_id = i + 1
        pn = f"1555090{i}"
        wa_conn.execute(
            "INSERT INTO jid (_id, user, raw_string) VALUES (?, ?, ?)",
            (jid_id, pn, f"{pn}@s.whatsapp.net"),
        )
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden) VALUES (?, ?, 1700000000000, 0)",
            (jid_id, jid_id),
        )
    wa_conn.commit()
    wa_conn.close()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    avatars_dir = get_avatars_dir(tmp_path)

    img_a = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00A"
    sha_a = hashlib.sha256(img_a).hexdigest()[:16] + ".jpg"
    img_b = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00B"
    sha_b = hashlib.sha256(img_b).hexdigest()[:16] + ".jpg"
    img_c = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRC"
    sha_c = hashlib.sha256(img_c).hexdigest()[:16] + ".png"

    with app.test_client() as client:
        # Import 1: Alice (matching 15550900 -> 1 of 6 overlap? Wait: 6 mismatched entries trigger low_overlap_warning).
        zip1 = _build_bundle_bytes(
            {
                "schema_version": 1,
                "source_meta": {"os": "windows", "browser": "Chrome", "profile": "Default"},
                "contacts": [
                    {
                        "entity_type": "contact",
                        "entity_id": "15550900",
                        "pushname": "AliceNew",
                        "about": "Newer bio",
                        "about_ts": 1700000500000,
                        "avatar_file": f"avatars/{sha_a}",
                    },
                    *[
                        {
                            "entity_type": "contact",
                            "entity_id": f"1555999{k}",
                            "pushname": f"Stranger {k}",
                        }
                        for k in range(10)
                    ],
                ],
                "groups": [],
                "lid_mappings": [],
            },
            {f"avatars/{sha_a}": img_a},
        )
        r1 = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(zip1), "export1.zip")},
            content_type="multipart/form-data",
        )
        assert r1.status_code == 200
        d1 = r1.get_json()
        assert d1["ok"] is True
        assert d1["low_overlap_warning"] is True
        assert d1["avatars_count"] == 1
        assert (avatars_dir / sha_a).is_file()

        # Import 2: simulate DB error -> newly staged img_b MUST be cleaned up, img_a preserved!
        zip2_fail = _build_bundle_bytes(
            {
                "schema_version": 1,
                "contacts": [
                    {
                        "entity_type": "contact",
                        "entity_id": "15550901",
                        "avatar_file": f"avatars/{sha_b}",
                    }
                ],
                "groups": [],
                "lid_mappings": [],
            },
            {f"avatars/{sha_b}": img_b},
        )
        with patch.object(
            viewer.ctx if hasattr(viewer, "ctx") else app.extensions["viewer"],
            "invalidate_contacts_cache",
            side_effect=RuntimeError("boom"),
        ):
            pass

        # Simulate SQLite error during executemany inside transaction.
        orig_ctx = app.extensions["viewer"]
        real_get_cache = orig_ctx.get_cache

        class _FailingConn:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, *args):
                return self._inner.execute(sql, *args)

            def executemany(self, sql, *args):
                raise sqlite3.OperationalError("simulated disk full")

            def rollback(self):
                return self._inner.rollback()

            def commit(self):
                return self._inner.commit()

        with patch.object(orig_ctx, "get_cache", return_value=_FailingConn(real_get_cache())):
            r_fail = client.post(
                "/api/web-import/upload",
                data={"file": (io.BytesIO(zip2_fail), "fail.zip")},
                content_type="multipart/form-data",
            )
        assert r_fail.status_code == 500
        assert not (avatars_dir / sha_b).exists()
        assert (avatars_dir / sha_a).is_file()

        # Import 3: older bio timestamp (1700000100000) & no avatar_file MUST preserve newer bio + img_a.
        zip3_older = _build_bundle_bytes(
            {
                "schema_version": 1,
                "contacts": [
                    {
                        "entity_type": "contact",
                        "entity_id": "15550900",
                        "about": "Stale older bio",
                        "about_ts": 1700000100000,
                        "avatar_file": None,
                    }
                ],
                "groups": [],
                "lid_mappings": [],
            },
            {},
        )
        r3 = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(zip3_older), "older.zip")},
            content_type="multipart/form-data",
        )
        assert r3.status_code == 200
        row = (
            real_get_cache()
            .execute(
                "SELECT about, avatar_filename FROM web_enrichment WHERE entity_id = '15550900'"
            )
            .fetchone()
        )
        assert row["about"] == "Newer bio"
        assert row["avatar_filename"] == sha_a

        # Import 4: replace img_a with img_c -> old orphan img_a garbage-collected from .avatars/.
        zip4_replace = _build_bundle_bytes(
            {
                "schema_version": 1,
                "contacts": [
                    {
                        "entity_type": "contact",
                        "entity_id": "15550900",
                        "avatar_file": f"avatars/{sha_c}",
                    }
                ],
                "groups": [],
                "lid_mappings": [],
            },
            {f"avatars/{sha_c}": img_c},
        )
        r4 = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(zip4_replace), "replace.zip")},
            content_type="multipart/form-data",
        )
        assert r4.status_code == 200
        assert not (avatars_dir / sha_a).exists()
        assert (avatars_dir / sha_c).is_file()

        # Clear removes all enrichment rows and .avatars directory.
        r_del = client.delete("/api/web-import")
        assert r_del.status_code == 200
        assert not avatars_dir.exists()
        r_stat = client.get("/api/web-import/status")
        assert r_stat.get_json()["has_data"] is False


def test_android_enrichment_fallback_names_groups_and_messages(tmp_path: Path) -> None:
    """Android endpoints keep saved contact names intact, apply ~pushname/verified_name fallback, and serve avatars."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")

    # Saved contact (15550101), Unsaved contact (15550102), Business contact via @lid (9001@lid -> 15550103), Group (chat 4)
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '15550102', '15550102@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (3, '15550103', '15550103@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (4, '120363000000000001', '120363000000000001@g.us')"
    )

    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (1, 1, NULL, 1700000003000, 0)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (2, 2, NULL, 1700000002000, 0)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (3, 3, NULL, 1700000001000, 0)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (4, 4, 'Hiking Group', 1700000004000, 0)"
    )

    # Messages for 1:1 chats (required for Android chat list inclusion) + group message sender resolution
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (11, 1, 0, 1, 1700000003000, 'Hi Alice', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (12, 2, 0, 2, 1700000002000, 'Hi Bob', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (13, 3, 0, 3, 1700000001000, 'Order ready', 0)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
        "VALUES (101, 4, 0, 2, 1700000004000, 'Trail open', 0)"
    )
    wa_conn.execute("UPDATE chat SET display_message_row_id = 11 WHERE _id = 1")
    wa_conn.execute("UPDATE chat SET display_message_row_id = 12 WHERE _id = 2")
    wa_conn.execute("UPDATE chat SET display_message_row_id = 13 WHERE _id = 3")
    wa_conn.execute("UPDATE chat SET display_message_row_id = 101 WHERE _id = 4")
    wa_conn.commit()

    arch_conn.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550101', 'Saved Alice', 'Saved Alice (+15550101)')"
    )
    arch_conn.commit()
    wa_conn.close()
    arch_conn.close()

    jpeg_contact = b"\xff\xd8\xff\xe0\x00\x10JFIF_CONTACT"
    png_group = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR_GROUP"
    manifest = {
        "schema_version": 1,
        "contacts": [
            {
                "entity_type": "contact",
                "entity_id": "15550101",
                "pushname": "Web Override Attempt",
                "about": "Coffee lover",
                "about_ts": 1700000500000,
                "avatar_file": "avatars/contact1.jpg",
            },
            {
                "entity_type": "contact",
                "entity_id": "15550102",
                "pushname": "Bob",
                "avatar_file": None,
            },
            {
                "entity_type": "lid",
                "entity_id": "9001@lid",
                "is_business": 1,
                "verified_name": "Acme Bakery",
                "is_smb": 1,
            },
        ],
        "groups": [
            {
                "entity_type": "group",
                "entity_id": "120363000000000001@g.us",
                "avatar_file": "avatars/group1.png",
            }
        ],
        "lid_mappings": [{"lid": "9001@lid", "phone_digits": "15550103"}],
    }

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        bundle = _build_bundle_bytes(
            manifest, {"avatars/contact1.jpg": jpeg_contact, "avatars/group1.png": png_group}
        )
        up = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(bundle), "wa.zip")},
            content_type="multipart/form-data",
        )
        assert up.status_code == 200

        chats = {c["id"]: c for c in client.get("/api/chats").get_json()}
        assert chats["15550101"]["display_name"] == "Saved Alice"  # saved name NEVER overwritten
        assert chats["15550101"]["has_avatar"] is True
        assert chats["15550102"]["display_name"] == "~Bob"  # ~pushname fallback
        assert chats["15550102"]["has_avatar"] is False
        assert chats["15550103"]["display_name"] == "Acme Bakery"  # verified business via @lid!
        assert chats["15550103"]["is_business"] is True
        assert chats["4"]["has_avatar"] is True

        # Chat Info shows imported bio + pushname + immutable avatar headers
        ci = client.get("/api/chat-info?chat_id=15550101&chat_type=contact").get_json()
        assert ci["about"] == "Coffee lover"
        assert ci["about_ts"] == 1700000500000
        assert ci["pushname"] == "Web Override Attempt"
        assert ci["has_avatar"] is True

        # Message sender in group resolved unsaved sender -> ~Bob while preserving exact message keys
        msgs = client.get("/api/messages?chat_id=4&chat_type=group").get_json()
        assert msgs[0]["sender"] == "~Bob"

        # Avatar routes resolve both contact phone & group row ID AND raw @g.us JID
        av_c = client.get(f"/api/avatar/contact/15550101?v={chats['15550101']['avatar_v']}")
        assert av_c.status_code == 200
        assert av_c.data == jpeg_contact
        assert "immutable" in av_c.headers["Cache-Control"]

        av_g_row = client.get("/api/avatar/group/4")
        assert av_g_row.status_code == 200
        assert av_g_row.data == png_group

        av_g_raw = client.get("/api/avatar/group/120363000000000001@g.us")
        assert av_g_raw.status_code == 200
        assert av_g_raw.data == png_group

        # Contacts Management enriches push_name + avatar status cleanly
        cm = client.get("/api/contacts").get_json()["contacts"]
        by_num = {c["number"]: c for c in cm}
        assert by_num["15550102"]["push_name"] == "Bob"
        assert by_num["15550101"]["has_avatar"] is True


def test_ios_zpk_avatar_and_metadata_resolution(tmp_path: Path) -> None:
    """iOS Z_PK chat IDs resolve through ZWACHATSESSION ZCONTACTJID for avatars and enrichment."""
    ios_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")

    ios_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE, ZHIDDEN) "
        "VALUES (42, '15550107@s.whatsapp.net', '+15550107', 725000000.0, 0)"
    )
    ios_conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZTEXT, ZMESSAGETYPE) "
        "VALUES (1, 42, 0, 725000000.0, 'Hello iOS', 0)"
    )
    ios_conn.commit()
    ios_conn.close()
    arch_conn.close()

    jpeg_ios = b"\xff\xd8\xff\xe0\x00\x10JFIF_IOS"
    bundle = _build_bundle_bytes(
        {
            "schema_version": 1,
            "contacts": [
                {
                    "entity_type": "contact",
                    "entity_id": "15550107",
                    "pushname": "Charlie",
                    "about": "iOS Bio",
                    "about_ts": 1700000200000,
                    "avatar_file": "avatars/charlie.jpg",
                }
            ],
            "groups": [],
            "lid_mappings": [],
        },
        {"avatars/charlie.jpg": jpeg_ios},
    )

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert (
            client.post(
                "/api/web-import/upload",
                data={"file": (io.BytesIO(bundle), "ios.zip")},
                content_type="multipart/form-data",
            ).status_code
            == 200
        )

        chats = client.get("/api/chats").get_json()
        assert len(chats) == 1
        assert chats[0]["id"] == "42"
        assert chats[0]["display_name"] == "~Charlie"
        assert chats[0]["has_avatar"] is True

        av = client.get("/api/avatar/contact/42")
        assert av.status_code == 200
        assert av.data == jpeg_ios


def test_avatar_with_phone_param_resolves_lid_and_overlap_normalizes(tmp_path: Path) -> None:
    """?phone= does not mask @lid-keyed avatars, and overlap normalizes phones/omitted types."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '999000111', '999000111@lid')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden) VALUES (1, 1, 1700000001000, 0)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden) VALUES (2, 2, 1700000002000, 0)"
    )
    wa_conn.commit()
    wa_conn.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    png_lid = b"\x89PNG\r\n\x1a\nLID_AVATAR_BYTES"
    bundle = _build_bundle_bytes(
        {
            "schema_version": 1,
            "contacts": [
                {
                    "entity_id": "+1-555-0101",
                    "pushname": "Alice",
                },
                {
                    "entity_type": "lid",
                    "entity_id": "999000111@lid",
                    "pushname": "LidOnly",
                    "avatar_file": "avatars/lid.png",
                },
            ],
            "groups": [],
            "lid_mappings": [],
        },
        {"avatars/lid.png": png_lid},
    )

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(bundle), "lid_overlap.zip")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        payload = resp.get_json()
        assert payload["matched_chats"] == 2
        assert payload["unmatched_entries"] == 0
        assert payload["overlap_ratio"] == 1.0

        # Passing ?phone= alongside a @lid chat_id must still resolve the @lid avatar.
        av = client.get("/api/avatar/contact/999000111?phone=15550199")
        assert av.status_code == 200
        assert av.data == png_lid


def test_preserved_only_messages_and_lid_chat_ident_enrichment(tmp_path: Path) -> None:
    """Preserved-only /api/messages enriches unsaved senders and preserves @lid non-phone semantics."""
    from wab_archiver.preservation import open_preservation_db
    from wab_viewer.context import get_viewer_context
    from wab_viewer.web_enrichment import _load_contact_chat_ident_map

    make_android_db(tmp_path / "msgstore.db").close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()
    pres_conn = open_preservation_db(str(tmp_path))
    pres_conn.execute(
        "INSERT INTO preserved_chats (chat_id, chat_type, chat_jid, newest_ts, msg_count) "
        "VALUES ('999000222', 'contact', '999000222@lid', 1700000005000, 1)"
    )
    pres_conn.execute(
        "INSERT INTO preserved_chats (chat_id, chat_type, chat_jid, subject, newest_ts, msg_count) "
        "VALUES ('120363000000000099@g.us', 'group', '120363000000000099@g.us', 'Preserved Group', 1700000005000, 1)"
    )
    pres_conn.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, chat_jid, from_me, sender, sender_phone,
            timestamp_ms, media_type, text_body, preserved_at, preservation_reason, source_platform
        )
        VALUES (
            'STZ_PRES_1', 1, '120363000000000099@g.us', 'group', '120363000000000099@g.us',
            0, '15550101', '15550101', 1700000005000, 'text', 'Hello from preserved',
            '2026-12-16T15:00:00Z', 'deleted', 'android'
        )
        """
    )
    pres_conn.commit()
    pres_conn.close()

    bundle = _build_bundle_bytes(
        {
            "schema_version": 1,
            "contacts": [
                {
                    "entity_type": "contact",
                    "entity_id": "15550101",
                    "pushname": "Alice",
                }
            ],
            "groups": [],
            "lid_mappings": [],
        },
        {},
    )

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.app_context():
        ctx = get_viewer_context()
        ident_map = _load_contact_chat_ident_map(ctx)
        assert ident_map["999000222"] == (None, "999000222@lid")

    with app.test_client() as client:
        assert (
            client.post(
                "/api/web-import/upload",
                data={"file": (io.BytesIO(bundle), "pres.zip")},
                content_type="multipart/form-data",
            ).status_code
            == 200
        )

        with patch("wab_viewer.context.ViewerContext.get_wa", return_value=None):
            msgs = client.get(
                "/api/messages?chat_id=120363000000000099@g.us&chat_type=group"
            ).get_json()
        assert len(msgs) == 1
        assert msgs[0]["sender"] == "~Alice"


def test_enrichment_index_is_cached_until_new_import() -> None:
    """The enrichment index loads once per web_import_at version, not once per request."""
    from types import SimpleNamespace
    from typing import Any, cast

    from wab_viewer import web_enrichment
    from wab_viewer.web_enrichment import index as web_enrichment_index

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE sync_meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO sync_meta VALUES ('web_import_at', '1')")
    ctx: Any = cast(Any, SimpleNamespace(get_cache=lambda: conn, web_index_cache=None))

    with patch.object(
        web_enrichment_index,
        "load_enrichment_index",
        wraps=web_enrichment.load_enrichment_index,
    ) as loader:
        first = web_enrichment.get_enrichment_index(ctx)
        second = web_enrichment.get_enrichment_index(ctx)
        assert first is second
        assert loader.call_count == 1

        conn.execute("UPDATE sync_meta SET value = '2' WHERE key = 'web_import_at'")
        third = web_enrichment.get_enrichment_index(ctx)
        assert third is not first
        assert loader.call_count == 2


def test_manifest_edge_validation_overlap_lid_and_saved_contacts(tmp_path: Path) -> None:
    """Reject schema_version=true, ignore empty/@lid and inf/bool fields, and match @lid via lid_mappings."""
    wa_conn = make_android_db(tmp_path / "msgstore.db")
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '999000333', '999000333@lid')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden) VALUES (1, 1, 1700000001000, 0)"
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(tmp_path / ".wa_media_archiver.db")
    arch_conn.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550155', 'Saved GroupMate', 'Saved GroupMate (+15550155)')"
    )
    arch_conn.commit()
    arch_conn.close()

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True

    with app.test_client() as client:
        bad_schema = _build_bundle_bytes(
            {"schema_version": True, "contacts": [], "groups": [], "lid_mappings": []},
            {},
        )
        r_bad = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(bad_schema), "bad_ver.zip")},
            content_type="multipart/form-data",
        )
        assert r_bad.status_code == 400

        # Raw JSON with Infinity + empty @lid + lid_mappings resolving to archive saved contact.
        raw_manifest = (
            b'{"schema_version": 1, "contacts": ['
            b'{"entity_type": "lid", "entity_id": "", "pushname": "BadEmpty"},'
            b'{"entity_type": "lid", "entity_id": "@lid", "pushname": "BadBare"},'
            b'{"entity_type": "lid", "entity_id": "888000111@lid", "pushname": "LinkedMate", '
            b'"about": "Bio", "about_ts": Infinity, "source_updated_at": true},'
            b'{"entity_type": "contact", "entity_id": "999000333", "pushname": "ShouldNotPhoneMatch"}'
            b'], "groups": [], '
            b'"lid_mappings": [{"lid": "888000111@lid", "phone_digits": "15550155"}]}'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", raw_manifest)
        r_ok = client.post(
            "/api/web-import/upload",
            data={"file": (io.BytesIO(buf.getvalue()), "edge.zip")},
            content_type="multipart/form-data",
        )
        assert r_ok.status_code == 200
        payload = r_ok.get_json()
        # 888000111@lid matches via lid_mappings->15550155; 999000333 as contact does NOT match @lid chat.
        assert payload["matched_chats"] == 1
        assert payload["unmatched_entries"] == 3
        cache = app.extensions["viewer"].get_cache()
        assert (
            cache.execute(
                "SELECT COUNT(*) FROM web_enrichment WHERE entity_id = '@lid'"
            ).fetchone()[0]
            == 0
        )
        row = cache.execute(
            "SELECT about, about_ts, source_updated_at FROM web_enrichment WHERE entity_id = '888000111@lid'"
        ).fetchone()
        assert row["about"] == "Bio"
        assert row["about_ts"] is None
        assert row["source_updated_at"] == 0


def test_ios_call_enrichment_pushname_precedence_and_preserved_messages_at(tmp_path: Path) -> None:
    """Calls resolve via iOS Z_PK/@lid, chat-info preserves local pushname, and /api/messages/at enriches preserved."""
    from wab_archiver.preservation import open_preservation_db
    from wab_viewer.context import get_viewer_context
    from wab_viewer.web_enrichment import enrich_calls_list, enrich_chat_info

    ios_conn = make_ios_db(tmp_path / "ChatStorage.sqlite")
    ios_conn.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE, ZHIDDEN) "
        "VALUES (77, '777000111@lid', 'Unknown', 725000000.0, 0)"
    )
    ios_conn.commit()
    ios_conn.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    pres_conn = open_preservation_db(str(tmp_path))
    pres_conn.execute(
        "INSERT INTO preserved_chats (chat_id, chat_type, chat_jid, subject, newest_ts, msg_count) "
        "VALUES ('120363000000000055@g.us', 'group', '120363000000000055@g.us', 'Pres Group', 1700000005000, 1)"
    )
    pres_conn.execute(
        """
        INSERT INTO preserved_messages (
            stanza_id, msg_id, chat_id, chat_type, chat_jid, from_me, sender, sender_phone,
            timestamp_ms, media_type, text_body, preserved_at, preservation_reason, source_platform
        )
        VALUES (
            'STZ_AT_1', 1, '120363000000000055@g.us', 'group', '120363000000000055@g.us',
            0, '15550144', '15550144', 1700000005000, 'text', 'Target preserved msg',
            '2026-12-16T15:00:00Z', 'deleted', 'ios'
        )
        """
    )
    pres_conn.commit()
    pres_conn.close()

    png_bytes = b"\x89PNG\r\n\x1a\nCALL_AVATAR"
    bundle = _build_bundle_bytes(
        {
            "schema_version": 1,
            "contacts": [
                {
                    "entity_type": "lid",
                    "entity_id": "777000111@lid",
                    "pushname": "WebLidCaller",
                    "avatar_file": "avatars/lid_call.png",
                },
                {
                    "entity_type": "contact",
                    "entity_id": "15550144",
                    "pushname": "PresSender",
                },
            ],
            "groups": [],
            "lid_mappings": [],
        },
        {"avatars/lid_call.png": png_bytes},
    )

    app = viewer.create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    with app.test_client() as client:
        assert (
            client.post(
                "/api/web-import/upload",
                data={"file": (io.BytesIO(bundle), "ios_call.zip")},
                content_type="multipart/form-data",
            ).status_code
            == 200
        )

        with app.app_context():
            ctx = get_viewer_context()
            calls = [
                {
                    "is_group": False,
                    "chat_id": "77",
                    "caller_phone": None,
                    "caller_name": "Unknown",
                }
            ]
            enrich_calls_list(ctx, calls)
            assert calls[0]["caller_name"] == "~WebLidCaller"
            assert calls[0]["has_avatar"] is True

            info = enrich_chat_info(
                ctx,
                "77",
                "contact",
                {"display_name": "Saved", "pushname": "LocalIosPushname"},
            )
            assert info["pushname"] == "LocalIosPushname"

        with patch("wab_viewer.context.ViewerContext.get_wa", return_value=None):
            at_resp = client.get(
                "/api/messages/at?chat_id=120363000000000055@g.us&chat_type=group&msg_id=-1"
            )
            assert at_resp.status_code == 200
            msgs = at_resp.get_json()
            assert len(msgs) == 1
            assert msgs[0]["sender"] == "~PresSender"

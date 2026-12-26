"""Targeted synthetic coverage tests for wab_viewer.web_enrichment modules.

Covers edge branches and enrichment payloads across:
- index.py
- validation.py
- importer.py
- enrichers.py
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from tests.conftest import (
    add_android_reaction_tables,
    make_android_db,
    make_archive_db,
    make_ios_db,
    make_preserved_db,
)
from wab_viewer import main as viewer
from wab_viewer.context import get_viewer_context
from wab_viewer.queries.messages import (
    get_message_receipts,
    get_poll_details,
    get_reaction_details,
)
from wab_viewer.web_enrichment import enrichers, importer, index, validation

_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF_SYNTHETIC"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR_SYNTH"
_WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 SYNTHETIC"


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _seed_enrichment(
    cache_conn: sqlite3.Connection,
    avatars_dir: Path,
    *,
    contacts: list[tuple[Any, ...]] | None = None,
    lid_mappings: list[tuple[str, str, int]] | None = None,
    avatar_files: dict[str, bytes] | None = None,
    import_at: str = "1700000999000",
) -> None:
    avatars_dir.mkdir(parents=True, exist_ok=True)
    for fname, raw in (avatar_files or {}).items():
        (avatars_dir / fname).write_bytes(raw)
    if contacts:
        cache_conn.executemany(
            """
            INSERT INTO web_enrichment (
                entity_type, entity_id, pushname, about, about_ts,
                is_business, verified_name, business_level, is_smb, is_api,
                avatar_filename, source_updated_at, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            contacts,
        )
    if lid_mappings:
        cache_conn.executemany(
            "INSERT INTO web_lid_mappings (lid, phone_digits, imported_at) VALUES (?, ?, ?)",
            lid_mappings,
        )
    cache_conn.execute(
        "INSERT INTO sync_meta (key, value) VALUES ('web_import_at', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (import_at,),
    )
    cache_conn.commit()


# ---------------------------------------------------------------------------
# index.py
# ---------------------------------------------------------------------------


def test_index_helpers_and_guards(tmp_path: Path) -> None:
    assert index.canonical_digits(None) == ""
    assert index.canonical_digits("0015550101") == "15550101"
    assert index.canonical_digits("15550101:2@s.whatsapp.net") == "15550101"

    assert index.normalize_group_jid(None) is None
    assert index.normalize_group_jid("@g.us") is None
    assert index.normalize_group_jid("15550101@s.whatsapp.net") is None
    assert index.normalize_group_jid(" 120363000000000101@G.US ") == "120363000000000101@g.us"

    assert index.is_fallback_display_name(None, None) is True
    assert index.is_fallback_display_name("   ", None) is True
    assert index.is_fallback_display_name("Unknown", None) is True
    assert index.is_fallback_display_name("Someone", None) is True
    assert index.is_fallback_display_name("Alice (Unknown)", None) is True
    assert index.is_fallback_display_name("Unknown Contact (900000101)", None) is True
    assert index.is_fallback_display_name("••••1234", None) is True
    assert index.is_fallback_display_name("900000101@lid", None) is True
    assert index.is_fallback_display_name("+1 555-0101", "15550101") is True
    assert index.is_fallback_display_name("15550101", "+1-555-0101") is True
    assert index.is_fallback_display_name("Saved Alice", "15550101") is False

    assert index.format_web_display_name(None) is None
    assert (
        index.format_web_display_name({"is_business": 1, "verified_name": "Acme Bakery"})
        == "Acme Bakery"
    )
    assert index.format_web_display_name({"pushname": "Bob"}) == "~Bob"
    assert index.format_web_display_name({"pushname": "   "}) is None

    assert index.avatar_version_token(None) is None
    assert index.avatar_version_token("") is None
    assert index.avatar_version_token("abcdef1234567890.jpg") == "abcdef12"

    avatars_dir = tmp_path / ".avatars"
    avatars_dir.mkdir()
    assert index.verified_avatar_path(avatars_dir, None) is None
    assert index.verified_avatar_path(avatars_dir, "../escape.jpg") is None
    assert index.verified_avatar_path(avatars_dir, "bad name.jpg") is None
    assert index.verified_avatar_path(avatars_dir, "vector.svg") is None
    assert index.verified_avatar_path(avatars_dir, "missing12345678.jpg") is None
    good = avatars_dir / "good123456789012.webp"
    good.write_bytes(_WEBP_BYTES)
    assert index.verified_avatar_path(avatars_dir, good.name) == good.resolve()


def test_web_enrichment_index_merge_and_bare_lid_resolution() -> None:
    empty = index.WebEnrichmentIndex({}, {}, {}, {}, {})
    assert empty.resolve_contact("15550101", None) is None
    assert empty.resolve_group("120363000000000101@g.us") is None

    idx = index.WebEnrichmentIndex(
        contacts={
            "15550101": {
                "entity_type": "contact",
                "entity_id": "15550101",
                "pushname": "",
                "about": "Older bio",
                "about_ts": 100,
                "is_business": 0,
                "verified_name": None,
                "business_level": None,
                "is_smb": 0,
                "is_api": 0,
                "avatar_filename": None,
            }
        },
        lids={
            "900000101@lid": {
                "entity_type": "lid",
                "entity_id": "900000101@lid",
                "pushname": "AliceLid",
                "about": "Newer bio",
                "about_ts": 200,
                "is_business": 1,
                "verified_name": "Acme Bakery",
                "business_level": "verified",
                "is_smb": 1,
                "is_api": 1,
                "avatar_filename": "abc1234567890123.jpg",
            }
        },
        groups={
            "120363000000000101@g.us": {
                "entity_type": "group",
                "entity_id": "120363000000000101@g.us",
                "avatar_filename": "grp1234567890123.png",
            }
        },
        lid_to_phone={"900000101@lid": "15550101"},
        phone_to_lids={"15550101": ["900000101@lid"]},
    )

    assert idx.resolve_contact("120363000000000101@g.us", None) is None
    assert idx.resolve_contact("", "   ") is None
    assert idx.resolve_group("not-a-group") is None
    assert idx.resolve_group("120363000000000101@g.us") is not None

    merged = idx.resolve_contact("15550101", None)
    assert merged is not None
    assert merged["pushname"] == "AliceLid"
    assert merged["about"] == "Newer bio"
    assert merged["about_ts"] == 200
    assert merged["is_business"] == 1
    assert merged["verified_name"] == "Acme Bakery"
    assert merged["business_level"] == "verified"
    assert merged["is_smb"] == 1
    assert merged["is_api"] == 1
    assert merged["avatar_filename"] == "abc1234567890123.jpg"

    bare = idx.resolve_contact("900000101", None)
    assert bare is not None
    assert bare["verified_name"] == "Acme Bakery"


def test_load_group_and_contact_maps_android_and_ios(tmp_path: Path) -> None:
    # Android group where j.raw_string is NULL falls back to j.user + '@g.us'
    wa_dir = tmp_path / "android"
    wa_dir.mkdir()
    wa = make_android_db(wa_dir / "msgstore.db")
    wa.execute("INSERT INTO jid (_id, user, raw_string) VALUES (1, '120363000000000201', NULL)")
    wa.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden) VALUES (5, 1, 'Fallback Group', 0)"
    )
    wa.commit()
    wa.close()
    make_archive_db(wa_dir / ".wa_media_archiver.db").close()

    app_a = viewer.create_app(wa_dir, rescan=False)
    with app_a.app_context():
        ctx = get_viewer_context()
        gmap = index._load_group_row_to_jid_map(ctx)
        assert gmap["5"] == "120363000000000201@g.us"
        assert index.resolve_avatar_file(ctx, "contact", "15550199", None) is None

    # iOS group mapping + preserved chat fallback + resolve_avatar_file miss
    ios_dir = tmp_path / "ios"
    ios_dir.mkdir()
    ios = make_ios_db(ios_dir / "ChatStorage.sqlite")
    ios.execute(
        "INSERT INTO ZWACHATSESSION (Z_PK, ZGROUPINFO, ZCONTACTJID, ZPARTNERNAME, ZHIDDEN) "
        "VALUES (12, 1, '120363000000000202@g.us', 'iOS Group', 0)"
    )
    ios.commit()
    ios.close()
    make_archive_db(ios_dir / ".wa_media_archiver.db").close()
    pres = make_preserved_db(ios_dir / "preserved_messages.db")
    pres.execute(
        "INSERT INTO preserved_chats (chat_id, chat_type, chat_jid, subject, newest_ts, msg_count) "
        "VALUES ('120363000000000203@g.us', 'group', '120363000000000203@g.us', 'Pres Group', 1700000000000, 1)"
    )
    pres.commit()
    pres.close()

    app_i = viewer.create_app(ios_dir, rescan=False)
    with app_i.app_context():
        ctx_i = get_viewer_context()
        gmap_i = index._load_group_row_to_jid_map(ctx_i)
        assert gmap_i["12"] == "120363000000000202@g.us"
        assert gmap_i["120363000000000203@g.us"] == "120363000000000203@g.us"
        _seed_enrichment(
            ctx_i.get_cache(),
            index.get_avatars_dir(ios_dir),
            contacts=[
                (
                    "group",
                    "120363000000000202@g.us",
                    None,
                    None,
                    None,
                    0,
                    None,
                    None,
                    0,
                    0,
                    None,
                    0,
                    1,
                )
            ],
        )
        assert index.resolve_avatar_file(ctx_i, "contact", "15550199", None) is None


# ---------------------------------------------------------------------------
# validation.py
# ---------------------------------------------------------------------------


def test_validation_magic_bytes_paths_and_spool_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validation._detect_image_ext(_WEBP_BYTES) == "webp"
    assert validation._detect_image_ext(b"RIFF1234") is None

    for bad_path in ("", "dir\\file.jpg", "/abs/path.jpg", "C:/drive.jpg", "a/../b.jpg", ".."):
        with pytest.raises(validation.UploadValidationError):
            validation._validate_zip_member_path(bad_path)

    with pytest.raises(validation.UploadValidationError, match="No zip file payload"):
        validation._spool_uploaded_zip(io.BytesIO(b""))

    monkeypatch.setattr(validation, "MAX_UPLOAD_ZIP_BYTES", 10)
    with pytest.raises(validation.UploadValidationError, match="size limit"):
        validation._spool_uploaded_zip(io.BytesIO(b"x" * 25))


def test_validation_bundle_errors_and_normalize_row(monkeypatch: pytest.MonkeyPatch) -> None:
    def _spool(raw: bytes):
        sp = validation._spool_uploaded_zip(io.BytesIO(raw))
        return sp

    # BadZipFile
    sp = _spool(b"not-a-zip")
    try:
        with pytest.raises(validation.UploadValidationError, match="Invalid zip file"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Too many entries
    monkeypatch.setattr(validation, "MAX_ZIP_ENTRIES", 1)
    sp = _spool(_make_zip_bytes({"manifest.json": b"{}", "extra.txt": b"x"}))
    try:
        with pytest.raises(validation.UploadValidationError, match="entry limit"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()
    monkeypatch.setattr(validation, "MAX_ZIP_ENTRIES", 100_000)

    # Oversized manifest
    monkeypatch.setattr(validation, "MAX_MANIFEST_JSON_BYTES", 10)
    sp = _spool(_make_zip_bytes({"manifest.json": b'{"schema_version": 1, "contacts": []}'}))
    try:
        with pytest.raises(validation.UploadValidationError, match="manifest.json"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()
    monkeypatch.setattr(validation, "MAX_MANIFEST_JSON_BYTES", 32 * 1024 * 1024)

    # Malformed JSON
    sp = _spool(_make_zip_bytes({"manifest.json": b"{broken"}))
    try:
        with pytest.raises(validation.UploadValidationError, match="Malformed manifest.json"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Missing required lists
    sp = _spool(_make_zip_bytes({"manifest.json": json.dumps({"schema_version": 1}).encode()}))
    try:
        with pytest.raises(validation.UploadValidationError, match="missing required"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Non-dict entry
    bad_entry = {"schema_version": 1, "contacts": ["bad"], "groups": [], "lid_mappings": []}
    sp = _spool(_make_zip_bytes({"manifest.json": json.dumps(bad_entry).encode()}))
    try:
        with pytest.raises(validation.UploadValidationError, match="Malformed entry"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Invalid avatar_file reference
    bad_av_ref = {
        "schema_version": 1,
        "contacts": [{"entity_id": "15550101", "avatar_file": "other/bad.jpg"}],
        "groups": [],
        "lid_mappings": [],
    }
    sp = _spool(_make_zip_bytes({"manifest.json": json.dumps(bad_av_ref).encode()}))
    try:
        with pytest.raises(validation.UploadValidationError, match="Invalid avatar_file"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Missing avatar file inside zip
    missing_av = {
        "schema_version": 1,
        "contacts": [{"entity_id": "15550101", "avatar_file": "avatars/missing.jpg"}],
        "groups": [],
        "lid_mappings": [],
    }
    sp = _spool(_make_zip_bytes({"manifest.json": json.dumps(missing_av).encode()}))
    try:
        with pytest.raises(validation.UploadValidationError, match="missing from zip"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # Avatar exceeds per-file cap
    monkeypatch.setattr(validation, "MAX_AVATAR_FILE_BYTES", 8)
    big_av = {
        "schema_version": 1,
        "contacts": [{"entity_id": "15550101", "avatar_file": "avatars/big.jpg"}],
        "groups": [],
        "lid_mappings": [],
    }
    sp = _spool(
        _make_zip_bytes(
            {"manifest.json": json.dumps(big_av).encode(), "avatars/big.jpg": _JPEG_BYTES}
        )
    )
    try:
        with pytest.raises(validation.UploadValidationError, match="size cap"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()
    monkeypatch.setattr(validation, "MAX_AVATAR_FILE_BYTES", 16 * 1024 * 1024)

    # Total avatars exceed cap
    monkeypatch.setattr(validation, "MAX_TOTAL_AVATARS_BYTES", 10)
    sp = _spool(
        _make_zip_bytes(
            {"manifest.json": json.dumps(big_av).encode(), "avatars/big.jpg": _JPEG_BYTES}
        )
    )
    try:
        with pytest.raises(validation.UploadValidationError, match="Total decompressed avatar"):
            validation._parse_and_validate_bundle(sp)
    finally:
        sp.close()

    # _normalize_row_for_db invalid types/IDs
    assert (
        validation._normalize_row_for_db(
            {"entity_type": "group", "entity_id": "bad"}, "group", {}, 1
        )
        is None
    )
    assert (
        validation._normalize_row_for_db(
            {"entity_type": "contact", "entity_id": ""}, "contact", {}, 1
        )
        is None
    )
    assert (
        validation._normalize_row_for_db(
            {"entity_type": "alien", "entity_id": "1"}, "contact", {}, 1
        )
        is None
    )


# ---------------------------------------------------------------------------
# importer.py
# ---------------------------------------------------------------------------


def test_importer_staging_dedup_existing_cleanup_and_errors(tmp_path: Path) -> None:
    avatars_dir = tmp_path / ".avatars"
    avatars_dir.mkdir()
    sha_name = hashlib.sha256(_JPEG_BYTES).hexdigest()[:16] + ".jpg"
    existing = avatars_dir / sha_name
    existing.write_bytes(_JPEG_BYTES)

    # Existing target + duplicate canonical name skip rewriting
    written = importer._stage_avatar_blobs(
        avatars_dir,
        {"avatars/a.jpg": (sha_name, _JPEG_BYTES), "avatars/b.jpg": (sha_name, _JPEG_BYTES)},
    )
    assert written == []

    # Simulate failure mid-stage -> cleans up temp file and newly written files
    new_name_1 = "1111111111111111.png"
    new_name_2 = "2222222222222222.png"
    real_replace = importer.os.replace
    calls = {"n": 0}

    def _fail_second_replace(src: str | Path, dst: str | Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        real_replace(src, dst)

    with patch.object(importer.os, "replace", side_effect=_fail_second_replace):
        with pytest.raises(OSError, match="disk full"):
            importer._stage_avatar_blobs(
                avatars_dir,
                {
                    "avatars/1.png": (new_name_1, _PNG_BYTES),
                    "avatars/2.png": (new_name_2, _PNG_BYTES),
                },
            )
    assert not (avatars_dir / new_name_1).exists()
    assert not list(avatars_dir.glob(".av_*.tmp"))

    # _cleanup_orphaned_avatars handles missing dir and OSError on unlink
    importer._cleanup_orphaned_avatars(tmp_path / "does-not-exist", set())
    orphan = avatars_dir / "orphan1234567890.jpg"
    orphan.write_bytes(_JPEG_BYTES)
    with patch.object(Path, "unlink", side_effect=OSError("locked")):
        importer._cleanup_orphaned_avatars(avatars_dir, {sha_name})


def test_import_web_bundle_storage_errors_and_clear_rollback(tmp_path: Path) -> None:
    make_android_db(tmp_path / "msgstore.db").close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()
    app = viewer.create_app(tmp_path, rescan=False)

    manifest = {
        "schema_version": 1,
        "contacts": [{"entity_id": "15550101", "pushname": "Alice"}],
        "groups": [],
        "lid_mappings": ["not-a-dict"],
    }
    raw_zip = _make_zip_bytes({"manifest.json": json.dumps(manifest).encode()})

    with app.app_context():
        ctx = get_viewer_context()
        with patch.object(importer, "_stage_avatar_blobs", side_effect=PermissionError("denied")):
            with pytest.raises(importer.ImportStorageError, match="Cannot write"):
                importer.import_web_bundle(ctx, io.BytesIO(raw_zip))

        with patch.object(importer, "_stage_avatar_blobs", side_effect=OSError("io err")):
            with pytest.raises(importer.ImportStorageError, match="Failed staging"):
                importer.import_web_bundle(ctx, io.BytesIO(raw_zip))

        # Successful import skips non-dict lid_mappings
        res = importer.import_web_bundle(ctx, io.BytesIO(raw_zip))
        assert res["ok"] is True

        # clear_web_import rolls back cleanly on DB error
        real_cache = ctx.get_cache()
        fake_conn = cast(
            Any,
            SimpleNamespace(
                execute=lambda sql, *a: (
                    (_ for _ in ()).throw(sqlite3.OperationalError("boom"))
                    if sql.startswith("DELETE")
                    else real_cache.execute(sql, *a)
                ),
                rollback=real_cache.rollback,
                commit=real_cache.commit,
            ),
        )
        with patch.object(ctx, "get_cache", return_value=fake_conn):
            with pytest.raises(sqlite3.OperationalError, match="boom"):
                importer.clear_web_import(ctx)


# ---------------------------------------------------------------------------
# enrichers.py
# ---------------------------------------------------------------------------


def test_enrichers_empty_and_populated_paths(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550101', '15550101@s.whatsapp.net')"
    )
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '120363000000000301', '120363000000000301@g.us')"
    )
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (3, '120363000000000302', '120363000000000302@g.us')"
    )
    wa.execute("INSERT INTO chat (_id, jid_row_id, subject, hidden) VALUES (1, 1, NULL, 0)")
    wa.execute("INSERT INTO chat (_id, jid_row_id, subject, hidden) VALUES (2, 2, 'Main Group', 0)")
    wa.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, hidden) VALUES (3, 3, 'Sibling Group', 0)"
    )
    wa.commit()
    wa.close()
    make_archive_db(tmp_path / ".wa_media_archiver.db").close()

    app = viewer.create_app(tmp_path, rescan=False)
    with app.app_context():
        ctx = get_viewer_context()

        # Empty-index branches
        assert enrichers.enrich_chat_list(ctx, []) == []
        assert enrichers.enrich_calls_list(ctx, []) == []
        assert enrichers.enrich_starred_pinned(ctx, []) == []
        assert enrichers.enrich_group_members(ctx, []) == []
        assert enrichers.enrich_common_groups(ctx, []) == []
        assert enrichers.enrich_message_senders(ctx, []) == []

        empty_chats = [{"id": "15550101", "type": "contact"}]
        enrichers.enrich_chat_list(ctx, empty_chats)
        assert empty_chats[0]["has_avatar"] is False

        empty_info = enrichers.enrich_chat_info(
            ctx, "15550101", "contact", {"display_name": "15550101"}
        )
        assert empty_info["has_avatar"] is False
        assert empty_info["pushname"] is None

        empty_calls = [{"is_group": False, "chat_id": "15550101"}]
        enrichers.enrich_calls_list(ctx, empty_calls)
        assert empty_calls[0]["has_avatar"] is False

        empty_star = [{"chat_type": "contact", "chat_id": "15550101"}]
        enrichers.enrich_starred_pinned(ctx, empty_star)
        assert empty_star[0]["has_avatar"] is False

        empty_cg = [{"id": "2"}]
        enrichers.enrich_common_groups(ctx, empty_cg)
        assert empty_cg[0]["has_avatar"] is False

        empty_contacts = [{"number": "15550101"}]
        empty_groups = [{"chat_id": "2"}]
        enrichers.enrich_contacts_list(ctx, empty_contacts, empty_groups)
        assert empty_contacts[0]["has_avatar"] is False
        assert empty_groups[0]["has_avatar"] is False

        assert enrichers.build_avatar_index_payload(ctx) == {
            "version": "0",
            "entities": {},
            "phones": {},
        }

        # Seed populated enrichment
        c_av = "aaaa111122223333.jpg"
        g_av = "bbbb111122223333.png"
        _seed_enrichment(
            ctx.get_cache(),
            index.get_avatars_dir(tmp_path),
            contacts=[
                (
                    "contact",
                    "15550101",
                    "AliceWeb",
                    "Bio text",
                    1700000500000,
                    1,
                    "Acme Bakery",
                    "verified",
                    1,
                    0,
                    c_av,
                    100,
                    1700000999000,
                ),
                (
                    "group",
                    "120363000000000301@g.us",
                    None,
                    None,
                    None,
                    0,
                    None,
                    None,
                    0,
                    0,
                    g_av,
                    100,
                    1700000999000,
                ),
            ],
            avatar_files={c_av: _JPEG_BYTES, g_av: _PNG_BYTES},
        )
        ctx.invalidate_contacts_cache()

        # enrich_chat_info: contact with business info, members, and community siblings
        ci_contact = enrichers.enrich_chat_info(
            ctx,
            "15550101",
            "contact",
            {
                "display_name": "15550101",
                "number": "15550101",
                "members": [{"number": "15550101", "name": "15550101"}],
                "community": {
                    "id": "2",
                    "siblings": [{"id": "3", "raw_jid": "120363000000000302@g.us"}],
                },
            },
        )
        assert ci_contact["is_business"] is True
        assert ci_contact["business_name"] == "Acme Bakery"
        assert ci_contact["display_name"] == "Acme Bakery"
        assert ci_contact["has_avatar"] is True
        assert ci_contact["members"][0]["name"] == "Acme Bakery"
        assert ci_contact["community"]["has_avatar"] is True
        assert ci_contact["community"]["siblings"][0]["has_avatar"] is False

        ci_group = enrichers.enrich_chat_info(ctx, "2", "group", {"display_name": "Main Group"})
        assert ci_group["has_avatar"] is True

        # enrich_calls_list: group call + participant fallback name
        calls = [
            {
                "is_group": True,
                "chat_id": "2",
                "participants": [{"phone": "15550101", "name": "15550101"}],
            },
        ]
        enrichers.enrich_calls_list(ctx, calls)
        assert calls[0]["has_avatar"] is True
        assert calls[0]["participants"][0]["name"] == "Acme Bakery"

        # enrich_starred_pinned: contact + group + sender fallback
        starred = [
            {
                "chat_type": "group",
                "chat_id": "2",
                "sender_number": "15550101",
                "sender_name": "15550101",
            },
            {"chat_type": "contact", "chat_id": "15550101", "chat_name": "15550101"},
        ]
        enrichers.enrich_starred_pinned(ctx, starred)
        assert starred[0]["has_avatar"] is True
        assert starred[0]["sender_name"] == "Acme Bakery"
        assert starred[1]["has_avatar"] is True
        assert starred[1]["chat_name"] == "Acme Bakery"

        # enrich_common_groups
        cgroups = [{"id": "2"}]
        enrichers.enrich_common_groups(ctx, cgroups)
        assert cgroups[0]["has_avatar"] is True

        # enrich_contacts_list: business contact push_name + group avatar
        contacts = [{"number": "15550101", "db_number": "15550101"}]
        groups = [{"chat_id": "2"}]
        enrichers.enrich_contacts_list(ctx, contacts, groups)
        assert contacts[0]["push_name"] == "Acme Bakery"
        assert contacts[0]["has_avatar"] is True
        assert groups[0]["has_avatar"] is True

        # enrich_message_senders: @mention fallback enrichment
        rows = [
            {
                "from_me": 0,
                "chat_type": "group",
                "sender": "Saved Name",
                "mentions": {"15550101": {"name": "15550101", "chat_id": "15550101"}},
            }
        ]
        enrichers.enrich_message_senders(ctx, rows)
        assert rows[0]["mentions"]["15550101"]["name"] == "Acme Bakery"

        # enrich_message_senders: quoted_sender (phone, @lid hint, saved, You) & system_event
        quoted_rows = [
            {"from_me": 0, "chat_type": "group", "sender": "Saved", "quoted_sender": "+15550101"},
            {
                "from_me": 0,
                "chat_type": "group",
                "sender": "Saved",
                "quoted_sender": "Unknown",
                "_quoted_sender_jid": "15550101@s.whatsapp.net",
            },
            {"from_me": 0, "chat_type": "group", "sender": "Saved", "quoted_sender": "Saved Alice"},
            {"from_me": 0, "chat_type": "group", "sender": "Saved", "quoted_sender": "You"},
            {
                "from_me": 0,
                "chat_type": "group",
                "media_type": "service",
                "system_event": {
                    "key": "system.added",
                    "params": {"actor": "+15550101", "target": "__YOU__", "contact": "Saved Bob"},
                },
            },
        ]
        enrichers.enrich_message_senders(ctx, quoted_rows)
        assert quoted_rows[0]["quoted_sender"] == "Acme Bakery"
        assert quoted_rows[1]["quoted_sender"] == "Acme Bakery"
        assert "_quoted_sender_jid" not in quoted_rows[1]
        assert quoted_rows[2]["quoted_sender"] == "Saved Alice"
        assert quoted_rows[3]["quoted_sender"] == "You"
        assert quoted_rows[4]["system_event"]["params"]["actor"] == "Acme Bakery"
        assert quoted_rows[4]["system_event"]["params"]["target"] == "__YOU__"
        assert quoted_rows[4]["system_event"]["params"]["contact"] == "Saved Bob"

        # enrich_chat_info: group creator_name fallback enrichment
        ci_group_creator = enrichers.enrich_chat_info(
            ctx,
            "2",
            "group",
            {
                "display_name": "Main Group",
                "creator_number": "15550101",
                "creator_name": "+15550101",
            },
        )
        assert ci_group_creator["creator_name"] == "Acme Bakery"

        # enrich_chat_list: last_msg_system_event enriched for both group and 1:1 chats
        chats = [
            {
                "id": "2",
                "type": "group",
                "last_msg_system_event": {
                    "key": "system.added",
                    "params": {"actor": "+15550101", "target": "__YOU__"},
                },
            },
            {
                "id": "15550101",
                "type": "contact",
                "display_name": "15550101",
                "last_msg_system_event": {
                    "key": "system.disappearing_days",
                    "params": {"actor": "+15550101"},
                },
            },
        ]
        enrichers.enrich_chat_list(ctx, chats)
        assert chats[0]["last_msg_system_event"]["params"]["actor"] == "Acme Bakery"
        assert chats[0]["last_msg_system_event"]["params"]["target"] == "__YOU__"
        assert chats[1]["last_msg_system_event"]["params"]["actor"] == "Acme Bakery"

        # build_avatar_index_payload
        payload = enrichers.build_avatar_index_payload(ctx)
        assert payload["version"] == "1700000999000"
        assert payload["phones"]["15550101"] == "aaaa1111"
        assert payload["entities"]["contact:15550101"] == "aaaa1111"
        assert payload["entities"]["group:2"] == "bbbb1111"
        assert payload["entities"]["group:120363000000000301@g.us"] == "bbbb1111"


def test_android_poll_reaction_receipt_web_enrichment(tmp_path: Path) -> None:
    wa = make_android_db(tmp_path / "msgstore.db")
    add_android_reaction_tables(wa)
    wa.executescript("""
        CREATE TABLE IF NOT EXISTS message_poll (
            message_row_id INTEGER PRIMARY KEY,
            selectable_options_count INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS message_poll_option (
            _id INTEGER PRIMARY KEY,
            message_row_id INTEGER NOT NULL,
            option_name TEXT,
            vote_total INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS message_add_on_poll_vote_selected_option (
            message_add_on_row_id INTEGER NOT NULL,
            message_poll_option_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS receipt_user (
            _id INTEGER PRIMARY KEY,
            message_row_id INTEGER NOT NULL,
            receipt_user_jid_row_id INTEGER NOT NULL,
            receipt_timestamp INTEGER,
            read_timestamp INTEGER,
            played_timestamp INTEGER
        );
    """)
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '120363000000000401', '120363000000000401@g.us')"
    )
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '15550101', '15550101@s.whatsapp.net')"
    )
    wa.execute("INSERT INTO jid (_id, user, raw_string) VALUES (3, '900000102', '900000102@lid')")
    wa.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (4, '15550103', '15550103@s.whatsapp.net')"
    )
    wa.execute("INSERT INTO chat (_id, jid_row_id, subject, hidden) VALUES (1, 1, 'Test Group', 0)")
    wa.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, key_id, timestamp, message_type, text_data) "
        "VALUES (10, 1, 1, 'k_poll', 1700000000000, 66, 'Lunch?')"
    )
    wa.execute("INSERT INTO message_poll (message_row_id, selectable_options_count) VALUES (10, 1)")
    wa.execute(
        "INSERT INTO message_poll_option (_id, message_row_id, option_name, vote_total) "
        "VALUES (100, 10, 'Pizza', 3)"
    )
    # Poll votes: phone, @lid, and saved contact
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id, timestamp, message_add_on_type) "
        "VALUES (201, 10, 1, 0, 2, 'kv1', 1700000001000, 67)"
    )
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id, timestamp, message_add_on_type) "
        "VALUES (202, 10, 1, 0, 3, 'kv2', 1700000002000, 67)"
    )
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id, timestamp, message_add_on_type) "
        "VALUES (203, 10, 1, 0, 4, 'kv3', 1700000003000, 67)"
    )
    wa.executemany(
        "INSERT INTO message_add_on_poll_vote_selected_option (message_add_on_row_id, message_poll_option_id) VALUES (?, ?)",
        [(201, 100), (202, 100), (203, 100)],
    )
    # Reactions: phone and @lid
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id, timestamp, message_add_on_type) "
        "VALUES (301, 10, 1, 0, 2, 'kr1', 1700000004000, 56)"
    )
    wa.execute(
        "INSERT INTO message_add_on (_id, parent_message_row_id, chat_row_id, from_me, sender_jid_row_id, key_id, timestamp, message_add_on_type) "
        "VALUES (302, 10, 1, 0, 3, 'kr2', 1700000005000, 56)"
    )
    wa.executemany(
        "INSERT INTO message_add_on_reaction (_id, message_add_on_row_id, reaction, sender_timestamp) VALUES (?, ?, ?, ?)",
        [(401, 301, "👍", 1700000004000), (402, 302, "❤️", 1700000005000)],
    )
    # Receipts: phone, @lid, and saved contact
    wa.executemany(
        "INSERT INTO receipt_user (_id, message_row_id, receipt_user_jid_row_id, receipt_timestamp, read_timestamp, played_timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (501, 10, 2, 1700000001000, 1700000002000, None),
            (502, 10, 3, 1700000001000, None, None),
            (503, 10, 4, 1700000001000, 1700000003000, None),
        ],
    )
    wa.commit()
    wa.close()

    arch = make_archive_db(tmp_path / ".wa_media_archiver.db")
    arch.execute(
        "INSERT INTO contacts (number, display_name, folder) VALUES ('15550103', 'Saved Charlie', 'Saved Charlie')"
    )
    arch.commit()
    arch.close()

    app = viewer.create_app(tmp_path, rescan=False)
    with app.app_context():
        ctx = get_viewer_context()
        _seed_enrichment(
            ctx.get_cache(),
            index.get_avatars_dir(tmp_path),
            contacts=[
                (
                    "contact",
                    "15550101",
                    "AliceWeb",
                    None,
                    None,
                    0,
                    None,
                    None,
                    0,
                    0,
                    None,
                    100,
                    1700000999000,
                ),
                (
                    "lid",
                    "900000102@lid",
                    "BobLid",
                    None,
                    None,
                    0,
                    None,
                    None,
                    0,
                    0,
                    None,
                    100,
                    1700000999000,
                ),
                (
                    "contact",
                    "15550103",
                    "IgnoredCharliePush",
                    None,
                    None,
                    0,
                    None,
                    None,
                    0,
                    0,
                    None,
                    100,
                    1700000999000,
                ),
            ],
        )

        poll = get_poll_details(ctx, 10)
        voter_names = [v["name"] for v in poll["options"][0]["voters"]]
        assert voter_names == ["~AliceWeb", "~BobLid", "Saved Charlie"]

        rx = get_reaction_details(ctx, 10)
        reactor_names = {r["emoji"]: r["name"] for r in rx["reactors"]}
        assert reactor_names == {"👍": "~AliceWeb", "❤️": "~BobLid"}

        rcpt = get_message_receipts(ctx, 10)
        member_names = {m["jid"]: m["name"] for m in rcpt["members"]}
        assert member_names["15550101@s.whatsapp.net"] == "~AliceWeb"
        assert member_names["900000102@lid"] == "~BobLid"
        assert member_names["15550103@s.whatsapp.net"] == "Saved Charlie"

"""Synthetic tests for wab_archiver.export_importer and CLI ZIP-import integration."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from wab_archiver import main as archiver_main
from wab_archiver import preservation
from wab_archiver.export_importer import (
    PRESERVATION_REASON_IMPORT,
    SOURCE_PLATFORM_EXPORT,
    AmbiguousDateOrder,
    ImportConfig,
    discover_zip_paths,
    import_single_zip,
    run_import_zip,
)
from wab_archiver.export_importer.attachments import (
    classify_attachment_line,
    classify_deleted_message,
    classify_location,
    classify_poll,
    compile_extra_attached_patterns,
    is_e2e_notice,
    normalize_extra_markers,
    strip_chat_title_prefix,
    strip_edited_marker,
)
from wab_archiver.export_importer.dates import (
    RawDateParts,
    infer_date_order,
    parse_timestamp_ms,
    resolve_timezone,
)
from wab_archiver.export_importer.identity import MeMatcher
from wab_archiver.export_importer.parser import parse_transcript
from wab_archiver.export_importer.zipio import read_zip_bundle


def _make_minimal_jpeg() -> bytes:
    """Return a minimal valid JPEG payload (SOI + APP0 + SOF0 + EOI)."""
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _make_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
    return path


def _make_config(
    output_root: Path,
    *,
    me: list[str] | None = None,
    date_order: str | None = None,
    chat_title: str | None = None,
    force_group: bool = False,
    extra_markers: list[str] | None = None,
    extra_attached: list[str] | None = None,
    tz_name: str | None = "UTC",
    exif_timestamps: bool = False,
    link_duplicates: bool = False,
    dry_run: bool = False,
    merge_into: str | None = None,
    no_merge: bool = False,
    interactive: bool = False,
) -> ImportConfig:
    return ImportConfig(
        output_root=str(output_root),
        me_values=["Alice"] if me is None else me,
        date_order=date_order,
        chat_title=chat_title,
        force_group=force_group,
        extra_markers=extra_markers or [],
        extra_attached=extra_attached or [],
        timezone_name=tz_name,
        exif_timestamps=exif_timestamps,
        link_duplicates=link_duplicates,
        dry_run=dry_run,
        set_file_times_fn=lambda p, ts_ms: os.utime(p, (ts_ms / 1000.0, ts_ms / 1000.0)),
        merge_into=merge_into,
        no_merge=no_merge,
        interactive=interactive,
        prompt_fn=lambda _msg: "",
    )


def _read_preserved_rows(output_root: Path) -> list[dict]:
    db_path = preservation.get_preserved_db_path(str(output_root))
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM preserved_messages ORDER BY msg_id")]


def test_discover_zip_paths_and_errors(tmp_path: Path) -> None:
    z_b = _make_zip(tmp_path / "b.zip", {"_chat.txt": ""})
    z_a = _make_zip(tmp_path / "a.zip", {"_chat.txt": ""})
    assert discover_zip_paths([str(tmp_path)]) == [str(z_a), str(z_b)]

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(ValueError, match="no .zip files"):
        discover_zip_paths([str(empty_dir)])

    with pytest.raises(FileNotFoundError):
        discover_zip_paths([str(tmp_path / "missing.zip")])


def test_zip_slip_rejected(tmp_path: Path) -> None:
    evil = _make_zip(tmp_path / "evil.zip", {"_chat.txt": "hi", "../escape.jpg": b"bad"})
    with zipfile.ZipFile(evil, "r") as zf:
        with pytest.raises(ValueError, match="Unsafe ZIP member"):
            read_zip_bundle(zf, str(evil))


def test_read_zip_bundle_prefers_chat_txt_and_rejects_ambiguous(tmp_path: Path) -> None:
    ios_zip = _make_zip(
        tmp_path / "ios.zip",
        {"_chat.txt": "[14/03/2025, 09:00:00] Alice: hi", "notes.txt": "ignored"},
    )
    with zipfile.ZipFile(ios_zip, "r") as zf:
        assert read_zip_bundle(zf, str(ios_zip)).txt_name == "_chat.txt"

    ambig = _make_zip(tmp_path / "ambig.zip", {"one.txt": "a", "two.txt": "b"})
    with zipfile.ZipFile(ambig, "r") as zf:
        with pytest.raises(ValueError, match="Multiple root-level .txt"):
            read_zip_bundle(zf, str(ambig))


def test_date_order_inference_and_conversion() -> None:
    dmy = [RawDateParts(25, 3, 2025, 14, 5, 0, None, "25/3/2025 14:05")]
    mdy = [RawDateParts(3, 25, 2025, 2, 5, 0, "PM", "3/25/2025 2:05 PM")]
    ymd = [RawDateParts(2025, 3, 25, 0, 10, 0, "AM", "2025/3/25 0:10 AM")]
    ambig = [
        RawDateParts(3, 4, 2025, 9, 0, 0, None, "3/4/2025 9:00"),
        RawDateParts(5, 6, 2025, 10, 0, 0, None, "5/6/2025 10:00"),
    ]
    equal_pair = [RawDateParts(5, 5, 2025, 10, 0, 0, None, "5/5/2025 10:00")]

    assert infer_date_order(dmy) == "dmy"
    assert infer_date_order(mdy) == "mdy"
    assert infer_date_order(ymd) == "ymd"
    assert infer_date_order(equal_pair) == "dmy"
    with pytest.raises(AmbiguousDateOrder):
        infer_date_order(ambig)

    tz = resolve_timezone("UTC")
    assert parse_timestamp_ms(mdy[0], "mdy", tz) == parse_timestamp_ms(dmy[0], "dmy", tz)
    midnight = RawDateParts(1, 1, 2025, 12, 0, 0, "AM", "1/1/2025 12:00 AM")
    noon = RawDateParts(1, 1, 2025, 12, 0, 0, "PM", "1/1/2025 12:00 PM")
    assert (
        parse_timestamp_ms(noon, "dmy", tz) - parse_timestamp_ms(midnight, "dmy", tz)
        == 12 * 3600 * 1000
    )


def test_multilingual_attachments_and_titles() -> None:
    assert strip_chat_title_prefix("Chat WhatsApp con Bob") == "Bob"
    assert strip_chat_title_prefix("WhatsApp-Chat mit Bob") == "Bob"
    assert strip_chat_title_prefix("Discussion WhatsApp avec Bob") == "Bob"
    assert strip_chat_title_prefix("BobとのWhatsAppチャット") == "Bob"

    # iOS French spacing, Turkish reversed placeholder, Chinese fullwidth colon
    fr_match = classify_attachment_line(
        "\u200e< pièce jointe : IMG-0001.jpg >\nHello", set(), [], set()
    )
    assert fr_match and fr_match.filename == "IMG-0001.jpg" and fr_match.caption == "Hello"
    assert fr_match.media_type == "image" and not fr_match.is_omitted

    tr_match = classify_attachment_line("<IMG-0002.jpg eklendi>", set(), [], set())
    assert tr_match and tr_match.filename == "IMG-0002.jpg"

    zh_match = classify_attachment_line("<附件：VID-0001.mp4>", set(), [], set())
    assert zh_match and zh_match.filename == "VID-0001.mp4" and zh_match.media_type == "video"

    # Android Farsi reversed placeholder and Italian non-angle-bracket view-once text
    fa_match = classify_attachment_line("فایل پیوست شد DOC-01.pdf", set(), [], set())
    assert fa_match and fa_match.filename == "DOC-01.pdf" and fa_match.media_type == "document"

    it_vo = classify_attachment_line(
        "Omesso dall'esportazione messaggio di testo visualizzabile una volta.",
        set(),
        [],
        set(),
    )
    assert it_vo and it_vo.is_omitted and it_vo.is_view_once == 1

    # Language-agnostic ZIP member fallback
    fallback = classify_attachment_line(
        "random_file_123.jpg\ncaption line", {"random_file_123.jpg"}, [], set()
    )
    assert (
        fallback
        and fallback.filename == "random_file_123.jpg"
        and fallback.caption == "caption line"
    )

    # Extra markers & extra attached
    extra_att = compile_extra_attached_patterns(["[custom: %s]"])
    extra_om = normalize_extra_markers(["<Missing clip>"])
    m_att = classify_attachment_line("[custom: clip.mp4]", set(), extra_att, extra_om)
    assert m_att and m_att.filename == "clip.mp4"
    m_om = classify_attachment_line("<missing clip>", set(), extra_att, extra_om)
    assert m_om and m_om.is_omitted


def test_me_matcher_strict_validation() -> None:
    parsed = parse_transcript(
        "14/03/2025, 09:00 - Alice: hi\n14/03/2025, 09:01 - +1 555 0100: hello\n"
    )
    matcher = MeMatcher(["+1-555-0100"])
    assert matcher.is_me("+1 555 0100")
    assert not matcher.is_me("Alice")
    matcher.validate_against_messages(parsed.messages, "chat.zip")

    bad = MeMatcher(["Charlie"])
    with pytest.raises(ValueError, match="did not match any speaker"):
        bad.validate_against_messages(parsed.messages, "chat.zip")


def test_without_media_then_with_media_upgrade_and_noop_protection(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    cfg = _make_config(out_dir, me=["Alice"], tz_name="UTC")

    txt_without = (
        "14/03/2025, 09:00 - Messages and calls are end-to-end encrypted.\n"
        "14/03/2025, 09:05 - Alice: Hello Bob!\n"
        "14/03/2025, 09:06 - Bob: <Media omitted>\n"
        "14/03/2025, 09:07 - Alice: <Media omitted>\n"
        "Nice photo\n"
    )
    z_without = _make_zip(tmp_path / "no_media.zip", {"WhatsApp Chat with Bob.txt": txt_without})

    r1 = import_single_zip(str(z_without), cfg, logger)
    assert r1.chat_type == "contact"
    assert r1.chat_title == "Bob"
    assert r1.messages_inserted == 4
    assert r1.messages_upgraded == 0

    rows1 = _read_preserved_rows(out_dir)
    assert len(rows1) == 4
    assert rows1[0]["media_type"] == "service"
    assert rows1[1]["from_me"] == 1 and rows1[1]["text_body"] == "Hello Bob!"
    assert (
        rows1[2]["archive_path"] is None
        and rows1[2]["preservation_reason"] == PRESERVATION_REASON_IMPORT
    )
    assert (
        rows1[3]["archive_path"] is None and rows1[3]["source_platform"] == SOURCE_PLATFORM_EXPORT
    )

    # Re-import WITH media: upgrades rows 2 & 3 in place with ZERO duplicates
    img1 = _make_minimal_jpeg()
    img2 = _make_minimal_jpeg() + b"\x00"
    txt_with = (
        "14/03/2025, 09:00 - Messages and calls are end-to-end encrypted.\n"
        "14/03/2025, 09:05 - Alice: Hello Bob!\n"
        "14/03/2025, 09:06 - Bob: \u200eIMG-20250314-WA0001.jpg (file attached)\n"
        "14/03/2025, 09:07 - Alice: \u200eIMG-20250314-WA0002.jpg (file attached)\n"
        "Nice photo\n"
    )
    z_with = _make_zip(
        tmp_path / "with_media.zip",
        {
            "WhatsApp Chat with Bob.txt": txt_with,
            "IMG-20250314-WA0001.jpg": img1,
            "IMG-20250314-WA0002.jpg": img2,
        },
    )
    r2 = import_single_zip(str(z_with), cfg, logger)
    assert r2.messages_inserted == 0
    assert r2.messages_upgraded == 2
    assert r2.messages_skipped == 2
    assert r2.media_copied == 2

    rows2 = _read_preserved_rows(out_dir)
    assert len(rows2) == 4
    assert rows2[2]["archive_path"] == "Contacts/Bob/2025/Received/IMG-20250314-WA0001.jpg"
    assert rows2[2]["media_size"] == len(img1)
    assert rows2[3]["archive_path"] == "Contacts/Bob/2025/Sent/IMG-20250314-WA0002.jpg"
    assert rows2[3]["text_body"] == "Nice photo"

    # Re-import WITH --exif-timestamps enabled: must skip already-archived rows (no _1 dupes)
    cfg_exif = _make_config(out_dir, me=["Alice"], tz_name="UTC", exif_timestamps=True)
    r3 = import_single_zip(str(z_with), cfg_exif, logger)
    assert r3.messages_inserted == 0
    assert r3.messages_upgraded == 0
    assert r3.media_copied == 0
    assert not (out_dir / "Contacts/Bob/2025/Received/IMG-20250314-WA0001_1.jpg").exists()

    # Re-import WITHOUT media over WITH media: safe no-op, never wipes archive_path
    r4 = import_single_zip(str(z_without), cfg, logger)
    assert r4.messages_inserted == 0
    assert r4.messages_upgraded == 0
    assert r4.messages_skipped == 4
    rows4 = _read_preserved_rows(out_dir)
    assert rows4[2]["archive_path"] == "Contacts/Bob/2025/Received/IMG-20250314-WA0001.jpg"


def test_disk_collision_and_group_detection_and_dry_run(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    cfg = _make_config(out_dir, me=["Alice"], tz_name="UTC")

    # Pre-populate a colliding file with DIFFERENT bytes in the target folder
    target_dir = out_dir / "Groups" / "Weekend Crew" / "2025" / "Received"
    target_dir.mkdir(parents=True)
    (target_dir / "photo.jpg").write_bytes(b"different-existing-bytes")

    txt = (
        "[14/03/2025, 10:00:00] Alice: Hey everyone\n"
        "[14/03/2025, 10:01:00] Bob: <attached: photo.jpg>\n"
        "[14/03/2025, 10:02:00] Charlie: <attached: photo.jpg>\n"
    )
    z_group = _make_zip(
        tmp_path / "WhatsApp Chat - Weekend Crew.zip",
        {"_chat.txt": txt, "photo.jpg": _make_minimal_jpeg()},
    )

    # Dry run leaves no DB behind
    dry_out = tmp_path / "dry_archive"
    dry_res = import_single_zip(
        str(z_group), _make_config(dry_out, me=["Alice"], dry_run=True), logger
    )
    assert dry_res.messages_inserted == 3
    assert dry_res.media_copied == 2
    assert not os.path.exists(preservation.get_preserved_db_path(str(dry_out)))

    res = import_single_zip(str(z_group), cfg, logger)
    assert res.chat_type == "group"
    assert res.chat_title == "Weekend Crew"
    assert res.media_copied == 1
    assert res.media_reused == 1

    rows = _read_preserved_rows(out_dir)
    # Both Bob and Charlie resolve to photo_1.jpg (avoiding overwrite of unrelated photo.jpg)
    assert rows[1]["archive_path"] == "Groups/Weekend Crew/2025/Received/photo_1.jpg"
    assert rows[2]["archive_path"] == "Groups/Weekend Crew/2025/Received/photo_1.jpg"


def test_batch_import_continues_past_bad_zip(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    src = tmp_path / "zips"
    src.mkdir()
    _make_zip(src / "01_bad.zip", {"readme.txt": "not a whatsapp export"})
    _make_zip(
        src / "02_good.zip",
        {
            "WhatsApp Chat with Bob.txt": "14/03/2025, 09:00 - Alice: hi\n14/03/2025, 09:01 - Bob: yo\n"
        },
    )

    out_dir = tmp_path / "out"
    batch = run_import_zip([str(src)], _make_config(out_dir, me=["Alice"]), logger)
    assert len(batch.failed) == 1
    assert len(batch.succeeded) == 1
    assert batch.succeeded[0].messages_inserted == 2


def test_config_generate_zip_isolated(tmp_path: Path) -> None:
    with patch("sys.argv", ["wab-archiver", "config", "generate", "zip"]):
        with patch("os.getcwd", return_value=str(tmp_path)):
            with pytest.raises(SystemExit) as exc:
                archiver_main.parse_args()
            assert exc.value.code == 0

    generated = tmp_path / "example-import-config.toml"
    assert generated.is_file()
    text = generated.read_text(encoding="utf-8")
    assert "import_zip" in text
    assert "me =" in text
    assert "wa_root" not in text
    assert "ios_backup" not in text

    # Default / android / ios templates stay completely unpolluted
    assert "import_zip" not in archiver_main._build_example_config(None)
    assert "import_zip" not in archiver_main._build_example_config("android")
    assert "import_zip" not in archiver_main._build_example_config("ios")


def test_cli_import_zip_requires_me_and_rejects_conflicts(tmp_path: Path) -> None:
    with patch("sys.argv", ["wab-archiver", "--import-zip", "chat.zip", "-o", str(tmp_path)]):
        with pytest.raises(SystemExit) as exc:
            archiver_main.parse_args()
        assert exc.value.code == 2

    with patch(
        "sys.argv",
        [
            "wab-archiver",
            "--import-zip",
            "chat.zip",
            "--wa-root",
            "wa",
            "--me",
            "Alice",
            "-o",
            str(tmp_path),
        ],
    ):
        with pytest.raises(SystemExit) as exc:
            archiver_main.parse_args()
        assert exc.value.code == 2


def test_caption_stripped_without_media_upgrade_omitted_type_and_edited_marker(
    tmp_path: Path,
) -> None:
    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    cfg = _make_config(out_dir, me=["Alice"], tz_name="UTC")

    # Edited markers stripped cleanly across multiple languages
    cleaned_en, ed_en = strip_edited_marker("Updated text <This message was edited>")
    assert cleaned_en == "Updated text" and ed_en == 1
    cleaned_it, ed_it = strip_edited_marker("Ciao mondo <Questo messaggio è stato modificato>")
    assert cleaned_it == "Ciao mondo" and ed_it == 1
    cleaned_de, ed_de = strip_edited_marker("Hallo <Diese Nachricht wurde bearbeitet.>")
    assert cleaned_de == "Hallo" and ed_de == 1
    cleaned_ar, ed_ar = strip_edited_marker("مرحبا <تم تعديل هذه الرسالة>")
    assert cleaned_ar == "مرحبا" and ed_ar == 1
    untouched, ed_no = strip_edited_marker("Plain message with <brackets> inside")
    assert untouched == "Plain message with <brackets> inside" and ed_no == 0

    # Generic omitted marker uses dedicated 'omitted' category (never 'document')
    om = classify_attachment_line("<Media omitted>", set(), [], set())
    assert om is not None and om.media_type == "omitted" and om.is_omitted

    # Android without-media strips captions on BOTH attached and still-omitted media
    txt_without = (
        "14/03/2025, 09:05 - Alice: Original line <This message was edited>\n"
        "14/03/2025, 09:06 - Bob: <Media omitted>\n"
        "14/03/2025, 09:07 - Alice: <Media omitted>\n"
    )
    txt_with = (
        "14/03/2025, 09:05 - Alice: Original line <This message was edited>\n"
        "14/03/2025, 09:06 - Bob: \u200eIMG-20250314-WA0001.jpg (file attached)\n"
        "Restored photo caption\n"
        "14/03/2025, 09:07 - Alice: <Media omitted>\n"
        "Restored omitted caption\n"
        "14/03/2025, 09:08 - Alice: \u200eDOC-20250314-WA0001. (file attached)\n"
    )
    z_wo = _make_zip(tmp_path / "wo.zip", {"WhatsApp Chat with Bob.txt": txt_without})
    z_wi = _make_zip(
        tmp_path / "wi.zip",
        {
            "WhatsApp Chat with Bob.txt": txt_with,
            "IMG-20250314-WA0001.jpg": _make_minimal_jpeg(),
            "DOC-20250314-WA0001.": b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n",
        },
    )

    r1 = import_single_zip(str(z_wo), cfg, logger)
    assert r1.messages_inserted == 3
    rows1 = _read_preserved_rows(out_dir)
    assert rows1[0]["text_body"] == "Original line" and rows1[0]["is_edited"] == 1
    assert rows1[1]["media_type"] == "omitted" and rows1[1]["text_body"] == ""
    assert rows1[2]["media_type"] == "omitted" and rows1[2]["text_body"] == ""

    # Upgrade from with-media: 0 duplicates, both captions restored, PDF MIME sniffed
    r2 = import_single_zip(str(z_wi), cfg, logger)
    assert r2.messages_inserted == 1  # only the new 09:08 PDF
    assert r2.messages_upgraded == 2  # both 09:06 photo+caption and 09:07 omitted+caption
    assert r2.messages_skipped == 1
    rows2 = _read_preserved_rows(out_dir)
    assert len(rows2) == 4
    assert rows2[1]["media_type"] == "image"
    assert rows2[1]["text_body"] == "Restored photo caption"
    assert rows2[1]["archive_path"] is not None
    assert rows2[2]["media_type"] == "omitted"
    assert rows2[2]["text_body"] == "Restored omitted caption"
    assert rows2[2]["archive_path"] is None
    assert rows2[3]["media_type"] == "document"
    assert '"application/pdf"' in (rows2[3]["service_metadata"] or "")

    # Re-importing without-media over with-media must NOT wipe captions or archive_path
    r3 = import_single_zip(str(z_wo), cfg, logger)
    assert r3.messages_inserted == 0
    assert r3.messages_upgraded == 0
    assert r3.messages_skipped == 3
    rows3 = _read_preserved_rows(out_dir)
    assert rows3[1]["text_body"] == "Restored photo caption"
    assert rows3[1]["archive_path"] is not None
    assert rows3[2]["text_body"] == "Restored omitted caption"


def test_ios_inline_trailing_markers_deleted_and_service_events(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    cfg = _make_config(out_dir, me=["Alice"], tz_name="UTC")

    # Deleted-message classification across platforms & languages
    assert classify_deleted_message("This message was deleted.") == "other"
    assert classify_deleted_message("\u200eQuesto messaggio è stato eliminato.") == "other"
    assert classify_deleted_message("Du hast diese Nachricht gelöscht.") == "me"
    assert classify_deleted_message("Vous avez supprimé ce message") == "me"
    assert classify_deleted_message("This message was deleted by an admin.") == "admin"
    assert classify_deleted_message("Regular message about deletion") is None

    # E2E notice detection
    assert is_e2e_notice(
        "\u200eMessages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them."
    )
    assert not is_e2e_notice("Hello Bob")

    # Inline trailing iOS markers (with and without LRM, multiline caption, doc filename)
    m_att = classify_attachment_line(
        "Line 1\nLine 2 \u200e<attached: 0001-PHOTO.jpg>", set(), [], set()
    )
    assert m_att and m_att.filename == "0001-PHOTO.jpg" and m_att.caption == "Line 1\nLine 2"
    m_att_no_lrm = classify_attachment_line("Caption <attached: 0002-PHOTO.jpg>", set(), [], set())
    assert m_att_no_lrm and m_att_no_lrm.filename == "0002-PHOTO.jpg"
    assert m_att_no_lrm.caption == "Caption"
    m_doc = classify_attachment_line("report.pdf \u200edocument omitted", set(), [], set())
    assert m_doc and m_doc.is_omitted and m_doc.media_type == "document"
    assert m_doc.caption == "report.pdf"
    # Guard: plain text ending with unbracketed omitted text without LRM must NOT match
    assert classify_attachment_line("I saw an image omitted", set(), [], set()) is None

    # End-to-end iOS group export with E2E banner, group-title system event, deleted & inline media
    txt_wo = (
        "[14/03/2025, 09:00:00] Crew Chat: \u200eMessages and calls are end-to-end encrypted. Only people in this chat can read, listen to, or share them.\n"
        "[14/03/2025, 09:00:01] Crew Chat: \u200eBob added Charlie.\n"
        "\u200e[14/03/2025, 09:01:00] Bob: Look here \u200eimage omitted\n"
        "\u200e[14/03/2025, 09:02:00] Alice: \u200eLine A\nLine B \u200eimage omitted\n"
        "\u200e[14/03/2025, 09:03:00] Charlie: specs.zip \u200edocument omitted\n"
        "[14/03/2025, 09:04:00] Bob: \u200eThis message was deleted.\n"
        "[14/03/2025, 09:05:00] Alice: \u200eYou deleted this message.\n"
    )
    txt_wi = txt_wo.replace(
        "Look here \u200eimage omitted", "Look here \u200e<attached: 0001-PHOTO.jpg>"
    ).replace("Line B \u200eimage omitted", "Line B \u200e<attached: 0002-PHOTO.jpg>")

    z_wo = _make_zip(tmp_path / "WhatsApp Chat - Crew Chat.zip", {"_chat.txt": txt_wo})
    z_wi = _make_zip(
        tmp_path / "WhatsApp Chat - Crew Chat (media).zip",
        {
            "_chat.txt": txt_wi,
            "0001-PHOTO.jpg": _make_minimal_jpeg(),
            "0002-PHOTO.jpg": _make_minimal_jpeg() + b"\x01",
        },
    )

    r1 = import_single_zip(str(z_wo), cfg, logger)
    assert r1.chat_type == "group" and r1.chat_title == "Crew Chat"
    assert r1.messages_inserted == 7

    # Upgrade with-media: 2 inline images upgraded in place, 0 duplicates
    r2 = import_single_zip(
        str(z_wi), _make_config(out_dir, me=["Alice"], chat_title="Crew Chat"), logger
    )
    assert r2.messages_inserted == 0
    assert r2.messages_upgraded == 2
    assert r2.media_copied == 2

    rows = _read_preserved_rows(out_dir)
    assert len(rows) == 7
    assert rows[0]["media_type"] == "service" and rows[0]["sender"] == "System"
    assert rows[1]["media_type"] == "service" and rows[1]["sender"] == "System"
    assert rows[2]["media_type"] == "image" and rows[2]["text_body"] == "Look here"
    assert rows[2]["archive_path"] is not None
    assert rows[3]["media_type"] == "image" and rows[3]["text_body"] == "Line A\nLine B"
    assert rows[3]["archive_path"] is not None
    assert rows[4]["media_type"] == "document" and rows[4]["text_body"] == "specs.zip"
    assert rows[5]["media_type"] == "deleted" and rows[5]["from_me"] == 0
    assert rows[6]["media_type"] == "deleted" and rows[6]["from_me"] == 1

    # Confirm group title itself is NOT listed in preserved_chats.members_json
    db_path = preservation.get_preserved_db_path(str(out_dir))
    with sqlite3.connect(db_path) as conn:
        members_json = conn.execute("SELECT members_json FROM preserved_chats").fetchone()[0]
    assert "Crew Chat" not in members_json


def test_polls_and_shared_locations_parsed_and_persisted(tmp_path: Path) -> None:
    import json as _json

    # Locations (EN, IT, standalone URL, and false-positive prose guard)
    loc_en = classify_location("Location: https://maps.google.com/?q=45.4642,9.1900")
    assert (
        loc_en
        and loc_en.latitude == pytest.approx(45.4642)
        and loc_en.longitude == pytest.approx(9.19)
    )
    loc_it = classify_location("\u200ePosizione: https://maps.google.com/?q=-33.8688,151.2093")
    assert loc_it and loc_it.latitude == pytest.approx(-33.8688)
    assert classify_location("Meet me here: https://maps.google.com/?q=45.4642,9.1900") is None
    assert classify_location("Location: https://maps.google.com/?q=999.0,0.0") is None

    # Polls (EN, IT with bidi before count, FR with NBSP before colon, and guard)
    poll_en = classify_poll("POLL:\nLunch spot?\nOPTION: Pizza (3 votes)\nOPTION: Sushi (1 vote)\n")
    assert poll_en and poll_en.question == "Lunch spot?" and poll_en.total_votes == 4
    assert [o["vote_count"] for o in poll_en.options] == [3, 1]
    poll_fr = classify_poll(
        "SONDAGE\u00a0\u00a0:\nOù aller ?\nOPTION\u00a0\u00a0: Paris (2 votes)\n"
    )
    assert poll_fr and poll_fr.question == "Où aller ?" and poll_fr.total_votes == 2
    assert classify_poll("POLL:\nNot a poll\nJust plain text") is None

    # End-to-end persistence into preserved_messages.db
    out_dir = tmp_path / "archive"
    txt = (
        "14/03/2025, 10:00 - Alice: Location: https://maps.google.com/?q=45.4642,9.1900\n"
        "14/03/2025, 10:01 - Bob: POLL:\nDinner?\nOPTION: Pasta (\u200e2 votes)\nOPTION: Salad (\u200e1 vote)\n"
    )
    z = _make_zip(tmp_path / "chat.zip", {"WhatsApp Chat with Bob.txt": txt})
    import_single_zip(str(z), _make_config(out_dir, me=["Alice"]), logging.getLogger("test"))
    rows = _read_preserved_rows(out_dir)
    assert len(rows) == 2
    assert rows[0]["media_type"] == "location"
    assert rows[0]["latitude"] == pytest.approx(45.4642)
    assert rows[0]["longitude"] == pytest.approx(9.19)
    assert rows[0]["location_url"] == "https://maps.google.com/?q=45.4642,9.1900"
    assert rows[1]["media_type"] == "poll"
    assert rows[1]["text_body"] == "Dinner?"
    pdata = _json.loads(rows[1]["poll_data"])
    assert pdata["total_votes"] == 3
    assert [o["name"] for o in pdata["options"]] == ["Pasta", "Salad"]


def test_archive_db_tracking_and_exif_and_link_duplicates(tmp_path: Path) -> None:
    import hashlib

    from shared.db import EXPORT_ZIP_PREFIX
    from wab_archiver import archive_db

    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    img_bytes = _make_minimal_jpeg()
    raw_md5 = hashlib.md5(img_bytes).digest()

    txt = (
        "14/03/2025, 09:00 - Alice: Look\n"
        "14/03/2025, 09:01 - Bob: IMG-20250314-WA0001.jpg (file attached)\n"
    )
    z_path = _make_zip(
        tmp_path / "media.zip",
        {"WhatsApp Chat with Bob.txt": txt, "IMG-20250314-WA0001.jpg": img_bytes},
    )

    # Dry run must NOT create .wa_media_archiver.db
    dry_out = tmp_path / "dry_archive"
    import_single_zip(str(z_path), _make_config(dry_out, me=["Alice"], dry_run=True), logger)
    assert not (dry_out / ".wa_media_archiver.db").exists()

    # Real import with EXIF stamping: stores raw pre-EXIF MD5 and marks exif_stamped = 1
    cfg = _make_config(out_dir, me=["Alice"], exif_timestamps=True)
    import_single_zip(str(z_path), cfg, logger)

    rows = _read_preserved_rows(out_dir)
    media_row = rows[1]
    assert media_row["original_path"] is not None
    assert media_row["original_path"].startswith(EXPORT_ZIP_PREFIX)
    assert media_row["original_path"].endswith("/IMG-20250314-WA0001.jpg")

    arc_conn = archive_db.open_archive_db(str(out_dir))
    try:
        f_row = arc_conn.execute(
            "SELECT original_path, md5, size FROM files WHERE original_path = ?",
            (media_row["original_path"],),
        ).fetchone()
        assert f_row is not None
        assert bytes(f_row[1]) == raw_md5
        assert int(f_row[2]) == len(img_bytes)

        ac_row = arc_conn.execute(
            "SELECT archive_path, is_hardlink, timestamp_ms, exif_stamped "
            "FROM archive_copies WHERE original_path = ?",
            (media_row["original_path"],),
        ).fetchone()
        assert ac_row is not None
        assert ac_row[0] == media_row["archive_path"]
        assert int(ac_row[1]) == 0
        assert int(ac_row[2]) == media_row["timestamp_ms"]
        assert int(ac_row[3]) == 1

        # Excluded from ADB pull delta pre-filters, included in load_canonical_copies
        assert archive_db.build_archive_filename_index(arc_conn) == {}
        assert archive_db.build_verified_archive_filename_index(arc_conn, str(out_dir)) == {}
        assert archive_db.build_verified_exif_stamped_paths(arc_conn, str(out_dir)) == {}
        canonical = archive_db.load_canonical_copies(arc_conn, str(out_dir))
        assert raw_md5 in canonical
    finally:
        arc_conn.close()

    # Cross-source --link-duplicates hardlinks against an existing canonical live copy
    link_out = tmp_path / "link_archive"
    live_file = link_out / "Contacts" / "Existing (0015550100)" / "2024" / "Received" / "live.jpg"
    live_file.parent.mkdir(parents=True)
    live_file.write_bytes(img_bytes)
    live_mtime = 1_700_000_000
    os.utime(live_file, (live_mtime, live_mtime))
    arc_conn2 = archive_db.open_archive_db(str(link_out))
    try:
        archive_db.record_file_archived(
            arc_conn2.cursor(),
            "Media/WhatsApp Images/live.jpg",
            raw_md5,
            "Contacts/Existing (0015550100)/2024/Received/live.jpg",
            len(img_bytes),
            0,
            live_mtime * 1000,
        )
        arc_conn2.commit()
    finally:
        arc_conn2.close()

    import_single_zip(
        str(z_path), _make_config(link_out, me=["Alice"], link_duplicates=True), logger
    )
    imported_file = link_out / "Contacts" / "Bob" / "2025" / "Received" / "IMG-20250314-WA0001.jpg"
    assert imported_file.is_file()
    assert os.path.samefile(live_file, imported_file)
    assert int(os.stat(live_file).st_mtime) == live_mtime

    arc_conn2 = archive_db.open_archive_db(str(link_out))
    try:
        ac_link = arc_conn2.execute(
            "SELECT is_hardlink FROM archive_copies WHERE archive_path = ?",
            ("Contacts/Bob/2025/Received/IMG-20250314-WA0001.jpg",),
        ).fetchone()
        assert ac_link is not None and int(ac_link[0]) == 1
    finally:
        arc_conn2.close()


def test_export_zip_excluded_from_archiver_restore(tmp_path: Path) -> None:
    import hashlib
    from types import SimpleNamespace

    from wab_archiver import archive_db

    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive"
    img_bytes = _make_minimal_jpeg()
    arc_file = out_dir / "Contacts" / "Bob" / "2025" / "Received" / "IMG-1.jpg"
    arc_file.parent.mkdir(parents=True)
    arc_file.write_bytes(img_bytes)
    live_file = out_dir / "Contacts" / "Alice" / "2025" / "Received" / "IMG-2.jpg"
    live_file.parent.mkdir(parents=True)
    live_file.write_bytes(img_bytes + b"\x00")

    conn = archive_db.open_archive_db(str(out_dir))
    try:
        cur = conn.cursor()
        archive_db.record_file_archived(
            cur,
            "export_zip/abcdef0123456789/IMG-1.jpg",
            hashlib.md5(img_bytes).digest(),
            "Contacts/Bob/2025/Received/IMG-1.jpg",
            len(img_bytes),
            0,
            1_700_000_000_000,
        )
        archive_db.record_file_archived(
            cur,
            "Media/WhatsApp Images/IMG-2.jpg",
            hashlib.md5(img_bytes + b"\x00").digest(),
            "Contacts/Alice/2025/Received/IMG-2.jpg",
            len(img_bytes) + 1,
            0,
            1_700_000_000_000,
        )
        conn.commit()
    finally:
        conn.close()

    args = SimpleNamespace(output=str(out_dir), dry_run=False, timezone="UTC")
    archiver_main.run_restore_mode(args, logger)

    assert (out_dir / "Media" / "WhatsApp Images" / "IMG-2.jpg").is_file()
    assert not (out_dir / "export_zip").exists()


def test_root_txt_attachment_android_and_ios(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")

    # Android: WhatsApp Chat with Bob.txt + root notes.txt attachment
    android_zip = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: notes.txt (file attached)\n"
                "14/03/2025, 09:01 - Alice: Thanks!\n"
            ),
            "notes.txt": "grocery list\n- milk\n",
        },
    )
    out_a = tmp_path / "out_android"
    res_a = import_single_zip(str(android_zip), _make_config(out_a), logger)
    assert res_a.messages_inserted == 2
    assert res_a.media_copied == 1
    assert res_a.media_missing == 0
    assert (out_a / "Contacts" / "Bob" / "2025" / "Received" / "notes.txt").is_file()

    # iOS: _chat.txt + root notes.txt attachment
    ios_zip = _make_zip(
        tmp_path / "WhatsApp Chat - Bob.zip",
        {
            "_chat.txt": (
                "[14/03/2025, 09:00:00] Bob: \u200e<attached: notes.txt>\n"
                "[14/03/2025, 09:01:00] Alice: Got it\n"
            ),
            "notes.txt": "ios note content\n",
        },
    )
    out_i = tmp_path / "out_ios"
    res_i = import_single_zip(str(ios_zip), _make_config(out_i), logger)
    assert res_i.messages_inserted == 2
    assert res_i.media_copied == 1
    assert res_i.media_missing == 0
    assert (out_i / "Contacts" / "Bob" / "2025" / "Received" / "notes.txt").is_file()


def test_rename_1on1_chat_stays_contact_and_ios_filename_mismatch(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")

    # Android 1:1 with --chat-title override should remain a contact, not become a group
    android_zip = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: IMG-1.jpg (file attached)\n"
                "14/03/2025, 09:01 - Alice: Nice!\n"
            ),
            "IMG-1.jpg": _make_minimal_jpeg(),
        },
    )
    out_a = tmp_path / "out_rename"
    res_a = import_single_zip(
        str(android_zip),
        _make_config(out_a, chat_title="Bob Work"),
        logger,
    )
    assert res_a.chat_type == "contact"
    assert res_a.chat_title == "Bob Work"
    assert (out_a / "Contacts" / "Bob Work" / "2025" / "Received" / "IMG-1.jpg").is_file()

    # iOS 1:1 where ZIP stem differs from speaker display name in _chat.txt
    ios_zip = _make_zip(
        tmp_path / "WhatsApp Chat - Bob.zip",
        {
            "_chat.txt": (
                "[14/03/2025, 09:00:00] +1 555 0100: \u200e<attached: IMG-2.jpg>\n"
                "[14/03/2025, 09:01:00] Alice: Hi\n"
            ),
            "IMG-2.jpg": _make_minimal_jpeg(),
        },
    )
    out_i = tmp_path / "out_ios_mismatch"
    res_i = import_single_zip(
        str(ios_zip),
        _make_config(out_i, chat_title="Bob"),
        logger,
    )
    assert res_i.chat_type == "contact"
    assert (out_i / "Contacts" / "Bob (0015550100)" / "2025" / "Received" / "IMG-2.jpg").is_file()


def test_post_commit_health_check_failure_preserves_committed_media(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    zp = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: IMG-1.jpg (file attached)\n"
                "14/03/2025, 09:01 - Alice: Ok\n"
            ),
            "IMG-1.jpg": _make_minimal_jpeg(),
        },
    )
    out_dir = tmp_path / "out_health_fail"
    with (
        patch(
            "wab_archiver.preservation.check_preserved_db_health",
            side_effect=RuntimeError("simulated post-commit check failure"),
        ),
        pytest.raises(RuntimeError, match="simulated post-commit check failure"),
    ):
        import_single_zip(str(zp), _make_config(out_dir), logger)

    # Media file must NOT have been unlinked after DBs already committed
    assert (out_dir / "Contacts" / "Bob" / "2025" / "Received" / "IMG-1.jpg").is_file()


def test_dry_run_special_path_and_streaming_collision(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    out_dir = tmp_path / "archive #1 with spaces"
    img_a = _make_minimal_jpeg()
    img_b = img_a + b"\x01\x02\x03"

    zp = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: photo.jpg (file attached)\n"
                "14/03/2025, 09:01 - Alice: Got it\n"
            ),
            "photo.jpg": img_a,
        },
    )
    # Pre-seed an existing different file at destination to verify streaming _1 collision
    dest = out_dir / "Contacts" / "Bob" / "2025" / "Received" / "photo.jpg"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(img_b)

    res = import_single_zip(str(zp), _make_config(out_dir), logger)
    assert res.messages_inserted == 2
    assert res.media_copied == 1
    assert (out_dir / "Contacts" / "Bob" / "2025" / "Received" / "photo_1.jpg").is_file()

    # Subsequent dry-run against path containing '#' and spaces must succeed cleanly
    dry = import_single_zip(str(zp), _make_config(out_dir, dry_run=True), logger)
    assert dry.messages_skipped == 2
    assert dry.messages_inserted == 0


def test_parser_spaced_ampm_and_casefold_suffix_expansion() -> None:
    from wab_archiver.export_importer.attachments import _find_normalized_suffix_start

    es_text = (
        "14/03/2025, 9:15 a. m. - Bob: Buenos dias\n14/03/2025, 3:45 p. m. - Alice: Buenas tardes\n"
    )
    parsed_es = parse_transcript(es_text)
    assert parsed_es.platform == "android"
    assert len(parsed_es.messages) == 2
    tz = resolve_timezone("UTC")
    ts1 = parse_timestamp_ms(parsed_es.messages[0].raw_date, "dmy", tz)
    ts2 = parse_timestamp_ms(parsed_es.messages[1].raw_date, "dmy", tz)
    assert ts2 > ts1

    it_text = (
        "[14/03/2025, 9:15:00 matt.] Bob: Buongiorno\n"
        "[14/03/2025, 3:45:00 pom.] Alice: Buon pomeriggio\n"
    )
    parsed_it = parse_transcript(it_text)
    assert parsed_it.platform == "ios"
    assert len(parsed_it.messages) == 2

    # Casefold-expanding character ('ß' -> 'ss') must slice exact start index
    raw = "Hallo Welt <groß>"
    cut = _find_normalized_suffix_start(raw, "<gross>")
    assert cut == raw.index("<groß>")


def test_safe_member_basename_strips_trailing_dots_and_spaces() -> None:
    from wab_archiver.export_importer.zipio import safe_member_basename

    assert safe_member_basename("DOC-20250314-WA0001.") == "DOC-20250314-WA0001"
    assert safe_member_basename("report.pdf . ") == "report.pdf"
    assert safe_member_basename(".hidden") == ".hidden"
    with pytest.raises(ValueError):
        safe_member_basename("...")


def test_call_and_system_event_classifiers() -> None:
    from wab_archiver.export_importer.attachments import (
        classify_call_message,
        is_system_event_message,
    )

    # Android bare call labels (EN + IT)
    c1 = classify_call_message("Missed voice call")
    assert c1 is not None and not c1.is_video and not c1.is_group and c1.outcome == "missed"
    assert c1.detail == ""

    c2 = classify_call_message("Videochiamata persa")
    assert c2 is not None and c2.is_video and not c2.is_group and c2.outcome == "missed"

    # iOS LRM-prefixed call with duration and participant count
    c3 = classify_call_message(
        "\u200eChiamata persa. \u200e\u200e36 secondi • \u200ePartecipanti: 2"
    )
    assert c3 is not None and not c3.is_video and c3.outcome == "missed"
    assert c3.label == "Chiamata persa"
    assert c3.detail == "36 secondi • Partecipanti: 2"

    c4 = classify_call_message(
        "\u200eMissed video call. \u200e\u200e4 minutes • \u200eParticipants: 2"
    )
    assert c4 is not None and c4.is_video and c4.outcome == "missed"
    assert c4.detail == "4 minutes • Participants: 2"

    # Regular chat text (including lowercase phrases matching call words) must NOT match
    assert classify_call_message("I missed a call yesterday") is None
    assert classify_call_message("Chiamata") is None
    assert classify_call_message("nessuna risposta") is None
    assert classify_call_message("no answer") is None
    assert classify_call_message("Call me later\nMissed voice call") is None

    # Duplicate upstream ios.fa canceled-video string must resolve to is_video=True
    c_fa = classify_call_message("تماس تصویری لغو شده")
    assert c_fa is not None and c_fa.is_video is True and c_fa.outcome == "canceled"

    # System event templates (iOS participant-prefixed notices, period inside or outside quotes)
    assert is_system_event_message("\u200eAlice created the group “Weekend.”")
    assert is_system_event_message("\u200eAlice created the group “Weekend”.")
    assert is_system_event_message("\u200eAlice changed this group's icon.")
    assert is_system_event_message("\u200eYou added Bob.")
    assert is_system_event_message('\u200eAlice ha creato il gruppo "Weekend".')
    assert is_system_event_message("\u200eAlice ha cambiato l'immagine del gruppo.")
    assert is_system_event_message("\u200eHai aggiunto Bob.")

    # Android E2E notices (with trailing *Learn more*) and security/business notices
    assert is_e2e_notice(
        "Messages and calls are end-to-end encrypted. "
        "Only people in this chat can read, listen to, or share them. *Learn more*"
    )
    assert is_e2e_notice(
        "I messaggi e le chiamate sono crittografati end-to-end. "
        "Solo le persone in questa chat possono leggerne, ascoltarne o condividerne il contenuto. "
        "*Scopri di più*"
    )
    assert is_system_event_message("Your security code with Bob changed. Tap to learn more.")
    assert is_system_event_message(
        "This business account is now registered as a standard account. Tap to learn more."
    )
    assert not is_system_event_message("Hey Alice, let's meet tonight")


def test_inspect_excludes_calls_from_speakers_and_counts_service(tmp_path: Path) -> None:
    from wab_archiver.export_importer.inspect import ExportInspectionOptions, inspect_export_zip

    # Android 1:1 where Charlie only appears as a missed-call caller
    android_zip = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: Missed video call\n"
                "14/03/2025, 09:01 - Bob: Hello\n"
                "14/03/2025, 09:02 - Alice: nessuna risposta\n"
            )
        },
    )
    out_dir = tmp_path / "out_inspect"
    info = inspect_export_zip(
        str(android_zip),
        ExportInspectionOptions(
            output_root=str(out_dir),
            display_filename=android_zip.name,
            date_order="dmy",
            chat_title=None,
            force_group=False,
            timezone_name="UTC",
            extra_markers=[],
            extra_attached=[],
        ),
    )
    assert info["service_count"] == 1
    assert {s["name"]: s["count"] for s in info["speakers"]} == {"Bob": 1, "Alice": 1}

    # iOS export: call and participant-prefixed system event excluded from speakers
    ios_zip = _make_zip(
        tmp_path / "WhatsApp Chat - Weekend.zip",
        {
            "_chat.txt": (
                "[14/03/2025, 09:00:00] Bob: \u200eBob created the group “Weekend.”\n"
                "[14/03/2025, 09:01:00] Charlie: \u200eMissed voice call. "
                "\u200e\u200e10 seconds • \u200eParticipants: 2\n"
                "[14/03/2025, 09:02:00] Alice: Hi!\n"
            )
        },
    )
    ios_info = inspect_export_zip(
        str(ios_zip),
        ExportInspectionOptions(
            output_root=str(out_dir),
            display_filename=ios_zip.name,
            date_order="dmy",
            chat_title=None,
            force_group=True,
            timezone_name="UTC",
            extra_markers=[],
            extra_attached=[],
        ),
    )
    assert ios_info["service_count"] == 2
    assert {s["name"]: s["count"] for s in ios_info["speakers"]} == {"Alice": 1}


def test_import_ios_calls_and_participant_system_events(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    zp = _make_zip(
        tmp_path / "WhatsApp Chat - Weekend.zip",
        {
            "_chat.txt": (
                "[14/03/2025, 09:00:00] Weekend: \u200eMessages and calls are end-to-end encrypted. "
                "Only people in this chat can read, listen to, or share them.\n"
                "[14/03/2025, 09:00:01] Bob: \u200eBob created the group “Weekend.”\n"
                "[14/03/2025, 09:00:02] Weekend: \u200eBob added you.\n"
                "[14/03/2025, 09:01:00] Bob: \u200eBob changed this group's icon.\n"
                "[14/03/2025, 09:02:00] Alice: \u200eYou added Charlie.\n"
                "[14/03/2025, 09:05:00] Charlie: \u200eMissed video call. "
                "\u200e\u200e4 minutes • \u200eParticipants: 2\n"
                "[14/03/2025, 09:10:00] Alice: Hello everyone!\n"
            )
        },
    )
    out_dir = tmp_path / "out_ios_sys"
    res = import_single_zip(str(zp), _make_config(out_dir, me=["Alice"], force_group=True), logger)
    assert res.messages_inserted == 7
    assert res.chat_type == "group"

    conn = sqlite3.connect(out_dir / "Whatsapp Databases" / "preserved_messages.db")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT sender, media_type, text_body, service_metadata "
        "FROM preserved_messages ORDER BY timestamp_ms, msg_id"
    ).fetchall()
    conn.close()

    assert [r["media_type"] for r in rows] == [
        "service",
        "service",
        "service",
        "service",
        "service",
        "service",
        "text",
    ]
    assert all(r["sender"] == "System" for r in rows[:6])
    call_meta = json.loads(rows[5]["service_metadata"])
    assert call_meta["event_type"] == "call"
    assert call_meta["call_is_video"] is True
    assert call_meta["call_outcome"] == "missed"
    assert call_meta["call_caller"] == "Charlie"
    assert call_meta["call_detail"] == "4 minutes • Participants: 2"


def test_import_android_calls_as_service_with_metadata(tmp_path: Path) -> None:
    logger = logging.getLogger("test_export_importer")
    zp = _make_zip(
        tmp_path / "WhatsApp Chat with Bob.zip",
        {
            "WhatsApp Chat with Bob.txt": (
                "14/03/2025, 09:00 - Bob: Missed video call\n"
                "14/03/2025, 09:01 - Bob: Missed voice call\n"
                "14/03/2025, 09:02 - Alice: Sorry, calling back!\n"
            )
        },
    )
    out_dir = tmp_path / "out_android_calls"
    res = import_single_zip(str(zp), _make_config(out_dir, me=["Alice"]), logger)
    assert res.messages_inserted == 3

    conn = sqlite3.connect(out_dir / "Whatsapp Databases" / "preserved_messages.db")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT sender, media_type, text_body, service_metadata "
        "FROM preserved_messages ORDER BY timestamp_ms, msg_id"
    ).fetchall()
    conn.close()

    assert [r["media_type"] for r in rows] == ["service", "service", "text"]
    assert rows[0]["sender"] == "System"
    m0 = json.loads(rows[0]["service_metadata"])
    assert m0["event_type"] == "call"
    assert m0["call_is_video"] is True
    assert m0["call_outcome"] == "missed"
    assert m0["call_caller"] == "Bob"

    m1 = json.loads(rows[1]["service_metadata"])
    assert m1["event_type"] == "call"
    assert m1["call_is_video"] is False
    assert m1["call_outcome"] == "missed"

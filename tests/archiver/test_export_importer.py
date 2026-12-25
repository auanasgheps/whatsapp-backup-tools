"""Synthetic tests for wab_archiver.export_importer and CLI ZIP-import integration."""

from __future__ import annotations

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
    compile_extra_attached_patterns,
    normalize_extra_markers,
    strip_chat_title_prefix,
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
    dry_run: bool = False,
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
        dry_run=dry_run,
        set_file_times_fn=lambda p, ts_ms: os.utime(p, (ts_ms / 1000.0, ts_ms / 1000.0)),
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

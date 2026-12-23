"""Unit and integration tests for Tier 1 metadata timestamping (.m4v/MP4 guard, .png, .mp3)."""

import argparse
import logging
import struct
import zlib
from datetime import UTC, timedelta, timezone

from shared import metadata_writer, mp3_metadata, png_metadata
from wab_archiver import archive_db, main


def _make_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + box_type + payload


def _make_fullbox(box_type: bytes, version: int, flags: int, payload: bytes) -> bytes:
    ver_flags = (version << 24) | (flags & 0xFFFFFF)
    return _make_box(box_type, struct.pack(">I", ver_flags) + payload)


def _build_mp4(version: int, mvhd_ct: int, tkhd_ct: int, mdhd_ct: int) -> bytes:
    ftyp = _make_box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2mp41")
    if version == 0:
        mvhd_body = struct.pack(">IIII", mvhd_ct, mvhd_ct, 1000, 5000) + b"\x00" * 80
        tkhd_body = (
            struct.pack(">IIII", tkhd_ct, tkhd_ct, 1, 0) + struct.pack(">I", 5000) + b"\x00" * 60
        )
        mdhd_body = struct.pack(">IIII", mdhd_ct, mdhd_ct, 1000, 5000) + b"\x00" * 4
    else:
        mvhd_body = struct.pack(">QQII", mvhd_ct, mvhd_ct, 1000, 5000) + b"\x00" * 80
        tkhd_body = (
            struct.pack(">QQII", tkhd_ct, tkhd_ct, 1, 0) + struct.pack(">I", 5000) + b"\x00" * 60
        )
        mdhd_body = struct.pack(">QQII", mdhd_ct, mdhd_ct, 1000, 5000) + b"\x00" * 4

    moov = _make_box(
        b"moov",
        _make_fullbox(b"mvhd", version, 0, mvhd_body)
        + _make_box(
            b"trak",
            _make_fullbox(b"tkhd", version, 1, tkhd_body)
            + _make_box(b"mdia", _make_fullbox(b"mdhd", version, 0, mdhd_body)),
        ),
    )
    mdat = _make_box(b"mdat", b"dummy stream")
    return ftyp + moov + mdat


def _read_mp4_creation_times(data: bytes, version: int) -> tuple[int, int, int]:
    fmt = ">I" if version == 0 else ">Q"
    size = 4 if version == 0 else 8
    values = []
    for box_type in (b"mvhd", b"tkhd", b"mdhd"):
        idx = data.index(box_type) + 8  # skip box_type(4) + version/flags(4)
        values.append(struct.unpack(fmt, data[idx : idx + size])[0])
    return values[0], values[1], values[2]


def _make_png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _build_minimal_png(extra_chunks: bytes) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat_data = zlib.compress(b"\x00\xff\x00\x00")
    return (
        png_metadata.PNG_SIGNATURE
        + _make_png_chunk(b"IHDR", ihdr_data)
        + extra_chunks
        + _make_png_chunk(b"IDAT", idat_data)
        + _make_png_chunk(b"IEND", b"")
    )


def _parse_png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data.startswith(png_metadata.PNG_SIGNATURE)
    pos = len(png_metadata.PNG_SIGNATURE)
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        cdata = data[pos + 8 : pos + 8 + length]
        crc_actual = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])[0]
        crc_expected = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        assert crc_actual == crc_expected, f"CRC mismatch for {ctype!r}"
        chunks.append((ctype, cdata))
        pos += 12 + length
    return chunks


def _build_id3v2_tag(major: int, flags: int, frames: bytes, padding: int) -> bytes:
    body = frames + (b"\x00" * padding)
    size_bytes = mp3_metadata._encode_syncsafe(len(body))
    assert size_bytes is not None
    return b"ID3" + bytes([major, 0, flags]) + size_bytes + body


def _make_id3_frame(frame_id: bytes, text: str, major: int, encoding: bytes) -> bytes:
    if encoding == b"\x03":
        raw_text = text.encode("utf-8")
    elif encoding == b"\x01":
        raw_text = text.encode("utf-16")
    elif encoding == b"\x02":
        raw_text = text.encode("utf-16-be")
    else:
        raw_text = text.encode("latin-1")
    payload = encoding + raw_text
    if major == 4:
        size_bytes = mp3_metadata._encode_syncsafe(len(payload))
        assert size_bytes is not None
    else:
        size_bytes = struct.pack(">I", len(payload))
    return frame_id + size_bytes + b"\x00\x00" + payload


def _parse_id3_frames(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data[:3] == b"ID3"
    major = data[3]
    tag_size = mp3_metadata._decode_syncsafe(data[6:10])
    assert tag_size is not None
    tag_end = 10 + tag_size
    assert tag_end <= len(data)
    pos = 10
    frames: list[tuple[bytes, bytes]] = []
    while pos < tag_end and data[pos] != 0:
        frame_id = data[pos : pos + 4]
        size_raw = data[pos + 4 : pos + 8]
        if major == 4:
            frame_size = mp3_metadata._decode_syncsafe(size_raw)
            assert frame_size is not None
        else:
            frame_size = struct.unpack(">I", size_raw)[0]
        payload = data[pos + 10 : pos + 10 + frame_size]
        frames.append((frame_id, payload))
        pos += 10 + frame_size
    return frames


def _build_id3v1_footer(year: bytes) -> bytes:
    return (
        b"TAG"
        + b"Title".ljust(30, b"\x00")
        + b"Artist".ljust(30, b"\x00")
        + b"Album".ljust(30, b"\x00")
        + year.ljust(4, b"\x00")
        + b"\x00" * 31
    )


# ---------------------------------------------------------------------------
# MP4 no-override guard & .m4v
# ---------------------------------------------------------------------------


def test_patch_mp4_skips_existing_mvhd_creation_time(tmp_path):
    existing_qt = metadata_writer.EPOCH_1904 + 1_700_000_000
    target_ms = 1_778_416_200_000
    for version in (0, 1):
        p = tmp_path / f"existing_v{version}.mp4"
        original = _build_mp4(version, existing_qt, 0, 0)
        p.write_bytes(original)

        assert metadata_writer.patch_mp4_timestamps(str(p), target_ms) is False
        assert p.read_bytes() == original


def test_patch_mp4_skips_existing_mvhd_modification_time(tmp_path):
    existing_qt = metadata_writer.EPOCH_1904 + 1_700_000_000
    target_ms = 1_778_416_200_000
    ftyp = _make_box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2mp41")
    mvhd_body = struct.pack(">IIII", 0, existing_qt, 1000, 5000) + b"\x00" * 80
    tkhd_body = struct.pack(">IIII", 0, 0, 1, 0) + struct.pack(">I", 5000) + b"\x00" * 60
    mdhd_body = struct.pack(">IIII", 0, 0, 1000, 5000) + b"\x00" * 4
    moov = _make_box(
        b"moov",
        _make_fullbox(b"mvhd", 0, 0, mvhd_body)
        + _make_box(
            b"trak",
            _make_fullbox(b"tkhd", 0, 1, tkhd_body)
            + _make_box(b"mdia", _make_fullbox(b"mdhd", 0, 0, mdhd_body)),
        ),
    )
    original = ftyp + moov + _make_box(b"mdat", b"dummy stream")
    p = tmp_path / "mod_only.mp4"
    p.write_bytes(original)

    assert metadata_writer.patch_mp4_timestamps(str(p), target_ms) is False
    assert p.read_bytes() == original


def test_patch_mp4_preserves_nonzero_track_boxes_when_mvhd_zero(tmp_path):
    existing_tkhd = metadata_writer.EPOCH_1904 + 1_650_000_000
    existing_mdhd = metadata_writer.EPOCH_1904 + 1_660_000_000
    target_ms = 1_778_416_200_000
    expected_qt = int(target_ms / 1000.0) + metadata_writer.EPOCH_1904

    p = tmp_path / "partial.mp4"
    p.write_bytes(_build_mp4(0, 0, existing_tkhd, existing_mdhd))

    assert metadata_writer.patch_mp4_timestamps(str(p), target_ms) is True
    mvhd_ct, tkhd_ct, mdhd_ct = _read_mp4_creation_times(p.read_bytes(), 0)
    assert mvhd_ct == expected_qt
    assert tkhd_ct == existing_tkhd
    assert mdhd_ct == existing_mdhd


def test_write_media_timestamp_supports_m4v(tmp_path):
    target_ms = 1_778_416_200_000
    expected_qt = int(target_ms / 1000.0) + metadata_writer.EPOCH_1904
    p = tmp_path / "clip.m4v"
    p.write_bytes(_build_mp4(0, 0, 0, 0))

    assert ".m4v" in metadata_writer.SUPPORTED_EXTENSIONS
    assert metadata_writer.write_media_timestamp(str(p), target_ms, UTC, False) is True
    assert _read_mp4_creation_times(p.read_bytes(), 0) == (expected_qt, expected_qt, expected_qt)


def test_patch_mp4_rejects_truncated_mvhd_and_preserves_truncated_tkhd(tmp_path):
    target_ms = 1_778_416_200_000
    expected_qt = int(target_ms / 1000.0) + metadata_writer.EPOCH_1904
    ftyp = _make_box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2mp41")

    # Truncated mvhd (only 12 bytes total: 8-byte header + 4-byte version/flags, no timestamps)
    bad_mvhd = _make_fullbox(b"mvhd", 0, 0, b"")
    sentinel_box = _make_box(b"free", b"SENTINEL12345678")
    original_bad = ftyp + _make_box(b"moov", bad_mvhd + sentinel_box)
    p_bad = tmp_path / "truncated_mvhd.mp4"
    p_bad.write_bytes(original_bad)
    assert metadata_writer.patch_mp4_timestamps(str(p_bad), target_ms) is False
    assert p_bad.read_bytes() == original_bad

    # Valid zero mvhd + truncated tkhd followed by sentinel box: sentinel must stay intact
    mvhd_body = struct.pack(">IIII", 0, 0, 1000, 5000) + b"\x00" * 80
    bad_tkhd = _make_fullbox(b"tkhd", 0, 1, b"")
    trak = _make_box(b"trak", bad_tkhd + sentinel_box)
    p_tkhd = tmp_path / "truncated_tkhd.mp4"
    p_tkhd.write_bytes(ftyp + _make_box(b"moov", _make_fullbox(b"mvhd", 0, 0, mvhd_body) + trak))
    assert metadata_writer.patch_mp4_timestamps(str(p_tkhd), target_ms) is True
    patched_bytes = p_tkhd.read_bytes()
    assert b"SENTINEL12345678" in patched_bytes
    mvhd_idx = patched_bytes.index(b"mvhd") + 8
    assert struct.unpack(">I", patched_bytes[mvhd_idx : mvhd_idx + 4])[0] == expected_qt


# ---------------------------------------------------------------------------
# PNG eXIf metadata
# ---------------------------------------------------------------------------


def test_png_inject_exif_roundtrip_and_crc(tmp_path):
    target_ms = 1_778_416_200_000  # 2026-05-10 12:30:00 UTC
    tz = timezone(timedelta(hours=2))
    p = tmp_path / "photo.png"
    p.write_bytes(_build_minimal_png(b""))

    assert ".png" in metadata_writer.SUPPORTED_EXTENSIONS
    assert metadata_writer.write_media_timestamp(str(p), target_ms, tz, False) is True

    chunks = _parse_png_chunks(p.read_bytes())
    types = [c[0] for c in chunks]
    assert types[-2:] == [b"eXIf", b"IEND"]
    exif_tiff = chunks[-2][1]
    assert metadata_writer.has_valid_camera_datetime(exif_tiff) is True
    assert b"2026:05:10 14:30:00\x00" in exif_tiff
    assert b"+02:00\x00" in exif_tiff


def test_png_skips_existing_exif_time_and_xmp_date():
    tiff_payload = metadata_writer.build_exif_tiff_payload("2020:01:01 10:00:00", None)

    with_exif = _build_minimal_png(_make_png_chunk(b"eXIf", tiff_payload))
    assert png_metadata.inject_png_exif(with_exif, tiff_payload) is None

    with_time = _build_minimal_png(
        _make_png_chunk(b"tIME", struct.pack(">HBBBBB", 2020, 1, 1, 10, 0, 0))
    )
    assert png_metadata.inject_png_exif(with_time, tiff_payload) is None

    xmp_payload = (
        b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<xmp:CreateDate>2020-01-01T10:00:00</xmp:CreateDate>"
    )
    with_xmp = _build_minimal_png(_make_png_chunk(b"iTXt", xmp_payload))
    assert png_metadata.inject_png_exif(with_xmp, tiff_payload) is None

    # Compressed iTXt XMP containing CreateDate must be skipped
    comp_xmp_date = b"XML:com.adobe.xmp\x00\x01\x00\x00\x00" + zlib.compress(
        b"<xmp:CreateDate>2020-01-01T10:00:00</xmp:CreateDate>"
    )
    assert (
        png_metadata.inject_png_exif(
            _build_minimal_png(_make_png_chunk(b"iTXt", comp_xmp_date)), tiff_payload
        )
        is None
    )

    # Compressed iTXt XMP without date markers is allowed
    comp_xmp_nodate = b"XML:com.adobe.xmp\x00\x01\x00\x00\x00" + zlib.compress(
        b"<xmp:CreatorTool>Example</xmp:CreatorTool>"
    )
    assert (
        png_metadata.inject_png_exif(
            _build_minimal_png(_make_png_chunk(b"iTXt", comp_xmp_nodate)), tiff_payload
        )
        is not None
    )

    # Corrupt compressed iTXt XMP is skipped conservatively
    comp_xmp_corrupt = b"XML:com.adobe.xmp\x00\x01\x00\x00\x00not-valid-zlib"
    assert (
        png_metadata.inject_png_exif(
            _build_minimal_png(_make_png_chunk(b"iTXt", comp_xmp_corrupt)), tiff_payload
        )
        is None
    )


def test_png_rejects_malformed_or_missing_iend():
    tiff_payload = metadata_writer.build_exif_tiff_payload("2026:05:10 12:30:00", None)
    assert png_metadata.inject_png_exif(b"not a png", tiff_payload) is None
    assert (
        png_metadata.inject_png_exif(
            png_metadata.PNG_SIGNATURE + b"\x00\x00\x00\x10IHDR", tiff_payload
        )
        is None
    )
    no_iend = png_metadata.PNG_SIGNATURE + _make_png_chunk(
        b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    )
    assert png_metadata.inject_png_exif(no_iend, tiff_payload) is None

    # First chunk must be IHDR
    missing_ihdr = (
        png_metadata.PNG_SIGNATURE
        + _make_png_chunk(b"IDAT", zlib.compress(b"\x00"))
        + _make_png_chunk(b"IEND", b"")
    )
    assert png_metadata.inject_png_exif(missing_ihdr, tiff_payload) is None

    # IEND must have zero length
    nonzero_iend = (
        png_metadata.PNG_SIGNATURE
        + _make_png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + _make_png_chunk(b"IEND", b"\x00")
    )
    assert png_metadata.inject_png_exif(nonzero_iend, tiff_payload) is None


# ---------------------------------------------------------------------------
# MP3 ID3v2 timestamp metadata
# ---------------------------------------------------------------------------


def test_mp3_prepends_id3v24_on_bare_audio(tmp_path):
    target_ms = 1_778_416_200_000  # 2026-05-10 12:30:00 UTC
    bare_audio = b"\xff\xfb\x90\x64" + b"\xaa" * 64
    p = tmp_path / "voice.mp3"
    p.write_bytes(bare_audio)

    assert ".mp3" in metadata_writer.SUPPORTED_EXTENSIONS
    assert metadata_writer.write_media_timestamp(str(p), target_ms, UTC, False) is True

    updated = p.read_bytes()
    assert updated.startswith(b"ID3\x04\x00\x00")
    frames = _parse_id3_frames(updated)
    assert frames == [(b"TDRC", b"\x032026-05-10T12:30:00")]
    assert updated.endswith(bare_audio)


def test_mp3_rejects_non_mpeg_bare_files():
    for non_mp3 in (
        b"not an mp3",
        b"\x00\x00\x00\x18ftypisom",  # misnamed M4A/MP4
        b"OggS\x00\x02" + b"\x00" * 20,  # misnamed Ogg
        b"RIFF\x24\x00\x00\x00WAVE",  # misnamed WAV
        b"\xff\xe8\x90\x64",  # reserved MPEG version (01)
        b"\xff\xf8\x90\x64",  # reserved MPEG layer (00)
    ):
        assert mp3_metadata.inject_mp3_timestamp(non_mp3, "2026-05-10T12:30:00+00:00") is None


def test_mp3_appends_to_existing_id3v24_and_preserves_padding():
    audio = b"\xff\xfb\x90\x64" + b"\x11" * 32
    tit2 = _make_id3_frame(b"TIT2", "Sample", 4, b"\x03")
    raw = _build_id3v2_tag(4, 0, tit2, 16) + audio

    updated = mp3_metadata.inject_mp3_timestamp(raw, "2026-05-10T14:30:00+02:00")
    assert updated is not None
    assert updated.startswith(b"ID3\x04\x00\x00")
    frames = _parse_id3_frames(updated)
    assert frames == [(b"TIT2", b"\x03Sample"), (b"TDRC", b"\x032026-05-10T14:30:00")]
    assert updated.endswith(b"\x00" * 16 + audio)


def test_mp3_appends_tyer_tdat_time_to_id3v23():
    audio = b"\xff\xfb\x90\x64" + b"\x22" * 32
    tit2 = _make_id3_frame(b"TIT2", "Track", 3, b"\x00")
    raw = _build_id3v2_tag(3, 0, tit2, 0) + audio

    updated = mp3_metadata.inject_mp3_timestamp(raw, "2026-05-10T14:30:00+02:00")
    assert updated is not None
    assert updated.startswith(b"ID3\x03\x00\x00")
    assert b"TYER" in updated and b"2026" in updated
    assert b"TDAT" in updated and b"1005" in updated
    assert b"TIME" in updated and b"1430" in updated
    assert updated.endswith(audio)


def test_mp3_skips_existing_date_tags_and_unsupported_headers():
    audio = b"\xff\xfb\x90\x64" + b"\x33" * 32

    for frame_id, value in (
        (b"TDRC", "2021-03-04T05:06:07"),
        (b"TYER", "2021"),
        (b"TDAT", "0403"),
        (b"TIME", "1230"),
        (b"TDRL", "2021-01-01"),
        (b"TDOR", "2020"),
        (b"TDEN", "2021-03-04"),
    ):
        existing = _build_id3v2_tag(4, 0, _make_id3_frame(frame_id, value, 4, b"\x03"), 0) + audio
        assert mp3_metadata.inject_mp3_timestamp(existing, "2026-05-10T12:30:00+00:00") is None

    # Dummy zero years are stripped and replaced cleanly without duplicate frames
    tit2_v4 = _make_id3_frame(b"TIT2", "Sample", 4, b"\x03")
    for frame_id, dummy in ((b"TYER", "0000"), (b"TDRC", "0000-00-00")):
        with_dummy = (
            _build_id3v2_tag(4, 0, tit2_v4 + _make_id3_frame(frame_id, dummy, 4, b"\x03"), 8)
            + audio
        )
        updated = mp3_metadata.inject_mp3_timestamp(with_dummy, "2026-05-10T12:30:00+00:00")
        assert updated is not None
        frames = _parse_id3_frames(updated)
        assert frames == [(b"TIT2", b"\x03Sample"), (b"TDRC", b"\x032026-05-10T12:30:00")]
        assert updated.endswith(b"\x00" * 8 + audio)

    # UTF-16 with BOM: empty BOM and dummy "0000" are replaced; valid year is skipped
    utf16_empty_payload = b"\x01\xff\xfe\x00\x00"
    utf16_empty_size = mp3_metadata._encode_syncsafe(len(utf16_empty_payload))
    assert utf16_empty_size is not None
    utf16_empty_frame = b"TDRC" + utf16_empty_size + b"\x00\x00" + utf16_empty_payload
    with_utf16_empty = _build_id3v2_tag(4, 0, utf16_empty_frame, 0) + audio
    updated_utf16_empty = mp3_metadata.inject_mp3_timestamp(
        with_utf16_empty, "2026-05-10T12:30:00+00:00"
    )
    assert updated_utf16_empty is not None
    assert _parse_id3_frames(updated_utf16_empty) == [(b"TDRC", b"\x032026-05-10T12:30:00")]

    with_utf16_dummy = (
        _build_id3v2_tag(4, 0, _make_id3_frame(b"TDRC", "0000-00-00", 4, b"\x01"), 0) + audio
    )
    updated_utf16_dummy = mp3_metadata.inject_mp3_timestamp(
        with_utf16_dummy, "2026-05-10T12:30:00+00:00"
    )
    assert updated_utf16_dummy is not None
    assert _parse_id3_frames(updated_utf16_dummy) == [(b"TDRC", b"\x032026-05-10T12:30:00")]

    with_utf16_valid = (
        _build_id3v2_tag(4, 0, _make_id3_frame(b"TYER", "2021", 4, b"\x01"), 0) + audio
    )
    assert mp3_metadata.inject_mp3_timestamp(with_utf16_valid, "2026-05-10T12:30:00+00:00") is None

    # ID3v1 with valid year skipped
    with_v1 = audio + _build_id3v1_footer(b"2019")
    assert mp3_metadata.inject_mp3_timestamp(with_v1, "2026-05-10T12:30:00+00:00") is None

    # ID3v1 with empty year allowed
    with_empty_v1 = audio + _build_id3v1_footer(b"    ")
    assert mp3_metadata.inject_mp3_timestamp(with_empty_v1, "2026-05-10T12:30:00+00:00") is not None

    # Unsupported versions / flags skipped
    for major, flags in ((2, 0), (4, 0x80), (4, 0x40), (4, 0x10)):
        unsupported = _build_id3v2_tag(major, flags, b"", 0) + audio
        assert mp3_metadata.inject_mp3_timestamp(unsupported, "2026-05-10T12:30:00+00:00") is None


def test_update_metadata_tier1_backfill_and_shared_mp3_skip(tmp_path):
    output_root = tmp_path / "archive"
    output_root.mkdir()
    media_dir = output_root / "Contacts" / "Alice"
    media_dir.mkdir(parents=True)

    png_path = media_dir / "shot.png"
    m4v_path = media_dir / "clip.m4v"
    mp3_voice_path = media_dir / "note.mp3"
    mp3_shared_path = media_dir / "song.mp3"

    png_path.write_bytes(_build_minimal_png(b""))
    m4v_path.write_bytes(_build_mp4(0, 0, 0, 0))
    mp3_voice_path.write_bytes(b"\xff\xfb\x90\x64" + b"\x44" * 32)
    mp3_shared_path.write_bytes(b"\xff\xfb\x90\x64" + b"\x55" * 32)

    ts_ms = 1_778_416_200_000
    conn = archive_db.open_archive_db(str(output_root))
    cur = conn.cursor()
    entries = [
        (
            "Media/WhatsApp Images/shot.png",
            b"1",
            "Contacts/Alice/shot.png",
            png_path.stat().st_size,
        ),
        ("Media/WhatsApp Video/clip.m4v", b"2", "Contacts/Alice/clip.m4v", m4v_path.stat().st_size),
        (
            "Media/WhatsApp Voice Notes/note.mp3",
            b"3",
            "Contacts/Alice/note.mp3",
            mp3_voice_path.stat().st_size,
        ),
        (
            "Media/WhatsApp Audio/song.mp3",
            b"4",
            "Contacts/Alice/song.mp3",
            mp3_shared_path.stat().st_size,
        ),
    ]
    for orig, md5, rel, size in entries:
        archive_db.record_file_archived(cur, orig, md5, rel, size, 0, ts_ms)
        archive_db.mark_metadata_stamped(cur, rel, 2)
    archive_db.mark_opus_backfill_done(cur)
    conn.commit()
    conn.close()

    args = argparse.Namespace(output=str(output_root), timezone="UTC", force=False, dry_run=False)
    main.run_update_metadata_mode(args, logging.getLogger("test_tier1"))

    conn = archive_db.open_archive_db(str(output_root))
    try:
        rows = dict(
            conn.execute("SELECT archive_path, exif_stamped FROM archive_copies").fetchall()
        )
        assert rows["Contacts/Alice/shot.png"] == 1
        assert rows["Contacts/Alice/clip.m4v"] == 1
        assert rows["Contacts/Alice/note.mp3"] == 1
        assert rows["Contacts/Alice/song.mp3"] == 2
        assert archive_db.is_tier1_backfill_done(conn) is True
    finally:
        conn.close()

    # Shared MP3 must remain completely untouched
    assert mp3_shared_path.read_bytes() == b"\xff\xfb\x90\x64" + b"\x55" * 32


def test_update_metadata_tier1_backfill_dry_run_and_idempotency(tmp_path):
    output_root = tmp_path / "archive"
    output_root.mkdir()
    media_dir = output_root / "Contacts" / "Alice"
    media_dir.mkdir(parents=True)

    # PNG with pre-existing tIME chunk (will remain skipped = 2)
    png_path = media_dir / "existing.png"
    png_bytes = _build_minimal_png(
        _make_png_chunk(b"tIME", struct.pack(">HBBBBB", 2020, 1, 1, 10, 0, 0))
    )
    png_path.write_bytes(png_bytes)

    ts_ms = 1_778_416_200_000
    conn = archive_db.open_archive_db(str(output_root))
    cur = conn.cursor()
    archive_db.record_file_archived(
        cur,
        "Media/WhatsApp Images/existing.png",
        b"1",
        "Contacts/Alice/existing.png",
        len(png_bytes),
        0,
        ts_ms,
    )
    archive_db.mark_metadata_stamped(cur, "Contacts/Alice/existing.png", 2)
    archive_db.mark_opus_backfill_done(cur)
    conn.commit()
    conn.close()

    # Dry-run must NOT mark tier1_metadata_backfill_done
    dry_args = argparse.Namespace(
        output=str(output_root), timezone="UTC", force=False, dry_run=True
    )
    main.run_update_metadata_mode(dry_args, logging.getLogger("test_tier1_dry"))
    conn = archive_db.open_archive_db(str(output_root))
    try:
        assert archive_db.is_tier1_backfill_done(conn) is False
    finally:
        conn.close()

    # Real run marks tier1_metadata_backfill_done even when all candidates are skipped
    real_args = argparse.Namespace(
        output=str(output_root), timezone="UTC", force=False, dry_run=False
    )
    main.run_update_metadata_mode(real_args, logging.getLogger("test_tier1_real"))
    conn = archive_db.open_archive_db(str(output_root))
    try:
        assert archive_db.is_tier1_backfill_done(conn) is True
        # Second run sees zero pending files because backfill flag is now set
        assert archive_db.get_pending_metadata_copies_with_origin(conn) == []
    finally:
        conn.close()

"""Unit tests for iOS protobuf/binary parsers in wab_archiver.preservation."""

from __future__ import annotations

import base64
import json

import pytest
from tests.fixtures.protobuf_factory import build_field, encode_varint
from wab_archiver import preservation


class TestReadProtobufVarint:
    def test_single_and_multibyte_varint(self) -> None:
        raw = encode_varint(300) + encode_varint(42)
        val1, off1 = preservation._read_protobuf_varint(raw, 0)
        val2, off2 = preservation._read_protobuf_varint(raw, off1)
        assert val1 == 300
        assert val2 == 42
        assert off2 == len(raw)

    def test_varint_overflow_raises(self) -> None:
        # 11 bytes with continuation bit set triggers shift > 64
        overflow_bytes = b"\x80" * 11
        with pytest.raises(ValueError, match="Varint overflow"):
            preservation._read_protobuf_varint(overflow_bytes, 0)

    def test_truncated_varint_raises(self) -> None:
        with pytest.raises(ValueError, match="Truncated varint"):
            preservation._read_protobuf_varint(b"\x80", 0)


class TestParseIosReceiptReactions:
    def test_empty_returns_none(self) -> None:
        assert preservation._parse_ios_receipt_reactions(b"") is None
        assert preservation._parse_ios_receipt_reactions(None) is None  # ty: ignore[invalid-argument-type]

    def test_extracts_emojis_and_filters_jids_and_skips_wire_types(self) -> None:
        sub1 = (
            build_field(1, 0, 99)
            + build_field(9, 1, b"\x00" * 8)
            + build_field(10, 5, b"\x00" * 4)
            + build_field(2, 2, "👍".encode())
            + build_field(3, 2, b"15550101@s.whatsapp.net")
        )
        sub2 = build_field(3, 2, "❤️".encode()) + build_field(2, 2, b"10000001@lid")
        rx_group = (
            build_field(1, 0, 1)
            + build_field(2, 1, b"\x01" * 8)
            + build_field(3, 5, b"\x01" * 4)
            + build_field(4, 2, sub1)
            + build_field(5, 2, sub2)
        )
        blob = (
            build_field(1, 0, 123)
            + build_field(2, 1, b"\x02" * 8)
            + build_field(3, 5, b"\x02" * 4)
            + build_field(7, 2, rx_group)
        )
        assert preservation._parse_ios_receipt_reactions(blob) == "👍,❤️"

    def test_unknown_wire_types_and_truncated_blob(self) -> None:
        # Invalid wire type 3 at outer, group, and submessage levels
        bad_sub = build_field(1, 2, b"")[:-1]  # clean sub with wire type 3
        bad_sub = encode_varint((1 << 3) | 3)
        rx_group = build_field(1, 2, bad_sub) + encode_varint((2 << 3) | 3)
        blob = build_field(7, 2, rx_group) + encode_varint((9 << 3) | 3)
        assert preservation._parse_ios_receipt_reactions(blob) is None

        # Truncated varint triggers exception handler -> None
        assert preservation._parse_ios_receipt_reactions(b"\x80") is None


class TestParseIosReceiptPoll:
    def test_empty_or_missing_field8_returns_none(self) -> None:
        assert preservation._parse_ios_receipt_poll(b"") is None
        assert preservation._parse_ios_receipt_poll(None) is None  # ty: ignore[invalid-argument-type]
        no_poll = (
            build_field(1, 0, 5) + build_field(2, 1, b"\x00" * 8) + build_field(3, 5, b"\x00" * 4)
        )
        assert preservation._parse_ios_receipt_poll(no_poll) is None

    def test_poll_with_options_single_and_packed_votes(self) -> None:
        opt0 = (
            build_field(9, 0, 1)
            + build_field(10, 1, b"\x00" * 8)
            + build_field(11, 5, b"\x00" * 4)
            + build_field(1, 2, b"Option Alpha")
        )
        opt1 = build_field(1, 2, b"Option Beta")
        # Single-choice varint vote for option 0
        vote_single = (
            build_field(9, 1, b"\x00" * 8) + build_field(10, 5, b"\x00" * 4) + build_field(1, 0, 0)
        )
        # Packed varint votes for options 0 and 1, plus out-of-bounds index 99
        packed_indices = encode_varint(0) + encode_varint(1) + encode_varint(99)
        vote_packed = build_field(1, 2, packed_indices)

        poll_env = (
            build_field(1, 1, b"\x00" * 8)
            + build_field(2, 5, b"\x00" * 4)
            + build_field(4, 0, 0)  # multiple_answers = True
            + build_field(3, 2, opt0)
            + build_field(3, 2, opt1)
            + build_field(5, 2, vote_single)
            + build_field(5, 2, vote_packed)
        )
        blob = build_field(8, 2, poll_env)
        parsed_str = preservation._parse_ios_receipt_poll(blob)
        assert parsed_str is not None
        parsed = json.loads(parsed_str)
        assert parsed["selectable_options_count"] == 0
        assert parsed["multiple_answers"] is True
        assert parsed["total_votes"] == 3
        assert parsed["total_voters"] == 2
        assert parsed["options"][0]["votes"] == 2
        assert parsed["options"][1]["votes"] == 1

    def test_poll_no_options_and_invalid_wire_types(self) -> None:
        # Poll with unknown wire types and zero options -> None
        opt_bad = encode_varint((1 << 3) | 3)
        vote_bad = encode_varint((1 << 3) | 4)
        poll_env = (
            build_field(3, 2, opt_bad) + build_field(5, 2, vote_bad) + encode_varint((9 << 3) | 3)
        )
        blob = build_field(8, 2, poll_env) + encode_varint((10 << 3) | 4)
        assert preservation._parse_ios_receipt_poll(blob) is None

        # Truncated varint -> None
        assert preservation._parse_ios_receipt_poll(b"\x80") is None


class TestExtractIosLastMsgMeta:
    def test_invalid_inputs(self) -> None:
        assert preservation._extract_ios_last_msg_meta(None) == (0, {})
        assert preservation._extract_ios_last_msg_meta("not!valid!b64") == (0, {})

    def test_ephemeral_and_pin_and_unpin(self) -> None:
        pin_details = build_field(1, 0, 86400) + build_field(2, 0, 1) + build_field(3, 2, b"x")
        pin_entry = (
            build_field(1, 0, 1)
            + build_field(2, 2, b"15550101@s.whatsapp.net_STANZA1_1")
            + build_field(4, 2, pin_details)
        )
        # Second pin entry that unpins STANZA2 (state = 0)
        unpin_details = build_field(1, 0, 0) + build_field(2, 0, 0)
        pin_entry_2 = build_field(2, 2, b"15550101@s.whatsapp.net_STANZA2_1") + build_field(
            4, 2, unpin_details
        )
        unpin_entry_2 = build_field(2, 2, b"15550101@s.whatsapp.net_STANZA2_2") + build_field(
            4, 2, build_field(1, 0, 3600) + build_field(2, 0, 1)
        )
        raw = (
            build_field(2, 0, 604800)
            + build_field(3, 1, b"\x00" * 8)
            + build_field(4, 5, b"\x00" * 4)
            + build_field(31, 2, pin_entry)
            + build_field(34, 2, unpin_entry_2)
            + build_field(34, 2, pin_entry_2)
        )
        b64 = base64.b64encode(raw).decode("ascii")
        ephem, pins = preservation._extract_ios_last_msg_meta(b64)
        assert ephem == 604800
        assert pins == {"STANZA1": 86400}

    def test_truncated_and_unknown_wire_types_break_cleanly(self) -> None:
        # Unknown wire type 3 breaks loop safely
        raw = build_field(2, 0, 3600) + encode_varint((9 << 3) | 3)
        ephem, pins = preservation._extract_ios_last_msg_meta(base64.b64encode(raw).decode("ascii"))
        assert ephem == 3600
        assert pins == {}

        # Truncated length in outer message
        trunc = encode_varint((31 << 3) | 2) + encode_varint(999) + b"\x01\x02"
        assert preservation._extract_ios_last_msg_meta(base64.b64encode(trunc).decode("ascii")) == (
            0,
            {},
        )

        # Truncated varint inside pin chunk
        bad_pin = build_field(31, 2, b"\x80")
        assert preservation._extract_ios_last_msg_meta(
            base64.b64encode(bad_pin).decode("ascii")
        ) == (0, {})


class TestExtractIosQuotedThumb:
    def test_invalid_inputs_and_missing_tag19(self) -> None:
        assert preservation._extract_ios_quoted_thumb(None) is None
        assert preservation._extract_ios_quoted_thumb(b"") is None
        no_19 = (
            build_field(1, 0, 1) + build_field(2, 1, b"\x00" * 8) + build_field(3, 5, b"\x00" * 4)
        )
        assert preservation._extract_ios_quoted_thumb(no_19) is None

    def test_extracts_valid_jpeg_from_tag19(self) -> None:
        jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\xff\xd9"
        payload = build_field(1, 0, 7) + build_field(19, 2, b"hdr" + jpeg + b"trl")
        assert preservation._extract_ios_quoted_thumb(payload) == jpeg

    def test_incomplete_jpeg_or_truncated_blob_returns_none(self) -> None:
        no_eoi = build_field(19, 2, b"\xff\xd8\xff\xe0abc")
        assert preservation._extract_ios_quoted_thumb(no_eoi) is None
        no_soi = build_field(19, 2, b"not_a_jpeg")
        assert preservation._extract_ios_quoted_thumb(no_soi) is None
        trunc = encode_varint((19 << 3) | 2) + encode_varint(500) + b"\x01"
        assert preservation._extract_ios_quoted_thumb(trunc) is None
        bad_wire = encode_varint((19 << 3) | 3)
        assert preservation._extract_ios_quoted_thumb(bad_wire) is None

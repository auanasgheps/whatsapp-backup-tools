from datetime import datetime

import pytest
from wab_import.parser import NoMessagesFound, parse_chat

pytestmark = pytest.mark.importer


@pytest.mark.parametrize(
    "line, when",
    [
        ("13/05/2023, 10:00 - Anna: hi", datetime(2023, 5, 13, 10, 0)),
        ("13/05/2023, 10:00: Anna: hi", datetime(2023, 5, 13, 10, 0)),
        ("[13/05/2023, 10:00:01] Anna: hi", datetime(2023, 5, 13, 10, 0, 1)),
    ],
)
def test_header_forms(line, when):
    (m,) = parse_chat(line).messages
    assert (m.sender, m.text, m.sent_at) == ("Anna", "hi", when)


def test_phone_number_sender():
    (m,) = parse_chat("13.05.23, 09:07 - +39 333 1234567: ciao").messages
    assert m.sender == "+39 333 1234567"


def test_multiline_message():
    chat = "13/05/2023, 10:00 - Anna: one\ntwo\n\nthree\n13/05/2023, 10:01 - Bob: x\n"
    a, b = parse_chat(chat).messages
    assert a.text == "one\ntwo\n\nthree"
    assert b.text == "x"


def test_system_line_has_no_sender():
    chat = "13/05/2023, 10:00 - Messages and calls are end-to-end encrypted."
    (m,) = parse_chat(chat).messages
    assert m.sender is None
    assert m.text == "Messages and calls are end-to-end encrypted."


def test_text_containing_colons():
    (m,) = parse_chat("13/05/2023, 10:00 - Anna: see: this: that").messages
    assert (m.sender, m.text) == ("Anna", "see: this: that")


def test_mid_line_date_is_not_a_header():
    chat = "13/05/2023, 10:00 - Anna: meet 14/05/2023, 11:00 - ok"
    assert len(parse_chat(chat).messages) == 1


def test_crlf_bom_and_invisible_chars():
    clean = "5/13/23, 10:05 PM - Bob: x\n5/13/23, 10:06 PM - Anna: y\nz\n"
    dirty = (
        "\ufeff\u200e5/13/23, 10:05\u202fPM - Bob: x\r\n"
        "\u200e5/13/23, 10:06\u202fPM - Anna: y\r\nz\r\n"
    )

    def key(c):
        return [(m.sent_at, m.sender, m.text) for m in parse_chat(c).messages]

    assert key(dirty) == key(clean)
    assert len(key(clean)) == 2


def test_us_format_with_pm():
    (m,) = parse_chat("5/13/23, 10:05 PM - Bob: x").messages
    assert m.sent_at == datetime(2023, 5, 13, 22, 5)


def test_ampm_dotted_variants():
    (m,) = parse_chat("5/13/23, 10:05 p. m. - Bob: x").messages
    assert m.sent_at == datetime(2023, 5, 13, 22, 5)


def test_raw_header_stored():
    (m,) = parse_chat("[13/05/2023, 10:00:01] Anna: hi").messages
    assert m.raw_header == "[13/05/2023, 10:00:01]"


def test_attachment_message():
    (m,) = parse_chat("13/05/2023, 10:00 - Anna: IMG-1.jpg (file attached)").messages
    assert m.attachment.filename == "IMG-1.jpg"
    assert m.text == ""


def test_forced_order():
    chat = "01/02/2023, 10:00 - Anna: hi"
    assert parse_chat(chat, forced_order="mdy").messages[0].sent_at.month == 1


@pytest.mark.parametrize("text", ["hello\nworld", ""])
def test_no_headers_raises(text):
    with pytest.raises(NoMessagesFound):
        parse_chat(text)


def test_extra_attached_end_to_end():
    chat = "13/05/2023, 10:00 - Ana: IMG.jpg (archivo adjunto)"
    (m,) = parse_chat(chat, extra_attached=["{name} (archivo adjunto)"]).messages
    assert m.attachment.filename == "IMG.jpg"
    assert m.text == ""


# --- I1: date+time without ", " and " - "/": " is not a header outside brackets ---


def test_continuation_line_with_date_is_not_a_header():
    from wab_import.dates import AmbiguousDateOrder

    chat = "01/02/23, 10:00 - Anna: hi\n02/02/23, 10:00 - Dora: remember:\n12/01/23 10:00 dentist\n"
    # Both readings stay chronological once the fake header is gone: refused, never mdy.
    with pytest.raises(AmbiguousDateOrder):
        parse_chat(chat)
    a, j = parse_chat(chat, forced_order="dmy").messages
    assert (j.sender, j.text) == ("Dora", "remember:\n12/01/23 10:00 dentist")
    assert j.sent_at == datetime(2023, 2, 2, 10, 0)


@pytest.mark.parametrize(
    "line",
    ["16/03/2023 18:00 at the station", "16/03/2023, 18:00 at the station"],
)
def test_prose_with_date_is_continuation(line):
    (m,) = parse_chat(f"13/05/2023, 10:00 - Anna: see you\n{line}").messages
    assert m.text == f"see you\n{line}"


def test_bracket_form_without_comma():
    (m,) = parse_chat("[13/05/2023 10:00:01] Anna: hi").messages
    assert (m.sender, m.text, m.sent_at) == ("Anna", "hi", datetime(2023, 5, 13, 10, 0, 1))


# --- I2: attachment captions and iOS prefixed documents ---


def test_android_attachment_with_caption():
    chat = "13/05/2023, 10:00 - Anna: IMG-20230101-WA0001.jpg (file attached)\nlook at this"
    (m,) = parse_chat(chat).messages
    assert m.attachment.filename == "IMG-20230101-WA0001.jpg"
    assert m.text == "look at this"


def test_media_omitted_with_caption():
    (m,) = parse_chat("13/05/2023, 10:00 - Anna: <Media omitted>\nnice one").messages
    assert m.attachment.status == "omitted"
    assert m.text == "nice one"


def test_ios_prefixed_document():
    chat = "[13/05/2023, 10:00:01] Anna: Report.pdf • 3 pages \u200e<attached: 00000010-Report.pdf>"
    (m,) = parse_chat(chat).messages
    assert m.sender == "Anna"
    assert m.attachment.filename == "00000010-Report.pdf"
    assert m.text == ""


def test_prose_mentioning_file_attached_is_text():
    (m,) = parse_chat("13/05/2023, 10:00 - Anna: the (file attached) one was wrong").messages
    assert m.attachment is None
    assert m.text == "the (file attached) one was wrong"


# --- I3: iOS system lines carry a sender and an LRM-prefixed body ---


def test_ios_group_created_is_system():
    chat = '[13/05/2023, 10:00:01] Family: \u200eAnna created group "Family"'
    (m,) = parse_chat(chat).messages
    assert (m.sender, m.is_system) == ("Family", True)
    assert m.text == 'Anna created group "Family"'
    assert m.attachment is None


def test_ios_encryption_notice_is_system():
    chat = (
        "\u200e[13/05/2023, 10:00:01] Anna: \u200eMessages and calls are end-to-end encrypted.\n"
        "[13/05/2023, 10:01:00] Anna: hi"
    )
    sysmsg, msg = parse_chat(chat).messages
    assert (sysmsg.sender, sysmsg.text) == ("Anna", "Messages and calls are end-to-end encrypted.")
    assert sysmsg.is_system is True
    assert (msg.sender, msg.text, msg.is_system) == ("Anna", "hi", False)


@pytest.mark.parametrize(
    "body, filename, status",
    [
        ("\u200e<attached: 00000003-PHOTO.jpg>", "00000003-PHOTO.jpg", "ok"),
        ("\u200e<Media omitted>", None, "omitted"),
        ("\u200eimage omitted", None, "omitted"),
    ],
)
def test_ios_lrm_attachment_keeps_sender(body, filename, status):
    (m,) = parse_chat(f"\u200e[13/05/2023, 10:00:01] Anna: {body}").messages
    assert m.sender == "Anna"
    assert (m.attachment.filename, m.attachment.status) == (filename, status)


def test_ios_system_line_keeps_sender():
    (m,) = parse_chat("[13/05/2023, 10:00:01] Anna: \u200eAnna changed the subject").messages
    assert m.sender == "Anna"
    assert m.is_system is True


def test_ios_location_share_is_system_with_sender():
    chat = "[13/05/2023, 10:00:01] Anna: \u200eLocation: https://maps.google.com/?q=1,2"
    (m,) = parse_chat(chat).messages
    assert m.sender == "Anna"
    assert m.is_system is True


def test_ios_attachment_with_lrm_still_attachment():
    (m,) = parse_chat("[13/05/2023, 10:00:01] Anna: \u200e<attached: 1-A.jpg>").messages
    assert m.is_system is False
    assert m.attachment.filename == "1-A.jpg"


def test_header_without_sender_is_system():
    (m,) = parse_chat("13/05/2023, 10:00 - Messages are end-to-end encrypted.").messages
    assert (m.sender, m.is_system) == (None, True)


def test_prose_ending_in_document_omitted_stays_text():
    (m,) = parse_chat("13/05/2023, 10:00 - Anna: I said that document omitted").messages
    assert m.attachment is None
    assert m.text == "I said that document omitted"

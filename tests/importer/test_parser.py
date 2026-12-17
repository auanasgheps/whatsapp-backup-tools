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

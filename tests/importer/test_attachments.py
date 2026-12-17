import pytest
from wab_import.attachments import AttachmentRef, classify_body, kind_for

pytestmark = pytest.mark.importer


@pytest.mark.parametrize(
    "body, expected",
    [
        ("IMG-1.jpg (file attached)", AttachmentRef("IMG-1.jpg", "ok")),
        ("<attached: IMG-1.jpg>", AttachmentRef("IMG-1.jpg", "ok")),
        ("IMG-2.jpg <angehängt>", AttachmentRef("IMG-2.jpg", "ok")),
        ("<Anhang: IMG-2.jpg>", AttachmentRef("IMG-2.jpg", "ok")),
        ("<Media omitted>", AttachmentRef(None, "omitted")),
        ("<Medien ausgeschlossen>", AttachmentRef(None, "omitted")),
        ("<Medien weggelassen>", AttachmentRef(None, "omitted")),
        ("Bild weggelassen", AttachmentRef(None, "omitted")),
        ("Video weggelassen", AttachmentRef(None, "omitted")),
        ("Audio weggelassen", AttachmentRef(None, "omitted")),
        ("Sticker weggelassen", AttachmentRef(None, "omitted")),
        ("GIF weggelassen", AttachmentRef(None, "omitted")),
        ("Dokument weggelassen", AttachmentRef(None, "omitted")),
        ("Contact card omitted", AttachmentRef(None, "omitted")),
        ("Report.pdf • 3 pages document omitted", AttachmentRef(None, "omitted")),
        ("immagine omessa", None),
        ("hello there", None),
    ],
)
def test_classify_body(body, expected):
    assert classify_body(body) == expected


def test_extra_markers():
    assert classify_body("immagine omessa", ["immagine omessa"]) == AttachmentRef(None, "omitted")


@pytest.mark.parametrize(
    "name, kind",
    [
        ("a.jpg", "image"),
        ("a.PNG", "image"),
        ("a.webp", "sticker"),
        ("a.mp4", "video"),
        ("a.opus", "audio"),
        ("a.m4a", "audio"),
        ("a.pdf", "document"),
        ("a.xyz", "other"),
        ("noext", "other"),
        (None, "other"),
    ],
)
def test_kind_for(name, kind):
    assert kind_for(name) == kind


@pytest.mark.parametrize(
    "template, body",
    [
        ("{name} (archivo adjunto)", "IMG.jpg (archivo adjunto)"),
        ("<adjunto: {name}>", "<ADJUNTO: IMG.jpg>"),
    ],
)
def test_extra_attached_templates(template, body):
    assert classify_body(body, extra_attached=[template]) == AttachmentRef("IMG.jpg", "ok")


def test_extra_markers_case_insensitive():
    assert classify_body("IMMAGINE OMESSA", ["immagine omessa"]) == AttachmentRef(None, "omitted")


def test_template_without_placeholder_raises():
    with pytest.raises(ValueError):
        classify_body("x", extra_attached=["(archivo adjunto)"])


@pytest.mark.parametrize(
    "body, expected",
    [
        ("IMG-1.jpg (file attached)\nlook at this", AttachmentRef("IMG-1.jpg", "ok")),
        ("<Media omitted>\ncaption", AttachmentRef(None, "omitted")),
        (
            "Report.pdf • 3 pages <attached: 00000010-Report.pdf>",
            AttachmentRef("00000010-Report.pdf", "ok"),
        ),
        ("the (file attached) one was wrong", None),
        ("we attached it <attached somewhere", None),
    ],
)
def test_classify_uses_first_line(body, expected):
    assert classify_body(body) == expected


@pytest.mark.parametrize("template", ["{name}", "  {name}  "])
def test_name_only_template_rejected(template):
    with pytest.raises(ValueError):
        classify_body("hello there", extra_attached=[template])


@pytest.mark.parametrize(
    "body", ["I said that document omitted", "Please read the document omitted"]
)
def test_prose_ending_in_document_omitted_is_not_attachment(body):
    assert classify_body(body) is None

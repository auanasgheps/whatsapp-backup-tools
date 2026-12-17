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

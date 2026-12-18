import zipfile

import pytest
from wab_import.zipio import (
    ChatFileNotFound,
    UnsafeZipError,
    disk_safe_name,
    extract_member,
    find_chat_member,
    read_chat_text,
)

pytestmark = pytest.mark.importer


def test_finds_underscore_chat(make_zip):
    z = make_zip({"_chat.txt": "x", "other.txt": "y", "IMG-1.jpg": b"1"})
    with zipfile.ZipFile(z) as zf:
        assert find_chat_member(zf) == "_chat.txt"


def test_finds_android_named_txt(make_zip):
    z = make_zip({"WhatsApp Chat with Anna.txt": "x", "IMG-1.jpg": b"1", "sub/a.txt": "n"})
    with zipfile.ZipFile(z) as zf:
        assert find_chat_member(zf) == "WhatsApp Chat with Anna.txt"


@pytest.mark.parametrize("files", [{"a.jpg": b"1"}, {"a.txt": "1", "b.txt": "2"}])
def test_zero_or_many_txt_raises(make_zip, files):
    with zipfile.ZipFile(make_zip(files)) as zf, pytest.raises(ChatFileNotFound):
        find_chat_member(zf)


@pytest.mark.parametrize(
    "bad",
    ["../evil.txt", "/abs.txt", "a/../../b", "..\\evil.txt", "C:\\x", "a\x00b", "\\abs"],
)
def test_rejects_traversal_member(make_zip, tmp_path, bad):
    z = make_zip({"ok.txt": "x"})
    dest = tmp_path / "out"
    with zipfile.ZipFile(z) as zf, pytest.raises(UnsafeZipError):
        extract_member(zf, bad, dest)
    assert not (tmp_path / "evil.txt").exists()


def test_extract_stays_inside_dest(make_zip, tmp_path):
    z = make_zip({"media/IMG-1.jpg": b"data"})
    dest = tmp_path / "out"
    with zipfile.ZipFile(z) as zf:
        out = extract_member(zf, "media/IMG-1.jpg", dest)
    assert out.read_bytes() == b"data"
    assert out.resolve().is_relative_to(dest.resolve())


def test_reads_bom_utf8(make_zip):
    z = make_zip({"_chat.txt": b"\xef\xbb\xbfhello \xc3\xa8"})
    with zipfile.ZipFile(z) as zf:
        assert read_chat_text(zf, "_chat.txt") == "hello è"


@pytest.mark.parametrize(
    "name, safe",
    [
        ("IMG-1.jpg", "IMG-1.jpg"),
        ('a:b?c*d"e<f>g|h.jpg', "a_b_c_d_e_f_g_h.jpg"),
        ("tab\there.jpg", "tab_here.jpg"),
        ("CON", "_CON"),
        ("con.txt", "_con.txt"),
        ("Nul.tar.gz", "_Nul.tar.gz"),
        ("COM1.jpg", "_COM1.jpg"),
        ("lpt9", "_lpt9"),
        ("COM10.jpg", "COM10.jpg"),
        ("console.jpg", "console.jpg"),
        ("name. . ", "name"),
        ("...", "_"),
    ],
)
def test_disk_safe_name(name, safe):
    assert disk_safe_name(name) == safe

"""Safe access to untrusted WhatsApp export zips."""

import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath

_WIN_ILLEGAL = re.compile(r'[\x00-\x1f:?*"<>|\\/]')
_WIN_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)


def disk_safe_name(name: str) -> str:
    """Return a basename that can be created on Windows as well as POSIX."""
    safe = _WIN_ILLEGAL.sub("_", name).rstrip(". ")
    if _WIN_RESERVED.match(safe.split(".", 1)[0]):
        safe = "_" + safe
    return safe or "_"


class UnsafeZipError(ValueError):
    """A zip member path would escape the destination directory."""


class ChatFileNotFound(ValueError):
    """The zip has no (or no unambiguous) chat text file at its root."""


def find_chat_member(zf: zipfile.ZipFile) -> str:
    names = [n for n in zf.namelist() if "/" not in n and not n.endswith("/")]
    if "_chat.txt" in names:
        return "_chat.txt"
    txts = [n for n in names if n.lower().endswith(".txt")]
    if len(txts) == 1:
        return txts[0]
    raise ChatFileNotFound(
        "no _chat.txt and no single root-level .txt found"
        if not txts
        else f"several root-level .txt files, cannot pick the chat: {sorted(txts)}"
    )


def read_chat_text(zf: zipfile.ZipFile, member: str) -> str:
    return zf.read(member).decode("utf-8-sig")


def safe_member_path(member: str) -> PurePosixPath:
    if "\x00" in member:
        raise UnsafeZipError("NUL byte in member name")
    norm = member.replace("\\", "/")
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        raise UnsafeZipError(f"absolute path in zip: {member!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise UnsafeZipError(f"unsafe path in zip: {member!r}")
    return PurePosixPath(*parts)


def extract_member(zf: zipfile.ZipFile, member: str, dest_dir: Path) -> Path:
    rel = safe_member_path(member)
    root = Path(dest_dir).resolve()
    target = (root / Path(*rel.parts)).resolve()
    if not target.is_relative_to(root) or target == root:
        raise UnsafeZipError(f"path escapes destination: {member!r}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(member) as src, open(target, "wb") as out:
        shutil.copyfileobj(src, out)
    return target

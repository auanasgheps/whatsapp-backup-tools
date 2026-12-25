"""Safe ZIP discovery and reading utilities for WhatsApp chat exports."""

from __future__ import annotations

import os
import posixpath
import zipfile
from dataclasses import dataclass

from shared.db import sanitize_filename

_SKIP_PREFIXES = ("__MACOSX/",)


@dataclass(frozen=True)
class ZipChatBundle:
    """In-memory representation of a WhatsApp export ZIP's transcript and media index."""

    zip_path: str
    txt_name: str
    txt_text: str
    members: dict[str, zipfile.ZipInfo]


def _is_unsafe_member_path(name: str) -> bool:
    """Return True if a ZIP member path attempts traversal or uses absolute paths."""
    if not name or "\x00" in name:
        return True
    norm = name.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return True
    collapsed = posixpath.normpath(norm)
    if collapsed == ".." or collapsed.startswith("../") or "/../" in f"/{collapsed}/":
        return True
    return False


def _is_ignored_member(name: str) -> bool:
    """Return True for directory entries and macOS metadata sidecars."""
    norm = name.replace("\\", "/")
    if norm.endswith("/"):
        return True
    if any(norm.startswith(prefix) for prefix in _SKIP_PREFIXES):
        return True
    base = posixpath.basename(norm)
    if not base or base.startswith("._") or base == ".DS_Store":
        return True
    return False


def discover_zip_paths(raw_paths: list[str]) -> list[str]:
    """Expand file and directory paths into a deterministic sorted list of ZIP files.

    Raises:
        FileNotFoundError: If any input path does not exist.
        ValueError: If a directory contains no .zip files or a file is not a .zip archive.
    """
    if not raw_paths:
        raise ValueError("No ZIP paths provided.")

    found: list[str] = []
    seen: set[str] = set()

    for raw in raw_paths:
        abs_path = os.path.abspath(raw)
        if not os.path.exists(abs_path):
            raise FileNotFoundError(f"Export path does not exist: {raw}")

        if os.path.isdir(abs_path):
            dir_zips = sorted(
                os.path.join(abs_path, entry)
                for entry in os.listdir(abs_path)
                if entry.lower().endswith(".zip") and os.path.isfile(os.path.join(abs_path, entry))
            )
            if not dir_zips:
                raise ValueError(f"Directory contains no .zip files: {raw}")
            for zp in dir_zips:
                norm_key = os.path.normcase(zp)
                if norm_key not in seen:
                    seen.add(norm_key)
                    found.append(zp)
        elif os.path.isfile(abs_path):
            if not abs_path.lower().endswith(".zip"):
                raise ValueError(f"Expected a .zip file or directory, got: {raw}")
            norm_key = os.path.normcase(abs_path)
            if norm_key not in seen:
                seen.add(norm_key)
                found.append(abs_path)
        else:
            raise ValueError(f"Unsupported path type: {raw}")

    return found


def safe_member_basename(member_name: str) -> str:
    """Return a sanitized filename basename after rejecting unsafe ZIP paths."""
    if _is_unsafe_member_path(member_name):
        raise ValueError(f"Unsafe ZIP member path rejected: {member_name!r}")
    raw_base = posixpath.basename(member_name.replace("\\", "/"))
    safe = sanitize_filename(raw_base)
    if not safe or safe in (".", ".."):
        raise ValueError(f"ZIP member has invalid filename after sanitization: {member_name!r}")
    return safe


def read_zip_bundle(zf: zipfile.ZipFile, zip_path: str) -> ZipChatBundle:
    """Locate and decode the chat transcript and index safe media members in a ZIP.

    Prefers '_chat.txt' at the root (iOS convention); otherwise expects a single
    root-level '.txt' transcript (Android convention).
    """
    members: dict[str, zipfile.ZipInfo] = {}
    root_txts: list[zipfile.ZipInfo] = []
    chat_txt_info: zipfile.ZipInfo | None = None

    for info in zf.infolist():
        if _is_ignored_member(info.filename):
            continue
        if _is_unsafe_member_path(info.filename):
            raise ValueError(f"Unsafe ZIP member path rejected in {zip_path}: {info.filename!r}")
        norm = info.filename.replace("\\", "/")
        base = posixpath.basename(norm)
        is_root = "/" not in norm

        if is_root and base.lower() == "_chat.txt":
            chat_txt_info = info
        elif is_root and base.lower().endswith(".txt"):
            root_txts.append(info)
        else:
            # Map by exact basename (first wins if nested duplicates exist)
            members.setdefault(base, info)

    if chat_txt_info is not None:
        chosen = chat_txt_info
    elif len(root_txts) == 1:
        chosen = root_txts[0]
    elif len(root_txts) == 0:
        raise ValueError(f"No chat transcript (.txt) found at root of ZIP: {zip_path}")
    else:
        names = ", ".join(sorted(i.filename for i in root_txts))
        raise ValueError(
            f"Multiple root-level .txt files found in {zip_path} ({names}); cannot choose transcript."
        )

    raw_bytes = zf.read(chosen)
    try:
        txt_text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(
            f"Chat transcript '{chosen.filename}' in {zip_path} is not valid UTF-8: {e}"
        ) from e

    return ZipChatBundle(
        zip_path=zip_path,
        txt_name=chosen.filename,
        txt_text=txt_text,
        members=members,
    )


def read_member_bytes(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Safely read bytes for a validated ZIP member."""
    if _is_unsafe_member_path(info.filename):
        raise ValueError(f"Unsafe ZIP member path rejected: {info.filename!r}")
    if info.is_dir():
        raise ValueError(f"Cannot extract directory ZIP member: {info.filename!r}")
    return zf.read(info)

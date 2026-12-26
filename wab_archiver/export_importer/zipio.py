"""Safe ZIP discovery and reading utilities for WhatsApp chat exports."""

from __future__ import annotations

import os
import posixpath
import zipfile
from dataclasses import dataclass

from shared.db import sanitize_filename

from .attachments import normalize_export_text, strip_chat_title_prefix
from .parser import has_transcript_headers

_SKIP_PREFIXES = ("__MACOSX/",)
_MAX_TRANSCRIPT_BYTES = 256 * 1024 * 1024  # 256 MiB safety cap against ZIP bombs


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
    safe = sanitize_filename(raw_base).rstrip(". ")
    if not safe or safe in (".", ".."):
        raise ValueError(f"ZIP member has invalid filename after sanitization: {member_name!r}")
    return safe


def _choose_android_transcript(
    zf: zipfile.ZipFile,
    zip_path: str,
    root_txts: list[zipfile.ZipInfo],
) -> zipfile.ZipInfo:
    """Disambiguate the Android chat transcript when root-level .txt attachments exist."""
    zip_stem = (
        normalize_export_text(os.path.splitext(os.path.basename(zip_path))[0]).strip().casefold()
    )

    name_matches: list[zipfile.ZipInfo] = []
    for info in root_txts:
        base = posixpath.basename(info.filename.replace("\\", "/"))
        stem = os.path.splitext(base)[0]
        norm_stem = normalize_export_text(stem).strip()
        if norm_stem.casefold() == zip_stem or (
            strip_chat_title_prefix(stem).casefold() != norm_stem.casefold()
        ):
            name_matches.append(info)

    if len(name_matches) == 1:
        return name_matches[0]

    candidates = name_matches if name_matches else root_txts
    header_matches: list[zipfile.ZipInfo] = []
    for info in candidates:
        try:
            with zf.open(info, "r") as fh:
                sample = fh.read(65536).decode("utf-8-sig", errors="replace")
        except (OSError, zipfile.BadZipFile):
            continue
        if has_transcript_headers(sample):
            header_matches.append(info)

    if len(header_matches) == 1:
        return header_matches[0]

    names = ", ".join(sorted(i.filename for i in root_txts))
    raise ValueError(
        f"Multiple root-level .txt files found in {zip_path} ({names}); cannot choose transcript."
    )


def read_zip_bundle(zf: zipfile.ZipFile, zip_path: str) -> ZipChatBundle:
    """Locate and decode the chat transcript and index safe media members in a ZIP.

    Prefers '_chat.txt' at the root (iOS convention); otherwise selects the root-level
    '.txt' transcript (Android convention) and preserves any other root '.txt' files
    as media attachments.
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
        chosen = _choose_android_transcript(zf, zip_path, root_txts)

    for info in root_txts:
        if info is not chosen:
            base = posixpath.basename(info.filename.replace("\\", "/"))
            members.setdefault(base, info)

    if chosen.file_size > _MAX_TRANSCRIPT_BYTES:
        raise ValueError(
            f"Chat transcript '{chosen.filename}' in {zip_path} exceeds maximum supported "
            f"uncompressed size ({_MAX_TRANSCRIPT_BYTES // (1024 * 1024)} MiB)."
        )
    with zf.open(chosen, "r") as fh:
        raw_bytes = fh.read(_MAX_TRANSCRIPT_BYTES + 1)
    if len(raw_bytes) > _MAX_TRANSCRIPT_BYTES:
        raise ValueError(
            f"Chat transcript '{chosen.filename}' in {zip_path} exceeds maximum supported "
            f"uncompressed size ({_MAX_TRANSCRIPT_BYTES // (1024 * 1024)} MiB)."
        )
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


def open_member_stream(zf: zipfile.ZipFile, info: zipfile.ZipInfo):
    """Safely open a streaming binary reader for a validated ZIP member."""
    if _is_unsafe_member_path(info.filename):
        raise ValueError(f"Unsafe ZIP member path rejected: {info.filename!r}")
    if info.is_dir():
        raise ValueError(f"Cannot extract directory ZIP member: {info.filename!r}")
    return zf.open(info, "r")


def read_member_bytes(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Safely read bytes for a validated ZIP member."""
    with open_member_stream(zf, info) as fh:
        return fh.read()

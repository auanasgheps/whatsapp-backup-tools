"""WhatsApp iOS E2E iCloud backup reader and staging module.

Format derivation, standalone decryption, pbze framing, and encrypted tar
archive extraction are adapted from WhatsApp-Chat-Exporter PR #252
(revision bb579c3120b22537cb0fa7d7b4e9e7437de67909):

    MIT License
    Copyright (c) 2021-2026 Knugi (PR author: Naveen Nathan <naveen@lastninja.net>)

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import plistlib
import posixpath
import shutil
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_BACKUP_PLIST_E_MAP: dict[str, str] = {
    "Me": "Media.tar",
    "Me1": "Media_1.tar",
    "GI": "GIFs.tar",
    "Do": "Document.tar",
    "Ch": "ChatStorage.sqlite.enc",
    "St": "Stickers.tar",
    "SM": "SMB.tar",
}

_ZERO_SALT_32 = b"\x00" * 32
_TAR_BLOCK_SIZE = 512
_TRAILER_VERSION_V1 = 1
_STANDALONE_KEY_TYPE_REGULAR = 0x01
_STANDALONE_KEY_TYPE_E2E = 0x03
_STANDALONE_COMPRESSED_FLAG = 0x80
_PBZE_MAGIC = b"pbze"
_INVENTORY_FILENAME = "collection_inventory.json"
_HASH_CHUNK_SIZE = 1024 * 1024


class E2EBackupError(RuntimeError):
    """Actionable failure during iOS E2E backup validation, decryption, or staging."""


@dataclass(frozen=True)
class E2EStagingResult:
    """Paths and metadata produced by staging an iOS E2E backup."""

    staging_dir: Path
    db_dir: Path
    media_root: Path
    chat_storage_path: Path
    auxiliary_dbs: dict[str, Path]
    backup_plist: dict


def detect_e2e_source(wa_root: str | Path) -> str:
    """Return 'e2e', 'placeholder', or 'none' for a candidate wa_root directory."""
    root = Path(wa_root)
    if not root.is_dir():
        return "none"
    if (root / "ChatStorage.sqlite.enc").is_file():
        return "e2e"
    if (root / ".ChatStorage.sqlite.enc.icloud").is_file():
        return "placeholder"
    for entry in root.iterdir():
        if entry.is_file() and entry.name.endswith(".icloud") and not entry.name.startswith("._"):
            return "placeholder"
    return "none"


def load_e2e_key(key_input: str | Path) -> bytes:
    """Parse and validate a 64-character hex E2E backup key (string or key file)."""
    if isinstance(key_input, Path):
        if not key_input.is_file():
            raise E2EBackupError(f"E2E key file not found: {key_input}")
        raw_text = key_input.read_text(encoding="utf-8").strip()
        source_label = str(key_input)
    else:
        raw_text = key_input.strip()
        candidate_path = Path(raw_text)
        is_hex_64 = len(raw_text) == 64 and all(c in "0123456789abcdefABCDEF" for c in raw_text)
        if not is_hex_64 and candidate_path.is_file():
            raw_text = candidate_path.read_text(encoding="utf-8").strip()
            source_label = str(candidate_path)
        else:
            source_label = "--e2e-key"

    if len(raw_text) != 64:
        raise E2EBackupError(
            f"Invalid E2E key ({source_label}): expected 64 hexadecimal characters, got {len(raw_text)}."
        )
    try:
        key_bytes = bytes.fromhex(raw_text)
    except ValueError as exc:
        raise E2EBackupError(
            f"Invalid E2E key ({source_label}): non-hexadecimal characters."
        ) from exc
    if len(key_bytes) != 32:
        raise E2EBackupError(f"Invalid E2E key ({source_label}): expected 32 bytes.")
    return key_bytes


def wa_hkdf(input_key: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    """Derive key material using WhatsApp's zero-indexed HMAC-SHA256 HKDF."""
    prk = hmac.new(salt, input_key, hashlib.sha256).digest()
    output = bytearray()
    prev = b""
    counter = 0
    while len(output) < length:
        prev = hmac.new(prk, prev + info + bytes([counter]), hashlib.sha256).digest()
        output.extend(prev)
        counter += 1
    return bytes(output[:length])


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_collection_inventory(wa_root: Path, logger: logging.Logger) -> None:
    """Verify files against ``collection_inventory.json`` when present."""
    inv_path = wa_root / _INVENTORY_FILENAME
    if not inv_path.is_file():
        return
    try:
        inventory = json.loads(inv_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise E2EBackupError(f"Failed to parse {inv_path}: {exc}") from exc

    files = inventory.get("files")
    if not isinstance(files, list):
        raise E2EBackupError(f"Malformed {inv_path}: 'files' must be a list.")

    for entry in files:
        name = entry.get("name")
        expected_size = entry.get("size")
        expected_sha256 = entry.get("sha256")
        if (
            not isinstance(name, str)
            or not isinstance(expected_size, int)
            or not isinstance(expected_sha256, str)
        ):
            raise E2EBackupError(f"Malformed file entry in {inv_path}: {entry!r}")
        rel_path = _validate_safe_rel_path(name, _INVENTORY_FILENAME)
        target = wa_root / rel_path
        if not target.is_file():
            raise E2EBackupError(
                f"Collected E2E backup is incomplete: missing '{name}' listed in {_INVENTORY_FILENAME}."
            )
        actual_size = target.stat().st_size
        if actual_size != expected_size:
            raise E2EBackupError(
                f"Transfer size mismatch for '{name}': expected {expected_size} bytes, got {actual_size}."
            )
        actual_sha256 = _sha256_file(target)
        if actual_sha256 != expected_sha256:
            raise E2EBackupError(
                f"Transfer SHA-256 mismatch for '{name}' against {_INVENTORY_FILENAME}; "
                "re-copy the backup folder from the Mac collector."
            )
    logger.info("Verified %d collected files against %s.", len(files), _INVENTORY_FILENAME)


def validate_backup_plist(wa_root: Path, logger: logging.Logger) -> dict:
    """Parse and validate ``Backup.plist`` metadata and understood payload sizes."""
    plist_path = wa_root / "Backup.plist"
    if not plist_path.is_file():
        raise E2EBackupError(f"Missing Backup.plist in E2E backup folder: {wa_root}")
    try:
        metadata = plistlib.loads(plist_path.read_bytes())
    except Exception as exc:
        raise E2EBackupError(f"Failed to parse {plist_path}: {exc}") from exc

    version = metadata.get("Version")
    if version != 7:
        logger.warning(
            "Unexpected Backup.plist Version=%r (expected 7); attempting to continue.", version
        )

    sizes_dict = metadata.get("E")
    if not isinstance(sizes_dict, dict):
        raise E2EBackupError(f"Missing or invalid 'E' dictionary in {plist_path}.")

    for key, filename in _BACKUP_PLIST_E_MAP.items():
        if key not in sizes_dict:
            continue
        expected_size = sizes_dict[key]
        payload_path = wa_root / filename
        if not payload_path.is_file():
            raise E2EBackupError(
                f"Backup.plist references '{filename}' (E.{key}={expected_size}), but file is missing."
            )
        actual_size = payload_path.stat().st_size
        if actual_size != expected_size:
            raise E2EBackupError(
                f"Payload size mismatch for '{filename}': Backup.plist E.{key} expects {expected_size} bytes, "
                f"found {actual_size} bytes."
            )

    unknown_keys = sorted(set(sizes_dict) - set(_BACKUP_PLIST_E_MAP))
    if unknown_keys:
        logger.info("Unrecognized Backup.plist.E keys present: %s", ", ".join(unknown_keys))

    reported_s = metadata.get("S")
    if isinstance(reported_s, int):
        payload_sum = sum(
            p.stat().st_size
            for p in wa_root.iterdir()
            if p.is_file()
            and not p.name.startswith("._")
            and (p.name.endswith(".enc") or p.name.endswith(".tar"))
        )
        if reported_s != payload_sum:
            logger.debug(
                "Backup.plist.S (%d) differs from encrypted payload sum (%d) by %+d bytes (known format behavior).",
                reported_s,
                payload_sum,
                reported_s - payload_sum,
            )

    return metadata


def decompress_pbze(data: bytes, source_name: str) -> bytes:
    """Decompress a WhatsApp ``pbze``-framed LZFSE stream."""
    if len(data) < 12 or data[:4] != _PBZE_MAGIC:
        raise E2EBackupError(f"Invalid pbze header in '{source_name}'.")
    import lzfse

    chunk_size = struct.unpack(">Q", data[4:12])[0]
    if chunk_size <= 0:
        raise E2EBackupError(f"Invalid pbze chunk size ({chunk_size}) in '{source_name}'.")

    pos = 12
    out = bytearray()
    while pos < len(data):
        if pos + 16 > len(data):
            raise E2EBackupError(f"Truncated pbze block header in '{source_name}'.")
        raw_len, stored_len = struct.unpack(">QQ", data[pos : pos + 16])
        pos += 16
        if pos + stored_len > len(data):
            raise E2EBackupError(f"Truncated pbze block payload in '{source_name}'.")
        block = data[pos : pos + stored_len]
        pos += stored_len
        if stored_len == raw_len:
            out.extend(block)
        else:
            decompressed = lzfse.decompress(block)  # ty: ignore[missing-attribute]
            if len(decompressed) != raw_len:
                raise E2EBackupError(
                    f"pbze decompressed block length mismatch in '{source_name}': "
                    f"expected {raw_len}, got {len(decompressed)}."
                )
            out.extend(decompressed)

    if pos != len(data):
        raise E2EBackupError(f"Trailing bytes in pbze stream for '{source_name}'.")
    return bytes(out)


def decrypt_standalone_file(
    src_path: Path,
    dest_path: Path,
    file_key: bytes,
    auth_key: bytes,
) -> dict[str, int]:
    """Authenticate, decrypt, and optionally pbze-decompress a standalone ``.enc`` file."""
    data = src_path.read_bytes()
    if len(data) < 18 + 16 + 32:
        raise E2EBackupError(f"Truncated standalone encrypted file: {src_path.name}")

    flags = data[0]
    identity = data[1]
    key_type = flags & 0x7F
    if key_type == _STANDALONE_KEY_TYPE_REGULAR:
        raise E2EBackupError(
            f"Regular (non-E2E) WhatsApp iCloud backup detected in '{src_path.name}' "
            f"(key type {key_type:#x}, flags={flags:#x}). Its encryption key is held by "
            "WhatsApp's servers rather than derived from a 64-digit E2E key, so it cannot be "
            "decrypted offline. Enable End-to-End Encrypted Backup in WhatsApp "
            "(Settings > Chats > Chat Backup > End-to-end Encrypted Backup) and create a new "
            "backup, or use a local Finder/iTunes backup with --ios-backup."
        )
    if key_type != _STANDALONE_KEY_TYPE_E2E:
        raise E2EBackupError(
            f"Unsupported key type {key_type:#x} (flags={flags:#x}) in '{src_path.name}'; "
            "expected explicit E2E key type 0x03."
        )

    iv = data[2:18]
    ciphertext = data[18:-32]
    tag = data[-32:]
    if len(ciphertext) == 0 or len(ciphertext) % 16 != 0:
        raise E2EBackupError(f"Invalid AES-CBC ciphertext length in '{src_path.name}'.")

    expected_tag = hmac.new(auth_key, data[:-32], hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise E2EBackupError(
            f"HMAC authentication failed for '{src_path.name}'. Verify the E2E key and file integrity."
        )

    cipher = Cipher(algorithms.AES(file_key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    try:
        plaintext = unpadder.update(padded) + unpadder.finalize()
    except ValueError as exc:
        raise E2EBackupError(f"Invalid PKCS#7 padding in '{src_path.name}'.") from exc

    if flags & _STANDALONE_COMPRESSED_FLAG:
        final_bytes = decompress_pbze(plaintext, src_path.name)
    else:
        final_bytes = plaintext

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(final_bytes)
    return {
        "flags": flags,
        "identity": identity,
        "enc_size": len(data),
        "pt_size": len(plaintext),
        "raw_size": len(final_bytes),
    }


def _validate_safe_rel_path(raw_path: str, archive_name: str) -> Path:
    """Validate an archive-relative path against traversal, absolute paths, and Windows hazards."""
    if not raw_path or "\x00" in raw_path:
        raise E2EBackupError(f"Invalid empty or NUL-containing path in '{archive_name}'.")
    if "\\" in raw_path:
        raise E2EBackupError(f"Unsafe backslash in path '{raw_path}' in '{archive_name}'.")
    stripped = raw_path.lstrip("/")
    if not stripped:
        raise E2EBackupError(f"Unsafe root-only path '{raw_path}' in '{archive_name}'.")
    normalized = posixpath.normpath(stripped)
    parts = normalized.split("/")
    if normalized in ("", ".") or any(part in ("", ".", "..") for part in parts):
        raise E2EBackupError(f"Path traversal attempt '{raw_path}' in '{archive_name}'.")
    if any(":" in part for part in parts):
        raise E2EBackupError(f"Unsafe colon in path '{raw_path}' in '{archive_name}'.")
    return Path(*parts)


def _verify_sqlite_quick_check(db_path: Path) -> None:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    finally:
        conn.close()
    if not row or row[0] != "ok":
        raise E2EBackupError(f"SQLite integrity check failed for '{db_path.name}': {row}")


def extract_tar_archive(
    tar_path: Path,
    staging_media_root: Path,
    tar_root_key: bytes,
    pending_links: list[tuple[str, str]],
    seen_paths: set[str],
) -> int:
    """Authenticate and extract one encrypted ``.tar`` archive into ``staging_media_root``."""
    headers = bytearray()
    extracted_count = 0

    with tar_path.open("rb") as handle:
        offset = 0
        found_zero_block = False
        while True:
            hdr = handle.read(_TAR_BLOCK_SIZE)
            if not hdr:
                break
            if len(hdr) < _TAR_BLOCK_SIZE:
                raise E2EBackupError(f"Missing end-of-archive zero blocks in '{tar_path.name}'.")
            if hdr == b"\x00" * _TAR_BLOCK_SIZE:
                found_zero_block = True
                break
            headers.extend(hdr)

            try:
                chk_field = int(hdr[148:156].rstrip(b"\x00 "), 8)
                size = int(hdr[124:136].rstrip(b"\x00 "), 8)
            except ValueError as exc:
                raise E2EBackupError(
                    f"Malformed tar header in '{tar_path.name}' at offset {offset}."
                ) from exc

            if size < 0:
                raise E2EBackupError(
                    f"Invalid negative tar entry size ({size}) in '{tar_path.name}' at offset {offset}."
                )

            calc_chk = sum(hdr[:148]) + (8 * 32) + sum(hdr[156:])
            if chk_field != calc_chk:
                raise E2EBackupError(
                    f"Tar header checksum mismatch in '{tar_path.name}' at offset {offset}."
                )

            typeflag = hdr[156:157]
            if typeflag != b"W":
                raise E2EBackupError(
                    f"Unsupported tar entry type {typeflag!r} in '{tar_path.name}' at offset {offset}."
                )

            name = hdr[:100].split(b"\x00", 1)[0].decode("ascii", errors="strict")
            offset += _TAR_BLOCK_SIZE
            padded_size = ((size + _TAR_BLOCK_SIZE - 1) // _TAR_BLOCK_SIZE) * _TAR_BLOCK_SIZE
            padded_payload = handle.read(padded_size)
            if len(padded_payload) != padded_size:
                raise E2EBackupError(
                    f"Truncated tar entry payload in '{tar_path.name}' for '{name}'."
                )

            payload = padded_payload[:size]
            offset += padded_size

            try:
                salt = base64.b64decode(name, altchars=b"-_", validate=True)
            except Exception as exc:
                raise E2EBackupError(
                    f"Invalid base64url salt '{name}' in '{tar_path.name}'."
                ) from exc

            derived = wa_hkdf(tar_root_key, salt, b"\x00", 80)
            aes_key, mac_key, iv = derived[:32], derived[32:64], derived[64:80]

            if len(payload) < 16 + 32:
                raise E2EBackupError(f"Truncated encrypted entry '{name}' in '{tar_path.name}'.")
            ciphertext = payload[:-32]
            tag = payload[-32:]
            if len(ciphertext) % 16 != 0:
                raise E2EBackupError(
                    f"Invalid ciphertext block length in '{tar_path.name}' entry '{name}'."
                )

            expected_tag = hmac.new(mac_key, iv + ciphertext, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected_tag):
                raise E2EBackupError(
                    f"Entry HMAC authentication failed in '{tar_path.name}' for '{name}'."
                )

            cipher = Cipher(algorithms.AES(aes_key), modes.CBC(iv))
            decryptor = cipher.decryptor()
            padded_pt = decryptor.update(ciphertext) + decryptor.finalize()
            unpadder = padding.PKCS7(128).unpadder()
            try:
                pt = unpadder.update(padded_pt) + unpadder.finalize()
            except ValueError as exc:
                raise E2EBackupError(
                    f"Invalid PKCS#7 padding in '{tar_path.name}' entry '{name}'."
                ) from exc

            if len(pt) < 11:
                raise E2EBackupError(
                    f"Truncated entry record header in '{tar_path.name}' entry '{name}'."
                )
            version = pt[0]
            link_flag = pt[1]
            if version != 1:
                raise E2EBackupError(
                    f"Unsupported entry record version {version} in '{tar_path.name}'."
                )
            if link_flag not in (0, 1):
                raise E2EBackupError(f"Unsupported link flag {link_flag} in '{tar_path.name}'.")

            path_len = pt[10]
            if 11 + path_len > len(pt):
                raise E2EBackupError(f"Truncated entry path in '{tar_path.name}' entry '{name}'.")
            rel_path_str = pt[11 : 11 + path_len].decode("utf-8")
            rel_path = _validate_safe_rel_path(rel_path_str, tar_path.name)
            canonical_key = rel_path.as_posix()
            if canonical_key in seen_paths:
                raise E2EBackupError(
                    f"Duplicate archive path '{canonical_key}' in '{tar_path.name}'."
                )
            seen_paths.add(canonical_key)

            rest = pt[11 + path_len :]
            if link_flag == 0:
                if len(rest) < 8:
                    raise E2EBackupError(
                        f"Missing content length for '{canonical_key}' in '{tar_path.name}'."
                    )
                content_len = struct.unpack(">Q", rest[:8])[0]
                content = rest[8:]
                if len(content) != content_len:
                    raise E2EBackupError(
                        f"Content length mismatch for '{canonical_key}' in '{tar_path.name}': "
                        f"declared {content_len}, got {len(content)}."
                    )
                dest_file = staging_media_root / rel_path
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                dest_file.write_bytes(content)
                extracted_count += 1
            else:
                target_str = rest.decode("utf-8")
                _validate_safe_rel_path(target_str, tar_path.name)
                pending_links.append((canonical_key, target_str))

        if not found_zero_block or handle.read(_TAR_BLOCK_SIZE) != b"\x00" * _TAR_BLOCK_SIZE:
            raise E2EBackupError(f"Missing end-of-archive zero blocks in '{tar_path.name}'.")
        trailer = handle.read(34)

    if len(trailer) != 33 or trailer[0] != _TRAILER_VERSION_V1:
        raise E2EBackupError(
            f"Unsupported or malformed archive trailer in '{tar_path.name}' (len={len(trailer)})."
        )
    expected_trailer = hmac.new(tar_root_key, bytes(headers), hashlib.sha256).digest()
    if not hmac.compare_digest(trailer[1:], expected_trailer):
        raise E2EBackupError(f"Archive trailer HMAC authentication failed in '{tar_path.name}'.")

    return extracted_count


def resolve_tar_links(
    staging_media_root: Path,
    pending_links: list[tuple[str, str]],
) -> None:
    """Resolve cross-archive link records after all tar archives have been extracted."""
    remaining = list(pending_links)
    while remaining:
        next_remaining: list[tuple[str, str]] = []
        progressed = False
        for link_rel, target_rel in remaining:
            link_path = staging_media_root / _validate_safe_rel_path(link_rel, "links")
            target_path = staging_media_root / _validate_safe_rel_path(target_rel, "links")
            if not target_path.is_file():
                next_remaining.append((link_rel, target_rel))
                continue
            link_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path, link_path)
            progressed = True
        if not progressed:
            link_rel, target_rel = next_remaining[0]
            raise E2EBackupError(
                f"Unresolved tar link '{link_rel}' -> '{target_rel}': target missing."
            )
        remaining = next_remaining


def stage_e2e_backup(
    wa_root: Path,
    key_input: str | Path,
    staging_dir: Path,
    logger: logging.Logger,
) -> E2EStagingResult:
    """Validate, decrypt, and stage an iOS E2E backup into ``staging_dir``."""
    source_state = detect_e2e_source(wa_root)
    if source_state == "placeholder":
        raise E2EBackupError(
            f"'{wa_root}' contains iCloud placeholder (.icloud) files that have not been downloaded.\n"
            "  Run `wab-helper icloud-backup` (or standalone `python3 wab-helper.pyz icloud-backup`) on your Mac first to materialize and collect the backup."
        )
    if source_state != "e2e":
        raise E2EBackupError(
            f"'{wa_root}' does not appear to be an iOS E2E backup (missing ChatStorage.sqlite.enc)."
        )

    verify_collection_inventory(wa_root, logger)
    backup_plist = validate_backup_plist(wa_root, logger)
    backup_key = load_e2e_key(key_input)

    file_key = wa_hkdf(backup_key, _ZERO_SALT_32, b"file", 32)
    auth_key = wa_hkdf(backup_key, _ZERO_SALT_32, b"file-verify", 32)
    tar_root_key = wa_hkdf(backup_key, _ZERO_SALT_32, b"tar", 32)

    db_dir = staging_dir / "databases"
    media_root = staging_dir / "Message"
    db_dir.mkdir(parents=True, exist_ok=True)
    media_root.mkdir(parents=True, exist_ok=True)

    auxiliary_dbs: dict[str, Path] = {}
    chat_storage_path: Path | None = None

    enc_files = sorted(
        p
        for p in wa_root.iterdir()
        if p.is_file() and not p.name.startswith("._") and p.name.endswith(".enc")
    )
    logger.info("Decrypting %d E2E standalone files...", len(enc_files))
    for enc_path in enc_files:
        plain_name = enc_path.name[:-4]
        dest_path = db_dir / plain_name
        decrypt_standalone_file(enc_path, dest_path, file_key, auth_key)
        if plain_name == "ChatStorage.sqlite":
            chat_storage_path = dest_path
            _verify_sqlite_quick_check(dest_path)
        elif plain_name.endswith(".sqlite"):
            _verify_sqlite_quick_check(dest_path)
            auxiliary_dbs[plain_name] = dest_path

    if chat_storage_path is None or not chat_storage_path.is_file():
        raise E2EBackupError("Decryption completed without producing ChatStorage.sqlite.")

    tar_files = sorted(
        p
        for p in wa_root.iterdir()
        if p.is_file() and not p.name.startswith("._") and p.name.endswith(".tar")
    )
    pending_links: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    total_entries = 0
    logger.info("Extracting %d encrypted E2E media archives...", len(tar_files))
    for tar_path in tar_files:
        total_entries += extract_tar_archive(
            tar_path, media_root, tar_root_key, pending_links, seen_paths
        )
    resolve_tar_links(media_root, pending_links)
    logger.info(
        "Staged %d media files and resolved %d cross-archive links.",
        total_entries,
        len(pending_links),
    )

    return E2EStagingResult(
        staging_dir=staging_dir,
        db_dir=db_dir,
        media_root=media_root,
        chat_storage_path=chat_storage_path,
        auxiliary_dbs=auxiliary_dbs,
        backup_plist=backup_plist,
    )

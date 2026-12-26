"""Crypt14/15 increment decryption, ZIP unpacking, active-generation filtering, and sequence checks."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import zipfile
import zlib


def resolve_e2e_key(e2e_key: object, logger: logging.Logger) -> object:
    """Resolve an e2e key input (str, file path, or KeyFactory object) into a Key object."""
    if not isinstance(e2e_key, str):
        return e2e_key

    try:
        from wa_crypt_tools.lib.key.keyfactory import KeyFactory
    except ImportError:
        logger.error("wa-crypt-tools is required to decrypt incremental backups.")
        raise

    key_obj = KeyFactory.new(e2e_key)  # ty: ignore[invalid-argument-type]
    if key_obj is None and os.path.isfile(e2e_key):
        try:
            with open(e2e_key, encoding="utf-8") as f:
                hex_candidate = f.read().strip()
            if len(hex_candidate) == 64:
                key_obj = KeyFactory.new(hex_candidate)  # ty: ignore[invalid-argument-type]
        except OSError:
            pass

    if key_obj is None:
        raise ValueError(
            f"Could not load decryption key from: {e2e_key}\n"
            "  Make sure --e2e-key points to a valid WhatsApp key file or 64-character hex key."
        )
    return key_obj


def decrypt_increment_archive(
    encrypted_path: str, e2e_key: object, dest_zip_path: str, logger: logging.Logger
) -> str:
    """Decrypt a msgstore-increment-*.db.crypt15 file into a standard ZIP archive."""
    try:
        from wa_crypt_tools.lib.db.dbfactory import DatabaseFactory
    except ImportError:
        logger.error("wa-crypt-tools is required to decrypt incremental backups.")
        raise

    key_obj = resolve_e2e_key(e2e_key, logger)
    if key_obj is None:
        raise ValueError(
            f"Cannot decrypt increment '{encrypted_path}': no encryption key provided."
        )

    with open(encrypted_path, "rb") as f:
        db_file = DatabaseFactory.from_file(f)
        if db_file is None:
            raise ValueError(
                f"Failed to parse encrypted database header from increment '{encrypted_path}'."
            )
        encrypted_payload = f.read()

    decrypted = db_file.decrypt(key_obj, encrypted_payload)
    try:
        payload = zlib.decompressobj().decompress(decrypted)
    except zlib.error:
        payload = decrypted

    if not payload.startswith(b"PK\x03\x04"):
        raise ValueError(
            f"Decrypted payload for '{encrypted_path}' is not a valid ZIP archive (magic bytes mismatch). "
            "This usually means the encryption key or backup format (.crypt14 vs .crypt15) does not match "
            "this increment, or the file was still being written during backup."
        )

    os.makedirs(os.path.dirname(os.path.abspath(dest_zip_path)), exist_ok=True)
    with open(dest_zip_path, "wb") as out:
        out.write(payload)
    return dest_zip_path


def _collect_declared_header_files(header: dict) -> list[str]:
    """Collect all relative filenames declared in an increment header.json."""
    declared: list[str] = []
    seq = header.get("sequences")
    if isinstance(seq, str) and seq:
        declared.append(seq)
    msgs = header.get("messages")
    if isinstance(msgs, str) and msgs:
        declared.append(msgs)
    elif isinstance(msgs, list):
        declared.extend(m for m in msgs if isinstance(m, str) and m)
    elif isinstance(msgs, dict):
        for key in ("file", "messages_file"):
            val = msgs.get(key)
            if isinstance(val, str) and val:
                declared.append(val)
        for key in ("files", "message_files"):
            val = msgs.get(key)
            if isinstance(val, list):
                declared.extend(m for m in val if isinstance(m, str) and m)

    raw_dmf = header.get("deleted_message_ids_files")
    if not raw_dmf and isinstance(header.get("deleted_messages"), dict):
        raw_dmf = header["deleted_messages"].get("deleted_message_ids_files")
    if isinstance(raw_dmf, list):
        declared.extend(f for f in raw_dmf if isinstance(f, str) and f)

    entities = header.get("entities")
    if isinstance(entities, dict):
        for ent_val in entities.values():
            if isinstance(ent_val, dict):
                for list_key in ("modified_files", "deleted_files", "files"):
                    flist = ent_val.get(list_key)
                    if isinstance(flist, list):
                        declared.extend(f for f in flist if isinstance(f, str) and f)
            elif isinstance(ent_val, list):
                declared.extend(f for f in ent_val if isinstance(f, str) and f)
    elif isinstance(entities, list):
        for ent_val in entities:
            if isinstance(ent_val, str) and ent_val:
                declared.append(ent_val)
            elif isinstance(ent_val, dict):
                for list_key in ("modified_files", "deleted_files", "files"):
                    flist = ent_val.get(list_key)
                    if isinstance(flist, list):
                        declared.extend(f for f in flist if isinstance(f, str) and f)

    return list(dict.fromkeys(declared))


def _safe_extract_zip(zip_path: str, dest_dir: str, logger: logging.Logger) -> None:
    """Extract an increment ZIP with zip-slip protection and vendor-aligned trailing-entry tolerance."""
    dest_real = os.path.realpath(dest_dir)
    failed_members: list[tuple[str, str]] = []

    with zipfile.ZipFile(zip_path, "r") as z:
        for info in z.infolist():
            member_name = info.filename
            target_path = os.path.realpath(os.path.join(dest_real, member_name))
            try:
                common = os.path.commonpath([dest_real, target_path])
            except ValueError as exc:
                raise ValueError(
                    f"Unsafe ZIP entry path '{member_name}' escapes destination '{dest_dir}'."
                ) from exc
            if common != dest_real:
                raise ValueError(
                    f"Unsafe ZIP entry path '{member_name}' escapes destination '{dest_dir}'."
                )

            if info.is_dir():
                os.makedirs(target_path, exist_ok=True)
                continue

            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            try:
                with z.open(info, "r") as src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
                with contextlib.suppress(OSError):
                    if os.path.exists(target_path):
                        os.remove(target_path)
                failed_members.append((member_name, str(exc)))
                logger.warning(
                    "Corrupt ZIP entry '%s' in '%s': %s",
                    member_name,
                    os.path.basename(zip_path),
                    exc,
                )

    if not failed_members:
        return

    header_path = os.path.join(dest_real, "header.json")
    if not os.path.isfile(header_path):
        raise ValueError(
            f"Increment ZIP '{zip_path}' had corrupt entry/entries ({[m for m, _ in failed_members]}) "
            "and header.json could not be extracted."
        )
    try:
        with open(header_path, encoding="utf-8") as hf:
            header = json.load(hf)
    except Exception as exc:
        raise ValueError(
            f"Increment ZIP '{zip_path}' had corrupt entry/entries and header.json is unreadable: {exc}"
        ) from exc

    if not isinstance(header, dict):
        raise ValueError(f"Increment ZIP '{zip_path}' has invalid header.json structure.")

    declared_files = _collect_declared_header_files(header)
    missing_declared = [
        fn for fn in declared_files if not os.path.isfile(os.path.join(dest_real, fn))
    ]
    if missing_declared:
        raise ValueError(
            f"Increment ZIP '{zip_path}' had corrupt entry/entries ({[m for m, _ in failed_members]}) "
            f"and is missing header.json-declared file(s): {missing_declared}"
        )

    logger.warning(
        "Tolerated %d invalid ZIP entry/entries in '%s' (%s): header.json and all %d declared file(s) extracted cleanly.",
        len(failed_members),
        os.path.basename(zip_path),
        [m for m, _ in failed_members],
        len(declared_files),
    )


def unpack_increment_archive(
    encrypted_path: str, e2e_key: object, dest_dir: str, logger: logging.Logger
) -> str:
    """Decrypt and unpack an increment package into dest_dir."""
    os.makedirs(dest_dir, exist_ok=True)

    # Check if the file is already a ZIP archive (e.g. unencrypted mock or test fixture)
    if zipfile.is_zipfile(encrypted_path):
        _safe_extract_zip(encrypted_path, dest_dir, logger)
        return dest_dir

    temp_zip = os.path.join(dest_dir, "_temp_increment.zip")
    try:
        decrypt_increment_archive(encrypted_path, e2e_key, temp_zip, logger)
        _safe_extract_zip(temp_zip, dest_dir, logger)
    finally:
        if os.path.exists(temp_zip):
            with contextlib.suppress(OSError):
                os.remove(temp_zip)
    return dest_dir


# ---------------------------------------------------------------------------
# Incremental Database Replay
# ---------------------------------------------------------------------------


_INCREMENT_REGEX = re.compile(r"msgstore-increment-(\d+)(?:-([\d\.\-]+))?")


def filter_active_increments(paths: list[str], base_filename: str | None) -> list[str]:
    """Filter and sort increment paths belonging to the active backup generation.

    When base_filename is provided, enforces strict matching on both encryption
    format (.crypt14 vs .crypt15) and generation tag: an undated base only owns
    undated increments, and a dated base only owns increments with that exact tag.
    When base_filename is None, selects the undated generation if present or the
    latest dated generation when multiple generations exist.
    """
    pattern = re.compile(
        r"msgstore-increment-(\d+)(?:-([a-zA-Z0-9_\-\.]+?))?(?:\.db)?\.(crypt\d+)$"
    )
    fallback_pattern = re.compile(r"msgstore-increment-(\d+)")

    base_crypt: str | None = None
    target_tag: str | None = None
    if base_filename:
        base_entry = os.path.basename(base_filename.replace("\\", "/"))
        base_crypt_match = re.search(r"\.(crypt\d+)$", base_entry)
        if base_crypt_match:
            base_crypt = base_crypt_match.group(1)

        base_match = re.search(
            r"msgstore-(?!increment-)([a-zA-Z0-9_\-\.]+?)(?:\.db)?(?:\.crypt\d+)?$", base_entry
        )
        if base_match:
            target_tag = base_match.group(1)
        elif re.fullmatch(r"msgstore(?:\.db)?(?:\.crypt\d+)?", base_entry):
            target_tag = ""

    candidates: list[tuple[int, int, str, str]] = []
    for path in paths:
        entry = os.path.basename(path.replace("\\", "/"))
        if entry.endswith(".old") or entry.endswith(".tmp") or entry.endswith(".incoming"):
            continue
        m = pattern.search(entry)
        if m:
            inc_crypt = m.group(3)
            if base_crypt is not None and inc_crypt != base_crypt:
                continue
            crypt_ver = int(inc_crypt[5:])
            candidates.append((int(m.group(1)), crypt_ver, m.group(2) or "", path))
        else:
            m_fb = fallback_pattern.search(entry)
            if m_fb and base_crypt is None:
                candidates.append((int(m_fb.group(1)), 0, "", path))

    if not candidates:
        return []

    seen_ids: set[int] = set()
    has_duplicate_ids = False
    for inc_id, _, _, _ in candidates:
        if inc_id in seen_ids:
            has_duplicate_ids = True
            break
        seen_ids.add(inc_id)

    by_tag: dict[str, list[tuple[int, int, str]]] = {}
    for inc_id, crypt_ver, tag, path in candidates:
        by_tag.setdefault(tag, []).append((inc_id, crypt_ver, path))

    if target_tag is not None:
        selected = by_tag.get(target_tag, [])
    elif "" in by_tag and len(by_tag) > 1:
        # Active undated cycle ('') supersedes historical dated cycles
        selected = by_tag[""]
    elif has_duplicate_ids:
        # Multiple generations detected without a matched base tag.
        # In WhatsApp's lifecycle, undated files ('') represent the active live generation
        # and supersede historical rotated dates.
        # If no undated files exist, select the latest dated generation tag.
        if "" in by_tag:
            latest_tag = ""
        else:
            tagged_keys = [k for k in by_tag.keys() if k]
            latest_tag = max(tagged_keys) if tagged_keys else ""
        selected = by_tag[latest_tag]
    else:
        selected = [(inc_id, crypt_ver, path) for inc_id, crypt_ver, _, path in candidates]

    if not selected:
        return []

    # Deduplicate by inc_id, preferring higher crypt version deterministically
    seen: dict[int, tuple[int, str]] = {}
    for inc_id, crypt_ver, path in selected:
        prev = seen.get(inc_id)
        if prev is None or crypt_ver > prev[0]:
            seen[inc_id] = (crypt_ver, path)
    return [seen[inc_id][1] for inc_id in sorted(seen.keys())]


def validate_increment_sequence(
    increment_paths: list[str],
    logger: logging.Logger,
) -> list[str]:
    """Validate that increment files form a contiguous sequence starting from index 1.

    If increment-1 is missing, raises ValueError because delta folding requires the initial increment.
    If a gap occurs at index k+1, returns only the verified contiguous prefix [1..k],
    and logs an error explaining the gap and the skipped increments.
    """
    if not increment_paths:
        return []

    pattern = re.compile(r"msgstore-increment-(\d+)")
    parsed: list[tuple[int, str]] = []
    for path in increment_paths:
        entry = os.path.basename(path.replace("\\", "/"))
        m = pattern.search(entry)
        if m:
            parsed.append((int(m.group(1)), path))

    if not parsed:
        return increment_paths

    by_id: dict[int, str] = {}
    for inc_id, path in sorted(parsed, key=lambda x: x[0]):
        if inc_id not in by_id:
            by_id[inc_id] = path

    sorted_ids = sorted(by_id.keys())
    if sorted_ids[0] != 1:
        found_names = [os.path.basename(by_id[i]) for i in sorted_ids]
        raise ValueError(
            "Incremental backup sequence is broken: missing starting increment 'msgstore-increment-1'. "
            f"Found increment(s) {found_names}, which cannot be applied to the base database without the initial increment."
        )

    valid_ids: list[int] = []
    for expected_id in range(1, len(sorted_ids) + 1):
        if expected_id in by_id:
            valid_ids.append(expected_id)
        else:
            break

    if len(valid_ids) < len(sorted_ids):
        skipped_ids = [i for i in sorted_ids if i not in valid_ids]
        missing_gap = valid_ids[-1] + 1
        logger.error(
            f"Incremental backup sequence is broken: missing increment {missing_gap}. "
            f"Only merging verified contiguous increment(s) {[os.path.basename(by_id[i]) for i in valid_ids]}. "
            f"Subsequent increment(s) {[os.path.basename(by_id[i]) for i in skipped_ids]} cannot be applied and have been skipped."
        )
        return [by_id[inc_id] for inc_id in valid_ids]

    return [by_id[inc_id] for inc_id in sorted_ids]


def find_increment_files(search_dir: str, base_filename: str | None = None) -> list[str]:
    """Search a directory for files matching 'msgstore-increment-(\\d+)',

    excluding temporary swap artifacts, sorted by sequential integer index.
    If multiple backup generations exist (duplicate increment IDs across tags),
    selects the generation that matches base_filename or the latest active generation.
    """
    if not os.path.isdir(search_dir):
        return []

    entries = [os.path.join(search_dir, e) for e in os.listdir(search_dir)]
    if base_filename is None:
        for candidate in ("msgstore.db.crypt15", "msgstore.db.crypt14", "msgstore.db"):
            candidate_path = os.path.join(search_dir, candidate)
            if os.path.isfile(candidate_path):
                base_filename = candidate_path
                break
    return filter_active_increments(entries, base_filename)

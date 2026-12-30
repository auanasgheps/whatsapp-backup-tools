import contextlib
import os
import re
import sqlite3
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

# Namespace prefix stored in .wa_media_archiver.db (files.original_path and
# archive_copies.original_path) and preserved_messages.original_path for media
# imported from WhatsApp "Export chat" ZIP archives. Must stay excluded from
# Android/iOS restore and ADB pull/sweeper flows.
EXPORT_ZIP_PREFIX = "export_zip/"

ARCHIVE_FILES_TABLE_DDL = """
    CREATE TABLE IF NOT EXISTS files (
        original_path  TEXT PRIMARY KEY,
        md5            BLOB NOT NULL,
        size           INTEGER
    );
"""


def build_archive_copies_ddl(table_name: str) -> str:
    """Return canonical CREATE TABLE DDL for archive_copies (or a staging rebuild table)."""
    return f"""
    CREATE TABLE IF NOT EXISTS {table_name} (
        original_path  TEXT NOT NULL REFERENCES files(original_path),
        archive_path   TEXT NOT NULL,
        is_hardlink    INTEGER NOT NULL DEFAULT 0,
        timestamp_ms   INTEGER,
        exif_stamped   INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (original_path, archive_path)
    );
"""


ARCHIVE_COPIES_INDEXES_DDL = """
    CREATE INDEX IF NOT EXISTS idx_archive_copies_path ON archive_copies(archive_path);
    CREATE INDEX IF NOT EXISTS idx_files_md5 ON files(md5);
"""


MAX_FILENAME_BYTES = 240

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def truncate_utf8_prefix(text: str, max_bytes: int) -> str:
    """Truncate *text* so its UTF-8 encoding fits within *max_bytes* without splitting characters."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def truncate_filename(name: str, max_bytes: int) -> str:
    """Truncate a filename to at most *max_bytes* UTF-8 bytes while preserving its extension."""
    if len(name.encode("utf-8")) <= max_bytes:
        return name
    root, ext = os.path.splitext(name)
    ext_bytes = len(ext.encode("utf-8"))
    if root and ext and ext_bytes <= 32 and ext_bytes < max_bytes:
        truncated_root = truncate_utf8_prefix(root, max_bytes - ext_bytes).rstrip(". ")
        if truncated_root:
            return f"{truncated_root}{ext}"
    return truncate_utf8_prefix(name, max_bytes).rstrip(". ")


def sanitize_filename(name: str) -> str:
    """Remove filesystem-unsafe characters and Windows-illegal forms from a filename."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", name.strip()).strip().rstrip(". ")
    cleaned = truncate_filename(cleaned, MAX_FILENAME_BYTES)
    if not cleaned:
        return ""
    stem = cleaned.split(".", 1)[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        cleaned = truncate_filename(f"_{cleaned}", MAX_FILENAME_BYTES)
    return cleaned


def escape_like(s: str) -> str:
    """Escape SQLite LIKE special characters so the string is treated literally."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def format_phone(number: str) -> str:
    """Format phone number for display: prepend '00' if no prefix."""
    return "00" + number if number else ""


def build_contact_folder_name(display_name: str, number: str) -> str:
    """Build folder name: 'Display Name (00391234567890)' or 'Unknown (00391234567890)'."""
    formatted = format_phone(number)
    if not display_name or display_name == number:
        label = f"Unknown ({formatted})" if formatted else "Unknown Contact"
    else:
        label = f"{display_name} ({formatted})" if formatted else display_name
    return sanitize_filename(label) or "Unknown Contact"


def resolve_vcard_display_name(raw_name: str | None, vcard_text: str | None) -> str:
    """Resolve a clean, friendly display name for a contact card / vCard."""
    cleaned = (raw_name or "").strip().strip("\u200e\u200f").strip()
    if "_$!<Name-Separator>!$_" in cleaned:
        parts = [
            p.strip().strip("\u200e\u200f").strip()
            for p in cleaned.split("_$!<Name-Separator>!$_")
            if p.strip()
        ]
        if len(parts) >= 2:
            names = parts[1:]
            if len(names) == 1:
                return names[0]
            if len(names) == 2:
                return f"{names[0]} & {names[1]}"
            return f"{names[0]} and {len(names) - 1} others"
        if parts:
            return parts[0]

    fns = []
    if vcard_text:
        for line in vcard_text.splitlines():
            stripped = line.strip()
            upper = stripped.upper()
            if upper.startswith("FN:") or upper.startswith("FN;"):
                parts = stripped.split(":", 1)
                if len(parts) == 2:
                    fn = parts[1].strip()
                    if fn:
                        fns.append(fn)

    is_counter = bool(
        cleaned
        and cleaned[0].isdigit()
        and any(
            k in cleaned.lower()
            for k in ("contatt", "contact", "contat", "kişi", "kontakt", "kontak")
        )
    )

    if cleaned and not is_counter:
        return cleaned

    if fns:
        if len(fns) == 1:
            return fns[0]
        if len(fns) == 2:
            return f"{fns[0]} & {fns[1]}"
        return f"{fns[0]} and {len(fns) - 1} others"

    if cleaned:
        return cleaned

    return "Contact"


def classify_media_type(path: str | None, fallback_path: str | None) -> str:
    """Classify a file path or filename into a standard media category.

    Categories returned:
        'image', 'video', 'document', 'audio', 'gif', 'sticker', 'vcard'
    """
    candidates = [p for p in (path, fallback_path) if p]
    if not candidates:
        return "document"

    norm_candidates = [p.lower().replace("\\", "/") for p in candidates]

    # 1. Contact cards / vCards
    for p in norm_candidates:
        if p.endswith(".vcf") or p.startswith("vcard:"):
            return "vcard"

    # 2. Stickers (WhatsApp Stickers folder, stk- prefix, .was/.webp sticker files)
    for p in norm_candidates:
        if "/documents/" in p or "whatsapp documents" in p:
            continue
        fname = os.path.basename(p)
        if (
            "/stickers/" in p
            or "whatsapp stickers" in p
            or (fname.startswith("stk-") and (p.endswith(".webp") or p.endswith(".was")))
            or ("sticker" in p and p.endswith(".webp"))
            or p.endswith(".webp")
            or p.endswith(".was")
        ):
            return "sticker"

    # 3. Animated GIFs (WhatsApp Animated Gifs folder, gif- prefix, .gif extension)
    for p in norm_candidates:
        fname = os.path.basename(p)
        if (
            p.endswith(".gif")
            or "/animated gifs/" in p
            or "whatsapp animated gifs" in p
            or fname.startswith("gif-")
        ):
            return "gif"

    # 4. Extension-based classification
    for p in norm_candidates:
        ext = os.path.splitext(p)[1]
        if ext in (".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".bmp"):
            return "image"
        if ext in (".mp4", ".mov", ".avi", ".mkv", ".3gp", ".m4v"):
            return "video"
        if ext in (".mp3", ".ogg", ".aac", ".opus", ".m4a", ".wav", ".amr"):
            return "audio"
        if ext in (
            ".pdf",
            ".doc",
            ".docx",
            ".xls",
            ".xlsx",
            ".ppt",
            ".pptx",
            ".txt",
            ".csv",
            ".rtf",
            ".zip",
            ".rar",
            ".7z",
            ".tar",
            ".gz",
        ):
            return "document"

    # 5. Folder structure fallback (Android / iOS / general media folders)
    for p in norm_candidates:
        if "whatsapp images" in p or "/images/" in p or "/photos/" in p:
            return "image"
        if "whatsapp video" in p or "/video/" in p or "/videos/" in p:
            return "video"
        if (
            "whatsapp audio" in p
            or "whatsapp voice notes" in p
            or "/audio/" in p
            or "/voice notes/" in p
        ):
            return "audio"
        if "whatsapp documents" in p or "/documents/" in p or "/docs/" in p:
            return "document"
        if "sticker" in p:
            return "sticker"
        if "gif" in p:
            return "gif"

    return "document"


def extract_ios_link_description(metadata_bytes: bytes | None) -> str | None:
    """Extract page description string from wire tag 3 of an iOS ZMETADATA protobuf blob."""
    if not metadata_bytes or not isinstance(metadata_bytes, (bytes, bytearray)):
        return None
    try:
        idx = 0
        n = len(metadata_bytes)
        while idx < n:
            b = metadata_bytes[idx]
            idx += 1
            wire_type = b & 7
            field_num = b >> 3
            if wire_type == 0:
                while idx < n and (metadata_bytes[idx] & 0x80):
                    idx += 1
                idx += 1
            elif wire_type == 2:
                length = 0
                shift = 0
                while idx < n:
                    lb = metadata_bytes[idx]
                    idx += 1
                    length |= (lb & 0x7F) << shift
                    if not (lb & 0x80):
                        break
                    shift += 7
                if field_num == 3:
                    desc_bytes = metadata_bytes[idx : idx + length]
                    return desc_bytes.decode("utf-8", errors="replace")
                idx += length
            elif wire_type == 5:
                idx += 4
            elif wire_type == 1:
                idx += 8
            else:
                break
    except (IndexError, ValueError, UnicodeDecodeError):
        pass
    return None


def open_readonly_sqlite(
    path: str | os.PathLike[str],
    busy_timeout_ms: int = 5000,
) -> sqlite3.Connection:
    """Open a SQLite database read-only via a URI-encoded ``file:`` path."""
    if busy_timeout_ms < 0:
        raise ValueError(f"busy_timeout_ms must be non-negative, got {busy_timeout_ms}")
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    except Exception:
        conn.close()
        raise
    return conn


def clean_sqlite_files(db_path: str) -> None:
    """Remove a SQLite database file and any associated WAL, SHM, and rollback journal sidecars."""
    for ext in ("", "-wal", "-shm", "-journal"):
        target = db_path + ext
        if os.path.exists(target):
            with contextlib.suppress(OSError):
                os.remove(target)


def safe_replace_sqlite_db(src: str, dst: str) -> None:
    """Safely replace a SQLite database file and its sidecars atomically."""
    clean_sqlite_files(dst)
    os.replace(src, dst)
    for ext in ("-wal", "-shm", "-journal"):
        src_sidecar = src + ext
        dst_sidecar = dst + ext
        if os.path.exists(src_sidecar):
            with contextlib.suppress(OSError):
                os.replace(src_sidecar, dst_sidecar)


def backup_sqlite_db(src_path: str, dst_path: str) -> None:
    """Copy a SQLite database via the online backup API so WAL pages are preserved."""
    clean_sqlite_files(dst_path)
    parent = os.path.dirname(os.path.abspath(dst_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with (
        contextlib.closing(sqlite3.connect(src_path)) as src_conn,
        contextlib.closing(sqlite3.connect(dst_path)) as dst_conn,
    ):
        src_conn.backup(dst_conn)


def ensure_long_path(path: str) -> str:
    """Ensure path is safe for Windows extended-length file I/O (>260 chars)."""
    if sys.platform == "win32" and len(path) >= 240 and not path.startswith("\\\\?\\"):
        abs_p = os.path.abspath(path)
        if not abs_p.startswith("\\\\?\\"):
            if abs_p.startswith("\\\\"):
                return "\\\\?\\UNC\\" + abs_p[2:]
            return "\\\\?\\" + abs_p
    return path


def _format_abperson_name(row: tuple) -> str | None:
    """Build a display name from an ABPerson row, matching iOS Contacts precedence."""
    first, middle, last, prefix, suffix, org, display_name, composite_fallback = row
    if display_name and str(display_name).strip():
        return str(display_name).strip()
    if composite_fallback and str(composite_fallback).strip():
        return str(composite_fallback).strip()
    parts = [
        str(p).strip()
        for p in (prefix, first, middle, last, suffix)
        if p is not None and str(p).strip()
    ]
    if parts:
        return " ".join(parts)
    if org and str(org).strip():
        return str(org).strip()
    return None


def load_ios_address_book_contacts(sqlite_path: str) -> dict[str, str]:
    """Load saved contact names keyed by normalized phone digits from ``AddressBook.sqlitedb``."""
    if not sqlite_path or not os.path.isfile(sqlite_path):
        return {}

    contacts: dict[str, str] = {}
    with contextlib.closing(open_readonly_sqlite(sqlite_path)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "ABPerson" not in tables or "ABMultiValue" not in tables:
            return {}

        link_preferred: dict[int, int] = {}
        if "ABPersonLink" in tables:
            for link_id, pref_id in conn.execute(
                "SELECT ROWID, PreferredNamePersonID FROM ABPersonLink WHERE PreferredNamePersonID > 0"
            ).fetchall():
                link_preferred[link_id] = pref_id

        person_names: dict[int, str] = {}
        person_links: dict[int, int] = {}
        for row in conn.execute(
            """
            SELECT ROWID, First, Middle, Last, Prefix, Suffix, Organization,
                   DisplayName, CompositeNameFallback, PersonLink
            FROM ABPerson
            """
        ).fetchall():
            rowid = row[0]
            person_link = row[9]
            name = _format_abperson_name(row[1:9])
            if name:
                person_names[rowid] = name
            if person_link is not None and person_link > 0:
                person_links[rowid] = person_link

        for record_id, raw_phone in conn.execute(
            "SELECT record_id, value FROM ABMultiValue WHERE property = 3 AND value IS NOT NULL"
        ).fetchall():
            if record_id is None:
                continue
            target_id = link_preferred.get(person_links.get(record_id, -1), record_id)
            name = person_names.get(target_id) or person_names.get(record_id)
            if not name:
                continue
            digits = "".join(ch for ch in str(raw_phone) if ch.isdigit())
            if len(digits) < 5:
                continue
            contacts.setdefault(digits, name)

    return contacts


def resolve_number_change_chains(raw_pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Resolve transitive number-change chains (A->B, B->C => {A: C, B: C}).

    Cycles are terminated safely by returning the first revisited number.
    """
    direct: dict[str, str] = {}
    for old, new in raw_pairs:
        if old and new and old != new:
            direct[old] = new

    def resolve(number: str, visited: set[str]) -> str:
        if number in visited:
            return number
        visited.add(number)
        if number in direct:
            return resolve(direct[number], visited)
        return number

    return {old: resolve(old, set()) for old in direct}


def group_number_change_families(number_change_map: dict[str, str]) -> dict[str, list[str]]:
    """Group old numbers under their canonical target (sorted for determinism)."""
    families: dict[str, list[str]] = {}
    for old_num, canonical_num in number_change_map.items():
        if old_num and canonical_num and old_num != canonical_num:
            families.setdefault(canonical_num, []).append(old_num)
    for old_list in families.values():
        old_list.sort()
    return families


def is_named_contact_label(label: str) -> bool:
    """Return True when a contact label is a real name rather than empty or a raw phone number."""
    return bool(label) and not label.lstrip("+").isdigit()


def resolve_number_change_family_donors(
    number_change_map: dict[str, str],
    label_by_num: Mapping[str, str],
) -> dict[str, str]:
    """Return {member_number: donor_number} for unnamed members of named number-change families.

    Prefers the canonical target number as donor, then old numbers in sorted order.
    """
    donor_by_member: dict[str, str] = {}
    for canonical_num, old_nums in group_number_change_families(number_change_map).items():
        members = [canonical_num, *old_nums]
        donor_num = next(
            (m for m in members if is_named_contact_label(label_by_num.get(m, ""))),
            None,
        )
        if donor_num is None:
            continue
        for m in members:
            if not is_named_contact_label(label_by_num.get(m, "")):
                donor_by_member[m] = donor_num
    return donor_by_member


def query_android_number_change_map(cursor: sqlite3.Cursor) -> dict[str, str]:
    """Query Android message_system_number_change and return resolved {old: canonical} phone map."""
    tables = {
        r[0]
        for r in cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('message_system_number_change', 'jid')"
        ).fetchall()
    }
    if "message_system_number_change" not in tables or "jid" not in tables:
        return {}
    mnc_cols = {
        r[1] for r in cursor.execute("PRAGMA table_info(message_system_number_change)").fetchall()
    }
    jid_cols = {r[1] for r in cursor.execute("PRAGMA table_info(jid)").fetchall()}
    order_col = "mnc.message_row_id" if "message_row_id" in mnc_cols else "mnc.rowid"
    server_filter = (
        "AND (jid_old.server = 's.whatsapp.net' OR jid_old.server IS NULL) "
        "AND (jid_new.server = 's.whatsapp.net' OR jid_new.server IS NULL)"
        if "server" in jid_cols
        else ""
    )
    rows = cursor.execute(
        f"""
        SELECT jid_old.user, jid_new.user
        FROM message_system_number_change mnc
        JOIN jid AS jid_old ON jid_old._id = mnc.old_jid_row_id
        JOIN jid AS jid_new ON jid_new._id = mnc.new_jid_row_id
        WHERE jid_old.user IS NOT NULL AND jid_old.user != ''
          AND jid_new.user IS NOT NULL AND jid_new.user != ''
          {server_filter}
        ORDER BY {order_col} ASC
        """
    ).fetchall()
    raw_pairs = [
        (str(old_u).split(":")[0].split(".")[0], str(new_u).split(":")[0].split(".")[0])
        for old_u, new_u in rows
    ]
    return resolve_number_change_chains(raw_pairs)

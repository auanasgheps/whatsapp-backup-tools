"""Per-application runtime state container (ViewerContext) and schema dataclasses."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from shared import db

from .db_cache import _ensure_jid_map_resolved, _find_ios_db, get_cache_db_path

if TYPE_CHECKING:
    from flask import Flask

    from .web_enrichment import WebEnrichmentIndex


def get_version() -> str:
    """Return installed `whatsapp-backup-tools` version string, falling back to `pyproject.toml`."""
    try:
        from importlib.metadata import version as _pkg_version

        return _pkg_version("whatsapp-backup-tools")
    except Exception:
        import tomllib

        root = Path(__file__).resolve().parents[1]
        return tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]


@dataclass(frozen=True)
class SchemaCapabilities:
    """Detected tables and column capabilities of the opened WhatsApp source DB."""

    has_android_hd: bool
    has_ios_hd: bool
    has_ios_ext_pinned: bool
    ext_pin_key_col: str
    has_ext_thread_id_deleted: bool
    has_reactions: bool
    has_ios_reactions: bool
    has_message_poll: bool
    has_message_add_on: bool
    has_pin_in_chat_table: bool
    has_lid_dn: bool
    has_message_system: bool
    has_mcp: bool
    has_ios_group_event: bool
    has_jid_server: bool
    has_jid_raw_string: bool
    has_android_edit_info: bool
    has_android_add_on: bool
    has_mei_ts: bool
    has_mao_ts: bool
    has_android_key_id: bool
    has_ios_stanza_id: bool
    has_ios_sort: bool
    has_ios_starred: bool
    has_msg_starred: bool
    has_wa_zwamessage_parent: bool
    has_message_thumbnail: bool
    has_media_hash_thumbnail: bool
    has_message_quoted_media: bool
    has_message_quoted_text: bool
    has_message_quoted_location: bool
    has_mm_width: bool
    has_mm_height: bool
    has_mm_size: bool
    has_mm_duration: bool
    has_mm_file_hash: bool
    has_mm_gif_attribution: bool
    has_message_media_map: bool
    has_ios_vcard_name: bool
    has_ios_vcard_string: bool
    has_ios_aspect_ratio: bool
    has_ios_filesize: bool
    has_ios_duration: bool
    has_ios_title: bool
    has_ios_mediaurl: bool
    has_ios_metadata: bool
    has_ios_lat: bool
    has_ios_lng: bool
    has_mq_key_id: bool
    has_mq_msg_type: bool
    has_mq_pm_chat: bool
    has_message_view_once_media: bool
    has_message_revoked: bool
    has_message_location: bool
    has_ml_lat: bool
    has_ml_lng: bool
    has_ml_name: bool
    has_ml_address: bool
    has_ml_url: bool
    has_ml_duration: bool
    has_message_text: bool
    has_mt_title: bool
    has_mt_desc: bool
    has_mt_url: bool
    has_mt_preview_type: bool
    has_chat_archived: bool
    has_cs_archived: bool
    cs_archived_col_name: str
    has_cs_ident: bool
    has_cs_last_msg_date: bool
    mi_cols: frozenset[str]
    mdi_cols: frozenset[str]
    has_ios_mdi: bool
    has_ios_mdi_thumb: bool
    has_ios_mdi_matched: bool
    has_ios_mdi_title: bool
    has_ios_mdi_summary: bool
    has_msg_origin: bool
    has_ios_media_origin: bool
    has_audio_data: bool
    has_chat_unseen: bool = False
    has_chat_ephemeral: bool = False
    has_chat_business_state: bool = False
    has_msg_sys_biz_state: bool = False
    has_cs_unread: bool = False
    has_cs_last_msg_text: bool = False
    has_msg_origination_flags: bool = False
    has_message_forwarded: bool = False
    has_mf_forward_score: bool = False
    has_ios_zflags: bool = False
    has_chat_group_type: bool = False
    has_community_chat: bool = False
    has_msg_sys_group_nodes: bool = False
    has_msg_sys_comm_link: bool = False
    has_msg_sys_group_parent: bool = False
    has_msg_sys_sibling_link: bool = False
    has_parent_group_participants: bool = False


@dataclass(frozen=True)
class QuerySet:
    """Compiled SQL SELECT/FILTER fragments scoped to a single Flask app instance."""

    android_select: str | None
    android_stat_select: str | None
    android_stat_aggregate_select: str | None
    android_filter: str
    android_filter_ts: str
    android_ts: str
    android_is_media: str
    android_is_link: str
    android_is_document_undownloaded: str
    android_gif_cond: str
    ios_select: str
    ios_filter: str
    ios_filter_ts: str
    ios_ts: str
    ios_is_media: str
    ios_is_link: str
    ios_is_document_undownloaded: str
    android_media_id_select: str | None = None
    ios_media_id_select: str | None = None
    ios_stat_aggregate_select: str | None = None
    android_emd_join: str = ""
    android_archive_copies_join: str = ""


_ALLOWED_MEDIA_CONTAINERS = ("Contacts", "Groups")


def _discover_allowed_media_roots(output_root: Path) -> list[Path]:
    """Discover canonical roots authorized to serve media files.

    Includes the archive root and any whitelisted media container (Contacts, Groups)
    that is symlinked or junctioned to external storage.
    """
    try:
        resolved_root = output_root.resolve()
        roots = [resolved_root]
    except (OSError, ValueError):
        return [output_root]

    for container_name in _ALLOWED_MEDIA_CONTAINERS:
        container_path = output_root / container_name
        try:
            if container_path.is_dir():
                target = container_path.resolve()
                if (
                    not target.is_relative_to(resolved_root)
                    and target != target.parent
                    and target != Path(target.anchor)
                ):
                    roots.append(target)
        except (OSError, ValueError):
            continue

    return roots


def resolve_contained_path(
    output_root: Path,
    rel_path: str,
    allowed_roots: list[Path],
) -> tuple[Path | None, list[Path]]:
    """Resolve a relative media path if it stays strictly within allowed_roots.

    Returns ``(resolved_path, effective_roots)`` where ``resolved_path`` is
    ``None`` on invalid input, path traversal, or symlink escape. Refreshes
    ``allowed_roots`` when the first path segment names a whitelisted media
    container that may have been created after startup.
    """
    if not rel_path or "\x00" in rel_path:
        return None, allowed_roots
    norm = str(rel_path).replace("\\", "/").lstrip("/")
    parts = [part for part in norm.split("/") if part]
    if not parts or ".." in parts or "." in parts:
        return None, allowed_roots
    try:
        candidate = (output_root / norm).resolve()
    except (OSError, ValueError):
        return None, allowed_roots
    if any(candidate.is_relative_to(root) for root in allowed_roots):
        return candidate, allowed_roots
    if parts[0] in _ALLOWED_MEDIA_CONTAINERS:
        refreshed = _discover_allowed_media_roots(output_root)
        if any(candidate.is_relative_to(root) for root in refreshed):
            return candidate, refreshed
        return None, refreshed
    return None, allowed_roots


class _ThreadSafeCacheDict(dict[tuple[str, str], list[int]]):
    """Thread-safe dict synchronizing lookups and mutations on a shared RLock."""

    def __init__(self, lock: threading.RLock) -> None:
        super().__init__()
        self._lock = lock

    def __getitem__(self, key: tuple[str, str]) -> list[int]:
        with self._lock:
            return super().__getitem__(key)

    def __setitem__(self, key: tuple[str, str], value: list[int]) -> None:
        with self._lock:
            super().__setitem__(key, value)

    def __delitem__(self, key: tuple[str, str]) -> None:
        with self._lock:
            super().__delitem__(key)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return super().__contains__(key)

    def get(self, key: object, default: Any = None) -> Any:
        with self._lock:
            return super().get(key, default)

    def setdefault(self, key: tuple[str, str], default: Any = None) -> Any:
        with self._lock:
            return super().setdefault(key, default)

    def pop(self, key: object, *args: Any) -> Any:
        with self._lock:
            return super().pop(key, *args)

    def clear(self) -> None:
        with self._lock:
            super().clear()


class ViewerContext:
    """Encapsulates all per-app database connections, locks, capabilities, and SQL queries."""

    def __init__(
        self,
        output_root: Path,
        source_type: str | None,
        wa_db_path: str | None,
        archive_db_path: Path,
        preserved_db_path: Path | None,
        cache_conn: sqlite3.Connection,
        archive_conn: sqlite3.Connection,
        indexing_state: dict,
        indexing_lock: threading.Lock,
        bulk_index_state: dict,
        schema_alert: dict | None,
        caps: SchemaCapabilities,
        queries: QuerySet,
    ) -> None:
        self.output_root = output_root
        self.source_type = source_type
        self.wa_db_path = wa_db_path
        self.archive_db_path = archive_db_path
        self.preserved_db_path = preserved_db_path
        self.cache_db_path = get_cache_db_path(output_root)
        self.cache_conn = cache_conn
        self.archive_conn = archive_conn
        self._owner_tid = threading.get_ident()
        self.wa_local = threading.local()
        self.indexing_state = indexing_state
        self.indexing_lock = indexing_lock
        self.bulk_index_state = bulk_index_state
        self.schema_alert = schema_alert
        self.caps = caps
        self.queries = queries
        self.cache_dict_lock = threading.RLock()
        self.android_chat_row_ids_cache: dict[tuple[str, str], list[int]] = _ThreadSafeCacheDict(
            self.cache_dict_lock
        )
        self.android_contact_chats_cache: tuple[dict[str, str], dict[str, str]] | None = None
        self.ios_contact_chats_cache: tuple[dict[str, str], dict[str, str]] | None = None
        self.thumbnail_404_cache: set[str] = set()
        self.media_counts_cache: dict[tuple[str, str], dict] = {}
        self.android_communities_cache: dict | None = None
        self.ios_communities_cache: dict | None = None
        self.stats_cache_lock = threading.Lock()
        self.cache_write_lock = threading.Lock()
        self.web_import_lock = threading.Lock()
        self.archive_lock = threading.RLock()
        self.stats_lru_cache: dict[tuple[str, str, str], dict] = {}
        self.stats_inflight_lock = threading.Lock()
        self.stats_inflight: dict[tuple[str, str], dict] = {}
        self.contacts_generation: int = 0
        self.web_index_cache: tuple[str | None, WebEnrichmentIndex] | None = None
        self.web_contact_ident_cache: (
            tuple[int, dict[str, tuple[str | None, str | None]]] | None
        ) = None
        self.web_group_jid_cache: tuple[int, dict[str, str]] | None = None
        self.android_business_cache: (
            tuple[str, dict[int, tuple[int, int, bool, str | None, int, int]]] | None
        ) = None
        self.ios_business_cache: tuple[str, dict[str, str | None]] | None = None
        self.allowed_media_roots: list[Path] = _discover_allowed_media_roots(output_root)
        self.vt_lock = threading.Lock()
        self.vt_pause_event = threading.Event()
        self.vt_pause_event.set()
        self.vt_scheduler_stop = threading.Event()
        self.vt_scheduler_wakeup = threading.Event()
        from .export.jobs import ExportJobManager

        self.export_jobs = ExportJobManager()
        self.vt_state: dict = {
            "running": False,
            "paused": False,
            "mode": "",
            "trigger": "",
            "task_id": None,
            "chat_id": "",
            "chat_type": "",
            "chat_name": "",
            "total": 0,
            "archived_total": 0,
            "already_done": 0,
            "processed": 0,
            "completed": 0,
            "failed": 0,
            "skipped_missing": 0,
            "started_at": None,
            "cancel_requested": False,
            "aborted_reason": None,
            "recent_results": [],
            "recent_seq": 0,
            "active_stream": None,
            "sweep_active": False,
        }
        self._vt_sweep_owner_tid: int | None = None
        self.vt_visible_hints: dict[tuple[str, str], tuple[set[int], float]] = {}

    def mark_visible_vt_messages(
        self, chat_id: str, chat_type: str, msg_ids: list[int], ttl_sec: float
    ) -> None:
        """Record message IDs currently displayed in the viewer with a short TTL."""
        key = (str(chat_id), str(chat_type))
        expires_at = time.monotonic() + ttl_sec
        with self.vt_lock:
            if msg_ids:
                self.vt_visible_hints[key] = (set(msg_ids), expires_at)
            else:
                self.vt_visible_hints.pop(key, None)

    def is_vt_msg_displayed(self, chat_id: str, chat_type: str, msg_id: int) -> bool:
        """Return True if msg_id was recently reported as displayed in the active viewport."""
        key = (str(chat_id), str(chat_type))
        now = time.monotonic()
        with self.vt_lock:
            entry = self.vt_visible_hints.get(key)
            if entry is None:
                return False
            ids, expires_at = entry
            if now > expires_at:
                self.vt_visible_hints.pop(key, None)
                return False
            return int(msg_id) in ids

    def resolve_media_path(self, rel_path: str) -> Path | None:
        """Resolve a relative media path inside allowed media roots without disk check."""
        with self.cache_dict_lock:
            roots = getattr(self, "allowed_media_roots", None)
        if roots is None:
            roots = _discover_allowed_media_roots(self.output_root)
            with self.cache_dict_lock:
                self.allowed_media_roots = roots
        resolved, refreshed = resolve_contained_path(self.output_root, rel_path, roots)
        if refreshed is not roots:
            with self.cache_dict_lock:
                self.allowed_media_roots = refreshed
        return resolved

    def invalidate_contacts_cache(self) -> None:
        """Invalidate contact, chat, and stats caches after a Contact Management update."""
        with self.cache_dict_lock:
            self.android_contact_chats_cache = None
            self.ios_contact_chats_cache = None
            self.web_index_cache = None
            self.web_contact_ident_cache = None
            self.web_group_jid_cache = None
            self.android_business_cache = None
            self.ios_business_cache = None
        with self.stats_cache_lock:
            self.contacts_generation += 1
            self.stats_lru_cache.clear()
            with self.cache_write_lock:
                try:
                    cache = self.get_cache()
                    cache.execute("DELETE FROM stats_cache")
                    cache.commit()
                except sqlite3.OperationalError:
                    pass

    def get_source_fingerprint(self) -> str:
        """Return a stable fingerprint of source, archive, and preserved DB mtimes, WAL sidecars, and contacts generation."""
        parts: list[str] = []
        for raw_path in (self.wa_db_path, self.archive_db_path, self.preserved_db_path):
            if not raw_path:
                parts.append("none")
                continue
            p = Path(raw_path)
            try:
                st = p.stat()
                part = f"{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                part = "missing"
            wal_p = p.with_name(p.name + "-wal")
            try:
                wst = wal_p.stat()
                part = f"{part}:wal={wst.st_mtime_ns}:{wst.st_size}"
            except OSError:
                part = f"{part}:wal=none"
            parts.append(part)
        parts.append(f"cg={self.contacts_generation}")
        return "|".join(parts)

    def get_wa(self) -> sqlite3.Connection | None:
        """Return thread-local SQLite connection to the WhatsApp source DB with ancillary attaches."""
        if self.source_type in (None, "preserved_only") or self.wa_db_path is None:
            return None
        conn = getattr(self.wa_local, "conn", None)
        if (
            conn is not None
            and getattr(self.wa_local, "contacts_gen", 0) != self.contacts_generation
        ):
            try:
                conn.close()
            except Exception:
                pass
            conn = None
            self.wa_local.conn = None
        if conn is None:
            conn = sqlite3.connect(self.wa_db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA cache_size = -32000")
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.execute("ATTACH DATABASE ? AS arch", (str(self.archive_db_path),))
            if self.source_type == "android":
                _ensure_jid_map_resolved(conn, self.get_archive())
            if self.source_type == "ios":
                self._init_ios_connection(conn)
            self.wa_local.conn = conn
            self.wa_local.contacts_gen = self.contacts_generation
        return conn

    def _populate_ios_address_book_contacts(
        self, conn: sqlite3.Connection, address_book_db: Path
    ) -> None:
        """Populate ``_ios_contacts`` from iOS ``AddressBook.sqlitedb`` when ``ContactsV2.sqlite`` is absent."""
        try:
            ab_contacts = db.load_ios_address_book_contacts(str(address_book_db))
        except sqlite3.Error:
            return
        if not ab_contacts:
            return

        rows_to_insert: list[tuple[str, str, str]] = []
        for digits, name in ab_contacts.items():
            rows_to_insert.append((f"{digits}@s.whatsapp.net", name, digits))
            rows_to_insert.append((digits, name, digits))

        conn.executemany(
            """
            INSERT INTO _ios_contacts (jid, full_name, phone_number)
            VALUES (?, ?, ?)
            ON CONFLICT(jid) DO UPDATE SET
                full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """,
            rows_to_insert,
        )

        pending_rows = conn.execute(
            "SELECT jid, phone_number FROM _ios_contacts "
            "WHERE phone_number IS NOT NULL AND (full_name IS NULL OR full_name = '')"
        ).fetchall()
        updates: list[tuple[str, str]] = []
        for jid, phone_number in pending_rows:
            digits = "".join(ch for ch in str(phone_number) if ch.isdigit())
            name = ab_contacts.get(digits)
            if name:
                updates.append((name, jid))
        if updates:
            conn.executemany(
                "UPDATE _ios_contacts SET full_name = ? "
                "WHERE jid = ? AND (full_name IS NULL OR full_name = '')",
                updates,
            )

    def _init_ios_connection(self, conn: sqlite3.Connection) -> None:
        """Attach ancillary iOS databases and populate the temporary contact resolution table."""
        if not self.wa_db_path:
            return
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _ios_contacts "
            "(jid TEXT PRIMARY KEY, full_name TEXT, phone_number TEXT, "
            "business_name TEXT, disappearing_duration INTEGER DEFAULT 0, "
            "about TEXT, about_ts INTEGER, business_desc TEXT, business_cat TEXT)"
        )
        contacts_v2 = _find_ios_db(self.wa_db_path, "ContactsV2.sqlite", self.output_root)
        if contacts_v2:
            conn.execute("ATTACH DATABASE ? AS cv", (str(contacts_v2),))
            cv_cols = {
                r["name"]
                for r in conn.execute("PRAGMA cv.table_info(ZWAADDRESSBOOKCONTACT)").fetchall()
            }
            biz_col = "NULLIF(ZBUSINESSNAME, '')" if "ZBUSINESSNAME" in cv_cols else "NULL"
            dis_col = (
                "COALESCE(ZDISAPPEARINGMODEDURATION, 0)"
                if "ZDISAPPEARINGMODEDURATION" in cv_cols
                else "0"
            )
            about_col = (
                "NULLIF(TRIM(ZABOUTTEXT), '')"
                if "ZABOUTTEXT" in cv_cols
                else ("NULLIF(TRIM(ZSTATUS), '')" if "ZSTATUS" in cv_cols else "NULL")
            )
            about_ts_col = (
                "CASE WHEN ZABOUTTIMESTAMP IS NOT NULL AND ZABOUTTIMESTAMP > 0 "
                "THEN CAST((ZABOUTTIMESTAMP + 978307200) * 1000 AS INTEGER) ELSE NULL END"
                if "ZABOUTTIMESTAMP" in cv_cols
                else "NULL"
            )
            biz_desc_col = (
                "NULLIF(TRIM(ZBUSINESSDESCRIPTION), '')"
                if "ZBUSINESSDESCRIPTION" in cv_cols
                else "NULL"
            )
            biz_cat_col = (
                "NULLIF(TRIM(ZBUSINESSCATEGORY), '')" if "ZBUSINESSCATEGORY" in cv_cols else "NULL"
            )
            if "ZLID" in cv_cols:
                conn.execute(f"""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number, business_name, disappearing_duration, about, about_ts, business_desc, business_cat)
                    SELECT
                        ZLID AS jid,
                        ZFULLNAME AS full_name,
                        CASE WHEN ZWHATSAPPID LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1)
                        END AS phone_number,
                        {biz_col} AS business_name,
                        {dis_col} AS disappearing_duration,
                        {about_col} AS about,
                        {about_ts_col} AS about_ts,
                        {biz_desc_col} AS business_desc,
                        {biz_cat_col} AS business_cat
                    FROM cv.ZWAADDRESSBOOKCONTACT
                    WHERE ZLID IS NOT NULL
                      AND ((ZFULLNAME IS NOT NULL AND ZFULLNAME != '') OR (ZWHATSAPPID LIKE '%@s.whatsapp.net') OR ({biz_col} IS NOT NULL) OR ({about_col} IS NOT NULL))
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(excluded.full_name, _ios_contacts.full_name),
                        phone_number = COALESCE(excluded.phone_number, _ios_contacts.phone_number),
                        business_name = COALESCE(excluded.business_name, _ios_contacts.business_name),
                        disappearing_duration = MAX(COALESCE(_ios_contacts.disappearing_duration, 0), COALESCE(excluded.disappearing_duration, 0)),
                        about = COALESCE(excluded.about, _ios_contacts.about),
                        about_ts = COALESCE(excluded.about_ts, _ios_contacts.about_ts),
                        business_desc = COALESCE(excluded.business_desc, _ios_contacts.business_desc),
                        business_cat = COALESCE(excluded.business_cat, _ios_contacts.business_cat)
                """)
                conn.execute(f"""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number, business_name, disappearing_duration, about, about_ts, business_desc, business_cat)
                    SELECT
                        SUBSTR(ZLID, 1, INSTR(ZLID, '@') - 1) AS jid,
                        ZFULLNAME AS full_name,
                        CASE WHEN ZWHATSAPPID LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1)
                        END AS phone_number,
                        {biz_col} AS business_name,
                        {dis_col} AS disappearing_duration,
                        {about_col} AS about,
                        {about_ts_col} AS about_ts,
                        {biz_desc_col} AS business_desc,
                        {biz_cat_col} AS business_cat
                    FROM cv.ZWAADDRESSBOOKCONTACT
                    WHERE ZLID LIKE '%@lid'
                      AND ((ZFULLNAME IS NOT NULL AND ZFULLNAME != '') OR (ZWHATSAPPID LIKE '%@s.whatsapp.net') OR ({biz_col} IS NOT NULL) OR ({about_col} IS NOT NULL))
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(excluded.full_name, _ios_contacts.full_name),
                        phone_number = COALESCE(excluded.phone_number, _ios_contacts.phone_number),
                        business_name = COALESCE(excluded.business_name, _ios_contacts.business_name),
                        disappearing_duration = MAX(COALESCE(_ios_contacts.disappearing_duration, 0), COALESCE(excluded.disappearing_duration, 0)),
                        about = COALESCE(excluded.about, _ios_contacts.about),
                        about_ts = COALESCE(excluded.about_ts, _ios_contacts.about_ts),
                        business_desc = COALESCE(excluded.business_desc, _ios_contacts.business_desc),
                        business_cat = COALESCE(excluded.business_cat, _ios_contacts.business_cat)
                """)
            if "ZWHATSAPPID" in cv_cols:
                conn.execute(f"""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number, business_name, disappearing_duration, about, about_ts, business_desc, business_cat)
                    SELECT
                        ZWHATSAPPID AS jid,
                        ZFULLNAME AS full_name,
                        CASE WHEN ZWHATSAPPID LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1)
                        END AS phone_number,
                        {biz_col} AS business_name,
                        {dis_col} AS disappearing_duration,
                        {about_col} AS about,
                        {about_ts_col} AS about_ts,
                        {biz_desc_col} AS business_desc,
                        {biz_cat_col} AS business_cat
                    FROM cv.ZWAADDRESSBOOKCONTACT
                    WHERE ZWHATSAPPID IS NOT NULL
                      AND ((ZFULLNAME IS NOT NULL AND ZFULLNAME != '') OR (ZWHATSAPPID LIKE '%@s.whatsapp.net') OR ({biz_col} IS NOT NULL) OR ({about_col} IS NOT NULL))
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(excluded.full_name, _ios_contacts.full_name),
                        phone_number = COALESCE(excluded.phone_number, _ios_contacts.phone_number),
                        business_name = COALESCE(excluded.business_name, _ios_contacts.business_name),
                        disappearing_duration = MAX(COALESCE(_ios_contacts.disappearing_duration, 0), COALESCE(excluded.disappearing_duration, 0)),
                        about = COALESCE(excluded.about, _ios_contacts.about),
                        about_ts = COALESCE(excluded.about_ts, _ios_contacts.about_ts),
                        business_desc = COALESCE(excluded.business_desc, _ios_contacts.business_desc),
                        business_cat = COALESCE(excluded.business_cat, _ios_contacts.business_cat)
                """)
                conn.execute(f"""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number, business_name, disappearing_duration, about, about_ts, business_desc, business_cat)
                    SELECT
                        SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1) AS jid,
                        ZFULLNAME AS full_name,
                        CASE WHEN ZWHATSAPPID LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(ZWHATSAPPID, 1, INSTR(ZWHATSAPPID, '@') - 1)
                        END AS phone_number,
                        {biz_col} AS business_name,
                        {dis_col} AS disappearing_duration,
                        {about_col} AS about,
                        {about_ts_col} AS about_ts,
                        {biz_desc_col} AS business_desc,
                        {biz_cat_col} AS business_cat
                    FROM cv.ZWAADDRESSBOOKCONTACT
                    WHERE ZWHATSAPPID LIKE '%@s.whatsapp.net'
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(excluded.full_name, _ios_contacts.full_name),
                        phone_number = COALESCE(excluded.phone_number, _ios_contacts.phone_number),
                        business_name = COALESCE(excluded.business_name, _ios_contacts.business_name),
                        disappearing_duration = MAX(COALESCE(_ios_contacts.disappearing_duration, 0), COALESCE(excluded.disappearing_duration, 0)),
                        about = COALESCE(excluded.about, _ios_contacts.about),
                        about_ts = COALESCE(excluded.about_ts, _ios_contacts.about_ts),
                        business_desc = COALESCE(excluded.business_desc, _ios_contacts.business_desc),
                        business_cat = COALESCE(excluded.business_cat, _ios_contacts.business_cat)
                """)

        lid_db = _find_ios_db(self.wa_db_path, "LID.sqlite", self.output_root)
        if lid_db:
            conn.execute("ATTACH DATABASE ? AS lid_db", (str(lid_db),))
            lid_cols = {
                r["name"] for r in conn.execute("PRAGMA lid_db.table_info(ZWAZACCOUNT)").fetchall()
            }
            if "ZIDENTIFIER" in lid_cols and "ZPHONENUMBER" in lid_cols:
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        ZIDENTIFIER AS jid,
                        NULL AS full_name,
                        ZPHONENUMBER AS phone_number
                    FROM lid_db.ZWAZACCOUNT
                    WHERE ZIDENTIFIER IS NOT NULL
                      AND ZPHONENUMBER IS NOT NULL
                      AND ZPHONENUMBER != ''
                    ON CONFLICT(jid) DO UPDATE SET
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        SUBSTR(ZIDENTIFIER, 1, INSTR(ZIDENTIFIER, '@') - 1) AS jid,
                        NULL AS full_name,
                        ZPHONENUMBER AS phone_number
                    FROM lid_db.ZWAZACCOUNT
                    WHERE ZIDENTIFIER LIKE '%@lid'
                      AND ZPHONENUMBER IS NOT NULL
                      AND ZPHONENUMBER != ''
                    ON CONFLICT(jid) DO UPDATE SET
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)

        if not contacts_v2:
            address_book_db = _find_ios_db(
                self.wa_db_path, "AddressBook.sqlitedb", self.output_root
            )
            if address_book_db:
                self._populate_ios_address_book_contacts(conn, address_book_db)

        try:
            conn.execute("""
                INSERT INTO _ios_contacts (jid, full_name, phone_number)
                SELECT
                    ZJID AS jid,
                    ZPUSHNAME AS full_name,
                    CASE WHEN ZJID LIKE '%@s.whatsapp.net'
                         THEN SUBSTR(ZJID, 1, INSTR(ZJID, '@') - 1)
                    END AS phone_number
                FROM ZWAPROFILEPUSHNAME
                WHERE ZJID IS NOT NULL AND ZPUSHNAME IS NOT NULL AND ZPUSHNAME != ''
                ON CONFLICT(jid) DO UPDATE SET
                    full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                    phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """)
            conn.execute("""
                INSERT INTO _ios_contacts (jid, full_name, phone_number)
                SELECT
                    SUBSTR(ZJID, 1, INSTR(ZJID, '@') - 1) AS jid,
                    ZPUSHNAME AS full_name,
                    CASE WHEN ZJID LIKE '%@s.whatsapp.net'
                         THEN SUBSTR(ZJID, 1, INSTR(ZJID, '@') - 1)
                    END AS phone_number
                FROM ZWAPROFILEPUSHNAME
                WHERE ZJID IS NOT NULL AND ZPUSHNAME IS NOT NULL AND ZPUSHNAME != ''
                ON CONFLICT(jid) DO UPDATE SET
                    full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                    phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """)
        except sqlite3.OperationalError:
            pass

        try:
            cs_cols = {r[1] for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()}
            if "ZCONTACTIDENTIFIER" in cs_cols:
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        cs.ZCONTACTJID AS jid,
                        NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                        CASE WHEN cs.ZCONTACTIDENTIFIER LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(cs.ZCONTACTIDENTIFIER, 1, INSTR(cs.ZCONTACTIDENTIFIER, '@') - 1)
                        END AS phone_number
                    FROM ZWACHATSESSION cs
                    WHERE cs.ZCONTACTJID LIKE '%@lid'
                      AND cs.ZCONTACTIDENTIFIER LIKE '%@s.whatsapp.net'
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS jid,
                        NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                        CASE WHEN cs.ZCONTACTIDENTIFIER LIKE '%@s.whatsapp.net'
                             THEN SUBSTR(cs.ZCONTACTIDENTIFIER, 1, INSTR(cs.ZCONTACTIDENTIFIER, '@') - 1)
                        END AS phone_number
                    FROM ZWACHATSESSION cs
                    WHERE cs.ZCONTACTJID LIKE '%@lid'
                      AND cs.ZCONTACTIDENTIFIER LIKE '%@s.whatsapp.net'
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        cs.ZCONTACTIDENTIFIER AS jid,
                        NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                        SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS phone_number
                    FROM ZWACHATSESSION cs
                    WHERE cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                      AND cs.ZCONTACTIDENTIFIER LIKE '%@lid'
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)
                conn.execute("""
                    INSERT INTO _ios_contacts (jid, full_name, phone_number)
                    SELECT
                        SUBSTR(cs.ZCONTACTIDENTIFIER, 1, INSTR(cs.ZCONTACTIDENTIFIER, '@') - 1) AS jid,
                        NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                        SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS phone_number
                    FROM ZWACHATSESSION cs
                    WHERE cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                      AND cs.ZCONTACTIDENTIFIER LIKE '%@lid'
                    ON CONFLICT(jid) DO UPDATE SET
                        full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                        phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
                """)
            conn.execute("""
                INSERT INTO _ios_contacts (jid, full_name, phone_number)
                SELECT
                    cs.ZCONTACTJID AS jid,
                    NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                    SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS phone_number
                FROM ZWACHATSESSION cs
                WHERE cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                  AND cs.ZPARTNERNAME IS NOT NULL AND cs.ZPARTNERNAME != ''
                ON CONFLICT(jid) DO UPDATE SET
                    full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                    phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """)
            conn.execute("""
                INSERT INTO _ios_contacts (jid, full_name, phone_number)
                SELECT
                    SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS jid,
                    NULLIF(cs.ZPARTNERNAME, '') AS full_name,
                    SUBSTR(cs.ZCONTACTJID, 1, INSTR(cs.ZCONTACTJID, '@') - 1) AS phone_number
                FROM ZWACHATSESSION cs
                WHERE cs.ZCONTACTJID LIKE '%@s.whatsapp.net'
                  AND cs.ZPARTNERNAME IS NOT NULL AND cs.ZPARTNERNAME != ''
                ON CONFLICT(jid) DO UPDATE SET
                    full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                    phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """)
        except sqlite3.OperationalError:
            pass

        try:
            conn.execute("""
                UPDATE _ios_contacts
                SET full_name = (
                    SELECT con.display_name
                    FROM arch.contacts con
                    WHERE (con.number = _ios_contacts.phone_number
                       OR con.number = _ios_contacts.jid
                       OR con.number = SUBSTR(_ios_contacts.jid, 1, INSTR(_ios_contacts.jid || '@', '@') - 1))
                      AND con.display_name IS NOT NULL
                      AND con.display_name != ''
                      AND con.display_name NOT LIKE 'Unknown%'
                    LIMIT 1
                )
                WHERE (full_name IS NULL OR full_name = '' OR full_name LIKE '+%')
                  AND EXISTS (
                      SELECT 1 FROM arch.contacts con
                      WHERE (con.number = _ios_contacts.phone_number
                         OR con.number = _ios_contacts.jid
                         OR con.number = SUBSTR(_ios_contacts.jid, 1, INSTR(_ios_contacts.jid || '@', '@') - 1))
                        AND con.display_name IS NOT NULL
                        AND con.display_name != ''
                        AND con.display_name NOT LIKE 'Unknown%'
                  )
            """)
        except sqlite3.OperationalError:
            pass

        try:
            conn.execute("""
                UPDATE _ios_contacts
                SET full_name = (
                    SELECT p.full_name FROM _ios_contacts p
                    WHERE p.jid = (_ios_contacts.phone_number || '@s.whatsapp.net')
                      AND p.full_name IS NOT NULL AND p.full_name != ''
                      AND p.full_name NOT LIKE '+%'
                    LIMIT 1
                )
                WHERE (full_name IS NULL OR full_name = '' OR full_name LIKE '+%')
                  AND phone_number IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM _ios_contacts p
                      WHERE p.jid = (_ios_contacts.phone_number || '@s.whatsapp.net')
                        AND p.full_name IS NOT NULL AND p.full_name != ''
                        AND p.full_name NOT LIKE '+%'
                  )
            """)
            conn.execute("""
                UPDATE _ios_contacts
                SET full_name = (
                    SELECT l.full_name FROM _ios_contacts l
                    WHERE l.phone_number = SUBSTR(_ios_contacts.jid, 1, INSTR(_ios_contacts.jid, '@') - 1)
                      AND l.full_name IS NOT NULL AND l.full_name != ''
                      AND l.full_name NOT LIKE '+%'
                    LIMIT 1
                )
                WHERE (full_name IS NULL OR full_name = '' OR full_name LIKE '+%')
                  AND _ios_contacts.jid LIKE '%@s.whatsapp.net'
                  AND EXISTS (
                      SELECT 1 FROM _ios_contacts l
                      WHERE l.phone_number = SUBSTR(_ios_contacts.jid, 1, INSTR(_ios_contacts.jid, '@') - 1)
                        AND l.full_name IS NOT NULL AND l.full_name != ''
                        AND l.full_name NOT LIKE '+%'
                  )
            """)
        except sqlite3.OperationalError:
            pass

        try:
            user_row = conn.execute(
                "SELECT ZTOJID FROM ZWAMESSAGE WHERE ZFROMJID LIKE '%@g.us' AND ZTOJID LIKE '%@s.whatsapp.net' LIMIT 1"
            ).fetchone()
            if not user_row:
                user_row = conn.execute(
                    "SELECT ZTOJID FROM ZWAMESSAGE WHERE ZISFROMME = 0 AND ZTOJID LIKE '%@s.whatsapp.net' LIMIT 1"
                ).fetchone()
            if user_row and user_row[0]:
                u_jid = user_row[0]
                u_phone = u_jid.split("@")[0]
                conn.execute(
                    "INSERT OR REPLACE INTO _ios_contacts (jid, full_name, phone_number) VALUES (?, 'You', ?)",
                    (u_jid, u_phone),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO _ios_contacts (jid, full_name, phone_number) VALUES (?, 'You', ?)",
                    (u_phone, u_phone),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO _ios_contacts (jid, full_name, phone_number) VALUES (?, 'You', ?)",
                    (f"+{u_phone}", u_phone),
                )
        except sqlite3.OperationalError:
            pass

        conn.execute("CREATE INDEX IF NOT EXISTS _ios_contacts_jid ON _ios_contacts(jid)")
        infra_db = _find_ios_db(self.wa_db_path, "MessagingInfraDatabase.sqlite", self.output_root)
        if not infra_db:
            infra_db = _find_ios_db(
                self.wa_db_path,
                "MessagingInfraDB_v2/MessagingInfraDatabase.sqlite",
                self.output_root,
            )
        if infra_db:
            conn.execute("ATTACH DATABASE ? AS infra", (str(infra_db),))
        ext_db = _find_ios_db(self.wa_db_path, "ExtChatDatabase.sqlite", self.output_root)
        if not ext_db:
            ext_db = _find_ios_db(
                self.wa_db_path, "ExtChatDB/ExtChatDatabase.sqlite", self.output_root
            )
        if ext_db:
            try:
                conn.execute("ATTACH DATABASE ? AS ext", (str(ext_db),))
                self._enrich_ios_contacts_from_ext(conn)
            except sqlite3.OperationalError:
                pass
        sticker_db = _find_ios_db(self.wa_db_path, "Sticker.sqlite", self.output_root)
        if not sticker_db:
            sticker_db = _find_ios_db(self.wa_db_path, "Stickers/Sticker.sqlite", self.output_root)
        if sticker_db:
            try:
                conn.execute("ATTACH DATABASE ? AS sticker_db", (str(sticker_db),))
            except sqlite3.OperationalError:
                pass

    def _enrich_ios_contacts_from_ext(self, conn: sqlite3.Connection) -> None:
        """Merge LID/PN/push-name mappings from ExtChatDatabase.sqlite contact_metadata."""
        has_cm = bool(
            conn.execute(
                "SELECT 1 FROM ext.sqlite_master WHERE type='table' AND name='contact_metadata'"
            ).fetchone()
        )
        if not has_cm:
            return
        cm_cols = {r[1] for r in conn.execute("PRAGMA ext.table_info(contact_metadata)").fetchall()}
        if not {"contact_lid", "contact_pn"}.issubset(cm_cols):
            return
        push_expr = "NULLIF(contact_push_name, '')" if "contact_push_name" in cm_cols else "NULL"
        conn.execute(
            f"""
            INSERT INTO _ios_contacts (jid, full_name, phone_number)
            SELECT
                CASE
                    WHEN INSTR(contact_lid, '@') > 0 THEN contact_lid
                    ELSE contact_lid || '@lid'
                END,
                {push_expr},
                CASE
                    WHEN contact_pn IS NOT NULL AND contact_pn != ''
                    THEN CASE
                        WHEN INSTR(contact_pn, '@') > 0
                        THEN SUBSTR(contact_pn, 1, INSTR(contact_pn, '@') - 1)
                        ELSE contact_pn
                    END
                END
            FROM ext.contact_metadata
            WHERE contact_lid IS NOT NULL AND contact_lid != ''
            ON CONFLICT(jid) DO UPDATE SET
                full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """
        )
        conn.execute(
            f"""
            INSERT INTO _ios_contacts (jid, full_name, phone_number)
            SELECT
                CASE
                    WHEN INSTR(contact_pn, '@') > 0 THEN contact_pn
                    ELSE contact_pn || '@s.whatsapp.net'
                END,
                {push_expr},
                CASE
                    WHEN INSTR(contact_pn, '@') > 0
                    THEN SUBSTR(contact_pn, 1, INSTR(contact_pn, '@') - 1)
                    ELSE contact_pn
                END
            FROM ext.contact_metadata
            WHERE contact_pn IS NOT NULL AND contact_pn != ''
            ON CONFLICT(jid) DO UPDATE SET
                full_name = COALESCE(NULLIF(_ios_contacts.full_name, ''), excluded.full_name),
                phone_number = COALESCE(_ios_contacts.phone_number, excluded.phone_number)
            """
        )
        # Propagate existing ContactsV2 full_name from PN row to newly linked LID row
        conn.execute(
            """
            UPDATE _ios_contacts
            SET full_name = (
                SELECT p.full_name FROM _ios_contacts p
                WHERE p.jid = (_ios_contacts.phone_number || '@s.whatsapp.net')
                  AND p.full_name IS NOT NULL AND p.full_name != '' AND p.full_name NOT LIKE '+%'
                LIMIT 1
            )
            WHERE (full_name IS NULL OR full_name = '' OR full_name LIKE '+%')
              AND phone_number IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM _ios_contacts p
                  WHERE p.jid = (_ios_contacts.phone_number || '@s.whatsapp.net')
                    AND p.full_name IS NOT NULL AND p.full_name != '' AND p.full_name NOT LIKE '+%'
              )
            """
        )

    def get_preserved(self) -> sqlite3.Connection | None:
        """Return thread-local read-only connection to preserved_messages.db, if present."""
        if self.preserved_db_path is None or not self.preserved_db_path.exists():
            return None
        conn = getattr(self.wa_local, "pres_conn", None)
        if conn is None:
            conn = sqlite3.connect(
                f"file:{self.preserved_db_path.resolve().as_posix()}?mode=ro",
                uri=True,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA cache_size = -32000")
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.execute("PRAGMA mmap_size = 268435456")
            self.wa_local.pres_conn = conn
        return conn

    def close_wa_conn(self, exc: BaseException | None) -> None:
        """Commit (or roll back on error) thread-local SQLite connections on Flask appcontext teardown."""
        if self.source_type is not None:
            conn = getattr(self.wa_local, "conn", None)
            if conn is not None:
                try:
                    conn.commit()
                except sqlite3.Error:
                    pass
        pres_conn = getattr(self.wa_local, "pres_conn", None)
        if pres_conn is not None:
            try:
                pres_conn.commit()
            except sqlite3.Error:
                pass
        for attr in ("cache_conn", "archive_conn"):
            t_conn = getattr(self.wa_local, attr, None)
            if t_conn is not None and t_conn.in_transaction:
                try:
                    if exc is not None:
                        t_conn.rollback()
                    else:
                        t_conn.commit()
                except sqlite3.Error:
                    pass
        if threading.get_ident() == self._owner_tid:
            for owner_conn in (self.cache_conn, self.archive_conn):
                if owner_conn is not None and owner_conn.in_transaction:
                    try:
                        if exc is not None:
                            owner_conn.rollback()
                        else:
                            owner_conn.commit()
                    except sqlite3.Error:
                        pass

    def close_thread_conns(self) -> None:
        """Close and clear all thread-local SQLite connections opened on the current thread."""
        for attr in ("conn", "pres_conn", "cache_conn", "archive_conn"):
            t_conn = getattr(self.wa_local, attr, None)
            if t_conn is None:
                continue
            setattr(self.wa_local, attr, None)
            try:
                if t_conn.in_transaction:
                    t_conn.rollback()
            except sqlite3.Error:
                pass
            try:
                t_conn.close()
            except sqlite3.Error:
                pass
        if hasattr(self.wa_local, "contacts_gen"):
            delattr(self.wa_local, "contacts_gen")

    def get_cache(self) -> sqlite3.Connection:
        """Return thread-local FTS/preference cache DB connection."""
        if threading.get_ident() == self._owner_tid or not self.cache_db_path.is_file():
            return self.cache_conn
        conn = getattr(self.wa_local, "cache_conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.cache_db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA cache_size = -8000")
            self.wa_local.cache_conn = conn
        return conn

    def get_archive(self) -> sqlite3.Connection:
        """Return thread-local `.wa_media_archiver.db` connection."""
        if threading.get_ident() == self._owner_tid or not self.archive_db_path.is_file():
            return self.archive_conn
        conn = getattr(self.wa_local, "archive_conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.archive_db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            self.wa_local.archive_conn = conn
        return conn


def get_viewer_context() -> ViewerContext:
    """Return the active `ViewerContext` stored on the current Flask application."""
    from flask import current_app

    return current_app.extensions["viewer"]


def get_app_viewer_context(app: Flask) -> ViewerContext:
    """Return the `ViewerContext` stored on an explicit Flask application instance."""
    return app.extensions["viewer"]

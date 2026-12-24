"""Constants, exceptions, dataclasses, and text/JID normalization for ``wab_helper.wa_web``."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LEVELDB_FOOTER_MAGIC = b"\x57\xfb\x80\x8b\x24\x75\x47\xdb"
IDB_ORIGIN_PREFIX = "https_web.whatsapp.com_0.indexeddb.leveldb"
GECKO_ORIGIN_DIR = "https+++web.whatsapp.com"
TARGET_DB_NAME = "model-storage"
TARGET_STORE_NAMES = ("contact", "verified-business-name", "profile-pic-thumb")
SKIP_PROFILE_DIRS = frozenset({"System Profile", "Guest Profile", "Snapshot"})
MILLISECONDS_THRESHOLD = 10_000_000_000

BLOCKFILE_INDEX_MAGIC = 0xC103CAC3
BLOCKFILE_DATA_HEADER_SIZE = 8192
BLOCKFILE_ENTRY_SIZE = 256
BLOCKFILE_BLOCK_SIZES: dict[int, int] = {1: 36, 2: 256, 3: 1024, 4: 4096}
SIMPLECACHE_INITIAL_MAGIC = 0xFCFB6D1BA7725C30
SIMPLECACHE_FINAL_MAGIC = 0xF4FA6F45970D41D8
SIMPLECACHE_FLAG_HAS_KEY_SHA256 = 1 << 1
MAX_AVATAR_BYTES = 16 * 1024 * 1024
MAX_SSV_DEPTH = 256
MAX_SIMPLE_CACHE_KEY_BYTES = 65536
CACHE2_CHUNK_SIZE = 262144
CACHE2_MAX_KEY_BYTES = 65536
CACHE2_MAX_FILE_BYTES = MAX_AVATAR_BYTES + 1024 * 1024

SCTAG_FLOAT_MAX = 0xFFF00000
SCTAG_HEADER = 0xFFF10000
SCTAG_NULL = 0xFFFF0000
SCTAG_UNDEFINED = 0xFFFF0001
SCTAG_BOOLEAN = 0xFFFF0002
SCTAG_INT32 = 0xFFFF0003
SCTAG_STRING = 0xFFFF0004
SCTAG_DATE_OBJECT = 0xFFFF0005
SCTAG_REGEXP_OBJECT = 0xFFFF0006
SCTAG_ARRAY_OBJECT = 0xFFFF0007
SCTAG_OBJECT_OBJECT = 0xFFFF0008
SCTAG_ARRAY_BUFFER_OBJECT = 0xFFFF0009
SCTAG_BOOLEAN_OBJECT = 0xFFFF000A
SCTAG_NUMBER_OBJECT = 0xFFFF000B
SCTAG_STRING_OBJECT = 0xFFFF000C
SCTAG_BACK_REFERENCE_OBJECT = 0xFFFF000D
SCTAG_END_OF_KEYS = 0xFFFF0013

_T61_PATH_RE = re.compile(r"(/v/t61\.[^?\s\x00]+)")

_SENTINEL_UNDEFINED = object()
_SENTINEL_HOLE = object()


class ExporterError(RuntimeError):
    """Base exception for recoverable exporter failures."""


class BrowserLockedError(ExporterError):
    """Raised when the selected browser profile holds an active lock."""


class LevelDBParseError(ExporterError):
    """Raised when LevelDB files or manifests cannot be parsed cleanly."""


class GeckoParseError(ExporterError):
    """Raised when Firefox IndexedDB SQLite or StructuredClone data cannot be parsed cleanly."""


@dataclass(frozen=True)
class BrowserSpec:
    """Chromium browser definition across desktop operating systems."""

    name: str
    windows_paths: tuple[str, ...]
    macos_paths: tuple[str, ...]
    linux_paths: tuple[str, ...]
    flatpak_paths: tuple[str, ...]
    snap_paths: tuple[str, ...]
    macos_cache_subpath: str
    linux_cache_subpath: str


@dataclass(frozen=True)
class DiscoveredProfile:
    """Discovered browser profile containing WhatsApp Web IndexedDB data."""

    browser_name: str
    user_data_dir: Path
    profile_dir: Path
    profile_folder: str
    profile_display_name: str
    leveldb_dir: Path
    cache_dirs: tuple[Path, ...]
    is_locked: bool
    lock_reason: str
    wa_phone: str | None = None
    wa_pushname: str | None = None
    browser_account_email: str | None = None
    last_active_ts: float | None = None
    storage_size_bytes: int | None = None
    engine: str = "chromium"


BROWSER_SPECS: tuple[BrowserSpec, ...] = (
    BrowserSpec(
        name="Chrome",
        windows_paths=("AppData/Local/Google/Chrome/User Data",),
        macos_paths=("Library/Application Support/Google/Chrome",),
        linux_paths=(".config/google-chrome",),
        flatpak_paths=(".var/app/com.google.Chrome/config/google-chrome",),
        snap_paths=(),
        macos_cache_subpath="Google/Chrome",
        linux_cache_subpath="google-chrome",
    ),
    BrowserSpec(
        name="Chrome Beta",
        windows_paths=("AppData/Local/Google/Chrome Beta/User Data",),
        macos_paths=("Library/Application Support/Google/Chrome Beta",),
        linux_paths=(".config/google-chrome-beta",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Google/Chrome Beta",
        linux_cache_subpath="google-chrome-beta",
    ),
    BrowserSpec(
        name="Microsoft Edge",
        windows_paths=("AppData/Local/Microsoft/Edge/User Data",),
        macos_paths=("Library/Application Support/Microsoft Edge",),
        linux_paths=(".config/microsoft-edge",),
        flatpak_paths=(".var/app/com.microsoft.Edge/config/microsoft-edge",),
        snap_paths=(),
        macos_cache_subpath="Microsoft Edge",
        linux_cache_subpath="microsoft-edge",
    ),
    BrowserSpec(
        name="Chromium",
        windows_paths=("AppData/Local/Chromium/User Data",),
        macos_paths=("Library/Application Support/Chromium",),
        linux_paths=(".config/chromium",),
        flatpak_paths=(".var/app/org.chromium.Chromium/config/chromium",),
        snap_paths=("snap/chromium/common/chromium",),
        macos_cache_subpath="Chromium",
        linux_cache_subpath="chromium",
    ),
    BrowserSpec(
        name="Brave",
        windows_paths=("AppData/Local/BraveSoftware/Brave-Browser/User Data",),
        macos_paths=("Library/Application Support/BraveSoftware/Brave-Browser",),
        linux_paths=(".config/BraveSoftware/Brave-Browser",),
        flatpak_paths=(".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",),
        snap_paths=("snap/brave/current/.config/BraveSoftware/Brave-Browser",),
        macos_cache_subpath="BraveSoftware/Brave-Browser",
        linux_cache_subpath="BraveSoftware/Brave-Browser",
    ),
    BrowserSpec(
        name="Vivaldi",
        windows_paths=("AppData/Local/Vivaldi/User Data",),
        macos_paths=("Library/Application Support/Vivaldi",),
        linux_paths=(".config/vivaldi",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Vivaldi",
        linux_cache_subpath="vivaldi",
    ),
    BrowserSpec(
        name="Opera",
        windows_paths=("AppData/Roaming/Opera Software/Opera Stable",),
        macos_paths=("Library/Application Support/com.operasoftware.Opera",),
        linux_paths=(".config/opera",),
        flatpak_paths=(),
        snap_paths=("snap/opera/current/.config/opera",),
        macos_cache_subpath="com.operasoftware.Opera",
        linux_cache_subpath="opera",
    ),
    BrowserSpec(
        name="Opera GX",
        windows_paths=("AppData/Roaming/Opera Software/Opera GX Stable",),
        macos_paths=("Library/Application Support/com.operasoftware.OperaGX",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="com.operasoftware.OperaGX",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="Arc",
        windows_paths=(
            "AppData/Local/Packages/TheBrowserCompany.Arc_*/LocalCache/Local/Arc/User Data",
        ),
        macos_paths=("Library/Application Support/Arc/User Data",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Arc/User Data",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="Yandex",
        windows_paths=("AppData/Local/Yandex/YandexBrowser/User Data",),
        macos_paths=("Library/Application Support/Yandex/YandexBrowser",),
        linux_paths=(".config/yandex-browser",),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Yandex/YandexBrowser",
        linux_cache_subpath="yandex-browser",
    ),
    BrowserSpec(
        name="CocCoc",
        windows_paths=("AppData/Local/CocCoc/Browser/User Data",),
        macos_paths=("Library/Application Support/Coccoc",),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="Coccoc",
        linux_cache_subpath="",
    ),
    BrowserSpec(
        name="DuckDuckGo",
        windows_paths=("AppData/Local/Packages/DuckDuckGo.DesktopBrowser_*/LocalState/EBWebView",),
        macos_paths=(),
        linux_paths=(),
        flatpak_paths=(),
        snap_paths=(),
        macos_cache_subpath="",
        linux_cache_subpath="",
    ),
)


FIREFOX_SPECS: tuple[BrowserSpec, ...] = (
    BrowserSpec(
        name="Firefox",
        windows_paths=("AppData/Roaming/Mozilla/Firefox/Profiles",),
        macos_paths=("Library/Application Support/Firefox/Profiles",),
        linux_paths=(".mozilla/firefox",),
        flatpak_paths=(".var/app/org.mozilla.firefox/.mozilla/firefox",),
        snap_paths=("snap/firefox/common/.mozilla/firefox",),
        macos_cache_subpath="Firefox/Profiles",
        linux_cache_subpath="mozilla/firefox",
    ),
)


def normalize_os_name(sys_platform: str) -> str:
    """Normalize sys.platform into 'windows', 'macos', or 'linux'."""
    low = sys_platform.lower()
    if low.startswith("win"):
        return "windows"
    if low == "darwin":
        return "macos"
    return "linux"


def clean_text(raw: Any) -> str | None:
    """Normalize text strings by removing surrogates/NUL bytes and trimming."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.replace("\x00", "")
    # Strip unpaired UTF-16 surrogates and C0 control chars except whitespace.
    cleaned = "".join(
        ch
        for ch in cleaned
        if not (0xD800 <= ord(ch) <= 0xDFFF) and (ch in ("\t", "\n", "\r") or ord(ch) >= 0x20)
    ).strip()
    return cleaned if cleaned else None


def normalize_timestamp_ms(raw: Any) -> int | None:
    """Normalize WhatsApp Web Unix timestamps to 13-digit milliseconds (reject <= 0 sentinels)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            num = float(stripped)
        except ValueError:
            return None
    elif isinstance(raw, (int, float)):
        num = float(raw)
    else:
        return None

    if not math.isfinite(num) or num <= 0:
        return None
    if num < MILLISECONDS_THRESHOLD:
        return int(round(num * 1000))
    return int(round(num))


def canonicalize_jid(raw: Any) -> tuple[str, str] | None:
    """Canonicalize WhatsApp Web JID/ID into ('contact', digits), ('lid', lid), or ('group', jid)."""
    if not isinstance(raw, str):
        return None
    jid = raw.strip()
    if not jid:
        return None
    low = jid.lower()
    if low.endswith("@g.us"):
        return ("group", low)
    if low.endswith("@lid"):
        return ("lid", low)
    if low.endswith("@c.us") or low.endswith("@s.whatsapp.net"):
        user_part = jid.split("@", 1)[0]
        user_part = user_part.split(":", 1)[0]
        digits = re.sub(r"\D+", "", user_part)
        if len(digits) >= 4:
            return ("contact", digits)
        return None
    if "@" not in low:
        digits = re.sub(r"\D+", "", low.split(":", 1)[0])
        if len(digits) >= 4:
            return ("contact", digits)
    return None


def extract_phone_from_wid(raw_wid: str | None) -> str | None:
    """Extract formatted E.164 phone number from a WhatsApp Web WID string."""
    if not raw_wid:
        return None
    local_part = raw_wid.split("@", 1)[0]
    digits = local_part.split(":", 1)[0].strip()
    if digits.isdigit() and len(digits) >= 7:
        return f"+{digits}"
    return None


def pid_is_alive(pid: int, ignore_other_uid: bool) -> bool:
    """Check whether a POSIX PID currently exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # When user_data_dir is owned by the current user, a root-owned host PID
        # (such as Flatpak/Snap PID namespace collision on PID 2) is not our browser.
        return not ignore_other_uid
    except OSError:
        return True
    return True

"""Interactive macOS helper to materialize and collect WhatsApp iOS E2E iCloud backups.

This module uses Python 3.11+ standard library modules only, so it can be run either
as ``wab-helper icloud-backup`` from an installed environment or via the standalone
``wab-helper.pyz`` zipapp on macOS without external dependencies.
"""

from __future__ import annotations

import hashlib
import json
import plistlib
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from wab_helper import format_bytes, get_version

_COPY_CHUNK_SIZE = 1024 * 1024  # 1 MiB
_POLL_INTERVAL_SECONDS = 2.0
_STALL_TIMEOUT_SECONDS = 180.0
_INVENTORY_FILENAME = "collection_inventory.json"
_IGNORED_NAMES = {".DS_Store"}


class HelperError(RuntimeError):
    """Actionable failure during iCloud backup discovery, download, or collection."""


@dataclass(frozen=True)
class PlaceholderInfo:
    """Metadata parsed from a macOS ``.icloud`` placeholder file."""

    placeholder_path: Path
    logical_name: str
    expected_size: int | None
    mtime: float


@dataclass(frozen=True)
class BackupCandidate:
    """Discovered WhatsApp iOS E2E backup folder in iCloud Drive."""

    container_name: str
    app_label: str
    account_name: str
    backup_dir: Path
    materialized_files: tuple[Path, ...]
    placeholders: tuple[PlaceholderInfo, ...]
    estimated_date: datetime | None
    date_source: str
    estimated_bytes: int


@dataclass(frozen=True)
class FileSnapshot:
    """Point-in-time file metadata used to detect mid-copy source changes."""

    name: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class CollectedFile:
    """Verified file entry written to ``collection_inventory.json``."""

    name: str
    size: int
    sha256: str


def _get_version() -> str | None:
    return get_version()


def format_header() -> str:
    """Return the standard WhatsApp Backup Tools banner for the helper."""
    version = _get_version()
    if version:
        return f"=== WhatsApp Backup Tools - iOS iCloud Helper v{version} ==="
    return "=== WhatsApp Backup Tools - iOS iCloud Helper ==="


def ensure_macos(platform: str) -> None:
    """Fail loudly when invoked outside macOS."""
    if platform != "darwin":
        raise HelperError(
            "This helper only runs on macOS (detected platform: "
            f"'{platform}').\n"
            "  Run it on a Mac signed into the Apple Account that owns the "
            "WhatsApp iCloud backup, then copy the collected folder to your "
            "archiving machine if needed."
        )


def is_ignored_entry(name: str) -> bool:
    """Return True for macOS metadata files that must not be collected."""
    return name in _IGNORED_NAMES or name.startswith("._")


def is_icloud_placeholder(name: str) -> bool:
    """Return True for iCloud placeholder filenames (excluding AppleDouble ``._*``)."""
    return name.endswith(".icloud") and not name.startswith("._")


def _derive_logical_name_from_placeholder(filename: str) -> str:
    if filename.startswith(".") and filename.endswith(".icloud"):
        return filename[1:-7]
    if filename.endswith(".icloud"):
        return filename[:-7]
    return filename


def parse_icloud_placeholder(path: Path) -> PlaceholderInfo:
    """Parse a binary-plist ``.icloud`` placeholder for its logical name and size."""
    stat_res = path.stat()
    logical_name = _derive_logical_name_from_placeholder(path.name)
    expected_size: int | None = None

    try:
        with path.open("rb") as handle:
            plist_data = plistlib.load(handle)
        if isinstance(plist_data, dict):
            raw_name = plist_data.get("NSURLNameKey")
            if isinstance(raw_name, str) and raw_name:
                logical_name = raw_name
            raw_size = plist_data.get("NSURLFileSizeKey")
            if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0:
                expected_size = raw_size
    except FileNotFoundError:
        raise
    except (plistlib.InvalidFileException, OSError, ValueError):
        pass

    return PlaceholderInfo(
        placeholder_path=path,
        logical_name=logical_name,
        expected_size=expected_size,
        mtime=stat_res.st_mtime,
    )


def _classify_app_label(container_name: str) -> str:
    lowered = container_name.lower()
    if "smb" in lowered or "business" in lowered or "w4b" in lowered:
        return "WhatsApp Business"
    return "WhatsApp"


def _estimate_backup_date(
    backup_dir: Path,
    placeholders: list[PlaceholderInfo],
) -> tuple[datetime | None, str]:
    backup_plist = backup_dir / "Backup.plist"
    if backup_plist.is_file():
        try:
            with backup_plist.open("rb") as handle:
                data = plistlib.load(handle)
            if isinstance(data, dict):
                plist_date = data.get("Date")
                if isinstance(plist_date, datetime):
                    if plist_date.tzinfo is None:
                        return plist_date.replace(tzinfo=UTC).astimezone(), "Backup.plist"
                    return plist_date.astimezone(), "Backup.plist"
        except (plistlib.InvalidFileException, OSError, ValueError):
            pass

    chat_storage = backup_dir / "ChatStorage.sqlite.enc"
    if chat_storage.is_file():
        mtime = chat_storage.stat().st_mtime
        return datetime.fromtimestamp(mtime).astimezone(), "ChatStorage.sqlite.enc"

    for placeholder in placeholders:
        if placeholder.logical_name == "ChatStorage.sqlite.enc":
            return (
                datetime.fromtimestamp(placeholder.mtime).astimezone(),
                "ChatStorage.sqlite.enc (iCloud placeholder)",
            )

    return None, "unknown"


def _inspect_backup_dir(
    container_name: str,
    account_name: str,
    backup_dir: Path,
) -> BackupCandidate | None:
    if not backup_dir.is_dir():
        return None

    materialized: list[Path] = []
    placeholders: list[PlaceholderInfo] = []
    estimated_bytes = 0

    try:
        entries = sorted(backup_dir.iterdir(), key=lambda p: p.name)
    except PermissionError as exc:
        raise HelperError(
            f"Permission denied reading WhatsApp backup folder: {backup_dir}\n"
            "  Grant Terminal access in System Settings -> Privacy & Security -> "
            "Full Disk Access, then retry."
        ) from exc

    for entry in entries:
        try:
            if is_ignored_entry(entry.name) or not entry.is_file():
                continue
            if is_icloud_placeholder(entry.name):
                info = parse_icloud_placeholder(entry)
                placeholders.append(info)
                if info.expected_size is not None:
                    estimated_bytes += info.expected_size
            else:
                size = entry.stat().st_size
                materialized.append(entry)
                estimated_bytes += size
        except FileNotFoundError:
            continue

    has_chat_storage = any(p.name == "ChatStorage.sqlite.enc" for p in materialized) or any(
        ph.logical_name == "ChatStorage.sqlite.enc" for ph in placeholders
    )
    if not has_chat_storage:
        return None

    estimated_date, date_source = _estimate_backup_date(backup_dir, placeholders)
    return BackupCandidate(
        container_name=container_name,
        app_label=_classify_app_label(container_name),
        account_name=account_name,
        backup_dir=backup_dir,
        materialized_files=tuple(materialized),
        placeholders=tuple(placeholders),
        estimated_date=estimated_date,
        date_source=date_source,
        estimated_bytes=estimated_bytes,
    )


def discover_backups(mobile_docs_root: Path) -> list[BackupCandidate]:
    """Discover WhatsApp E2E backup folders under ``~/Library/Mobile Documents``."""
    if not mobile_docs_root.exists():
        raise HelperError(
            f"iCloud Drive folder not found at: {mobile_docs_root}\n"
            "  Ensure iCloud Drive is enabled on this Mac and signed into the "
            "Apple Account that owns the WhatsApp backup."
        )

    try:
        containers = sorted(mobile_docs_root.iterdir(), key=lambda p: p.name)
    except PermissionError as exc:
        raise HelperError(
            f"Permission denied reading iCloud Drive folder: {mobile_docs_root}\n"
            "  Grant Terminal access in System Settings -> Privacy & Security -> "
            "Full Disk Access (or Files and Folders), then retry."
        ) from exc

    candidates: list[BackupCandidate] = []
    for container in containers:
        if not container.is_dir() or "whatsapp" not in container.name.lower():
            continue
        accounts_dir = container / "Accounts"
        if not accounts_dir.is_dir():
            continue
        try:
            account_dirs = sorted(accounts_dir.iterdir(), key=lambda p: p.name)
        except PermissionError as exc:
            raise HelperError(
                f"Permission denied reading WhatsApp container: {accounts_dir}\n"
                "  Grant Terminal access in System Settings -> Privacy & Security -> "
                "Full Disk Access, then retry."
            ) from exc

        for account_dir in account_dirs:
            if not account_dir.is_dir():
                continue
            candidate = _inspect_backup_dir(
                container.name,
                account_dir.name,
                account_dir / "backup",
            )
            if candidate is not None:
                candidates.append(candidate)

    return candidates


def _format_candidate_date(candidate: BackupCandidate) -> str:
    if candidate.estimated_date is None:
        return "Unknown"
    return (
        f"{candidate.estimated_date.strftime('%Y-%m-%d %H:%M:%S %Z')} (via {candidate.date_source})"
    )


def select_candidate(
    candidates: list[BackupCandidate],
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> BackupCandidate:
    """Return the single candidate or prompt the user when multiple backups exist."""
    if not candidates:
        raise HelperError(
            "No WhatsApp iOS E2E backups were found in iCloud Drive.\n"
            "  Verify that:\n"
            "  1. iCloud Drive is enabled on this Mac with the right Apple Account.\n"
            "  2. End-to-end encrypted backup is enabled in WhatsApp on your iPhone.\n"
            "  3. At least one backup has finished uploading to iCloud."
        )

    if len(candidates) == 1:
        return candidates[0]

    output_fn(f"Found {len(candidates)} WhatsApp iCloud backups:")
    for idx, cand in enumerate(candidates, 1):
        output_fn(f"  [{idx}] {cand.app_label} (Account: {cand.account_name})")
        output_fn(f"      Path: {cand.backup_dir}")
        output_fn(f"      Estimated date: {_format_candidate_date(cand)}")
        output_fn(
            f"      Estimated size: {format_bytes(cand.estimated_bytes)} "
            f"({len(cand.materialized_files)} local, {len(cand.placeholders)} in iCloud)"
        )

    while True:
        choice = input_fn(f"Select backup [1-{len(candidates)}]: ").strip()
        if choice.isascii() and choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(candidates):
                return candidates[idx - 1]
        output_fn(f"Please enter a number between 1 and {len(candidates)}.")


def check_free_space(target_path: Path, required_bytes: int, label: str) -> None:
    """Raise HelperError if the target volume has less free space than required."""
    if required_bytes <= 0:
        return
    probe = target_path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free_bytes = shutil.disk_usage(probe).free
    if free_bytes < required_bytes:
        raise HelperError(
            f"Insufficient free disk space on {label} ({probe}).\n"
            f"  Required: ~{format_bytes(required_bytes)}\n"
            f"  Available: {format_bytes(free_bytes)}"
        )


def _scan_materialization_state(
    backup_dir: Path,
    expected_sizes: dict[str, int | None],
) -> tuple[list[PlaceholderInfo], int, int, int]:
    remaining_placeholders: list[PlaceholderInfo] = []
    ready_files = 0
    ready_bytes = 0
    in_progress_bytes = 0

    for entry in sorted(backup_dir.iterdir(), key=lambda p: p.name):
        try:
            if is_ignored_entry(entry.name) or not entry.is_file():
                continue
            if is_icloud_placeholder(entry.name):
                remaining_placeholders.append(parse_icloud_placeholder(entry))
            else:
                stat_res = entry.stat()
                size = stat_res.st_size
                expected = expected_sizes.get(entry.name)
                if expected is not None and size < expected:
                    in_progress_bytes += size
                    remaining_placeholders.append(
                        PlaceholderInfo(
                            placeholder_path=entry,
                            logical_name=entry.name,
                            expected_size=expected,
                            mtime=stat_res.st_mtime,
                        )
                    )
                else:
                    ready_files += 1
                    ready_bytes += size
        except FileNotFoundError:
            continue

    return remaining_placeholders, ready_files, ready_bytes, in_progress_bytes


def trigger_brctl_download(placeholder_path: Path) -> None:
    """Invoke macOS ``brctl download`` on a single ``.icloud`` placeholder."""
    try:
        subprocess.run(
            ["brctl", "download", str(placeholder_path)],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise HelperError(
            "macOS 'brctl' command was not found.\n"
            "  Ensure you are running on macOS with iCloud Drive support."
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise HelperError(
            f"brctl download failed for '{placeholder_path}': {stderr or exc}"
        ) from exc


def materialize_backup(
    candidate: BackupCandidate,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    poll_interval: float,
    stall_timeout: float,
) -> list[FileSnapshot]:
    """Download any ``.icloud`` placeholders and return a snapshot of all payloads."""
    backup_dir = candidate.backup_dir
    expected_sizes: dict[str, int | None] = {
        ph.logical_name: ph.expected_size for ph in candidate.placeholders
    }
    for path in candidate.materialized_files:
        try:
            expected_sizes[path.name] = path.stat().st_size
        except FileNotFoundError:
            expected_sizes.setdefault(path.name, None)

    initial_placeholders: list[PlaceholderInfo] = []
    for entry in sorted(backup_dir.iterdir(), key=lambda p: p.name):
        try:
            if entry.is_file() and is_icloud_placeholder(entry.name):
                initial_placeholders.append(parse_icloud_placeholder(entry))
        except FileNotFoundError:
            continue

    if not initial_placeholders:
        output_fn("[2/4] All backup files are already downloaded locally.")
    else:
        output_fn(f"[2/4] Downloading {len(initial_placeholders)} iCloud placeholder(s)...")
        for placeholder in initial_placeholders:
            trigger_brctl_download(placeholder.placeholder_path)

        total_files = len(candidate.materialized_files) + len(initial_placeholders)
        total_expected = candidate.estimated_bytes
        last_progress_time = time.monotonic()
        last_signature: tuple[int, int, int] | None = None

        while True:
            remaining, ready_files, ready_bytes, in_progress_bytes = _scan_materialization_state(
                backup_dir,
                expected_sizes,
            )
            current_signature = (len(remaining), ready_bytes, in_progress_bytes)
            if current_signature != last_signature:
                last_progress_time = time.monotonic()
                last_signature = current_signature
                total_label = format_bytes(total_expected) if total_expected > 0 else "unknown"
                output_fn(
                    f"  [{ready_files}/{total_files} files ready | "
                    f"{format_bytes(ready_bytes + in_progress_bytes)} / {total_label}]"
                )

            if not remaining:
                break

            if time.monotonic() - last_progress_time >= stall_timeout:
                output_fn(
                    "  Download appears stalled (no progress for "
                    f"{int(stall_timeout // 60)} min; {len(remaining)} file(s) remaining)."
                )
                reply = input_fn("  Continue waiting? [Y/n]: ").strip().lower()
                if reply in ("n", "no"):
                    raise HelperError(
                        "iCloud download aborted by user while waiting for "
                        f"{len(remaining)} remaining file(s)."
                    )
                last_progress_time = time.monotonic()

            time.sleep(poll_interval)

    return snapshot_backup_dir(backup_dir)


def snapshot_backup_dir(backup_dir: Path) -> list[FileSnapshot]:
    """Capture ``(name, size, mtime_ns)`` for all payload files in ``backup_dir``."""
    snapshots: list[FileSnapshot] = []
    for entry in sorted(backup_dir.iterdir(), key=lambda p: p.name):
        if is_ignored_entry(entry.name) or not entry.is_file():
            continue
        if is_icloud_placeholder(entry.name):
            raise HelperError(f"Incomplete iCloud placeholder remains after download: {entry}")
        stat_res = entry.stat()
        snapshots.append(
            FileSnapshot(name=entry.name, size=stat_res.st_size, mtime_ns=stat_res.st_mtime_ns)
        )
    if not any(snap.name == "ChatStorage.sqlite.enc" for snap in snapshots):
        raise HelperError(
            f"ChatStorage.sqlite.enc is missing from '{backup_dir}' after materialization."
        )
    return snapshots


def default_output_dir(candidate: BackupCandidate, multiple_found: bool) -> Path:
    """Return the default destination directory in the user's home folder."""
    if multiple_found:
        safe_account = candidate.account_name.replace("/", "_").replace("\\", "_")
        return Path.home() / f"WhatsApp-iOS-E2E-Backup-{safe_account}"
    return Path.home() / "WhatsApp-iOS-E2E-Backup"


def prompt_output_dir(
    default_dir: Path,
    required_bytes: int,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> Path:
    """Prompt for the destination folder, accepting the default on Enter."""
    while True:
        raw = input_fn(f"Output folder [{default_dir}]: ").strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1].strip()
        chosen = Path(raw).expanduser() if raw else default_dir
        if chosen.exists():
            if not chosen.is_dir():
                output_fn(f"'{chosen}' exists and is not a directory. Please choose another path.")
                continue
            if any(chosen.iterdir()):
                output_fn(
                    f"'{chosen}' already exists and is not empty. Please choose a fresh folder."
                )
                continue
        try:
            check_free_space(chosen, required_bytes, "destination volume")
        except HelperError as exc:
            output_fn(str(exc))
            continue
        return chosen


def _copy_file_with_sha256(src: Path, dst: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    bytes_written = 0
    with src.open("rb") as src_handle, dst.open("wb") as dst_handle:
        while True:
            chunk = src_handle.read(_COPY_CHUNK_SIZE)
            if not chunk:
                break
            dst_handle.write(chunk)
            digest.update(chunk)
            bytes_written += len(chunk)
    shutil.copystat(src, dst)
    return bytes_written, digest.hexdigest()


def copy_and_verify_backup(
    candidate: BackupCandidate,
    snapshots: list[FileSnapshot],
    dest_dir: Path,
    output_fn: Callable[[str], None],
) -> list[CollectedFile]:
    """Copy materialized payloads, detect source changes, and write inventory."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    collected: list[CollectedFile] = []

    for idx, snap in enumerate(snapshots, 1):
        src_path = candidate.backup_dir / snap.name
        dst_path = dest_dir / snap.name
        if not src_path.is_file():
            raise HelperError(
                f"Source file disappeared during copy: {src_path}\n"
                "  iCloud may have started a new backup cycle. Retry once sync finishes."
            )

        try:
            written, sha256 = _copy_file_with_sha256(src_path, dst_path)
            post_stat = src_path.stat()
        except FileNotFoundError as exc:
            raise HelperError(
                f"Source file disappeared during copy: {src_path}\n"
                "  iCloud may have started a new backup cycle. Retry once sync finishes."
            ) from exc
        if post_stat.st_size != snap.size or post_stat.st_mtime_ns != snap.mtime_ns:
            raise HelperError(
                f"Source file changed mid-copy: {src_path}\n"
                "  iCloud may have updated the backup while copying, which can mix "
                "backup generations. Delete the partial output folder and retry."
            )
        if written != snap.size:
            raise HelperError(
                f"Copied byte count mismatch for '{dst_path}': "
                f"expected {snap.size}, wrote {written}."
            )

        collected.append(CollectedFile(name=snap.name, size=written, sha256=sha256))
        output_fn(f"  [{idx}/{len(snapshots)}] {snap.name} ({format_bytes(written)})")

    stray_placeholders = [
        p.name for p in dest_dir.iterdir() if p.is_file() and is_icloud_placeholder(p.name)
    ]
    if stray_placeholders:
        raise HelperError(
            f"Unexpected .icloud placeholder(s) found in destination: {stray_placeholders}"
        )

    inventory = {
        "format_version": 1,
        "collected_at": datetime.now(UTC).isoformat(),
        "source": {
            "app_label": candidate.app_label,
            "container_name": candidate.container_name,
            "account_name": candidate.account_name,
            "backup_dir": str(candidate.backup_dir),
        },
        "total_files": len(collected),
        "total_bytes": sum(item.size for item in collected),
        "files": [
            {"name": item.name, "size": item.size, "sha256": item.sha256} for item in collected
        ],
    }
    inventory_path = dest_dir / _INVENTORY_FILENAME
    inventory_path.write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    return collected


def print_next_steps(
    dest_dir: Path,
    collected: list[CollectedFile],
    output_fn: Callable[[str], None],
) -> None:
    """Print the final collection summary and ``wab-archiver`` usage instructions."""
    total_bytes = sum(item.size for item in collected)
    output_fn("")
    output_fn("[4/4] Collection complete!")
    output_fn(f"  Output folder : {dest_dir}")
    output_fn(f"  Files copied  : {len(collected)} ({format_bytes(total_bytes)})")
    output_fn(f"  Inventory     : {dest_dir / _INVENTORY_FILENAME}")
    output_fn("")
    output_fn("What's next with wab-archiver:")
    output_fn("  1. If you are archiving on another machine (Windows or Linux), copy the")
    output_fn(f"     entire folder '{dest_dir}' as-is.")
    output_fn("  2. Have your 64-character WhatsApp end-to-end encrypted backup key")
    output_fn("     ready for --e2e-key.")
    output_fn("  3. (Optional, recommended for contact names) Have an iTunes/Finder")
    output_fn("     device backup ready for --ios-backup so wab-archiver can extract")
    output_fn("     your iPhone Address Book.")
    output_fn("  4. Run wab-archiver:")
    output_fn(
        f'     wab-archiver --wa-root "{dest_dir}" --e2e-key <64-char-hex-key> '
        '--output "<archive-folder>"'
    )


def run_interactive(
    platform: str,
    mobile_docs_root: Path,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    poll_interval: float,
    stall_timeout: float,
) -> Path:
    """Execute the full interactive 4-step iOS E2E iCloud collection workflow."""
    output_fn(format_header())
    output_fn("")
    ensure_macos(platform)

    stage = "discovery"
    dest_dir: Path | None = None
    try:
        output_fn("[1/4] Scanning iCloud Drive for WhatsApp E2E backups...")
        candidates = discover_backups(mobile_docs_root)
        selected = select_candidate(candidates, input_fn, output_fn)

        output_fn("")
        output_fn(f"Selected backup: {selected.app_label} (Account: {selected.account_name})")
        output_fn(f"  Source path    : {selected.backup_dir}")
        output_fn(f"  Estimated date : {_format_candidate_date(selected)}")
        output_fn(
            f"  Payload files  : {len(selected.materialized_files)} local, "
            f"{len(selected.placeholders)} in iCloud"
        )
        output_fn(f"  Estimated size : {format_bytes(selected.estimated_bytes)}")

        pending_download_bytes = sum(ph.expected_size or 0 for ph in selected.placeholders)
        check_free_space(Path.home(), pending_download_bytes, "home volume")

        confirm = input_fn("Proceed with download and collection? [Y/n]: ").strip().lower()
        if confirm in ("n", "no"):
            raise HelperError("Cancelled by user.")

        stage = "iCloud download"
        output_fn("")
        snapshots = materialize_backup(
            selected,
            input_fn=input_fn,
            output_fn=output_fn,
            poll_interval=poll_interval,
            stall_timeout=stall_timeout,
        )

        stage = "output selection and copy"
        output_fn("")
        output_fn("[3/4] Preparing to copy materialized backup...")
        total_bytes = sum(s.size for s in snapshots)
        default_dest = default_output_dir(selected, multiple_found=len(candidates) > 1)
        dest_dir = prompt_output_dir(default_dest, total_bytes, input_fn, output_fn)

        collected = copy_and_verify_backup(selected, snapshots, dest_dir, output_fn)
        print_next_steps(dest_dir, collected, output_fn)
        return dest_dir
    except (KeyboardInterrupt, EOFError) as exc:
        output_fn("")
        output_fn(f"Interrupted during {stage}.")
        if dest_dir is not None and dest_dir.exists():
            output_fn(
                f"  Partial output folder may exist and is incomplete: {dest_dir}\n"
                "  Delete it before running the helper again."
            )
        if isinstance(exc, EOFError):
            raise HelperError(f"Input stream ended unexpectedly (EOF) during {stage}.") from exc
        raise SystemExit(130) from exc
    except HelperError:
        if dest_dir is not None and dest_dir.exists():
            output_fn(
                f"  Partial output folder may exist and is incomplete: {dest_dir}\n"
                "  Delete it before running the helper again."
            )
        raise


def main() -> int:
    """CLI entry point for ``wab-helper icloud-backup``."""
    try:
        run_interactive(
            platform=sys.platform,
            mobile_docs_root=Path.home() / "Library" / "Mobile Documents",
            input_fn=input,
            output_fn=print,
            poll_interval=_POLL_INTERVAL_SECONDS,
            stall_timeout=_STALL_TIMEOUT_SECONDS,
        )
        return 0
    except HelperError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

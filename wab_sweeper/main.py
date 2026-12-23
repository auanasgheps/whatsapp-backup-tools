"""CLI entry point, subcommand dispatch, and interactive confirmation for wab-sweeper."""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from shared import adb

from .config import SweeperConfig, load_config, render_default_config
from .executor import (
    execute_restore,
    execute_sweep,
    execute_undo_last,
    write_dry_run_skipped_report,
)
from .planner import SweepPlan, list_archive_chats, plan_restore, plan_sweep


def _get_version() -> str:
    try:
        from importlib.metadata import version as _pkg_version

        return _pkg_version("whatsapp-backup-tools")
    except Exception:
        import tomllib

        root = Path(__file__).resolve().parents[1]
        return tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]


def _format_bytes(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


def _setup_logger(log_path: str | None, verbose: bool) -> logging.Logger:
    logger = logging.getLogger("wab_sweeper")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    stream_handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.addHandler(stream_handler)

    if log_path:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(file_handler)

    return logger


def _print_chat_list(archive_dir: str, search: str | None) -> int:
    summaries = list_archive_chats(archive_dir, search)
    header_filter = f' (Filter: "{search}")' if search else ""
    print("=" * 80)
    print(f"MATCHING CHATS IN ARCHIVE{header_filter}")
    print("=" * 80)
    if not summaries:
        print("No matching chats with media found.")
        return 0
    for idx, item in enumerate(summaries, 1):
        kind = "Group" if item.is_group else "Contact"
        print(f"[{idx}] {item.display_name}")
        print(f"    JID         : {item.jid} ({kind})")
        print(f"    Media Count : {item.media_count:,} files")
        print(
            f"    Total Space : {_format_bytes(item.total_bytes)} "
            f"(archived: ~{_format_bytes(item.device_eligible_bytes)} eligible)"
        )
        print("    Config Snippet:")
        print("    --------------------------------------------------")
        print("    [sweep.chat]")
        print(f'    id = "{item.jid}"')
        print(f'    name = "{item.display_name}"')
        print("    --------------------------------------------------")
    return 0


_MEDIA_TYPE_LABELS: dict[str, str] = {
    "image": "Images",
    "video": "Videos",
    "audio": "Audio",
    "voice_note": "Voice Notes",
    "video_note": "Video Notes",
    "document": "Documents",
    "sticker": "Stickers",
}

_SKIP_REASON_LABELS: dict[str, str] = {
    "not_in_archive": "Not in Archive",
    "post_archive_cutoff": "After Archive Cutoff",
    "missing_archive_file": "Missing Archive File",
    "starred_message": "Starred Message",
    "preserved_message_protected": "Preserved Message",
    "shared_with_other_chat": "Shared Across Chats",
    "hash_mismatch": "Hash Mismatch",
}


def _format_summary_label(key: str, labels: dict[str, str]) -> str:
    return labels.get(key) or key.replace("_", " ").title()


def _format_summary_breakdown(
    counts: dict[str, tuple[int, int]], labels: dict[str, str]
) -> list[str]:
    if not counts:
        return []
    labeled = [(_format_summary_label(key, labels), cnt, sz) for key, (cnt, sz) in counts.items()]
    labeled.sort(key=lambda item: item[0])
    col_width = max(20, max(len(label) for label, _, _ in labeled))
    return [
        f"  - {label:<{col_width}}: {cnt:,} files ({_format_bytes(sz)})"
        for label, cnt, sz in labeled
    ]


def _render_sweep_summary(cfg: SweeperConfig, plan: SweepPlan, execute: bool) -> str:
    total_bytes = sum(c.size_bytes for c in plan.candidates)
    skip_bytes = sum(s.file_size_bytes for s in plan.skipped)

    cat_counts: dict[str, tuple[int, int]] = {}
    for c in plan.candidates:
        cnt, sz = cat_counts.get(c.media_type, (0, 0))
        cat_counts[c.media_type] = (cnt + 1, sz + c.size_bytes)

    reason_counts: dict[str, tuple[int, int]] = {}
    for s in plan.skipped:
        cnt, sz = reason_counts.get(s.reason, (0, 0))
        reason_counts[s.reason] = (cnt + 1, sz + s.file_size_bytes)

    scope = (
        f"Single Chat — {cfg.chat.name} ({cfg.chat.jid})"
        if cfg.chat is not None
        else "Global (All Chats)"
    )
    filters = []
    if cfg.older_than:
        filters.append(f"Older than {cfg.older_than}")
    elif cfg.keep_last:
        filters.append(f"Keep last {cfg.keep_last}")
    if cfg.protect_starred:
        filters.append("Protect Starred")
    if cfg.chat is not None:
        filters.append("Sweep Shared" if cfg.chat.sweep_shared else "Protect Shared")
    if not cfg.sweep_preserved:
        filters.append("Protect Preserved")

    mode_label = "READY TO EXECUTE" if execute else "DRY-RUN PREVIEW"
    lines = [
        "=" * 80,
        f"SWEEP EXECUTION SUMMARY ({mode_label})",
        "=" * 80,
        f"Target Scope            : {scope}",
        f"Active Filters          : {' | '.join(filters) if filters else 'Default'}",
        "-" * 80,
        f"ELIGIBLE FOR DELETION   : {len(plan.candidates):,} files ({_format_bytes(total_bytes)})",
    ]
    lines.extend(_format_summary_breakdown(cat_counts, _MEDIA_TYPE_LABELS))
    lines.append("-" * 80)
    lines.append(
        f"PROTECTED / SKIPPED     : {len(plan.skipped):,} files ({_format_bytes(skip_bytes)})"
    )
    lines.extend(_format_summary_breakdown(reason_counts, _SKIP_REASON_LABELS))
    lines.append("=" * 80)
    return "\n".join(lines)


def _confirm_sweep_execution(cfg: SweeperConfig, plan: SweepPlan, yes: bool) -> bool:
    if yes:
        return True
    total_bytes = sum(c.size_bytes for c in plan.candidates)
    required_token = (
        "CONFIRM-SHARED" if (cfg.chat is not None and cfg.chat.sweep_shared) else "CONFIRM"
    )
    if cfg.chat is not None and cfg.chat.sweep_shared:
        shared_chats = sorted(
            {chat for c in plan.candidates for chat in c.shared_chats if chat != cfg.chat.jid}
        )
        if shared_chats:
            print(f"WARNING: Shared media also affects: {', '.join(shared_chats)}")
    prompt = (
        f"Type '{required_token}' to delete {len(plan.candidates):,} files "
        f"({_format_bytes(total_bytes)}) from device (or Ctrl+C to abort): "
    )
    try:
        entered = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return False
    return entered == required_token


def _render_restore_summary(
    cfg: SweeperConfig,
    device_serial: str,
    media_root: str,
    items: list[dict[str, Any]],
    execute: bool,
) -> str:
    total_bytes = sum(int(i["size_bytes"]) for i in items)
    scope = (
        f"Single Chat — {cfg.chat.name} ({cfg.chat.jid})"
        if cfg.chat is not None
        else "Global (All Chats)"
    )
    folder_counts: dict[str, tuple[int, int]] = {}
    prefix = media_root.rstrip("/") + "/"
    for item in items:
        rp = str(item["remote_path"])
        rel = rp[len(prefix) :] if rp.startswith(prefix) else rp
        top_folder = rel.split("/", 1)[0] if "/" in rel else "Other"
        cnt, sz = folder_counts.get(top_folder, (0, 0))
        folder_counts[top_folder] = (cnt + 1, sz + int(item["size_bytes"]))

    mode_label = "READY TO EXECUTE" if execute else "DRY-RUN PREVIEW"
    lines = [
        "=" * 80,
        f"RESTORE EXECUTION SUMMARY ({mode_label})",
        "=" * 80,
        f"Device / Target Root    : {device_serial} -> {media_root}",
        f"Target Scope            : {scope}",
        "-" * 80,
        f"FILES TO RESTORE        : {len(items):,} files ({_format_bytes(total_bytes)})",
    ]
    for folder, (cnt, sz) in sorted(folder_counts.items()):
        lines.append(f"  - {folder:<23}: {cnt:,} files ({_format_bytes(sz)})")
    if items:
        lines.append("-" * 80)
        lines.append("Sample target paths:")
        for item in items[:5]:
            lines.append(f"  * {item['remote_path']}")
        if len(items) > 5:
            lines.append(f"  ... and {len(items) - 5:,} more")
    lines.append("=" * 80)
    return "\n".join(lines)


def _confirm_restore_execution(items: list[dict[str, Any]], yes: bool) -> bool:
    if yes:
        return True
    total_bytes = sum(int(i["size_bytes"]) for i in items)
    prompt = (
        f"Type 'CONFIRM' to push {len(items):,} files "
        f"({_format_bytes(total_bytes)}) to device (or Ctrl+C to abort): "
    )
    try:
        entered = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return False
    return entered == "CONFIRM"


def _confirm_undo_execution(sweep_id: str, candidate_count: int, yes: bool) -> bool:
    if yes:
        return True
    prompt = (
        f"Type 'CONFIRM' to restore {candidate_count:,} file(s) from sweep "
        f"'{sweep_id}' to device (or Ctrl+C to abort): "
    )
    try:
        entered = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return False
    return entered == "CONFIRM"


def _apply_cli_overrides(cfg: SweeperConfig, args: argparse.Namespace) -> SweeperConfig:
    from dataclasses import replace

    device = args.device if getattr(args, "device", None) else cfg.device
    sweep_preserved = cfg.sweep_preserved or bool(getattr(args, "sweep_preserved", False))
    business = True if getattr(args, "business", False) else cfg.business
    chat = cfg.chat
    if chat is not None and getattr(args, "sweep_shared", False):
        chat = replace(chat, sweep_shared=True)

    return replace(
        cfg,
        device=device,
        sweep_preserved=sweep_preserved,
        chat=chat,
        business=business,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wab-sweeper",
        description=(
            "Safely free up Android storage by removing WhatsApp media already verified "
            "in your archive, with full restore and undo support."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"WhatsApp Backup Tools - Sweeper v{_get_version()}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list-chats", help="Discover chats in the archive")
    p_list.add_argument("--archive", required=True, help="Path to archive directory")
    p_list.add_argument("--search", default=None, help="Case-insensitive substring filter")

    p_config = sub.add_parser("config", help="Manage configuration.")
    p_config.add_argument(
        "action",
        choices=["generate"],
        help="generate: write sweeper-example.config.toml to the current working folder.",
    )

    p_sweep = sub.add_parser("sweep", help="Scan and optionally delete archived media from device")
    p_sweep.add_argument("--config", required=True, help="Path to sweeper-config.toml")
    p_sweep.add_argument(
        "--execute", action="store_true", help="Actually delete files (default: dry-run)"
    )
    p_sweep.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation")
    p_sweep.add_argument("--device", default=None, help="Override target ADB device serial")
    p_sweep.add_argument("--sweep-shared", action="store_true", help="Allow sweeping shared media")
    p_sweep.add_argument(
        "--sweep-preserved", action="store_true", help="Allow sweeping preserved media"
    )
    p_sweep.add_argument("--business", action="store_true", help="Target WhatsApp Business")
    p_sweep.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    p_restore = sub.add_parser(
        "restore",
        help="Push missing/filtered archived media back to a connected Android device via ADB",
        description=(
            "Push archived media matching your sweeper config filters back to a connected Android "
            "device via ADB if missing on the phone. For offline local reconstruction of the "
            "full Media/ tree and Databases/msgstore.db without ADB, use 'wab-archiver restore'."
        ),
    )
    p_restore.add_argument("--config", required=True, help="Path to sweeper-config.toml")
    p_restore.add_argument(
        "--execute", action="store_true", help="Actually push files (default: dry-run)"
    )
    p_restore.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation")
    p_restore.add_argument("--device", default=None, help="Override target ADB device serial")
    p_restore.add_argument("--business", action="store_true", help="Target WhatsApp Business")
    p_restore.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    p_undo = sub.add_parser("undo", help="Rollback the most recent sweep run")
    p_undo.add_argument(
        "--last", action="store_true", required=True, help="Undo the most recent sweep"
    )
    p_undo.add_argument("--archive", default=".", help="Path to archive directory")
    p_undo.add_argument(
        "--config", default=None, help="Optional sweeper-config.toml to resolve archive"
    )
    p_undo.add_argument(
        "--execute", action="store_true", help="Actually restore files (default: dry-run)"
    )
    p_undo.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation")
    p_undo.add_argument("--device", default=None, help="Target ADB device serial")
    p_undo.add_argument("--business", action="store_true", help="Target WhatsApp Business")
    p_undo.add_argument(
        "--android-user-id",
        type=int,
        default=None,
        help="Android user ID (default: config value or 0)",
    )
    p_undo.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    return parser


def _generate_config(output_dir: str) -> int:
    dest = os.path.join(output_dir, "sweeper-example.config.toml")
    with open(dest, "w", encoding="utf-8") as f:
        f.write(render_default_config())
    print(f"Written: {dest}")
    print("Rename it to sweeper-config.toml and edit the values to activate it.")
    return 0


def run_cli(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        return _dispatch_cli(parser, args)
    except (
        ValueError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        sqlite3.DatabaseError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def _dispatch_cli(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.command == "list-chats":
        return _print_chat_list(os.path.abspath(args.archive), args.search)

    if args.command == "config":
        return _generate_config(os.getcwd())

    if args.command == "sweep":
        cfg = _apply_cli_overrides(load_config(args.config), args)
        logger = _setup_logger(cfg.log_path, args.verbose)
        if not adb.check_adb(logger):
            return 1
        plan = plan_sweep(cfg, logger)
        do_execute = bool(args.execute)
        print(_render_sweep_summary(cfg, plan, do_execute))

        if not do_execute:
            write_dry_run_skipped_report(cfg.archive_dir, plan)
            if not cfg.dry_run:
                logger.info(
                    "Note: 'dry_run = false' in your config file requires '--execute' on the CLI."
                )
            print("Dry-run complete. Re-run with '--execute' to delete eligible files.")
            return 0

        if not plan.candidates:
            write_dry_run_skipped_report(cfg.archive_dir, plan)
            print("No eligible files to sweep.")
            return 0

        if not _confirm_sweep_execution(cfg, plan, args.yes):
            print("Sweep aborted by user. Zero device mutations performed.")
            return 1

        result = execute_sweep(cfg, plan, logger)
        print(
            f"Sweep '{result['sweep_id']}' complete: "
            f"{result['deleted_count']:,} deleted, {result['failed_count']:,} failed."
        )
        return 0 if result["failed_count"] == 0 else 1

    if args.command == "restore":
        cfg = _apply_cli_overrides(load_config(args.config), args)
        logger = _setup_logger(cfg.log_path, args.verbose)
        if not adb.check_adb(logger):
            return 1
        device_serial, media_root, package_name, items = plan_restore(cfg, logger)
        do_execute = bool(args.execute)
        print(_render_restore_summary(cfg, device_serial, media_root, items, do_execute))
        if not do_execute:
            if not cfg.dry_run:
                logger.info(
                    "Note: 'dry_run = false' in your config file requires '--execute' on the CLI."
                )
            print("Dry-run complete. Re-run with '--execute' to push files to device.")
            return 0
        if not items:
            print("All matching archived files are already present on device.")
            return 0
        if not _confirm_restore_execution(items, args.yes):
            print("Restore aborted by user. Zero device mutations performed.")
            return 1
        result = execute_restore(cfg, device_serial, media_root, package_name, items, logger)
        print(f"Restore '{result['restore_id']}' complete: {result['restored_count']:,} restored.")
        return 0

    if args.command == "undo":
        archive_dir = os.path.abspath(args.archive)
        log_path = None
        android_user_id = args.android_user_id
        preferred_device = args.device
        business_override: bool | None = True if args.business else None
        cfg_dry_run = True
        if args.config:
            cfg = load_config(args.config)
            archive_dir = cfg.archive_dir
            log_path = cfg.log_path
            if android_user_id is None:
                android_user_id = cfg.android_user_id
            preferred_device = preferred_device or cfg.device
            if business_override is None:
                business_override = cfg.business
            cfg_dry_run = cfg.dry_run
        if android_user_id is None:
            android_user_id = 0
        if android_user_id < 0:
            parser.error("--android-user-id must be a non-negative integer.")
        do_execute = bool(args.execute)
        logger = _setup_logger(log_path, args.verbose)
        if not adb.check_adb(logger):
            return 1
        if not do_execute:
            if not cfg_dry_run:
                logger.info(
                    "Note: 'dry_run = false' in your config file requires '--execute' on the CLI."
                )
            result = execute_undo_last(
                archive_dir,
                preferred_device,
                android_user_id,
                logger,
                True,
                business_override=business_override,
            )
            if not result["sweep_id"]:
                print("No undoable sweep found in .wab-sweeper.db.")
                return 0
            print(
                f"[DRY-RUN] Would undo sweep '{result['sweep_id']}': "
                f"{result['candidate_count']:,} file(s) to restore."
            )
            return 0

        preview = execute_undo_last(
            archive_dir,
            preferred_device,
            android_user_id,
            logger,
            True,
            business_override=business_override,
        )
        if not preview["sweep_id"]:
            print("No undoable sweep found in .wab-sweeper.db.")
            return 0
        if preview["candidate_count"] > 0 and not _confirm_undo_execution(
            preview["sweep_id"], preview["candidate_count"], args.yes
        ):
            print("Undo aborted by user. Zero device mutations performed.")
            return 1
        result = execute_undo_last(
            archive_dir,
            preferred_device,
            android_user_id,
            logger,
            False,
            business_override=business_override,
        )
        print(
            f"Undo of sweep '{result['sweep_id']}' complete: "
            f"{result['restored_count']:,} file(s) restored."
        )
        return 0

    return 1


def main() -> int:
    """Console entry point for wab-sweeper."""
    return run_cli(sys.argv[1:])

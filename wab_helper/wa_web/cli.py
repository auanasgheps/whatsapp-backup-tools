"""CLI argument parsing, interactive profile selection, and entrypoint for ``wab_helper.wa_web``."""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from .browsers import discover_profiles
from .exporter import export_profile_to_zip
from .models import DiscoveredProfile, ExporterError, normalize_os_name


def _filter_profiles(
    profiles: list[DiscoveredProfile],
    browser_filter: str | None,
    profile_filter: str | None,
) -> list[DiscoveredProfile]:
    """Filter discovered profiles by optional browser and/or profile flags."""
    filtered = profiles
    if browser_filter is not None:
        want = browser_filter.strip().lower()
        filtered = [p for p in filtered if p.browser_name.lower() == want]
    if profile_filter is not None:
        want_prof = profile_filter.strip().lower()
        filtered = [
            p
            for p in filtered
            if p.profile_folder.lower() == want_prof or p.profile_display_name.lower() == want_prof
        ]
    return filtered


def _format_size(num_bytes: int) -> str:
    """Format byte count into a human-readable size string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def _format_timestamp(ts: float) -> str:
    """Format a POSIX timestamp into a local YYYY-MM-DD HH:MM string."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _print_discovery_summary(profiles: list[DiscoveredProfile]) -> None:
    """Display discovered Chromium WhatsApp Web profiles and lock states."""
    print(f"\nFound {len(profiles)} WhatsApp Web browser profile(s):")
    for idx, prof in enumerate(profiles, start=1):
        status = f"LOCKED ({prof.lock_reason})" if prof.is_locked else "Ready"
        label = (
            f"{prof.profile_folder} [{prof.profile_display_name}]"
            if prof.profile_display_name != prof.profile_folder
            else prof.profile_folder
        )
        print(f"  [{idx}] {prof.browser_name} - {label}")
        if prof.wa_phone or prof.wa_pushname:
            if prof.wa_phone and prof.wa_pushname:
                account = f"{prof.wa_phone} ({prof.wa_pushname})"
            else:
                account = prof.wa_phone or prof.wa_pushname or ""
            print(f"      Account:   {account}")
        if prof.browser_account_email:
            print(f"      Browser:   {prof.browser_account_email}")
        activity_parts: list[str] = []
        if prof.last_active_ts is not None:
            activity_parts.append(_format_timestamp(prof.last_active_ts))
        if prof.storage_size_bytes is not None:
            activity_parts.append(_format_size(prof.storage_size_bytes))
        if activity_parts:
            print(f"      Activity:  {' | '.join(activity_parts)}")
        print(f"      IndexedDB: {prof.leveldb_dir}")
        print(f"      Status:    {status}")


def _select_profile_interactive(
    profiles: list[DiscoveredProfile], auto_yes: bool
) -> DiscoveredProfile:
    """Confirm single discovery or prompt user selection when 2+ profiles exist."""
    _print_discovery_summary(profiles)

    if len(profiles) == 1:
        chosen = profiles[0]
        if auto_yes:
            return chosen
        answer = input("\nProceed with extraction from this profile? [Y/n]: ").strip().lower()
        if answer in ("", "y", "yes"):
            return chosen
        raise ExporterError("Extraction cancelled by user.")

    if auto_yes:
        raise ExporterError(
            "Multiple WhatsApp Web profiles discovered; pass --browser and/or --profile with --yes."
        )

    while True:
        choice = input(
            f"\nSelect profile to extract [1-{len(profiles)}] (or 'q' to quit): "
        ).strip()
        if choice.lower() in ("q", "quit", "exit"):
            raise ExporterError("Extraction cancelled by user.")
        if choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(profiles):
                return profiles[idx - 1]
        print(f"Please enter a number between 1 and {len(profiles)}, or 'q' to quit.")


def _default_output_path(profile: DiscoveredProfile) -> Path:
    """Compute a sensible default output .zip path in the current working directory."""
    safe_browser = re.sub(r"[^a-z0-9]+", "_", profile.browser_name.lower()).strip("_")
    safe_prof = re.sub(r"[^a-z0-9]+", "_", profile.profile_folder.lower()).strip("_")
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    return Path.cwd() / f"wa_web_{safe_browser}_{safe_prof}_{stamp}.zip"


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    """Attach WhatsApp Web exporter flags to an argparse parser."""
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Destination zip path (default: ./wa_web_<browser>_<profile>_<timestamp>.zip)",
    )
    parser.add_argument(
        "--browser",
        type=str,
        default=None,
        help="Filter discovered profiles by browser name (e.g. Chrome, Microsoft Edge, Brave)",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="Filter discovered profiles by profile folder or display name (e.g. 'Default')",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="List all discovered WhatsApp Web browser profiles and exit",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation when exactly one matching profile is found",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print additional progress and extraction statistics",
    )


def register_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> argparse.ArgumentParser:
    """Register the ``web-export`` subcommand on the unified helper CLI."""
    parser = subparsers.add_parser(
        "web-export",
        help="Extract offline WhatsApp Web metadata from local Chromium browsers",
        description="Extract offline WhatsApp Web metadata from local Chromium browsers.",
    )
    _add_arguments(parser)
    return parser


def build_arg_parser() -> argparse.ArgumentParser:
    """Create standalone CLI argument parser for ``wab_helper.wa_web``."""
    parser = argparse.ArgumentParser(
        prog="wab-helper web-export",
        description="Extract offline WhatsApp Web metadata from local Chromium browsers.",
    )
    _add_arguments(parser)
    return parser


def run_from_args(args: argparse.Namespace) -> int:
    """Execute discovery, interactive selection/confirmation, and extraction."""
    os_name = normalize_os_name(sys.platform)
    profiles = discover_profiles(Path.home(), os_name)
    matched = _filter_profiles(profiles, args.browser, args.profile)

    if args.list_profiles:
        if not matched:
            print("No Chromium profiles containing WhatsApp Web IndexedDB data were found.")
            return 1
        _print_discovery_summary(matched)
        return 0

    if not matched:
        print(
            "Error: No Chromium profiles containing WhatsApp Web IndexedDB data matched your criteria.",
            file=sys.stderr,
        )
        return 1

    try:
        selected = _select_profile_interactive(matched, args.yes)
        out_path = args.output if args.output is not None else _default_output_path(selected)
        if args.verbose:
            print(f"\nReading LevelDB from {selected.leveldb_dir} ...")
        manifest = export_profile_to_zip(selected, out_path, os_name)
    except ExporterError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    avatars_count = len(
        {
            e["avatar_file"]
            for e in manifest["contacts"] + manifest["groups"]
            if e.get("avatar_file")
        }
    )
    print(f"\nExport complete: {out_path.resolve()}")
    print(f"  Contacts extracted: {len(manifest['contacts'])}")
    print(f"  Groups extracted:   {len(manifest['groups'])}")
    print(f"  @lid mappings:      {len(manifest['lid_mappings'])}")
    print(f"  Avatars bundled:    {avatars_count}")
    return 0


def main(argv: Sequence[str]) -> int:
    """Run CLI discovery, interactive selection/confirmation, and extraction."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv))
    return run_from_args(args)

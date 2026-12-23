"""CLI registration for the ``wab-helper icloud-backup`` subcommand."""

from __future__ import annotations

import argparse

from .collector import main


def register_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> argparse.ArgumentParser:
    """Register the ``icloud-backup`` subcommand on the unified helper CLI."""
    return subparsers.add_parser(
        "icloud-backup",
        help="Materialize and collect a WhatsApp iOS E2E backup from iCloud Drive (macOS)",
        description=(
            "Interactive macOS helper to download and collect a WhatsApp iOS "
            "end-to-end encrypted backup from iCloud Drive."
        ),
    )


def run_from_args(args: argparse.Namespace) -> int:
    """Dispatch the ``icloud-backup`` subcommand."""
    del args
    return main()

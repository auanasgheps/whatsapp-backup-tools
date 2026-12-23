"""Unified CLI router for ``wab-helper`` subcommands."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from wab_helper import get_version
from wab_helper.icloud import cli as icloud_cli
from wab_helper.wa_web import cli as wa_web_cli

_SUBCOMMANDS = (
    wa_web_cli,
    icloud_cli,
)


def _format_version() -> str:
    version = get_version()
    if version:
        return f"wab-helper {version}"
    return "wab-helper (unknown version)"


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the top-level ``wab-helper`` argument parser."""
    parser = argparse.ArgumentParser(
        prog="wab-helper",
        description="Standalone desktop helper tools for WhatsApp Backup Tools.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=_format_version(),
    )
    subparsers = parser.add_subparsers(
        dest="command",
        title="subcommands",
        metavar="<command>",
    )
    subparsers.required = True
    for module in _SUBCOMMANDS:
        subparser = module.register_subparser(subparsers)
        subparser.set_defaults(_handler=module.run_from_args)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and dispatch to the selected helper subcommand."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = args._handler
    return int(handler(args))

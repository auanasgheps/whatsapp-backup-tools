"""CLI for wab-import: create the neutral chat DB and import WhatsApp export zips."""

from __future__ import annotations

import argparse
import socket
import sys
from collections.abc import Sequence
from pathlib import Path

from shared.chat_store import init_db, open_db
from werkzeug.serving import make_server

from .attachments import classify_body
from .identity import (
    add_identities,
    ensure_account,
    list_identities,
    remove_identity,
)
from .importer import import_zip, reattribute_me
from .web.app import create_app

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_ANY_HOST = {"0.0.0.0", "::"}


def _add_location(p: argparse.ArgumentParser) -> None:
    p.add_argument("--db", type=Path, help="chat database path")
    p.add_argument(
        "--archive-root", type=Path, help="archive root; the database is <archive-root>/chats.db"
    )


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wab-import", description="Import WhatsApp 'Export chat' zips into a chat database."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a new chat database")
    _add_location(p)
    p.add_argument("--force", action="store_true", help="re-create an existing database")
    p.add_argument("--yes", action="store_true", help="confirm --force without prompting")

    p = sub.add_parser("add", help="import export zips")
    p.add_argument("zips", nargs="+", type=Path, metavar="ZIP")
    _add_location(p)
    p.add_argument("--me", action="append", default=[], metavar="IDENTITY", help="your name/number")
    p.add_argument("--date-order", choices=["dmy", "mdy", "ymd"], help="force the date order")
    p.add_argument("--extra-marker", action="append", default=[], metavar="PHRASE")
    p.add_argument("--extra-attached", action="append", default=[], metavar="TEMPLATE")

    p = sub.add_parser("me", help="manage your identities")
    msub = p.add_subparsers(dest="me_command", required=True)
    msub.add_parser("list").set_defaults(me_command="list")
    for name in ("add", "remove"):
        mp = msub.add_parser(name)
        mp.add_argument("identity")
    for mp in msub.choices.values():
        _add_location(mp)

    p = sub.add_parser("summary", help="list imported conversations")
    _add_location(p)

    p = sub.add_parser("serve", help="browse the imported chats in a local web viewer")
    _add_location(p)
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    p.add_argument("--port", type=_port, default=8080, help="port to listen on (default 8080)")
    p.add_argument(
        "--allow-remote-import",
        action="store_true",
        help="let other machines upload and import zips (default: this machine only)",
    )
    p.add_argument(
        "--max-upload-mb",
        type=_positive_int,
        default=512,
        help="largest accepted upload in MB (default 512)",
    )
    return parser


def _err(msg: str) -> int:
    print(f"wab-import: {msg}", file=sys.stderr)
    return 2


def _db_path(args) -> Path | None:
    if args.db:
        return args.db
    if args.archive_root:
        return args.archive_root / "chats.db"
    return None


def _cmd_init(args, path: Path) -> int:
    if path.exists():
        if not args.force:
            return _err(f"{path} already exists (use --force to re-create it)")
        if not args.yes:
            if not sys.stdin.isatty():
                return _err("--force needs --yes when not running interactively")
            if input(f"Delete and re-create {path}? [y/N] ").strip().lower() != "y":
                print("Aborted.")
                return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    init_db(path, force=args.force).close()
    print(f"Created {path}")
    return 0


def _cmd_add(args, conn, path: Path) -> int:
    account = ensure_account(conn)
    try:
        for template in args.extra_attached:
            classify_body("x", (), [template])
        if args.me:
            add_identities(conn, account, args.me)
    except ValueError as exc:
        return _err(str(exc))
    if not list_identities(conn, account):
        return _err("no identity stored yet: pass --me IDENTITY (your name or phone number)")
    media_dir = path.parent / "chats_media"
    results = []
    for zip_path in args.zips:
        kw = {
            "forced_order": args.date_order,
            "extra_markers": args.extra_marker,
            "extra_attached": args.extra_attached,
        }
        r = import_zip(conn, account, zip_path, media_dir, require_identity=True, **kw)
        if r.needs_identity and sys.stdin.isatty():
            choice = _ask_identity(zip_path.name, r.needs_identity)
            if choice is not None:
                if choice:
                    add_identities(conn, account, [choice])
                    moved = reattribute_me(conn, account)
                    print(f"Added identity {choice!r} ({moved} earlier messages re-attributed).")
                r = import_zip(conn, account, zip_path, media_dir, require_identity=False, **kw)
        results.append(r)
    failed = 0
    for r in results:
        name = r.zip_path.name
        if r.ok:
            print(f"OK {name}: {r.messages_added} added, {r.messages_skipped} skipped")
        else:
            failed += 1
            print(f"FAILED {name}: {r.error}")
    return 1 if failed else 0


def _ask_identity(name: str, senders: Sequence[str]) -> str | None:
    """Ask which sender is the user. Returns the sender, "" (not in this chat) or None (skip)."""
    print(f"\nNone of your identities appears in {name}. Who are you in this chat?")
    for i, sender in enumerate(senders, 1):
        print(f"  {i}) {sender}")
    print("  n) none of these (I'm not in this chat)")
    print("  s) skip this zip")
    while True:
        try:
            answer = input("Choice [s]: ").strip().lower()
        except EOFError:
            return None
        if answer in ("", "s"):
            return None
        if answer == "n":
            return ""
        if answer.isdigit() and 1 <= int(answer) <= len(senders):
            return senders[int(answer) - 1]
        print("Please enter a number from the list, n or s.")


def _cmd_me(args, conn) -> int:
    account = ensure_account(conn)
    if args.me_command == "list":
        ids = list_identities(conn, account)
        print("\n".join(ids) if ids else "No identities stored.")
        return 0
    try:
        if args.me_command == "add":
            added = add_identities(conn, account, [args.identity])
            moved = reattribute_me(conn, account)
            print("Added." if added else "Already present.")
            if moved:
                print(f"{moved} earlier messages re-attributed to you.")
            return 0
        if remove_identity(conn, account, args.identity):
            print("Removed.")
            return 0
    except ValueError as exc:
        return _err(str(exc))
    print("No such identity.")
    return 1


_SUMMARY_SQL = """
SELECT c.title, c.is_group, c.first_sent_at, c.last_sent_at,
  (SELECT COUNT(*) FROM message m WHERE m.conversation_id = c.id) AS n_msgs,
  (SELECT COUNT(*) FROM attachment a JOIN message m ON m.id = a.message_id
     WHERE m.conversation_id = c.id AND a.status = 'ok') AS n_ok,
  (SELECT COUNT(*) FROM attachment a JOIN message m ON m.id = a.message_id
     WHERE m.conversation_id = c.id AND a.status = 'omitted') AS n_omitted,
  (SELECT COUNT(*) FROM attachment a JOIN message m ON m.id = a.message_id
     WHERE m.conversation_id = c.id AND a.status = 'missing') AS n_missing
FROM conversation c ORDER BY c.title
"""


def _cmd_summary(conn) -> int:
    rows = conn.execute(_SUMMARY_SQL).fetchall()
    if not rows:
        print("No conversations imported yet.")
        return 0
    for r in rows:
        kind = "group" if r["is_group"] else "direct"
        first, last = (r["first_sent_at"] or "?")[:10], (r["last_sent_at"] or "?")[:10]
        print(
            f"{r['title']} | {kind} | {r['n_msgs']} messages | attachments: {r['n_ok']} ok, "
            f"{r['n_omitted']} omitted, {r['n_missing']} missing | {first} - {last}"
        )
    return 0


def bind_server(app, host: str, port: int):
    """Bind the listening socket now (OSError if the port is taken); serve with serve_forever().

    werkzeug's own bind failure prints a banner and calls sys.exit, so we bind the socket
    ourselves and hand it over.
    """
    family = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0][0]
    sock = socket.create_server((host, port), family=family)
    try:
        return make_server(host, port, app, threaded=True, fd=sock.fileno())
    finally:
        sock.close()  # werkzeug holds its own duplicate


def _allowed_hosts(host: str) -> list[str]:
    """Hostnames accepted in the Host header besides IP literals and localhost."""
    names = [host, socket.gethostname(), socket.gethostname() + ".local", socket.getfqdn()]
    return [n for n in dict.fromkeys(names) if n and n not in _ANY_HOST]


def _cmd_serve(args, path: Path) -> int:
    try:
        app = create_app(
            path,
            allowed_hosts=_allowed_hosts(args.host),
            allow_remote_import=args.allow_remote_import,
            max_upload_mb=args.max_upload_mb,
        )
    except FileNotFoundError:
        return _err(f"{path} does not exist; run 'wab-import init' first")
    except ValueError as exc:
        return _err(f"{exc}; run 'wab-import init' to create one")
    host, port = args.host, args.port
    if host not in _LOOPBACK:
        print(
            f"WARNING: serving on {host} without authentication; "
            "anyone on this network can read your chats",
            file=sys.stderr,
        )
    if args.allow_remote_import and host not in _LOOPBACK:
        print(
            "WARNING: remote import enabled; anyone on this network can add data to your "
            "chat database",
            file=sys.stderr,
        )
    try:
        server = bind_server(app, host, port)
    except OSError as exc:
        print(f"error: cannot listen on {host}:{port}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    if host in _ANY_HOST:
        shown = "<this-pc-ip>"
    else:
        shown = f"[{host}]" if ":" in host else host
    print(f"Open http://{shown}:{port} (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = _db_path(args)
    if path is None:
        return _err("no database location: pass --db PATH or --archive-root PATH")
    if args.command == "init":
        return _cmd_init(args, path)
    if args.command == "serve":
        return _cmd_serve(args, path)
    try:
        conn = open_db(path)
    except FileNotFoundError:
        return _err(f"{path} does not exist; run 'wab-import init' first")
    except ValueError as exc:
        return _err(str(exc))
    try:
        if args.command == "add":
            return _cmd_add(args, conn, path)
        if args.command == "me":
            return _cmd_me(args, conn)
        return _cmd_summary(conn)
    finally:
        conn.close()

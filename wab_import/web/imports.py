"""Background import job for the web UI: one job at a time, uploads saved to a temp dir."""

import re
import secrets
import shutil
import threading
from pathlib import Path
from typing import BinaryIO

from shared.chat_store import open_db
from wab_import.identity import (
    add_identities,
    ensure_account,
    list_identities,
    normalize_identity,
)
from wab_import.importer import import_zip, reattribute_me

_CHUNK = 1024 * 1024
_ORDERS = {None, "dmy", "mdy", "ymd"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ANSWER_TIMEOUT = 600.0  # seconds to wait for the user to say who they are
_BUSY = ("running", "needs_input")


class ImportBusy(Exception):
    pass


class ImportInputError(ValueError):
    """Message is safe to show the user."""


def _display_name(name: str) -> str:
    base = re.split(r"[\\/]", name)[-1]
    base = _CONTROL.sub("", base)
    if len(base) > 120 and base.lower().endswith(".zip"):
        base = base[: 120 - 4] + base[-4:]
    return base[:120]


class ImportManager:
    def __init__(self, db_path: Path, max_upload_bytes: int) -> None:
        self.db_path = Path(db_path)
        self.max_upload_bytes = max_upload_bytes
        self.tmp_dir = self.db_path.parent / ".import-tmp"
        self.tmp_dir.mkdir(exist_ok=True)
        self._clear_tmp()
        self._lock = threading.Lock()
        self._state = "idle"
        self._id: str | None = None
        self._current: str | None = None
        self._results: list[dict] = []
        self._pending: dict | None = None  # zip waiting for "who are you?"
        self._answer: tuple[str, str | None] | None = None
        self._answered = threading.Event()
        self._thread: threading.Thread | None = None

    def _clear_tmp(self) -> None:
        for stale in self.tmp_dir.iterdir():
            if stale.is_dir():
                shutil.rmtree(stale, ignore_errors=True)
            else:
                stale.unlink(missing_ok=True)

    @staticmethod
    def _discard(path: Path) -> None:
        shutil.rmtree(path.parent, ignore_errors=True)

    def identities(self) -> list[str]:
        conn = open_db(self.db_path)
        try:
            return list_identities(conn, ensure_account(conn))
        finally:
            conn.close()

    def _save(self, name: str, stream: BinaryIO) -> tuple[str, Path]:
        display = _display_name(name)
        if not display.lower().endswith(".zip"):
            raise ImportInputError("only .zip files can be imported")
        # The importer titles the conversation after the zip's filename, so keep the real name
        # inside a random per-file directory.
        folder = self.tmp_dir / secrets.token_hex(16)
        folder.mkdir()
        path = folder / display
        size = 0
        try:
            with path.open("wb") as out:
                while chunk := stream.read(_CHUNK):
                    size += len(chunk)
                    if size > self.max_upload_bytes:
                        raise ImportInputError("upload too large")
                    out.write(chunk)
            if size == 0:
                raise ImportInputError("empty file")
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return display, path

    def start(
        self, files: list[tuple[str, BinaryIO]], me: list[str], date_order: str | None
    ) -> str:
        if not files:
            raise ImportInputError("no files")
        if date_order not in _ORDERS:
            raise ImportInputError("invalid date order")
        me = [m.strip() for m in me if m and m.strip()]
        with self._lock:
            if self._state in _BUSY:
                raise ImportBusy("an import is already running")
            saved: list[tuple[str, Path]] = []
            try:
                for name, stream in files:
                    saved.append(self._save(name, stream))
                if not me and not self.identities():
                    raise ImportInputError("enter at least one of your names or numbers")
                if me:
                    try:
                        for m in me:
                            normalize_identity(m)
                    except ValueError as exc:
                        raise ImportInputError(str(exc)) from exc
            except BaseException:
                for _, p in saved:
                    self._discard(p)
                raise
            self._id = secrets.token_hex(8)
            self._state, self._current, self._results = "running", None, []
            self._thread = threading.Thread(
                target=self._run, args=(saved, me, date_order), daemon=True
            )
            self._thread.start()
            return self._id

    def answer(self, action: str, sender: str | None = None) -> None:
        """Answer the pending question: ``me`` (with a listed sender), ``none`` or ``skip``."""
        with self._lock:
            pending = self._pending
            if self._state != "needs_input" or pending is None:
                raise ImportInputError("nothing is waiting for an answer")
            if action == "me":
                if sender not in pending["senders"]:
                    raise ImportInputError("unknown sender")
            elif action not in ("none", "skip"):
                raise ImportInputError("invalid answer")
            self._answer = (action, sender)
            self._answered.set()

    def _ask(self, display: str, senders: tuple[str, ...]) -> tuple[str, str | None]:
        with self._lock:
            self._pending = {"name": display, "senders": list(senders)}
            self._answer = None
            self._answered.clear()
            self._state = "needs_input"
        got = self._answered.wait(_ANSWER_TIMEOUT)
        with self._lock:
            answer = self._answer if got else None
            self._pending, self._answer, self._state = None, None, "running"
        return answer or ("skip", None)

    def _import_one(self, conn, account, path, display, media_dir, date_order) -> dict:
        r = import_zip(
            conn, account, path, media_dir, forced_order=date_order, require_identity=True
        )
        if r.needs_identity:
            action, sender = self._ask(display, r.needs_identity)
            if action == "skip":
                return {
                    "name": display,
                    "ok": False,
                    "added": 0,
                    "skipped": 0,
                    "error": "skipped: no identity chosen",
                }
            if action == "me" and sender:
                add_identities(conn, account, [sender])
                reattribute_me(conn, account)
            r = import_zip(
                conn, account, path, media_dir, forced_order=date_order, require_identity=False
            )
        err = r.error.replace(str(self.tmp_dir), "") if r.error else None
        return {
            "name": display,
            "ok": r.ok,
            "added": r.messages_added,
            "skipped": r.messages_skipped,
            "error": err,
        }

    def _run(self, saved: list[tuple[str, Path]], me: list[str], date_order: str | None) -> None:
        conn = None
        try:
            conn = open_db(self.db_path)
            account = ensure_account(conn)
            if me:
                add_identities(conn, account, me)
            media_dir = self.db_path.parent / "chats_media"
            for display, path in saved:
                with self._lock:
                    self._current = display
                result: dict
                try:
                    result = self._import_one(conn, account, path, display, media_dir, date_order)
                except Exception as exc:  # per-zip boundary; never leak paths
                    msg = (str(exc) or type(exc).__name__).replace(str(self.tmp_dir), "")
                    result = {"name": display, "ok": False, "added": 0, "skipped": 0, "error": msg}
                finally:
                    self._discard(path)
                with self._lock:
                    self._results.append(result)
        except Exception as exc:
            with self._lock:
                for display, _ in saved[len(self._results) :]:
                    self._results.append(
                        {
                            "name": display,
                            "ok": False,
                            "added": 0,
                            "skipped": 0,
                            "error": type(exc).__name__,
                        }
                    )
        finally:
            for _, path in saved:
                self._discard(path)
            if conn is not None:
                conn.close()
            with self._lock:
                self._state, self._current = "done", None

    def job(self) -> dict:
        with self._lock:
            return {
                "id": self._id,
                "state": self._state,
                "current": self._current,
                "results": [dict(r) for r in self._results],
                "pending": dict(self._pending) if self._pending else None,
            }

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

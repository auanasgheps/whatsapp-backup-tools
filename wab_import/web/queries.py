"""Read-only queries over the neutral chat DB for the web viewer (plain, parameterised SQL)."""

import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

from shared.chat_store import SCHEMA_VERSION

MAX_QUERY = 200
MAX_SEARCH_LIMIT = 100
MAX_PAGE = 200
_WS = re.compile(r"\s+")
_SENDER = "COALESCE(NULLIF(c.display_name, ''), c.raw_sender)"


def open_readonly(db_path: Path) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    conn = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT version FROM schema_version").fetchone()
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise ValueError(f"{path} is not a chat database: {exc}") from exc
    if row is None or row[0] != SCHEMA_VERSION:
        conn.close()
        found = None if row is None else row[0]
        raise ValueError(f"unsupported schema version {found}, expected {SCHEMA_VERSION}")
    return conn


def _like(q: str) -> str:
    """Escape a user string for ``LIKE ? ESCAPE '\\'`` as a literal substring pattern."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _one_line(text: str | None, limit: int) -> str:
    s = _WS.sub(" ", text or "").strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def list_conversations(conn: sqlite3.Connection, q: str | None = None) -> list[dict]:
    sql = (
        "SELECT cv.id, cv.title, p.name AS platform, cv.is_group, cv.last_sent_at,"
        " (SELECT COUNT(*) FROM message m WHERE m.conversation_id = cv.id) AS message_count"
        " FROM conversation cv JOIN platform p ON p.id = cv.platform_id"
    )
    params: list = []
    if q and q.strip():
        sql += " WHERE cv.title LIKE ? ESCAPE '\\'"
        params.append(_like(q.strip()[:MAX_QUERY]))
    sql += " ORDER BY cv.last_sent_at DESC, cv.id DESC"
    out = []
    for r in conn.execute(sql, params).fetchall():
        last = conn.execute(
            "SELECT m.id, m.kind, m.text FROM message m"
            " WHERE m.conversation_id = ? AND m.kind != 'system'"
            " ORDER BY m.sent_at DESC, m.id DESC LIMIT 1",
            (r["id"],),
        ).fetchone()
        snippet = ""
        if last is not None:
            snippet = _one_line(last["text"], 80)
            if not snippet and last["kind"] == "attachment":
                a = conn.execute(
                    "SELECT kind FROM attachment WHERE message_id = ? ORDER BY id LIMIT 1",
                    (last["id"],),
                ).fetchone()
                snippet = f"📎 {a['kind']}" if a else "📎"
        out.append(
            {
                "id": r["id"],
                "title": r["title"],
                "platform": r["platform"],
                "is_group": bool(r["is_group"]),
                "message_count": r["message_count"],
                "last_sent_at": r["last_sent_at"],
                "snippet": snippet,
            }
        )
    return out


def _self_contact_id(conn: sqlite3.Connection, conversation_id: int) -> int | None:
    row = conn.execute(
        "SELECT a.self_contact_id FROM conversation cv JOIN account a ON a.id = cv.account_id"
        " WHERE cv.id = ?",
        (conversation_id,),
    ).fetchone()
    return row[0] if row else None


def _hydrate(conn: sqlite3.Connection, rows: list[sqlite3.Row], self_id: int | None) -> list[dict]:
    """Turn message rows (already joined with the sender columns) into API dicts."""
    atts: dict[int, list[dict]] = {}
    ids = [r["id"] for r in rows]
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for a in conn.execute(
            "SELECT id, message_id, kind, status, rel_path, size FROM attachment"
            f" WHERE message_id IN ({marks}) ORDER BY id",
            chunk,
        ):
            atts.setdefault(a["message_id"], []).append(
                {
                    "id": a["id"],
                    "kind": a["kind"],
                    "status": a["status"],
                    "name": a["rel_path"].replace("\\", "/").rsplit("/", 1)[-1]
                    if a["rel_path"]
                    else None,
                    "size": a["size"],
                }
            )
    out = []
    for r in rows:
        sender = None
        if r["sender_contact_id"] is not None:
            is_self = r["sender_contact_id"] == self_id
            sender = {
                "id": r["sender_contact_id"],
                "name": "You" if is_self else r["sender_name"],
                "is_self": is_self,
            }
        out.append(
            {
                "id": r["id"],
                "kind": r["kind"],
                "sent_at": r["sent_at"],
                "text": r["text"],
                "sender": sender,
                "attachments": atts.get(r["id"], []),
            }
        )
    return out


_MSG_SELECT = (
    f"SELECT m.id, m.kind, m.sent_at, m.text, m.sender_contact_id, {_SENDER} AS sender_name"
    " FROM message m LEFT JOIN contact c ON c.id = m.sender_contact_id"
)


def messages_page(
    conn: sqlite3.Connection,
    conversation_id: int,
    before: tuple[str, int] | None = None,
    limit: int = 50,
) -> dict:
    limit = max(1, min(int(limit), MAX_PAGE))
    sql = _MSG_SELECT + " WHERE m.conversation_id = ?"
    params: list = [conversation_id]
    if before is not None:
        sql += " AND (m.sent_at, m.id) < (?, ?)"
        params += [before[0], before[1]]
    sql += " ORDER BY m.sent_at DESC, m.id DESC LIMIT ?"
    params.append(limit + 1)
    rows = conn.execute(sql, params).fetchall()
    has_more = len(rows) > limit
    rows = list(reversed(rows[:limit]))
    return {
        "messages": _hydrate(conn, rows, _self_contact_id(conn, conversation_id)),
        "has_more": has_more,
    }


def messages_around(
    conn: sqlite3.Connection,
    conversation_id: int,
    message_id: int,
    before: int = 25,
    after: int = 25,
) -> dict:
    before = max(0, min(int(before), MAX_PAGE))
    after = max(0, min(int(after), MAX_PAGE))
    anchor = conn.execute(
        _MSG_SELECT + " WHERE m.conversation_id = ? AND m.id = ?", (conversation_id, message_id)
    ).fetchone()
    if anchor is None:
        return {"messages": [], "has_more": False, "has_more_after": False, "anchor_id": None}
    key = (anchor["sent_at"], anchor["id"])
    older = conn.execute(
        _MSG_SELECT + " WHERE m.conversation_id = ? AND (m.sent_at, m.id) < (?, ?)"
        " ORDER BY m.sent_at DESC, m.id DESC LIMIT ?",
        (conversation_id, *key, before + 1),
    ).fetchall()
    newer = conn.execute(
        _MSG_SELECT + " WHERE m.conversation_id = ? AND (m.sent_at, m.id) > (?, ?)"
        " ORDER BY m.sent_at, m.id LIMIT ?",
        (conversation_id, *key, after + 1),
    ).fetchall()
    rows = list(reversed(older[:before])) + [anchor] + newer[:after]
    return {
        "messages": _hydrate(conn, rows, _self_contact_id(conn, conversation_id)),
        "has_more": len(older) > before,
        "has_more_after": len(newer) > after,
        "anchor_id": anchor["id"],
    }


def first_message_on(conn: sqlite3.Connection, conversation_id: int, date: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM message WHERE conversation_id = ? AND sent_at >= ?"
        " ORDER BY sent_at, id LIMIT 1",
        (conversation_id, date),
    ).fetchone()
    return row[0] if row else None


def _match_snippet(text: str, q: str, width: int = 120) -> str:
    s = _WS.sub(" ", text).strip()
    if len(s) <= width:
        return s
    m = re.search(re.escape(q), s, re.IGNORECASE)
    idx = m.start() if m else 0
    start = max(0, min(idx - 40, len(s) - (width - 1)))
    end = min(len(s), start + width - (1 if start > 0 else 0) - 1)
    body = s[start:end]
    return ("…" if start > 0 else "") + body + ("…" if end < len(s) else "")


def search(
    conn: sqlite3.Connection, q: str, conversation_id: int | None = None, limit: int = 50
) -> list[dict]:
    q = (q or "").strip()[:MAX_QUERY]
    if not q:
        return []
    limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    sql = (
        f"SELECT m.id, m.conversation_id, cv.title, m.sent_at, m.text, m.sender_contact_id,"
        f" a.self_contact_id, {_SENDER} AS sender_name"
        " FROM message m JOIN conversation cv ON cv.id = m.conversation_id"
        " JOIN account a ON a.id = cv.account_id"
        " LEFT JOIN contact c ON c.id = m.sender_contact_id"
        " WHERE m.text LIKE ? ESCAPE '\\'"
    )
    params: list = [_like(q)]
    if conversation_id is not None:
        sql += " AND m.conversation_id = ?"
        params.append(conversation_id)
    sql += " ORDER BY m.sent_at DESC, m.id DESC LIMIT ?"
    params.append(limit)
    out = []
    for r in conn.execute(sql, params):
        name = None
        if r["sender_contact_id"] is not None:
            is_self = r["sender_contact_id"] == r["self_contact_id"]
            name = "You" if is_self else r["sender_name"]
        out.append(
            {
                "message_id": r["id"],
                "conversation_id": r["conversation_id"],
                "conversation_title": r["title"],
                "sent_at": r["sent_at"],
                "sender_name": name,
                "snippet": _match_snippet(r["text"], q),
            }
        )
    return out


def attachment_path(conn: sqlite3.Connection, attachment_id: int, media_root: Path) -> Path | None:
    row = conn.execute(
        "SELECT rel_path, status FROM attachment WHERE id = ?", (attachment_id,)
    ).fetchone()
    if row is None or row["status"] != "ok" or not row["rel_path"]:
        return None
    root = Path(media_root).resolve()
    try:
        path = (root / row["rel_path"]).resolve()
    except (OSError, ValueError):
        return None
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path

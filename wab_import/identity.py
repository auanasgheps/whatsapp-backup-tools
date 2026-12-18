"""Identity normalisation and the account's "me" identity set."""

import re
import sqlite3
import unicodedata
from collections.abc import Iterable

_PHONE_STRIP = re.compile(r"[\s+\-().]")


def normalize_identity(raw: str) -> str:
    """Return the comparison key: digits-only for phone numbers, else folded text."""
    text = raw.strip()
    if not text:
        raise ValueError("identity must not be empty")
    stripped = _PHONE_STRIP.sub("", text)
    if stripped.isascii() and stripped.isdigit() and len(stripped) >= 7:
        return ("00" + stripped) if text.startswith("+") else stripped
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    return " ".join(folded.split())


def ensure_account(conn: sqlite3.Connection, platform: str = "whatsapp_export") -> int:
    """Return the id of the platform's single account, creating it if needed."""
    conn.execute("INSERT OR IGNORE INTO platform(name) VALUES (?)", (platform,))
    platform_id = conn.execute("SELECT id FROM platform WHERE name = ?", (platform,)).fetchone()[0]
    conn.execute("INSERT OR IGNORE INTO account(platform_id) VALUES (?)", (platform_id,))
    conn.commit()
    return conn.execute("SELECT id FROM account WHERE platform_id = ?", (platform_id,)).fetchone()[
        0
    ]


def add_identities(conn: sqlite3.Connection, account_id: int, raws: Iterable[str]) -> list[str]:
    """Add identities (additive, idempotent); return newly added normalised values."""
    added: list[str] = []
    for raw in raws:
        norm = normalize_identity(raw)
        cur = conn.execute(
            "INSERT OR IGNORE INTO identity(account_id, normalized, raw) VALUES (?, ?, ?)",
            (account_id, norm, raw.strip()),
        )
        if cur.rowcount:
            added.append(norm)
    conn.commit()
    return added


def remove_identity(conn: sqlite3.Connection, account_id: int, raw: str) -> bool:
    """Remove the identity matching ``raw`` by normalised value."""
    cur = conn.execute(
        "DELETE FROM identity WHERE account_id = ? AND normalized = ?",
        (account_id, normalize_identity(raw)),
    )
    conn.commit()
    return cur.rowcount > 0


def list_identities(conn: sqlite3.Connection, account_id: int) -> list[str]:
    """Raw identity values, in insertion order."""
    rows = conn.execute(
        "SELECT raw FROM identity WHERE account_id = ? ORDER BY id", (account_id,)
    ).fetchall()
    return [r[0] for r in rows]


def identity_set(conn: sqlite3.Connection, account_id: int) -> frozenset[str]:
    """Normalised identity values."""
    rows = conn.execute(
        "SELECT normalized FROM identity WHERE account_id = ?", (account_id,)
    ).fetchall()
    return frozenset(r[0] for r in rows)

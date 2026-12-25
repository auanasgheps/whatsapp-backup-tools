"""Poll creation, encrypted poll vote decryption, and embedded poll vote replay."""

from __future__ import annotations

import base64
import hashlib
import logging
import sqlite3
from typing import Any

from shared.protobuf import parse_wire_fields

from .jid_chat import find_message_row_id, get_table_columns, resolve_or_create_jid


def decrypt_poll_vote_payload(
    enc_payload: bytes,
    enc_iv: bytes,
    poll_msg_id: str,
    poll_creator_jid_str: str,
    voter_jid_str: str,
    orig_msg_secret: bytes,
) -> list[bytes]:
    """Decrypt AES-256-GCM poll vote payload using HKDF derived key and return option SHA256 hashes."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError:
        return []

    try:
        orig_clean = (
            poll_creator_jid_str.split(":")[0].split("@")[0]
            + "@"
            + poll_creator_jid_str.split("@")[-1]
            if "@" in poll_creator_jid_str
            else poll_creator_jid_str
        )
        mod_clean = (
            voter_jid_str.split(":")[0].split("@")[0] + "@" + voter_jid_str.split("@")[-1]
            if "@" in voter_jid_str
            else voter_jid_str
        )
        use_case_secret = (
            poll_msg_id.encode("utf-8")
            + orig_clean.encode("utf-8")
            + mod_clean.encode("utf-8")
            + b"Poll Vote"
        )
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=use_case_secret,
        )
        secret_key = hkdf.derive(orig_msg_secret)
        aad = f"{poll_msg_id}\x00{mod_clean}".encode()
        aesgcm = AESGCM(secret_key)
        decrypted = aesgcm.decrypt(enc_iv, enc_payload, aad)

        vote_fields = parse_wire_fields(decrypted)
        return [
            item[1]
            for item in vote_fields.get(1, [])
            if isinstance(item[1], bytes) and len(item[1]) == 32
        ]
    except Exception:
        return []


def apply_embedded_poll_votes(
    conn: sqlite3.Connection,
    parent_row_id: int,
    embedded_votes: list[dict],
    schema_cache: dict[str, Any] | None,
    logger: logging.Logger,
    chat_row_id: int | None,
    is_group: bool,
    jid_cache: dict[str, int] | None,
) -> None:
    """Apply embedded poll votes from WMI Tag 45 into message_add_on and message_add_on_poll_vote."""
    add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
    vote_cols = get_table_columns(conn, "message_add_on_poll_vote", schema_cache)
    vote_opt_cols = get_table_columns(
        conn, "message_add_on_poll_vote_selected_option", schema_cache
    )
    poll_opt_cols = get_table_columns(conn, "message_poll_option", schema_cache)
    if not add_on_cols or not vote_opt_cols or chat_row_id is None:
        return

    cur = conn.cursor()

    # Pre-map option sha256 to option _id for this poll
    hash_to_opt_id: dict[bytes, int] = {}
    if poll_opt_cols:
        cur.execute(
            "SELECT _id, option_name, option_sha256 FROM message_poll_option WHERE message_row_id = ?",
            (parent_row_id,),
        )
        for opt_r in cur.fetchall():
            opt_id, opt_name, opt_sha = opt_r[0], opt_r[1], opt_r[2]
            if opt_sha:
                try:
                    h = base64.b64decode(opt_sha)
                    hash_to_opt_id[h] = opt_id
                except (ValueError, Exception):
                    pass
            if opt_name:
                h_from_name = hashlib.sha256(opt_name.encode("utf-8")).digest()
                hash_to_opt_id[h_from_name] = opt_id

    for v in embedded_votes:
        v_key_id = v.get("key_id", "")
        from_me = v.get("from_me", 0)
        part = v.get("participant")
        if not is_group or from_me == 1:
            s_jid_id = -1
        elif part:
            try:
                s_jid_id = resolve_or_create_jid(conn, part, logger, jid_cache)
            except (ValueError, Exception):
                s_jid_id = -1
        else:
            s_jid_id = -1

        v_ts = v.get("sender_ts", 0)
        sel_hashes = v.get("selected_option_hashes", [])

        # Delete prior vote for this sender and from_me on this poll
        cur.execute(
            "DELETE FROM message_add_on_poll_vote_selected_option WHERE message_add_on_row_id IN ("
            "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67)",
            (parent_row_id, from_me, s_jid_id),
        )
        if vote_cols:
            cur.execute(
                "DELETE FROM message_add_on_poll_vote WHERE message_add_on_row_id IN ("
                "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67)",
                (parent_row_id, from_me, s_jid_id),
            )
        cur.execute(
            "DELETE FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67",
            (parent_row_id, from_me, s_jid_id),
        )

        row_map = {
            "parent_message_row_id": parent_row_id,
            "from_me": from_me,
            "sender_jid_row_id": s_jid_id,
            "status": 0,
            "message_add_on_type": 67,
            "timestamp": v_ts,
            "key_id": v_key_id,
            "chat_row_id": chat_row_id,
            "received_timestamp": v_ts,
        }
        valid_cols = [c for c in row_map if c in add_on_cols]
        cur.execute(
            f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
            [row_map[c] for c in valid_cols],
        )
        add_on_id = cur.lastrowid

        if vote_cols and add_on_id:
            cur.execute(
                "INSERT INTO message_add_on_poll_vote (message_add_on_row_id, sender_timestamp) VALUES (?, ?)",
                (add_on_id, v_ts),
            )

        if add_on_id:
            for h in sel_hashes:
                if h in hash_to_opt_id:
                    cur.execute(
                        "INSERT INTO message_add_on_poll_vote_selected_option (message_add_on_row_id, message_poll_option_id) VALUES (?, ?)",
                        (add_on_id, hash_to_opt_id[h]),
                    )

    # Recalculate vote_total for all options of this poll
    if poll_opt_cols:
        cur.execute(
            "UPDATE message_poll_option SET vote_total = ("
            "  SELECT COUNT(DISTINCT ps.message_add_on_row_id) "
            "  FROM message_add_on_poll_vote_selected_option ps "
            "  JOIN message_add_on mao ON mao._id = ps.message_add_on_row_id "
            "  WHERE ps.message_poll_option_id = message_poll_option._id AND mao.parent_message_row_id = ?"
            ") WHERE message_row_id = ?",
            (parent_row_id, parent_row_id),
        )


def apply_poll_creation(
    conn: sqlite3.Connection,
    msg_row_id: int,
    poll_info: dict,
    schema_cache: dict[str, Any] | None,
    logger: logging.Logger,
    chat_row_id: int | None,
    is_group: bool,
    jid_cache: dict[str, int] | None,
) -> None:
    """Insert message_poll and message_poll_option records for a poll message, and apply embedded votes."""
    poll_cols = get_table_columns(conn, "message_poll", schema_cache)
    poll_opt_cols = get_table_columns(conn, "message_poll_option", schema_cache)
    secret_cols = get_table_columns(conn, "message_secret", schema_cache)
    cur = conn.cursor()

    if poll_cols:
        selectable = poll_info.get("selectable_count", 0)
        cur.execute(
            "INSERT OR REPLACE INTO message_poll (message_row_id, selectable_options_count) VALUES (?, ?)",
            (msg_row_id, selectable),
        )

    msg_secret = poll_info.get("message_secret")
    if secret_cols and msg_secret:
        cur.execute(
            "INSERT OR REPLACE INTO message_secret (message_row_id, message_secret) VALUES (?, ?)",
            (msg_row_id, msg_secret),
        )

    if poll_opt_cols:
        cur.execute(
            "SELECT COUNT(*) FROM message_poll_option WHERE message_row_id = ?",
            (msg_row_id,),
        )
        existing_count = cur.fetchone()[0]
        has_sha_col = "option_sha256" in poll_opt_cols
        if existing_count == 0:
            for opt_name in poll_info.get("options", []):
                h = hashlib.sha256(opt_name.encode("utf-8")).digest()
                h_b64 = base64.b64encode(h).decode("ascii")
                if has_sha_col:
                    cur.execute(
                        "INSERT INTO message_poll_option (message_row_id, option_name, option_sha256, vote_total) VALUES (?, ?, ?, 0)",
                        (msg_row_id, opt_name, h_b64),
                    )
                else:
                    cur.execute(
                        "INSERT INTO message_poll_option (message_row_id, option_name, vote_total) VALUES (?, ?, 0)",
                        (msg_row_id, opt_name),
                    )

        # Recalculate vote totals if any votes were already recorded in message_add_on
        vote_opt_cols = get_table_columns(
            conn, "message_add_on_poll_vote_selected_option", schema_cache
        )
        if vote_opt_cols:
            try:
                cur.execute(
                    "UPDATE message_poll_option SET vote_total = ("
                    "  SELECT COUNT(DISTINCT ps.message_add_on_row_id) "
                    "  FROM message_add_on_poll_vote_selected_option ps "
                    "  JOIN message_add_on mao ON mao._id = ps.message_add_on_row_id "
                    "  WHERE ps.message_poll_option_id = message_poll_option._id AND mao.parent_message_row_id = ?"
                    ") WHERE message_row_id = ?",
                    (msg_row_id, msg_row_id),
                )
            except sqlite3.OperationalError:
                pass

    embedded_votes = poll_info.get("embedded_votes", [])
    if embedded_votes:
        apply_embedded_poll_votes(
            conn,
            msg_row_id,
            embedded_votes,
            schema_cache,
            logger,
            chat_row_id,
            is_group,
            jid_cache,
        )


def apply_poll_vote(
    conn: sqlite3.Connection,
    poll_vote_info: dict,
    sender_jid_row_id: int | None,
    from_me: int,
    timestamp: int,
    key_cache: dict[str, int],
    schema_cache: dict[str, set[str]] | None,
    logger: logging.Logger,
    key_id: str,
    chat_row_id: int | None,
) -> bool:
    """Record a poll vote add-on for a message, satisfying message_add_on NOT NULL constraints. Returns True if applied, False otherwise."""
    poll_key_id = poll_vote_info.get("poll_key_id", "")
    if not poll_key_id:
        return False
    parent_row_id = find_message_row_id(conn, poll_key_id, key_cache)
    if parent_row_id is None:
        logger.debug(f"Target poll message '{poll_key_id}' for vote not found in cache/database.")
        return False

    add_on_cols = get_table_columns(conn, "message_add_on", schema_cache)
    vote_cols = get_table_columns(conn, "message_add_on_poll_vote", schema_cache)
    vote_opt_cols = get_table_columns(
        conn, "message_add_on_poll_vote_selected_option", schema_cache
    )
    poll_opt_cols = get_table_columns(conn, "message_poll_option", schema_cache)
    if not add_on_cols:
        return False

    cur = conn.cursor()
    sender_ts = poll_vote_info.get("sender_ts", timestamp)

    # A sender can have at most one active vote add-on per poll. Remove any prior vote.
    if vote_opt_cols:
        cur.execute(
            "DELETE FROM message_add_on_poll_vote_selected_option WHERE message_add_on_row_id IN ("
            "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67)",
            (parent_row_id, from_me, sender_jid_row_id),
        )
    if vote_cols:
        cur.execute(
            "DELETE FROM message_add_on_poll_vote WHERE message_add_on_row_id IN ("
            "SELECT _id FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67)",
            (parent_row_id, from_me, sender_jid_row_id),
        )
    cur.execute(
        "DELETE FROM message_add_on WHERE parent_message_row_id = ? AND from_me = ? AND sender_jid_row_id IS ? AND message_add_on_type = 67",
        (parent_row_id, from_me, sender_jid_row_id),
    )

    row_map = {
        "parent_message_row_id": parent_row_id,
        "from_me": from_me,
        "sender_jid_row_id": sender_jid_row_id,
        "status": 0,
        "message_add_on_type": 67,
        "timestamp": timestamp,
        "key_id": key_id or "",
        "chat_row_id": chat_row_id,
        "received_timestamp": timestamp,
    }
    valid_cols = [c for c in row_map if c in add_on_cols]
    cur.execute(
        f"INSERT INTO message_add_on ({', '.join(valid_cols)}) VALUES ({', '.join('?' for _ in valid_cols)})",
        [row_map[c] for c in valid_cols],
    )
    add_on_id = cur.lastrowid
    if vote_cols and add_on_id:
        cur.execute(
            "INSERT INTO message_add_on_poll_vote (message_add_on_row_id, sender_timestamp) VALUES (?, ?)",
            (add_on_id, sender_ts),
        )

    # Link selected options if present or encrypted
    sel_hashes = list(poll_vote_info.get("selected_option_hashes", []))
    enc_payload = poll_vote_info.get("enc_payload")
    enc_iv = poll_vote_info.get("enc_iv")
    if not sel_hashes and enc_payload and enc_iv:
        secret_cols = get_table_columns(conn, "message_secret", schema_cache)
        if secret_cols:
            cur.execute(
                "SELECT message_secret FROM message_secret WHERE message_row_id = ?",
                (parent_row_id,),
            )
            s_row = cur.fetchone()
            if s_row and s_row[0]:
                orig_secret = s_row[0]
                cur.execute(
                    "SELECT m.key_id, COALESCE(NULLIF(j.raw_string, ''), j_chat.raw_string, ''), m.from_me "
                    "FROM message m "
                    "LEFT JOIN jid j ON j._id = m.sender_jid_row_id "
                    "LEFT JOIN chat c ON c._id = m.chat_row_id "
                    "LEFT JOIN jid j_chat ON j_chat._id = c.jid_row_id "
                    "WHERE m._id = ?",
                    (parent_row_id,),
                )
                p_info = cur.fetchone()
                p_key_id = p_info[0] if p_info else poll_key_id
                p_creator_jid = p_info[1] if p_info else ""
                if p_info and p_info[2] == 1:
                    p_c_row = cur.execute(
                        "SELECT j.raw_string FROM chat c JOIN jid j ON j._id = c.account_jid_row_id WHERE c._id = ?",
                        (chat_row_id,),
                    ).fetchone()
                    if not p_c_row:
                        p_c_row = cur.execute(
                            "SELECT raw_string FROM jid WHERE server IN ('s.whatsapp.net', 'lid') AND user IS NOT NULL ORDER BY _id ASC LIMIT 1"
                        ).fetchone()
                    if p_c_row and p_c_row[0]:
                        p_creator_jid = p_c_row[0]

                if from_me == 1 or sender_jid_row_id is None or sender_jid_row_id <= 0:
                    v_jid_row = cur.execute(
                        "SELECT j.raw_string FROM chat c JOIN jid j ON j._id = c.account_jid_row_id WHERE c._id = ?",
                        (chat_row_id,),
                    ).fetchone()
                    if not v_jid_row:
                        v_jid_row = cur.execute(
                            "SELECT raw_string FROM jid WHERE server IN ('s.whatsapp.net', 'lid') AND user IS NOT NULL ORDER BY _id ASC LIMIT 1"
                        ).fetchone()
                    v_jid_str = v_jid_row[0] if v_jid_row else ""
                else:
                    cur.execute(
                        "SELECT raw_string FROM jid WHERE _id = ?",
                        (sender_jid_row_id,),
                    )
                    v_jid_row = cur.fetchone()
                    v_jid_str = v_jid_row[0] if v_jid_row else ""

                sel_hashes = decrypt_poll_vote_payload(
                    enc_payload,
                    enc_iv,
                    p_key_id,
                    p_creator_jid,
                    v_jid_str,
                    orig_secret,
                )

    if vote_opt_cols and add_on_id and sel_hashes and poll_opt_cols:
        cur.execute(
            "SELECT _id, option_name, option_sha256 FROM message_poll_option WHERE message_row_id = ?",
            (parent_row_id,),
        )
        opt_lookup: dict[bytes, int] = {}
        for opt_r in cur.fetchall():
            opt_id, opt_name, opt_sha = opt_r[0], opt_r[1], opt_r[2]
            if opt_sha:
                try:
                    h = base64.b64decode(opt_sha)
                    opt_lookup[h] = opt_id
                except (ValueError, Exception):
                    pass
            if opt_name:
                h_name = hashlib.sha256(opt_name.encode("utf-8")).digest()
                opt_lookup[h_name] = opt_id

        for h in sel_hashes:
            if h in opt_lookup:
                cur.execute(
                    "INSERT INTO message_add_on_poll_vote_selected_option (message_add_on_row_id, message_poll_option_id) VALUES (?, ?)",
                    (add_on_id, opt_lookup[h]),
                )

        cur.execute(
            "UPDATE message_poll_option SET vote_total = ("
            "  SELECT COUNT(DISTINCT ps.message_add_on_row_id) "
            "  FROM message_add_on_poll_vote_selected_option ps "
            "  JOIN message_add_on mao ON mao._id = ps.message_add_on_row_id "
            "  WHERE ps.message_poll_option_id = message_poll_option._id AND mao.parent_message_row_id = ?"
            ") WHERE message_row_id = ?",
            (parent_row_id, parent_row_id),
        )

    return True

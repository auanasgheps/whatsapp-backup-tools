"""Per-chat starred message count queries across Android, iOS, and preserved DBs."""

from __future__ import annotations

import sqlite3

from ..sql_builder import _resolve_android_chat_row_ids
from ._dialects import _resolve_ios_chat_session_pks


def _count_chat_starred(
    wa_conn: sqlite3.Connection | None,
    pres_conn: sqlite3.Connection | None,
    source_type: str | None,
    target_chat_id: str,
    row_ids_cache: dict[tuple[str, str], list[int]],
) -> int:
    """Return exact count of starred messages in a chat across live + preserved DBs."""
    live_cnt = 0
    if wa_conn is not None and source_type == "android":
        has_msg = wa_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message'"
        ).fetchone()
        if has_msg:
            m_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(message)").fetchall()}
            if "starred" in m_cols:
                clean_target = (
                    target_chat_id.split(":")[0] if ":" in target_chat_id else target_chat_id
                )
                has_chat = bool(
                    wa_conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat'"
                    ).fetchone()
                )
                has_jid = bool(
                    wa_conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jid'"
                    ).fetchone()
                )
                if has_chat and has_jid:
                    resolved_ids = _resolve_android_chat_row_ids(
                        wa_conn, clean_target, "contact", row_ids_cache
                    )
                    if resolved_ids:
                        r_ph = ",".join("?" * len(resolved_ids))
                        cnt_row = wa_conn.execute(
                            f"SELECT COUNT(*) FROM message WHERE starred = 1 AND chat_row_id IN ({r_ph})",
                            resolved_ids,
                        ).fetchone()
                        live_cnt = int(cnt_row[0]) if cnt_row else 0
                    elif clean_target.isdigit():
                        cnt_row = wa_conn.execute(
                            "SELECT COUNT(*) FROM message WHERE starred = 1 AND chat_row_id = ?",
                            (int(clean_target),),
                        ).fetchone()
                        live_cnt = int(cnt_row[0]) if cnt_row else 0
                else:
                    param_val = int(clean_target) if clean_target.isdigit() else clean_target
                    cnt_row = wa_conn.execute(
                        "SELECT COUNT(*) FROM message WHERE starred = 1 AND chat_row_id = ?",
                        (param_val,),
                    ).fetchone()
                    live_cnt = int(cnt_row[0]) if cnt_row else 0
    elif wa_conn is not None and source_type == "ios":
        has_msg = wa_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ZWAMESSAGE'"
        ).fetchone()
        if has_msg:
            m_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(ZWAMESSAGE)").fetchall()}
            if "ZSTARRED" in m_cols:
                sess_pks = _resolve_ios_chat_session_pks(wa_conn, target_chat_id)
                if sess_pks:
                    s_ph = ",".join("?" * len(sess_pks))
                    cnt_row = wa_conn.execute(
                        f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZSTARRED = 1 AND ZCHATSESSION IN ({s_ph})",
                        list(sess_pks),
                    ).fetchone()
                    live_cnt = int(cnt_row[0]) if cnt_row else 0
                else:
                    cnt_row = wa_conn.execute(
                        "SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZSTARRED = 1 AND ZCHATSESSION = ?",
                        (target_chat_id,),
                    ).fetchone()
                    live_cnt = int(cnt_row[0]) if cnt_row else 0

    pres_cnt = 0
    if pres_conn is not None:
        has_pres = pres_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preserved_messages'"
        ).fetchone()
        if has_pres:
            p_cols = {
                r[1] for r in pres_conn.execute("PRAGMA table_info(preserved_messages)").fetchall()
            }
            if "is_starred" in p_cols:
                cnt_row = pres_conn.execute(
                    "SELECT COUNT(*) FROM preserved_messages WHERE is_starred = 1 AND chat_id = ?",
                    (target_chat_id,),
                ).fetchone()
                pres_cnt = int(cnt_row[0]) if cnt_row else 0
    return live_cnt + pres_cnt

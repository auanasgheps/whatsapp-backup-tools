"""Poll message hydration across Android and iOS."""

from __future__ import annotations

import collections
import sqlite3

from ..protobuf import _parse_ios_poll_blob


def _hydrate_poll_rows(rows: list, source_type: str, wa_conn: sqlite3.Connection) -> None:
    """Hydrate poll structured data for poll messages in rows."""
    if not rows or wa_conn is None:
        return

    if source_type == "android":
        ctx = None
        try:
            from ..context import get_viewer_context

            ctx = get_viewer_context()
        except Exception:
            ctx = None

        if ctx is not None:
            has_poll = ctx.caps.has_message_poll
            has_add_on = ctx.caps.has_message_add_on
        else:
            tables = {
                r[0]
                for r in wa_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            has_poll = "message_poll" in tables
            has_add_on = False
            if "message_add_on" in tables:
                mao_cols = {
                    r[1] for r in wa_conn.execute("PRAGMA table_info(message_add_on)").fetchall()
                }
                has_add_on = "message_add_on_type" in mao_cols

        candidate_mids = [
            r["msg_id"] for r in rows if r.get("media_type") != "poll" and r.get("msg_id")
        ]
        if candidate_mids:
            c_ph = ",".join("?" * len(candidate_mids))
            db_poll_mids = set()
            if has_poll:
                try:
                    db_poll_mids.update(
                        r[0]
                        for r in wa_conn.execute(
                            f"SELECT message_row_id FROM message_poll WHERE message_row_id IN ({c_ph})",
                            candidate_mids,
                        ).fetchall()
                    )
                except sqlite3.OperationalError:
                    pass
            if has_add_on:
                try:
                    db_poll_mids.update(
                        r[0]
                        for r in wa_conn.execute(
                            f"SELECT parent_message_row_id FROM message_add_on WHERE parent_message_row_id IN ({c_ph}) AND message_add_on_type = 67",
                            candidate_mids,
                        ).fetchall()
                    )
                except sqlite3.OperationalError:
                    pass
            for r in rows:
                if r.get("msg_id") in db_poll_mids:
                    r["media_type"] = "poll"

    poll_rows = [r for r in rows if r.get("media_type") == "poll"]
    if not poll_rows:
        return

    if source_type == "android":
        tables = {
            r[0]
            for r in wa_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        mids = [r["msg_id"] for r in poll_rows]
        ph = ",".join("?" * len(mids))

        meta_map = {}
        if "message_poll" in tables:
            try:
                meta_rows = wa_conn.execute(
                    f"SELECT message_row_id, selectable_options_count FROM message_poll WHERE message_row_id IN ({ph})",
                    mids,
                ).fetchall()
                meta_map = {r["message_row_id"]: r["selectable_options_count"] for r in meta_rows}
            except sqlite3.OperationalError:
                pass

        opt_rows = []
        if "message_poll_option" in tables:
            try:
                opt_rows = wa_conn.execute(
                    f"SELECT _id, message_row_id, option_name, vote_total FROM message_poll_option WHERE message_row_id IN ({ph}) ORDER BY _id ASC",
                    mids,
                ).fetchall()
            except sqlite3.OperationalError:
                pass

        user_voted_options = set()
        voter_counts = {}
        addon_votes_by_opt = {}
        if "message_add_on" in tables:
            mao_cols = {
                r[1] for r in wa_conn.execute("PRAGMA table_info(message_add_on)").fetchall()
            }
            if "message_add_on_type" in mao_cols:
                try:
                    vc_rows = wa_conn.execute(
                        f"""
                        SELECT parent_message_row_id, COUNT(DISTINCT _id) AS voter_cnt
                        FROM message_add_on
                        WHERE parent_message_row_id IN ({ph}) AND message_add_on_type = 67
                        GROUP BY parent_message_row_id
                        """,
                        mids,
                    ).fetchall()
                    voter_counts = {r["parent_message_row_id"]: r["voter_cnt"] for r in vc_rows}
                except sqlite3.OperationalError:
                    pass

                if "message_add_on_poll_vote_selected_option" in tables:
                    try:
                        user_v_rows = wa_conn.execute(
                            f"""
                            SELECT ps.message_poll_option_id
                            FROM message_add_on mao
                            JOIN message_add_on_poll_vote_selected_option ps ON ps.message_add_on_row_id = mao._id
                            WHERE mao.parent_message_row_id IN ({ph}) AND mao.from_me = 1 AND mao.message_add_on_type = 67
                            """,
                            mids,
                        ).fetchall()
                        user_voted_options = {r[0] for r in user_v_rows}
                    except sqlite3.OperationalError:
                        pass

                    try:
                        opt_ids = [opt["_id"] for opt in opt_rows]
                        if opt_ids:
                            opt_ph = ",".join("?" * len(opt_ids))
                            v_cnt_rows = wa_conn.execute(
                                f"""
                                SELECT ps.message_poll_option_id, COUNT(DISTINCT ps.message_add_on_row_id)
                                FROM message_add_on_poll_vote_selected_option ps
                                WHERE ps.message_poll_option_id IN ({opt_ph})
                                GROUP BY ps.message_poll_option_id
                                """,
                                opt_ids,
                            ).fetchall()
                            addon_votes_by_opt = {r[0]: r[1] for r in v_cnt_rows}
                    except sqlite3.OperationalError:
                        pass

        options_by_mid = collections.defaultdict(list)
        for opt in opt_rows:
            v_cnt = max(opt["vote_total"] or 0, addon_votes_by_opt.get(opt["_id"], 0))
            options_by_mid[opt["message_row_id"]].append(
                {
                    "id": opt["_id"],
                    "name": opt["option_name"] or "",
                    "vote_count": v_cnt,
                    "user_selected": opt["_id"] in user_voted_options,
                }
            )

        for r in poll_rows:
            mid = r["msg_id"]
            opts = options_by_mid.get(mid, [])
            total_votes = sum(o["vote_count"] for o in opts)
            total_voters = voter_counts.get(mid, total_votes)
            question = r.get("text_body") or "Poll"
            r["text_body"] = question
            r["poll"] = {
                "question": question,
                "multiple_answers": (meta_map.get(mid, 0) == 0),
                "total_votes": total_votes,
                "total_voters": total_voters,
                "options": opts,
            }

    elif source_type == "ios":
        tables = {
            r[0]
            for r in wa_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "ZWAMESSAGEINFO" not in tables:
            return
        mids = [r["msg_id"] for r in poll_rows]
        ph = ",".join("?" * len(mids))
        info_rows = wa_conn.execute(
            f"SELECT ZMESSAGE, ZRECEIPTINFO FROM ZWAMESSAGEINFO WHERE ZMESSAGE IN ({ph}) AND ZRECEIPTINFO IS NOT NULL",
            mids,
        ).fetchall()
        info_map = {r["ZMESSAGE"]: r["ZRECEIPTINFO"] for r in info_rows}

        for r in poll_rows:
            mid = r["msg_id"]
            blob = info_map.get(mid)
            if not blob:
                r["poll"] = None
                continue
            parsed = _parse_ios_poll_blob(bytes(blob))
            if not parsed:
                r["poll"] = None
                continue
            votes = parsed["votes"]
            opts = []
            for idx, opt_name in enumerate(parsed["options"]):
                cnt = sum(1 for v in votes if idx in v["option_indices"])
                user_selected = any(
                    idx in v["option_indices"]
                    for v in votes
                    if not v["voter_jid"] or v["voter_jid"] == "You"
                )
                opts.append(
                    {
                        "id": idx,
                        "name": opt_name,
                        "vote_count": cnt,
                        "user_selected": user_selected,
                    }
                )
            total_votes = sum(o["vote_count"] for o in opts)
            r["text_body"] = parsed["question"]
            r["poll"] = {
                "question": parsed["question"],
                "multiple_answers": parsed["multiple_answers"],
                "total_votes": total_votes,
                "total_voters": len(votes),
                "options": opts,
            }

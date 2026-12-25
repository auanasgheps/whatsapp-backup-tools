"""UI tests for calls tab, in-chat call bubbles, and call/layout UI contracts."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .conftest import set_viewport_size

pytestmark = pytest.mark.ui


def test_call_ui_refinements_and_in_chat_bubbles_e2e(tmp_path: Path, screenshot_dir: Path) -> None:
    """Validate sidebar responsive sizing, two-line call cards, in-chat call bubbles, popover, and Chat Info label."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    arch_conn = make_archive_db(arch_path)

    jid_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(jid)").fetchall()}
    if "server" not in jid_cols:
        wa_conn.execute("ALTER TABLE jid ADD COLUMN server TEXT")
    chat_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(chat)").fetchall()}
    if "hidden" not in chat_cols:
        wa_conn.execute("ALTER TABLE chat ADD COLUMN hidden INTEGER DEFAULT 0")

    wa_conn.executescript("""
        CREATE TABLE IF NOT EXISTS jid_map (lid_row_id INTEGER, jid_row_id INTEGER);
        CREATE TABLE IF NOT EXISTS call_log (
            _id INTEGER PRIMARY KEY,
            call_id TEXT,
            jid_row_id INTEGER,
            from_me INTEGER,
            timestamp INTEGER,
            video_call INTEGER,
            duration INTEGER,
            call_result INTEGER,
            group_jid_row_id INTEGER
        );
        INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15557654321', 's.whatsapp.net', '15557654321@s.whatsapp.net');
        INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '120363000999', 'g.us', '120363000999@g.us');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (10, 1, NULL, 1700000090000, 0);
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (20, 2, 'Design Sync Group', 1700000080000, 0);

        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id)
        VALUES (1, 10, 0, 1, 1700000010000, 'Ready for our quick call?', 0, 'MSG_1');
        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id)
        VALUES (2, 10, 1, 0, 1700000050000, 'Just shared the updated mockups!', 0, 'MSG_2');

        INSERT INTO call_log VALUES (101, 'call_missed_1', 1, 0, 1700000020000, 0, 0, 2, NULL);
        INSERT INTO call_log VALUES (102, 'call_video_2', 1, 1, 1700000035000, 1, 754, 1, NULL);
        INSERT INTO call_log VALUES (103, 'call_group_3', 1, 0, 1700000060000, 1, 125, 1, 2);
    """)
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15557654321', 'Elena Vance (15557654321)', 'Elena Vance')"
    )
    arch_conn.commit()
    arch_conn.close()

    port = find_free_port()
    app = create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    server_thread = threading.Thread(
        target=lambda: app.run(port=port, use_reloader=False),
        daemon=True,
    )
    server_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(30):
        try:
            with urllib.request.urlopen(f"{base_url}/api/chats", timeout=1.0) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.1)

    from .cdp_driver import find_free_port

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile_calls"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        # 1. Wait for app bootstrap and verify sidebar width responsiveness at 1280x800 vs 1920x1080
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.getElementById('sidebar') && document.querySelectorAll('.chat-item').length >= 1)",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        set_viewport_size(session, 1280, 800)
        w_1280_med = session.evaluate(
            """
            (() => {
                window.__testErrors = [];
                window.__badFetches = [];
                window.addEventListener('error', e => window.__testErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__testErrors.push(String(e.reason || e)));
                const origFetch = window.fetch;
                window.fetch = async (...args) => {
                    const res = await origFetch(...args);
                    if (!res.ok) window.__badFetches.push({ url: String(args[0]), status: res.status });
                    return res;
                };
                return document.getElementById('sidebar').getBoundingClientRect().width;
            })()
            """,
            10.0,
        )
        assert isinstance(w_1280_med, (int, float))

        set_viewport_size(session, 1920, 1080)
        size_metrics = session.evaluate(
            """
            (async () => {
                await new Promise(r => setTimeout(r, 100));
                const medW = document.getElementById('sidebar').getBoundingClientRect().width;
                document.getElementById('settings-btn').click();
                await new Promise(r => setTimeout(r, 100));
                document.querySelector('.pref-btn[data-pref="font_size"][data-value="small"]').click();
                await new Promise(r => setTimeout(r, 100));
                const smallW = document.getElementById('sidebar').getBoundingClientRect().width;
                document.querySelector('.pref-btn[data-pref="font_size"][data-value="large"]').click();
                await new Promise(r => setTimeout(r, 100));
                const largeW = document.getElementById('sidebar').getBoundingClientRect().width;
                document.querySelector('.pref-btn[data-pref="font_size"][data-value="medium"]').click();
                document.getElementById('settings-close').click();
                await new Promise(r => setTimeout(r, 100));
                return {
                    medW,
                    smallW,
                    largeW,
                    overflowX: document.documentElement.scrollWidth > window.innerWidth,
                };
            })()
            """,
            10.0,
        )
        assert isinstance(size_metrics, dict)
        assert size_metrics["medW"] > w_1280_med
        assert size_metrics["smallW"] < size_metrics["medW"] < size_metrics["largeW"]
        assert size_metrics["overflowX"] is False

        # 2. Switch to Calls tab and inspect two-line cards
        calls_ui = session.evaluate(
            """
            (async () => {
                document.getElementById('tab-btn-calls').click();
                let cards = [];
                for (let i = 0; i < 60; i++) {
                    cards = Array.from(document.querySelectorAll('#chat-list .call-item'));
                    if (cards.length >= 3) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const first = cards[0];
                const r1 = first.querySelector('.call-item-row-1').getBoundingClientRect();
                const r2 = first.querySelector('.call-item-row-2').getBoundingClientRect();
                const nameRect = first.querySelector('.call-item-name').getBoundingClientRect();
                const timeRect = first.querySelector('.call-item-time').getBoundingClientRect();
                first.click();
                await new Promise(r => setTimeout(r, 100));
                return {
                    count: cards.length,
                    row2BelowRow1: r2.top >= r1.bottom - 1,
                    sameLineNoTimeOverlap: timeRect.top >= r1.bottom - 1 && nameRect.right <= first.querySelector('.call-item-media-icon').getBoundingClientRect().left + 1,
                    cardHeight: first.getBoundingClientRect().height,
                };
            })()
            """,
            10.0,
        )
        assert calls_ui["count"] == 3
        assert calls_ui["row2BelowRow1"] is True
        assert calls_ui["sameLineNoTimeOverlap"] is True
        assert calls_ui["cardHeight"] >= 56
        session.capture_screenshot(screenshot_dir / "calls_list_two_line.png", 5.0)

        # 3. Open Elena Vance 1:1 chat and inspect chronological in-chat call bubbles + info popover + Chat Info
        chat_ui = session.evaluate(
            """
            (async () => {
                document.getElementById('tab-btn-chats').click();
                for (let i = 0; i < 40; i++) {
                    if (document.querySelector('.chat-item[data-id="15557654321"]')) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                document.querySelector('.chat-item[data-id="15557654321"]').click();
                let callRows = [];
                for (let i = 0; i < 60; i++) {
                    callRows = Array.from(document.querySelectorAll('.msg-row .msg-bubble.call-event'));
                    const loadingEl = document.getElementById('chat-loading');
                    if (callRows.length === 2 && loadingEl && loadingEl.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const allRows = Array.from(document.querySelectorAll('#message-scroll .msg-row')).map(r => r.dataset.msgId);
                const bubble = callRows[0];
                const bubbleBorder = getComputedStyle(bubble).borderTopWidth;
                const infoBtn = bubble.querySelector('button.msg-info-btn');
                infoBtn.click();
                await new Promise(r => setTimeout(r, 150));
                const popup = document.getElementById('msg-details-popup');
                const popupText = popup ? popup.textContent : '';
                const popupVisible = popup ? popup.classList.contains('visible') : false;

                document.getElementById('chat-info-btn').click();
                let infoText = '';
                for (let i = 0; i < 40; i++) {
                    const body = document.getElementById('chat-info-body');
                    if (body && body.textContent.includes('Calls')) {
                        infoText = body.textContent;
                        break;
                    }
                    await new Promise(r => setTimeout(r, 100));
                }
                return {
                    callCount: callRows.length,
                    allRows,
                    bubbleBorder,
                    popupVisible,
                    popupText,
                    infoHasCallsLabel: infoText.includes('Calls') && !infoText.includes('Preserved calls'),
                    errors: window.__testErrors,
                    badFetches: window.__badFetches,
                };
            })()
            """,
            15.0,
        )
        assert chat_ui["errors"] == []
        assert chat_ui["badFetches"] == []
        assert chat_ui["callCount"] == 2
        assert chat_ui["allRows"] == ["1", "call:call_missed_1", "call:call_video_2", "2"]
        assert chat_ui["bubbleBorder"] == "0px"
        assert chat_ui["popupVisible"] is True
        assert (
            "voice call" in chat_ui["popupText"].lower()
            or "video call" in chat_ui["popupText"].lower()
        )
        assert chat_ui["infoHasCallsLabel"] is True

        # Close Chat Info & popup, then capture dark + light visual evidence screenshots
        session.evaluate(
            """
            (() => {
                document.getElementById('chat-info-close')?.click();
                document.getElementById('msg-details-popup')?.classList.remove('visible');
            })()
            """,
            3.0,
        )
        session.capture_screenshot(screenshot_dir / "in_chat_call_bubbles.png", 5.0)

        session.evaluate(
            """
            (async () => {
                document.getElementById('settings-btn').click();
                await new Promise(r => setTimeout(r, 100));
                document.querySelector('.pref-btn[data-pref="theme"][data-value="light"]').click();
                document.getElementById('settings-close').click();
                await new Promise(r => setTimeout(r, 150));
            })()
            """,
            5.0,
        )
        session.capture_screenshot(screenshot_dir / "in_chat_call_bubbles_light.png", 5.0)
    finally:
        session.close()


def test_review_fix_ui_contracts(tmp_path: Path) -> None:
    """Verify #message-scroll flex layout, archived call-moment return tab, call-dir-label, and disabled tab classes."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    arch_conn = make_archive_db(arch_path)

    jid_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(jid)").fetchall()}
    if "server" not in jid_cols:
        wa_conn.execute("ALTER TABLE jid ADD COLUMN server TEXT")
    chat_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(chat)").fetchall()}
    if "hidden" not in chat_cols:
        wa_conn.execute("ALTER TABLE chat ADD COLUMN hidden INTEGER DEFAULT 0")
    if "archived" not in chat_cols:
        wa_conn.execute("ALTER TABLE chat ADD COLUMN archived INTEGER DEFAULT 0")

    wa_conn.executescript("""
        CREATE TABLE IF NOT EXISTS call_log (
            _id INTEGER PRIMARY KEY,
            call_id TEXT NOT NULL,
            jid_row_id INTEGER NOT NULL,
            from_me INTEGER NOT NULL,
            timestamp INTEGER NOT NULL,
            video_call INTEGER,
            duration INTEGER,
            call_result INTEGER,
            group_jid_row_id INTEGER
        );
        INSERT INTO jid (_id, user, server, raw_string)
        VALUES (1, '15551112222', 's.whatsapp.net', '15551112222@s.whatsapp.net'),
               (2, '15553334444', 's.whatsapp.net', '15553334444@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700000090000, 0, 0),
               (20, 2, NULL, 1700000080000, 0, 1);
        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id)
        VALUES (1, 10, 0, 1, 1700000010000, 'Active msg', 0, 'M1'),
               (2, 20, 0, 2, 1700000020000, 'Archived call context', 0, 'M2');
        INSERT INTO call_log VALUES (101, 'arch_call_1', 2, 1, 1700000025000, 0, 40, 1, NULL);
    """)
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15551112222', 'Alice (15551112222)', 'Alice')"
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15553334444', 'Archived Bob (15553334444)', 'Archived Bob')"
    )
    arch_conn.commit()
    arch_conn.close()

    port = find_free_port()
    app = create_app(tmp_path, rescan=False)
    app.config["TESTING"] = True
    server_thread = threading.Thread(
        target=lambda: app.run(port=port, use_reloader=False),
        daemon=True,
    )
    server_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(30):
        try:
            with urllib.request.urlopen(f"{base_url}/api/chats", timeout=1.0) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.1)

    from .cdp_driver import find_free_port

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile_fixes"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.getElementById('sidebar') && document.querySelector('.chat-item[data-id=\"15551112222\"]'))",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        res = session.evaluate(
            """
            (async () => {
                window.__fixErrors = [];
                window.__fixBadFetches = [];
                window.addEventListener('error', e => window.__fixErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__fixErrors.push(String(e.reason || e)));
                const origFetch = window.fetch;
                window.fetch = async (...args) => {
                    const r = await origFetch(...args);
                    if (!r.ok) window.__fixBadFetches.push({ url: String(args[0]), status: r.status });
                    return r;
                };

                // 1. Open active chat -> #message-scroll must stay display:flex
                document.querySelector('.chat-item[data-id="15551112222"]').click();
                for (let i = 0; i < 40; i++) {
                    const loadingEl = document.getElementById('chat-loading');
                    if (loadingEl && loadingEl.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const scroll = document.getElementById('message-scroll');
                const directDisplay = getComputedStyle(scroll).display;

                // 2. Switch to Calls and back to Chats -> #message-scroll must restore as flex
                document.getElementById('tab-btn-calls').click();
                let callCard = null;
                for (let i = 0; i < 50; i++) {
                    callCard = document.querySelector('#chat-list .call-item');
                    if (callCard) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                callCard.click();
                await new Promise(r => setTimeout(r, 100));
                const dirLabel = document.querySelector('#call-inspect-dir .call-dir-label');
                const dirFontWeight = dirLabel ? getComputedStyle(dirLabel).fontWeight : '';

                document.getElementById('tab-btn-chats').click();
                await new Promise(r => setTimeout(r, 50));
                const restoredDisplay = getComputedStyle(scroll).display;

                // 3. Jump from archived chat's call moment -> check flex & Return switches to archived tab
                document.getElementById('tab-btn-calls').click();
                let jumpCallCard = null;
                for (let i = 0; i < 50; i++) {
                    jumpCallCard = document.querySelector('#chat-list .call-item');
                    if (jumpCallCard) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                jumpCallCard.click();
                let jumpMomentBtn = null;
                for (let i = 0; i < 40; i++) {
                    jumpMomentBtn = document.getElementById('call-inspect-jump-btn');
                    if (jumpMomentBtn && !jumpMomentBtn.disabled) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                jumpMomentBtn.click();
                let banner = null;
                for (let i = 0; i < 60; i++) {
                    banner = document.getElementById('context-jump-banner');
                    const loadingEl = document.getElementById('chat-loading');
                    if (banner && banner.style.display !== 'none' && loadingEl && loadingEl.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const jumpDisplay = getComputedStyle(scroll).display;
                const switchBtn = document.getElementById('context-jump-switch-btn');
                if (switchBtn) switchBtn.click();
                for (let i = 0; i < 40; i++) {
                    if (document.getElementById('tab-btn-archived').classList.contains('active')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const archivedActive = document.getElementById('tab-btn-archived').classList.contains('active');
                const chatsActive = document.getElementById('tab-btn-chats').classList.contains('active');

                const tabBtns = Array.from(document.querySelectorAll('#sidebar-bottom-bar .tab-btn'));
                const hasTailwindTabClasses = tabBtns.some(b => b.classList.contains('opacity-30') || b.classList.contains('pointer-events-none'));

                return {
                    directDisplay,
                    restoredDisplay,
                    jumpDisplay,
                    dirFontWeight,
                    archivedActive,
                    chatsActive,
                    hasTailwindTabClasses,
                    errors: window.__fixErrors,
                    badFetches: window.__fixBadFetches,
                };
            })()
            """,
            20.0,
        )
        assert res["errors"] == []
        assert res["badFetches"] == []
        assert res["directDisplay"] == "flex"
        assert res["restoredDisplay"] == "flex"
        assert res["jumpDisplay"] == "flex"
        assert res["dirFontWeight"] in ("600", "bold")
        assert res["archivedActive"] is True
        assert res["chatsActive"] is False
        assert res["hasTailwindTabClasses"] is False
    finally:
        session.close()

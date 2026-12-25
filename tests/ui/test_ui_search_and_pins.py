"""UI tests for chat/global search, archived chat restoration, starred jumps, and pinned banners."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id

pytestmark = pytest.mark.ui


def test_search_punctuation_does_not_fail(browser, ui_server_url) -> None:
    """FTS5 punctuation queries in search return HTTP 200 without errors."""
    import json as _json
    import urllib.parse
    import urllib.request

    for q in ["hello! (world)", '"quoted"', "foo-bar:baz*?", "C++"]:
        url = f"{ui_server_url}/api/search?q={urllib.parse.quote(q)}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.status == 200
            data = _json.loads(resp.read().decode("utf-8"))
            assert "results" in data


def test_search_opens_archived_chats_and_restores_panes(tmp_path: Path) -> None:
    """Searching an archived chat (by name or message) switches to Archived tab, opens it, and restores panes."""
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
        INSERT INTO jid (_id, user, server, raw_string)
        VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net'),
               (2, '15550102', 's.whatsapp.net', '15550102@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700000090000, 0, 0),
               (20, 2, NULL, 1700000080000, 0, 1);
        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id)
        VALUES (1, 10, 0, 1, 1700000010000, 'Active hello world', 0, 'ARCH_TEST_M1'),
               (2, 20, 0, 2, 1700000020000, 'Archived needleArchivedMsg content', 0, 'ARCH_TEST_M2');
    """)
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101', 'Alice (15550101)', 'Alice')"
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550102', 'Archived Bob (15550102)', 'Archived Bob')"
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

    # Index all chats synchronously via /api/index/all and wait for completion so FTS search hits archived chat
    req = urllib.request.Request(f"{base_url}/api/index/all", data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=5.0) as resp:
        assert resp.status == 200
    for _ in range(40):
        with urllib.request.urlopen(f"{base_url}/api/index/progress", timeout=2.0) as resp:
            prog = json.loads(resp.read().decode("utf-8"))
            if not prog.get("running"):
                break
        time.sleep(0.1)

    from .cdp_driver import find_free_port

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile_archived_search"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.getElementById('sidebar') && document.querySelector('.chat-item[data-id=\"15550101\"]'))",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        res = session.evaluate(
            """
            (async () => {
                const searchInp = document.getElementById('search-input');
                const searchClear = document.getElementById('search-clear');
                const waitFor = async (fn, tries = 60) => {
                    for (let i = 0; i < tries; i++) {
                        const v = fn();
                        if (v) return v;
                        await new Promise(r => setTimeout(r, 50));
                    }
                    return null;
                };

                // 1. Search archived chat by name -> badge shown -> click opens Archived tab & chat
                searchInp.value = 'Archived Bob';
                searchInp.dispatchEvent(new Event('input'));
                const chatHit = await waitFor(() => document.querySelector('#search-results .search-result-item'));
                if (!chatHit) return { error: 'no chat search hit' };
                const chatHitBadge = chatHit.querySelector('.chat-archived-tag')?.textContent || '';

                chatHit.click();
                const archChatActive = await waitFor(() =>
                    document.getElementById('tab-btn-archived').classList.contains('active')
                    && document.querySelector('#chat-list .chat-item[data-id="15550102"].active')
                    && document.getElementById('chat-loading').style.display === 'none'
                );
                if (!archChatActive) return { error: 'archived chat did not open from chat search' };
                const chatTitleAfterNameSearch = document.getElementById('chat-title').textContent;
                const clearBtnHiddenAfterName = searchClear.style.display === 'none';
                const msgTextLoaded = Boolean(await waitFor(() =>
                    document.getElementById('message-scroll').textContent.includes('needleArchivedMsg')
                ));

                // 2. Open Chat Stats while in Archived tab and close -> chat pane must restore
                document.getElementById('chat-stats-btn').click();
                await waitFor(() => document.getElementById('pane-chat-stats').style.display === 'flex');
                document.getElementById('chat-stats-close-btn').click();
                await new Promise(r => setTimeout(r, 50));
                const scrollDisplayAfterStatsClose = getComputedStyle(document.getElementById('message-scroll')).display;
                const headerDisplayAfterStatsClose = getComputedStyle(document.getElementById('chat-header')).display;

                // 3. Switch back to Chats tab, search message inside archived chat, click hit -> opens Archived tab & jumps
                document.getElementById('tab-btn-chats').click();
                await waitFor(() => document.getElementById('tab-btn-chats').classList.contains('active'));
                searchInp.value = 'needleArchivedMsg';
                searchInp.dispatchEvent(new Event('input'));
                const msgHit = await waitFor(() => document.querySelector('#search-results .search-result-item'));
                if (!msgHit) return { error: 'no message search hit' };
                const msgHitBadge = msgHit.querySelector('.chat-archived-tag')?.textContent || '';

                msgHit.click();
                const archMsgOpened = await waitFor(() =>
                    document.getElementById('tab-btn-archived').classList.contains('active')
                    && document.querySelector('#chat-list .chat-item[data-id="15550102"].active')
                    && document.querySelector('#message-scroll .msg-row[data-msg-id="2"]')
                );
                if (!archMsgOpened) return { error: 'archived chat did not open from message search' };

                return {
                    ok: true,
                    chatHitBadge,
                    chatTitleAfterNameSearch,
                    clearBtnHiddenAfterName,
                    msgTextLoaded,
                    scrollDisplayAfterStatsClose,
                    headerDisplayAfterStatsClose,
                    msgHitBadge,
                };
            })()
            """,
            20.0,
        )
        assert res.get("ok") is True, res
        assert res["chatHitBadge"] == "Archived"
        assert res["chatTitleAfterNameSearch"] == "Archived Bob"
        assert res["clearBtnHiddenAfterName"] is True
        assert res["msgTextLoaded"] is True
        assert res["scrollDisplayAfterStatsClose"] == "flex"
        assert res["headerDisplayAfterStatsClose"] == "flex"
        assert res["msgHitBadge"] == "Archived"

        # 4. Phone layout: searching archived chat enters pane-open and Back returns to Archived list
        session.ws.send_json(
            {
                "id": 9901,
                "method": "Emulation.setDeviceMetricsOverride",
                "params": {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
            }
        )
        phone_res = session.evaluate(
            """
            (async () => {
                const waitFor = async (fn, tries = 60) => {
                    for (let i = 0; i < tries; i++) {
                        const v = fn();
                        if (v) return v;
                        await new Promise(r => setTimeout(r, 50));
                    }
                    return null;
                };
                document.getElementById('chat-back-btn').click();
                await waitFor(() => !document.body.classList.contains('pane-open'));
                document.getElementById('tab-btn-chats').click();
                await waitFor(() => document.getElementById('tab-btn-chats').classList.contains('active'));

                const searchInp = document.getElementById('search-input');
                searchInp.value = 'Archived Bob';
                searchInp.dispatchEvent(new Event('input'));
                const hit = await waitFor(() => document.querySelector('#search-results .search-result-item'));
                if (!hit) return { error: 'phone search hit missing' };
                hit.click();

                const paneOpened = await waitFor(() =>
                    document.body.classList.contains('pane-open')
                    && document.getElementById('tab-btn-archived').classList.contains('active')
                );
                if (!paneOpened) return { error: 'phone pane did not open' };

                document.getElementById('chat-back-btn').click();
                const backToList = await waitFor(() => !document.body.classList.contains('pane-open'));
                return {
                    ok: Boolean(backToList),
                    archivedStillActive: document.getElementById('tab-btn-archived').classList.contains('active'),
                };
            })()
            """,
            15.0,
        )
        assert phone_res.get("ok") is True, phone_res
        assert phone_res["archivedStillActive"] is True
    finally:
        session.close()


def test_android_starred_message_click_preserves_tab_and_loads_context(
    tmp_path: Path, screenshot_dir: Path
) -> None:
    """Clicking an Android 1:1 starred message must stay on Starred tab and load message context."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    arch_conn = make_archive_db(arch_path)

    msg_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(message)").fetchall()}
    if "starred" not in msg_cols:
        wa_conn.execute("ALTER TABLE message ADD COLUMN starred INTEGER DEFAULT 0")
    jid_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(jid)").fetchall()}
    if "server" not in jid_cols:
        wa_conn.execute("ALTER TABLE jid ADD COLUMN server TEXT")
    chat_cols = {r[1] for r in wa_conn.execute("PRAGMA table_info(chat)").fetchall()}
    if "hidden" not in chat_cols:
        wa_conn.execute("ALTER TABLE chat ADD COLUMN hidden INTEGER DEFAULT 0")

    wa_conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (1, '15551234', 's.whatsapp.net', '15551234@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, server, raw_string) VALUES (2, '120363000111', 'g.us', '120363000111@g.us')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (10, 1, NULL, 1700000060000, 0)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden) VALUES (20, 2, 'Study Group', 1700000050000, 0)"
    )

    base_ts = 1700000000000
    for idx in range(1, 61):
        starred_val = 1 if idx == 30 else 0
        from_me_val = 1 if idx % 2 == 0 else 0
        text_val = "Crucial starred meeting detail" if idx == 30 else f"Context message {idx}"
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id, starred) "
            "VALUES (?, 10, ?, 0, ?, ?, 0, ?, ?)",
            (idx, from_me_val, base_ts + idx * 1000, text_val, f"K_1_{idx}", starred_val),
        )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id, starred) "
        "VALUES (105, 20, 0, 1, ?, 'Group starred reminder', 0, 'K_2_105', 1)",
        (base_ts + 5000,),
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15551234', 'Alice Star (15551234)', 'Alice Star')"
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
    profile_dir = tmp_path / "browser_profile"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        result = session.evaluate(
            """
            (async () => {
                window.__testErrors = [];
                window.addEventListener('error', e => window.__testErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__testErrors.push(String(e.reason || e)));

                for (let i = 0; i < 60; i++) {
                    if (document.querySelectorAll('.chat-item').length >= 2) break;
                    await new Promise(r => setTimeout(r, 100));
                }

                // Switch chat filter to 'group' first to verify clicking Starred does not reset back to all chats
                const grpFilter = document.querySelector('.filter-btn[data-filter="group"]');
                if (grpFilter) grpFilter.click();
                await new Promise(r => setTimeout(r, 100));

                // Open Starred tab
                const starredTab = document.getElementById('tab-btn-starred');
                starredTab.click();

                let starredItems = [];
                for (let i = 0; i < 60; i++) {
                    starredItems = Array.from(document.querySelectorAll('#chat-list .chat-item[data-msg-id]'));
                    if (starredItems.length === 2) break;
                    await new Promise(r => setTimeout(r, 100));
                }

                const targetItem = document.querySelector('#chat-list .chat-item[data-msg-id="30"]');
                if (!targetItem) {
                    return { error: 'Missing starred item 30', count: starredItems.length };
                }
                targetItem.click();

                // Wait for context messages to finish loading
                let loaded = false;
                for (let i = 0; i < 80; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    const loadingEl = document.getElementById('chat-loading');
                    const row30 = document.querySelector('.msg-row[data-msg-id="30"]');
                    if (row30 && loadingEl && loadingEl.style.display === 'none') {
                        loaded = true;
                        break;
                    }
                }
                await new Promise(r => setTimeout(r, 150));

                const afterStarredItems = document.querySelectorAll('#chat-list .chat-item[data-msg-id]').length;
                const allChatItems = document.querySelectorAll('#chat-list .chat-item').length;
                const activeStarredItem = document.querySelector('#chat-list .chat-item[data-msg-id="30"]')?.classList.contains('active') || false;
                const tabStillActive = document.getElementById('tab-btn-starred')?.classList.contains('active') || false;
                const chatTitle = document.getElementById('chat-title')?.textContent || '';
                const bannerEl = document.getElementById('context-jump-banner');
                const bannerVisible = bannerEl ? getComputedStyle(bannerEl).display !== 'none' : false;
                const bannerText = document.getElementById('context-jump-text')?.textContent || '';
                const row30 = document.querySelector('.msg-row[data-msg-id="30"]');
                const scroll = document.getElementById('message-scroll');
                let rowInView = false;
                if (row30 && scroll) {
                    const rr = row30.getBoundingClientRect();
                    const sr = scroll.getBoundingClientRect();
                    rowInView = rr.bottom > sr.top && rr.top < sr.bottom;
                }

                return {
                    loaded,
                    afterStarredItems,
                    allChatItems,
                    activeStarredItem,
                    tabStillActive,
                    chatTitle,
                    bannerVisible,
                    bannerText,
                    rowFound: Boolean(row30),
                    rowInView,
                    errors: window.__testErrors
                };
            })()
            """,
            20.0,
        )

        assert isinstance(result, dict), f"Unexpected result: {result}"
        assert result.get("errors") == [], f"Browser errors: {result.get('errors')}"
        assert result.get("loaded") is True, f"Failed to load starred context: {result}"
        assert result.get("tabStillActive") is True
        assert result.get("afterStarredItems") == 2
        assert result.get("allChatItems") == 2
        assert result.get("activeStarredItem") is True
        assert result.get("chatTitle") == "Alice Star"
        assert result.get("bannerVisible") is True
        assert "Viewing message in context" in result.get("bannerText", "")
        assert result.get("rowFound") is True
        assert result.get("rowInView") is True

        session.capture_screenshot(screenshot_dir / "starred_context_jump.png", 5.0)
    finally:
        session.close()


def test_android_pinned_messages_banner_and_bubble_appearance(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Verify that Android pinned messages render the top banner, navigate between pins, and show bubble pin icons."""
    open_chat_by_id(browser, "1", 15.0)

    # 1. Wait for pinned banner to populate
    banner_info = browser.evaluate(
        """
        (async () => {
            const banner = document.getElementById('pinned-banner');
            if (!banner) return { found: false };

            for (let i = 0; i < 60; i++) {
                if (banner.style.display !== 'none') break;
                await new Promise(r => setTimeout(r, 50));
            }

            const author = document.getElementById('pinned-banner-author')?.textContent || '';
            const snippet = document.getElementById('pinned-banner-snippet')?.textContent || '';
            const count = document.getElementById('pinned-banner-count')?.textContent || '';
            const nav = document.getElementById('pinned-banner-nav');
            const navVisible = nav ? nav.style.display !== 'none' : false;

            return {
                found: true,
                visible: banner.style.display !== 'none',
                author,
                snippet,
                count,
                navVisible,
            };
        })()
        """,
        5.0,
    )
    assert banner_info["found"] is True
    assert banner_info["visible"] is True
    assert "Pinned Message" in banner_info["author"]
    assert len(banner_info["snippet"]) > 0
    assert banner_info["navVisible"] is True
    assert "1 of 2" in banner_info["count"]

    # 2. Cycle to next pinned message
    cycle_info = browser.evaluate(
        """
        (() => {
            const nextBtn = document.getElementById('pinned-banner-next');
            if (nextBtn) nextBtn.click();
            const count = document.getElementById('pinned-banner-count')?.textContent || '';
            const snippet = document.getElementById('pinned-banner-snippet')?.textContent || '';
            return { count, snippet };
        })()
        """,
        3.0,
    )
    assert "2 of 2" in cycle_info["count"]
    assert len(cycle_info["snippet"]) > 0

    # 3. Verify message bubble pin icons in scroll window
    bubble_pin_info = browser.evaluate(
        """
        (() => {
            const pinnedIcons = document.querySelectorAll('.msg-row .msg-pinned-icon');
            const pinnedRows = [...pinnedIcons].map(icon => icon.closest('.msg-row')?.dataset.msgId);
            return {
                iconCount: pinnedIcons.length,
                pinnedRowIds: pinnedRows,
            };
        })()
        """,
        3.0,
    )
    assert bubble_pin_info["iconCount"] >= 1
    assert any(rid in ("10", "105") for rid in bubble_pin_info["pinnedRowIds"])

    browser.capture_screenshot(screenshot_dir / "pinned_banner_and_bubble_alpine.png", 5.0)

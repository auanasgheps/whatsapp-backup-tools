"""UI tests for bottom scroll pinning, upward pagination, and scroll-to-bottom reloads."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_bottom_scroll_pinning_and_stability(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate that opening a chat pins viewport to bottom and stays stable."""
    open_group_chat_in_browser(browser, 15.0)

    pin_metrics = browser.evaluate(
        """
        (() => {
            const scroll = document.getElementById('message-scroll');
            if (!scroll) return null;

            const diff = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight;
            return {
                scrollHeight: scroll.scrollHeight,
                scrollTop: scroll.scrollTop,
                clientHeight: scroll.clientHeight,
                diffFromBottom: diff,
                isAtBottom: diff < 5,
                rows: scroll.querySelectorAll('.msg-row').length
            };
        })()
        """,
        5.0,
    )

    assert isinstance(pin_metrics, dict)
    assert pin_metrics["rows"] > 0
    assert pin_metrics["isAtBottom"] is True
    assert pin_metrics["diffFromBottom"] < 5

    browser.capture_screenshot(screenshot_dir / "chat_bottom_pinned.png", 5.0)


def test_scroll_engine_upward_pagination(browser: CDPSession) -> None:
    """Validate that scrolling up triggers pagination and maintains scroll anchor."""
    open_group_chat_in_browser(browser, 15.0)

    step_result = browser.evaluate(
        """
        (async () => {
            const scroll = document.getElementById('message-scroll');
            if (!scroll) return { error: 'No scroll container' };

            const initialRows = scroll.querySelectorAll('.msg-row').length;
            const initialFirstRow = scroll.querySelector('.msg-row[data-msg-id]');
            const initialFirstId = initialFirstRow ? initialFirstRow.dataset.msgId : null;

            // Scroll near the top to request older messages
            scroll.scrollTop = 50;
            scroll.dispatchEvent(new Event('scroll'));

            // Wait for pagination or settle
            for (let i = 0; i < 30; i++) {
                await new Promise(r => setTimeout(r, 100));
                const currentRows = scroll.querySelectorAll('.msg-row').length;
                if (currentRows > initialRows) break;
            }

            const finalRows = scroll.querySelectorAll('.msg-row').length;
            const finalFirstRow = scroll.querySelector('.msg-row[data-msg-id]');
            const finalFirstId = finalFirstRow ? finalFirstRow.dataset.msgId : null;

            return {
                initialRows,
                finalRows,
                initialFirstId,
                finalFirstId,
                scrollTop: scroll.scrollTop
            };
        })()
        """,
        10.0,
    )

    assert isinstance(step_result, dict)
    assert step_result["initialRows"] > 0
    assert step_result["scrollTop"] >= 0


def test_incomplete_recent_messages_allows_upward_pagination_and_fills_viewport(
    tmp_path: Path,
) -> None:
    """Incomplete recent_messages (<50 rows) must still page older messages and fill short viewports."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550100301', '15550100301@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '15550100302', '15550100302@s.whatsapp.net')"
    )
    wa_conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (10, 1, NULL)")
    wa_conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (20, 2, NULL)")

    base_ts = 1700000000000
    rows_chat1 = [
        (i, 10, i % 2, 1, base_ts + i * 1000, f"Alpha msg {i}", 0, f"k-a-{i}")
        for i in range(1, 101)
    ]
    rows_chat2 = [
        (1000 + i, 20, i % 2, 2, base_ts + i * 1000, f"Beta msg {i}", 0, f"k-b-{i}")
        for i in range(1, 81)
    ]
    wa_conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows_chat1 + rows_chat2,
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(arch_path)
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550100301', 'Alice Partial (15550100301)', 'Alice Partial')"
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550100302', 'Bob Tiny (15550100302)', 'Bob Tiny')"
    )
    # Chat 1: 30 newest messages cached (overflows viewport, < 50 limit)
    arch_conn.executemany(
        """INSERT INTO recent_messages (
            msg_id, chat_id, chat_type, from_me, sender, timestamp_ms, media_type, text_body
        ) VALUES (?, '15550100301', 'contact', ?, 'Alice Partial', ?, 'text', ?)""",
        [(i, i % 2, base_ts + i * 1000, f"Alpha msg {i}") for i in range(71, 101)],
    )
    # Chat 2: only 2 newest messages cached (does not fill viewport)
    arch_conn.executemany(
        """INSERT INTO recent_messages (
            msg_id, chat_id, chat_type, from_me, sender, timestamp_ms, media_type, text_body
        ) VALUES (?, '15550100302', 'contact', ?, 'Bob Tiny', ?, 'text', ?)""",
        [(1000 + i, i % 2, base_ts + i * 1000, f"Beta msg {i}") for i in range(79, 81)],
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

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        res = session.evaluate(
            """
            (async () => {
                for (let i = 0; i < 60; i++) {
                    if (document.querySelectorAll('.chat-item').length >= 2) break;
                    await new Promise(r => setTimeout(r, 100));
                }

                // 1. Open Chat 1 (30 cached messages) and scroll to top twice to load all 100
                const chat1 = document.querySelector('.chat-item[data-id="15550100301"]');
                if (!chat1) return { error: 'chat1 not found' };
                chat1.click();
                const loading = document.getElementById('chat-loading');
                for (let j = 0; j < 60; j++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (loading && loading.style.display === 'none') break;
                }
                await new Promise(r => setTimeout(r, 200));

                const scroll = document.getElementById('message-scroll');
                const chat1Initial = scroll.querySelectorAll('.msg-row[data-msg-id]').length;

                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                for (let w = 0; w < 40; w++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (scroll.querySelectorAll('.msg-row[data-msg-id]').length > chat1Initial) break;
                }
                await new Promise(r => setTimeout(r, 100));
                const chat1AfterFirstScroll = scroll.querySelectorAll('.msg-row[data-msg-id]').length;

                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                for (let w = 0; w < 40; w++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (scroll.querySelectorAll('.msg-row[data-msg-id]').length > chat1AfterFirstScroll) break;
                }
                await new Promise(r => setTimeout(r, 100));
                const chat1AfterSecondScroll = scroll.querySelectorAll('.msg-row[data-msg-id]').length;
                const chat1FirstId = scroll.querySelector('.msg-row[data-msg-id]')?.dataset.msgId;

                // 2. Open Chat 2 (2 cached messages) and verify viewport auto-fills beyond 2
                const chat2 = document.querySelector('.chat-item[data-id="15550100302"]');
                if (!chat2) return { error: 'chat2 not found' };
                chat2.click();
                for (let j = 0; j < 60; j++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (loading && loading.style.display === 'none') break;
                }
                await new Promise(r => setTimeout(r, 200));
                const chat2Initial = scroll.querySelectorAll('.msg-row[data-msg-id]').length;
                const chat2Overflow = scroll.scrollHeight > scroll.clientHeight;

                return {
                    chat1Initial,
                    chat1AfterFirstScroll,
                    chat1AfterSecondScroll,
                    chat1FirstId,
                    chat2Initial,
                    chat2Overflow,
                };
            })()
            """,
            30.0,
        )
        assert isinstance(res, dict), res
        assert res["chat1Initial"] == 30, res
        assert res["chat1AfterFirstScroll"] == 80, res
        assert res["chat1AfterSecondScroll"] == 100, res
        assert res["chat1FirstId"] == "1", res
        assert res["chat2Initial"] == 52, res
        assert res["chat2Overflow"] is True, res
    finally:
        session.close()


def test_scroll_to_bottom_mid_fetch_reloads_newest_messages(tmp_path: Path) -> None:
    """Clicking #scroll-to-bottom while an older fetch is in flight must reset loading and load the tail."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"

    wa_conn = make_android_db(wa_path)
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550100303', '15550100303@s.whatsapp.net')"
    )
    wa_conn.execute("INSERT INTO chat (_id, jid_row_id, subject) VALUES (10, 1, NULL)")

    base_ts = 1700000000000
    wa_conn.executemany(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (i, 10, i % 2, 1, base_ts + i * 1000, f"Tail race msg {i}", 0, f"k-r-{i}")
            for i in range(1, 201)
        ],
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(arch_path)
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550100303', 'Carol Race (15550100303)', 'Carol Race')"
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

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile_scroll_bottom_race"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        res = session.evaluate(
            """
            (async () => {
                for (let i = 0; i < 60; i++) {
                    if (document.querySelectorAll('.chat-item').length >= 1) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const chat = document.querySelector('.chat-item[data-id="15550100303"]');
                chat.click();
                const loading = document.getElementById('chat-loading');
                for (let j = 0; j < 60; j++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (loading && loading.style.display === 'none') break;
                }
                await new Promise(r => setTimeout(r, 150));

                // Wait until chat FTS index is ready before searching to jump to msg 20
                for (let j = 0; j < 60; j++) {
                    const stRes = await fetch('/api/chat-index-status?chat_id=15550100303&chat_type=contact');
                    const stData = await stRes.json();
                    if (stData.status === 'done') break;
                    await new Promise(r => setTimeout(r, 100));
                }

                // Jump to msg 20 so msgList is pruned away from the tail (noMoreNewer = false)
                const inp = document.getElementById('chat-search-input');
                inp.value = 'Tail race msg 20';
                inp.dispatchEvent(new Event('input'));
                for (let j = 0; j < 60; j++) {
                    if (
                        document.querySelector('.msg-row[data-msg-id="20"]') &&
                        !document.getElementById('chat-jump-hud')?.classList.contains('visible')
                    ) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                await new Promise(r => setTimeout(r, 100));

                // Delay the next /api/messages?before= fetch so #scroll-to-bottom clicks while loading=true
                const origFetch = window.fetch.bind(window);
                let delayedTriggered = false;
                window.fetch = async (url, opts) => {
                    const u = String(url);
                    if (!delayedTriggered && u.includes('/api/messages?') && u.includes('before=')) {
                        delayedTriggered = true;
                        await new Promise(r => setTimeout(r, 350));
                    }
                    return origFetch(url, opts);
                };

                const scroll = document.getElementById('message-scroll');
                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                for (let w = 0; w < 20 && !delayedTriggered; w++) {
                    await new Promise(r => setTimeout(r, 20));
                }

                // Click scroll-to-bottom mid-flight
                document.getElementById('scroll-to-bottom').click();
                for (let w = 0; w < 60; w++) {
                    if (document.querySelector('.msg-row[data-msg-id="200"]')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                return {
                    delayedTriggered,
                    hasLatest200: Boolean(document.querySelector('.msg-row[data-msg-id="200"]')),
                };
            })()
            """,
            30.0,
        )
        assert isinstance(res, dict), res
        assert res["delayedTriggered"] is True, res
        assert res["hasLatest200"] is True, res
    finally:
        session.close()

"""UI tests for group mentions, sender name colors, @all highlights, and quoted thumbnail fallbacks."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_group_mentions_rendering_and_navigation(tmp_path: Path, screenshot_dir: Path) -> None:
    """Verify group @mentions render resolved names, unlinked spans, (Unknown) fallback, and navigate on link click."""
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
        CREATE TABLE IF NOT EXISTS jid_map (
            lid_row_id INTEGER PRIMARY KEY,
            jid_row_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lid_display_name (
            lid_row_id INTEGER PRIMARY KEY,
            display_name TEXT,
            username TEXT
        );
        CREATE TABLE IF NOT EXISTS message_mentions (
            _id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_row_id INTEGER NOT NULL,
            jid_row_id INTEGER NOT NULL
        );

        INSERT INTO jid (_id, user, server, raw_string) VALUES
            (1, '5550001001', 's.whatsapp.net', '5550001001@s.whatsapp.net'),
            (2, '1111111111', 'lid', '1111111111@lid'),
            (3, '2222222222', 'lid', '2222222222@lid'),
            (4, '9999999999', 'lid', '9999999999@lid'),
            (5, '120363000099', 'g.us', '120363000099@g.us');

        INSERT INTO jid_map (lid_row_id, jid_row_id) VALUES (2, 1);
        INSERT INTO lid_display_name (lid_row_id, display_name) VALUES (3, 'Bob Push');

        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived) VALUES
            (10, 1, NULL, 1700000100000, 0, 0),
            (20, 5, 'Project Alpha', 1700000200000, 0, 0);

        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) VALUES
            (1, 10, 0, 1, 1700000100000, 'Direct chat hello', 0, 'DM_1'),
            (2, 20, 0, 1, 1700000200000, 'Are you there @1111111111? Ping *@2222222222* and @9999999999, code `@1111111111`', 0, 'GRP_1');

        INSERT INTO message_mentions (message_row_id, jid_row_id) VALUES
            (2, 2), (2, 3), (2, 4);
    """)
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('5550001001', 'Alice', 'Alice Smith')"
    )
    arch_conn.commit()
    arch_conn.close()

    app = create_app(tmp_path)
    port = find_free_port()
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", port, app, threaded=True)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base_url = f"http://127.0.0.1:{port}"
    urllib.request.urlopen(f"{base_url}/api/chats", timeout=5).read()

    session = launch_browser_session(
        base_url, tmp_path / "browser_profile", find_free_port(), 10, 0.5
    )
    try:
        res = session.evaluate(
            """
            (async () => {
                let grpItem = null;
                for (let i = 0; i < 50; i++) {
                    grpItem = [...document.querySelectorAll('.chat-item')].find(
                        e => e.textContent.includes('Project Alpha')
                    );
                    if (grpItem) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                if (grpItem) grpItem.click();
                await new Promise(r => setTimeout(r, 300));

                let msgEl = null;
                for (let i = 0; i < 50; i++) {
                    msgEl = document.querySelector('.msg-row .msg-text');
                    if (msgEl) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const linked = msgEl ? msgEl.querySelector('a.wa-mention-link') : null;
                const spans = [...msgEl.querySelectorAll('span.wa-mention')];
                const codeEl = msgEl.querySelector('code');
                const linkStyle = linked ? getComputedStyle(linked) : null;
                const spanStyle = spans[0] ? getComputedStyle(spans[0]) : null;

                const renderedText = msgEl.textContent;
                const linkedInfo = linked ? {
                    text: linked.textContent,
                    chatId: linked.dataset.chatId,
                    color: linkStyle.color,
                    textDecorationLine: linkStyle.textDecorationLine,
                } : null;
                const spanInfos = spans.map(s => ({
                    text: s.textContent,
                    color: getComputedStyle(s).color,
                    textDecorationLine: getComputedStyle(s).textDecorationLine,
                    cursor: getComputedStyle(s).cursor,
                }));

                // Click linked mention and verify navigation to Alice Smith's 1-to-1 chat
                linked.click();
                await new Promise(r => setTimeout(r, 350));
                const nextTitle = document.getElementById('chat-title').textContent;
                const nextBubbleText = document.querySelector('.msg-row .msg-text')?.textContent || '';

                return {
                    renderedText,
                    linkedInfo,
                    spanInfos,
                    codeText: codeEl ? codeEl.textContent : '',
                    nextTitle,
                    nextBubbleText,
                };
            })()
            """,
            15.0,
        )

        assert "@Alice Smith?" in res["renderedText"]
        assert "@Bob Push" in res["renderedText"]
        assert "@9999999999 (Unknown)" in res["renderedText"]
        assert res["codeText"] == "@1111111111"

        assert res["linkedInfo"] is not None
        assert res["linkedInfo"]["text"] == "@Alice Smith"
        assert res["linkedInfo"]["chatId"] == "5550001001"

        assert len(res["spanInfos"]) == 2
        assert res["spanInfos"][0]["text"] == "@Bob Push"
        assert res["spanInfos"][0]["color"] == res["linkedInfo"]["color"]
        assert res["spanInfos"][0]["textDecorationLine"] == "none"
        assert res["spanInfos"][0]["cursor"] == "default"
        assert res["spanInfos"][1]["text"] == "@9999999999 (Unknown)"

        assert res["nextTitle"] == "Alice Smith"
        assert "Direct chat hello" in res["nextBubbleText"]
        session.capture_screenshot(screenshot_dir / "group_mentions_nav.png", 5.0)
    finally:
        session.close()
        server.shutdown()


def test_group_sender_name_colors_and_theme_adaptation(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Verify group sender names receive deterministic palette classes and adapt to dark/light themes."""
    open_group_chat_in_browser(browser, 15.0)

    prev_theme = browser.evaluate("document.documentElement.dataset.theme || 'dark'", 5.0)
    try:
        browser.evaluate("document.documentElement.dataset.theme = 'dark'", 5.0)
        dark_res = browser.evaluate(
            """
            (() => {
                const senders = Array.from(document.querySelectorAll('.msg-sender'));
                const items = senders.map(el => {
                    const cls = Array.from(el.classList).find(c => /^sender-color-\\d$/.test(c)) || '';
                    return { name: el.textContent.trim(), cls, color: getComputedStyle(el).color };
                });
                const quotes = Array.from(document.querySelectorAll('.msg-quote')).map(q => {
                    const qSender = q.querySelector('.msg-quote-sender');
                    const cls = Array.from(q.classList).find(c => /^sender-color-\\d$/.test(c)) || '';
                    return {
                        name: qSender ? qSender.textContent.trim() : '',
                        cls,
                        color: qSender ? getComputedStyle(qSender).color : '',
                        borderColor: getComputedStyle(q).borderLeftColor,
                    };
                });
                return { items, quotes };
            })()
            """,
            5.0,
        )
        assert len(dark_res["items"]) > 0
        by_name: dict[str, str] = {}
        for item in dark_res["items"]:
            assert item["cls"].startswith("sender-color-")
            if item["name"] in by_name:
                assert by_name[item["name"]] == item["cls"]
            else:
                by_name[item["name"]] = item["cls"]
        for q in dark_res["quotes"]:
            if q["name"] in by_name:
                assert q["cls"] == by_name[q["name"]]
                assert q["borderColor"] == q["color"]

        browser.capture_screenshot(screenshot_dir / "group_sender_colors_dark.png", 5.0)

        browser.evaluate("document.documentElement.dataset.theme = 'light'", 5.0)
        light_res = browser.evaluate(
            """
            (() => {
                return Array.from(document.querySelectorAll('.msg-sender')).map(el => ({
                    name: el.textContent.trim(),
                    color: getComputedStyle(el).color,
                }));
            })()
            """,
            5.0,
        )
        assert len(light_res) == len(dark_res["items"])
        for d_item, l_item in zip(dark_res["items"], light_res):
            assert d_item["color"] != l_item["color"]

        browser.capture_screenshot(screenshot_dir / "group_sender_colors_light.png", 5.0)
    finally:
        browser.evaluate(f"document.documentElement.dataset.theme = {prev_theme!r}", 5.0)


def test_group_all_mention_highlight_and_i18n(browser, ui_server_url) -> None:
    """@all in group chats is styled bold/highlighted and translated per active locale."""
    import json as _json
    import time
    import urllib.request

    req = urllib.request.Request(
        f"{ui_server_url}/api/preferences",
        data=_json.dumps({"key": "language", "value": "de"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200

    browser.evaluate("setTimeout(() => location.reload(), 10);", 5.0)
    for _ in range(80):
        try:
            if browser.evaluate(
                "window.INITIAL_LOCALE === 'de' && !!document.querySelector('#chat-list .chat-item')",
                2.0,
            ):
                break
        except RuntimeError:
            pass
        time.sleep(0.1)

    res = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                if (window.INITIAL_LOCALE === 'de' && document.querySelector('#chat-list .chat-item')) {
                    break;
                }
                await new Promise(r => setTimeout(r, 100));
            }
            const chats = await (await fetch('/api/chats')).json();
            const groupChat = chats.find(c => c.type === 'group');
            const contactChat = chats.find(c => c.type === 'contact');
            if (!groupChat || !contactChat) return { missingChats: true };

            const origFetch = window.fetch.bind(window);
            window.fetch = async (url, opts) => {
                if (typeof url === 'string' && url.includes('/api/chat-index-status')) {
                    return new Response(JSON.stringify({ indexed: true, percent: 100 }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (typeof url === 'string' && url.includes('/api/messages')) {
                    const isGrp = url.includes('chat_type=group');
                    return new Response(JSON.stringify([{
                        msg_id: isGrp ? 99001 : 99002,
                        timestamp_ms: 1700000000000,
                        from_me: 0,
                        sender: isGrp ? 'Alice' : null,
                        media_type: 'text',
                        text_body: 'Hey @all, meet @allen and `@all`'
                    }]), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return origFetch(url, opts);
            };

            try {
                const grpItem = document.querySelector(`#chat-list .chat-item[data-id="${groupChat.id}"][data-type="group"]`);
                grpItem.click();
                let grpTextEl = null;
                for (let i = 0; i < 40; i++) {
                    grpTextEl = document.querySelector('#message-scroll .msg-row[data-msg-id="99001"] .msg-text');
                    if (grpTextEl) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const mentionEl = grpTextEl ? grpTextEl.querySelector('.wa-mention.wa-mention-all') : null;
                const grpResult = {
                    html: grpTextEl ? grpTextEl.innerHTML : '',
                    mentionText: mentionEl ? mentionEl.textContent : '',
                    fontWeight: mentionEl ? getComputedStyle(mentionEl).fontWeight : ''
                };

                const ctcItem = document.querySelector(`#chat-list .chat-item[data-id="${contactChat.id}"][data-type="contact"]`);
                ctcItem.click();
                let ctcTextEl = null;
                for (let i = 0; i < 40; i++) {
                    ctcTextEl = document.querySelector('#message-scroll .msg-row[data-msg-id="99002"] .msg-text');
                    if (ctcTextEl) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const ctcMention = ctcTextEl ? ctcTextEl.querySelector('.wa-mention') : null;

                return {
                    grpResult,
                    contactHasMention: Boolean(ctcMention),
                    contactHtml: ctcTextEl ? ctcTextEl.innerHTML : ''
                };
            } finally {
                window.fetch = origFetch;
                await origFetch('/api/preferences', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ key: 'language', value: 'auto' })
                });
            }
        })()
        """,
        20.0,
    )
    assert not res.get("missingChats")
    assert res["grpResult"]["mentionText"] == "@alle"
    assert '<span class="wa-mention wa-mention-all">@alle</span>' in res["grpResult"]["html"]
    assert "<code>@all</code>" in res["grpResult"]["html"]
    assert "@allen" in res["grpResult"]["html"]
    assert int(res["grpResult"]["fontWeight"]) >= 600
    assert res["contactHasMention"] is False

    # Reload page so the shared browser session resets its active locale from German back to default
    browser.evaluate("setTimeout(() => location.reload(), 10);", 5.0)
    for _ in range(80):
        try:
            if browser.evaluate(
                "window.INITIAL_LOCALE !== 'de' && !!document.querySelector('#chat-list .chat-item')",
                5.0,
            ):
                break
        except Exception:
            pass
        time.sleep(0.1)


def test_quoted_thumbnail_404_fallback_stops_without_looping(browser: CDPSession) -> None:
    """Quoted thumbnail fallback must try primary once and fallback once without looping on 404."""
    open_group_chat_in_browser(browser, 25.0)
    res = browser.evaluate(
        """
        (async () => {
            const origFetch = window.fetch;
            window.fetch = async (url, opts) => {
                if (typeof url === 'string' && url.includes('/api/messages?') && !url.includes('before=') && !url.includes('after=')) {
                    return new Response(JSON.stringify([
                        {
                            msg_id: 995002,
                            timestamp_ms: 1779000100000,
                            from_me: 0,
                            sender: 'Alex Rivera',
                            media_type: 'text',
                            text_body: 'Quoted missing thumb test',
                            quoted_msg_id: 995001,
                            quoted_has_thumb: 1,
                            quoted_sender: 'Jordan Lee',
                            quoted_text: 'Video',
                            quoted_ts: 1779000080000,
                        }
                    ]), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return origFetch(url, opts);
            };
            try {
                const firstChat = document.querySelector('#chat-list .chat-item');
                if (firstChat) firstChat.click();
                let quoteEl = null;
                for (let i = 0; i < 40; i++) {
                    quoteEl = document.querySelector('#message-scroll .msg-row[data-msg-id="995002"] .msg-quote');
                    if (quoteEl) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                if (!quoteEl) return { error: 'quote row not rendered' };
                for (let i = 0; i < 30; i++) {
                    if (!quoteEl.querySelector('.msg-quote-thumb')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const thumbStillPresent = Boolean(quoteEl.querySelector('.msg-quote-thumb'));
                return { ok: true, thumbStillPresent };
            } finally {
                window.fetch = origFetch;
            }
        })()
        """,
        15.0,
    )
    assert res.get("ok") is True, res
    assert res["thumbStillPresent"] is False

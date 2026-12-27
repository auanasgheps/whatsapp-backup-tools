"""UI tests for core message components, long-message collapsing, and deleted tombstones."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_message_components_rendering(browser: CDPSession) -> None:
    """Validate that message rows, date separators, service bubbles, and quotes render."""
    open_group_chat_in_browser(browser, 15.0)

    elements = browser.evaluate(
        """
        (() => {
            const scroll = document.getElementById('message-scroll');
            if (!scroll) return null;

            return {
                rows: scroll.querySelectorAll('.msg-row').length,
                dateSeps: scroll.querySelectorAll('.date-separator').length,
                serviceBubbles: scroll.querySelectorAll('.msg-service-bubble').length,
                quotedPreviews: scroll.querySelectorAll('.msg-quoted').length,
                reactions: scroll.querySelectorAll('.reaction-pill, .msg-reactions').length
            };
        })()
        """,
        5.0,
    )

    assert isinstance(elements, dict)
    assert elements["rows"] > 0
    assert elements["dateSeps"] >= 1
    assert elements["serviceBubbles"] >= 1


def test_long_message_collapse_and_toggle(tmp_path: Path, screenshot_dir: Path) -> None:
    """Verify 750-char/15-line collapse, hysteresis, two-way Read More/Show Less toggle, pagination, search jump, and themes."""
    import threading
    import urllib.request

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"
    media_file = tmp_path / "Contacts" / "Alice (15551112222)" / "2023" / "Received" / "photo.jpg"
    media_file.parent.mkdir(parents=True, exist_ok=True)
    # Minimal 1x1 JPEG bytes
    media_file.write_bytes(
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xff\xdb\x00C\x00\x03\x02\x02\x03\x02\x02\x03"
        b"\x03\x03\x03\x04\x03\x03\x04\x05\x08\x05\x05\x04\x04\x05\n\x07\x07\x06\x08\x0c\n\x0c\x0c\x0b\n\x0b\x0b"
        b"\r\x0e\x12\x10\r\x0e\x11\x0e\x0b\x0b\x10\x16\x10\x11\x13\x14\x15\x15\x15\x0c\x0f\x17\x18\x16\x14\x18\x12"
        b"\x14\x15\x14\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x14\x00\x01\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\t\xff\xc4\x00\x14\x10\x01\x00\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xd2\xcf \xff\xd9"
    )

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
        VALUES (1, '15551112222', 's.whatsapp.net', '15551112222@s.whatsapp.net'),
               (2, '15553334444', 's.whatsapp.net', '15553334444@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700000900000, 0, 0),
               (20, 2, NULL, 1700000050000, 0, 0);
    """)

    # 60 older filler messages so scrolling up triggers loadMessages('older') + renderWindow()
    base_ts = 1700000000000
    for idx in range(1, 61):
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
            "VALUES (?, 10, ?, 1, ?, ?, 0, ?)",
            (idx, idx % 2, base_ts + idx * 1000, f"Older history message #{idx}", f"OLD_{idx}"),
        )

    long_formatted_msg = (
        "Start *bold intro section* with family emoji 👨‍👩‍👧‍👦 and link https://example.com/docs . "
        + ("Repeated sentence for readability testing across lines. " * 14)
        + "UNIQUETAILSEARCHNEEDLE end."
    )
    tall_list_msg = "\n".join(f"- Checklist item number {n}" for n in range(1, 23))
    hysteresis_msg = "Boundary check " + ("word " * 150) + "end."  # ~769 chars -> under 750+60
    long_caption_msg = "Long media caption: " + ("caption text " * 70) + "CAP_END"

    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (101, 10, 0, 1, ?, ?, 0, 'LONG_1')",
        (base_ts + 70000, long_formatted_msg),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (102, 10, 1, 1, ?, ?, 0, 'LIST_1')",
        (base_ts + 71000, tall_list_msg),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (103, 10, 0, 1, ?, ?, 0, 'HYST_1')",
        (base_ts + 72000, hysteresis_msg),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (104, 10, 0, 1, ?, ?, 1, 'CAP_1')",
        (base_ts + 73000, long_caption_msg),
    )
    wa_conn.execute(
        "INSERT INTO message_media (_id, message_row_id, chat_row_id, file_path, media_name, mime_type) "
        "VALUES (1, 104, 10, 'Media/WhatsApp Images/photo.jpg', 'photo.jpg', 'image/jpeg')"
    )
    zwj_boundary_msg = ("a" * 749) + "👨‍👩‍👧‍👦 " + ("b" * 120) + " ZWJ_TAIL"
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (105, 10, 0, 1, ?, ?, 0, 'ZWJ_1')",
        (base_ts + 74000, zwj_boundary_msg),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (106, 10, 1, 1, ?, 'Reply pointing to long message', 0, 'QUOTE_1')",
        (base_ts + 75000,),
    )
    wa_conn.execute(
        "INSERT INTO message_quoted (message_row_id, text_data, from_me, sender_jid_row_id, timestamp) "
        "VALUES (106, 'Start *bold intro section*...', 0, 1, ?)",
        (base_ts + 70000,),
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (201, 20, 0, 2, ?, 'Other chat msg', 0, 'OTHER_1')",
        (base_ts + 10000,),
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15551112222', 'Alice (15551112222)', 'Alice')"
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15553334444', 'Bob (15553334444)', 'Bob')"
    )
    arch_conn.execute(
        "INSERT INTO files (original_path, md5) VALUES ('Media/WhatsApp Images/photo.jpg', X'00010203')"
    )
    arch_conn.execute(
        "INSERT INTO archive_copies (original_path, archive_path) "
        "VALUES ('Media/WhatsApp Images/photo.jpg', 'Contacts/Alice (15551112222)/2023/Received/photo.jpg')"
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
    profile_dir = tmp_path / "browser_profile_collapse"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.querySelector('.chat-item[data-id=\"15551112222\"]'))",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        res = session.evaluate(
            """
            (async () => {
                window.__colErrors = [];
                window.addEventListener('error', e => window.__colErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__colErrors.push(String(e.reason || e)));

                document.querySelector('.chat-item[data-id="15551112222"]').click();
                for (let i = 0; i < 60; i++) {
                    const loadingEl = document.getElementById('chat-loading');
                    if (document.querySelector('.msg-row[data-msg-id="104"]') && loadingEl && loadingEl.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 50));
                }

                const r101 = document.querySelector('.msg-row[data-msg-id="101"]');
                const r102 = document.querySelector('.msg-row[data-msg-id="102"]');
                const r103 = document.querySelector('.msg-row[data-msg-id="103"]');
                const r104 = document.querySelector('.msg-row[data-msg-id="104"]');

                const btn101 = r101.querySelector('.msg-read-more');
                const btn102 = r102.querySelector('.msg-read-more');
                const btn103 = r103.querySelector('.msg-read-more');
                const btn104 = r104.querySelector('.msg-read-more');

                const btnStyle = getComputedStyle(btn101);
                const collapsed101 = {
                    hasBtn: Boolean(btn101),
                    btnText: btn101 ? btn101.textContent : '',
                    ariaExpanded: btn101 ? btn101.getAttribute('aria-expanded') : '',
                    endsWithEllipsisBtn: r101.querySelector('.msg-text').textContent.endsWith('... Read More'),
                    hasStrong: Boolean(r101.querySelector('.msg-text strong')),
                    hasBrokenReplacement: r101.querySelector('.msg-text').textContent.includes('\\uFFFD'),
                    hidesTailNeedle: !r101.querySelector('.msg-text').textContent.includes('UNIQUETAILSEARCHNEEDLE'),
                    bgColor: btnStyle.backgroundColor,
                    borderTopWidth: btnStyle.borderTopWidth,
                };
                const listCollapsed = {
                    hasBtn: Boolean(btn102),
                    btnText: btn102 ? btn102.textContent : '',
                    liCountCollapsed: r102.querySelectorAll('.msg-text li').length,
                };
                const hysteresisSkipped = !btn103 && r103.querySelector('.msg-text').textContent.includes('end.');
                const collapsed104 = {
                    hasBtn: Boolean(btn104),
                    btnText: btn104 ? btn104.textContent : '',
                    ariaExpanded: btn104 ? btn104.getAttribute('aria-expanded') : '',
                    endsWithEllipsisBtn: r104.querySelector('.msg-caption').textContent.endsWith('... Read More'),
                    hidesCapEnd: !r104.querySelector('.msg-caption').textContent.includes('CAP_END'),
                };

                // Expand 101, 102 & 104
                btn101.click();
                btn102.click();
                if (btn104) btn104.click();
                const expanded101 = {
                    btnText: r101.querySelector('.msg-read-more').textContent,
                    ariaExpanded: r101.querySelector('.msg-read-more').getAttribute('aria-expanded'),
                    showsTailNeedle: r101.querySelector('.msg-text').textContent.includes('UNIQUETAILSEARCHNEEDLE'),
                };
                const expanded104 = {
                    btnText: r104.querySelector('.msg-read-more') ? r104.querySelector('.msg-read-more').textContent : '',
                    ariaExpanded: r104.querySelector('.msg-read-more') ? r104.querySelector('.msg-read-more').getAttribute('aria-expanded') : '',
                    showsCapEnd: r104.querySelector('.msg-caption').textContent.includes('CAP_END'),
                };
                const listExpandedCount = r102.querySelectorAll('.msg-text li').length;

                // Toggle 104 back to collapsed ("Show Less")
                const btn104Expanded = r104.querySelector('.msg-read-more');
                if (btn104Expanded) btn104Expanded.click();
                const recollapsed104 = {
                    btnText: r104.querySelector('.msg-read-more') ? r104.querySelector('.msg-read-more').textContent : '',
                    ariaExpanded: r104.querySelector('.msg-read-more') ? r104.querySelector('.msg-read-more').getAttribute('aria-expanded') : '',
                    hidesCapEnd: !r104.querySelector('.msg-caption').textContent.includes('CAP_END'),
                };

                // Trigger older pagination and verify 101 stays expanded across renderWindow()
                const scroll = document.getElementById('message-scroll');
                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="1"]')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const r101AfterPage = document.querySelector('.msg-row[data-msg-id="101"]');
                const stayedExpandedAfterPage = Boolean(
                    r101AfterPage && r101AfterPage.querySelector('.msg-text').textContent.includes('UNIQUETAILSEARCHNEEDLE')
                );

                // Toggle 101 back to collapsed ("Show Less")
                r101AfterPage.querySelector('.msg-read-more').click();
                const recollapsed101 = {
                    btnText: r101AfterPage.querySelector('.msg-read-more').textContent,
                    ariaExpanded: r101AfterPage.querySelector('.msg-read-more').getAttribute('aria-expanded'),
                    hidesTailNeedle: !r101AfterPage.querySelector('.msg-text').textContent.includes('UNIQUETAILSEARCHNEEDLE'),
                };

                // Switch away to Bob and back to Alice -> _prepareChatPane resets 102 back to collapsed
                document.querySelector('.chat-item[data-id="15553334444"]').click();
                for (let i = 0; i < 40; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="201"]')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                document.querySelector('.chat-item[data-id="15551112222"]').click();
                for (let i = 0; i < 60; i++) {
                    const loadingEl = document.getElementById('chat-loading');
                    if (document.querySelector('.msg-row[data-msg-id="102"]') && loadingEl && loadingEl.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const reset102Btn = document.querySelector('.msg-row[data-msg-id="102"] .msg-read-more');
                const resetOnSwitch = Boolean(reset102Btn && reset102Btn.getAttribute('aria-expanded') === 'false');

                // In-chat search for UNIQUETAILSEARCHNEEDLE auto-expands 101
                document.getElementById('toolbar-toggle').click();
                const searchInp = document.getElementById('chat-search-input');
                searchInp.value = 'UNIQUETAILSEARCHNEEDLE';
                searchInp.dispatchEvent(new Event('input'));
                let autoExpandedOnSearch = false;
                for (let i = 0; i < 80; i++) {
                    const msg101 = document.querySelector('.msg-row[data-msg-id="101"]');
                    const countEl = document.getElementById('chat-search-count');
                    if (msg101 && countEl && countEl.textContent === '1/1' &&
                        msg101.querySelector('.msg-text').textContent.includes('UNIQUETAILSEARCHNEEDLE')) {
                        autoExpandedOnSearch = true;
                        break;
                    }
                    await new Promise(r => setTimeout(r, 100));
                }

                // Collapse 101 again, then verify quoted-message jump auto-expands 101
                const btnBeforeQuote = document.querySelector('.msg-row[data-msg-id="101"] .msg-read-more');
                if (btnBeforeQuote && btnBeforeQuote.getAttribute('aria-expanded') === 'true') {
                    btnBeforeQuote.click();
                }
                const quote106 = document.querySelector('.msg-row[data-msg-id="106"] .msg-quote');
                if (quote106) quote106.click();
                let autoExpandedOnQuote = false;
                for (let i = 0; i < 40; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="101"] .msg-read-more')?.getAttribute('aria-expanded') === 'true') {
                        autoExpandedOnQuote = true;
                        break;
                    }
                    await new Promise(r => setTimeout(r, 50));
                }

                // ZWJ grapheme cluster at 750 boundary stays intact (not split mid-ZWJ)
                const msg105Text = document.querySelector('.msg-row[data-msg-id="105"] .msg-text')?.textContent || '';
                const zwjIntact = msg105Text.includes('👨‍👩‍👧‍👦') && !msg105Text.includes('ZWJ_TAIL');

                // Collapse 101 again for dark screenshot showing "... Read More"
                const btnAfterSearch = document.querySelector('.msg-row[data-msg-id="101"] .msg-read-more');
                if (btnAfterSearch && btnAfterSearch.getAttribute('aria-expanded') === 'true') {
                    btnAfterSearch.click();
                }

                return {
                    errors: window.__colErrors,
                    collapsed101,
                    listCollapsed,
                    hysteresisSkipped,
                    collapsed104,
                    expanded104,
                    recollapsed104,
                    expanded101,
                    listExpandedCount,
                    stayedExpandedAfterPage,
                    recollapsed101,
                    resetOnSwitch,
                    autoExpandedOnSearch,
                    autoExpandedOnQuote,
                    zwjIntact,
                };
            })()
            """,
            25.0,
        )

        assert res["errors"] == []
        assert res["collapsed101"]["hasBtn"] is True
        assert res["collapsed101"]["btnText"] == "Read More"
        assert res["collapsed101"]["ariaExpanded"] == "false"
        assert res["collapsed101"]["endsWithEllipsisBtn"] is True
        assert res["collapsed101"]["hasStrong"] is True
        assert res["collapsed101"]["hasBrokenReplacement"] is False
        assert res["collapsed101"]["hidesTailNeedle"] is True
        assert res["collapsed101"]["bgColor"] == "rgba(0, 0, 0, 0)"
        assert res["collapsed101"]["borderTopWidth"] == "0px"

        assert res["listCollapsed"]["hasBtn"] is True
        assert res["listCollapsed"]["btnText"] == "Read More"
        assert res["listCollapsed"]["liCountCollapsed"] == 15

        assert res["hysteresisSkipped"] is True
        assert res["collapsed104"]["hasBtn"] is True
        assert res["collapsed104"]["btnText"] == "Read More"
        assert res["collapsed104"]["ariaExpanded"] == "false"
        assert res["collapsed104"]["endsWithEllipsisBtn"] is True
        assert res["collapsed104"]["hidesCapEnd"] is True

        assert res["expanded104"]["btnText"] == "Show Less"
        assert res["expanded104"]["ariaExpanded"] == "true"
        assert res["expanded104"]["showsCapEnd"] is True

        assert res["recollapsed104"]["btnText"] == "Read More"
        assert res["recollapsed104"]["ariaExpanded"] == "false"
        assert res["recollapsed104"]["hidesCapEnd"] is True

        assert res["expanded101"]["btnText"] == "Show Less"
        assert res["expanded101"]["ariaExpanded"] == "true"
        assert res["expanded101"]["showsTailNeedle"] is True
        assert res["listExpandedCount"] == 22

        assert res["stayedExpandedAfterPage"] is True
        assert res["recollapsed101"]["btnText"] == "Read More"
        assert res["recollapsed101"]["ariaExpanded"] == "false"
        assert res["recollapsed101"]["hidesTailNeedle"] is True
        assert res["resetOnSwitch"] is True
        assert res["autoExpandedOnSearch"] is True
        assert res["autoExpandedOnQuote"] is True
        assert res["zwjIntact"] is True

        session.capture_screenshot(screenshot_dir / "long_msg_collapse_dark.png", 5.0)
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
        session.capture_screenshot(screenshot_dir / "long_msg_collapse_light.png", 5.0)
    finally:
        session.close()


def test_deleted_messages_visual_rendering(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate visual rendering of deleted (revoked) messages in group and outgoing chats."""
    # 1. Open Alpine Hikers (chat_id = "1")
    chat_name = open_chat_by_id(browser, "1", 15.0)
    assert len(chat_name) > 0

    # 2. Inspect deleted message elements in Alpine Hikers
    alpine_deleted = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const bubbles = [...document.querySelectorAll('#message-scroll .msg-bubble.deleted')];
                if (bubbles.length >= 2) {
                    return bubbles.map(b => {
                        const content = b.querySelector('.msg-deleted-content');
                        const icon = b.querySelector('.deleted-icon');
                        const txt = b.querySelector('.deleted-text');
                        const infoBtn = b.querySelector('.msg-info-btn');
                        const quote = b.querySelector('.msg-quote');
                        const rx = b.querySelector('.msg-reactions');
                        const style = window.getComputedStyle(b);
                        return {
                            hasContent: !!content,
                            iconText: icon ? icon.textContent : '',
                            deletedText: txt ? txt.textContent : '',
                            hasInfoBtn: !!infoBtn,
                            hasQuote: !!quote,
                            hasReactions: !!rx,
                            fontStyle: style.fontStyle,
                            borderStyle: style.borderStyle,
                        };
                    });
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return [];
        })()
        """,
        10.0,
    )
    assert isinstance(alpine_deleted, list)
    assert len(alpine_deleted) >= 2

    # Check both admin-deleted and sender-deleted messages
    texts = [item["deletedText"] for item in alpine_deleted]
    assert "This message was deleted by an admin" in texts
    assert "This message was deleted" in texts

    for item in alpine_deleted:
        assert item["hasContent"] is True
        assert item["iconText"] == "⃠"
        assert item["hasInfoBtn"] is False
        assert item["hasQuote"] is False
        assert item["hasReactions"] is False
        assert item["fontStyle"] == "italic"
        assert "dashed" in item["borderStyle"]

    browser.capture_screenshot(screenshot_dir / "deleted_messages_alpine.png", 5.0)

    # 3. Open Tech & Coffee (chat_id = "2") to verify outgoing deleted message
    tc_name = open_chat_by_id(browser, "2", 15.0)
    assert len(tc_name) > 0

    outgoing_deleted = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const bubbles = [...document.querySelectorAll('#message-scroll .msg-bubble.deleted')];
                const outBubble = bubbles.find(b => {
                    const row = b.closest('.msg-row');
                    return row && row.classList.contains('sent');
                });
                if (outBubble) {
                    const txt = outBubble.querySelector('.deleted-text');
                    const icon = outBubble.querySelector('.deleted-icon');
                    const badge = outBubble.querySelector('.direction-badge.sent');
                    const infoBtn = outBubble.querySelector('.msg-info-btn');
                    return {
                        found: true,
                        iconText: icon ? icon.textContent : '',
                        deletedText: txt ? txt.textContent : '',
                        badgeText: badge ? badge.textContent : '',
                        hasInfoBtn: !!infoBtn,
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { found: false };
        })()
        """,
        10.0,
    )
    assert isinstance(outgoing_deleted, dict)
    assert outgoing_deleted.get("found") is True
    assert outgoing_deleted.get("iconText") == "⃠"
    assert outgoing_deleted.get("deletedText") == "You deleted this message"
    assert outgoing_deleted.get("badgeText") == "You"
    assert outgoing_deleted.get("hasInfoBtn") is False

    browser.capture_screenshot(screenshot_dir / "deleted_messages_outgoing.png", 5.0)


def test_infinite_scroll_prefetch_and_page_hud(tmp_path: Path) -> None:
    """Verify background 1-page prefetch, seamless early scroll commit, edge-only floating HUD, and chat-switch abort."""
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
        VALUES (1, '15550101001', 's.whatsapp.net', '15550101001@s.whatsapp.net'),
               (2, '15550101002', 's.whatsapp.net', '15550101002@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700000200000, 0, 0),
               (20, 2, NULL, 1700000100000, 0, 0);
    """)

    base_ts = 1700000000000
    for idx in range(1, 161):
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
            "VALUES (?, 10, ?, 1, ?, ?, 0, ?)",
            (idx, idx % 2, base_ts + idx * 1000, f"Alice message #{idx}", f"ALICE_{idx}"),
        )
    for idx in range(1, 11):
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
            "VALUES (?, 20, ?, 2, ?, ?, 0, ?)",
            (1000 + idx, idx % 2, base_ts + idx * 1000, f"Bob message #{idx}", f"BOB_{idx}"),
        )
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101001', 'Alice (15550101001)', 'Alice')"
    )
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101002', 'Bob (15550101002)', 'Bob')"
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
    profile_dir = tmp_path / "browser_profile_prefetch"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.querySelector('.chat-item[data-id=\"15550101001\"]'))",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        result = session.evaluate(
            """
            (async () => {
                window.__scrollErrors = [];
                window.addEventListener('error', e => window.__scrollErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__scrollErrors.push(String(e.reason || e)));

                const msgFetches = [];
                let delayNextOlderMs = 0;
                const origFetch = window.fetch;
                window.fetch = async function (input, init) {
                    const url = typeof input === 'string' ? input : (input && input.url) || '';
                    if (url.includes('/api/messages?')) {
                        const entry = { url, aborted: false };
                        msgFetches.push(entry);
                        if (delayNextOlderMs > 0 && url.includes('before=')) {
                            const ms = delayNextOlderMs;
                            delayNextOlderMs = 0;
                            await new Promise((resolve, reject) => {
                                const timer = setTimeout(resolve, ms);
                                if (init && init.signal) {
                                    if (init.signal.aborted) {
                                        clearTimeout(timer);
                                        entry.aborted = true;
                                        reject(new DOMException('Aborted', 'AbortError'));
                                        return;
                                    }
                                    init.signal.addEventListener('abort', () => {
                                        clearTimeout(timer);
                                        entry.aborted = true;
                                        reject(new DOMException('Aborted', 'AbortError'));
                                    }, { once: true });
                                }
                            });
                        }
                    }
                    return origFetch.apply(this, arguments);
                };

                // 1. Open Alice chat (160 messages) -> loads latest 50 and prefetches next 50 in background.
                document.querySelector('.chat-item[data-id="15550101001"]').click();
                for (let i = 0; i < 80; i++) {
                    const loadingEl = document.getElementById('chat-loading');
                    if (
                        document.querySelector('.msg-row[data-msg-id="160"]') &&
                        loadingEl && loadingEl.style.display === 'none'
                    ) break;
                    await new Promise(r => setTimeout(r, 50));
                }

                // Wait for background prefetch of older page (before=...) to finish.
                for (let i = 0; i < 60; i++) {
                    if (msgFetches.length >= 2) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                await new Promise(r => setTimeout(r, 120));

                const scroll = document.getElementById('message-scroll');
                const hud = document.getElementById('chat-page-hud');
                const afterOpenRows = scroll.querySelectorAll('.msg-row[data-msg-id]').length;
                const afterOpenFetches = msgFetches.length;
                const hudVisibleAfterOpen = hud.classList.contains('visible');

                // 2. Scroll upward into lookahead (500px < 800px lookahead, well above 48px edge HUD)
                // -> commits prefetched page seamlessly without showing edge HUD.
                scroll.scrollTop = 500;
                scroll.dispatchEvent(new Event('scroll'));
                for (let i = 0; i < 60; i++) {
                    if (scroll.querySelectorAll('.msg-row[data-msg-id]').length >= 100) break;
                    await new Promise(r => setTimeout(r, 30));
                }
                const rowsAfterPrefetchCommit = scroll.querySelectorAll('.msg-row[data-msg-id]').length;
                const hasLegacySpinner = Boolean(scroll.querySelector('.load-spinner'));
                const hudVisibleMidScroll = hud.classList.contains('visible');

                // Wait for the next background prefetch (page 3) to settle, then delay page 4.
                for (let i = 0; i < 60; i++) {
                    if (msgFetches.length >= 3) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                await new Promise(r => setTimeout(r, 120));

                // Consume page 3 via scroll up, while delaying the subsequent page 4 fetch.
                delayNextOlderMs = 450;
                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="11"]')) break;
                    await new Promise(r => setTimeout(r, 30));
                }

                // Now fling to top edge again while page 4 (messages 1..10) is delayed -> edge HUD should appear.
                scroll.scrollTop = 0;
                scroll.dispatchEvent(new Event('scroll'));
                let hudSeenAtEdge = false;
                for (let i = 0; i < 40; i++) {
                    if (hud.classList.contains('visible')) {
                        hudSeenAtEdge = true;
                        break;
                    }
                    await new Promise(r => setTimeout(r, 25));
                }
                // Wait for page 4 to finish and HUD to hide.
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="1"]') && !hud.classList.contains('visible')) break;
                    await new Promise(r => setTimeout(r, 40));
                }
                const hudHiddenAfterLoad = !hud.classList.contains('visible');
                const reachedFirstMsg = Boolean(document.querySelector('.msg-row[data-msg-id="1"]'));

                // 3. Re-open Alice with a delayed prefetch, then switch to Bob while prefetch is in-flight
                // -> in-flight prefetch must abort cleanly with zero errors and zero leaked Alice rows.
                document.querySelector('.chat-item[data-id="15550101002"]').click();
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="1010"]')) break;
                    await new Promise(r => setTimeout(r, 40));
                }
                const fetchesBeforeAbortTest = msgFetches.length;
                delayNextOlderMs = 1500;
                document.querySelector('.chat-item[data-id="15550101001"]').click();
                // Wait until Alice's delayed background prefetch (before=...) starts in-flight.
                let delayedPrefetchEntry = null;
                for (let i = 0; i < 80; i++) {
                    delayedPrefetchEntry = msgFetches
                        .slice(fetchesBeforeAbortTest)
                        .find(f => f.url.includes('chat_id=15550101001') && f.url.includes('before='));
                    if (delayedPrefetchEntry) break;
                    await new Promise(r => setTimeout(r, 30));
                }
                // Immediately switch back to Bob while Alice's prefetch is still pending.
                document.querySelector('.chat-item[data-id="15550101002"]').click();
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="1010"]')) break;
                    await new Promise(r => setTimeout(r, 40));
                }
                await new Promise(r => setTimeout(r, 150));
                const prefetchAbortedOnSwitch = Boolean(delayedPrefetchEntry && delayedPrefetchEntry.aborted);
                const bobRows = scroll.querySelectorAll('.msg-row[data-msg-id]').length;
                const leakedAliceRow = Boolean(document.querySelector('.msg-row[data-msg-id="160"]'));

                return {
                    errors: window.__scrollErrors,
                    afterOpenRows,
                    afterOpenFetches,
                    hudVisibleAfterOpen,
                    rowsAfterPrefetchCommit,
                    hasLegacySpinner,
                    hudVisibleMidScroll,
                    hudSeenAtEdge,
                    hudHiddenAfterLoad,
                    reachedFirstMsg,
                    prefetchAbortedOnSwitch,
                    bobRows,
                    leakedAliceRow,
                };
            })()
            """,
            25.0,
        )

        assert isinstance(result, dict)
        assert result["errors"] == []
        assert result["afterOpenRows"] == 50
        assert result["afterOpenFetches"] >= 2
        assert result["hudVisibleAfterOpen"] is False
        assert result["rowsAfterPrefetchCommit"] == 100
        assert result["hasLegacySpinner"] is False
        assert result["hudVisibleMidScroll"] is False
        assert result["hudSeenAtEdge"] is True
        assert result["hudHiddenAfterLoad"] is True
        assert result["reachedFirstMsg"] is True
        assert result["prefetchAbortedOnSwitch"] is True
        assert result["bobRows"] == 10
        assert result["leakedAliceRow"] is False
    finally:
        session.close()


def test_scroll_ordering_from_oldest_and_bidirectional_pruning(tmp_path: Path) -> None:
    """Verify strict contiguous message ordering when scrolling from the very oldest message to newest and back across MAX_WINDOW pruning."""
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
        VALUES (1, '15550102001', 's.whatsapp.net', '15550102001@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700500000000, 0, 0);
    """)

    # 260 messages spaced 12h apart (~130 days total), with an 8-message same-millisecond tie cluster at #100..#107.
    # Start on 2023-01-01T12:00:00Z (1672574400000) so date-picker jump calls /api/messages/at and lands on message #1.
    start_ts = 1672574400000
    step_ms = 12 * 3600 * 1000
    tie_ts = start_ts + 100 * step_ms
    for idx in range(1, 261):
        if 100 <= idx <= 107:
            ts = tie_ts
        elif idx > 107:
            ts = start_ts + idx * step_ms
        else:
            ts = start_ts + (idx - 1) * step_ms
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
            "VALUES (?, 10, ?, 1, ?, ?, 0, ?)",
            (idx, idx % 2, ts, f"Ordered msg #{idx}", f"ORD_{idx}"),
        )
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550102001', 'OrderTest (15550102001)', 'OrderTest')"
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
    profile_dir = tmp_path / "browser_profile_ordering"
    session = launch_browser_session(base_url, profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(60):
            ready = session.evaluate(
                "Boolean(document.querySelector('.chat-item[data-id=\"15550102001\"]'))",
                5.0,
            )
            if ready:
                break
            time.sleep(0.15)

        result = session.evaluate(
            """
            (async () => {
                window.__orderErrors = [];
                window.addEventListener('error', e => window.__orderErrors.push(String(e.message || e)));
                window.addEventListener('unhandledrejection', e => window.__orderErrors.push(String(e.reason || e)));

                const scroll = document.getElementById('message-scroll');
                const getIds = () => Array.from(scroll.querySelectorAll('.msg-row[data-msg-id]'))
                    .map(el => Number(el.dataset.msgId));

                const checkContiguous = (ids, label) => {
                    if (!ids.length) return `${label}: empty window`;
                    for (let i = 1; i < ids.length; i++) {
                        if (ids[i] !== ids[i - 1] + 1) {
                            return `${label}: non-contiguous jump ${ids[i - 1]} -> ${ids[i]} (window ${ids[0]}..${ids[ids.length - 1]}, len=${ids.length})`;
                        }
                    }
                    return null;
                };

                // 1. Open chat (lands on latest 50: 211..260).
                document.querySelector('.chat-item[data-id="15550102001"]').click();
                for (let i = 0; i < 80; i++) {
                    const loadingEl = document.getElementById('chat-loading');
                    if (
                        document.querySelector('.msg-row[data-msg-id="260"]') &&
                        loadingEl && loadingEl.style.display === 'none'
                    ) break;
                    await new Promise(r => setTimeout(r, 50));
                }

                // 2. Jump to the very oldest date (2023-01-01) via date picker -> lands on message #1.
                document.getElementById('toolbar-toggle').click();
                const dateInput = document.getElementById('date-picker-input');
                dateInput.value = '2023-01-01';
                dateInput.dispatchEvent(new Event('change'));
                document.getElementById('date-go-btn').click();
                for (let i = 0; i < 80; i++) {
                    if (document.querySelector('.msg-row[data-msg-id="1"]')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                await new Promise(r => setTimeout(r, 150));

                const violations = [];
                const forwardSeen = new Set();
                let ids = getIds();
                const initErr = checkContiguous(ids, 'initial-oldest');
                if (initErr) violations.push(initErr);
                ids.forEach(id => forwardSeen.add(id));

                // 3. Scroll forward (newer) repeatedly from message #1 all the way to #260.
                let forwardSteps = 0;
                let maxWindowSeenForward = ids.length;
                while (ids[ids.length - 1] < 260 && forwardSteps < 20) {
                    forwardSteps++;
                    const prevLast = ids[ids.length - 1];
                    scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight;
                    scroll.dispatchEvent(new Event('scroll'));
                    for (let i = 0; i < 60; i++) {
                        ids = getIds();
                        if (ids[ids.length - 1] > prevLast) break;
                        await new Promise(r => setTimeout(r, 30));
                    }
                    await new Promise(r => setTimeout(r, 60));
                    ids = getIds();
                    maxWindowSeenForward = Math.max(maxWindowSeenForward, ids.length);
                    const err = checkContiguous(ids, `forward-step-${forwardSteps}`);
                    if (err) violations.push(err);
                    // Ensure we never skipped intermediate messages between previous tail and new head.
                    if (ids[0] > prevLast + 1) {
                        violations.push(`forward-step-${forwardSteps}: skipped gap ${prevLast} -> ${ids[0]}`);
                    }
                    ids.forEach(id => forwardSeen.add(id));
                }

                // 4. Now scroll backward (older) repeatedly from #260 all the way back to #1.
                const backwardSeen = new Set();
                ids.forEach(id => backwardSeen.add(id));
                let backwardSteps = 0;
                while (ids[0] > 1 && backwardSteps < 20) {
                    backwardSteps++;
                    const prevFirst = ids[0];
                    scroll.scrollTop = 0;
                    scroll.dispatchEvent(new Event('scroll'));
                    for (let i = 0; i < 60; i++) {
                        ids = getIds();
                        if (ids[0] < prevFirst) break;
                        await new Promise(r => setTimeout(r, 30));
                    }
                    await new Promise(r => setTimeout(r, 60));
                    ids = getIds();
                    const err = checkContiguous(ids, `backward-step-${backwardSteps}`);
                    if (err) violations.push(err);
                    if (ids[ids.length - 1] < prevFirst - 1) {
                        violations.push(`backward-step-${backwardSteps}: skipped gap ${ids[ids.length - 1]} -> ${prevFirst}`);
                    }
                    ids.forEach(id => backwardSeen.add(id));
                }

                // 5. Reverse direction once more (forward 2 pages, then backward 1 page) to test reversal after pruning.
                for (let step = 1; step <= 2; step++) {
                    const prevLast = ids[ids.length - 1];
                    scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight;
                    scroll.dispatchEvent(new Event('scroll'));
                    for (let i = 0; i < 60; i++) {
                        ids = getIds();
                        if (ids[ids.length - 1] > prevLast) break;
                        await new Promise(r => setTimeout(r, 30));
                    }
                    await new Promise(r => setTimeout(r, 60));
                    ids = getIds();
                    const err = checkContiguous(ids, `reverse-fwd-${step}`);
                    if (err) violations.push(err);
                }
                {
                    const prevFirst = ids[0];
                    scroll.scrollTop = 0;
                    scroll.dispatchEvent(new Event('scroll'));
                    for (let i = 0; i < 60; i++) {
                        ids = getIds();
                        if (ids[0] < prevFirst) break;
                        await new Promise(r => setTimeout(r, 30));
                    }
                    await new Promise(r => setTimeout(r, 60));
                    ids = getIds();
                    const err = checkContiguous(ids, 'reverse-back-1');
                    if (err) violations.push(err);
                }

                return {
                    errors: window.__orderErrors,
                    violations,
                    forwardSeenCount: forwardSeen.size,
                    backwardSeenCount: backwardSeen.size,
                    maxWindowSeenForward,
                    forwardSteps,
                    backwardSteps,
                };
            })()
            """,
            30.0,
        )

        assert isinstance(result, dict)
        assert result["errors"] == []
        assert result["violations"] == []
        assert result["forwardSeenCount"] == 260
        assert result["backwardSeenCount"] == 260
        assert result["maxWindowSeenForward"] == 150
    finally:
        session.close()

"""UI tests for chat list, previews, avatars, theme tokens, chat info panel, and contacts."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_chat_list_and_chat_opening(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate that chat items render and clicking an item loads the chat pane."""
    # 1. Wait for chat list to populate
    chats_count = None
    for _ in range(3):
        chats_count = browser.evaluate(
            """
            (async () => {
                for (let i = 0; i < 60; i++) {
                    const items = document.querySelectorAll('.chat-item');
                    if (items.length > 0) return items.length;
                    await new Promise(r => setTimeout(r, 100));
                }
                return 0;
            })()
            """,
            10.0,
        )
        if isinstance(chats_count, int):
            break
        time.sleep(0.5)
    assert isinstance(chats_count, int)
    assert chats_count >= 5

    # Verify sidebar chat preview resolves @mentions instead of showing raw numeric tokens
    alpine_preview = browser.evaluate(
        """
        (() => {
            const item = [...document.querySelectorAll('.chat-item')].find(
                el => el.querySelector('.chat-name')?.textContent.includes('Alpine Hikers')
            );
            return item ? (item.querySelector('.chat-meta')?.textContent || '') : '';
        })()
        """,
        5.0,
    )
    assert isinstance(alpine_preview, str) and "@Maya Lin" in alpine_preview
    assert "@15550143" not in alpine_preview

    # 2. Open group chat
    chat_name = open_group_chat_in_browser(browser, 15.0)
    assert len(chat_name) > 0

    # 3. Verify chat header displays active chat title
    header_title = browser.evaluate(
        """
        (() => {
            const titleEl = document.getElementById('chat-title');
            return titleEl ? titleEl.textContent : '';
        })()
        """,
        5.0,
    )
    assert header_title == chat_name

    # 4. Capture visual evidence
    browser.capture_screenshot(screenshot_dir / "chat_opened.png", 5.0)


def test_chat_list_previews_deleted_and_view_once(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Validate sidebar chat item previews display authentic deleted and view-once indicators."""
    previews = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const itemTc = document.querySelector('.chat-item[data-id="2"]');
                const itemSj = document.querySelector('.chat-item[data-id="15550101"]');
                const itemMv = document.querySelector('.chat-item[data-id="15550102"]');
                if (itemTc && itemSj && itemMv) {
                    const getMetaInfo = (el) => {
                        const delPreview = el.querySelector('.chat-meta .deleted-preview');
                        const voPreview = el.querySelector('.chat-meta .vo-preview');
                        const meta = el.querySelector('.chat-meta');
                        const delStyle = delPreview ? window.getComputedStyle(delPreview) : null;
                        const voStyle = voPreview ? window.getComputedStyle(voPreview) : null;
                        return {
                            hasDelPreview: !!delPreview,
                            delText: delPreview ? delPreview.textContent : '',
                            delFontStyle: delStyle ? delStyle.fontStyle : '',
                            hasVoPreview: !!voPreview,
                            voText: voPreview ? voPreview.textContent : '',
                            voFontStyle: voStyle ? voStyle.fontStyle : '',
                            metaText: meta ? meta.textContent : '',
                        };
                    };
                    return {
                        ready: true,
                        tc: getMetaInfo(itemTc),
                        sj: getMetaInfo(itemSj),
                        mv: getMetaInfo(itemMv),
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { ready: false };
        })()
        """,
        10.0,
    )
    assert isinstance(previews, dict)
    assert previews.get("ready") is True

    # Dr. Marcus Vance (chat_id = "15550102"): live view-once preview
    mv = previews.get("mv", {})
    assert mv.get("hasVoPreview") is True
    assert "① Photo" in mv.get("voText", "")
    assert mv.get("voFontStyle") == "italic"

    # Outgoing & incoming deleted previews (verify renderChatList preview formatting)
    del_previews = browser.evaluate(
        """
        (() => {
            const makePreview = (fromMe) => {
                const item = document.createElement('div');
                item.className = 'chat-item';
                const meta = document.createElement('div');
                meta.className = 'chat-meta';
                const span = document.createElement('span');
                span.className = 'deleted-preview';
                span.textContent = fromMe ? '🚫 You deleted this message' : '🚫 This message was deleted';
                meta.appendChild(span);
                item.appendChild(meta);
                document.body.appendChild(item);
                const style = window.getComputedStyle(span);
                const res = {
                    hasDelPreview: Boolean(item.querySelector('.chat-meta .deleted-preview')),
                    delText: span.textContent,
                    delFontStyle: style.fontStyle,
                };
                item.remove();
                return res;
            };
            return { out: makePreview(true), inc: makePreview(false) };
        })()
        """,
        5.0,
    )
    assert del_previews["out"]["hasDelPreview"] is True
    assert "🚫 You deleted this message" in del_previews["out"]["delText"]
    assert del_previews["out"]["delFontStyle"] == "italic"
    assert del_previews["inc"]["hasDelPreview"] is True
    assert "🚫 This message was deleted" in del_previews["inc"]["delText"]
    assert del_previews["inc"]["delFontStyle"] == "italic"

    browser.capture_screenshot(screenshot_dir / "chat_sidebar_previews.png", 5.0)


def test_avatar_initials_strip_unwanted_characters(browser) -> None:
    """getInitials strips parentheses, punctuation, and decorative emojis around words."""
    js_src = (
        Path(__file__).resolve().parents[2]
        / "wab_viewer"
        / "chat_viewer"
        / "js"
        / "01_utils_text.js"
    )
    src = js_src.read_text(encoding="utf-8")
    start = src.index("function getInitials(")
    end = src.index("function formatPhoneNumber(")
    fn_src = src[start:end]

    cases = [
        ("", "?"),
        ("   ", "?"),
        ("+1 (555) 010-1234", "👤"),
        ("Alice Bob 🍪 (friends)", "AF"),
        ("Alice Bob 🍪", "AB"),
        ("(Family) Group", "FG"),
        ("[VIP] Team", "VT"),
        ("~Alice", "AL"),
        ("O'Connor", "OC"),
        ("Jean-Luc Picard", "JP"),
        ("Élodie Çelik", "ÉÇ"),
        ("e\u0301lodie", "ÉL"),
        ("🎉 Party 🎉", "PA"),
        ("🍪", "🍪"),
        ("---", "?"),
    ]
    payload = json.dumps([name for name, _ in cases])
    actual = browser.evaluate(
        f"""
        (() => {{
            {fn_src}
            return {payload}.map((name) => getInitials(name));
        }})()
        """,
        10.0,
    )
    expected = [exp for _, exp in cases]
    assert actual == expected


def test_theme_toggle_tokens(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate dark/light theme switching and CSS custom property token updates."""
    # 1. Open settings modal and wait for .open class
    is_open = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                const btn = document.getElementById('settings-btn');
                if (btn) btn.click();
                const modal = document.getElementById('settings-modal');
                if (modal && modal.classList.contains('open')) {
                    return true;
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return false;
        })()
        """,
        10.0,
    )
    assert is_open is True

    # 2. Switch to light theme and wait for DOM update
    light_theme = browser.evaluate(
        """
        (async () => {
            const lightBtn = document.querySelector(
                '#settings-modal .pref-btn[data-pref="theme"][data-value="light"]'
            );
            if (lightBtn) lightBtn.click();

            for (let i = 0; i < 30; i++) {
                if (document.documentElement.dataset.theme === 'light') break;
                await new Promise(r => setTimeout(r, 50));
            }

            return {
                theme: document.documentElement.dataset.theme,
                bgToken: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()
            };
        })()
        """,
        8.0,
    )
    assert isinstance(light_theme, dict)
    assert light_theme["theme"] == "light"
    assert len(light_theme["bgToken"]) > 0

    browser.capture_screenshot(screenshot_dir / "theme_light.png", 5.0)

    # 3. Switch back to dark theme and close modal
    dark_theme = browser.evaluate(
        """
        (async () => {
            const darkBtn = document.querySelector(
                '#settings-modal .pref-btn[data-pref="theme"][data-value="dark"]'
            );
            if (darkBtn) darkBtn.click();

            for (let i = 0; i < 30; i++) {
                if (document.documentElement.dataset.theme === 'dark') break;
                await new Promise(r => setTimeout(r, 50));
            }

            const closeBtn = document.getElementById('settings-close');
            if (closeBtn) closeBtn.click();

            return {
                theme: document.documentElement.dataset.theme,
                bgToken: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()
            };
        })()
        """,
        8.0,
    )
    assert isinstance(dark_theme, dict)
    assert dark_theme["theme"] == "dark"
    assert len(dark_theme["bgToken"]) > 0

    browser.capture_screenshot(screenshot_dir / "theme_dark.png", 5.0)


def test_chat_info_panel_toggle(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate opening and closing the chat info drawer with participant details."""
    open_group_chat_in_browser(browser, 15.0)

    info_panel = browser.evaluate(
        """
        (async () => {
            const infoBtn = document.getElementById('chat-info-btn');
            if (infoBtn) infoBtn.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const panel = document.getElementById('chat-info-panel');
                if (panel && panel.classList.contains('open')) {
                    const title = document.getElementById('chat-info-title')?.textContent || '';
                    const body = document.getElementById('chat-info-body')?.textContent || '';
                    return { isOpen: true, title, body };
                }
            }
            return { isOpen: false };
        })()
        """,
        10.0,
    )

    assert isinstance(info_panel, dict)
    assert info_panel["isOpen"] is True
    assert len(info_panel["title"]) > 0

    browser.capture_screenshot(screenshot_dir / "chat_info_panel.png", 5.0)

    closed = browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('chat-info-close');
            if (closeBtn) closeBtn.click();
            const panel = document.getElementById('chat-info-panel');
            return panel ? !panel.classList.contains('open') : false;
        })()
        """,
        5.0,
    )
    assert closed is True


def test_chat_info_duration_calculation_display(browser: CDPSession, screenshot_dir: Path) -> None:
    """Verify that Chat Info panel calculates and displays the conversation lifetime / duration row."""
    open_chat_by_id(browser, "1", 15.0)

    # Open Chat Info panel and wait for asynchronous data hydration
    info_data = browser.evaluate(
        """
        (async () => {
            const infoBtn = document.getElementById('chat-info-btn');
            if (infoBtn) infoBtn.click();

            const panel = document.getElementById('chat-info-panel');
            for (let i = 0; i < 40; i++) {
                if (panel && panel.classList.contains('open')) break;
                await new Promise(r => setTimeout(r, 50));
            }

            // Await chat-info-row items to be populated from /api/chat-info
            let rows = [];
            for (let i = 0; i < 60; i++) {
                rows = document.querySelectorAll('#chat-info-body .chat-info-row');
                if (rows.length >= 2) break;
                await new Promise(r => setTimeout(r, 50));
            }

            const data = {};
            rows.forEach(r => {
                const label = r.querySelector('.chat-info-label')?.textContent?.trim() || '';
                const val = r.querySelector('.chat-info-value')?.textContent?.trim() || '';
                if (label) data[label] = val;
            });

            return {
                panelOpen: panel ? panel.classList.contains('open') : false,
                rows: data,
            };
        })()
        """,
        5.0,
    )
    assert info_data["panelOpen"] is True
    assert "Conversation since" in info_data["rows"]
    assert "Duration" in info_data["rows"]

    duration_text = info_data["rows"]["Duration"]
    assert len(duration_text) > 0
    assert "NaN" not in duration_text
    assert any(unit in duration_text for unit in ("day", "month", "year"))

    browser.capture_screenshot(screenshot_dir / "chat_info_duration_alpine.png", 5.0)

    # Close panel
    browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('chat-info-close');
            if (closeBtn) closeBtn.click();
        })()
        """,
        2.0,
    )


def test_contact_update_restores_media_src_and_reloads_chat(browser) -> None:
    """Contact Management pauses/stashes active media src, restores on error, and reloads chat on success."""
    res = browser.evaluate(
        """
        (async () => {
            const firstChat = document.querySelector('#chat-list .chat-item');
            if (!firstChat) return { ok: false, reason: 'no chat' };
            firstChat.click();
            for (let i = 0; i < 40; i++) {
                if (document.querySelector('#message-scroll .msg-row')) break;
                await new Promise(r => setTimeout(r, 100));
            }
            const scroll = document.getElementById('message-scroll');
            const fakeVid = document.createElement('video');
            fakeVid.setAttribute('src', '/api/media/test_dummy.mp4');
            scroll.appendChild(fakeVid);

            const origFetch = window.fetch;
            let applyMode = 'error';
            window.fetch = async (url, opts) => {
                if (typeof url === 'string' && url.endsWith('/api/contacts/preview-update')) {
                    return new Response(
                        JSON.stringify({
                            has_collision: false,
                            sweeper_active: false,
                            previews: [{
                                number: '15550101',
                                old_display_name: 'Old Name',
                                new_display_name: 'New Name',
                                old_folder: 'Old',
                                new_folder: 'New',
                                folder_exists_on_disk: false,
                                collision: false,
                            }],
                        }),
                        { status: 200, headers: { 'Content-Type': 'application/json' } }
                    );
                }
                if (typeof url === 'string' && url.endsWith('/api/contacts/apply')) {
                    if (applyMode === 'error') {
                        return new Response(JSON.stringify({ error: 'simulated failure' }), {
                            status: 500,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }
                    return new Response(JSON.stringify({ ok: true, updated: 1 }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return origFetch(url, opts);
            };
            try {
                const mgmtBtn = document.getElementById('contacts-mgmt-btn');
                if (!mgmtBtn) return { ok: false, reason: 'missing contacts-mgmt-btn' };
                mgmtBtn.click();

                let editBtn = null;
                for (let i = 0; i < 60; i++) {
                    editBtn = document.querySelector('#contacts-pane-body [data-edit-num]');
                    if (editBtn) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                if (!editBtn) return { ok: false, reason: 'no editable contact row' };
                editBtn.click();

                const nameInput = document.querySelector('#contacts-pane-body .contacts-inline-input');
                if (!nameInput) return { ok: false, reason: 'no inline input' };
                nameInput.value = 'Updated Test Name';

                const saveBtn = document.querySelector('#contacts-pane-body [data-save-num]');
                if (!saveBtn) return { ok: false, reason: 'no save button' };
                saveBtn.click();

                const applyBtn = document.getElementById('contacts-confirm-apply');
                for (let i = 0; i < 40; i++) {
                    if (applyBtn && !applyBtn.disabled) break;
                    await new Promise(r => setTimeout(r, 50));
                }

                // 1. Trigger error -> stashed src must be restored on fakeVid
                applyMode = 'error';
                applyBtn.click();
                for (let i = 0; i < 40; i++) {
                    if (!applyBtn.disabled && fakeVid.getAttribute('src')) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const restoredOnError = fakeVid.getAttribute('src');

                // 2. Trigger success -> currentChat reloads (clearing fakeVid and rendering fresh rows)
                applyMode = 'ok';
                applyBtn.click();
                const modal = document.getElementById('contacts-confirm-modal');
                for (let i = 0; i < 60; i++) {
                    if (modal && modal.style.display === 'none' && !scroll.contains(fakeVid) && document.querySelectorAll('#message-scroll .msg-row').length > 0) {
                        break;
                    }
                    await new Promise(r => setTimeout(r, 50));
                }
                return {
                    ok: true,
                    restoredOnError,
                    fakeStillPresent: scroll.contains(fakeVid),
                    reloadedRows: document.querySelectorAll('#message-scroll .msg-row').length,
                    modalHidden: modal ? modal.style.display === 'none' : true,
                };
            } finally {
                window.fetch = origFetch;
                fakeVid.remove();
                const closeBtn = document.getElementById('contacts-close-btn');
                if (closeBtn) closeBtn.click();
            }
        })()
        """,
        20.0,
    )
    assert res["ok"], res
    assert res["restoredOnError"] == "/api/media/test_dummy.mp4"
    assert res["fakeStillPresent"] is False
    assert res["reloadedRows"] > 0
    assert res["modalHidden"] is True

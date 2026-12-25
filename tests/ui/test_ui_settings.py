"""UI tests for Settings modal navigation, search, Escape handling, and Web Import settings."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession

pytestmark = pytest.mark.ui


def test_settings_scrollable_on_small_viewport(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate that Settings modal adapts and scrolls when viewport is smaller than settings."""
    # 1. Set viewport to small height (450px) where settings content (~560px) overflows
    browser.ws.send_json(
        {
            "id": 8801,
            "method": "Emulation.setDeviceMetricsOverride",
            "params": {
                "width": 1000,
                "height": 450,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        }
    )
    time.sleep(0.3)

    try:
        # 2. Open settings modal
        opened = browser.evaluate(
            """
            (async () => {
                const btn = document.getElementById('settings-btn');
                if (btn) btn.click();
                for (let i = 0; i < 40; i++) {
                    const modal = document.getElementById('settings-modal');
                    if (modal && modal.classList.contains('open')) return true;
                    await new Promise(r => setTimeout(r, 50));
                }
                return false;
            })()
            """,
            5.0,
        )
        assert opened is True

        # 3. Check that #settings-panel adapts to viewport and #settings-body is scrollable
        metrics = browser.evaluate(
            """
            (() => {
                const modal = document.getElementById('settings-modal');
                const panel = document.getElementById('settings-panel');
                const body = document.getElementById('settings-body');
                const header = document.getElementById('settings-header');
                const winHeight = window.innerHeight;

                return {
                    winHeight,
                    panelHeight: panel.offsetHeight,
                    headerHeight: header.offsetHeight,
                    bodyScrollHeight: body.scrollHeight,
                    bodyClientHeight: body.clientHeight,
                    bodyOverflowY: getComputedStyle(body).overflowY,
                    isBodyScrollable: body.scrollHeight > body.clientHeight,
                    fitsInViewport: panel.offsetHeight <= winHeight
                };
            })()
            """,
            5.0,
        )

        assert metrics["fitsInViewport"] is True
        assert metrics["isBodyScrollable"] is True
        assert metrics["bodyOverflowY"] == "auto"

        # 4. Scroll settings-body and verify scroll position updates
        scroll_res = browser.evaluate(
            """
            (() => {
                const body = document.getElementById('settings-body');
                body.scrollTop = 150;
                return {
                    scrollTop: body.scrollTop,
                    didScroll: body.scrollTop > 0
                };
            })()
            """,
            5.0,
        )
        assert scroll_res["didScroll"] is True

        # 5. Capture visual evidence
        browser.capture_screenshot(screenshot_dir / "settings_small_viewport_scrolled.png", 5.0)

        # 6. Close modal
        browser.evaluate(
            """
            (() => {
                const closeBtn = document.getElementById('settings-close');
                if (closeBtn) closeBtn.click();
            })()
            """,
            5.0,
        )
    finally:
        browser.ws.send_json(
            {
                "id": 8802,
                "method": "Emulation.clearDeviceMetricsOverride",
                "params": {},
            }
        )
        time.sleep(0.3)


def test_settings_modal_closes_on_escape(browser) -> None:
    """Pressing Escape closes #settings-modal when open."""
    res = browser.evaluate(
        """
        (() => {
            const btn = document.getElementById('settings-btn');
            const modal = document.getElementById('settings-modal');
            if (!btn || !modal) return { ok: false };
            btn.click();
            const opened = modal.classList.contains('open');
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            const closedAfterEsc = !modal.classList.contains('open');
            return { ok: true, opened, closedAfterEsc };
        })()
        """,
        10.0,
    )
    assert res["ok"]
    assert res["opened"] is True
    assert res["closedAfterEsc"] is True


def test_settings_master_detail_navigation_and_search(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Verify master-detail settings rail layout, tab switching, cross-tab search, and mobile push nav."""
    browser.ws.send_json(
        {
            "id": 9101,
            "method": "Emulation.setDeviceMetricsOverride",
            "params": {"width": 1200, "height": 800, "deviceScaleFactor": 1, "mobile": False},
        }
    )
    time.sleep(0.2)

    try:
        desktop = browser.evaluate(
            """
            (async () => {
                const btn = document.getElementById('settings-btn');
                if (btn) {
                    btn.focus();
                    btn.click();
                }
                for (let i = 0; i < 40; i++) {
                    if (document.getElementById('settings-modal')?.classList.contains('open')) break;
                    await new Promise(r => setTimeout(r, 40));
                }
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));

                const panel = document.getElementById('settings-panel');
                const focusInsideOnOpen = panel.contains(document.activeElement);

                // '/' focuses settings search rather than background sidebar search
                document.activeElement.dispatchEvent(
                    new KeyboardEvent('keydown', { key: '/', bubbles: true, cancelable: true })
                );
                const slashFocusedSettingsSearch = document.activeElement?.id === 'settings-search-input';
                document.activeElement.blur();
                panel.focus();

                const rail = document.getElementById('settings-rail');
                const content = document.querySelector('#settings-panel .settings-content');
                const firstTab = document.querySelector('.settings-rail-item[data-settings-tab="appearance"]');
                const railRect = rail.getBoundingClientRect();
                const contentRect = content.getBoundingClientRect();
                const firstRect = firstTab.getBoundingClientRect();

                // Switch to Voice & AI tab and verify '/' on <select> and ffmpeg hint preservation
                const voiceTab = document.querySelector('.settings-rail-item[data-settings-tab="voice-ai"]');
                voiceTab.click();
                await new Promise(r => setTimeout(r, 40));
                const appHidden = document.querySelector('[data-settings-page="appearance"]').classList.contains('is-hidden');
                const voiceVisible = !document.querySelector('[data-settings-page="voice-ai"]').classList.contains('is-hidden');
                const pageTitle = document.getElementById('settings-page-title').textContent.trim();

                const wavSelect = document.getElementById('vt-convert-wav');
                wavSelect.focus();
                wavSelect.dispatchEvent(
                    new KeyboardEvent('keydown', { key: '/', bubbles: true, cancelable: true })
                );
                const selectSlashSafe = document.activeElement?.id !== 'search-input';
                wavSelect.dispatchEvent(new Event('change'));
                await new Promise(r => setTimeout(r, 40));
                const ffmpegHintPreserved = Boolean(document.getElementById('vt-ffmpeg-hint'));

                const streamOffBtn = document.querySelector('#settings-vt-stt-card .pref-btn[data-pref="vt_stream_enabled"][data-value="0"]');
                const streamOnBtn = document.querySelector('#settings-vt-stt-card .pref-btn[data-pref="vt_stream_enabled"][data-value="1"]');
                const streamDefaultOff = Boolean(
                    streamOffBtn?.classList.contains('active')
                    && streamOnBtn
                    && !streamOnBtn.classList.contains('active')
                );
                if (streamOnBtn) streamOnBtn.click();
                await new Promise(r => setTimeout(r, 50));
                const streamToggledOn = Boolean(
                    streamOnBtn?.classList.contains('active')
                    && !streamOffBtn?.classList.contains('active')
                );
                if (streamOffBtn) streamOffBtn.click();
                await new Promise(r => setTimeout(r, 50));

                const datePreviewText = document.getElementById('settings-date-preview').textContent.trim();

                // Search for ffmpeg across tabs
                const searchInput = document.getElementById('settings-search-input');
                searchInput.value = 'ffmpeg';
                searchInput.dispatchEvent(new Event('input'));
                await new Promise(r => setTimeout(r, 40));
                const resultsEl = document.getElementById('settings-search-results');
                const hitCount = resultsEl.querySelectorAll('.settings-rail-item').length;
                const firstHit = resultsEl.querySelector('.settings-rail-item');
                if (firstHit) firstHit.click();
                await new Promise(r => setTimeout(r, 40));

                // Clear search and switch back to Appearance for screenshot
                document.getElementById('settings-search-clear').click();
                firstTab.click();
                await new Promise(r => setTimeout(r, 40));

                return {
                    focusInsideOnOpen,
                    slashFocusedSettingsSearch,
                    selectSlashSafe,
                    ffmpegHintPreserved,
                    streamDefaultOff,
                    streamToggledOn,
                    datePreviewText,
                    sideBySide: contentRect.left >= railRect.right - 2,
                    menuStartsNearTop: (firstRect.top - railRect.top) < 110,
                    appHidden,
                    voiceVisible,
                    pageTitle,
                    hitCount,
                };
            })()
            """,
            8.0,
        )
        assert desktop["focusInsideOnOpen"] is True, desktop
        assert desktop["slashFocusedSettingsSearch"] is True, desktop
        assert desktop["selectSlashSafe"] is True, desktop
        assert desktop["ffmpegHintPreserved"] is True, desktop
        assert desktop["streamDefaultOff"] is True, desktop
        assert desktop["streamToggledOn"] is True, desktop
        assert desktop["datePreviewText"].startswith("Preview:"), desktop
        assert desktop["sideBySide"] is True, desktop
        assert desktop["menuStartsNearTop"] is True, desktop
        assert desktop["appHidden"] is True, desktop
        assert desktop["voiceVisible"] is True, desktop
        assert desktop["pageTitle"] == "Voice & AI", desktop
        assert desktop["hitCount"] >= 1, desktop

        browser.capture_screenshot(screenshot_dir / "settings_master_detail_desktop.png", 5.0)
        restored_id = browser.evaluate(
            """
            (() => {
                document.getElementById('settings-close').click();
                return document.activeElement ? document.activeElement.id : '';
            })()
            """,
            3.0,
        )
        assert restored_id == "settings-btn", restored_id

        # Mobile viewport two-level push navigation
        browser.ws.send_json(
            {
                "id": 9102,
                "method": "Emulation.setDeviceMetricsOverride",
                "params": {"width": 375, "height": 667, "deviceScaleFactor": 1, "mobile": True},
            }
        )
        time.sleep(0.2)

        mobile_list = browser.evaluate(
            """
            (async () => {
                document.getElementById('settings-btn').click();
                await new Promise(r => setTimeout(r, 100));
                const panel = document.getElementById('settings-panel');
                const sub = document.getElementById('settings-sub-appearance');
                return {
                    detailClosedInitially: !panel.classList.contains('mobile-detail-open'),
                    subtitleVisible: getComputedStyle(sub).display !== 'none' && sub.textContent.length > 0,
                };
            })()
            """,
            5.0,
        )
        assert mobile_list["detailClosedInitially"] is True, mobile_list
        assert mobile_list["subtitleVisible"] is True, mobile_list
        browser.capture_screenshot(screenshot_dir / "settings_mobile_list.png", 5.0)

        mobile_detail = browser.evaluate(
            """
            (async () => {
                document.querySelector('.settings-rail-item[data-settings-tab="language"]').click();
                await new Promise(r => setTimeout(r, 260));
                const panel = document.getElementById('settings-panel');
                const backBtn = document.getElementById('settings-mobile-back');
                const title = document.getElementById('settings-page-title').textContent.trim();
                const openBeforeBack = panel.classList.contains('mobile-detail-open');
                const backVisible = getComputedStyle(backBtn).display !== 'none';
                return { openBeforeBack, backVisible, title };
            })()
            """,
            5.0,
        )
        assert mobile_detail["openBeforeBack"] is True, mobile_detail
        assert mobile_detail["backVisible"] is True, mobile_detail
        assert mobile_detail["title"] == "Language & Format", mobile_detail
        browser.capture_screenshot(screenshot_dir / "settings_mobile_detail.png", 5.0)

        back_ok = browser.evaluate(
            """
            (() => {
                document.getElementById('settings-mobile-back').click();
                const closed = !document.getElementById('settings-panel').classList.contains('mobile-detail-open');
                document.getElementById('settings-close').click();
                return closed;
            })()
            """,
            5.0,
        )
        assert back_ok is True
    finally:
        browser.ws.send_json(
            {"id": 9103, "method": "Emulation.clearDeviceMetricsOverride", "params": {}}
        )
        time.sleep(0.1)


def test_web_import_settings_avatars_and_clear(tmp_path: Path, screenshot_dir: Path) -> None:
    """Verify Settings ZIP import, live avatar rendering across surfaces, dark/light themes, and clear."""
    import base64
    import io
    import threading
    import urllib.request
    import zipfile

    from tests.conftest import make_android_db, make_archive_db
    from wab_viewer.main import create_app

    from .cdp_driver import find_free_port, launch_browser_session

    wa_path = tmp_path / "msgstore.db"
    arch_path = tmp_path / ".wa_media_archiver.db"
    wa_conn = make_android_db(wa_path)
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (1, '15550100401', '15550100401@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO jid (_id, user, raw_string) VALUES (2, '15550100402', '15550100402@s.whatsapp.net')"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden, display_message_row_id) VALUES (1, 1, 1700000002000, 0, 1)"
    )
    wa_conn.execute(
        "INSERT INTO chat (_id, jid_row_id, sort_timestamp, hidden, display_message_row_id) VALUES (2, 2, 1700000001000, 0, 2)"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (1, 1, 0, 1, 1700000002000, 'Hey from avatar contact', 0, 'k1')"
    )
    wa_conn.execute(
        "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id) "
        "VALUES (2, 2, 0, 2, 1700000001000, 'Hey from no-avatar contact', 0, 'k2')"
    )
    wa_conn.commit()
    wa_conn.close()

    arch_conn = make_archive_db(arch_path)
    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550100401', 'Saved Elena (15550100401)', 'Saved Elena')"
    )
    arch_conn.commit()
    arch_conn.close()

    # Valid 1x1 PNG so Chromium img.complete && naturalWidth > 0 succeeds.
    png_1x1 = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    manifest = {
        "schema_version": 1,
        "source_meta": {"os": "windows", "browser": "Chrome", "profile": "Default"},
        "contacts": [
            {
                "entity_type": "contact",
                "entity_id": "15550100401",
                "pushname": "ElenaPush",
                "about": "Always offline-first ✨",
                "about_ts": 1700000500000,
                "is_business": 1,
                "verified_name": "Elena Studio",
                "avatar_file": "avatars/elena.png",
            },
            {
                "entity_type": "contact",
                "entity_id": "15550100402",
                "pushname": "Lucas",
                "avatar_file": None,
            },
        ],
        "groups": [],
        "lid_mappings": [],
    }
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zf.writestr("avatars/elena.png", png_1x1)
    zip_b64 = base64.b64encode(zip_buf.getvalue()).decode("ascii")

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
            f"""
            (async () => {{
                for (let i = 0; i < 60; i++) {{
                    if (document.querySelectorAll('.chat-item').length >= 2) break;
                    await new Promise(r => setTimeout(r, 100));
                }}

                // 1. Open Settings -> Search & Database tab and upload ZIP via UI API.
                document.getElementById('settings-btn')?.click();
                await new Promise(r => setTimeout(r, 150));
                document.querySelector('.settings-rail-item[data-settings-tab="storage"]')?.click();
                await new Promise(r => setTimeout(r, 150));

                const binStr = atob("{zip_b64}");
                const bytes = new Uint8Array(binStr.length);
                for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
                const file = new File([bytes], "wa_export.zip", {{ type: "application/zip" }});
                const dt = new DataTransfer();
                dt.items.add(file);
                const inp = document.getElementById("web-import-file-input");
                Object.defineProperty(inp, "files", {{ value: dt.files, configurable: true }});
                inp.dispatchEvent(new Event("change", {{ bubbles: true }}));

                for (let i = 0; i < 60; i++) {{
                    const clr = document.getElementById("web-import-clear-btn");
                    if (clr && clr.style.display !== "none") break;
                    await new Promise(r => setTimeout(r, 50));
                }}
                await new Promise(r => setTimeout(r, 150));

                const summaryText = document.getElementById("web-import-summary")?.textContent || "";
                const clearVisible = document.getElementById("web-import-clear-btn")?.style.display !== "none";

                // Close settings modal
                document.getElementById("settings-close")?.click();
                await new Promise(r => setTimeout(r, 200));

                // 2. Verify sidebar avatars & fallback name for Lucas (~Lucas, no <img>).
                const elenaRow = document.querySelector('.chat-item[data-id="15550100401"]');
                const lucasRow = document.querySelector('.chat-item[data-id="15550100402"]');
                const elenaImg = elenaRow?.querySelector('img.wa-avatar-img');
                const lucasImg = lucasRow?.querySelector('img.wa-avatar-img');
                if (elenaImg && !elenaImg.complete) {{
                    await new Promise(r => {{
                        elenaImg.addEventListener("load", r, {{ once: true }});
                        setTimeout(r, 1500);
                    }});
                }}

                // 3. Click Elena chat -> check header avatar + open Chat Info for bio & pushname.
                elenaRow?.click();
                for (let i = 0; i < 40; i++) {{
                    const loading = document.getElementById("chat-loading");
                    if (loading && loading.style.display === "none") break;
                    await new Promise(r => setTimeout(r, 50));
                }}
                await new Promise(r => setTimeout(r, 150));

                const hdrImg = document.querySelector('#chat-header-avatar img.wa-avatar-img');
                document.getElementById('chat-header-info')?.click();
                for (let i = 0; i < 40; i++) {{
                    const details = document.getElementById("chat-info-details");
                    if (details && details.textContent.includes("Always offline-first")) break;
                    await new Promise(r => setTimeout(r, 50));
                }}

                const infoText = document.getElementById("chat-info-details")?.textContent || "";
                const infoImg = document.querySelector('#chat-info-avatar img.wa-avatar-img');

                return {{
                    summaryText,
                    clearVisible,
                    elenaName: elenaRow?.querySelector('.chat-name')?.textContent || '',
                    lucasName: lucasRow?.querySelector('.chat-name')?.textContent || '',
                    elenaImgOk: Boolean(elenaImg && elenaImg.complete && elenaImg.naturalWidth > 0),
                    lucasHasImg: Boolean(lucasImg),
                    hdrImgOk: Boolean(hdrImg && hdrImg.complete),
                    infoImgOk: Boolean(infoImg && infoImg.complete),
                    hasBio: infoText.includes("Always offline-first"),
                    hasPush: infoText.includes("~ElenaPush"),
                }};
            }})()
            """,
            20.0,
        )
        assert isinstance(res, dict), res
        assert res["clearVisible"] is True, res
        assert res["elenaName"] == "Saved Elena", res
        assert res["lucasName"] == "~Lucas", res
        assert res["elenaImgOk"] is True, res
        assert res["lucasHasImg"] is False, res
        assert res["hdrImgOk"] is True, res
        assert res["infoImgOk"] is True, res
        assert res["hasBio"] is True, res
        assert res["hasPush"] is True, res

        session.capture_screenshot(screenshot_dir / "web_import_avatars_dark.png", 5.0)

        # Switch to light theme & capture screenshot + verify Clear removes avatars cleanly.
        cleared = session.evaluate(
            """
            (async () => {
                document.getElementById('settings-btn')?.click();
                await new Promise(r => setTimeout(r, 150));
                document.querySelector('.pref-btn[data-pref="theme"][data-value="light"]')?.click();
                await new Promise(r => setTimeout(r, 150));
                document.querySelector('.settings-rail-item[data-settings-tab="storage"]')?.click();
                await new Promise(r => setTimeout(r, 150));
                window.confirm = () => true;
                document.getElementById("web-import-clear-btn")?.click();
                for (let i = 0; i < 60; i++) {
                    const clr = document.getElementById("web-import-clear-btn");
                    if (clr && clr.style.display === "none") break;
                    await new Promise(r => setTimeout(r, 50));
                }
                await new Promise(r => setTimeout(r, 150));
                const elenaImgAfter = document.querySelector('.chat-item[data-id="15550100401"] img.wa-avatar-img');
                const hdrImgAfter = document.querySelector('#chat-header-avatar img.wa-avatar-img');
                return {
                    theme: document.documentElement.dataset.theme,
                    summary: document.getElementById("web-import-summary")?.textContent || "",
                    elenaHasImgAfter: Boolean(elenaImgAfter),
                    hdrHasImgAfter: Boolean(hdrImgAfter),
                };
            })()
            """,
            15.0,
        )
        assert cleared["theme"] == "light"
        assert cleared["elenaHasImgAfter"] is False
        assert cleared["hdrHasImgAfter"] is False
        session.capture_screenshot(screenshot_dir / "web_import_cleared_light.png", 5.0)
    finally:
        session.close()

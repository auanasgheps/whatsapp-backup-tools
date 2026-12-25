"""UI tests for static HTML chat export and Export ZIP import modal flows."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_export_modal_and_static_html_file_rendering(
    browser: CDPSession, tmp_path: Path, monkeypatch
) -> None:
    """Verify Export flyout drawer interaction in live viewer and offline file:// static HTML rendering."""
    open_group_chat_in_browser(browser, 25.0)

    drawer_res = browser.evaluate(
        """
        (async () => {
            const menuBtn = document.getElementById('chat-menu-btn');
            if (menuBtn) menuBtn.click();
            const exportBtn = document.getElementById('chat-export-btn');
            if (!exportBtn) return { error: 'missing export btn' };
            exportBtn.click();
            await new Promise(r => setTimeout(r, 150));

            const drawer = document.getElementById('chat-export-drawer');
            const isOpen = Boolean(drawer && drawer.classList.contains('open'));
            const isFlyout = Boolean(drawer && drawer.classList.contains('chat-drawer'));

            const vtDrawer = document.getElementById('chat-transcription-drawer');
            const vtTitleSize = vtDrawer ? parseFloat(getComputedStyle(vtDrawer.querySelector('.chat-drawer-title')).fontSize) : 0;
            const exportTitleSize = drawer ? parseFloat(getComputedStyle(drawer.querySelector('.chat-drawer-title')).fontSize) : 0;
            const exportWidth = drawer ? drawer.getBoundingClientRect().width : 0;
            const radioEl = drawer ? drawer.querySelector('input[name="export-span"]') : null;
            const radioHeight = radioEl ? radioEl.getBoundingClientRect().height : 0;

            const htmlRadio = document.querySelector('input[name="export-format"][value="html"]');
            htmlRadio.checked = true;
            htmlRadio.dispatchEvent(new Event('change'));
            const htmlOptsVisible = getComputedStyle(document.getElementById('export-html-options')).display !== 'none';

            const mediaCb = document.getElementById('export-include-media');
            mediaCb.checked = true;
            mediaCb.dispatchEvent(new Event('change'));
            const videosVisible = getComputedStyle(document.getElementById('export-include-videos-wrap')).display !== 'none';
            const cbHeight = mediaCb.getBoundingClientRect().height;

            const customRadio = document.querySelector('input[name="export-span"][value="custom"]');
            customRadio.checked = true;
            customRadio.dispatchEvent(new Event('change'));
            const dateInputHeight = document.getElementById('export-date-from').getBoundingClientRect().height;

            // Switch back to 'all' span and wait for /api/export/estimate to render human-readable size
            const allRadio = document.querySelector('input[name="export-span"][value="all"]');
            allRadio.checked = true;
            allRadio.dispatchEvent(new Event('change'));
            for (let i = 0; i < 30; i++) {
                const txt = document.getElementById('export-estimate-summary')?.textContent || '';
                if (/\\([\\d.]+ (B|KB|MB|GB)\\)/.test(txt)) break;
                await new Promise(r => setTimeout(r, 100));
            }
            const estimateText = document.getElementById('export-estimate-summary')?.textContent || '';
            const hasHumanReadableSize = /\\([\\d.]+ (KB|MB|GB)\\)/.test(estimateText);

            document.getElementById('export-drawer-close').click();
            const isClosed = !drawer.classList.contains('open');
            return {
                isOpen,
                isFlyout,
                titleSizeMatches: exportTitleSize === vtTitleSize && exportTitleSize <= 15,
                widthMatchesDrawer: exportWidth >= 340 && exportWidth <= 420,
                radioHeightOk: radioHeight <= 18,
                cbHeightOk: cbHeight <= 18,
                dateInputHeightOk: dateInputHeight <= 36,
                hasHumanReadableSize,
                htmlOptsVisible,
                videosVisible,
                isClosed,
            };
        })()
        """,
        10.0,
    )
    assert drawer_res == {
        "isOpen": True,
        "isFlyout": True,
        "titleSizeMatches": True,
        "widthMatchesDrawer": True,
        "radioHeightOk": True,
        "cbHeightOk": True,
        "dateInputHeightOk": True,
        "hasHumanReadableSize": True,
        "htmlOptsVisible": True,
        "videosVisible": True,
        "isClosed": True,
    }

    # Generate a standalone static HTML export and open it directly via file://
    from tests.conftest import make_android_db, make_archive_db, seed_android_db
    from wab_viewer import main as viewer
    from wab_viewer.context import get_app_viewer_context
    from wab_viewer.export import html_exporter
    from wab_viewer.export.fetcher import ExportOptions

    def _seed(wa_conn, archive_conn, root):
        import base64

        media_dir = root / "Contacts" / "5550140" / "Received"
        media_dir.mkdir(parents=True, exist_ok=True)
        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        )
        (media_dir / "pic.png").write_bytes(tiny_png)
        (media_dir / "vn.opus").write_bytes(b"OggS")

        wa_conn.execute("INSERT INTO jid (_id, user) VALUES (40, '5550140')")
        wa_conn.execute(
            "INSERT INTO chat (_id, jid_row_id, subject, hidden, sort_timestamp, display_message_row_id) "
            "VALUES (6, 40, NULL, 0, 1700000070000, 607)"
        )
        for i in range(1, 6):
            wa_conn.execute(
                "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
                "VALUES (?, 6, ?, 40, ?, ?, 0)",
                (600 + i, i % 2, 1700000000000 + i * 10000, f"Offline msg {i}"),
            )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (606, 6, 0, 40, 1700000060000, 'Photo caption', 1)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (606, 'WhatsApp/Media/WhatsApp Images/pic.png', 'pic.png', 'image/png')"
        )
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            ("WhatsApp/Media/WhatsApp Images/pic.png", "Contacts/5550140/Received/pic.png"),
        )
        wa_conn.execute(
            "INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type) "
            "VALUES (607, 6, 0, 40, 1700000070000, '', 2)"
        )
        wa_conn.execute(
            "INSERT INTO message_media (message_row_id, file_path, media_name, mime_type) "
            "VALUES (607, 'WhatsApp/Media/WhatsApp Voice Notes/vn.opus', 'vn.opus', 'audio/ogg')"
        )
        archive_conn.execute(
            "INSERT INTO archive_copies (original_path, archive_path) VALUES (?, ?)",
            ("WhatsApp/Media/WhatsApp Voice Notes/vn.opus", "Contacts/5550140/Received/vn.opus"),
        )
        wa_conn.commit()
        archive_conn.commit()

    app_dir = tmp_path / "static_app"
    app_dir.mkdir()
    wa_conn = make_android_db(app_dir / "msgstore.db")
    archive_conn = make_archive_db(app_dir / ".wa_media_archiver.db")
    seed_android_db(wa_conn, archive_conn)
    _seed(wa_conn, archive_conn, app_dir)
    wa_conn.close()
    archive_conn.close()
    app = viewer.create_app(app_dir, rescan=False)
    app.config["TESTING"] = True
    ctx = get_app_viewer_context(app)
    monkeypatch.setattr(html_exporter, "EXPORT_PAGE_SIZE", 5)
    out_zip = tmp_path / "static_export.zip"
    html_exporter.export_chat_html(
        ctx,
        ExportOptions(
            chat_id="6",
            chat_type="contact",
            export_format="html",
            include_media=True,
            include_videos=True,
            start_ms=None,
            end_ms=None,
        ),
        out_zip,
    )
    import zipfile

    unzip_dir = tmp_path / "unzipped_export"
    with zipfile.ZipFile(out_zip, "r") as zf:
        zf.extractall(unzip_dir)
    out_html = unzip_dir / "index.html"

    from .cdp_driver import find_free_port, launch_browser_session

    cdp_port = find_free_port()
    profile_dir = tmp_path / "browser_profile_static_export"
    static_session = launch_browser_session(out_html.as_uri(), profile_dir, cdp_port, 30, 0.2)
    try:
        for _ in range(40):
            if static_session.evaluate(
                "document.querySelectorAll('#message-scroll .msg-row').length > 0", 3.0
            ):
                break
            time.sleep(0.1)

        static_res = static_session.evaluate(
            """
            (async () => {
                window.__PAGE_ERRORS = [];
                window.addEventListener('error', e => window.__PAGE_ERRORS.push(e.message || String(e)));

                const page1Count = document.querySelectorAll('#message-scroll .msg-row').length;
                const dateSepCount = document.querySelectorAll('#message-scroll .date-separator').length;
                const pageInfo1 = document.querySelector('#export-pagination-top .export-page-info')?.textContent || '';
                const nextBtn = [...document.querySelectorAll('#export-pagination-top .export-page-btn')]
                    .find(b => b.textContent.includes('Next'));
                if (nextBtn) nextBtn.click();
                await new Promise(r => setTimeout(r, 150));
                const pageInfo2 = document.querySelector('#export-pagination-top .export-page-info')?.textContent || '';

                // Open lightbox on photo in page 2 and close via Escape
                const imgEl = document.querySelector('#message-scroll .msg-media img');
                if (imgEl) imgEl.click();
                await new Promise(r => setTimeout(r, 100));
                const lbOpen = Boolean(document.getElementById('img-lightbox'));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
                await new Promise(r => setTimeout(r, 350));
                // Trigger Escape + '/' with no modal open (tests phoneLayout guard)
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
                document.dispatchEvent(new KeyboardEvent('keydown', { key: '/' }));

                // Click voice note play button (tests currentGalleryAudio guard)
                const playBtn = document.querySelector('#message-scroll .voice-play-btn');
                if (playBtn) playBtn.click();
                await new Promise(r => setTimeout(r, 100));

                document.getElementById('export-theme-btn').click();
                const theme = document.documentElement.getAttribute('data-theme');

                const searchInp = document.getElementById('export-search-input');
                searchInp.value = 'Offline msg 5';
                searchInp.dispatchEvent(new Event('input'));
                await new Promise(r => setTimeout(r, 250));
                const searchCount = document.getElementById('export-search-count')?.textContent || '';
                const exportErr = window.__EXPORT_ERROR || null;
                const msgLen = (window.EXPORT_MESSAGES || []).length;
                return {
                    page1Count,
                    dateSepCount,
                    pageInfo1,
                    pageInfo2,
                    lbOpen,
                    theme,
                    searchCount,
                    exportErr,
                    pageErrors: window.__PAGE_ERRORS,
                    msgLen,
                };
            })()
            """,
            10.0,
        )
        assert static_res["exportErr"] is None, static_res["exportErr"]
        assert static_res["pageErrors"] == [], static_res["pageErrors"]
        assert static_res["page1Count"] == 5, static_res
        assert static_res["dateSepCount"] >= 1, static_res
        assert static_res["pageInfo1"] == "Page 1 of 2"
        assert static_res["pageInfo2"] == "Page 2 of 2"
        assert static_res["lbOpen"] is True
        assert static_res["theme"] == "dark"
        assert static_res["searchCount"] == "1 / 1"
    finally:
        static_session.close()


def _cdp_call(session: CDPSession, method: str, params: dict, timeout: float) -> dict:
    """Send a single CDP command and wait for its matching response."""
    req_id = session._next_id
    session._next_id += 1
    session.ws.send_json({"id": req_id, "method": method, "params": params})
    deadline = time.time() + timeout
    while time.time() < deadline:
        remaining = max(0.5, deadline - time.time())
        try:
            msg = session.ws.recv_json(min(remaining, 2.0))
        except TimeoutError:
            continue
        if msg.get("id") == req_id:
            if "error" in msg:
                raise RuntimeError(f"CDP {method} error: {msg['error']}")
            return msg.get("result", {})
    raise TimeoutError(f"CDP {method} timed out after {timeout}s")


def test_export_zip_import_modal_flows(
    browser: CDPSession, screenshot_dir: Path, tmp_path: Path
) -> None:
    """Validate Export ZIP import entry points, a11y focus trap, raw upload, and completion."""
    import zipfile

    zip_path = tmp_path / "WhatsApp Chat with Legacy Friend.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "WhatsApp Chat with Legacy Friend.txt",
            "25/04/2020, 10:00 - Legacy Friend: Hello from 2020!\n"
            "25/04/2020, 10:01 - Bob Demo: Great to find this chat!\n",
        )

    # Reload to confirm fresh empty-pane state without an active chat
    browser.evaluate("location.reload()", 5.0)
    time.sleep(0.5)
    entry_state = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 100; i++) {
                if (document.querySelectorAll('.chat-item').length > 0) break;
                await new Promise(r => setTimeout(r, 100));
            }
            const chatsVis = getComputedStyle(document.getElementById('empty-pane-import-btn')).display;
            const callsBtn = document.getElementById('tab-btn-calls');
            let callsVis = 'n/a';
            if (callsBtn && !callsBtn.disabled) {
                callsBtn.click();
                await new Promise(r => setTimeout(r, 150));
                callsVis = getComputedStyle(document.getElementById('empty-pane-import-btn')).display;
                document.getElementById('tab-btn-chats').click();
                await new Promise(r => setTimeout(r, 150));
            }
            const hasHeaderBtn = !!document.getElementById('import-zip-btn');
            return { chatsVis, callsVis, hasHeaderBtn };
        })()
        """,
        15.0,
    )
    assert entry_state["hasHeaderBtn"] is False
    assert entry_state["chatsVis"] != "none"
    if entry_state["callsVis"] != "n/a":
        assert entry_state["callsVis"] == "none"

    # Settings entry closes Settings, focuses #ez-dropzone, traps Tab, closes on Escape
    a11y_state = browser.evaluate(
        """
        (() => {
            const settingsBtn = document.getElementById('settings-btn');
            settingsBtn.click();
            const openBtn = document.getElementById('settings-import-zip-btn');
            openBtn.click();
            const modal = document.getElementById('export-zip-modal');
            const focusedId = document.activeElement ? document.activeElement.id : '';
            const settingsDisplay = document.getElementById('settings-modal')?.style.display;
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Shift', shiftKey: true, bubbles: true }));
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true }));
            const trappedInside = modal.contains(document.activeElement);
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
            return {
                focusedId,
                settingsDisplay,
                trappedInside,
                closedDisplay: modal.style.display,
            };
        })()
        """,
        10.0,
    )
    assert a11y_state["focusedId"] == "ez-dropzone"
    assert a11y_state["settingsDisplay"] in ("none", "", None)
    assert a11y_state["trappedInside"] is True
    assert a11y_state["closedDisplay"] == "none"

    # Open modal via a live chat's menu and verify targeted banner appears
    open_group_chat_in_browser(browser, 15.0)
    banner_state = browser.evaluate(
        """
        (() => {
            document.getElementById('chat-menu-btn').click();
            const btn = document.getElementById('chat-import-zip-btn');
            const btnDisplay = btn ? btn.style.display : 'missing';
            if (btn) btn.click();
            return {
                btnDisplay,
                bannerDisplay: document.getElementById('ez-target-banner').style.display,
                modalDisplay: document.getElementById('export-zip-modal').style.display,
            };
        })()
        """,
        10.0,
    )
    assert banner_state["btnDisplay"] == "flex"
    assert banner_state["bannerDisplay"] == "flex"
    assert banner_state["modalDisplay"] == "flex"

    # Upload real synthetic ZIP through raw-stream #ez-file-input
    _cdp_call(browser, "DOM.enable", {}, 10.0)
    doc = _cdp_call(browser, "DOM.getDocument", {"depth": 1}, 10.0)
    node = _cdp_call(
        browser,
        "DOM.querySelector",
        {"nodeId": doc["root"]["nodeId"], "selector": "#ez-file-input"},
        10.0,
    )
    assert node.get("nodeId", 0) > 0
    _cdp_call(
        browser,
        "DOM.setFileInputFiles",
        {"nodeId": node["nodeId"], "files": [str(zip_path)]},
        10.0,
    )

    step2 = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 100; i++) {
                const s2 = document.getElementById('ez-view-step2');
                if (s2 && s2.style.display === 'flex') {
                    const startDisabledBefore = document.getElementById('ez-start-btn').disabled;
                    const radios = Array.from(document.querySelectorAll('input[name="ez-merge-target"]'));
                    let keptStandaloneAfterReinspect = true;
                    if (radios.length > 1) {
                        radios[0].click();
                        const titleEl = document.getElementById('ez-chat-title');
                        titleEl.value = 'Legacy Friend Check';
                        titleEl.dispatchEvent(new Event('change'));
                        await new Promise(r => setTimeout(r, 400));
                        const checked = document.querySelector('input[name="ez-merge-target"]:checked');
                        keptStandaloneAfterReinspect = checked ? checked.value === '' : false;
                    }
                    document.querySelector('#ez-speaker-chips button').click();
                    const startDisabledAfter = document.getElementById('ez-start-btn').disabled;
                    return {
                        ok: true,
                        chips: document.querySelectorAll('#ez-speaker-chips button').length,
                        startDisabledBefore,
                        startDisabledAfter,
                        keptStandaloneAfterReinspect,
                    };
                }
                const err = document.getElementById('ez-step1-error');
                if (err && err.style.display !== 'none' && err.textContent) {
                    return { ok: false, err: err.textContent };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { ok: false, err: 'Timed out waiting for step 2' };
        })()
        """,
        20.0,
    )
    assert step2["ok"] is True, step2
    assert step2["chips"] == 2
    assert step2["startDisabledBefore"] is True
    assert step2["startDisabledAfter"] is False
    assert step2["keptStandaloneAfterReinspect"] is True

    done = browser.evaluate(
        """
        (async () => {
            document.getElementById('ez-start-btn').click();
            for (let i = 0; i < 150; i++) {
                const d = document.getElementById('ez-view-done');
                if (d && d.style.display === 'flex') {
                    return {
                        ok: true,
                        inserted: document.getElementById('ez-kpi-inserted').textContent,
                        note: document.getElementById('ez-done-note').textContent,
                    };
                }
                const e = document.getElementById('ez-view-error');
                if (e && e.style.display === 'flex') {
                    return { ok: false, err: document.getElementById('ez-error-detail').textContent };
                }
                await new Promise(r => setTimeout(r, 150));
            }
            return { ok: false, err: 'Timed out waiting for import completion' };
        })()
        """,
        30.0,
    )
    assert done["ok"] is True, done
    assert done["inserted"] == "2"
    browser.capture_screenshot(screenshot_dir / "export_zip_import_done.png", 5.0)

    # Open chat closes modal cleanly and shows messages
    opened = browser.evaluate(
        """
        (async () => {
            document.getElementById('ez-open-chat-btn').click();
            await new Promise(r => setTimeout(r, 600));
            return {
                modalDisplay: document.getElementById('export-zip-modal').style.display,
                rows: document.querySelectorAll('#message-scroll .msg-row').length,
            };
        })()
        """,
        10.0,
    )
    assert opened["modalDisplay"] == "none"
    assert opened["rows"] >= 2

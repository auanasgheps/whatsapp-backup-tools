"""UI tests for voice transcription controls, bubble captions, and global search trimming."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_voice_transcription_ui_controls(browser: CDPSession, screenshot_dir: Path) -> None:
    """Verify VT Settings inline validation/rollback, drawer stats, and toggle refresh."""
    open_group_chat_in_browser(browser, 15.0)

    res = browser.evaluate(
        """
        (async () => {
            // 1. Open Settings and test invalid STT URL rollback + inline error (no alert)
            document.getElementById('settings-btn').click();
            await new Promise(r => setTimeout(r, 80));
            const sttUrl = document.getElementById('vt-stt-url');
            if (!sttUrl) return { error: 'missing vt-stt-url' };
            const origVal = sttUrl.value;
            sttUrl.value = 'http://169.254.169.254/latest';
            sttUrl.dispatchEvent(new Event('change'));
            for (let i = 0; i < 30; i++) {
                const err = sttUrl.parentElement?.querySelector('.vt-inline-status.is-error');
                if (err) break;
                await new Promise(r => setTimeout(r, 50));
            }
            const errEl = sttUrl.parentElement?.querySelector('.vt-inline-status.is-error');
            const reverted = sttUrl.value === origVal;
            const errText = errEl ? errEl.textContent : '';

            // 2. Toggle vt_enabled on/off and close Settings
            const enOn = document.querySelector('#settings-modal .pref-btn[data-pref="vt_enabled"][data-value="1"]');
            if (enOn) enOn.click();
            await new Promise(r => setTimeout(r, 50));
            const enOff = document.querySelector('#settings-modal .pref-btn[data-pref="vt_enabled"][data-value="0"]');
            if (enOff) enOff.click();
            await new Promise(r => setTimeout(r, 50));
            document.getElementById('settings-close').click();

            // 3. Open per-chat Voice Transcription drawer and check summary & close
            const vtBtn = document.getElementById('chat-transcription-btn');
            if (!vtBtn) return { error: 'missing chat-transcription-btn' };
            vtBtn.click();
            for (let i = 0; i < 30; i++) {
                const dr = document.getElementById('chat-transcription-drawer');
                if (dr && dr.classList.contains('open')) break;
                await new Promise(r => setTimeout(r, 50));
            }
            const drawerOpen = document.getElementById('chat-transcription-drawer')?.classList.contains('open');
            const sumDone = document.getElementById('vt-sum-done')?.textContent;
            document.getElementById('chat-transcription-close')?.click();

            return {
                ok: true,
                reverted,
                hasErr: Boolean(errText),
                drawerOpen: Boolean(drawerOpen),
                sumDoneValid: sumDone !== undefined && sumDone !== '',
            };
        })()
        """,
        10.0,
    )
    assert isinstance(res, dict) and res.get("ok") is True, res
    assert res["reverted"] is True
    assert res["hasErr"] is True
    assert res["drawerOpen"] is True
    assert res["sumDoneValid"] is True


def test_voice_transcription_bubble_segmented_and_status(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Verify segmented Cleaned/Original header, state indicator, and single unified status bar."""
    opened = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                const item = [...document.querySelectorAll('.chat-item')].find(
                    el => el.querySelector('.chat-name')?.textContent.includes('Dr. Marcus Vance')
                );
                if (item) {
                    item.click();
                    for (let j = 0; j < 80; j++) {
                        await new Promise(r => setTimeout(r, 50));
                        const loading = document.getElementById('chat-loading');
                        if (loading && loading.style.display === 'none') {
                            await new Promise(r => setTimeout(r, 150));
                            return true;
                        }
                    }
                    return true;
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return false;
        })()
        """,
        15.0,
    )
    assert opened is True

    res = browser.evaluate(
        """
        (() => {
            const wrap = document.querySelector('#message-scroll .msg-media.audio.voice-player');
            if (!wrap || typeof wrap._vtRender !== 'function') {
                return { error: 'missing voice-player or _vtRender' };
            }
            const msg = wrap._vtMsg;
            const origVt = msg.transcription;
            const origBusy = msg._vtBusyStage;

            try {
                // 1. Raw-only state
                msg.transcription = {
                    status: 'done',
                    raw_text: 'Um hello Alice test transcript.',
                    cleaned_text: null,
                    timing_kind: 'word',
                    raw_words: [
                        { w: 'Um', s: 0.0, e: 0.2 },
                        { w: 'hello', s: 0.2, e: 0.5 },
                        { w: 'Alice', s: 0.5, e: 0.9 },
                        { w: 'test', s: 0.9, e: 1.2 },
                        { w: 'transcript.', s: 1.2, e: 1.8 },
                    ],
                    clean_words: [],
                };
                delete msg._vtBusyStage;
                wrap._vtRender(true);
                const rawBadge = wrap.querySelector('.vt-version-badge')?.textContent?.trim() || '';
                const rawHasIsRaw = wrap.querySelector('.vt-caption-text')?.classList.contains('is-raw') || false;

                // 2. Busy state while cleaning up (must show exactly 1 status bar and 0 action rows)
                msg._vtBusyStage = 'cleaning_up';
                wrap._vtRender();
                const statusCount = wrap.querySelectorAll('.vt-status-bar').length;
                const actionsDuringBusy = wrap.querySelectorAll('.vt-actions').length;
                const textDimmed = wrap.querySelector('.vt-caption-text')?.classList.contains('is-busy') || false;

                // 3. Cleaned + Original ready
                delete msg._vtBusyStage;
                msg.transcription = {
                    status: 'done',
                    raw_text: 'Um hello Alice test transcript.',
                    cleaned_text: 'Hello Alice, test transcript.',
                    timing_kind: 'word',
                    raw_words: [
                        { w: 'Um', s: 0.0, e: 0.2 },
                        { w: 'hello', s: 0.2, e: 0.5 },
                        { w: 'Alice', s: 0.5, e: 0.9 },
                        { w: 'test', s: 0.9, e: 1.2 },
                        { w: 'transcript.', s: 1.2, e: 1.8 },
                    ],
                    clean_words: [],
                };
                wrap._vtRender(true);
                const segBtns = Array.from(wrap.querySelectorAll('.vt-seg-btn'));
                const cleanedActive = segBtns[0]?.classList.contains('is-active')
                    && segBtns[0]?.getAttribute('aria-selected') === 'true';
                const segRect = wrap.querySelector('.vt-seg-control')?.getBoundingClientRect();
                const wrapRect = wrap.getBoundingClientRect();
                const segIsCompact = Boolean(segRect && wrapRect && segRect.width < wrapRect.width - 20);
                const cleanedBody = wrap.querySelector('.vt-caption-text')?.textContent?.trim() || '';
                const cleanedBorder = wrap.querySelector('.vt-caption-text')?.classList.contains('is-cleaned') || false;
                const actionLabels = Array.from(wrap.querySelectorAll('.vt-actions .vt-action-btn')).map(b => b.textContent.trim());

                // 4. Switch to Original via segmented pill click
                segBtns[1].click();
                const segBtnsAfter = Array.from(wrap.querySelectorAll('.vt-seg-btn'));
                const origActive = segBtnsAfter[1]?.classList.contains('is-active')
                    && segBtnsAfter[1]?.getAttribute('aria-selected') === 'true';
                const origBody = wrap.querySelector('.vt-caption-text')?.textContent?.trim() || '';

                // Switch back to Cleaned for screenshot inspection
                segBtnsAfter[0].click();
                wrap.scrollIntoView({ behavior: 'instant', block: 'center' });

                return {
                    ok: true,
                    rawBadge,
                    rawHasIsRaw,
                    statusCount,
                    actionsDuringBusy,
                    textDimmed,
                    segCount: segBtns.length,
                    cleanedActive,
                    segIsCompact,
                    cleanedBody,
                    cleanedBorder,
                    actionLabels,
                    origActive,
                    origBody,
                };
            } finally {
                // Keep cleaned state until screenshot is captured below; cleanup happens after
            }
        })()
        """,
        10.0,
    )
    assert isinstance(res, dict) and res.get("ok") is True, res
    assert res["rawBadge"] == "Original"
    assert res["rawHasIsRaw"] is True
    assert res["statusCount"] == 1
    assert res["actionsDuringBusy"] == 0
    assert res["textDimmed"] is True
    assert res["segCount"] == 2
    assert res["cleanedActive"] is True
    assert res["segIsCompact"] is True
    assert res["cleanedBody"] == "Hello Alice, test transcript."
    assert res["cleanedBorder"] is True
    assert "Original" not in res["actionLabels"] and "Cleaned" not in res["actionLabels"]
    assert "Copy" in res["actionLabels"] and "Delete" in res["actionLabels"]
    assert res["origActive"] is True
    assert res["origBody"] == "Um hello Alice test transcript."

    browser.capture_screenshot(screenshot_dir / "voice_transcription_bubble.png", 5.0)

    # Restore message state cleanly
    browser.evaluate(
        """
        (() => {
            const wrap = document.querySelector('#message-scroll .msg-media.audio.voice-player');
            if (wrap && wrap._vtMsg) {
                delete wrap._vtMsg._vtBusyStage;
                delete wrap._vtMsg.transcription;
                if (typeof wrap._vtRender === 'function') wrap._vtRender();
            }
        })()
        """,
        5.0,
    )


def test_global_search_trims_long_transcribed_message(tmp_path: Path) -> None:
    """Global search trims long multi-line voice transcriptions to one compact line around the match."""
    import sqlite3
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
        VALUES (1, '15550101', 's.whatsapp.net', '15550101@s.whatsapp.net');
        INSERT INTO chat (_id, jid_row_id, subject, sort_timestamp, hidden, archived)
        VALUES (10, 1, NULL, 1700000090000, 0, 0);
        INSERT INTO message (_id, chat_row_id, from_me, sender_jid_row_id, timestamp, text_data, message_type, key_id)
        VALUES (1, 10, 0, 1, 1700000010000, NULL, 2, 'VT_SEARCH_M1'),
               (2, 10, 0, 1, 1700000020000, 'Second result with needleTranscriptWord here', 0, 'VT_SEARCH_M2');
        INSERT INTO message_media (message_row_id, file_path, mime_type, media_name)
        VALUES (1, 'Media/WhatsApp Voice Notes/PTT-001.opus', 'audio/ogg; codecs=opus', 'PTT-001.opus');
    """)
    wa_conn.commit()
    wa_conn.close()

    arch_conn.execute(
        "INSERT INTO contacts (number, folder, display_name) VALUES ('15550101', 'Alice (15550101)', 'Alice')"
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

    long_transcript = (
        "First paragraph introducing a very long voice message with lots of introductory words "
        "to push the target term far past the initial viewport.\n\n"
        "- Bullet one with extra context and filler words\n"
        "- Bullet two mentioning needleTranscriptWord right in the middle of the message\n\n"
        "Closing paragraph with even more trailing text that should also be trimmed away."
    )
    viewer_db = sqlite3.connect(tmp_path / ".wa_viewer.db")
    viewer_db.execute(
        """
        INSERT INTO voice_transcriptions
            (msg_id, chat_id, chat_type, archive_path, raw_text, status, fts_indexed, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 'done', 0, 100, 100)
        """,
        (1, "15550101", "contact", "Media/WhatsApp Voice Notes/PTT-001.opus", long_transcript),
    )
    viewer_db.commit()
    viewer_db.close()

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
    profile_dir = tmp_path / "browser_profile_vt_search"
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
                searchInp.value = 'needleTranscriptWord';
                searchInp.dispatchEvent(new Event('input'));
                for (let i = 0; i < 60; i++) {
                    if (document.querySelectorAll('#search-results .search-result-item').length >= 2) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                const items = Array.from(document.querySelectorAll('#search-results .search-result-item'));
                if (items.length < 2) return { error: 'expected 2 search results, got ' + items.length };
                const firstTextEl = items[0].querySelector('.sr-text');
                const rect = firstTextEl.getBoundingClientRect();
                const hasBlockOrBr = Boolean(firstTextEl.querySelector('br, ul, ol, h1, h2, h3, blockquote, pre'));
                const markText = firstTextEl.querySelector('mark')?.textContent || '';
                return {
                    ok: true,
                    count: items.length,
                    height: rect.height,
                    hasBlockOrBr,
                    markText,
                    textLen: firstTextEl.textContent.length,
                    startsWithEllipsis: firstTextEl.textContent.startsWith('…'),
                    secondVisible: items[1].getBoundingClientRect().height > 0,
                };
            })()
            """,
            15.0,
        )
        assert isinstance(res, dict) and res.get("ok") is True, res
        assert res["count"] == 2
        assert res["hasBlockOrBr"] is False
        assert res["height"] <= 28
        assert res["markText"].lower() == "needletranscriptword"
        assert res["textLen"] <= 160
        assert res["startsWithEllipsis"] is True
        assert res["secondVisible"] is True
    finally:
        session.close()

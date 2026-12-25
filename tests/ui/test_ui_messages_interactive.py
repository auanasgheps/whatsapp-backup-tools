"""UI tests for view-once pills, polls, voice message players, and round video notes."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_view_once_messages_visual_rendering(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate visual rendering of view-once messages (opened pills and preserved badge)."""
    # 1. Open Sarah Jenkins (chat_id = "15550101")
    chat_name = open_chat_by_id(browser, "15550101", 15.0)
    assert len(chat_name) > 0

    # 2. Inspect view-once message elements in Sarah Jenkins
    vo_info = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const openedPills = [...document.querySelectorAll('#message-scroll .msg-view-once-pill')];
                const badges = [...document.querySelectorAll('#message-scroll .msg-view-once-badge')];
                if (openedPills.length >= 2 && badges.length >= 1) {
                    const pillsData = openedPills.map(p => {
                        const icon = p.querySelector('.vo-icon');
                        const label = p.querySelector('.vo-label');
                        const bubble = p.closest('.msg-bubble');
                        const hasMedia = bubble ? !!bubble.querySelector('.msg-media') : false;
                        const isOpenedBubble = bubble ? bubble.classList.contains('view-once-opened') : false;
                        return {
                            iconText: icon ? icon.textContent : '',
                            labelText: label ? label.textContent : '',
                            hasMedia: hasMedia,
                            isOpenedBubble: isOpenedBubble,
                        };
                    });

                    const badge = badges[0];
                    const bIcon = badge.querySelector('.vo-icon');
                    const bWrap = badge.closest('.msg-media');
                    const hasVideo = bWrap ? !!bWrap.querySelector('video') : false;
                    const bStyle = window.getComputedStyle(badge);

                    return {
                        found: true,
                        pills: pillsData,
                        badge: {
                            iconText: bIcon ? bIcon.textContent : '',
                            badgeText: badge.textContent.trim(),
                            hasVideo: hasVideo,
                            position: bStyle.position,
                            pointerEvents: bStyle.pointerEvents,
                        },
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { found: false };
        })()
        """,
        10.0,
    )
    assert isinstance(vo_info, dict)
    assert vo_info.get("found") is True

    # Validate opened pills (photo and voice message)
    pills = vo_info.get("pills", [])
    labels = [p["labelText"] for p in pills]
    assert "Photo · Opened" in labels
    assert "Voice message · Opened" in labels

    for p in pills:
        assert p["iconText"] == "①"
        assert p["hasMedia"] is False
        assert p["isOpenedBubble"] is True

    # Validate preserved view-once video badge
    badge = vo_info.get("badge", {})
    assert badge.get("iconText") == "①"
    assert "View Once" in badge.get("badgeText", "")
    assert badge.get("hasVideo") is True
    assert badge.get("position") == "absolute"
    assert badge.get("pointerEvents") == "none"

    browser.capture_screenshot(screenshot_dir / "view_once_messages_sarah.png", 5.0)


def test_poll_messages_visual_rendering(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate visual rendering of poll bubbles and progressive disclosure vote popups."""
    # 1. Open Alpine Hikers (chat_id = "1")
    chat_name = open_chat_by_id(browser, "1", 15.0)
    assert len(chat_name) > 0

    # 2. Inspect multi-choice poll bubble
    poll_info = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const poll = document.querySelector('#message-scroll .msg-poll');
                if (poll) {
                    const question = poll.querySelector('.msg-poll-question')?.textContent || '';
                    const badge = poll.querySelector('.msg-poll-badge')?.textContent || '';
                    const options = [...poll.querySelectorAll('.msg-poll-option')].map(opt => {
                        const title = opt.querySelector('.msg-poll-option-title span:last-child')?.textContent || '';
                        const count = opt.querySelector('.msg-poll-option-count')?.textContent || '0';
                        const check = opt.querySelector('.msg-poll-check');
                        const isUserSelected = opt.classList.contains('user-selected');
                        return {
                            title: title,
                            count: parseInt(count, 10),
                            hasCheck: !!check,
                            isUserSelected: isUserSelected,
                        };
                    });
                    const viewVotesBtn = poll.querySelector('.msg-poll-view-votes-btn');
                    return {
                        ready: true,
                        question: question,
                        badge: badge,
                        options: options,
                        hasViewVotesBtn: !!viewVotesBtn,
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { ready: false };
        })()
        """,
        10.0,
    )
    assert isinstance(poll_info, dict)
    assert poll_info.get("ready") is True
    assert "Trail choice" in poll_info.get("question", "")
    assert poll_info.get("badge") == "Multiple choice"
    assert poll_info.get("hasViewVotesBtn") is True

    options = poll_info.get("options", [])
    assert len(options) == 3
    # Option 1: Passo del Vento (3 votes, selected by You)
    assert "Passo del Vento" in options[0]["title"]
    assert options[0]["count"] == 3
    assert options[0]["isUserSelected"] is True
    assert options[0]["hasCheck"] is True
    # Option 2: Valle dei Larici (2 votes)
    assert "Valle dei Larici" in options[1]["title"]
    assert options[1]["count"] == 2
    # Option 3: Monte Cristallo (1 vote, selected by You)
    assert "Monte Cristallo" in options[2]["title"]
    assert options[2]["count"] == 1
    assert options[2]["isUserSelected"] is True
    assert options[2]["hasCheck"] is True

    browser.capture_screenshot(screenshot_dir / "poll_message_alpine.png", 5.0)

    # 3. Test Progressive Disclosure modal / popup
    popup_info = browser.evaluate(
        """
        (async () => {
            const btn = document.querySelector('#message-scroll .msg-poll .msg-poll-view-votes-btn');
            if (!btn) return { open: false };
            btn.click();

            for (let i = 0; i < 50; i++) {
                const popup = document.getElementById('msg-details-popup');
                if (popup && popup.classList.contains('visible') && !popup.textContent.includes('Loading')) {
                    const title = popup.querySelector('.rx-details-total')?.textContent || '';
                    const optionHeaders = [...popup.querySelectorAll('.msg-poll-details-option-hdr')].map(
                        el => ({
                            text: el.textContent.trim(),
                            hasStar: !!el.querySelector('.msg-poll-winner-star'),
                        })
                    );
                    const voters = [...popup.querySelectorAll('.msg-details-row .msg-details-label')].map(
                        el => el.textContent.trim()
                    );
                    if (voters.length > 0) {
                        return {
                            open: true,
                            title: title,
                            optionHeaders: optionHeaders,
                            voters: voters,
                        };
                    }
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { open: false };
        })()
        """,
        10.0,
    )
    assert isinstance(popup_info, dict)
    assert popup_info.get("open") is True
    assert "4 voters" in popup_info.get("title", "")
    opt_headers = popup_info.get("optionHeaders", [])
    assert len(opt_headers) == 3
    # Sorted by highest votes: 3, 2, 1
    assert "Passo del Vento" in opt_headers[0]["text"]
    assert opt_headers[0]["hasStar"] is True
    assert "Valle dei Larici" in opt_headers[1]["text"]
    assert opt_headers[1]["hasStar"] is False
    assert "Monte Cristallo" in opt_headers[2]["text"]
    assert opt_headers[2]["hasStar"] is False

    voters = popup_info.get("voters", [])
    assert "Maya Lin" in voters
    assert "Lucas Silva" in voters
    assert "Sam O'Connor" in voters
    assert "You" in voters

    browser.capture_screenshot(screenshot_dir / "poll_votes_popup_alpine.png", 5.0)

    # Close popup
    browser.evaluate(
        """
        (() => {
            const popup = document.getElementById('msg-details-popup');
            if (popup) popup.classList.remove('visible');
        })()
        """,
        3.0,
    )

    # 4. Open Tech & Coffee (chat_id = "2") for single-choice poll
    tc_name = open_chat_by_id(browser, "2", 15.0)
    assert len(tc_name) > 0

    tc_poll = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 50; i++) {
                const poll = document.querySelector('#message-scroll .msg-poll');
                if (poll) {
                    const question = poll.querySelector('.msg-poll-question')?.textContent || '';
                    const badge = poll.querySelector('.msg-poll-badge')?.textContent || '';
                    const options = [...poll.querySelectorAll('.msg-poll-option')].map(opt => {
                        const title = opt.querySelector('.msg-poll-option-title span:last-child')?.textContent || '';
                        const count = opt.querySelector('.msg-poll-option-count')?.textContent || '0';
                        const isUserSelected = opt.classList.contains('user-selected');
                        return {
                            title: title,
                            count: parseInt(count, 10),
                            isUserSelected: isUserSelected,
                        };
                    });
                    return {
                        ready: true,
                        question: question,
                        badge: badge,
                        options: options,
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { ready: false };
        })()
        """,
        10.0,
    )
    assert isinstance(tc_poll, dict)
    assert tc_poll.get("ready") is True
    assert "Preferred brewing method" in tc_poll.get("question", "")
    assert tc_poll.get("badge") == "Single choice"

    tc_opts = tc_poll.get("options", [])
    assert len(tc_opts) == 3
    # V60 Pour-over (2 votes, selected by You)
    assert "V60 Pour-over" in tc_opts[0]["title"]
    assert tc_opts[0]["count"] == 2
    assert tc_opts[0]["isUserSelected"] is True

    # Check vote details popup for single-choice poll
    tc_popup = browser.evaluate(
        """
        (async () => {
            const btn = document.querySelector('#message-scroll .msg-poll .msg-poll-view-votes-btn');
            if (!btn) return { open: false };
            btn.click();

            for (let i = 0; i < 50; i++) {
                const popup = document.getElementById('msg-details-popup');
                if (popup && popup.classList.contains('visible') && !popup.textContent.includes('Loading')) {
                    const optionHeaders = [...popup.querySelectorAll('.msg-poll-details-option-hdr')].map(
                        el => ({
                            text: el.textContent.trim(),
                            hasStar: !!el.querySelector('.msg-poll-winner-star'),
                        })
                    );
                    const voters = [...popup.querySelectorAll('.msg-details-row .msg-details-label')].map(
                        el => el.textContent.trim()
                    );
                    if (voters.length > 0) {
                        return {
                            open: true,
                            optionHeaders: optionHeaders,
                            voters: voters,
                        };
                    }
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { open: false };
        })()
        """,
        10.0,
    )
    assert isinstance(tc_popup, dict)
    assert tc_popup.get("open") is True
    tc_opt_headers = tc_popup.get("optionHeaders", [])
    assert len(tc_opt_headers) == 3
    # Sorted by highest votes: 2, 1, 1
    assert "V60 Pour-over" in tc_opt_headers[0]["text"]
    assert tc_opt_headers[0]["hasStar"] is True
    assert tc_opt_headers[1]["hasStar"] is False
    assert tc_opt_headers[2]["hasStar"] is False

    tc_voters = tc_popup.get("voters", [])
    assert "Jordan Lee" in tc_voters
    assert "Chloe Bennett" in tc_voters
    assert "Alex Rivera" in tc_voters
    assert "You" in tc_voters

    browser.capture_screenshot(screenshot_dir / "poll_votes_popup_tech_coffee.png", 5.0)

    # Close popup
    browser.evaluate(
        """
        (() => {
            const popup = document.getElementById('msg-details-popup');
            if (popup) popup.classList.remove('visible');
        })()
        """,
        3.0,
    )


def test_chat_bubble_voice_message_audio_player(
    browser: CDPSession,
    screenshot_dir: Path,
) -> None:
    """Verify voice message audio player renders with non-zero width and controls in Chromium."""
    # 1. Open contact chat Dr. Marcus Vance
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

    # 2. Inspect custom voice/audio player element dimensions and controls in Chromium
    audio_info = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                const wrap = document.querySelector('#message-scroll .msg-media.audio.voice-player');
                if (wrap) {
                    const rect = wrap.getBoundingClientRect();
                    const playBtn = wrap.querySelector('.voice-play-btn');
                    const waveform = wrap.querySelector('.voice-waveform-container');
                    const bars = wrap.querySelectorAll('.voice-bar');
                    return {
                        found: true,
                        hasPlayBtn: Boolean(playBtn),
                        hasWaveform: Boolean(waveform),
                        barCount: bars.length,
                        wrapWidth: rect.width,
                        wrapHeight: rect.height,
                        wrapHasClass: wrap.classList.contains('audio'),
                    };
                }
                await new Promise(r => setTimeout(r, 100));
            }
            return { found: false };
        })()
        """,
        10.0,
    )
    assert isinstance(audio_info, dict)
    assert audio_info.get("found") is True
    assert audio_info.get("hasPlayBtn") is True
    assert audio_info.get("hasWaveform") is True
    assert audio_info.get("barCount") == 64
    assert audio_info.get("wrapHasClass") is True
    assert audio_info.get("wrapWidth", 0) >= 240
    assert audio_info.get("wrapHeight", 0) >= 30

    browser.capture_screenshot(screenshot_dir / "voice_message_audio_player.png", 5.0)


def test_round_video_note_player_and_exclusion_from_grouping(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Verify PTV video notes render as circular players with progress rings and are excluded from 2x2 grouping."""
    open_group_chat_in_browser(browser, 15.0)

    setup_mock = browser.evaluate(
        """
        (() => {
            window._testOriginalFetch = window.fetch;
            const baseTs = 1775000000000;
            const fakeMsgs = [
                {
                    msg_id: 9001,
                    timestamp_ms: baseTs,
                    from_me: 0,
                    sender: 'Alice Smith',
                    media_type: 'video',
                    raw_msg_type: 28,
                    is_video_note: 1,
                    media_duration: 14,
                    archive_path: 'Groups/Alpine Hikers/2026/PTT-20260511-WA0010_Elena Rostova.mp4',
                    text_body: '',
                },
                {
                    msg_id: 9002,
                    timestamp_ms: baseTs + 2000,
                    from_me: 0,
                    sender: 'Alice Smith',
                    media_type: 'video',
                    raw_msg_type: 28,
                    is_video_note: 1,
                    media_duration: 7,
                    archive_path: 'Groups/Alpine Hikers/2026/PTT-20260511-WA0010_Elena Rostova.mp4',
                    text_body: '',
                },
                {
                    msg_id: 9003,
                    timestamp_ms: baseTs + 4000,
                    from_me: 0,
                    sender: 'Alice Smith',
                    media_type: 'video',
                    raw_msg_type: 54,
                    is_video_note: 1,
                    media_duration: 25,
                    archive_path: 'Groups/Alpine Hikers/2026/PTT-20260511-WA0010_Elena Rostova.mp4',
                    text_body: '',
                },
                {
                    msg_id: 9004,
                    timestamp_ms: baseTs + 6000,
                    from_me: 0,
                    sender: 'Alice Smith',
                    media_type: 'video',
                    raw_msg_type: 28,
                    is_video_note: 1,
                    media_duration: 62,
                    archive_path: 'Groups/Alpine Hikers/2026/PTT-20260511-WA0010_Elena Rostova.mp4',
                    text_body: '',
                },
                {
                    msg_id: 9005,
                    timestamp_ms: baseTs + 8000,
                    from_me: 1,
                    sender: '',
                    media_type: 'video',
                    raw_msg_type: 54,
                    is_video_note: 1,
                    media_duration: 9,
                    media_size: 128000,
                    archive_path: null,
                    text_body: '',
                },
            ];
            window.fetch = async (url, options) => {
                const urlStr = String(url);
                if (urlStr.includes('/api/messages?') && !urlStr.includes('before=') && !urlStr.includes('after=')) {
                    return new Response(JSON.stringify(fakeMsgs), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return window._testOriginalFetch(url, options);
            };
            return true;
        })()
        """,
        5.0,
    )
    assert setup_mock is True

    try:
        res = browser.evaluate(
            """
            (async () => {
                const refreshBtn = document.getElementById('scroll-to-bottom');
                const firstChat = document.querySelector('#chat-list .chat-item');
                if (firstChat) firstChat.click();
                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.querySelectorAll('.msg-video-note').length === 4) break;
                }
                const notes = Array.from(document.querySelectorAll('.msg-video-note'));
                const missing = document.querySelector('.media-missing-card.is-video-note');
                const grids = document.querySelectorAll('.media-grid');
                const firstRect = notes[0] ? notes[0].getBoundingClientRect() : null;
                const borderRadius = notes[0] ? getComputedStyle(notes[0]).borderRadius : '';
                const firstEnlargeBtn = notes[0] ? notes[0].querySelectorAll('.video-note-action-btn')[1] : null;
                let enlargedWidth = 0;
                let enlargedSquare = false;
                let shrunkWidth = 0;
                if (firstEnlargeBtn) {
                    firstEnlargeBtn.click();
                    await new Promise(r => setTimeout(r, 260));
                    const enRect = notes[0].getBoundingClientRect();
                    enlargedWidth = enRect.width;
                    enlargedSquare = Math.abs(enRect.width - enRect.height) <= 2;
                    firstEnlargeBtn.click();
                    await new Promise(r => setTimeout(r, 260));
                    const shRect = notes[0].getBoundingClientRect();
                    shrunkWidth = shRect.width;
                }
                return {
                    noteCount: notes.length,
                    gridCount: grids.length,
                    durations: notes.map(n => n.querySelector('.video-note-duration')?.textContent?.trim()),
                    hasRing: notes.every(n => !!n.querySelector('.video-note-ring-progress')),
                    hasPlayBtn: notes.every(n => !!n.querySelector('.video-note-play-btn')),
                    hasActions: notes.every(n => n.querySelectorAll('.video-note-action-btn').length === 2),
                    isSquare: firstRect ? Math.abs(firstRect.width - firstRect.height) <= 2 : false,
                    borderRadius,
                    missingLabel: missing ? missing.querySelector('.media-missing-label')?.textContent?.trim() : '',
                    missingMeta: missing ? missing.querySelector('.media-missing-meta')?.textContent?.trim() : '',
                    firstWidth: firstRect ? firstRect.width : 0,
                    enlargedWidth,
                    enlargedSquare,
                    shrunkWidth,
                };
            })()
            """,
            10.0,
        )
        assert res["noteCount"] == 4
        assert res["gridCount"] == 0
        assert res["durations"] == ["0:14", "0:07", "0:25", "1:02"]
        assert res["hasRing"] is True
        assert res["hasPlayBtn"] is True
        assert res["hasActions"] is True
        assert res["isSquare"] is True
        assert res["borderRadius"] == "50%"
        assert res["missingLabel"] == "Video message"
        assert res["missingMeta"] == "125.0 KB · 0:09"
        assert res["enlargedWidth"] > res["firstWidth"]
        assert res["enlargedSquare"] is True
        assert abs(res["shrunkWidth"] - res["firstWidth"]) <= 2
        browser.capture_screenshot(screenshot_dir / "round_video_notes.png", 5.0)
    finally:
        browser.evaluate(
            """
            (() => {
                if (window._testOriginalFetch) {
                    window.fetch = window._testOriginalFetch;
                    delete window._testOriginalFetch;
                }
            })()
            """,
            5.0,
        )

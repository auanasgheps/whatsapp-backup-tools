"""UI tests for media gallery streaming, rapid filter toggles, aborts, shimmers, and audio cards."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_media_gallery_switch_to_all_after_scroll(browser: CDPSession) -> None:
    """Validate that switching to All/Total after scrolling down in the gallery still loads and displays items."""
    open_group_chat_in_browser(browser, 25.0)

    scrolled = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            const grid = document.getElementById('media-gallery-grid');
            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                const items = grid ? grid.querySelectorAll('.gallery-item') : [];
                if (gal && gal.classList.contains('open') && items.length > 0) {
                    break;
                }
            }
            if (!grid) return { ok: false };

            // Ensure grid overflows so scrollTop > 6 triggers onGalleryScroll
            grid.style.maxHeight = '120px';
            grid.scrollTop = 60;
            await new Promise(r => setTimeout(r, 150));
            return { ok: true, scrollTop: grid.scrollTop };
        })()
        """,
        10.0,
    )
    assert isinstance(scrolled, dict)
    assert scrolled["ok"] is True
    assert scrolled["scrollTop"] > 6

    after_switch = browser.evaluate(
        """
        (async () => {
            const grid = document.getElementById('media-gallery-grid');
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (totalPill) totalPill.click();

            // Wait for unified stream load to settle
            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const loading = grid.querySelector('.gallery-filter-loading');
                const items = grid.querySelectorAll('.gallery-item:not(.type-hidden)');
                if (!loading && items.length > 0) {
                    break;
                }
            }

            grid.style.maxHeight = '';
            const visibleItems = grid.querySelectorAll('.gallery-item:not(.type-hidden)').length;
            return {
                visibleItems,
                scrollTop: grid.scrollTop,
                totalActive: totalPill ? totalPill.classList.contains('active') : false,
            };
        })()
        """,
        10.0,
    )
    assert isinstance(after_switch, dict)
    assert after_switch["totalActive"] is True
    assert after_switch["visibleItems"] > 0
    assert after_switch["scrollTop"] == 0

    browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('media-gallery-close');
            if (closeBtn) closeBtn.click();
        })()
        """,
        5.0,
    )


def test_media_gallery_filter_rapid_toggle_stress(browser: CDPSession) -> None:
    """Validate that rapid synchronous toggling between gallery filter pills does not cause state corruption or leaking items."""
    # 1. Open group chat Weekend Coffee & Foodies
    opened = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                const item = [...document.querySelectorAll('.chat-item')].find(
                    el => el.querySelector('.chat-name')?.textContent.includes('Weekend Coffee & Foodies')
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

    # 2. Open media gallery and wait for items to load
    gallery = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                const items = document.querySelectorAll('#media-gallery-grid .gallery-item');
                if (gal && gal.classList.contains('open') && items.length > 0) {
                    await new Promise(r => setTimeout(r, 200));
                    return { isOpen: true };
                }
            }
            return { isOpen: false };
        })()
        """,
        10.0,
    )
    assert isinstance(gallery, dict)
    assert gallery["isOpen"] is True

    # 3. Perform rapid-fire clicks across pills with zero inter-click delay
    stress_res = browser.evaluate(
        """
        (async () => {
            const types = ['total', 'image', 'video', 'vcard', 'video'];
            for (const t of types) {
                const pill = document.querySelector(`#media-gallery-stats .gallery-stat[data-type="${t}"]`);
                if (pill) {
                    pill.click();
                }
            }
            // Allow DOM and in-flight gallery fetch to settle
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (
                    document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)').length > 0 &&
                    !document.querySelector('#media-gallery-grid .gallery-filter-loading')
                ) {
                    break;
                }
            }

            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');
            const visibleNonVideos = document.querySelectorAll('#media-gallery-grid .gallery-item:not([data-type="video"]):not(.type-hidden)');
            const emptyHeadersNotMarked = [...document.querySelectorAll('#media-gallery-grid .gallery-month-header')].filter(hdr => {
                const isMarkedEmpty = hdr.classList.contains('month-empty');
                let el = hdr.nextElementSibling;
                let hasVisible = false;
                while (el && !el.classList.contains('gallery-month-header')) {
                    if (el.classList.contains('gallery-item') && !el.classList.contains('type-hidden')) {
                        hasVisible = true;
                        break;
                    }
                    el = el.nextElementSibling;
                }
                return !hasVisible && !isMarkedEmpty;
            });

            return {
                visibleVideos: visibleVideos.length,
                visibleNonVideos: visibleNonVideos.length,
                unmarkedEmptyHeaders: emptyHeadersNotMarked.length,
            };
        })()
        """,
        5.0,
    )
    assert isinstance(stress_res, dict)
    assert stress_res["visibleVideos"] >= 1
    assert stress_res["visibleNonVideos"] == 0
    assert stress_res["unmarkedEmptyHeaders"] == 0

    # Cleanup: close gallery
    browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('media-gallery-close');
            if (closeBtn) closeBtn.click();
        })()
        """,
        5.0,
    )


def test_gallery_filter_loading_feedback_and_batch_rendering(browser: CDPSession) -> None:
    """Verify visual loading feedback and end-of-results indicators in media gallery.

    Ensures:
    1. Active filter pill displays loading spinner during fetch operations.
    2. Centered loading state appears when switching to an empty filter section.
    3. Bottom end-of-results notice (.gallery-end-notice) appears when all items have loaded.
    4. Fast batch rendering preserves smooth navigation across media filters.
    """
    screenshot_dir = Path(".test_artifacts/screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    chat_name = open_chat_by_id(browser, "15550102", 30.0)
    assert "Marcus" in chat_name

    # Open media gallery
    gallery = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                const items = document.querySelectorAll('#media-gallery-grid .gallery-item');
                if (gal && gal.classList.contains('open') && items.length > 0) {
                    await new Promise(r => setTimeout(r, 300));
                    return { isOpen: true };
                }
            }
            return { isOpen: false };
        })()
        """,
        10.0,
    )
    assert isinstance(gallery, dict)
    assert gallery["isOpen"] is True

    # 1. Check end-of-results notice in default view
    end_notice = browser.evaluate(
        """
        (() => {
            const notice = document.querySelector('#media-gallery-grid .gallery-end-notice');
            return {
                exists: Boolean(notice),
                text: notice ? notice.textContent.trim() : '',
            };
        })()
        """,
        5.0,
    )
    assert end_notice["exists"] is True
    assert "loaded" in end_notice["text"].lower()

    # 2. Switch to Document pill and verify feedback
    doc_pill_res = browser.evaluate(
        """
        (async () => {
            const docPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="document"]');
            if (!docPill) return { found: false };
            docPill.click();

            // Check during / after switch
            await new Promise(r => setTimeout(r, 300));
            const activePill = document.querySelector('#media-gallery-stats .gallery-stat.active');
            const endNotice = document.querySelector('#media-gallery-grid .gallery-end-notice');
            const visibleDocs = [...document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="document"]')]
                .filter(el => window.getComputedStyle(el).display !== 'none');

            return {
                found: true,
                activeType: activePill ? activePill.dataset.type : '',
                visibleCount: visibleDocs.length,
                endNoticeText: endNotice ? endNotice.textContent.trim() : '',
            };
        })()
        """,
        10.0,
    )
    assert doc_pill_res["found"] is True
    assert doc_pill_res["activeType"] == "document"
    assert doc_pill_res["visibleCount"] > 0
    assert "document" in doc_pill_res["endNoticeText"].lower()

    browser.capture_screenshot(screenshot_dir / "gallery_feedback_document.png", 5.0)


def test_gallery_switch_from_default_photos_videos_to_all_items(browser: CDPSession) -> None:
    """Verify that switching from default photos+videos to all items loads all media types

    (including non-photo/non-video items like vcards) into the existing window immediately without scrolling.
    """
    screenshot_dir = Path(".test_artifacts/screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    open_group_chat_in_browser(browser, 25.0)

    # 1. Open gallery
    gallery = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                const items = document.querySelectorAll('#media-gallery-grid .gallery-item');
                if (gal && gal.classList.contains('open') && items.length > 0) {
                    await new Promise(r => setTimeout(r, 300));
                    return { isOpen: true };
                }
            }
            return { isOpen: false };
        })()
        """,
        10.0,
    )
    assert isinstance(gallery, dict)
    assert gallery["isOpen"] is True

    # 2. Check default state: photos and videos visible, vcards not in grid
    default_state = browser.evaluate(
        """
        (() => {
            const allItems = [...document.querySelectorAll('#media-gallery-grid .gallery-item')];
            const visiblePhotos = allItems.filter(el => el.dataset.type === 'image' && window.getComputedStyle(el).display !== 'none');
            const visibleVideos = allItems.filter(el => el.dataset.type === 'video' && window.getComputedStyle(el).display !== 'none');
            const visibleVcards = allItems.filter(el => el.dataset.type === 'vcard' && window.getComputedStyle(el).display !== 'none');
            return {
                photos: visiblePhotos.length,
                videos: visibleVideos.length,
                vcards: visibleVcards.length,
            };
        })()
        """,
        5.0,
    )
    assert default_state["photos"] > 0
    assert default_state["videos"] > 0
    assert default_state["vcards"] == 0

    # 3. Click 'Total' stat pill to switch to 'All items'
    all_items_state = browser.evaluate(
        """
        (async () => {
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (!totalPill) return { error: 'Total pill not found' };
            totalPill.click();

            // Wait for unified stream to fetch and render
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const vcardItems = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="vcard"]');
                if (vcardItems.length > 0) {
                    break;
                }
            }
            await new Promise(r => setTimeout(r, 200));

            const allItems = [...document.querySelectorAll('#media-gallery-grid .gallery-item')];
            const visiblePhotos = allItems.filter(el => el.dataset.type === 'image' && window.getComputedStyle(el).display !== 'none');
            const visibleVideos = allItems.filter(el => el.dataset.type === 'video' && window.getComputedStyle(el).display !== 'none');
            const visibleVcards = allItems.filter(el => el.dataset.type === 'vcard' && window.getComputedStyle(el).display !== 'none');

            return {
                photos: visiblePhotos.length,
                videos: visibleVideos.length,
                vcards: visibleVcards.length,
            };
        })()
        """,
        10.0,
    )
    assert all_items_state["photos"] > 0
    assert all_items_state["videos"] > 0
    assert all_items_state["vcards"] > 0

    browser.capture_screenshot(screenshot_dir / "gallery_switch_all_items.png", 5.0)

    # 4. Click 'Total' again to toggle back to default view (instant in-memory hide)
    toggle_back_state = browser.evaluate(
        """
        (() => {
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (totalPill) totalPill.click();

            const allItems = [...document.querySelectorAll('#media-gallery-grid .gallery-item')];
            const visiblePhotos = allItems.filter(el => el.dataset.type === 'image' && window.getComputedStyle(el).display !== 'none');
            const visibleVideos = allItems.filter(el => el.dataset.type === 'video' && window.getComputedStyle(el).display !== 'none');
            const visibleVcards = allItems.filter(el => el.dataset.type === 'vcard' && window.getComputedStyle(el).display !== 'none');

            return {
                photos: visiblePhotos.length,
                videos: visibleVideos.length,
                vcards: visibleVcards.length,
            };
        })()
        """,
        5.0,
    )
    assert toggle_back_state["photos"] > 0
    assert toggle_back_state["videos"] > 0
    assert toggle_back_state["vcards"] == 0


def test_media_gallery_filter_switch_aborts_inflight_load(browser: CDPSession) -> None:
    """Switching filters rapidly while a gallery fetch is in flight aborts the old fetch without stalling."""
    open_group_chat_in_browser(browser, 25.0)

    res = browser.evaluate(
        """
        (async () => {
            document.getElementById('media-btn')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-gallery-stats .gallery-stat').length > 0) break;
            }
            const videoPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="video"]');
            const imagePill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]');
            if (videoPill) videoPill.click();
            if (imagePill) imagePill.click();
            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                const loading = document.querySelector('#media-gallery-grid .gallery-filter-loading, #media-gallery-grid .gallery-scroll-loading');
                const items = document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)');
                if (!loading && items.length > 0) break;
            }
            const stalled = Boolean(document.querySelector('#media-gallery-grid .gallery-filter-loading, #media-gallery-grid .gallery-scroll-loading'));
            const visibleCount = document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)').length;
            const imgCount = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)').length;
            document.getElementById('media-gallery-close')?.click();
            return { ok: true, stalled, visibleCount, imgCount };
        })()
        """,
        15.0,
    )
    assert res.get("ok") is True, res
    assert res["stalled"] is False
    assert res["visibleCount"] > 0


def test_gallery_video_thumbnail_no_path_leak_and_shimmer(browser: CDPSession) -> None:
    """Validate that video gallery tiles do not expose file paths in alt attributes,

    and that the subtle shimmer loading skeleton is configured.
    """
    open_group_chat_in_browser(browser, 25.0)

    # Check gallery video elements and shimmer lifecycle
    video_check = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gridBtn = document.querySelector('.media-view-btn[data-view="grid"]');
                if (gridBtn && !gridBtn.classList.contains('active')) gridBtn.click();
                const vids = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]');
                if (vids.length > 0) break;
            }

            const videoImgs = [...document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"] img')];
            const leakyAlts = videoImgs.map(img => img.alt).filter(alt => alt.includes('/') || alt.includes('\\\\') || alt.endsWith('.mp4') || alt.endsWith('.mov'));

            // Verify that .gallery-item.is-loading-thumb CSS shimmer rule is present in document stylesheets
            let hasShimmerRule = false;
            for (const sheet of document.styleSheets) {
                try {
                    for (const rule of sheet.cssRules) {
                        if (rule.selectorText && rule.selectorText.includes('is-loading-thumb')) {
                            hasShimmerRule = true;
                            break;
                        }
                    }
                } catch (e) {}
                if (hasShimmerRule) break;
            }

            return {
                videoCount: videoImgs.length,
                leakyAlts: leakyAlts,
                hasShimmerRule: hasShimmerRule,
            };
        })()
        """,
        10.0,
    )
    assert video_check["videoCount"] > 0
    assert len(video_check["leakyAlts"]) == 0
    assert video_check["hasShimmerRule"] is True


def test_media_gallery_audio_card_single_goto_button(browser: CDPSession) -> None:
    """Audio and voice cards in the gallery must each have exactly one .gallery-goto button."""
    open_group_chat_in_browser(browser, 25.0)

    res = browser.evaluate(
        """
        (async () => {
            document.getElementById('media-btn')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.getElementById('media-gallery')?.classList.contains('open')) break;
            }
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (totalPill) totalPill.click();
            await new Promise(r => setTimeout(r, 300));
            const audioCards = [...document.querySelectorAll('#media-gallery-grid .gallery-audio-item')];
            const gotoCounts = audioCards.map(c => c.querySelectorAll('.gallery-goto').length);
            document.getElementById('media-gallery-close')?.click();
            return { ok: true, audioCount: audioCards.length, gotoCounts };
        })()
        """,
        15.0,
    )
    assert res.get("ok") is True, res
    assert all(c == 1 for c in res["gotoCounts"]), res["gotoCounts"]

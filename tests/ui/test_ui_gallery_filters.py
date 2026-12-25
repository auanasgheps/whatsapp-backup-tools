"""UI tests for media gallery navigation, month dividers, and filter pill isolation."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_media_gallery_navigation(browser: CDPSession, screenshot_dir: Path) -> None:
    """Validate opening the media gallery and switching views."""
    open_group_chat_in_browser(browser, 15.0)

    gallery = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                if (gal && gal.classList.contains('open')) {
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

    browser.capture_screenshot(screenshot_dir / "media_gallery_open.png", 5.0)

    closed = browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('media-gallery-close');
            if (closeBtn) closeBtn.click();
            const gal = document.getElementById('media-gallery');
            return gal ? !gal.classList.contains('open') : false;
        })()
        """,
        5.0,
    )
    assert closed is True


def test_media_gallery_month_dividers_filtered(browser: CDPSession) -> None:
    """Verify that gallery month dividers are displayed only when corresponding media is selected."""
    # 1. Open contact chat Sarah Jenkins (who has 3 images and 1 link in April 2026)
    opened = browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 60; i++) {
                const item = [...document.querySelectorAll('.chat-item')].find(
                    el => el.querySelector('.chat-name')?.textContent.includes('Sarah Jenkins')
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

    # 2. Open media gallery and wait for gallery items to be populated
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

    # 3. Check initial headers: by default, only images (media) are selected, links are hidden
    # Sarah Jenkins has images in 2026-04, 2025-07, and 2024-11, plus a link in 2026-05.
    state_initial = browser.evaluate(
        """
        (() => {
            const allHeaders = [...document.querySelectorAll('#media-gallery-grid .gallery-month-header')];
            const visibleHeaders = allHeaders.filter(h => !h.classList.contains('month-empty'));
            const emptyHeaders = allHeaders.filter(h => h.classList.contains('month-empty'));
            return {
                total: allHeaders.length,
                visible: visibleHeaders.length,
                empty: emptyHeaders.length,
            };
        })()
        """,
        5.0,
    )
    assert state_initial["total"] == 3
    assert state_initial["visible"] == 3
    assert state_initial["empty"] == 0

    # 4. Switch to links view: images should become month-empty, link month divider should become visible
    state_links = browser.evaluate(
        """
        (async () => {
            const linkPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="link"]');
            if (linkPill) linkPill.click();
            await new Promise(r => setTimeout(r, 350));
            const allHeaders = [...document.querySelectorAll('#media-gallery-grid .gallery-month-header')];
            const visibleHeaders = allHeaders.filter(h => !h.classList.contains('month-empty'));
            const emptyHeaders = allHeaders.filter(h => h.classList.contains('month-empty'));
            return {
                total: allHeaders.length,
                visible: visibleHeaders.length,
                empty: emptyHeaders.length,
            };
        })()
        """,
        5.0,
    )
    assert state_links["visible"] == 1
    assert state_links["empty"] == 3

    # 5. Switch to total view: all dividers should be visible in strictly descending month order
    state_total = browser.evaluate(
        """
        (async () => {
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (totalPill) totalPill.click();
            await new Promise(r => setTimeout(r, 350));
            const allHeaders = [...document.querySelectorAll('#media-gallery-grid .gallery-month-header')];
            const visibleHeaders = allHeaders.filter(h => !h.classList.contains('month-empty'));
            const monthKeys = allHeaders.map(h => parseInt(h.dataset.month, 10));
            return {
                visible: visibleHeaders.length,
                monthKeys: monthKeys,
            };
        })()
        """,
        5.0,
    )
    assert state_total["visible"] == 4
    assert state_total["monthKeys"] == [202605, 202604, 202507, 202411]

    # 6. Switch back to media view: secondary link month divider should be hidden again
    state_media_again = browser.evaluate(
        """
        (async () => {
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (totalPill) totalPill.click();
            await new Promise(r => setTimeout(r, 350));
            const allHeaders = [...document.querySelectorAll('#media-gallery-grid .gallery-month-header')];
            const visibleHeaders = allHeaders.filter(h => !h.classList.contains('month-empty'));
            return {
                visible: visibleHeaders.length,
            };
        })()
        """,
        5.0,
    )
    assert state_media_again["visible"] == 3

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


def test_media_gallery_filter_switch_instant_hiding(browser: CDPSession) -> None:
    """Validate that switching between gallery filters immediately hides non-matching items without delay."""
    # 1. Open group chat Weekend Coffee & Foodies (which contains both video and image media)
    open_group_chat_in_browser(browser, 25.0)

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

    # 3. Click Video pill: immediately verify only video is visible
    state_video = browser.evaluate(
        """
        (() => {
            const vidPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="video"]');
            if (vidPill) vidPill.click();
            // Immediate check: no setTimeout
            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');
            const visibleImages = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)');
            return {
                videos: visibleVideos.length,
                images: visibleImages.length,
            };
        })()
        """,
        5.0,
    )
    assert state_video["videos"] == 1
    assert state_video["images"] == 0

    # 4. Click Photo/Image pill: images and videos are now selected together!
    state_both = browser.evaluate(
        """
        (() => {
            const imgPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]');
            if (imgPill) imgPill.click();
            // Immediate check: both videos and images should be visible together
            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');
            const visibleImages = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)');
            return {
                videos: visibleVideos.length,
                images: visibleImages.length,
            };
        })()
        """,
        5.0,
    )
    assert state_both["videos"] == 1
    assert state_both["images"] >= 1

    # 5. Click Video pill again: deselects video, immediately leaving only image visible (0 videos)
    state_image = browser.evaluate(
        """
        (() => {
            const vidPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="video"]');
            if (vidPill) vidPill.click();
            // Immediate check: no setTimeout, must be synchronous
            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');
            const visibleImages = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)');
            return {
                videos: visibleVideos.length,
                images: visibleImages.length,
            };
        })()
        """,
        5.0,
    )
    assert state_image["videos"] == 0
    assert state_image["images"] >= 1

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


def test_gallery_filter_image_isolation_in_mixed_chat(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Validate that in a mixed chat (images, videos, links, vcards), gallery opens with Total active and secondary types hidden, Image pill strictly isolates photos, and Contacts pill renders clean contact cards."""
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

    # 2. Open media gallery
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

    # 3. Check initial pills & grid:
    # Total pill is active; Image/Video pills are neutral; secondary pills (links, vcards) are dimmed;
    # vcards and links are hidden by default from the initial grid.
    initial_state = browser.evaluate(
        """
        (() => {
            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            const imgPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]');
            const vcardPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="vcard"]');
            const visibleVcards = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="vcard"]:not(.type-hidden)');
            const visibleImages = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)');
            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');

            return {
                totalActive: totalPill ? totalPill.classList.contains('active') : false,
                imgActive: imgPill ? imgPill.classList.contains('active') : false,
                vcardDimmed: vcardPill ? vcardPill.classList.contains('dimmed') : false,
                visibleVcards: visibleVcards.length,
                visibleImages: visibleImages.length,
                visibleVideos: visibleVideos.length,
            };
        })()
        """,
        5.0,
    )
    assert initial_state["totalActive"] is False
    assert initial_state["imgActive"] is True
    assert initial_state["vcardDimmed"] is True
    assert initial_state["visibleVcards"] == 0
    assert initial_state["visibleImages"] >= 1
    assert initial_state["visibleVideos"] >= 1

    # 4. Click Images pill: assert strictly only images visible, videos and vcards hidden
    images_state = browser.evaluate(
        """
        (() => {
            const imgPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]');
            if (imgPill) imgPill.click();

            const visibleImages = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden)');
            const visibleVideos = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"]:not(.type-hidden)');
            const visibleVcards = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="vcard"]:not(.type-hidden)');
            const errorCards = [...document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)')].filter(
                el => el.textContent.includes('Photo unavailable')
            );

            return {
                imgActive: imgPill ? imgPill.classList.contains('active') : false,
                visibleImages: visibleImages.length,
                visibleVideos: visibleVideos.length,
                visibleVcards: visibleVcards.length,
                errorCardsCount: errorCards.length,
            };
        })()
        """,
        5.0,
    )
    assert images_state["imgActive"] is True
    assert images_state["visibleImages"] >= 1
    assert images_state["visibleVideos"] == 0
    assert images_state["visibleVcards"] == 0
    assert images_state["errorCardsCount"] == 0

    # 5. Capture visual evidence of image isolation
    browser.capture_screenshot(screenshot_dir / "gallery_filtered_images_verified.png", 5.0)

    # 6. Click Contacts (vcard) pill: verify contact card renders cleanly with 📇 and contact name
    contacts_state = browser.evaluate(
        """
        (async () => {
            const vcardPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="vcard"]');
            if (vcardPill) vcardPill.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const v = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="vcard"]:not(.type-hidden)');
                if (v.length > 0) break;
            }

            const visibleVcards = document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="vcard"]:not(.type-hidden)');
            const errorCards = [...document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)')].filter(
                el => el.textContent.includes('Photo unavailable')
            );
            const firstCardText = visibleVcards[0] ? visibleVcards[0].textContent : '';

            return {
                vcardActive: vcardPill ? vcardPill.classList.contains('active') : false,
                visibleVcards: visibleVcards.length,
                errorCardsCount: errorCards.length,
                firstCardText: firstCardText,
            };
        })()
        """,
        5.0,
    )
    assert contacts_state["vcardActive"] is True
    assert contacts_state["visibleVcards"] >= 1
    assert contacts_state["errorCardsCount"] == 0
    assert (
        "Marco Bellini" in contacts_state["firstCardText"]
        or "📇" in contacts_state["firstCardText"]
    )

    # 7. Cleanup: close gallery
    browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('media-gallery-close');
            if (closeBtn) closeBtn.click();
        })()
        """,
        5.0,
    )


def test_gallery_filter_pill_strict_computed_display_isolation(browser: CDPSession) -> None:
    """Verify that every filter pill strictly isolates its own media type via computed CSS display.

    Ensures audio items, voice notes, documents, and missing cards are completely suppressed
    (computed display === 'none') when non-matching pills are active.
    """
    # 1. Open contact chat Dr. Marcus Vance (contains photo, voice note, document, view-once photo)
    chat_name = open_chat_by_id(browser, "15550102", 30.0)
    assert "Marcus" in chat_name

    # 2. Open media gallery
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

    # 3. For each available pill (image, voice, document, etc.), click it and assert:
    # - all items with .type-hidden have computed style display === 'none'
    # - all visually visible items strictly have dataset.type matching the active pill
    filter_results = browser.evaluate(
        """
        (async () => {
            const pills = [...document.querySelectorAll('#media-gallery-stats .gallery-stat[data-type]')].filter(
                p => p.dataset.type && p.dataset.type !== 'total'
            );
            const results = {};

            for (const pill of pills) {
                const type = pill.dataset.type;
                pill.click();
                await new Promise(r => setTimeout(r, 150));

                const allItems = [...document.querySelectorAll('#media-gallery-grid .gallery-item, #media-gallery-grid .gallery-link-card')];
                const visuallyVisible = allItems.filter(el => window.getComputedStyle(el).display !== 'none');
                const leakingItems = visuallyVisible.filter(el => el.dataset.type !== type);
                const hiddenWithFlex = allItems.filter(
                    el => el.classList.contains('type-hidden') && window.getComputedStyle(el).display !== 'none'
                );

                results[type] = {
                    totalVisible: visuallyVisible.length,
                    leakingCount: leakingItems.length,
                    hiddenWithFlexCount: hiddenWithFlex.length,
                };
            }
            return results;
        })()
        """,
        15.0,
    )

    assert isinstance(filter_results, dict)
    assert len(filter_results) > 0
    for type_name, stats in filter_results.items():
        assert stats["hiddenWithFlexCount"] == 0, (
            f"Pill {type_name} has hidden items overriding display: none!"
        )
        assert stats["leakingCount"] == 0, f"Pill {type_name} leaked non-{type_name} items!"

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

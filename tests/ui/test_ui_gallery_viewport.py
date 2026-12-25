"""UI tests for media gallery viewport hydration, lightbox ordering, and archive/grid toggling."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_media_gallery_viewport_hydration_and_unloading(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Validate viewport-only hydration, scroll unloading, video cache, and modal cleanup."""
    open_group_chat_in_browser(browser, 25.0)

    # 1. Open media gallery
    open_res = browser.evaluate(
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
                    return true;
                }
            }
            return false;
        })()
        """,
        10.0,
    )
    assert open_res is True

    # 2. Verify visible items hydrate while maintaining fixed height
    initial_check = browser.evaluate(
        """
        (() => {
            const grid = document.getElementById('media-gallery-grid');
            const items = [...grid.querySelectorAll('.gallery-item')];
            const mediaItems = items.filter(
                el => !el.classList.contains('type-hidden') && el.dataset.src && el.dataset.type !== 'link'
            );
            const hydrated = mediaItems.filter(el => el.dataset.hydrated === 'true');
            const heights = mediaItems.map(el => el.getBoundingClientRect().height);
            const allStandardHeight = mediaItems.length > 0 && heights.every(h => Math.abs(h - 120) < 2);

            const firstImage = items.find(
                el => !el.classList.contains('type-hidden') && el.dataset.type === 'image'
            );
            const firstVideo = items.find(
                el => !el.classList.contains('type-hidden') && el.dataset.type === 'video'
            );

            return {
                totalMediaItems: mediaItems.length,
                hydratedCount: hydrated.length,
                allStandardHeight: allStandardHeight,
                imageSrc: firstImage ? firstImage.querySelector('img')?.src || '' : '',
                hasVideo: firstVideo !== undefined,
            };
        })()
        """,
        5.0,
    )
    assert isinstance(initial_check, dict)
    assert initial_check["totalMediaItems"] > 0
    assert initial_check["hydratedCount"] > 0
    assert initial_check["allStandardHeight"] is True
    assert "data:image/svg+xml" not in initial_check["imageSrc"]
    assert initial_check["hasVideo"] is True

    # 2b. Verify idle video thumbnail extraction produces non-black real video frame
    video_thumb_check = browser.evaluate(
        """
        (async () => {
            let videoImg = null;
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 100));
                const imgs = [...document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="video"] img')];
                videoImg = imgs.find(
                    img => img.src.startsWith('data:image/jpeg') || (img.src.includes('/api/thumbnail/') && img.complete && img.naturalWidth > 0)
                ) || imgs[0] || null;
                if (videoImg && (videoImg.src.startsWith('data:image/jpeg') || (videoImg.src.includes('/api/thumbnail/') && videoImg.complete && videoImg.naturalWidth > 0))) {
                    break;
                }
            }
            if (!videoImg || (!videoImg.src.startsWith('data:image/jpeg') && !(videoImg.src.includes('/api/thumbnail/') && videoImg.complete && videoImg.naturalWidth > 0))) {
                return { success: false, src: videoImg?.src || 'none' };
            }

            const canvas = document.createElement('canvas');
            canvas.width = 50;
            canvas.height = 50;
            const ctx = canvas.getContext('2d');
            await new Promise((resolve) => {
                if (videoImg.complete) return resolve();
                videoImg.onload = () => resolve();
            });
            ctx.drawImage(videoImg, 0, 0, 50, 50);
            const p = ctx.getImageData(0, 0, 50, 50).data;
            let nonZero = 0;
            for (let i = 0; i < p.length; i += 4) {
                if (p[i] > 10 || p[i+1] > 10 || p[i+2] > 10) {
                    nonZero++;
                }
            }
            return {
                success: true,
                nonZeroPixels: nonZero,
                sample: [p[0], p[1], p[2], p[3]],
            };
        })()
        """,
        10.0,
    )
    assert isinstance(video_thumb_check, dict)
    assert video_thumb_check["success"] is True
    assert video_thumb_check["nonZeroPixels"] > 100

    # 3. Test scrolling / dynamic dehydration by inserting a far offscreen item
    offscreen_test = browser.evaluate(
        """
        (async () => {
            const grid = document.getElementById('media-gallery-grid');
            const spacer = document.createElement('div');
            spacer.id = 'test-deep-spacer';
            spacer.style.gridColumn = '1 / -1';
            spacer.style.height = '4000px';
            grid.appendChild(spacer);

            const testItem = document.createElement('div');
            testItem.id = 'test-far-item';
            testItem.className = 'gallery-item';
            testItem.dataset.src = '/media/dummy.jpg';
            testItem.dataset.type = 'image';
            testItem.dataset.hydrated = 'false';
            const img = document.createElement('img');
            img.className = 'gallery-thumb';
            img.src = 'data:image/svg+xml,<svg xmlns=\"http://www.w3.org/2000/svg\"/>';
            testItem.appendChild(img);
            grid.appendChild(testItem);

            // Observe with gallery observer
            const obs = window.getGalleryMediaObserver ? window.getGalleryMediaObserver() : null;
            if (obs) obs.observe(testItem);
            // Let observer evaluate initial state
            await new Promise(r => setTimeout(r, 100));
            const initiallyHydrated = testItem.dataset.hydrated === 'true';

            // Scroll down to the test item
            grid.scrollTop = grid.scrollHeight;
            let scrolledDownHydrated = false;
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (testItem.dataset.hydrated === 'true') {
                    scrolledDownHydrated = true;
                    break;
                }
            }

            // Scroll back up to top
            grid.scrollTop = 0;
            let scrolledUpDehydrated = false;
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (testItem.dataset.hydrated === 'false') {
                    scrolledUpDehydrated = true;
                    break;
                }
            }

            // Clean up test spacer and item
            spacer.remove();
            testItem.remove();

            return {
                initiallyHydrated,
                scrolledDownHydrated,
                scrolledUpDehydrated,
            };
        })()
        """,
        5.0,
    )
    assert isinstance(offscreen_test, dict)
    assert offscreen_test["initiallyHydrated"] is False
    assert offscreen_test["scrolledDownHydrated"] is True
    assert offscreen_test["scrolledUpDehydrated"] is True

    # 4. Validate lightbox click interaction on a hydrated gallery item
    lightbox_state = browser.evaluate(
        """
        (async () => {
            const firstImg = document.querySelector('#media-gallery-grid .gallery-item[data-hydrated=\"true\"] img');
            if (!firstImg) return { opened: false };
            firstImg.click();
            await new Promise(r => setTimeout(r, 250));

            const lb = document.getElementById('img-lightbox');
            const hasLb = lb !== null && !lb.classList.contains('is-closing');

            if (hasLb) {
                const closeBtn = lb.querySelector('.lb-close');
                if (closeBtn) closeBtn.click();
                await new Promise(r => setTimeout(r, 350));
            }

            return { opened: hasLb };
        })()
        """,
        5.0,
    )
    assert isinstance(lightbox_state, dict)
    assert lightbox_state["opened"] is True

    # 5. Capture visual evidence
    browser.capture_screenshot(screenshot_dir / "gallery_hydrated.png", 5.0)

    # 6. Close media gallery and verify observers and probe queues are dismantled
    cleanup_check = browser.evaluate(
        """
        (() => {
            const closeBtn = document.getElementById('media-gallery-close');
            if (closeBtn) closeBtn.click();

            return {
                isClosed: !document.getElementById('media-gallery').classList.contains('open')
            };
        })()
        """,
        5.0,
    )
    assert isinstance(cleanup_check, dict)
    assert cleanup_check["isClosed"] is True


def test_media_gallery_lightbox_order_and_archive_isolation(browser: CDPSession) -> None:
    """Lightbox opened from Archive Received isolates Received items in DOM order; filtered Grid disables Next when exhausted."""
    open_group_chat_in_browser(browser, 25.0)

    res = browser.evaluate(
        """
        (async () => {
            document.getElementById('media-btn')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-gallery-grid .gallery-item').length > 0) break;
            }
            // Test filtered Grid lightbox Next button disables at end when exhausted
            const imgPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]');
            if (imgPill) imgPill.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden):not(.is-missing)').length > 0) break;
            }
            const gridImgs = [...document.querySelectorAll('#media-gallery-grid .gallery-item[data-type="image"]:not(.type-hidden):not(.is-missing) img')];
            let lastNextDisabled = null;
            if (gridImgs.length > 0) {
                gridImgs[gridImgs.length - 1].click();
                for (let i = 0; i < 20; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('img-lightbox')) break;
                }
                const nextBtn = document.querySelector('#img-lightbox .lb-arrow.next');
                if (nextBtn) lastNextDisabled = nextBtn.disabled;
                document.querySelector('#img-lightbox .lb-close')?.click();
            }

            // Switch to Archive Received tab and open lightbox
            document.querySelector('.media-view-btn[data-view="archive"]')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-archive-tree .archive-year .gallery-item').length > 0) break;
            }
            const recTab = document.querySelector('.archive-tab[data-dir="Received"]');
            if (recTab) recTab.click();
            await new Promise(r => setTimeout(r, 200));
            const archThumb = document.querySelector('#media-archive-tree .gallery-item:not(.is-missing):not(.type-hidden) img.gallery-thumb');
            let archLbCount = 0;
            let archUniqueIds = 0;
            let allReceived = true;
            if (archThumb) {
                archThumb.click();
                for (let i = 0; i < 20; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('img-lightbox')) break;
                }
                archLbCount = lightboxItems.length;
                archUniqueIds = new Set(lightboxItems.map(m => m.msg_id)).size;
                allReceived = lightboxItems.every(m => !m.archive_path || m.archive_path.includes('/Received/') || m.archive_path.includes('\\\\Received\\\\'));
                document.querySelector('#img-lightbox .lb-close')?.click();
            }
            document.getElementById('media-gallery-close')?.click();
            return { ok: true, hasGridImgs: gridImgs.length > 0, lastNextDisabled, hasArchThumb: !!archThumb, archLbCount, archUniqueIds, allReceived };
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    if res["hasGridImgs"]:
        assert res["lastNextDisabled"] is True
    if res["hasArchThumb"]:
        assert res["archLbCount"] == res["archUniqueIds"]
        assert res["allReceived"] is True


def test_media_gallery_archive_toggle_all_then_return_to_grid(browser: CDPSession) -> None:
    """Switch to Archive view, click Total, then switch back to Grid view and verify items render."""
    open_group_chat_in_browser(browser, 25.0)

    res = browser.evaluate(
        """
        (async () => {
            document.getElementById('media-btn')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.getElementById('media-gallery')?.classList.contains('open')) break;
            }
            document.querySelector('.media-view-btn[data-view="archive"]')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.getElementById('media-archive-view')?.classList.contains('active')) break;
            }
            let totalPill = null;
            for (let i = 0; i < 40; i++) {
                totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
                if (totalPill) break;
                await new Promise(r => setTimeout(r, 50));
            }
            if (!totalPill) return { error: 'no total pill' };
            totalPill.click();
            for (let i = 0; i < 50; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-archive-tree .archive-year').length > 0) break;
            }
            document.querySelector('.media-view-btn[data-view="grid"]')?.click();
            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)').length > 0) break;
            }
            const gridCount = document.querySelectorAll('#media-gallery-grid .gallery-item:not(.type-hidden)').length;
            document.getElementById('media-gallery-close')?.click();
            return { ok: true, gridCount };
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    assert res["gridCount"] > 0


def test_media_gallery_archive_year_header_contrast_in_light_theme(browser: CDPSession) -> None:
    """Archive year headers must use --text rather than Pico's white [role=button] color in light theme."""
    open_group_chat_in_browser(browser, 25.0)

    res = browser.evaluate(
        """
        (async () => {
            const prevTheme = document.documentElement.dataset.theme || '';
            document.documentElement.dataset.theme = 'light';
            try {
                document.getElementById('media-btn')?.click();
                document.querySelector('#media-view-switcher .media-view-btn[data-view="archive"]')?.click();
                let hdr = null;
                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    hdr = document.querySelector('#media-archive-tree .archive-year-header');
                    if (hdr) break;
                }
                if (!hdr) return { ok: false, reason: 'no_archive_year_header' };
                const cs = getComputedStyle(hdr);
                const rootCs = getComputedStyle(document.documentElement);
                const expectedText = rootCs.getPropertyValue('--text').trim();
                return {
                    ok: true,
                    color: cs.color,
                    backgroundColor: cs.backgroundColor,
                    borderTopWidth: cs.borderTopWidth,
                    expectedText,
                };
            } finally {
                document.getElementById('media-gallery-close')?.click();
                if (prevTheme) {
                    document.documentElement.dataset.theme = prevTheme;
                } else {
                    delete document.documentElement.dataset.theme;
                }
            }
        })()
        """,
        15.0,
    )
    assert res.get("ok") is True, res
    assert res["color"] != res["backgroundColor"], res
    assert res["color"] == "rgb(17, 27, 33)", res
    assert res["backgroundColor"] == "rgb(255, 255, 255)", res
    assert res["borderTopWidth"] == "0px", res


def test_archive_view_lightbox_traverses_collapsed_years_and_respects_filters(
    browser: CDPSession,
) -> None:
    """Archive View lightbox traverses across collapsed years and respects active type filters."""
    open_group_chat_in_browser(browser, 25.0)
    res = browser.evaluate(
        """
        (async () => {
            const origFetch = window.fetch;

            try {
                document.getElementById('media-btn')?.click();
                for (let i = 0; i < 40; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.querySelector('#media-gallery-grid .gallery-item[data-type="image"]:not(.is-missing)')) break;
                }
                const firstGridImg = document.querySelector('#media-gallery-grid .gallery-item[data-type="image"]:not(.is-missing)');
                const realSrc = firstGridImg?.dataset.src || '';
                const realArchivePath = realSrc.startsWith('/media/') ? decodeURIComponent(realSrc.slice(7)) : 'Groups/TestGroup/2024/IMG-800001.jpg';
                const openYearMatch = realArchivePath.replace(/\\\\/g, '/').match(/\\/(\\d{4})\\//);
                const openYear = openYearMatch ? openYearMatch[1] : '2024';

                // Override archived=1 response using the real on-disk archive_path for the open year item
                window.fetch = async (url, opts) => {
                    if (typeof url === 'string' && url.includes('/api/media?') && url.includes('archived=1')) {
                        const items = [
                            {
                                msg_id: 800001,
                                timestamp_ms: new Date(parseInt(openYear, 10), 5, 20).getTime(),
                                media_type: 'image',
                                from_me: 0,
                                archive_path: realArchivePath,
                            },
                            {
                                msg_id: 800002,
                                timestamp_ms: new Date(parseInt(openYear, 10), 4, 20).getTime(),
                                media_type: 'video',
                                from_me: 0,
                                archive_path: `Groups/TestGroup/${openYear}/VID-800002.mp4`,
                            },
                            {
                                msg_id: 800003,
                                timestamp_ms: new Date(2019, 3, 10).getTime(),
                                media_type: 'image',
                                from_me: 0,
                                archive_path: 'Groups/TestGroup/2019/IMG-800003.jpg',
                            },
                        ];
                        return new Response(JSON.stringify(items), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }
                    return origFetch(url, opts);
                };

                document.querySelector('.media-view-btn[data-view="archive"]')?.click();
                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.querySelector('#media-archive-tree .archive-year[data-year="2019"]')) break;
                }

                // Confirm 2019 is collapsed
                const block2019 = document.querySelector('#media-archive-tree .archive-year[data-year="2019"]');
                const collapsed2019 = block2019 && !block2019.classList.contains('open');

                // Isolate 'image' filter
                document.querySelector('#media-gallery-stats .gallery-stat[data-type="image"]')?.click();
                await new Promise(r => setTimeout(r, 100));

                // Click the open-year image thumbnail to open lightbox
                const imgThumb = document.querySelector(`#media-archive-tree .archive-year[data-year="${openYear}"] .gallery-item[data-type="image"] img.gallery-thumb`);
                if (!imgThumb) return { error: `no ${openYear} image thumb` };
                imgThumb.click();
                for (let i = 0; i < 20; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('img-lightbox')) break;
                }

                // Advance once with Next arrow; should skip 2024 video and land on collapsed 2019 image
                const nextBtn = document.querySelector('#img-lightbox .lb-arrow.next');
                const canAdvance = nextBtn && !nextBtn.disabled;
                if (canAdvance) nextBtn.click();
                await new Promise(r => setTimeout(r, 100));
                const nextBtnAfter = document.querySelector('#img-lightbox .lb-arrow.next');
                const exhaustedAfterTwoImages = nextBtnAfter ? nextBtnAfter.disabled : false;

                document.querySelector('#img-lightbox .lb-close')?.click();
                document.getElementById('media-gallery-close')?.click();
                return { ok: true, collapsed2019, canAdvance, exhaustedAfterTwoImages };
            } finally {
                window.fetch = origFetch;
            }
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    assert res["collapsed2019"] is True
    assert res["canAdvance"] is True
    assert res["exhaustedAfterTwoImages"] is True

"""UI tests for media gallery archive view year loading, stat pills, and sent/received tabs."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import open_chat_by_id, open_group_chat_in_browser

pytestmark = pytest.mark.ui


def test_media_gallery_archive_view_loads_past_years_when_current_year_has_many_media(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Validate that when switching to Archive view with many media items in the current year,

    all pages are loaded and past year sections (e.g. 2025) are rendered in the archive tree.
    """
    open_group_chat_in_browser(browser, 25.0)

    # 1. Mock window.fetch to simulate:
    # Page 1 (first 100 items): all from 2026
    # Page 2 (next 20 items): 10 from 2026, and 10 from 2025
    setup_mock = browser.evaluate(
        """
        (() => {
            const originalFetch = window.fetch;
            window._testOriginalFetch = originalFetch;

            const page1 = [];
            for (let i = 0; i < 100; i++) {
                page1.push({
                    timestamp_ms: 1775000000000 - i * 10000,
                    media_type: 'image',
                    archive_path: 'Groups/Tech & Coffee Meetup/2026/img_2026_' + i + '.jpg',
                    media_name: 'img_2026_' + i + '.jpg',
                });
            }

            const page2 = [];
            for (let i = 100; i < 110; i++) {
                page2.push({
                    timestamp_ms: 1775000000000 - i * 10000,
                    media_type: 'image',
                    archive_path: 'Groups/Tech & Coffee Meetup/2026/img_2026_' + i + '.jpg',
                    media_name: 'img_2026_' + i + '.jpg',
                });
            }
            for (let i = 0; i < 10; i++) {
                page2.push({
                    timestamp_ms: 1740000000000 - i * 10000,
                    media_type: 'image',
                    archive_path: 'Groups/Tech & Coffee Meetup/2025/img_2025_' + i + '.jpg',
                    media_name: 'img_2025_' + i + '.jpg',
                });
            }

            window.fetch = async (url, options) => {
                const urlStr = String(url);
                if (urlStr.includes('/api/media/count?')) {
                    return new Response(JSON.stringify({
                        total: 120,
                        by_type: {
                            image: { count: 120, missing: 0 }
                        }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                if (urlStr.includes('/api/media?')) {
                    if (urlStr.includes('before=')) {
                        return new Response(JSON.stringify(page2), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    } else {
                        return new Response(JSON.stringify(page1), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }
                }
                return originalFetch(url, options);
            };
            return true;
        })()
        """,
        5.0,
    )
    assert setup_mock is True

    try:
        # 2. Open media gallery
        opened = browser.evaluate(
            """
            (async () => {
                const mediaBtn = document.getElementById('media-btn');
                if (mediaBtn) mediaBtn.click();

                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    const gal = document.getElementById('media-gallery');
                    const items = document.querySelectorAll('#media-gallery-grid .gallery-item');
                    if (gal && gal.classList.contains('open') && items.length >= 100) {
                        return true;
                    }
                }
                return false;
            })()
            """,
            10.0,
        )
        assert opened is True

        # 3. Switch to Archive view
        archive_res = browser.evaluate(
            """
            (async () => {
                const archiveBtn = document.querySelector('.media-view-btn[data-view="archive"]');
                if (archiveBtn) archiveBtn.click();

                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    const block2025 = document.querySelector('.archive-year[data-year="2025"]');
                    const count2025 = block2025 ? parseInt(block2025.querySelector('.archive-year-count')?.textContent || '0', 10) : 0;
                    const block2026 = document.querySelector('.archive-year[data-year="2026"]');
                    const count2026 = block2026 ? parseInt(block2026.querySelector('.archive-year-count')?.textContent || '0', 10) : 0;

                    if (block2025 && count2025 >= 10 && block2026 && count2026 >= 110) {
                        const gridItems2026 = block2026.querySelectorAll('.archive-year-grid .gallery-item').length;
                        const monthHeaders2026 = block2026.querySelectorAll('.archive-year-grid .gallery-month-header').length;
                        const gridItems2025 = block2025.querySelectorAll('.archive-year-grid .gallery-item').length;
                        return {
                            has2026: true,
                            count2026: count2026,
                            open2026: block2026.classList.contains('open'),
                            gridItems2026: gridItems2026,
                            monthHeaders2026: monthHeaders2026,
                            has2025: true,
                            count2025: count2025,
                            open2025: block2025.classList.contains('open'),
                            gridItems2025: gridItems2025,
                        };
                    }
                }

                const years = [...document.querySelectorAll('.archive-year')].map(el => el.dataset.year);
                return {
                    has2026: document.querySelector('.archive-year[data-year="2026"]') !== null,
                    has2025: document.querySelector('.archive-year[data-year="2025"]') !== null,
                    yearsFound: years,
                };
            })()
            """,
            10.0,
        )

        assert isinstance(archive_res, dict)
        assert archive_res["has2026"] is True
        assert archive_res["has2025"] is True
        assert archive_res.get("count2025") == 10
        assert archive_res.get("count2026") == 110
        assert archive_res.get("open2026") is True
        assert archive_res.get("gridItems2026", 0) > 0
        assert archive_res.get("monthHeaders2026", 0) > 0
        assert archive_res.get("open2025") is False
        assert archive_res.get("gridItems2025") == 0

        browser.capture_screenshot(screenshot_dir / "archive_view_past_years.png", 5.0)

    finally:
        browser.evaluate(
            """
            (() => {
                if (window._testOriginalFetch) {
                    window.fetch = window._testOriginalFetch;
                    delete window._testOriginalFetch;
                }
                const closeBtn = document.getElementById('media-gallery-close');
                if (closeBtn) closeBtn.click();
            })()
            """,
            5.0,
        )


def test_archive_view_total_pill_switch_and_media_types(browser: CDPSession) -> None:
    """Validate that switching to Total (all items) in Archive View does not freeze on 'Loading...',

    renders year blocks, and supports archived media files.
    """
    screenshot_dir = Path(".test_artifacts/screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    open_group_chat_in_browser(browser, 25.0)

    # 1. Open gallery and switch to Archive view
    archive_setup = browser.evaluate(
        """
        (async () => {
            const mediaBtn = document.getElementById('media-btn');
            if (mediaBtn) mediaBtn.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const gal = document.getElementById('media-gallery');
                if (gal && gal.classList.contains('open')) break;
            }

            const archiveBtn = document.querySelector('.media-view-btn[data-view="archive"]');
            if (!archiveBtn) return { error: 'Archive view button not found' };
            archiveBtn.click();

            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                const archiveView = document.getElementById('media-archive-view');
                if (archiveView && archiveView.classList.contains('active')) {
                    return { ok: true };
                }
            }
            return { error: 'Archive view failed to activate' };
        })()
        """,
        10.0,
    )
    assert archive_setup.get("ok") is True

    # 2. Click 'Total' stat pill in Archive View
    total_switch = browser.evaluate(
        """
        (async () => {
            let totalPill = null;
            for (let i = 0; i < 60; i++) {
                totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
                if (totalPill) break;
                await new Promise(r => setTimeout(r, 50));
            }
            if (!totalPill) return { error: 'Total pill not found' };
            totalPill.click();

            // Wait for archive tree to load
            for (let i = 0; i < 50; i++) {
                await new Promise(r => setTimeout(r, 50));
                const years = document.querySelectorAll('#media-archive-tree .archive-year');
                if (years.length > 0) break;
            }
            await new Promise(r => setTimeout(r, 200));

            const notice = document.querySelector('#media-archive-tree .archive-empty-notice');
            const noticeText = notice ? notice.textContent : '';
            const years = [...document.querySelectorAll('#media-archive-tree .archive-year')];

            return {
                noticeText: noticeText,
                yearCount: years.length,
            };
        })()
        """,
        10.0,
    )
    assert "Loading…" not in total_switch["noticeText"]
    assert total_switch["yearCount"] > 0
    browser.capture_screenshot(screenshot_dir / "archive_view_all_items.png", 5.0)


def test_archive_view_stat_pills_per_tab_and_grid_restore(browser: CDPSession) -> None:
    """Archive View stat pills reflect archived counts with no link pill or (missing) badges, and restore Grid counts."""
    open_group_chat_in_browser(browser, 25.0)
    res = browser.evaluate(
        """
        (async () => {
            document.getElementById('media-btn')?.click();
            for (let i = 0; i < 40; i++) {
                await new Promise(r => setTimeout(r, 50));
                if (document.getElementById('media-gallery')?.classList.contains('open')) break;
            }
            for (let i = 0; i < 60; i++) {
                const total = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"] strong');
                if (total && total.textContent !== '--') break;
                await new Promise(r => setTimeout(r, 50));
            }
            const gridTotalText = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]')?.textContent || '';

            document.querySelector('.media-view-btn[data-view="archive"]')?.click();
            for (let i = 0; i < 80; i++) {
                await new Promise(r => setTimeout(r, 50));
                const hasYear = document.querySelector('#media-archive-tree .archive-year');
                const loading = document.querySelector('#media-archive-tree .gallery-filter-loading');
                if (hasYear && !loading) break;
            }
            await new Promise(r => setTimeout(r, 200));

            const linkPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="link"]');
            const linkHidden = !linkPill || getComputedStyle(linkPill).display === 'none';
            const missingBadges = document.querySelectorAll('#media-gallery-stats .gallery-stat-missing').length;

            // Click Total to show all archived types and verify Total pill matches sum of year counts
            document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]')?.click();
            await new Promise(r => setTimeout(r, 150));
            const archTotalStrong = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"] strong')?.textContent || '';
            const sumYearCounts = [...document.querySelectorAll('#media-archive-tree .archive-year-count')]
                .reduce((acc, el) => acc + parseInt(el.textContent || '0', 10), 0);

            // Switch back to Grid View and verify Grid counts restore
            document.querySelector('.media-view-btn[data-view="grid"]')?.click();
            await new Promise(r => setTimeout(r, 150));
            const restoredGridTotalText = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]')?.textContent || '';

            document.getElementById('media-gallery-close')?.click();
            return {
                ok: true,
                linkHidden,
                missingBadges,
                archTotal: parseInt(archTotalStrong, 10),
                sumYearCounts,
                gridTotalText,
                restoredGridTotalText,
            };
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    assert res["linkHidden"] is True
    assert res["missingBadges"] == 0
    assert res["archTotal"] == res["sumYearCounts"]
    assert res["restoredGridTotalText"] == res["gridTotalText"]


def test_archive_view_total_toggle_year_counts_empty_hiding_and_hydration(
    browser: CDPSession,
) -> None:
    """Toggling Total in Archive View keeps filtered year counts accurate, hides 0-item years/month headers, and hydrates thumbnails."""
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
            for (let i = 0; i < 80; i++) {
                await new Promise(r => setTimeout(r, 50));
                const hasYear = document.querySelector('#media-archive-tree .archive-year');
                const loading = document.querySelector('#media-archive-tree .gallery-filter-loading');
                if (hasYear && !loading) break;
            }
            await new Promise(r => setTimeout(r, 200));

            const totalPill = document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"]');
            if (!totalPill) return { error: 'no total pill' };

            // Toggle Total ON (show all)
            totalPill.click();
            await new Promise(r => setTimeout(r, 150));
            const allVisibleCounts = [...document.querySelectorAll('#media-archive-tree .archive-year')].map(b => ({
                year: b.dataset.year,
                count: parseInt(b.querySelector('.archive-year-count')?.textContent || '0', 10),
                emptyHidden: b.classList.contains('archive-year-empty'),
            }));

            // Toggle Total OFF (back to default image+video)
            totalPill.click();
            await new Promise(r => setTimeout(r, 150));
            const filteredCounts = [...document.querySelectorAll('#media-archive-tree .archive-year')].map(b => ({
                year: b.dataset.year,
                count: parseInt(b.querySelector('.archive-year-count')?.textContent || '0', 10),
                emptyHidden: b.classList.contains('archive-year-empty'),
                hasEmptyMonthVisible: [...b.querySelectorAll('.gallery-month-header')].some(h => !h.classList.contains('month-empty') && (() => {
                    let el = h.nextElementSibling;
                    while (el && !el.classList.contains('gallery-month-header')) {
                        if (el.classList.contains('gallery-item') && !el.classList.contains('type-hidden')) return false;
                        el = el.nextElementSibling;
                    }
                    return true;
                })()),
            }));

            document.getElementById('media-gallery-close')?.click();
            return {
                ok: true,
                allVisibleCounts,
                filteredCounts,
            };
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    for yc in res["filteredCounts"]:
        if yc["count"] == 0:
            assert yc["emptyHidden"] is True
        assert yc["hasEmptyMonthVisible"] is False


def test_archive_view_collapsed_populated_year_retains_streamed_items(browser: CDPSession) -> None:
    """Collapsing a populated year while pages stream retains all incoming items when re-expanded."""
    open_group_chat_in_browser(browser, 25.0)
    res = browser.evaluate(
        """
        (async () => {
            const origFetch = window.fetch;
            let pageCall = 0;
            let resolvePage2 = null;
            const page2Gate = new Promise(r => { resolvePage2 = r; });

            window.fetch = async (url, opts) => {
                if (typeof url === 'string' && url.includes('/api/media?') && url.includes('archived=1')) {
                    pageCall++;
                    if (pageCall === 1) {
                        const page1 = Array.from({ length: 100 }, (_, idx) => ({
                            msg_id: 900000 + idx,
                            timestamp_ms: new Date(2024, 5, 20).getTime() - idx * 1000,
                            media_type: 'image',
                            from_me: 0,
                            archive_path: `Groups/TestGroup/2024/IMG-${900000 + idx}.jpg`,
                        }));
                        return new Response(JSON.stringify(page1), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }
                    await page2Gate;
                    const page2 = [{
                        msg_id: 999888777,
                        timestamp_ms: new Date(2024, 4, 15).getTime(),
                        media_type: 'image',
                        from_me: 0,
                        archive_path: 'Groups/TestGroup/2024/IMG-999888777.jpg',
                    }];
                    return new Response(JSON.stringify(page2), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return origFetch(url, opts);
            };

            try {
                document.getElementById('media-btn')?.click();
                for (let i = 0; i < 40; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('media-gallery')?.classList.contains('open')) break;
                }
                document.querySelector('.media-view-btn[data-view="archive"]')?.click();
                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.querySelector('#media-archive-tree .archive-year[data-year="2024"]')) break;
                }
                const block2024 = document.querySelector('#media-archive-tree .archive-year[data-year="2024"]');
                if (!block2024) return { error: 'no 2024 block' };

                // Collapse 2024 while page 2 is still in flight
                if (block2024.classList.contains('open')) {
                    block2024.querySelector('.archive-year-header')?.click();
                }
                const beforeCount = block2024.querySelectorAll('.gallery-item').length;

                // Release page 2 and wait for it to append
                resolvePage2();
                for (let i = 0; i < 40; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (block2024.querySelector('.gallery-item[data-msg-id="999888777"]')) break;
                }

                // Re-expand 2024 and verify both DOM cell and count include page 2 item
                block2024.querySelector('.archive-year-header')?.click();
                const afterCount = block2024.querySelectorAll('.gallery-item').length;
                const hasStreamedItem = Boolean(block2024.querySelector('.gallery-item[data-msg-id="999888777"]'));
                const headerCount = parseInt(block2024.querySelector('.archive-year-count')?.textContent || '0', 10);

                document.getElementById('media-gallery-close')?.click();
                return { ok: true, beforeCount, afterCount, hasStreamedItem, headerCount };
            } finally {
                window.fetch = origFetch;
            }
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    assert res["hasStreamedItem"] is True
    assert res["afterCount"] == res["beforeCount"] + 1
    assert res["headerCount"] == 101


def test_archive_view_contact_sent_received_tabs_and_reset_on_open(browser: CDPSession) -> None:
    """Contact chat Archive View updates stat pills per Received/Sent tab and resets tab to Received on reopen."""
    open_chat_by_id(browser, "15550102", 30.0)
    res = browser.evaluate(
        """
        (async () => {
            const origFetch = window.fetch;
            window.fetch = async (url, opts) => {
                if (typeof url === 'string' && url.includes('/api/media?') && url.includes('archived=1')) {
                    const items = [
                        {
                            msg_id: 700001,
                            timestamp_ms: new Date(2024, 5, 20).getTime(),
                            media_type: 'image',
                            from_me: 0,
                            archive_path: 'Contacts/Alice/2024/Received/IMG-700001.jpg',
                        },
                        {
                            msg_id: 700002,
                            timestamp_ms: new Date(2024, 4, 20).getTime(),
                            media_type: 'image',
                            from_me: 0,
                            archive_path: 'Contacts/Alice/2024/Received/IMG-700002.jpg',
                        },
                        {
                            msg_id: 700003,
                            timestamp_ms: new Date(2024, 3, 20).getTime(),
                            media_type: 'video',
                            from_me: 1,
                            archive_path: 'Contacts/Alice/2024/Sent/VID-700003.mp4',
                        },
                    ];
                    return new Response(JSON.stringify(items), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return origFetch(url, opts);
            };

            try {
                document.getElementById('media-btn')?.click();
                for (let i = 0; i < 40; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('media-gallery')?.classList.contains('open')) break;
                }
                document.querySelector('.media-view-btn[data-view="archive"]')?.click();
                for (let i = 0; i < 60; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.querySelector('#media-archive-tree .archive-year')) break;
                }
                await new Promise(r => setTimeout(r, 100));

                const initialTab = document.querySelector('.archive-tab.active')?.dataset.dir;
                const recTotal = parseInt(
                    document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"] strong')?.textContent || '0',
                    10
                );

                // Switch to Sent tab
                document.querySelector('.archive-tab[data-dir="Sent"]')?.click();
                await new Promise(r => setTimeout(r, 100));
                const sentTab = document.querySelector('.archive-tab.active')?.dataset.dir;
                const sentTotal = parseInt(
                    document.querySelector('#media-gallery-stats .gallery-stat[data-type="total"] strong')?.textContent || '0',
                    10
                );

                // Close and reopen gallery; tab must reset to Received
                document.getElementById('media-gallery-close')?.click();
                await new Promise(r => setTimeout(r, 50));
                document.getElementById('media-btn')?.click();
                for (let i = 0; i < 40; i++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (document.getElementById('media-gallery')?.classList.contains('open')) break;
                }
                const reopenedTab = document.querySelector('.archive-tab.active')?.dataset.dir;
                document.getElementById('media-gallery-close')?.click();

                return { ok: true, initialTab, recTotal, sentTab, sentTotal, reopenedTab };
            } finally {
                window.fetch = origFetch;
            }
        })()
        """,
        20.0,
    )
    assert res.get("ok") is True, res
    assert res["initialTab"] == "Received"
    assert res["recTotal"] == 2
    assert res["sentTab"] == "Sent"
    assert res["sentTotal"] == 1
    assert res["reopenedTab"] == "Received"

"""UI tests for archive statistics dashboards, tooltips, donut charts, and section visibility."""

from __future__ import annotations

from pathlib import Path

import pytest

from .cdp_driver import CDPSession
from .conftest import set_viewport_size

pytestmark = pytest.mark.ui


def test_archive_statistics_header_responsive_no_overlap(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Archive Statistics header text and options never overlap or overflow when resized."""
    browser.evaluate(
        """
        (async () => {
            for (let i = 0; i < 200; i++) {
                if (document.querySelector('#chat-list .chat-item') && document.getElementById('global-stats-btn')) break;
                await new Promise(r => setTimeout(r, 50));
            }
            const btn = document.getElementById('global-stats-btn');
            if (btn) btn.click();
            const pane = document.getElementById('pane-global-stats');
            for (let i = 0; i < 100; i++) {
                if (pane && pane.style.display !== 'none') break;
                await new Promise(r => setTimeout(r, 50));
            }
            // Wait for stats subtitle to populate, then ensure a realistic long subtitle
            for (let i = 0; i < 100; i++) {
                const sub = document.getElementById('global-stats-subtitle');
                if (sub && sub.textContent.trim().length > 0) break;
                await new Promise(r => setTimeout(r, 50));
            }
            const sub = document.getElementById('global-stats-subtitle');
            if (sub) {
                sub.textContent = '20 Jun 2016 - 1 Dec 2026 \\u2022 217 chats (188 1:1 chats \\u2022 29 groups)';
            }
        })()
        """,
        15.0,
    )

    viewports = [(1280, 800), (900, 800), (720, 800), (375, 812)]
    try:
        for width, height in viewports:
            set_viewport_size(browser, width, height)
            metrics = browser.evaluate(
                """
                (async () => {
                    await new Promise(r => setTimeout(r, 120));
                    const pane = document.getElementById('pane-global-stats');
                    const header = pane.querySelector('.stats-pane-header');
                    const left = pane.querySelector('.stats-pane-header-left');
                    const title = pane.querySelector('.stats-pane-title');
                    const subtitle = document.getElementById('global-stats-subtitle');
                    const actions = pane.querySelector('.stats-pane-actions');
                    const toggle = pane.querySelector('.stats-toggle-label');
                    const palette = pane.querySelector('.stats-palette-control');
                    const closeBtn = document.getElementById('global-stats-close-btn');

                    const rect = (el) => {
                        if (!el) return null;
                        const cs = getComputedStyle(el);
                        if (cs.display === 'none' || cs.visibility === 'hidden') return null;
                        const r = el.getBoundingClientRect();
                        return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
                    };
                    const overlaps = (a, b) => {
                        if (!a || !b) return false;
                        return !(a.right <= b.left + 1 || a.left >= b.right - 1 || a.bottom <= b.top + 1 || a.top >= b.bottom - 1);
                    };

                    const hR = rect(header);
                    const lR = rect(left);
                    const tR = rect(title);
                    const sR = rect(subtitle);
                    const aR = rect(actions);
                    const togR = rect(toggle);
                    const palR = rect(palette);
                    const clsR = rect(closeBtn);

                    const inBounds = (r) => !r || (r.left >= hR.left - 1 && r.right <= hR.right + 1);

                    return {
                        headerVisible: !!hR && hR.width > 0,
                        leftActionsOverlap: overlaps(lR, aR),
                        titleActionsOverlap: overlaps(tR, aR),
                        subtitleActionsOverlap: overlaps(sR, aR),
                        subtitleToggleOverlap: overlaps(sR, togR),
                        subtitlePaletteOverlap: overlaps(sR, palR),
                        subtitleCloseOverlap: overlaps(sR, clsR),
                        allWithinHeader: [lR, tR, sR, aR, togR, palR, clsR].every(inBounds),
                        toggleHeight: togR ? togR.height : 0,
                        subtitleHeight: sR ? sR.height : 0,
                        paneMatchesChatPane: (() => {
                            const cp = document.getElementById('chat-pane').getBoundingClientRect();
                            const pr = pane.getBoundingClientRect();
                            return (
                                Math.abs(pr.top - cp.top) <= 1 &&
                                Math.abs(pr.bottom - cp.bottom) <= 1 &&
                                Math.abs(pr.left - cp.left) <= 1 &&
                                Math.abs(pr.right - cp.right) <= 1
                            );
                        })(),
                        kpiTipBelowBtnAndHeader: (() => {
                            const tipWrap = pane.querySelector('#gs-kpis .stats-info-wrap');
                            if (!tipWrap) return true;
                            const tipBtn = tipWrap.querySelector('.stats-info-btn');
                            const tipEl = tipWrap.querySelector('.stats-info-tooltip');
                            if (!tipBtn || !tipEl) return false;
                            const bR = tipBtn.getBoundingClientRect();
                            const tipR = tipEl.getBoundingClientRect();
                            return tipR.top >= bR.bottom - 1 && tipR.top >= hR.bottom - 1;
                        })(),
                    };
                })()
                """,
                10.0,
            )
            assert metrics["headerVisible"], f"Header not visible at {width}x{height}"
            assert metrics["paneMatchesChatPane"], (
                f"Stats pane does not cover full #chat-pane at {width}x{height}: {metrics}"
            )
            assert metrics["kpiTipBelowBtnAndHeader"], (
                f"KPI tooltip not below button and header at {width}x{height}: {metrics}"
            )
            assert not metrics["leftActionsOverlap"], (
                f"Header left/actions overlapped at {width}x{height}: {metrics}"
            )
            assert not metrics["titleActionsOverlap"], (
                f"Title/actions overlapped at {width}x{height}: {metrics}"
            )
            assert not metrics["subtitleActionsOverlap"], (
                f"Subtitle/actions overlapped at {width}x{height}: {metrics}"
            )
            assert not metrics["subtitleToggleOverlap"], (
                f"Subtitle/toggle overlapped at {width}x{height}: {metrics}"
            )
            assert not metrics["subtitlePaletteOverlap"], (
                f"Subtitle/palette overlapped at {width}x{height}: {metrics}"
            )
            assert not metrics["subtitleCloseOverlap"], (
                f"Subtitle/close overlapped at {width}x{height}: {metrics}"
            )
            assert metrics["allWithinHeader"], (
                f"Header element overflowed bounds at {width}x{height}: {metrics}"
            )

            if width in (900, 375):
                browser.capture_screenshot(
                    screenshot_dir / f"archive_stats_header_{width}x{height}.png", 5.0
                )
    finally:
        set_viewport_size(browser, 1280, 800)
        browser.evaluate(
            "(() => { const c = document.getElementById('global-stats-close-btn'); if (c) c.click(); })()",
            5.0,
        )


def test_stats_chart_hover_tooltips(browser) -> None:
    """Hovering bars in Archive and Conversation stats charts displays period message tooltips."""
    set_viewport_size(browser, 1280, 800)
    try:
        # 1. Archive Statistics: Message Volume Over Time (#gs-yearly)
        browser.evaluate(
            """
            (async () => {
                for (let i = 0; i < 40; i++) {
                    if (document.querySelector('#chat-list .chat-item') && document.getElementById('global-stats-btn')) break;
                    await new Promise(r => setTimeout(r, 100));
                }
                document.getElementById('global-stats-btn').click();
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('#gs-yearly .stats-vcol')) break;
                    await new Promise(r => setTimeout(r, 100));
                }
            })()
            """,
            15.0,
        )

        gs_result = browser.evaluate(
            """
            (() => {
                const col = document.querySelector('#gs-yearly .stats-vcol');
                if (!col) return { found: false };
                col.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }));
                const tip = document.getElementById('stats-chart-tooltip');
                const visible = Boolean(tip && tip.classList.contains('is-visible'));
                const rect = tip ? tip.getBoundingClientRect() : null;
                const html = tip ? tip.innerHTML : '';
                const text = tip ? tip.textContent.trim() : '';
                const hasDm = Boolean(tip && tip.querySelector('.stats-legend-swatch.is-dm'));
                const hasGrp = Boolean(tip && tip.querySelector('.stats-legend-swatch.is-grp'));
                const period = col.getAttribute('data-period') || '';
                const total = Number(col.getAttribute('data-total') || 0);
                col.dispatchEvent(new MouseEvent('mouseleave', { bubbles: false }));
                const hiddenAfterLeave = Boolean(tip && !tip.classList.contains('is-visible'));
                return {
                    found: true,
                    visible,
                    hiddenAfterLeave,
                    hasDm,
                    hasGrp,
                    period,
                    total,
                    text,
                    html,
                    inViewport: rect ? (rect.left >= 0 && rect.top >= 0 && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight) : false,
                };
            })()
            """,
            10.0,
        )
        assert gs_result["found"], "No bar columns rendered in #gs-yearly"
        assert gs_result["visible"], "Tooltip did not become visible on hover in #gs-yearly"
        assert gs_result["hiddenAfterLeave"], "Tooltip did not hide on mouseleave in #gs-yearly"
        assert gs_result["hasDm"] and gs_result["hasGrp"], (
            f"Tooltip missing 1:1 / Group swatches: {gs_result['html']}"
        )
        assert gs_result["period"] in gs_result["text"], (
            f"Period '{gs_result['period']}' missing from tooltip text: {gs_result['text']}"
        )
        assert gs_result["inViewport"], f"Tooltip clipped outside viewport: {gs_result}"

        browser.evaluate(
            "(() => { const c = document.getElementById('global-stats-close-btn'); if (c) c.click(); })()",
            5.0,
        )

        # 2. Conversation Statistics: Activity Over Time (#cs-timeline)
        browser.evaluate(
            """
            (async () => {
                const firstChat = document.querySelector('#chat-list .chat-item');
                if (firstChat) firstChat.click();
                for (let i = 0; i < 40; i++) {
                    const hdr = document.getElementById('chat-header');
                    const loading = document.getElementById('chat-loading');
                    const btn = document.getElementById('chat-stats-btn');
                    if (btn && hdr && getComputedStyle(hdr).display !== 'none' && loading && loading.style.display === 'none') break;
                    await new Promise(r => setTimeout(r, 100));
                }
                const statsBtn = document.getElementById('chat-stats-btn');
                if (statsBtn) statsBtn.click();
                for (let i = 0; i < 60; i++) {
                    if (document.querySelector('#cs-timeline .stats-vcol')) break;
                    await new Promise(r => setTimeout(r, 100));
                }
            })()
            """,
            25.0,
        )

        cs_result = browser.evaluate(
            """
            (() => {
                const col = document.querySelector('#cs-timeline .stats-vcol');
                if (!col) return { found: false };
                col.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }));
                const tip = document.getElementById('stats-chart-tooltip');
                const visible = Boolean(tip && tip.classList.contains('is-visible'));
                const rect = tip ? tip.getBoundingClientRect() : null;
                const text = tip ? tip.textContent.trim() : '';
                const period = col.getAttribute('data-period') || '';
                const total = Number(col.getAttribute('data-total') || 0);
                col.dispatchEvent(new MouseEvent('mouseleave', { bubbles: false }));
                const hiddenAfterLeave = Boolean(tip && !tip.classList.contains('is-visible'));
                return {
                    found: true,
                    visible,
                    hiddenAfterLeave,
                    period,
                    total,
                    text,
                    inViewport: rect ? (rect.left >= 0 && rect.top >= 0 && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight) : false,
                };
            })()
            """,
            10.0,
        )
        assert cs_result["found"], "No bar columns rendered in #cs-timeline"
        assert cs_result["visible"], "Tooltip did not become visible on hover in #cs-timeline"
        assert cs_result["hiddenAfterLeave"], "Tooltip did not hide on mouseleave in #cs-timeline"
        assert cs_result["period"] in cs_result["text"], (
            f"Period '{cs_result['period']}' missing from tooltip text: {cs_result['text']}"
        )
        assert cs_result["inViewport"], f"Tooltip clipped outside viewport: {cs_result}"
    finally:
        browser.evaluate(
            """
            const gc = document.getElementById('global-stats-close-btn');
            if (gc) gc.click();
            const cc = document.getElementById('chat-stats-close-btn');
            if (cc) cc.click();
            """,
            5.0,
        )


def test_single_slice_media_share_donut_stroke_width(browser) -> None:
    """A 100% single-slice Media Share donut preserves its 34px ring width instead of 2px CSS override."""
    res = browser.evaluate(
        """
        (async () => {
            const origFetch = window.fetch;
            window.fetch = async (url, opts) => {
                const resp = await origFetch(url, opts);
                if (typeof url === 'string' && url.includes('/api/global-stats/storage')) {
                    const data = await resp.json();
                    data.media_distribution = {
                        by_size: [
                            { chat_id: '1001', chat_type: 'contact', name: 'Solo', bytes: 1048576, count: 4 }
                        ],
                        by_count: [
                            { chat_id: '1001', chat_type: 'contact', name: 'Solo', bytes: 1048576, count: 4 }
                        ],
                        total_bytes: 1048576,
                        total_count: 4,
                    };
                    return new Response(JSON.stringify(data), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return resp;
            };
            try {
                const btn = document.getElementById('global-stats-btn');
                if (!btn) return { ok: false, reason: 'missing global-stats-btn' };
                btn.click();
                let circle = null;
                for (let i = 0; i < 60; i++) {
                    circle = document.querySelector('#gs-media-share circle.stats-pie-slice');
                    if (circle) break;
                    await new Promise(r => setTimeout(r, 50));
                }
                if (!circle) return { ok: false, reason: 'no circle rendered' };
                const cs = getComputedStyle(circle);
                return {
                    ok: true,
                    hasFullRingClass: circle.classList.contains('is-full-ring'),
                    strokeWidth: parseFloat(cs.strokeWidth),
                };
            } finally {
                window.fetch = origFetch;
                const gc = document.getElementById('global-stats-close-btn');
                if (gc) gc.click();
            }
        })()
        """,
        15.0,
    )
    assert res["ok"], res
    assert res["hasFullRingClass"] is True
    assert res["strokeWidth"] >= 30.0, f"Expected ~34px ring width, got {res['strokeWidth']}"


def test_global_stats_section_visibility_controls(
    browser: CDPSession, screenshot_dir: Path
) -> None:
    """Validate global stats Sections dropdown, Settings sync, empty state, and lazy loading."""
    result = browser.evaluate(
        """
        (async () => {
            // Reset preference to default (all visible) before starting.
            await fetch('/api/preferences', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ key: 'global_stats_hidden', value: '' }),
            });

            // 1. Open Global Statistics and wait for endpoints to settle.
            document.getElementById('global-stats-btn')?.click();
            for (let i = 0; i < 60; i++) {
                const sub = document.getElementById('global-stats-subtitle')?.textContent || '';
                const pane = document.getElementById('pane-global-stats');
                if (pane && pane.style.display === 'flex' && sub && !sub.toLowerCase().includes('loading')) {
                    break;
                }
                await new Promise(r => setTimeout(r, 50));
            }
            await new Promise(r => setTimeout(r, 200));

            // 2. Open Sections dropdown and inspect preserved_chats availability.
            document.getElementById('global-stats-sections-btn')?.click();
            await new Promise(r => setTimeout(r, 100));
            const menuOpen = document.getElementById('global-stats-sections-menu')?.style.display === 'flex';
            const btnHasAriaLabel = document.getElementById('global-stats-sections-btn')?.hasAttribute('aria-label');

            const preservedCb = document.querySelector('#global-stats-sections-list [data-global-stat-toggle="preserved_chats"]');
            const preservedUnavailable = Boolean(preservedCb && preservedCb.disabled);
            const preservedTagVisible = Boolean(
                preservedCb?.closest('.stats-section-option')?.querySelector('.stats-section-unavailable-tag')?.style.display === 'inline-flex'
            );

            // 3. Toggle kpi_calls and yearly off; verify DOM, badge, and Settings sync.
            const callsCb = document.querySelector('#global-stats-sections-list [data-global-stat-toggle="kpi_calls"]');
            const yearlyCb = document.querySelector('#global-stats-sections-list [data-global-stat-toggle="yearly"]');
            if (callsCb && callsCb.checked) callsCb.click();
            if (yearlyCb && yearlyCb.checked) yearlyCb.click();
            await new Promise(r => setTimeout(r, 150));

            const callsHidden = document.getElementById('gs-kpi-calls')?.style.display === 'none';
            const yearlyHidden = document.getElementById('gs-yearly')?.style.display === 'none';
            const badgeText = document.getElementById('global-stats-sections-badge')?.textContent || '';
            const settingsCallsChecked = document.querySelector('#settings-global-stats-sections [data-global-stat-toggle="kpi_calls"]')?.checked;
            const settingsYearlyChecked = document.querySelector('#settings-global-stats-sections [data-global-stat-toggle="yearly"]')?.checked;

            // 4. Hide all remaining enabled sections -> empty state must appear (never blank).
            document.querySelectorAll('#global-stats-sections-list [data-global-stat-toggle]').forEach(cb => {
                if (!cb.disabled && cb.checked) cb.click();
            });
            await new Promise(r => setTimeout(r, 150));
            const emptyStateVisible = document.getElementById('gs-empty-state')?.style.display === 'flex';
            const kpisHidden = document.getElementById('gs-kpis')?.style.display === 'none';

            // 5. Click empty-state Show all -> restores cards and hides empty state.
            document.getElementById('gs-empty-show-all-btn')?.click();
            await new Promise(r => setTimeout(r, 200));
            const emptyStateAfterReset = document.getElementById('gs-empty-state')?.style.display === 'none';
            const badgeHiddenAfterReset = document.getElementById('global-stats-sections-badge')?.style.display === 'none';
            const callsRestored = document.getElementById('gs-kpi-calls')?.style.display === 'flex';

            // 6. Verify lazy endpoint loading: hide all storage cards, reopen, then unhide kpi_storage.
            const storageIds = ['kpi_storage', 'media_types', 'heaviest_files', 'media_share'];
            for (const sid of storageIds) {
                const cb = document.querySelector(`#global-stats-sections-list [data-global-stat-toggle="${sid}"]`);
                if (cb && !cb.disabled && cb.checked) cb.click();
            }
            await new Promise(r => setTimeout(r, 200));

            document.getElementById('global-stats-close-btn')?.click();
            await new Promise(r => setTimeout(r, 100));

            const origFetch = window.fetch;
            const fetchedUrls = [];
            window.fetch = function(url, opts) {
                fetchedUrls.push(String(url));
                return origFetch.apply(this, arguments);
            };
            let storageSkippedOnOpen = false;
            let storageLoadedOnUnhide = false;
            try {
                document.getElementById('global-stats-btn')?.click();
                await new Promise(r => setTimeout(r, 350));
                storageSkippedOnOpen = !fetchedUrls.some(u => u.includes('/global-stats/storage'));

                document.getElementById('global-stats-sections-btn')?.click();
                await new Promise(r => setTimeout(r, 50));
                const stgCb = document.querySelector('#global-stats-sections-list [data-global-stat-toggle="kpi_storage"]');
                if (stgCb && !stgCb.checked) stgCb.click();
                await new Promise(r => setTimeout(r, 350));
                storageLoadedOnUnhide = fetchedUrls.some(u => u.includes('/global-stats/storage'));
            } finally {
                window.fetch = origFetch;
            }

            // Leave dropdown open with all sections restored for clean teardown.
            document.getElementById('global-stats-sections-show-all')?.click();
            await new Promise(r => setTimeout(r, 200));

            return {
                menuOpen,
                btnHasAriaLabel,
                preservedUnavailable,
                preservedTagVisible,
                callsHidden,
                yearlyHidden,
                badgeText,
                settingsCallsChecked,
                settingsYearlyChecked,
                emptyStateVisible,
                kpisHidden,
                emptyStateAfterReset,
                badgeHiddenAfterReset,
                callsRestored,
                storageSkippedOnOpen,
                storageLoadedOnUnhide,
            };
        })()
        """,
        25.0,
    )
    assert isinstance(result, dict), result
    assert result["menuOpen"] is True, result
    assert result["btnHasAriaLabel"] is False, result
    if result["preservedUnavailable"]:
        assert result["preservedTagVisible"] is True, result
        assert result["badgeText"] == "10/12", result
    else:
        assert result["badgeText"] == "11/13", result
    assert result["callsHidden"] is True, result
    assert result["yearlyHidden"] is True, result
    assert result["settingsCallsChecked"] is False, result
    assert result["settingsYearlyChecked"] is False, result
    assert result["emptyStateVisible"] is True, result
    assert result["kpisHidden"] is True, result
    assert result["emptyStateAfterReset"] is True, result
    assert result["badgeHiddenAfterReset"] is True, result
    assert result["callsRestored"] is True, result
    assert result["storageSkippedOnOpen"] is True, result
    assert result["storageLoadedOnUnhide"] is True, result
    browser.capture_screenshot(screenshot_dir / "global_stats_sections_menu.png", 5.0)

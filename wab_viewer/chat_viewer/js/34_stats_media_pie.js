// ---- Global Media Share Pie / Donut Chart -----------------------------------

  const _PIE_MIN_SHARE = 0.015;
  const _PIE_MIN_SLICES = 3;
  const _PIE_MAX_SLICES = 10;

  function _bucketMediaDistribution(dist, mode) {
    const isCount = mode === 'count';
    const raw = isCount ? (dist.by_count || []) : (dist.by_size || []);
    const total = Number(isCount ? dist.total_count : dist.total_bytes) || 0;
    const valOf = r => Number(isCount ? r.file_count : r.bytes) || 0;

    const nonZero = raw.filter(r => valOf(r) > 0);
    if (total <= 0 || !nonZero.length) {
      return { total: 0, slices: [] };
    }

    const kept = [];
    for (let i = 0; i < nonZero.length && kept.length < _PIE_MAX_SLICES; i++) {
      const item = nonZero[i];
      const share = valOf(item) / total;
      if (kept.length < _PIE_MIN_SLICES || share >= _PIE_MIN_SHARE) {
        kept.push(item);
      } else {
        break;
      }
    }

    const totalChats = Math.max(nonZero.length, Number(dist.chat_count || 0));
    let remainingChats = Math.max(0, totalChats - kept.length);

    if (remainingChats === 1 && nonZero.length > kept.length) {
      kept.push(nonZero[kept.length]);
      remainingChats = 0;
    }

    const keptSum = kept.reduce((acc, r) => acc + valOf(r), 0);
    const otherVal = Math.max(0, total - keptSum);

    const slices = kept.map((r, idx) => ({
      isOther: false,
      chat_id: r.chat_id,
      chat_type: r.chat_type,
      name: r.name || String(r.chat_id),
      value: valOf(r),
      pct: (valOf(r) / total) * 100,
      color: `var(--pie-color-${idx % 10})`,
    }));

    if (otherVal > 0 && remainingChats > 0) {
      slices.push({
        isOther: true,
        name: t('stats.other_chats', { n: remainingChats.toLocaleString() }),
        value: otherVal,
        pct: (otherVal / total) * 100,
        color: 'var(--pie-color-other)',
        tailRows: nonZero.slice(kept.length).map(r => ({
          chat_id: r.chat_id,
          chat_type: r.chat_type,
          name: r.name || String(r.chat_id),
          value: valOf(r),
          pct: (valOf(r) / total) * 100,
        })),
      });
    }

    return { total, slices };
  }

  function _donutArcPath(cx, cy, rOuter, rInner, startDeg, endDeg) {
    const toRad = deg => ((deg - 90) * Math.PI) / 180;
    const x1 = cx + rOuter * Math.cos(toRad(startDeg));
    const y1 = cy + rOuter * Math.sin(toRad(startDeg));
    const x2 = cx + rOuter * Math.cos(toRad(endDeg));
    const y2 = cy + rOuter * Math.sin(toRad(endDeg));
    const x3 = cx + rInner * Math.cos(toRad(endDeg));
    const y3 = cy + rInner * Math.sin(toRad(endDeg));
    const x4 = cx + rInner * Math.cos(toRad(startDeg));
    const y4 = cy + rInner * Math.sin(toRad(startDeg));
    const largeArc = endDeg - startDeg > 180 ? 1 : 0;
    return [
      `M ${x1.toFixed(2)} ${y1.toFixed(2)}`,
      `A ${rOuter} ${rOuter} 0 ${largeArc} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`,
      `L ${x3.toFixed(2)} ${y3.toFixed(2)}`,
      `A ${rInner} ${rInner} 0 ${largeArc} 0 ${x4.toFixed(2)} ${y4.toFixed(2)}`,
      'Z',
    ].join(' ');
  }

  function _fmtPieValue(val, mode) {
    return mode === 'count' ? Number(val || 0).toLocaleString() : _fmtBytes(val);
  }

  function _fmtPiePct(pct) {
    if (pct >= 10) return pct.toFixed(1) + '%';
    if (pct >= 1) return pct.toFixed(1) + '%';
    return '<1%';
  }

  function renderGlobalMediaShareCard(card, dist, initialMode) {
    if (!card) return;
    const mode = initialMode === 'count' ? 'count' : 'size';
    const { total, slices } = _bucketMediaDistribution(dist || {}, mode);

    const headerHtml = `
      <div class="stats-card-header">
        <div class="stats-title-row">
          <h3 class="stats-card-title">${esc(t('stats.media_share_title'))}</h3>
          ${_infoTip(t('stats.tip_media_share'), 'left')}
        </div>
        <div class="stats-pie-toggle" role="group" aria-label="${esc(t('stats.media_share_title'))}">
          <button type="button" class="stats-pie-mode-btn${mode === 'size' ? ' active' : ''}" data-pie-mode="size">${esc(t('stats.metric_size'))}</button>
          <button type="button" class="stats-pie-mode-btn${mode === 'count' ? ' active' : ''}" data-pie-mode="count">${esc(t('stats.metric_count'))}</button>
        </div>
      </div>`;

    if (!slices.length || total <= 0) {
      card.innerHTML = `${headerHtml}<div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
      card.querySelectorAll('[data-pie-mode]').forEach(btn => {
        btn.addEventListener('click', () => renderGlobalMediaShareCard(card, dist, btn.getAttribute('data-pie-mode')));
      });
      return;
    }

    const cx = 88;
    const cy = 88;
    const rOuter = 80;
    const rInner = 46;
    let curDeg = 0;

    const svgSlicesHtml = slices.map((s, idx) => {
      const sweep = (s.value / total) * 360;
      const startDeg = curDeg;
      const endDeg = curDeg + sweep;
      curDeg = endDeg;
      const label = `${s.name}: ${_fmtPieValue(s.value, mode)} (${_fmtPiePct(s.pct)})`;
      if (slices.length === 1 || sweep >= 359.95) {
        const midR = (rOuter + rInner) / 2;
        const ringW = rOuter - rInner;
        return `<circle class="stats-pie-slice is-full-ring" data-slice-idx="${idx}" cx="${cx}" cy="${cy}" r="${midR}" fill="none" stroke="${s.color}" stroke-width="${ringW}" tabindex="0" role="button" aria-label="${esc(label)}"></circle>`;
      }
      const dPath = _donutArcPath(cx, cy, rOuter, rInner, startDeg, endDeg);
      return `<path class="stats-pie-slice" data-slice-idx="${idx}" d="${dPath}" fill="${s.color}" tabindex="0" role="button" aria-label="${esc(label)}"></path>`;
    }).join('');

    const defaultCenterVal = _fmtPieValue(total, mode);
    const defaultCenterLbl = mode === 'count' ? t('stats.media_files_short') : t('stats.expected_word');

    const legendHtml = slices.map((s, idx) => {
      const tailDrawer = (s.isOther && s.tailRows && s.tailRows.length)
        ? `<div class="stats-pie-other-drawer" style="display:none">${s.tailRows.map(tr =>
            `<button type="button" class="stats-pie-other-item" data-jump-chat="${esc(tr.chat_id)}" data-jump-type="${esc(tr.chat_type)}">
              <span class="stats-pie-other-item-name">${esc(tr.name)}</span>
              <span class="stats-pie-other-item-val">${esc(_fmtPieValue(tr.value, mode))} (${esc(_fmtPiePct(tr.pct))})</span>
            </button>`
          ).join('')}</div>`
        : '';
      const caret = (s.isOther && s.tailRows && s.tailRows.length)
        ? '<span class="stats-pie-other-caret" aria-hidden="true">▾</span>'
        : '';
      return `
        <button type="button" class="stats-pie-legend-row" data-slice-idx="${idx}">
          <span class="stats-pie-swatch" style="background:${s.color}"></span>
          <span class="stats-pie-name">${esc(s.name)}</span>
          <span class="stats-pie-val">${esc(_fmtPieValue(s.value, mode))}</span>
          <span class="stats-pie-pct">${esc(_fmtPiePct(s.pct))}</span>
          ${caret}
        </button>${tailDrawer}`;
    }).join('');

    card.innerHTML = `
      ${headerHtml}
      <div class="stats-pie-wrap">
        <div class="stats-pie-chart-box">
          <svg class="stats-pie-svg" viewBox="0 0 176 176" role="img" aria-label="${esc(t('stats.media_share_title'))}">
            ${svgSlicesHtml}
          </svg>
          <div class="stats-pie-center">
            <div class="stats-pie-center-val">${esc(defaultCenterVal)}</div>
            <div class="stats-pie-center-lbl">${esc(defaultCenterLbl)}</div>
          </div>
        </div>
        <div class="stats-pie-legend">${legendHtml}</div>
      </div>`;

    card.querySelectorAll('[data-pie-mode]').forEach(btn => {
      btn.addEventListener('click', () => {
        const nextMode = btn.getAttribute('data-pie-mode');
        if (nextMode !== mode) renderGlobalMediaShareCard(card, dist, nextMode);
      });
    });

    const centerValEl = card.querySelector('.stats-pie-center-val');
    const centerLblEl = card.querySelector('.stats-pie-center-lbl');
    const sliceEls = card.querySelectorAll('.stats-pie-slice');
    const rowEls = card.querySelectorAll('.stats-pie-legend-row');

    const _setActive = activeIdx => {
      sliceEls.forEach((el, i) => {
        el.classList.toggle('is-active', i === activeIdx);
        el.classList.toggle('is-dimmed', activeIdx !== null && i !== activeIdx);
      });
      rowEls.forEach((el, i) => {
        el.classList.toggle('is-active', i === activeIdx);
        el.classList.toggle('is-dimmed', activeIdx !== null && i !== activeIdx);
      });
      if (activeIdx !== null && slices[activeIdx]) {
        const s = slices[activeIdx];
        if (centerValEl) centerValEl.textContent = _fmtPieValue(s.value, mode);
        if (centerLblEl) centerLblEl.textContent = `${_fmtPiePct(s.pct)} • ${s.name}`;
      } else {
        if (centerValEl) centerValEl.textContent = defaultCenterVal;
        if (centerLblEl) centerLblEl.textContent = defaultCenterLbl;
      }
    };

    const _activateSlice = idx => {
      const s = slices[idx];
      if (!s) return;
      if (s.isOther) {
        const drawer = card.querySelector('.stats-pie-other-drawer');
        const otherRow = card.querySelector(`.stats-pie-legend-row[data-slice-idx="${idx}"]`);
        if (drawer && otherRow) {
          const open = drawer.style.display === 'flex';
          drawer.style.display = open ? 'none' : 'flex';
          otherRow.classList.toggle('is-expanded', !open);
        }
        return;
      }
      _openChatById(s.chat_id, s.chat_type);
    };

    [...sliceEls, ...rowEls].forEach(el => {
      const idx = Number(el.getAttribute('data-slice-idx'));
      el.addEventListener('mouseenter', () => _setActive(idx));
      el.addEventListener('mouseleave', () => _setActive(null));
      el.addEventListener('focus', () => _setActive(idx));
      el.addEventListener('blur', () => _setActive(null));
      el.addEventListener('click', () => _activateSlice(idx));
      if (el.classList.contains('stats-pie-slice')) {
        el.addEventListener('keydown', e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            _activateSlice(idx);
          }
        });
      }
    });

    _bindStatsClicks(card);
  }

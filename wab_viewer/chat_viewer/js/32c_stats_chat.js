  // ---- Per-Chat Statistics --------------------------------------------------

  function _renderHeatmapHtml(grid) {
    const days = [t('stats.mon'), t('stats.tue'), t('stats.wed'), t('stats.thu'), t('stats.fri'), t('stats.sat'), t('stats.sun')];
    let maxVal = 0;
    (grid || []).forEach(row => row.forEach(v => { if (v > maxVal) maxVal = v; }));
    if (maxVal === 0) return `<div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
    const rowsHtml = days.map((dLabel, dIdx) => {
      const row = (grid && grid[dIdx]) ? grid[dIdx] : [];
      const cells = Array.from({ length: 24 }, (_, h) => {
        const val = row[h] || 0;
        const alpha = val === 0 ? 0.08 : (0.2 + 0.8 * (val / maxVal)).toFixed(2);
        return `<div class="stats-hm-cell" style="opacity:${alpha}" title="${esc(dLabel)} ${String(h).padStart(2, '0')}:00 — ${val.toLocaleString()}"></div>`;
      }).join('');
      return `<div class="stats-hm-row"><span class="stats-hm-day">${esc(dLabel)}</span><div class="stats-hm-cells">${cells}</div></div>`;
    }).join('');
    return `<div class="stats-heatmap-scroll"><div class="stats-heatmap-grid">${rowsHtml}<div class="stats-hm-axis"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>23:00</span></div></div></div>`;
  }

  async function openChatStats() {
    if (!currentChat) return;
    const pane = document.getElementById('pane-chat-stats');
    const body = document.getElementById('chat-stats-body');
    const title = document.getElementById('chat-stats-title');
    const sub = document.getElementById('chat-stats-subtitle');
    if (!pane || !body) return;

    closeGlobalStats();
    _hideChatSurfaceForStats();
    pane.style.display = 'flex';
    if (title) title.textContent = currentChat.display_name || t('chat.chat_statistics');
    if (sub) sub.textContent = t('chat.chat_statistics');

    const isGroup = currentChat.type === 'group';
    body.innerHTML = `
      <div id="cs-kpis" class="stats-kpi-grid">
        <div class="stats-card">${_cardSkeleton(t('stats.total_messages'), 2)}</div>
        <div class="stats-card">${_cardSkeleton(isGroup ? t('stats.active_members') : t('stats.longest_streak'), 2)}</div>
        <div class="stats-card">${_cardSkeleton(t('stats.chat_storage'), 2)}</div>
        <div class="stats-card">${_cardSkeleton(t('stats.calls_summary'), 2)}</div>
      </div>
      ${isGroup ? '' : `<div id="cs-balance" class="stats-card">${_cardSkeleton(t('stats.conversation_balance'), 2)}</div>`}
      <div class="stats-grid-2">
        <div id="cs-timeline" class="stats-card">${_cardSkeleton(t('stats.activity_over_time'), 4)}</div>
        <div id="cs-heatmap" class="stats-card">${_cardSkeleton(t('stats.activity_heatmap'), 4)}</div>
      </div>
      <div class="stats-grid-2">
        <div id="cs-left-bottom" class="stats-card">${_cardSkeleton(isGroup ? t('stats.most_active_users') : t('stats.calls_summary'), 4)}</div>
        <div id="cs-right-bottom" class="stats-card">${_cardSkeleton(t('stats.media_mix'), 4)}</div>
      </div>
      <div id="cs-storage-row" class="stats-grid-2" style="display:none">
        <div id="cs-storage-types" class="stats-card"></div>
        ${isGroup ? '<div id="cs-storage-contributors" class="stats-card"></div>' : ''}
      </div>
      ${isGroup ? '<div id="cs-replied" class="stats-card" style="display:none"></div>' : ''}
      <div id="cs-voice" class="stats-card" style="display:none"></div>`;

    const gen = ++_statsRequestGen;
    const chatIdEnc = encodeURIComponent(currentChat.id);
    const qs = '?chat_type=' + encodeURIComponent(currentChat.type);

    const loadOverview = async () => {
      try {
        const res = await fetch(`${API}/chat-stats/${chatIdEnc}/overview${qs}`);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;

        if (sub && d.first_ts_ms && d.last_ts_ms) sub.textContent = _fmtDateRange(d.first_ts_ms, d.last_ts_ms);
        const kpis = body.querySelector('#cs-kpis');
        if (kpis) {
          const cards = kpis.querySelectorAll('.stats-card');
          cards[0].innerHTML = `<div class="stats-kpi-label">${esc(t('stats.total_messages'))}</div><div class="stats-kpi-value">${(d.total_messages || 0).toLocaleString()}</div><div class="stats-kpi-sub">${(d.active_days || 0).toLocaleString()} ${esc(t('stats.active_days_short'))}</div>`;
          if (isGroup && d.participation) {
            const p = d.participation;
            const winMap = p.windows || { all: p.active_members };
            const totalMembers = p.total_members || 0;
            const winDefs = [
              { k: 'all', label: t('stats.range_all'), title: t('stats.window_all_time') },
              { k: '12m', label: t('stats.range_12m'), title: t('stats.window_12m') },
              { k: '3m', label: t('stats.range_3m'), title: t('stats.window_3m') },
              { k: '1m', label: t('stats.range_1m'), title: t('stats.window_1m') },
            ].filter(w => Object.prototype.hasOwnProperty.call(winMap, w.k));
            let activeWin = 'all';
            const renderParticipation = () => {
              const activeCnt = winMap[activeWin] ?? p.active_members ?? 0;
              const pct = totalMembers ? Math.round((activeCnt / totalMembers) * 100) : 0;
              const pillsHtml = winDefs.length > 1
                ? `<div class="stats-kpi-pills" role="group" aria-label="${esc(t('stats.active_members'))}">${winDefs.map(w => `<button type="button" class="stats-kpi-pill${activeWin === w.k ? ' active' : ''}" data-part-win="${w.k}" title="${esc(w.title)}" aria-pressed="${activeWin === w.k ? 'true' : 'false'}">${esc(w.label)}</button>`).join('')}</div>`
                : '';
              cards[1].innerHTML = `<div class="stats-kpi-label"><span class="stats-title-row">${esc(t('stats.active_members'))}${_infoTip(t('stats.tip_active_members'), 'left')}</span></div><div class="stats-kpi-value">${activeCnt} / ${totalMembers}</div><div class="stats-kpi-sub">${pct}% ${esc(t('stats.participation'))}</div>${pillsHtml}`;
              cards[1].querySelectorAll('[data-part-win]').forEach(btn => {
                btn.addEventListener('click', () => {
                  activeWin = btn.getAttribute('data-part-win') || 'all';
                  renderParticipation();
                });
              });
            };
            renderParticipation();
          }
          const c = d.calls || {};
          cards[3].innerHTML = c.available
            ? `<div class="stats-kpi-label">${esc(t('stats.calls_summary'))}</div><div class="stats-kpi-value">${_fmtDuration(c.total_duration_s)}</div><div class="stats-kpi-sub">${c.total.toLocaleString()} ${esc(t('stats.calls_word'))} (${c.missed_count.toLocaleString()} ${esc(t('stats.missed_word'))})</div>`
            : `<div class="stats-kpi-label"><span class="stats-title-row">${esc(t('stats.deleted_preserved'))}${_infoTip(t('stats.tip_deleted_preserved'), 'right')}</span></div><div class="stats-kpi-value">${(d.deleted_count || 0).toLocaleString()}</div><div class="stats-kpi-sub">${(d.preserved_count || 0).toLocaleString()} ${esc(t('stats.preserved_word'))}</div>`;
        }
        if (!isGroup && d.balance) {
          const bCard = body.querySelector('#cs-balance');
          const b = d.balance;
          const balTotal = b.you_count + b.them_count;
          const youPct = balTotal ? Math.round((b.you_count / balTotal) * 100) : 0;
          const themPct = balTotal ? 100 - youPct : 0;
          if (bCard) {
            const hasDivider = youPct > 0 && youPct < 100;
            bCard.innerHTML = `
              <div class="stats-card-header"><div class="stats-title-row"><h3 class="stats-card-title">${esc(t('stats.conversation_balance'))}</h3>${_infoTip(t('stats.tip_conversation_balance'), 'left')}</div><span id="cs-starters-meta" class="stats-card-meta"></span></div>
              <div class="stats-balance-track"><div class="stats-balance-you" style="width:${youPct}%"></div><div class="stats-balance-them${hasDivider ? ' has-divider' : ''}" style="width:${themPct}%"></div></div>
              <div class="stats-row-top"><span>${esc(t('common.you'))}: ${b.you_count.toLocaleString()} (${youPct}%) • ${b.you_avg_words} ${esc(t('stats.words_per_msg'))}</span><span>${esc(currentChat.display_name || '')}: ${b.them_count.toLocaleString()} (${themPct}%) • ${b.them_avg_words} ${esc(t('stats.words_per_msg'))}</span></div>`;
          }
        }
        const lbCard = body.querySelector('#cs-left-bottom');
        if (lbCard) {
          if (isGroup) {
            const users = d.most_active_users || [];
            const maxU = users.length ? Math.max(...users.map(u => u.count)) || 1 : 1;
            const delMeta = (d.deleted_count || d.preserved_count)
              ? `<span class="stats-card-meta">${(d.deleted_count || 0).toLocaleString()} ${esc(t('stats.type_deleted').toLowerCase())} • ${(d.preserved_count || 0).toLocaleString()} ${esc(t('stats.preserved_word'))}</span>`
              : '';
            lbCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.most_active_users'))}</h3>${delMeta}</div>` +
              _renderRankedList(users, (u, i) => `${i + 1}. ${esc(u.name)}`, u => `${u.count.toLocaleString()} (${u.pct}%)`, u => (u.count / maxU) * 100, false, null);
          } else {
            const c = d.calls || {};
            const _callRow = (label, count, durS, avgS, medS) => {
              const metaParts = [];
              if (durS > 0) metaParts.push(_fmtDuration(durS));
              if (avgS > 0 || medS > 0) metaParts.push(`${t('stats.avg_short')} ${_fmtDuration(avgS || 0)} • ${t('stats.median_short')} ${_fmtDuration(medS || 0)}`);
              const metaHtml = metaParts.length ? ` <span class="stats-row-muted">(${esc(metaParts.join(' • '))})</span>` : '';
              return `<div class="stats-row"><div class="stats-row-top"><span>${esc(label)}${metaHtml}</span><span class="stats-row-value">${(count || 0).toLocaleString()}</span></div></div>`;
            };
            lbCard.innerHTML = `
              <div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.calls_and_deleted'))}</h3></div>
              <div class="stats-list">
                ${_callRow(t('stats.voice_calls'), c.voice_count, c.voice_duration_s, c.voice_avg_s, c.voice_median_s)}
                ${_callRow(t('stats.video_calls'), c.video_count, c.video_duration_s, c.video_avg_s, c.video_median_s)}
                <div class="stats-row"><div class="stats-row-top"><span class="stats-title-row">${esc(t('stats.deleted_preserved'))}${_infoTip(t('stats.tip_deleted_preserved'), 'left')}</span><span class="stats-row-value">${(d.deleted_count || 0).toLocaleString()} ${esc(t('stats.type_deleted').toLowerCase())} • ${(d.preserved_count || 0).toLocaleString()} ${esc(t('stats.preserved_word'))}</span></div></div>
              </div>`;
          }
        }
        const rbCard = body.querySelector('#cs-right-bottom');
        if (rbCard) {
          const allMix = d.media_mix || [];
          const hasText = allMix.some(m => m.media_type === 'text');
          const hasNonText = allMix.some(m => m.media_type !== 'text');
          let mediaOnly = false;
          const renderMix = () => {
            const mix = mediaOnly ? allMix.filter(m => m.media_type !== 'text') : allMix;
            const totalCnt = mix.reduce((s, m) => s + (m.count || 0), 0) || 1;
            const maxM = mix.length ? Math.max(...mix.map(m => m.count)) || 1 : 1;
            const toggleHtml = (hasText && hasNonText)
              ? `<div class="stats-kpi-pills" role="group" aria-label="${esc(t('stats.media_mix'))}">` +
                `<button type="button" class="stats-kpi-pill${!mediaOnly ? ' active' : ''}" data-mix-mode="all">${esc(t('stats.range_all'))}</button>` +
                `<button type="button" class="stats-kpi-pill${mediaOnly ? ' active' : ''}" data-mix-mode="media">${esc(t('stats.media_only'))}</button>` +
                `</div>`
              : '';
            rbCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.media_mix'))}</h3>${toggleHtml}</div>` +
              _renderRankedList(
                mix,
                m => esc(_fmtMediaLabel(m.media_type)),
                m => `${m.count.toLocaleString()} (${Math.round((m.count / totalCnt) * 100)}%)`,
                m => (m.count / maxM) * 100,
                true,
                null
              );
            rbCard.querySelectorAll('[data-mix-mode]').forEach(btn => {
              btn.addEventListener('click', () => {
                mediaOnly = btn.getAttribute('data-mix-mode') === 'media';
                renderMix();
              });
            });
          };
          renderMix();
        }
        if (isGroup && d.top_replied_users && d.top_replied_users.length > 0) {
          const repCard = body.querySelector('#cs-replied');
          if (repCard) {
            const reps = d.top_replied_users;
            const maxR = Math.max(...reps.map(u => u.count)) || 1;
            repCard.style.display = 'flex';
            repCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.most_replied_users'))}</h3></div>` +
              _renderRankedList(reps, (u, i) => `${i + 1}. ${esc(u.name)}`, u => u.count.toLocaleString(), u => (u.count / maxR) * 100, true, null);
          }
        }
        const vcCard = body.querySelector('#cs-voice');
        if (vcCard && !isGroup && d.voice_breakdown) {
          const vb = d.voice_breakdown;
          const you = vb.you || { count: 0, total_s: 0, avg_s: 0, median_s: 0 };
          const them = vb.them || { count: 0, total_s: 0, avg_s: 0, median_s: 0 };
          const totCnt = you.count + them.count;
          if (totCnt > 0) {
            const themName = currentChat.display_name || '';
            const youPct = Math.round((you.count / totCnt) * 100);
            const hasDiv = youPct > 0 && youPct < 100;
            const maxAvg = Math.max(you.avg_s, them.avg_s) || 1;
            const maxMed = Math.max(you.median_s, them.median_s) || 1;
            const cmpRow = (label, youVal, themVal, maxVal) => `
              <div class="stats-voice-cmp-row">
                <div class="stats-voice-cmp-label">${esc(label)}</div>
                <div class="stats-voice-cmp-bars">
                  <div class="stats-voice-cmp-line"><span class="stats-voice-cmp-who">${esc(t('common.you'))}</span><div class="stats-voice-cmp-track"><div class="stats-bar-fill" style="width:${Math.round((youVal / maxVal) * 100)}%"></div></div><span class="stats-voice-cmp-val">${_fmtDuration(youVal)}</span></div>
                  <div class="stats-voice-cmp-line"><span class="stats-voice-cmp-who">${esc(themName)}</span><div class="stats-voice-cmp-track"><div class="stats-bar-fill is-alt" style="width:${Math.round((themVal / maxVal) * 100)}%"></div></div><span class="stats-voice-cmp-val">${_fmtDuration(themVal)}</span></div>
                </div>
              </div>`;
            vcCard.style.display = 'flex';
            vcCard.innerHTML = `
              <div class="stats-card-header">
                <h3 class="stats-card-title">${esc(t('stats.voice_notes_title'))}</h3>
                <span class="stats-card-meta">${totCnt.toLocaleString()} • ${_fmtDuration(you.total_s + them.total_s)}</span>
              </div>
              <div class="stats-balance-track"><div class="stats-balance-you" style="width:${youPct}%"></div><div class="stats-balance-them${hasDiv ? ' has-divider' : ''}" style="width:${100 - youPct}%"></div></div>
              <div class="stats-row-top"><span>${esc(t('common.you'))}: ${you.count.toLocaleString()} (${youPct}%)</span><span>${esc(themName)}: ${them.count.toLocaleString()} (${100 - youPct}%)</span></div>
              <div class="stats-voice-cols">
                <div class="stats-voice-side">
                  <div class="stats-voice-side-hdr"><span class="stats-legend-swatch is-dm"></span><span>${esc(t('common.you'))}</span></div>
                  <div class="stats-voice-side-count">${you.count.toLocaleString()} ${esc(t('stats.sent_word'))}</div>
                  <div class="stats-voice-side-meta">${_fmtDuration(you.total_s)} • ${esc(t('stats.avg_short'))} ${_fmtDuration(you.avg_s)} • ${esc(t('stats.median_short'))} ${_fmtDuration(you.median_s)}</div>
                </div>
                <div class="stats-voice-side">
                  <div class="stats-voice-side-hdr"><span class="stats-legend-swatch is-grp"></span><span>${esc(themName)}</span></div>
                  <div class="stats-voice-side-count">${them.count.toLocaleString()} ${esc(t('stats.received_word'))}</div>
                  <div class="stats-voice-side-meta">${_fmtDuration(them.total_s)} • ${esc(t('stats.avg_short'))} ${_fmtDuration(them.avg_s)} • ${esc(t('stats.median_short'))} ${_fmtDuration(them.median_s)}</div>
                </div>
              </div>
              <div class="stats-voice-compare">${cmpRow(t('stats.avg_label'), you.avg_s, them.avg_s, maxAvg)}${cmpRow(t('stats.median_label'), you.median_s, them.median_s, maxMed)}</div>`;
          }
        } else if (vcCard && isGroup && (d.voice_duration_s || 0) > 0) {
          const audioItem = (d.media_mix || []).find(m => m.media_type === 'audio');
          const audioCnt = audioItem ? audioItem.count : 0;
          vcCard.style.display = 'flex';
          vcCard.innerHTML = `
            <div class="stats-card-header">
              <h3 class="stats-card-title">${esc(t('stats.voice_notes_title'))}</h3>
              <span class="stats-card-meta">${audioCnt ? `${audioCnt.toLocaleString()} • ` : ''}${_fmtDuration(d.voice_duration_s)}</span>
            </div>
            <div class="stats-row-top">
              <span>${esc(t('stats.avg_label'))}: ${_fmtDuration(d.voice_avg_s || 0)}</span>
              <span>${esc(t('stats.median_label'))}: ${_fmtDuration(d.voice_median_s || 0)}</span>
            </div>`;
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        const kpis = body.querySelector('#cs-kpis');
        if (kpis) {
          _setCardError(kpis.firstElementChild, t('stats.total_messages'), loadOverview);
          if (kpis.children[3]) _setCardError(kpis.children[3], t('stats.calls_summary'), loadOverview);
        }
        if (!isGroup) _setCardError(body.querySelector('#cs-balance'), t('stats.conversation_balance'), loadOverview);
        _setCardError(body.querySelector('#cs-left-bottom'), isGroup ? t('stats.most_active_users') : t('stats.calls_summary'), loadOverview);
        _setCardError(body.querySelector('#cs-right-bottom'), t('stats.media_mix'), loadOverview);
      }
    };

    const loadTimeline = async () => {
      try {
        const res = await fetch(`${API}/chat-stats/${chatIdEnc}/timeline${qs}`);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;

        if (!isGroup) {
          const kpis = body.querySelector('#cs-kpis');
          if (kpis && kpis.children[1]) {
            const pk = d.peak_day ? `${d.peak_day.date} (${d.peak_day.count})` : '—';
            kpis.children[1].innerHTML = `<div class="stats-kpi-label">${esc(t('stats.longest_streak'))}</div><div class="stats-kpi-value">${(d.longest_streak_days || 0)} ${esc(t('stats.days_word'))}</div><div class="stats-kpi-sub">${esc(t('stats.peak_day'))}: ${esc(pk)}</div>`;
          }
          const sm = body.querySelector('#cs-starters-meta');
          if (sm && d.starters) {
            const totS = d.starters.you_starts + d.starters.them_starts;
            const yPct = totS ? Math.round((d.starters.you_starts / totS) * 100) : 0;
            const tPct = totS ? 100 - yPct : 0;
            const themName = (currentChat && currentChat.display_name) ? `${currentChat.display_name} ` : '';
            sm.innerHTML = `<span class="stats-title-row">${esc(`${t('stats.starters')}: ${t('common.you')} ${yPct}% / ${themName}${tPct}%`)}${_infoTip(t('stats.tip_starters'), 'right')}</span>`;
          }
        }
        const tlCard = body.querySelector('#cs-timeline');
        if (tlCard) {
          const rawMonths = d.monthly || [];
          const streakMeta = (isGroup && d.longest_streak_days)
            ? `${t('stats.longest_streak')}: ${d.longest_streak_days} ${t('stats.days_word')}`
            : '';
          const peakMeta = d.peak_day ? `${t('stats.peak_day')}: ${d.peak_day.date} (${d.peak_day.count})` : '';
          const pkMeta = [streakMeta, peakMeta].filter(Boolean).join(' • ');
          if (!rawMonths.length) {
            tlCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.activity_over_time'))}</h3><span class="stats-card-meta">${esc(pkMeta)}</span></div><div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
          } else {
            const countsMap = new Map(rawMonths.map(m => [m.month, Number(m.count || 0)]));
            const firstYm = rawMonths[0].month;
            const lastYm = rawMonths[rawMonths.length - 1].month;
            const allMonths = [];
            let [cy, cm] = firstYm.split('-').map(Number);
            const [ey, em] = lastYm.split('-').map(Number);
            while (cy < ey || (cy === ey && cm <= em)) {
              const ym = `${cy}-${String(cm).padStart(2, '0')}`;
              allMonths.push({ month: ym, count: countsMap.get(ym) || 0 });
              cm += 1;
              if (cm > 12) { cm = 1; cy += 1; }
            }
            const activeLang = (typeof getActiveLang === 'function') ? getActiveLang() : undefined;
            const fmtMonthShort = new Intl.DateTimeFormat(activeLang, { month: 'short', year: '2-digit' });
            const fmtMonthLong = new Intl.DateTimeFormat(activeLang, { month: 'long', year: 'numeric' });
            let rangeKey = 'all';
            let groupMode = 'auto';
            let fromYm = firstYm;
            let toYm = lastYm;

            const _shiftYm = (ym, deltaMonths) => {
              const [y, m] = ym.split('-').map(Number);
              const total = y * 12 + (m - 1) + deltaMonths;
              const ny = Math.floor(total / 12);
              const nm = (total % 12) + 1;
              return `${ny}-${String(nm).padStart(2, '0')}`;
            };

            const _renderTl = () => {
              const slice = allMonths.filter(m => m.month >= fromYm && m.month <= toYm);
              const effGroup = groupMode === 'auto'
                ? (slice.length <= 24 ? 'month' : (slice.length <= 48 ? 'quarter' : 'year'))
                : groupMode;
              let buckets = [];
              if (effGroup === 'month') {
                buckets = slice.map(m => {
                  const [y, mo] = m.month.split('-').map(Number);
                  const dt = new Date(y, mo - 1, 1);
                  return { label: fmtMonthShort.format(dt), title: fmtMonthLong.format(dt), count: m.count, wide: true };
                });
              } else if (effGroup === 'quarter') {
                const qMap = new Map();
                slice.forEach(m => {
                  const [y, mo] = m.month.split('-').map(Number);
                  const q = Math.floor((mo - 1) / 3) + 1;
                  const k = `${y}-Q${q}`;
                  if (!qMap.has(k)) qMap.set(k, { label: `Q${q} '${String(y).slice(2)}`, title: `Q${q} ${y}`, count: 0, wide: true });
                  qMap.get(k).count += m.count;
                });
                buckets = Array.from(qMap.values());
              } else {
                const yMap = new Map();
                slice.forEach(m => {
                  const y = m.month.slice(0, 4);
                  if (!yMap.has(y)) yMap.set(y, { label: y, title: y, count: 0, wide: false });
                  yMap.get(y).count += m.count;
                });
                buckets = Array.from(yMap.values());
              }
              const maxB = buckets.length ? Math.max(...buckets.map(b => b.count)) || 1 : 1;
              const barsHtml = buckets.length
                ? `<div class="stats-vchart-scroll"><div class="stats-vchart">${buckets.map(b => {
                    const barH = b.count > 0 ? Math.max(2, Math.round((b.count / maxB) * 105)) : 0;
                    const ariaLabel = `${b.title}: ${b.count.toLocaleString()} ${t('stats.msgs_short')}`;
                    return `<div class="stats-vcol${b.wide ? ' is-wide' : ''}" tabindex="0" data-period="${esc(b.title)}" data-total="${b.count}" aria-label="${esc(ariaLabel)}"><div class="stats-vbar-wrap"><div class="stats-vbar-dm" style="height:${barH}px"></div></div><span class="stats-vlabel">${esc(b.label)}</span></div>`;
                  }).join('')}</div></div>`
                : `<div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
              const presets = [
                { k: '6m', label: t('stats.range_6m'), minLen: 7 },
                { k: '1y', label: t('stats.range_1y'), minLen: 13 },
                { k: '2y', label: t('stats.range_2y'), minLen: 25 },
                { k: '5y', label: t('stats.range_5y'), minLen: 61 },
                { k: 'all', label: t('stats.range_all'), minLen: 0 },
              ].filter(p => allMonths.length >= p.minLen);
              const pillsHtml = presets.map(p => `<button type="button" class="stats-tl-pill${rangeKey === p.k ? ' active' : ''}" data-tl-range="${p.k}">${esc(p.label)}</button>`).join('');
              tlCard.innerHTML = `
                <div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.activity_over_time'))}</h3><span class="stats-card-meta">${esc(pkMeta)}</span></div>
                <div class="stats-tl-controls">
                  <div class="stats-tl-pills">${pillsHtml}</div>
                  <div class="stats-tl-right">
                    <input type="month" class="stats-tl-date" id="cs-tl-from" value="${esc(fromYm)}" min="${esc(firstYm)}" max="${esc(toYm)}" aria-label="${esc(t('stats.date_from'))}">
                    <input type="month" class="stats-tl-date" id="cs-tl-to" value="${esc(toYm)}" min="${esc(fromYm)}" max="${esc(lastYm)}" aria-label="${esc(t('stats.date_to'))}">
                    <select id="cs-tl-group" class="stats-select" aria-label="Group by">
                      <option value="auto"${groupMode === 'auto' ? ' selected' : ''}>${esc(t('stats.group_auto'))}</option>
                      <option value="month"${groupMode === 'month' ? ' selected' : ''}>${esc(t('stats.group_month'))}</option>
                      <option value="quarter"${groupMode === 'quarter' ? ' selected' : ''}>${esc(t('stats.group_quarter'))}</option>
                      <option value="year"${groupMode === 'year' ? ' selected' : ''}>${esc(t('stats.group_year'))}</option>
                    </select>
                  </div>
                </div>${barsHtml}`;
              tlCard.querySelectorAll('[data-tl-range]').forEach(btn => {
                btn.addEventListener('click', () => {
                  rangeKey = btn.getAttribute('data-tl-range');
                  toYm = lastYm;
                  const backMap = { '6m': -5, '1y': -11, '2y': -23, '5y': -59 };
                  if (rangeKey === 'all') {
                    fromYm = firstYm;
                  } else {
                    const cand = _shiftYm(lastYm, backMap[rangeKey] || 0);
                    fromYm = cand < firstYm ? firstYm : cand;
                  }
                  _renderTl();
                });
              });
              tlCard.querySelector('#cs-tl-from')?.addEventListener('change', e => {
                if (e.target.value) {
                  fromYm = e.target.value;
                  if (fromYm < firstYm) fromYm = firstYm;
                  if (toYm && fromYm > toYm) toYm = fromYm;
                  rangeKey = 'custom';
                  _renderTl();
                }
              });
              tlCard.querySelector('#cs-tl-to')?.addEventListener('change', e => {
                if (e.target.value) {
                  toYm = e.target.value;
                  if (toYm > lastYm) toYm = lastYm;
                  if (fromYm && toYm < fromYm) fromYm = toYm;
                  rangeKey = 'custom';
                  _renderTl();
                }
              });
              tlCard.querySelector('#cs-tl-group')?.addEventListener('change', e => {
                groupMode = e.target.value;
                _renderTl();
              });
              _hideChartTooltip();
              _bindVchartTooltips(tlCard, col => {
                const period = col.getAttribute('data-period') || '';
                const total = Number(col.getAttribute('data-total') || 0);
                return `<div class="stats-ct-title">${esc(period)}</div>`
                  + `<div class="stats-ct-total">${total.toLocaleString()} ${esc(t('stats.msgs_short'))}</div>`;
              });
            };
            _renderTl();
          }
        }
        const hmCard = body.querySelector('#cs-heatmap');
        if (hmCard) {
          const hmLegend = `<span class="stats-hm-legend"><span>${esc(t('stats.less'))}</span><span class="stats-hm-legend-cell" style="opacity:0.08"></span><span class="stats-hm-legend-cell" style="opacity:0.35"></span><span class="stats-hm-legend-cell" style="opacity:0.65"></span><span class="stats-hm-legend-cell" style="opacity:1"></span><span>${esc(t('stats.more'))}</span></span>`;
          hmCard.innerHTML = `<div class="stats-card-header"><div class="stats-title-row"><h3 class="stats-card-title">${esc(t('stats.activity_heatmap'))}</h3>${_infoTip(t('stats.tip_heatmap'), 'left')}</div>${hmLegend}</div>${_renderHeatmapHtml(d.heatmap)}`;
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        const kpis = body.querySelector('#cs-kpis');
        if (!isGroup && kpis && kpis.children[1]) {
          _setCardError(kpis.children[1], t('stats.longest_streak'), loadTimeline);
        }
        _setCardError(body.querySelector('#cs-timeline'), t('stats.activity_over_time'), loadTimeline);
        _setCardError(body.querySelector('#cs-heatmap'), t('stats.activity_heatmap'), loadTimeline);
      }
    };

    const loadStorage = async () => {
      try {
        const res = await fetch(`${API}/chat-stats/${chatIdEnc}/storage${qs}`);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;
        const kpis = body.querySelector('#cs-kpis');
        if (kpis && kpis.children[2]) {
          const expectedBytes = typeof d.expected_bytes === 'number' ? d.expected_bytes : (d.total_bytes || 0);
          const hasArchived = typeof d.archived_bytes === 'number' && expectedBytes > 0;
          const valueHtml = hasArchived
            ? `${_fmtBytes(d.archived_bytes)} <span class="stats-kpi-of">/ ${_fmtBytes(expectedBytes)}</span>`
            : _fmtBytes(expectedBytes);
          const missingPart = typeof d.missing_files === 'number' ? ` • ${d.missing_files.toLocaleString()} ${esc(t('stats.missing_word'))}` : '';
          kpis.children[2].innerHTML = `<div class="stats-kpi-label"><span class="stats-title-row">${esc(t('stats.chat_storage'))}${_infoTip(t('stats.tip_chat_storage'), 'left')}</span></div><div class="stats-kpi-value">${valueHtml}</div><div class="stats-kpi-sub">${(d.total_files || 0).toLocaleString()} ${esc(t('stats.media_files_short'))}${missingPart}</div>`;
        }
        const stgRow = body.querySelector('#cs-storage-row');
        const stgTypes = body.querySelector('#cs-storage-types');
        const stgContrib = body.querySelector('#cs-storage-contributors');
        const byType = d.by_media_type || [];
        const contribs = d.top_contributors || [];
        if (stgRow && (byType.length > 0 || (isGroup && contribs.length > 0))) {
          stgRow.style.display = 'grid';
          if (stgTypes) {
            const maxB = byType.length ? Math.max(...byType.map(x => x.bytes)) || 1 : 1;
            stgTypes.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.storage_by_type'))}</h3></div>` +
              _renderRankedList(byType, x => `${esc(_fmtMediaLabel(x.media_type))} <span class="stats-row-muted">(${x.count.toLocaleString()})</span>`, x => _fmtBytes(x.bytes), x => (x.bytes / maxB) * 100, false, null);
          }
          if (stgContrib && isGroup) {
            if (contribs.length > 0) {
              const maxC = Math.max(...contribs.map(c => c.bytes)) || 1;
              stgContrib.style.display = 'flex';
              stgContrib.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.top_media_contributors'))}</h3></div>` +
                _renderRankedList(contribs, (c, i) => `${i + 1}. ${esc(c.name)} <span class="stats-row-muted">(${c.file_count.toLocaleString()} ${esc(t('stats.files_short'))})</span>`, c => _fmtBytes(c.bytes), c => (c.bytes / maxC) * 100, true, null);
            } else {
              stgContrib.style.display = 'none';
            }
          }
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        const kpis = body.querySelector('#cs-kpis');
        if (kpis && kpis.children[2]) _setCardError(kpis.children[2], t('stats.chat_storage'), loadStorage);
      }
    };

    loadOverview(); loadTimeline(); loadStorage();
  }


  document.getElementById('chat-stats-btn')?.addEventListener('click', openChatStats);
  document.getElementById('chat-stats-close-btn')?.addEventListener('click', closeChatStats);
  document.getElementById('chat-stats-back-btn')?.addEventListener('click', closeChatStats);

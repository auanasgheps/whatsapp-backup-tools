  // ---- Global Statistics ----------------------------------------------------

  function _renderGlobalShell(body) {
    body.innerHTML = `
      <div id="gs-empty-state" class="stats-empty-state" style="display:none;">
        <div class="stats-empty-state-title">${esc(t('stats.sections_all_hidden'))}</div>
        <div class="stats-empty-state-hint">${esc(t('stats.sections_all_hidden_hint'))}</div>
        <button type="button" id="gs-empty-show-all-btn" class="stats-retry-btn stats-empty-show-all-btn">${esc(t('stats.sections_show_all'))}</button>
      </div>
      <div id="gs-kpis" class="stats-kpi-grid">
        <div id="gs-kpi-messages" class="stats-card">${_cardSkeleton(t('stats.total_messages'), 2)}</div>
        <div id="gs-kpi-storage" class="stats-card">${_cardSkeleton(t('stats.unique_storage'), 2)}</div>
        <div id="gs-kpi-media" class="stats-card">${_cardSkeleton(t('stats.media_files'), 2)}</div>
        <div id="gs-kpi-calls" class="stats-card">${_cardSkeleton(t('stats.total_calls'), 2)}</div>
      </div>
      <div class="stats-grid-2">
        <div id="gs-yearly" class="stats-card">${_cardSkeleton(t('stats.yearly_volume'), 4)}</div>
        <div id="gs-media-types" class="stats-card">${_cardSkeleton(t('stats.storage_by_type'), 4)}</div>
      </div>
      <div class="stats-grid-2">
        <div id="gs-top-chats" class="stats-card">${_cardSkeleton(t('stats.top_chats'), 5)}</div>
        <div id="gs-group-users" class="stats-card">${_cardSkeleton(t('stats.most_active_group_users'), 5)}</div>
      </div>
      <div class="stats-grid-2">
        <div id="gs-largest-groups" class="stats-card">${_cardSkeleton(t('stats.largest_groups'), 4)}</div>
        <div id="gs-heaviest-files" class="stats-card">${_cardSkeleton(t('stats.heaviest_files'), 4)}</div>
      </div>
      <div class="stats-grid-2">
        <div id="gs-media-share" class="stats-card">${_cardSkeleton(t('stats.media_share_title'), 4)}</div>
        <div id="gs-top-contacts" class="stats-card">${_cardSkeleton(t('stats.most_active_contacts'), 4)}</div>
      </div>
      <div id="gs-preserved-chats" class="stats-card" style="display:none;"></div>`;
    body.querySelector('#gs-empty-show-all-btn')?.addEventListener('click', showAllGlobalStats);
    _applyGlobalStatsLayout();
  }

  function _renderGlobalTopChatsCard() {
    const card = document.querySelector('#gs-top-chats');
    if (!card || !_globalActivityData) return;
    const selectEl = card.querySelector('#gs-chat-metric-select');
    const metric = selectEl ? selectEl.value : 'messages';
    const rows = metric === 'messages'
      ? (_globalActivityData.top_chats_messages || [])
      : (metric === 'span' ? (_globalActivityData.top_chats_span || []) : (_globalActivityData._heaviest_chats || []));
    const valOf = r => metric === 'messages' ? r.count : (metric === 'span' ? r.span_days : r.bytes);
    const maxVal = rows.length ? Math.max(...rows.map(valOf)) || 1 : 1;
    let bodyHtml;
    if (metric === 'storage' && _storageEndpointStatus === 'loading') {
      bodyHtml = `<div class="stats-empty-note">${esc(t('common.loading'))}</div>`;
    } else if (metric === 'storage' && _storageEndpointStatus === 'error') {
      bodyHtml = `<div class="stats-error-box"><span>${esc(t('stats.load_failed'))}</span><button type="button" class="stats-retry-btn" id="gs-top-chats-storage-retry">${esc(t('stats.retry'))}</button></div>`;
    } else {
      bodyHtml = _renderRankedList(
        rows,
        (r, i) => `${i + 1}. ${esc(r.name)} <span class="stats-row-muted">[${esc(r.chat_type === 'group' ? t('stats.group_tag') : '1:1')}]</span>`,
        r => metric === 'messages' ? r.count.toLocaleString() : (metric === 'span' ? `${r.span_days.toLocaleString()}d (${r.active_days.toLocaleString()} ${t('stats.active_days_short')})` : _fmtBytes(r.bytes)),
        r => (valOf(r) / maxVal) * 100,
        false,
        r => `data-jump-chat="${esc(r.chat_id)}" data-jump-type="${esc(r.chat_type)}"`
      );
    }
    const topTip = metric === 'span'
      ? t('stats.tip_top_chats_span')
      : (metric === 'storage' ? t('stats.tip_top_chats_storage') : t('stats.tip_top_chats_msgs'));
    card.innerHTML = `
      <div class="stats-card-header">
        <div class="stats-title-row"><h3 class="stats-card-title">${esc(t('stats.top_chats'))}</h3>${_infoTip(topTip, 'left')}</div>
        <select id="gs-chat-metric-select" class="stats-select" aria-label="${esc(t('stats.top_chats'))}">
          <option value="messages"${metric === 'messages' ? ' selected' : ''}>${esc(t('stats.metric_messages'))}</option>
          <option value="storage"${metric === 'storage' ? ' selected' : ''}>${esc(t('stats.metric_storage'))}</option>
          <option value="span"${metric === 'span' ? ' selected' : ''}>${esc(t('stats.metric_span'))}</option>
        </select>
      </div>${bodyHtml}`;
    card.querySelector('#gs-chat-metric-select').addEventListener('change', e => {
      if (e.target.value === 'storage' && _globalStatsLoaders && !_loadedGlobalEndpoints.has('storage')) {
        _loadedGlobalEndpoints.add('storage');
        _storageEndpointStatus = 'loading';
        _globalStatsLoaders.storage();
      }
      _renderGlobalTopChatsCard();
    });
    card.querySelector('#gs-top-chats-storage-retry')?.addEventListener('click', () => {
      if (_globalStatsLoaders && !_loadedGlobalEndpoints.has('storage')) {
        _loadedGlobalEndpoints.add('storage');
        _storageEndpointStatus = 'loading';
        _renderGlobalTopChatsCard();
        _globalStatsLoaders.storage();
      }
    });
    _bindStatsClicks(card);
  }

  function _renderGlobalLargestGroupsCard() {
    const lgCard = document.querySelector('#gs-largest-groups');
    if (!lgCard || !_globalActivityData) return;
    const toggle = lgCard.querySelector('#gs-largest-groups-communities-toggle');
    const includeCommunities = toggle ? toggle.checked : true;
    const lgs = includeCommunities
      ? (_globalActivityData.largest_groups || [])
      : (_globalActivityData.largest_groups_no_communities || []);
    const maxP = lgs.length ? Math.max(...lgs.map(g => g.participant_count)) || 1 : 1;
    lgCard.innerHTML =
      `<div class="stats-card-header">` +
        `<div>` +
          `<div class="stats-title-row"><h3 class="stats-card-title">${esc(t('stats.largest_groups'))}</h3>${_infoTip(t('stats.tip_largest_groups'), 'left')}</div>` +
          `<span class="stats-card-meta">${esc(t('stats.members_active_senders'))}</span>` +
        `</div>` +
        `<label class="stats-toggle-label">` +
          `<input type="checkbox" id="gs-largest-groups-communities-toggle"${includeCommunities ? ' checked' : ''}>` +
          `<span>${esc(t('stats.include_communities'))}</span>` +
        `</label>` +
      `</div>` +
      _renderRankedList(
        lgs,
        (g, i) => `${i + 1}. ${esc(g.name)}`,
        g => `${g.participant_count} (${g.active_count} ${t('stats.active_word')})`,
        g => (g.participant_count / maxP) * 100,
        true,
        g => `data-jump-chat="${esc(g.chat_id)}" data-jump-type="group"`
      );
    lgCard.querySelector('#gs-largest-groups-communities-toggle').addEventListener('change', _renderGlobalLargestGroupsCard);
    _bindStatsClicks(lgCard);
  }

  async function openGlobalStats() {
    const pane = document.getElementById('pane-global-stats');
    const body = document.getElementById('global-stats-body');
    const sub = document.getElementById('global-stats-subtitle');
    const btn = document.getElementById('global-stats-btn');
    if (!pane || !body) return;

    if (pane.style.display === 'flex') {
      closeGlobalStats();
      if (typeof phoneLayout !== 'undefined' && phoneLayout.matches) closeDetailPane();
      return;
    }

    if (typeof closeContactsPane === 'function') closeContactsPane();
    closeChatStats();
    _hideChatSurfaceForStats();
    showDetailPane();
    pane.style.display = 'flex';
    if (btn) btn.classList.add('active');
    if (sub) sub.textContent = t('common.loading');
    _renderGlobalShell(body);

    const gen = ++_statsRequestGen;
    const includeArchived = document.getElementById('global-stats-archived-toggle')?.checked !== false ? '1' : '0';
    const qs = '?include_archived=' + includeArchived;
    _globalActivityData = {};
    _loadedGlobalEndpoints = new Set();
    _storageEndpointStatus = 'idle';
    let mediaSubBase = null;
    // Populated opportunistically when /global-stats/storage runs; intentionally
    // omitted when all storage cards are hidden to avoid running the heavier scan.
    let missingFiles = null;

    const _updateMediaCardSub = () => {
      const subEl = body.querySelector('#gs-kpi-media .stats-kpi-sub');
      if (!subEl || mediaSubBase === null) return;
      const missingPart = typeof missingFiles === 'number'
        ? ` • ${missingFiles.toLocaleString()} ${t('stats.missing_word')}`
        : '';
      subEl.textContent = mediaSubBase + missingPart;
    };

    const loadOverview = async () => {
      try {
        const res = await fetch(API + '/global-stats/overview' + qs);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;
        if (sub) {
          const span = _fmtDateRange(d.min_ts_ms, d.max_ts_ms);
          sub.textContent = (span ? span + ' • ' : '') + d.total_chats.toLocaleString() + ' ' + t('stats.chats_label') + ` (${d.dm_chats.toLocaleString()} ${t('stats.dm_chats_label')} • ${d.group_chats.toLocaleString()} ${t('stats.groups_label')})`;
        }
        const dmPct = d.total_messages ? Math.round((d.dm_messages / d.total_messages) * 100) : 0;
        const grpPct = d.total_messages ? 100 - dmPct : 0;
        const mediaPct = d.total_messages ? Math.round((d.media_files / d.total_messages) * 100) : 0;
        const msgCard = body.querySelector('#gs-kpi-messages');
        if (msgCard) {
          msgCard.innerHTML = `<div class="stats-kpi-label">${esc(t('stats.total_messages'))}</div><div class="stats-kpi-value">${d.total_messages.toLocaleString()}</div><div class="stats-kpi-sub">${dmPct}% ${esc(t('stats.dm_chats_label'))} • ${grpPct}% ${esc(t('stats.groups_label'))}</div>`;
        }
        mediaSubBase = `${mediaPct}% ${t('stats.of_messages')}`;
        const mediaCard = body.querySelector('#gs-kpi-media');
        if (mediaCard) {
          mediaCard.innerHTML = `<div class="stats-kpi-label"><span class="stats-title-row">${esc(t('stats.media_files'))}${_infoTip(t('stats.tip_media_files'), 'left')}</span></div><div class="stats-kpi-value">${d.media_files.toLocaleString()}</div><div class="stats-kpi-sub"></div>`;
          _updateMediaCardSub();
        }
        const c = d.calls || {};
        const callsCard = body.querySelector('#gs-kpi-calls');
        if (callsCard) {
          callsCard.innerHTML = c.available
            ? `<div class="stats-kpi-label">${esc(t('stats.total_calls'))}</div><div class="stats-kpi-value">${_fmtDuration(c.total_duration_s)}</div><div class="stats-kpi-sub">${c.total.toLocaleString()} ${esc(t('stats.calls_word'))} (${(c.voice_count || 0).toLocaleString()} ${esc(t('stats.voice_short'))} • ${(c.video_count || 0).toLocaleString()} ${esc(t('stats.video_short'))} • ${c.missed_count.toLocaleString()} ${esc(t('stats.missed_word'))})</div>`
            : `<div class="stats-kpi-label">${esc(t('stats.total_calls'))}</div><div class="stats-kpi-value">—</div><div class="stats-kpi-sub">${esc(t('stats.no_call_history'))}</div>`;
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        _loadedGlobalEndpoints.delete('overview');
        if (sub) sub.textContent = '';
        _setCardError(body.querySelector('#gs-kpi-messages'), t('stats.total_messages'), loadOverview);
        _setCardError(body.querySelector('#gs-kpi-media'), t('stats.media_files'), loadOverview);
        _setCardError(body.querySelector('#gs-kpi-calls'), t('stats.total_calls'), loadOverview);
      }
    };

    const loadActivity = async () => {
      try {
        const res = await fetch(API + '/global-stats/activity' + qs);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;
        _globalActivityData = Object.assign(_globalActivityData || {}, d);

        const yCard = body.querySelector('#gs-yearly');
        if (yCard) {
          const yrs = d.yearly || [];
          const maxY = yrs.length ? Math.max(...yrs.map(y => y.dm_count + y.group_count)) || 1 : 1;
          const barsHtml = yrs.length
            ? `<div class="stats-vchart-scroll"><div class="stats-vchart">${yrs.map(y => {
                const dm = Number(y.dm_count || 0);
                const grp = Number(y.group_count || 0);
                const total = dm + grp;
                let dmH = dm > 0 ? Math.max(2, Math.round((dm / maxY) * 105)) : 0;
                let grpH = grp > 0 ? Math.max(2, Math.round((grp / maxY) * 105)) : 0;
                if (dmH + grpH > 105) {
                  const excess = (dmH + grpH) - 105;
                  if (dmH >= grpH) dmH = Math.max(2, dmH - excess);
                  else grpH = Math.max(2, grpH - excess);
                }
                const hasDivider = grpH > 0 && dmH > 0;
                const ariaLabel = `${y.year}: ${total.toLocaleString()} ${t('stats.msgs_short')} (${t('stats.dm_chats_label')}: ${dm.toLocaleString()}, ${t('stats.group_tag')}: ${grp.toLocaleString()})`;
                return `<div class="stats-vcol" tabindex="0" data-period="${esc(y.year)}" data-total="${total}" data-dm="${dm}" data-grp="${grp}" aria-label="${esc(ariaLabel)}"><div class="stats-vbar-wrap"><div class="stats-vbar-grp" style="height:${grpH}px"></div><div class="stats-vbar-dm${hasDivider ? ' has-divider' : ''}" style="height:${dmH}px"></div></div><span class="stats-vlabel">${esc(y.year)}</span></div>`;
              }).join('')}</div></div>`
            : `<div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
          yCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.yearly_volume'))}</h3><span class="stats-legend"><span class="stats-legend-item"><span class="stats-legend-swatch is-dm"></span>${esc(t('stats.dm_chats_label'))}</span><span class="stats-legend-item"><span class="stats-legend-swatch is-grp"></span>${esc(t('stats.group_tag'))}</span></span></div>${barsHtml}`;
          _bindVchartTooltips(yCard, col => {
            const period = col.getAttribute('data-period') || '';
            const total = Number(col.getAttribute('data-total') || 0);
            const dm = Number(col.getAttribute('data-dm') || 0);
            const grp = Number(col.getAttribute('data-grp') || 0);
            const dmPct = total > 0 ? Math.round((dm / total) * 100) : 0;
            const grpPct = total > 0 ? 100 - dmPct : 0;
            return `<div class="stats-ct-title">${esc(period)}</div>`
              + `<div class="stats-ct-total">${total.toLocaleString()} ${esc(t('stats.msgs_short'))}</div>`
              + `<div class="stats-ct-row"><span class="stats-legend-swatch is-dm"></span><span class="stats-ct-label">${esc(t('stats.dm_chats_label'))}</span><span class="stats-ct-val">${dm.toLocaleString()} (${dmPct}%)</span></div>`
              + `<div class="stats-ct-row"><span class="stats-legend-swatch is-grp"></span><span class="stats-ct-label">${esc(t('stats.group_tag'))}</span><span class="stats-ct-val">${grp.toLocaleString()} (${grpPct}%)</span></div>`;
          });
        }
        _renderGlobalTopChatsCard();
        _renderGlobalLargestGroupsCard();
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        _loadedGlobalEndpoints.delete('activity');
        _setCardError(body.querySelector('#gs-yearly'), t('stats.yearly_volume'), loadActivity);
        _setCardError(body.querySelector('#gs-top-chats'), t('stats.top_chats'), loadActivity);
        _setCardError(body.querySelector('#gs-largest-groups'), t('stats.largest_groups'), loadActivity);
      }
    };

    const loadUsers = async () => {
      try {
        const res = await fetch(API + '/global-stats/users' + qs);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;

        const guCard = body.querySelector('#gs-group-users');
        if (guCard) {
          const users = d.most_active_group_users || [];
          const maxU = users.length ? Math.max(...users.map(u => u.message_count)) || 1 : 1;
          guCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.most_active_group_users'))}</h3><span class="stats-card-meta">${esc(t('stats.msgs_across_groups'))}</span></div>` +
            _renderRankedList(users, (u, i) => `${i + 1}. ${esc(u.canonical_id === '__me__' ? t('common.you') : u.name)} <span class="stats-row-muted">(${u.group_count} ${esc(t('stats.groups_label'))})</span>`, u => `${u.message_count.toLocaleString()} ${t('stats.msgs_short')}`, u => (u.message_count / maxU) * 100, true, null);
        }
        const cCard = body.querySelector('#gs-top-contacts');
        if (cCard) {
          const contacts = d.most_active_contacts || [];
          const maxC = contacts.length ? Math.max(...contacts.map(c => c.message_count)) || 1 : 1;
          cCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.most_active_contacts'))}</h3></div>` +
            _renderRankedList(contacts, (c, i) => `${i + 1}. ${esc(c.name)}`, c => `${c.message_count.toLocaleString()} (${c.sent_count.toLocaleString()} ↑ / ${c.received_count.toLocaleString()} ↓)`, c => (c.message_count / maxC) * 100, false, c => `data-jump-chat="${esc(c.chat_id)}" data-jump-type="contact"`);
          _bindStatsClicks(cCard);
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        _loadedGlobalEndpoints.delete('users');
        _setCardError(body.querySelector('#gs-group-users'), t('stats.most_active_group_users'), loadUsers);
        _setCardError(body.querySelector('#gs-top-contacts'), t('stats.most_active_contacts'), loadUsers);
      }
    };

    const loadStorage = async () => {
      _storageEndpointStatus = 'loading';
      try {
        const res = await fetch(API + '/global-stats/storage' + qs);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;
        _storageEndpointStatus = 'loaded';

        _globalActivityData = Object.assign(_globalActivityData || {}, { _heaviest_chats: d.heaviest_chats || [] });
        const metricSel = body.querySelector('#gs-chat-metric-select');
        if (metricSel && metricSel.value === 'storage') _renderGlobalTopChatsCard();

        const stgKpi = body.querySelector('#gs-kpi-storage');
        if (stgKpi) {
          const dd = d.dedup || {};
          const expectedBytes = typeof d.expected_bytes === 'number'
            ? d.expected_bytes
            : (d.by_media_type || []).reduce((a, b) => a + b.logical_bytes, 0);
          const hasArchived = typeof d.archived_bytes === 'number';
          const useDedup = includeArchived !== '0' && Boolean(dd.unique_bytes);
          const shownBytes = useDedup ? dd.unique_bytes : (hasArchived ? d.archived_bytes : expectedBytes);
          const valueHtml = (hasArchived && expectedBytes > 0)
            ? `${_fmtBytes(shownBytes)} <span class="stats-kpi-of">/ ${_fmtBytes(expectedBytes)} ${esc(t('stats.expected_word'))}</span>`
            : _fmtBytes(shownBytes);
          const subText = useDedup
            ? (dd.saved_bytes > 0
                ? `${_fmtBytes(dd.saved_bytes)} ${t('stats.saved_hardlinks')}`
                : `${(dd.unique_files || 0).toLocaleString()} ${t('stats.unique_files')}`)
            : `${(d.missing_files || 0).toLocaleString()} ${t('stats.missing_word')}`;
          const storageTip = useDedup ? t('stats.tip_disk_storage_dedup') : t('stats.tip_disk_storage_filtered');
          stgKpi.innerHTML = `<div class="stats-kpi-label"><span class="stats-title-row">${esc(t('stats.unique_storage'))}${_infoTip(storageTip, 'left')}</span></div><div class="stats-kpi-value">${valueHtml}</div><div class="stats-kpi-sub${useDedup && dd.saved_bytes > 0 ? ' is-accent' : ''}">${esc(subText)}</div>`;
        }
        if (typeof d.missing_files === 'number') {
          missingFiles = d.missing_files;
          _updateMediaCardSub();
        }
        const mtCard = body.querySelector('#gs-media-types');
        if (mtCard) {
          const types = d.by_media_type || [];
          const maxB = types.length ? Math.max(...types.map(x => x.logical_bytes)) || 1 : 1;
          mtCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.storage_by_type'))}</h3></div>` +
            _renderRankedList(types, x => `${esc(_fmtMediaLabel(x.media_type))} <span class="stats-row-muted">(${x.count.toLocaleString()})</span>`, x => _fmtBytes(x.logical_bytes), x => (x.logical_bytes / maxB) * 100, false, null);
        }
        const hfCard = body.querySelector('#gs-heaviest-files');
        if (hfCard) {
          const files = d.heaviest_files || [];
          const maxF = files.length ? Math.max(...files.map(f => f.bytes)) || 1 : 1;
          hfCard.innerHTML = `<div class="stats-card-header"><h3 class="stats-card-title">${esc(t('stats.heaviest_files'))}</h3></div>` +
            _renderRankedList(
              files,
              f => {
                const dateStr = _fmtShortDate(f.timestamp_ms);
                const meta = [f.chat_name, _fmtMediaLabel(f.media_type), dateStr].filter(Boolean).join(' • ');
                return `${esc(f.filename)} <span class="stats-row-muted">(${esc(meta)})</span>`;
              },
              f => _fmtBytes(f.bytes),
              f => (f.bytes / maxF) * 100,
              false,
              f => `data-jump-chat="${esc(f.chat_id)}" data-jump-type="${esc(f.chat_type)}" data-jump-msg="${esc(f.msg_id)}" data-jump-name="${esc(f.chat_name)}"`
            );
          _bindStatsClicks(hfCard);
        }
        const msCard = body.querySelector('#gs-media-share');
        if (msCard && typeof renderGlobalMediaShareCard === 'function') {
          renderGlobalMediaShareCard(msCard, d.media_distribution || {}, 'size');
        }
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        _storageEndpointStatus = 'error';
        _loadedGlobalEndpoints.delete('storage');
        const metricSel = body.querySelector('#gs-chat-metric-select');
        if (metricSel && metricSel.value === 'storage') _renderGlobalTopChatsCard();
        _setCardError(body.querySelector('#gs-kpi-storage'), t('stats.unique_storage'), loadStorage);
        _setCardError(body.querySelector('#gs-media-types'), t('stats.storage_by_type'), loadStorage);
        _setCardError(body.querySelector('#gs-heaviest-files'), t('stats.heaviest_files'), loadStorage);
        _setCardError(body.querySelector('#gs-media-share'), t('stats.media_share_title'), loadStorage);
      }
    };

    const loadPreserved = async () => {
      const pCard = body.querySelector('#gs-preserved-chats');
      if (!pCard) return;
      try {
        const res = await fetch(API + '/global-stats/preserved' + qs);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const d = await res.json();
        if (gen !== _statsRequestGen) return;
        _globalPreservedAvailable = Boolean(d.available);
        syncGlobalStatsVisibilityUI();
        if (!d.available) {
          _applyGlobalStatsLayout();
          return;
        }
        pCard.style.display = _isGlobalStatVisible('preserved_chats') ? 'flex' : 'none';
        const chats = d.chats || [];
        const maxP = chats.length ? Math.max(...chats.map(c => c.msg_count)) || 1 : 1;
        const meta = `${(d.total_chats || 0).toLocaleString()} ${t('stats.chats_label')} • ${(d.total_messages || 0).toLocaleString()} ${t('stats.msgs_short')}`;
        pCard.innerHTML =
          `<div class="stats-card-header">` +
            `<div>` +
              `<div class="stats-title-row"><h3 class="stats-card-title">${esc(t('stats.preserved_chats'))}</h3>${_infoTip(t('stats.tip_preserved_chats'), 'left')}</div>` +
              `<span class="stats-card-meta">${esc(meta)}</span>` +
            `</div>` +
          `</div>` +
          _renderRankedList(
            chats,
            (c, i) => `${i + 1}. ${esc(c.name)} <span class="stats-row-muted">[${esc(c.chat_type === 'group' ? t('stats.group_tag') : '1:1')}]</span>`,
            c => `${c.msg_count.toLocaleString()} ${t('stats.msgs_short')}`,
            c => (c.msg_count / maxP) * 100,
            true,
            c => `data-jump-chat="${esc(c.chat_id)}" data-jump-type="${esc(c.chat_type)}"`
          );
        _bindStatsClicks(pCard);
      } catch (_) {
        if (gen !== _statsRequestGen) return;
        _loadedGlobalEndpoints.delete('preserved');
        _globalPreservedAvailable = true;
        syncGlobalStatsVisibilityUI();
        pCard.style.display = _isGlobalStatVisible('preserved_chats') ? 'flex' : 'none';
        _setCardError(pCard, t('stats.preserved_chats'), loadPreserved);
      }
    };

    _globalStatsLoaders = {
      overview: loadOverview,
      activity: loadActivity,
      users: loadUsers,
      storage: loadStorage,
      preserved: loadPreserved,
    };
    syncGlobalStatsVisibilityUI();
    const available = _getAvailableGlobalStatsSections();
    const hidden = _getHiddenGlobalStats();
    if (available.every(s => hidden.has(s.id))) {
      if (sub) sub.textContent = '';
    } else {
      _ensureVisibleGlobalEndpointsLoaded();
    }
  }


  document.getElementById('global-stats-btn')?.addEventListener('click', openGlobalStats);
  document.getElementById('global-stats-close-btn')?.addEventListener('click', closeGlobalStats);
  document.getElementById('global-stats-back-btn')?.addEventListener('click', closeGlobalStats);
  document.getElementById('global-stats-archived-toggle')?.addEventListener('change', () => {
    const pane = document.getElementById('pane-global-stats');
    if (pane && pane.style.display === 'flex') {
      pane.style.display = 'none';
      openGlobalStats();
    }
  });
  document.getElementById('global-stats-sections-btn')?.addEventListener('click', e => {
    e.stopPropagation();
    const menu = document.getElementById('global-stats-sections-menu');
    const isOpen = menu && menu.style.display === 'flex';
    if (!isOpen) syncGlobalStatsVisibilityUI();
    _setGlobalSectionsMenuOpen(!isOpen);
  });
  document.getElementById('global-stats-sections-show-all')?.addEventListener('click', showAllGlobalStats);
  document.getElementById('settings-stats-sections-show-all')?.addEventListener('click', showAllGlobalStats);
  document.addEventListener('click', e => {
    const wrap = document.getElementById('global-stats-sections-dropdown');
    const menu = document.getElementById('global-stats-sections-menu');
    if (menu && menu.style.display === 'flex' && wrap && !wrap.contains(e.target)) {
      _setGlobalSectionsMenuOpen(false);
    }
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    const menu = document.getElementById('global-stats-sections-menu');
    if (menu && menu.style.display === 'flex') {
      _setGlobalSectionsMenuOpen(false);
      document.getElementById('global-stats-sections-btn')?.focus();
    }
  });
  window.addEventListener('resize', () => {
    const menu = document.getElementById('global-stats-sections-menu');
    if (menu && menu.style.display === 'flex') _positionGlobalSectionsMenu();
  });

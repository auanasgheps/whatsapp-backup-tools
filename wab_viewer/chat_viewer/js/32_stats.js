// ---- global & per-chat statistics -----------------------------------------

  let _statsRequestGen = 0;
  let _globalActivityData = null;
  let _chartTooltipEl = null;
  let _loadedGlobalEndpoints = new Set();
  let _globalStatsLoaders = null;
  let _globalPreservedAvailable = null;
  let _storageEndpointStatus = 'idle';
  let _hiddenStatsPersistInFlight = false;
  let _hiddenStatsPendingCsv = null;

  const GLOBAL_STATS_SECTIONS = [
    { id: 'kpi_messages', group: 'summary', labelKey: 'stats.total_messages', domId: 'gs-kpi-messages', endpoint: 'overview' },
    { id: 'kpi_storage', group: 'summary', labelKey: 'stats.unique_storage', domId: 'gs-kpi-storage', endpoint: 'storage' },
    { id: 'kpi_media', group: 'summary', labelKey: 'stats.media_files', domId: 'gs-kpi-media', endpoint: 'overview' },
    { id: 'kpi_calls', group: 'summary', labelKey: 'stats.total_calls', domId: 'gs-kpi-calls', endpoint: 'overview' },
    { id: 'yearly', group: 'charts', labelKey: 'stats.yearly_volume', domId: 'gs-yearly', endpoint: 'activity' },
    { id: 'media_types', group: 'charts', labelKey: 'stats.storage_by_type', domId: 'gs-media-types', endpoint: 'storage' },
    { id: 'top_chats', group: 'charts', labelKey: 'stats.top_chats', domId: 'gs-top-chats', endpoint: 'activity' },
    { id: 'group_users', group: 'charts', labelKey: 'stats.most_active_group_users', domId: 'gs-group-users', endpoint: 'users' },
    { id: 'largest_groups', group: 'charts', labelKey: 'stats.largest_groups', domId: 'gs-largest-groups', endpoint: 'activity' },
    { id: 'heaviest_files', group: 'charts', labelKey: 'stats.heaviest_files', domId: 'gs-heaviest-files', endpoint: 'storage' },
    { id: 'media_share', group: 'charts', labelKey: 'stats.media_share_title', domId: 'gs-media-share', endpoint: 'storage' },
    { id: 'top_contacts', group: 'charts', labelKey: 'stats.most_active_contacts', domId: 'gs-top-contacts', endpoint: 'users' },
    { id: 'preserved_chats', group: 'charts', labelKey: 'stats.preserved_chats', domId: 'gs-preserved-chats', endpoint: 'preserved' },
  ];
  const _GLOBAL_STATS_SECTION_IDS = new Set(GLOBAL_STATS_SECTIONS.map(s => s.id));

  function _getHiddenGlobalStats() {
    const raw = (typeof prefs !== 'undefined' && prefs && typeof prefs.global_stats_hidden === 'string')
      ? prefs.global_stats_hidden
      : '';
    const hidden = new Set();
    if (!raw) return hidden;
    raw.split(',').forEach(part => {
      const id = part.trim();
      if (_GLOBAL_STATS_SECTION_IDS.has(id)) hidden.add(id);
    });
    return hidden;
  }

  function _isGlobalStatVisible(id) {
    return !_getHiddenGlobalStats().has(id);
  }

  function _isGlobalSectionUnavailable(id) {
    return id === 'preserved_chats' && _globalPreservedAvailable === false;
  }

  function _getAvailableGlobalStatsSections() {
    return GLOBAL_STATS_SECTIONS.filter(s => !_isGlobalSectionUnavailable(s.id));
  }

  function _positionGlobalSectionsMenu() {
    const menu = document.getElementById('global-stats-sections-menu');
    const btn = document.getElementById('global-stats-sections-btn');
    const pane = document.getElementById('pane-global-stats');
    if (!menu || !btn || !pane) return;
    menu.classList.remove('is-align-left');
    if (window.innerWidth <= 600) return;
    const btnRect = btn.getBoundingClientRect();
    const paneRect = pane.getBoundingClientRect();
    const menuWidth = menu.offsetWidth || 280;
    if (btnRect.right - menuWidth < paneRect.left + 8) {
      menu.classList.add('is-align-left');
    }
  }

  function _setGlobalSectionsMenuOpen(open) {
    const menu = document.getElementById('global-stats-sections-menu');
    const btn = document.getElementById('global-stats-sections-btn');
    if (menu) {
      menu.style.display = open ? 'flex' : 'none';
      if (open) _positionGlobalSectionsMenu();
    }
    if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  function _renderGlobalStatsChecklist(container, twoCol) {
    if (!container) return;
    const hidden = _getHiddenGlobalStats();
    const existing = container.querySelectorAll('[data-global-stat-toggle]');
    if (existing.length === GLOBAL_STATS_SECTIONS.length) {
      existing.forEach(cb => {
        const id = cb.getAttribute('data-global-stat-toggle');
        if (!id) return;
        const unavailable = _isGlobalSectionUnavailable(id);
        cb.checked = !hidden.has(id);
        cb.disabled = unavailable;
        const label = cb.closest('.stats-section-option');
        if (label) {
          label.classList.toggle('is-unavailable', unavailable);
          const tag = label.querySelector('.stats-section-unavailable-tag');
          if (tag) tag.style.display = unavailable ? 'inline-flex' : 'none';
        }
      });
      return;
    }
    const groups = [
      { key: 'summary', titleKey: 'stats.sections_summary_group' },
      { key: 'charts', titleKey: 'stats.sections_charts_group' },
    ];
    container.innerHTML = groups.map(g => {
      const items = GLOBAL_STATS_SECTIONS.filter(s => s.group === g.key);
      const rows = items.map(s => {
        const unavailable = _isGlobalSectionUnavailable(s.id);
        const checked = hidden.has(s.id) ? '' : ' checked';
        const disabledAttr = unavailable ? ' disabled' : '';
        const unavailTag = s.id === 'preserved_chats'
          ? `<span class="stats-section-unavailable-tag" data-i18n="stats.sections_unavailable" style="display:${unavailable ? 'inline-flex' : 'none'}">${esc(t('stats.sections_unavailable'))}</span>`
          : '';
        return `<label class="stats-section-option${unavailable ? ' is-unavailable' : ''}"><input type="checkbox" data-global-stat-toggle="${esc(s.id)}"${checked}${disabledAttr}><span class="stats-section-option-label" data-i18n="${esc(s.labelKey)}">${esc(t(s.labelKey))}</span>${unavailTag}</label>`;
      }).join('');
      return `<div class="stats-sections-group"><div class="stats-sections-group-title" data-i18n="${esc(g.titleKey)}">${esc(t(g.titleKey))}</div><div class="stats-sections-items${twoCol ? ' is-two-col' : ''}">${rows}</div></div>`;
    }).join('');
    container.querySelectorAll('[data-global-stat-toggle]').forEach(cb => {
      cb.addEventListener('change', () => {
        const id = cb.getAttribute('data-global-stat-toggle');
        if (id && !_isGlobalSectionUnavailable(id)) _setGlobalStatVisible(id, cb.checked);
      });
    });
  }

  function syncGlobalStatsVisibilityUI() {
    const hidden = _getHiddenGlobalStats();
    const available = _getAvailableGlobalStatsSections();
    const total = available.length;
    const hiddenAvailable = available.filter(s => hidden.has(s.id)).length;
    const visible = total - hiddenAvailable;
    const badge = document.getElementById('global-stats-sections-badge');
    if (badge) {
      if (hiddenAvailable > 0) {
        badge.textContent = `${visible}/${total}`;
        badge.style.display = 'inline-flex';
      } else {
        badge.style.display = 'none';
      }
    }
    const headerReset = document.getElementById('global-stats-sections-show-all');
    if (headerReset) headerReset.disabled = hiddenAvailable === 0;
    const settingsReset = document.getElementById('settings-stats-sections-show-all');
    if (settingsReset) settingsReset.disabled = hiddenAvailable === 0;
    _renderGlobalStatsChecklist(document.getElementById('global-stats-sections-list'), false);
    _renderGlobalStatsChecklist(document.getElementById('settings-global-stats-sections'), true);
  }

  function _applyGlobalStatsLayout() {
    const body = document.getElementById('global-stats-body');
    if (!body) return;
    const hidden = _getHiddenGlobalStats();
    const available = _getAvailableGlobalStatsSections();
    const allHidden = available.every(s => hidden.has(s.id));

    const emptyEl = body.querySelector('#gs-empty-state');
    if (emptyEl) emptyEl.style.display = allHidden ? 'flex' : 'none';

    const kpisEl = body.querySelector('#gs-kpis');
    let anyKpiVisible = false;
    GLOBAL_STATS_SECTIONS.forEach(s => {
      const el = body.querySelector('#' + s.domId);
      if (!el) return;
      const isVisible = !hidden.has(s.id);
      if (s.id === 'preserved_chats') {
        el.style.display = (isVisible && _globalPreservedAvailable === true) ? 'flex' : 'none';
      } else {
        el.style.display = isVisible ? 'flex' : 'none';
      }
      if (s.group === 'summary' && isVisible) anyKpiVisible = true;
    });
    if (kpisEl) kpisEl.style.display = anyKpiVisible ? 'grid' : 'none';

    body.querySelectorAll('.stats-grid-2').forEach(grid => {
      const hasVisibleChild = Array.from(grid.children).some(ch => ch.style.display !== 'none');
      grid.style.display = hasVisibleChild ? 'grid' : 'none';
    });
  }

  function _ensureVisibleGlobalEndpointsLoaded() {
    const pane = document.getElementById('pane-global-stats');
    if (!pane || pane.style.display !== 'flex' || !_globalStatsLoaders) return;
    const hidden = _getHiddenGlobalStats();
    const available = _getAvailableGlobalStatsSections();
    if (available.every(s => hidden.has(s.id))) return;
    const needed = new Set(['overview']);
    available.forEach(s => {
      if (!hidden.has(s.id)) needed.add(s.endpoint);
    });
    needed.forEach(ep => {
      if (!_loadedGlobalEndpoints.has(ep) && typeof _globalStatsLoaders[ep] === 'function') {
        _loadedGlobalEndpoints.add(ep);
        _globalStatsLoaders[ep]();
      }
    });
  }

  async function _flushHiddenGlobalStats() {
    if (_hiddenStatsPersistInFlight) return;
    _hiddenStatsPersistInFlight = true;
    try {
      while (_hiddenStatsPendingCsv !== null) {
        const csv = _hiddenStatsPendingCsv;
        _hiddenStatsPendingCsv = null;
        const res = await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: 'global_stats_hidden', value: csv }),
        });
        if (!res.ok) {
          console.warn('Failed to save global_stats_hidden preference: HTTP', res.status);
        }
      }
    } catch (err) {
      console.warn('Failed to save global_stats_hidden preference:', err);
    } finally {
      _hiddenStatsPersistInFlight = false;
    }
  }

  function _persistHiddenGlobalStats(hiddenSet) {
    const csv = Array.from(hiddenSet).filter(id => _GLOBAL_STATS_SECTION_IDS.has(id)).sort().join(',');
    if (typeof prefs !== 'undefined' && prefs) prefs.global_stats_hidden = csv;
    syncGlobalStatsVisibilityUI();
    _applyGlobalStatsLayout();
    _ensureVisibleGlobalEndpointsLoaded();
    _hiddenStatsPendingCsv = csv;
    _flushHiddenGlobalStats();
  }

  function _setGlobalStatVisible(id, visible) {
    if (!_GLOBAL_STATS_SECTION_IDS.has(id)) return;
    const hidden = _getHiddenGlobalStats();
    if (visible) hidden.delete(id);
    else hidden.add(id);
    _persistHiddenGlobalStats(hidden);
  }

  function showAllGlobalStats() {
    _persistHiddenGlobalStats(new Set());
  }

  function _getChartTooltip() {
    if (!_chartTooltipEl || !document.body.contains(_chartTooltipEl)) {
      _chartTooltipEl = document.createElement('div');
      _chartTooltipEl.id = 'stats-chart-tooltip';
      _chartTooltipEl.className = 'stats-chart-tooltip';
      _chartTooltipEl.setAttribute('role', 'tooltip');
      _chartTooltipEl.setAttribute('aria-hidden', 'true');
      document.body.appendChild(_chartTooltipEl);
    }
    return _chartTooltipEl;
  }

  function _hideChartTooltip() {
    if (!_chartTooltipEl) return;
    _chartTooltipEl.classList.remove('is-visible');
    _chartTooltipEl.setAttribute('aria-hidden', 'true');
  }

  function _showChartTooltip(col, html) {
    const tip = _getChartTooltip();
    tip.innerHTML = html;
    tip.classList.add('is-visible');
    tip.setAttribute('aria-hidden', 'false');

    const anchor = col.querySelector('.stats-vbar-wrap') || col;
    const anchorRect = anchor.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const pad = 8;
    let left = anchorRect.left + (anchorRect.width / 2) - (tipRect.width / 2);
    left = Math.max(pad, Math.min(left, window.innerWidth - tipRect.width - pad));
    let top = anchorRect.top - tipRect.height - pad;
    if (top < pad) {
      top = anchorRect.bottom + pad;
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function _bindVchartTooltips(container, renderHtml) {
    if (!container) return;
    const scroller = container.querySelector('.stats-vchart-scroll');
    if (scroller) {
      scroller.addEventListener('scroll', _hideChartTooltip, { passive: true });
    }
    container.querySelectorAll('.stats-vcol').forEach(col => {
      const show = () => _showChartTooltip(col, renderHtml(col));
      col.addEventListener('mouseenter', show);
      col.addEventListener('focusin', show);
      col.addEventListener('mouseleave', _hideChartTooltip);
      col.addEventListener('focusout', _hideChartTooltip);
    });
  }

  function _fmtBytes(bytes) {
    const b = Number(bytes || 0);
    if (b >= 1073741824) return (b / 1073741824).toFixed(1) + ' GB';
    if (b >= 1048576) return (b / 1048576).toFixed(1) + ' MB';
    if (b >= 1024) return (b / 1024).toFixed(1) + ' KB';
    return b + ' B';
  }

  function _fmtDuration(seconds) {
    const s = Math.max(0, Math.round(Number(seconds || 0)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (h > 0) return h + 'h ' + m + 'm';
    if (m > 0) return m + 'm ' + (s % 60) + 's';
    return s + 's';
  }

  function _fmtDateRange(minMs, maxMs) {
    if (!minMs || !maxMs) return '';
    const lang = (typeof getActiveLang === 'function') ? getActiveLang() : undefined;
    const fmt = new Intl.DateTimeFormat(lang, { year: 'numeric', month: 'short', day: 'numeric' });
    return fmt.format(new Date(minMs)) + ' – ' + fmt.format(new Date(maxMs));
  }

  function _fmtShortDate(tsMs) {
    if (!tsMs) return '';
    const lang = (typeof getActiveLang === 'function') ? getActiveLang() : undefined;
    return new Intl.DateTimeFormat(lang, { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(tsMs));
  }

  function _infoTip(text, align) {
    if (!text) return '';
    const alignAttr = align ? ` data-tip-align="${esc(align)}"` : '';
    return `<span class="stats-info-wrap"${alignAttr}><button type="button" class="stats-info-btn" aria-label="${esc(text)}">i</button><span class="stats-info-tooltip" role="tooltip">${esc(text)}</span></span>`;
  }

  function _fmtMediaLabel(type) {
    const map = {
      text: t('stats.type_text'), image: t('stats.type_image'), video: t('stats.type_video'),
      audio: t('stats.type_audio'), document: t('stats.type_document'), sticker: t('stats.type_sticker'),
      gif: t('stats.type_gif'), location: t('stats.type_location'), vcard: t('stats.type_vcard'),
      poll: t('stats.type_poll'), view_once: t('stats.type_view_once'), deleted: t('stats.type_deleted'),
    };
    return map[type] || type;
  }

  function _cardSkeleton(title, lines) {
    const skels = Array.from({ length: lines || 3 }, (_, i) =>
      `<div class="stats-skeleton${i === 0 ? ' is-lg' : ''}"></div>`
    ).join('');
    return `<div class="stats-card-header"><h3 class="stats-card-title">${esc(title)}</h3></div>${skels}`;
  }

  function _setCardError(card, title, retryFn) {
    if (!card) return;
    card.innerHTML = `
      <div class="stats-card-header"><h3 class="stats-card-title">${esc(title)}</h3></div>
      <div class="stats-error-box">
        <span>${esc(t('stats.load_failed'))}</span>
        <button type="button" class="stats-retry-btn">${esc(t('stats.retry'))}</button>
      </div>`;
    const btn = card.querySelector('.stats-retry-btn');
    if (btn && retryFn) {
      btn.addEventListener('click', () => {
        card.innerHTML = _cardSkeleton(title, 3);
        retryFn();
      });
    }
  }

  function _renderRankedList(items, labelFn, valueFn, pctFn, altBar, clickFn) {
    if (!items || !items.length) return `<div class="stats-empty-note">${esc(t('stats.no_data'))}</div>`;
    return '<div class="stats-list">' + items.map((item, idx) => {
      const pct = Math.max(0, Math.min(100, pctFn(item)));
      const clickable = clickFn ? ' stats-row-clickable' : '';
      const dataAttr = clickFn ? clickFn(item, idx) : '';
      return `
        <div class="stats-row${clickable}" ${dataAttr}>
          <div class="stats-row-top">
            <span class="stats-row-label">${labelFn(item, idx)}</span>
            <span class="stats-row-value">${esc(valueFn(item))}</span>
          </div>
          <div class="stats-bar-track"><div class="stats-bar-fill${altBar ? ' is-alt' : ''}" style="width:${pct}%"></div></div>
        </div>`;
    }).join('') + '</div>';
  }

  function _openChatById(chatId, chatType) {
    const found = (typeof allChats !== 'undefined' && Array.isArray(allChats))
      ? allChats.find(c => String(c.id) === String(chatId) && (!chatType || c.type === chatType))
      : null;
    const chat = found || { id: String(chatId), type: chatType || 'contact', display_name: String(chatId) };
    if (typeof openChatInSidebar === 'function') openChatInSidebar(chat);
  }

  function _bindStatsClicks(container) {
    container.querySelectorAll('[data-jump-chat]').forEach(el => {
      el.addEventListener('click', () => {
        const cid = el.getAttribute('data-jump-chat');
        const ctype = el.getAttribute('data-jump-type') || 'contact';
        const msgId = Number(el.getAttribute('data-jump-msg') || 0);
        const cname = el.getAttribute('data-jump-name') || '';
        if (msgId && typeof openChatAtMessage === 'function') {
          openChatAtMessage(cid, msgId, ctype, cname);
        } else {
          _openChatById(cid, ctype);
        }
      });
    });
  }

  function closeGlobalStats() {
    _statsRequestGen++;
    _globalStatsLoaders = null;
    _storageEndpointStatus = 'idle';
    _hideChartTooltip();
    _setGlobalSectionsMenuOpen(false);
    const pane = document.getElementById('pane-global-stats');
    const btn = document.getElementById('global-stats-btn');
    if (pane) pane.style.display = 'none';
    if (btn) btn.classList.remove('active');
    if (typeof currentNavTab === 'undefined' || currentNavTab === 'chats' || currentNavTab === 'archived') {
      const canRestore = currentNavTab === 'archived' ? Boolean(currentChat && currentChat.is_archived) : Boolean(currentChat);
      if (canRestore) {
        if (typeof _restoreOpenChatPane === 'function') {
          _restoreOpenChatPane();
        } else {
          const hdr = document.getElementById('chat-header');
          const scroll = document.getElementById('message-scroll');
          if (hdr) hdr.style.display = 'flex';
          if (scroll) scroll.style.display = 'flex';
        }
      } else {
        const empty = document.getElementById('empty-pane');
        if (empty) empty.style.display = 'flex';
      }
    }
  }

  function closeChatStats() {
    _statsRequestGen++;
    _hideChartTooltip();
    const pane = document.getElementById('pane-chat-stats');
    if (pane) pane.style.display = 'none';
    if ((typeof currentNavTab === 'undefined' || currentNavTab === 'chats' || currentNavTab === 'archived') && currentChat) {
      if (typeof _restoreOpenChatPane === 'function') {
        _restoreOpenChatPane();
      } else {
        const hdr = document.getElementById('chat-header');
        const scroll = document.getElementById('message-scroll');
        if (hdr) hdr.style.display = 'flex';
        if (scroll) scroll.style.display = 'flex';
      }
    }
  }

  function _hideChatSurfaceForStats() {
    closeChatMenu();
    closeChatInfo();
    closeChatStarred();
    if (typeof closeChatTranscriptionDrawer === 'function') closeChatTranscriptionDrawer();
    if (typeof closeChatExportDrawer === 'function') closeChatExportDrawer();
    closeMediaGallery();
    ['chat-header', 'message-scroll', 'empty-pane', 'pane-call-inspector'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.style.display = 'none';
    });
  }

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
  document.getElementById('chat-stats-btn')?.addEventListener('click', openChatStats);
  document.getElementById('chat-stats-close-btn')?.addEventListener('click', closeChatStats);
  document.getElementById('chat-stats-back-btn')?.addEventListener('click', closeChatStats);

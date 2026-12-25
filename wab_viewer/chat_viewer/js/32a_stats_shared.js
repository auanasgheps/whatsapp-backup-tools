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

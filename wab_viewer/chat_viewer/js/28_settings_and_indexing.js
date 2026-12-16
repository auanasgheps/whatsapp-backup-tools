// ---- settings navigation, search & indexing -------------------------------

  let _bulkIndexPollGen = 0;
  let _activeSettingsTab = 'appearance';
  const _SETTINGS_MOBILE_QUERY = '(max-width: 640px)';

  const _SETTINGS_PAGE_META = {
    'appearance': { titleKey: 'settings.group_appearance', descKey: 'settings.page_desc_appearance' },
    'language': { titleKey: 'settings.group_regional', descKey: 'settings.page_desc_language' },
    'storage': { titleKey: 'settings.group_database', descKey: 'settings.page_desc_storage' },
    'voice-ai': { titleKey: 'settings.nav_voice_ai', descKey: 'settings.page_desc_voice_ai' },
    'vt-schedule': { titleKey: 'settings.nav_schedule_tasks', descKey: 'settings.page_desc_vt_schedule' },
    'about': { titleKey: 'settings.nav_about', descKey: 'settings.page_desc_about' }
  };

  function _flashSettingsTarget(el) {
    if (!el) return;
    el.classList.remove('settings-search-flash');
    void el.offsetWidth;
    el.classList.add('settings-search-flash');
    setTimeout(() => { el.classList.remove('settings-search-flash'); }, 1200);
  }

  function _syncSettingsHeaderBadge() {
    const badge = document.getElementById('settings-vt-header-badge');
    if (!badge) return;
    if (_activeSettingsTab !== 'voice-ai') {
      badge.classList.add('is-hidden');
      return;
    }
    const isOn = prefs.vt_enabled === '1';
    badge.classList.remove('is-hidden');
    badge.classList.toggle('is-active', isOn);
    badge.textContent = t(isOn ? 'settings.status_enabled' : 'settings.status_disabled');
  }

  function syncSettingsUI() {
    const dateSamples = {
      'DD/MM/YYYY': '25/07/2026',
      'MM/DD/YYYY': '07/25/2026',
      'YYYY/MM/DD': '2026/07/25'
    };
    const datePreview = document.getElementById('settings-date-preview');
    if (datePreview) {
      datePreview.textContent = dateSamples[prefs.date_format] || '25/07/2026';
    }

    const vtOn = prefs.vt_enabled === '1';
    const cleanupOn = prefs.vt_cleanup_enabled === '1';
    const schedOn = prefs.vt_schedule_enabled === '1';

    const vtBadge = document.getElementById('settings-rail-vt-badge');
    if (vtBadge) {
      vtBadge.textContent = t(vtOn ? 'vt.on' : 'vt.off');
      vtBadge.classList.toggle('is-on', vtOn);
    }

    const sttCard = document.getElementById('settings-vt-stt-card');
    if (sttCard) sttCard.classList.toggle('settings-vt-inactive', !vtOn);
    const llmCard = document.getElementById('settings-vt-llm-card');
    if (llmCard) llmCard.classList.toggle('settings-vt-inactive', !vtOn);
    const llmFields = document.getElementById('vt-llm-fields');
    if (llmFields) llmFields.classList.toggle('settings-vt-inactive', !cleanupOn);
    const schedFields = document.getElementById('vt-schedule-fields');
    if (schedFields) schedFields.classList.toggle('settings-vt-inactive', !schedOn);

    const subApp = document.getElementById('settings-sub-appearance');
    if (subApp) {
      const themeKey = prefs.theme === 'light' ? 'settings.theme_light' : 'settings.theme_dark';
      const bgMap = {
        tinted: 'settings.chat_bg_tinted',
        doodles: 'settings.chat_bg_doodles',
        geometric: 'settings.chat_bg_geometric',
        botanical: 'settings.chat_bg_botanical',
        solid: 'settings.chat_bg_solid'
      };
      const scaleMap = {
        small: 'settings.scale_small',
        medium: 'settings.scale_medium',
        large: 'settings.scale_large'
      };
      subApp.textContent = [
        t(themeKey),
        t(bgMap[prefs.chat_bg] || 'settings.chat_bg_tinted'),
        t(scaleMap[prefs.font_size] || 'settings.scale_medium')
      ].join(' · ');
    }

    const subLang = document.getElementById('settings-sub-language');
    if (subLang) {
      const langSel = document.getElementById('pref-language');
      const langLabel = langSel && langSel.selectedIndex >= 0
        ? langSel.options[langSel.selectedIndex].textContent
        : (prefs.language || 'auto');
      subLang.textContent = `${langLabel} · ${prefs.date_format || 'DD/MM/YYYY'}`;
    }

    const subVoice = document.getElementById('settings-sub-voice-ai');
    if (subVoice) {
      subVoice.textContent = t(vtOn ? 'settings.status_enabled' : 'settings.status_disabled');
    }

    const meta = _SETTINGS_PAGE_META[_activeSettingsTab] || _SETTINGS_PAGE_META.appearance;
    const pageTitle = document.getElementById('settings-page-title');
    const pageSub = document.getElementById('settings-page-subtitle');
    if (pageTitle) pageTitle.textContent = t(meta.titleKey);
    if (pageSub) pageSub.textContent = t(meta.descKey);
    _syncSettingsHeaderBadge();
  }

  function selectSettingsTab(tabId, opts) {
    const targetTab = _SETTINGS_PAGE_META[tabId] ? tabId : 'appearance';
    _activeSettingsTab = targetTab;

    document.querySelectorAll('.settings-rail-item[data-settings-tab]').forEach(btn => {
      const isActive = btn.dataset.settingsTab === targetTab;
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
    });

    document.querySelectorAll('.settings-tab-page[data-settings-page]').forEach(page => {
      page.classList.toggle('is-hidden', page.dataset.settingsPage !== targetTab);
    });

    const sBody = document.getElementById('settings-body');
    if (sBody) sBody.scrollTop = 0;

    syncSettingsUI();

    const panel = document.getElementById('settings-panel');
    const shouldOpenMobile = !opts || opts.openMobileDetail !== false;
    if (panel && shouldOpenMobile && window.matchMedia(_SETTINGS_MOBILE_QUERY).matches) {
      panel.classList.add('mobile-detail-open');
    }
  }

  function _clearSettingsSearch(focusInput) {
    const input = document.getElementById('settings-search-input');
    const clearBtn = document.getElementById('settings-search-clear');
    const resultsEl = document.getElementById('settings-search-results');
    const railNav = document.getElementById('settings-rail-nav');
    if (input) input.value = '';
    if (clearBtn) clearBtn.classList.add('is-hidden');
    if (resultsEl) {
      resultsEl.classList.add('is-hidden');
      resultsEl.innerHTML = '';
    }
    if (railNav) railNav.classList.remove('is-hidden');
    if (focusInput && input) input.focus();
  }

  function _renderSettingsSearch(query) {
    const q = (query || '').trim().toLowerCase();
    const clearBtn = document.getElementById('settings-search-clear');
    const resultsEl = document.getElementById('settings-search-results');
    const railNav = document.getElementById('settings-rail-nav');
    if (!resultsEl || !railNav) return;

    if (clearBtn) clearBtn.classList.toggle('is-hidden', q.length === 0);
    if (!q) {
      resultsEl.classList.add('is-hidden');
      resultsEl.innerHTML = '';
      railNav.classList.remove('is-hidden');
      return;
    }

    railNav.classList.add('is-hidden');
    resultsEl.classList.remove('is-hidden');
    resultsEl.innerHTML = '';

    const items = Array.from(document.querySelectorAll('#settings-body [data-settings-item]'));
    const hits = [];
    items.forEach(el => {
      const hay = ((el.dataset.searchKeywords || '') + ' ' + (el.textContent || '')).toLowerCase();
      if (!hay.includes(q)) return;
      const pageId = el.dataset.settingsItem || 'appearance';
      const labelEl = el.querySelector('.settings-label, .settings-group-title > span:first-child, .settings-group-title');
      const title = labelEl ? labelEl.textContent.trim() : t((_SETTINGS_PAGE_META[pageId] || {}).titleKey || 'settings.title');
      hits.push({ el, pageId, title });
    });

    if (!hits.length) {
      const empty = document.createElement('div');
      empty.className = 'settings-search-empty';
      empty.textContent = t('settings.search_no_results');
      resultsEl.appendChild(empty);
      return;
    }

    const countLabel = document.createElement('div');
    countLabel.className = 'settings-rail-section-label';
    countLabel.textContent = tp('settings.search_matches', hits.length);
    resultsEl.appendChild(countLabel);

    hits.forEach(hit => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'settings-rail-item';

      const textWrap = document.createElement('span');
      textWrap.className = 'settings-rail-text';

      const titleSpan = document.createElement('span');
      titleSpan.className = 'settings-rail-title';
      titleSpan.textContent = hit.title;

      const subSpan = document.createElement('span');
      subSpan.className = 'settings-search-hit-sub';
      subSpan.textContent = t((_SETTINGS_PAGE_META[hit.pageId] || {}).titleKey || 'settings.title');

      textWrap.appendChild(titleSpan);
      textWrap.appendChild(subSpan);
      btn.appendChild(textWrap);

      btn.addEventListener('click', () => {
        selectSettingsTab(hit.pageId, { openMobileDetail: true });
        requestAnimationFrame(() => {
          hit.el.scrollIntoView({ behavior: 'instant', block: 'center' });
          _flashSettingsTarget(hit.el);
        });
      });
      resultsEl.appendChild(btn);
    });
  }

  async function openSettingsModal(tabId, highlightElId) {
    _clearSettingsSearch(false);
    const panel = document.getElementById('settings-panel');
    if (panel) panel.classList.remove('mobile-detail-open');

    if (tabId) {
      selectSettingsTab(tabId, { openMobileDetail: true });
    } else {
      selectSettingsTab(_activeSettingsTab || 'appearance', { openMobileDetail: false });
    }

    document.getElementById('settings-modal').classList.add('open');

    if (highlightElId) {
      const target = document.getElementById(highlightElId);
      if (target) {
        requestAnimationFrame(() => {
          target.scrollIntoView({ behavior: 'instant', block: 'center' });
          _flashSettingsTarget(target);
        });
      }
    }

    if (typeof loadVtTasksAndSchedule === 'function') {
      loadVtTasksAndSchedule();
    }
    try {
      const r = await fetch(API + '/index/progress');
      const d = await r.json();
      if (d.running) {
        document.getElementById('index-all-btn').disabled = true;
        document.getElementById('index-all-progress').style.display = 'block';
        _startBulkIndexPoll();
      }
    } catch (_) {}
  }

  function _startBulkIndexPoll() {
    const gen = ++_bulkIndexPollGen;
    async function poll() {
      if (gen !== _bulkIndexPollGen) return;
      try {
        const r = await fetch(API + '/index/progress');
        const d = await r.json();
        if (gen !== _bulkIndexPollGen) return;
        const pct = d.total_msgs > 0 ? Math.round(d.indexed_msgs / d.total_msgs * 100) : 0;
        document.getElementById('index-progress-bar').style.width = pct + '%';
        const fmtN = n => n.toLocaleString();
        document.getElementById('index-progress-label').textContent =
          d.total_msgs > 0
            ? t('settings.index_progress', { pct, indexed: fmtN(d.indexed_msgs), total: fmtN(d.total_msgs) })
            : t('settings.index_starting');
        if (!d.running) {
          document.getElementById('index-progress-bar').style.width = '100%';
          document.getElementById('index-progress-label').textContent = t('common.done');
          document.getElementById('index-all-btn').disabled = false;
          return;
        }
        setTimeout(poll, 1000);
      } catch (_) {
        setTimeout(poll, 2000);
      }
    }
    poll();
  }

  document.getElementById('settings-btn').addEventListener('click', () => {
    openSettingsModal(null, null);
  });
  function closeSettings() {
    const modal = document.getElementById('settings-modal');
    if (modal) modal.classList.remove('open');
  }

  document.getElementById('settings-close').addEventListener('click', closeSettings);
  document.getElementById('settings-modal').addEventListener('click', e => {
    if (e.target === e.currentTarget) closeSettings();
  });

  document.querySelectorAll('.settings-rail-item[data-settings-tab]').forEach(btn => {
    btn.addEventListener('click', () => {
      selectSettingsTab(btn.dataset.settingsTab, { openMobileDetail: true });
    });
  });

  const settingsMobileBack = document.getElementById('settings-mobile-back');
  if (settingsMobileBack) {
    settingsMobileBack.addEventListener('click', () => {
      const panel = document.getElementById('settings-panel');
      if (panel) panel.classList.remove('mobile-detail-open');
    });
  }

  const settingsSearchInput = document.getElementById('settings-search-input');
  if (settingsSearchInput) {
    settingsSearchInput.addEventListener('input', () => _renderSettingsSearch(settingsSearchInput.value));
  }
  const settingsSearchClear = document.getElementById('settings-search-clear');
  if (settingsSearchClear) {
    settingsSearchClear.addEventListener('click', () => _clearSettingsSearch(true));
  }

  const settingsRailNav = document.getElementById('settings-rail-nav');
  if (settingsRailNav) {
    settingsRailNav.addEventListener('keydown', e => {
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      const tabs = Array.from(settingsRailNav.querySelectorAll('.settings-rail-item[data-settings-tab]'));
      const idx = tabs.indexOf(document.activeElement);
      if (idx === -1) return;
      e.preventDefault();
      const next = tabs[(idx + (e.key === 'ArrowDown' ? 1 : -1) + tabs.length) % tabs.length];
      next.focus();
      selectSettingsTab(next.dataset.settingsTab, { openMobileDetail: false });
    });
  }

  document.getElementById('settings-modal').addEventListener('keydown', e => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = document.activeElement ? document.activeElement.tagName : '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    const input = document.getElementById('settings-search-input');
    if (input) {
      e.preventDefault();
      input.focus();
    }
  });
  document.querySelectorAll('.pref-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const prefKey = btn.dataset.pref;
      const prefVal = btn.dataset.value;
      prefs[prefKey] = prefVal;
      applyPrefs();
      if ((prefKey === 'vt_enabled' || prefKey === 'vt_cleanup_enabled' || prefKey === 'vt_schedule_enabled') && typeof refreshVoiceTranscribeButtons === 'function') {
        refreshVoiceTranscribeButtons();
      }
      fetch(API + '/preferences', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: prefKey, value: prefVal })
      }).then(() => {
        if (prefKey === 'vt_schedule_enabled' && typeof loadVtTasksAndSchedule === 'function') {
          loadVtTasksAndSchedule();
        }
      }).catch(() => {});
    });
  });

  document.querySelectorAll('.stats-palette-select').forEach(sel => {
    sel.addEventListener('change', () => {
      const prefVal = sel.value || 'default';
      prefs.stats_palette = prefVal;
      applyPrefs();
      fetch(API + '/preferences', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'stats_palette', value: prefVal })
      }).catch(() => {});
    });
  });

  const langSelect = document.getElementById('pref-language');
  if (langSelect) {
    langSelect.addEventListener('change', async () => {
      const prefVal = langSelect.value || 'auto';
      prefs.language = prefVal;
      try {
        await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: 'language', value: prefVal })
        });
      } catch (_) {}
      try {
        if (currentChat) {
          sessionStorage.setItem('wab_reopen_chat', JSON.stringify({ id: currentChat.id, type: currentChat.type }));
        } else {
          sessionStorage.removeItem('wab_reopen_chat');
        }
      } catch (_) {}
      window.location.reload();
    });
  }

  document.getElementById('index-all-btn').addEventListener('click', async () => {
    let sizeBytes = 0;
    try {
      const r = await fetch(API + '/index/source-size');
      const d = await r.json();
      sizeBytes = d.bytes || 0;
    } catch (_) {}

    if (sizeBytes > 150 * 1024 * 1024) {
      const mb = Math.round(sizeBytes / 1024 / 1024);
      if (!confirm(t('settings.index_large_confirm', { mb }))) return;
    }
    if (!confirm(t('settings.index_all_confirm'))) return;

    try {
      const res = await fetch(API + '/index/all', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) { alert(data.error || 'Indexing failed.'); return; }
    } catch (err) {
      alert(err?.message || 'Indexing failed.');
      return;
    }

    document.getElementById('index-all-btn').disabled = true;
    document.getElementById('index-all-progress').style.display = 'block';
    document.getElementById('index-progress-bar').style.width = '0%';
    document.getElementById('index-progress-label').textContent = t('settings.index_starting');
    _startBulkIndexPoll();
  });

  document.getElementById('clear-index-btn').addEventListener('click', async () => {
    if (!confirm(t('settings.clear_index_confirm'))) return;
    const btn = document.getElementById('clear-index-btn');
    try {
      const res = await fetch(API + '/index/clear', { method: 'POST' });
      if (!res.ok) return;
    } catch (_) {
      return;
    }
    const orig = btn.textContent;
    btn.textContent = t('settings.cleared');
    setTimeout(() => { btn.textContent = orig; }, 2000);
    document.getElementById('index-all-progress').style.display = 'none';
    document.getElementById('index-all-btn').disabled = false;
  });

  const optBtn = document.getElementById('optimize-db-btn');
  if (optBtn) {
    optBtn.addEventListener('click', async () => {
      const statusEl = document.getElementById('optimize-db-status');
      optBtn.disabled = true;
      const orig = optBtn.textContent;
      optBtn.textContent = t('settings.optimizing');
      if (statusEl) {
        statusEl.textContent = t('settings.optimizing_status');
        statusEl.style.display = 'block';
      }
      try {
        const res = await fetch(API + '/index/optimize', { method: 'POST' });
        const data = await res.json();
        if (data.error) {
          if (statusEl) {
            statusEl.textContent = t('settings.optimize_error', { error: data.error });
            statusEl.style.display = 'block';
          }
        } else {
          const mbReclaimed = (data.reclaimed / (1024 * 1024)).toFixed(1);
          const mbCurrent = (data.size_after / (1024 * 1024)).toFixed(1);
          if (statusEl) {
            if (data.reclaimed > 0) {
              statusEl.textContent = t('settings.optimize_reclaimed', { reclaimed: mbReclaimed, current: mbCurrent });
            } else {
              statusEl.textContent = t('settings.optimize_optimal', { current: mbCurrent });
            }
            statusEl.style.display = 'block';
          }
        }
      } catch (_) {
        if (statusEl) {
          statusEl.textContent = t('settings.optimize_failed');
          statusEl.style.display = 'block';
        }
      } finally {
        optBtn.disabled = false;
        optBtn.textContent = orig;
      }
    });
  }

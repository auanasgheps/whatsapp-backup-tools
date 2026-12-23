// ---- settings navigation, search & indexing -------------------------------

  let _bulkIndexPollGen = 0;
  let _activeSettingsTab = 'appearance';
  let _settingsOpener = null;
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
      const sample = dateSamples[prefs.date_format] || '25/07/2026';
      datePreview.textContent = t('settings.date_preview', { date: sample });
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

    const subSched = document.getElementById('settings-sub-vt-schedule');
    if (subSched) {
      const winText = schedOn
        ? `${prefs.vt_schedule_start || '02:00'}–${prefs.vt_schedule_end || '06:00'}`
        : t('vt.off');
      const count = subSched.dataset.taskCount ? Number(subSched.dataset.taskCount) : 0;
      subSched.textContent = count > 0 ? `${winText} · ${count}` : winText;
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
    const modal = document.getElementById('settings-modal');
    if (modal && !modal.classList.contains('open')) {
      _settingsOpener = document.activeElement;
    }
    _clearSettingsSearch(false);
    const panel = document.getElementById('settings-panel');
    if (panel) panel.classList.remove('mobile-detail-open');

    if (tabId) {
      selectSettingsTab(tabId, { openMobileDetail: true });
    } else {
      selectSettingsTab(_activeSettingsTab || 'appearance', { openMobileDetail: false });
    }

    modal.classList.add('open');

    if (highlightElId) {
      const target = document.getElementById(highlightElId);
      if (target) {
        requestAnimationFrame(() => {
          target.scrollIntoView({ behavior: 'instant', block: 'center' });
          _flashSettingsTarget(target);
        });
      }
    }

    requestAnimationFrame(() => {
      if (!modal.classList.contains('open')) return;
      const isMobileDetail = panel && panel.classList.contains('mobile-detail-open');
      const focusTarget = isMobileDetail
        ? document.getElementById('settings-mobile-back')
        : (document.querySelector('#settings-rail-nav .settings-rail-item.active') || document.getElementById('settings-close'));
      if (focusTarget && typeof focusTarget.focus === 'function') {
        focusTarget.focus({ preventScroll: true });
      }
    });

    if (typeof loadVtTasksAndSchedule === 'function') {
      loadVtTasksAndSchedule();
    }
    loadWebImportStatus();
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
    if (_settingsOpener && _settingsOpener.isConnected && typeof _settingsOpener.focus === 'function') {
      _settingsOpener.focus({ preventScroll: true });
    }
    _settingsOpener = null;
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

  function _getSettingsFocusables(panel) {
    const sel = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    return Array.from(panel.querySelectorAll(sel)).filter(el => {
      if (el.offsetParent === null) return false;
      return getComputedStyle(el).visibility !== 'hidden';
    });
  }

  document.getElementById('settings-modal').addEventListener('keydown', e => {
    if (e.key === 'Tab') {
      const panel = document.getElementById('settings-panel');
      if (!panel) return;
      const focusables = _getSettingsFocusables(panel);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (!panel.contains(document.activeElement)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
        return;
      }
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
      return;
    }
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const active = document.activeElement;
    const tag = active ? active.tagName : '';
    if (active && (active.isContentEditable || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT')) return;
    const input = document.getElementById('settings-search-input');
    if (input) {
      e.preventDefault();
      e.stopPropagation();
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

  // ---- WhatsApp Web Data Import --------------------------------------------

  function _setWebImportFeedback(msg, isError) {
    const el = document.getElementById('web-import-feedback');
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      el.style.display = 'none';
      el.classList.remove('is-error');
      return;
    }
    el.textContent = msg;
    el.classList.toggle('is-error', Boolean(isError));
    el.style.display = 'block';
  }

  function _renderWebImportStatus(data) {
    const summaryEl = document.getElementById('web-import-summary');
    const warnEl = document.getElementById('web-import-warning');
    const clearBtn = document.getElementById('web-import-clear-btn');
    const activeLang = (typeof getActiveLang === 'function') ? getActiveLang() : undefined;

    if (!data || !data.has_data) {
      if (summaryEl) summaryEl.textContent = t('settings.web_import_none');
      if (warnEl) {
        warnEl.textContent = '';
        warnEl.style.display = 'none';
      }
      if (clearBtn) clearBtn.style.display = 'none';
      return;
    }

    const dateStr = data.imported_at
      ? new Date(data.imported_at).toLocaleString(activeLang, { dateStyle: 'medium', timeStyle: 'short' })
      : '—';
    const baseText = t('settings.web_import_status', {
      contacts: Number(data.contacts_count || 0).toLocaleString(activeLang),
      groups: Number(data.groups_count || 0).toLocaleString(activeLang),
      avatars: Number(data.avatars_count || 0).toLocaleString(activeLang),
      date: dateStr,
    });
    const srcMeta = data.source_meta || {};
    const srcText = srcMeta.browser
      ? ' · ' + t('settings.web_import_status_source', {
          browser: srcMeta.browser,
          profile: srcMeta.profile || 'Default',
          os: srcMeta.os || '',
        })
      : '';
    if (summaryEl) summaryEl.textContent = baseText + srcText;

    if (warnEl) {
      if (data.low_overlap_warning) {
        const matched = Number(data.matched_chats || 0);
        const total = matched + Number(data.unmatched_entries || 0);
        const pct = Math.round(Number(data.overlap_ratio || 0) * 100);
        warnEl.textContent = t('settings.web_import_low_overlap', { matched, total, pct });
        warnEl.style.display = 'block';
      } else {
        warnEl.textContent = '';
        warnEl.style.display = 'none';
      }
    }
    if (clearBtn) clearBtn.style.display = 'inline-flex';
  }

  async function loadWebImportStatus() {
    try {
      const res = await fetch(API + '/web-import/status');
      if (!res.ok) return;
      const data = await res.json();
      _renderWebImportStatus(data);
    } catch (_) {}
  }

  async function _refreshViewerAfterWebImport() {
    try {
      const res = await fetch(API + '/chats');
      if (res.ok) {
        allChats = await res.json();
        if (currentChat) {
          const updated = allChats.find(
            c => String(c.id) === String(currentChat.id) && c.type === currentChat.type
          );
          if (updated) {
            currentChat = updated;
            const titleEl = document.getElementById('chat-title');
            if (titleEl) titleEl.textContent = updated.display_name || updated.id;
            const bizBadge = document.getElementById('chat-header-business-badge');
            if (bizBadge) {
              bizBadge.style.display = 'none';
              if (updated.type === 'contact' && updated.is_business) {
                bizBadge.title = updated.business_name
                  ? `${t('chat.business_badge_title')}: ${updated.business_name}`
                  : t('chat.business_badge_title');
                bizBadge.style.display = 'inline-flex';
              }
            }
            const hdrAv = document.getElementById('chat-header-avatar');
            const isAnnHdr = updated.type === 'group' && Number(updated.group_type) === 2;
            if (hdrAv && typeof applyAvatarMedia === 'function') {
              hdrAv.style.backgroundColor = getAvatarColor(updated.phone_number || updated.id || updated.display_name);
              hdrAv.textContent = getInitials(updated.display_name);
              applyAvatarMedia(hdrAv, {
                chatType: updated.type,
                chatId: updated.id,
                phone: updated.phone_number,
                avatarV: updated.avatar_v,
                hasAvatar: Boolean(updated.has_avatar) && !isAnnHdr,
              });
            }
            if (updated.type === 'group' && typeof selectChat === 'function') {
              selectChat(updated, null);
            }
          }
        }
        if (typeof currentNavTab === 'undefined' || currentNavTab === 'chats') {
          if (typeof renderChatList === 'function') renderChatList();
        } else if (currentNavTab === 'archived' && typeof renderArchivedList === 'function') {
          renderArchivedList(document.getElementById('search-input')?.value || '');
        } else if (currentNavTab === 'communities' && typeof renderCommunitiesList === 'function') {
          renderCommunitiesList();
        } else if (currentNavTab === 'calls' && typeof loadCallsList === 'function') {
          loadCallsList(true);
        } else if (currentNavTab === 'starred' && typeof loadStarredList === 'function') {
          loadStarredList(true);
        }
      }
    } catch (_) {}

    const infoPanel = document.getElementById('chat-info-panel');
    if (infoPanel && infoPanel.classList.contains('open') && typeof openChatInfo === 'function') {
      openChatInfo();
    }
    if (typeof _invalidateContactsCacheAndRefresh === 'function') {
      _invalidateContactsCacheAndRefresh();
    }
  }

  async function _uploadWebImportFile(file) {
    if (!file || !file.name.toLowerCase().endsWith('.zip')) {
      _setWebImportFeedback(t('settings.web_import_invalid_ext'), true);
      return;
    }
    const pickBtn = document.getElementById('web-import-pick-btn');
    const clearBtn = document.getElementById('web-import-clear-btn');
    if (pickBtn) pickBtn.disabled = true;
    if (clearBtn) clearBtn.disabled = true;
    _setWebImportFeedback(t('settings.web_import_uploading'), false);

    try {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch(API + '/web-import/upload', { method: 'POST', body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        _setWebImportFeedback(
          t('settings.web_import_failed', { error: data.error || `HTTP ${res.status}` }),
          true
        );
        return;
      }
      await _refreshViewerAfterWebImport();
      _renderWebImportStatus(data);
      _setWebImportFeedback(
        t('settings.web_import_done', {
          contacts: Number(data.contacts_count || 0),
          groups: Number(data.groups_count || 0),
          avatars: Number(data.avatars_count || 0),
        }),
        false
      );
    } catch (err) {
      _setWebImportFeedback(
        t('settings.web_import_failed', { error: err?.message || 'Network error' }),
        true
      );
    } finally {
      if (pickBtn) pickBtn.disabled = false;
      if (clearBtn) clearBtn.disabled = false;
    }
  }

  const webPickBtn = document.getElementById('web-import-pick-btn');
  const webFileInput = document.getElementById('web-import-file-input');
  const webDropzone = document.getElementById('web-import-dropzone');
  const webClearBtn = document.getElementById('web-import-clear-btn');

  if (webPickBtn && webFileInput) {
    webPickBtn.addEventListener('click', () => {
      webFileInput.value = '';
      webFileInput.click();
    });
    webFileInput.addEventListener('change', () => {
      const file = webFileInput.files && webFileInput.files[0];
      if (file) _uploadWebImportFile(file);
    });
  }

  if (webDropzone) {
    webDropzone.addEventListener('dragover', e => {
      e.preventDefault();
      webDropzone.classList.add('is-dragover');
    });
    webDropzone.addEventListener('dragleave', () => {
      webDropzone.classList.remove('is-dragover');
    });
    webDropzone.addEventListener('drop', e => {
      e.preventDefault();
      webDropzone.classList.remove('is-dragover');
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (file) _uploadWebImportFile(file);
    });
  }

  if (webClearBtn) {
    webClearBtn.addEventListener('click', async () => {
      if (!confirm(t('settings.web_import_clear_confirm'))) return;
      webClearBtn.disabled = true;
      try {
        const res = await fetch(API + '/web-import', { method: 'DELETE' });
        const data = await res.json().catch(() => ({}));
        if (res.ok) {
          await _refreshViewerAfterWebImport();
          _renderWebImportStatus({ has_data: false });
          _setWebImportFeedback(t('settings.web_import_cleared'), false);
        } else {
          _setWebImportFeedback(
            t('settings.web_import_failed', { error: data.error || `HTTP ${res.status}` }),
            true
          );
        }
      } catch (err) {
        _setWebImportFeedback(
          t('settings.web_import_failed', { error: err?.message || 'Network error' }),
          true
        );
      }
      webClearBtn.disabled = false;
    });
  }

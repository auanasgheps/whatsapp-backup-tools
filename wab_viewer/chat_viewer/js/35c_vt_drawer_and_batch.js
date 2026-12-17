  // ---- Per-Chat Voice Transcription Drawer & Batch Poller ----------------

  let _vtPollTimer = null;
  let _vtBannerHideTimer = null;
  let _vtBatchRunning = false;
  let _vtBatchPaused = false;
  let _vtLastState = null;
  let _vtDrawerOrigChatKey = null;
  let _vtDrawerOrigPrefs = null;

  async function resumeVtProgressPollIfRunning() {
    try {
      const res = await fetch(API + '/transcribe/progress');
      if (!res.ok) return;
      const st = await res.json();
      const active = Boolean(st.running || st.sweep_active);
      _vtBatchRunning = active;
      _vtBatchPaused = Boolean(st.paused);
      _vtLastState = st;
      if (active) {
        _startVtProgressPoll();
      }
    } catch (_) {}
  }

  function _syncDrawerLiveProgress(st) {
    const liveCard = document.getElementById('vt-drawer-live-progress');
    if (!liveCard) return;
    const isThisChat = Boolean(
      st && st.running && currentChat
      && String(st.chat_id) === String(currentChat.id)
      && st.chat_type === currentChat.type
    );
    if (!isThisChat) {
      liveCard.style.display = 'none';
      return;
    }
    liveCard.style.display = 'flex';
    liveCard.classList.toggle('is-paused', Boolean(st.paused));
    const total = Math.max(0, Number(st.total) || 0);
    const processed = Math.max(0, Number(st.processed) || 0);
    const pct = total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0;
    const liveText = document.getElementById('vt-drawer-live-text');
    const livePct = document.getElementById('vt-drawer-live-pct');
    const liveFill = document.getElementById('vt-drawer-live-fill');
    const liveTrack = document.getElementById('vt-drawer-live-track');
    const drawerPauseBtn = document.getElementById('vt-drawer-pause-btn');
    const drawerCancelBtn = document.getElementById('vt-drawer-cancel-btn');

    if (liveText) {
      const key = st.paused
        ? 'vt.batch_paused'
        : (st.mode === 'cleanup' ? 'vt.cleanup_progress' : 'vt.batch_progress');
      liveText.textContent = t(key, { done: processed, total });
    }
    if (livePct) livePct.textContent = `${pct}%`;
    if (liveFill) liveFill.style.width = `${pct}%`;
    if (liveTrack) liveTrack.setAttribute('aria-valuenow', String(pct));
    if (drawerPauseBtn) {
      drawerPauseBtn.disabled = Boolean(st.cancel_requested);
      drawerPauseBtn.textContent = st.paused ? t('vt.resume') : t('vt.pause');
    }
    if (drawerCancelBtn) {
      drawerCancelBtn.disabled = Boolean(st.cancel_requested);
      drawerCancelBtn.textContent = st.cancel_requested ? '…' : t('common.cancel');
    }
  }

  function closeChatTranscriptionDrawer() {
    _vtDrawerOrigChatKey = null;
    _vtDrawerOrigPrefs = null;
    const drawer = document.getElementById('chat-transcription-drawer');
    if (drawer) {
      drawer.classList.remove('open');
      drawer.style.display = 'none';
    }
  }

  async function openChatTranscriptionDrawer() {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    const reqChatKey = `${reqChatType}:${reqChatId}`;
    if (typeof closeChatMenu === 'function') closeChatMenu();
    if (typeof closeChatInfo === 'function') closeChatInfo();
    if (typeof closeChatStarred === 'function') closeChatStarred();
    if (typeof closeChatExportDrawer === 'function') closeChatExportDrawer();

    const drawer = document.getElementById('chat-transcription-drawer');
    if (!drawer) return;
    drawer.style.display = 'flex';
    drawer.classList.add('open');

    const unconfNote = document.getElementById('vt-drawer-unconfigured-note');
    if (unconfNote) unconfNote.style.display = isVtConfigured() ? 'none' : 'flex';

    const cleanupConfigured = isVtCleanupConfigured();
    const autoCleanupEl = document.getElementById('vt-chat-auto-cleanup');
    const autoCleanupSection = document.getElementById('vt-chat-auto-cleanup-section');
    if (autoCleanupEl) {
      autoCleanupEl.disabled = !cleanupConfigured;
    }
    if (autoCleanupSection) {
      autoCleanupSection.classList.toggle('is-disabled', !cleanupConfigured);
      autoCleanupSection.title = cleanupConfigured ? '' : t('vt.cleanup_unconfigured_hint');
    }

    try {
      const params = new URLSearchParams({ chat_id: reqChatId, chat_type: reqChatType });
      const [res, progRes] = await Promise.all([
        fetch(API + '/transcribe/chat-prefs?' + params),
        fetch(API + '/transcribe/progress').catch(() => null),
      ]);
      const data = await res.json();
      if (!res.ok) return;
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      let anyBatchRunning = _vtBatchRunning;
      let progData = _vtLastState;
      if (progRes && progRes.ok) {
        const parsed = await progRes.json().catch(() => null);
        if (parsed) {
          progData = parsed;
          anyBatchRunning = Boolean(parsed.running || parsed.sweep_active);
          _vtBatchRunning = anyBatchRunning;
          _vtBatchPaused = Boolean(parsed.paused);
          _vtLastState = parsed;
        }
      }
      const doneCount = data.summary?.done ?? 0;
      const pendCount = data.summary?.pending ?? 0;
      const missingCount = data.summary?.missing ?? 0;
      const failedCount = data.summary?.failed ?? 0;
      const archivedCount = data.summary?.archived ?? (doneCount + pendCount);

      document.getElementById('vt-sum-done').textContent = String(doneCount);
      document.getElementById('vt-sum-pending').textContent = String(pendCount);
      document.getElementById('vt-sum-missing').textContent = String(missingCount);

      const covBox = document.getElementById('vt-drawer-coverage');
      const covText = document.getElementById('vt-drawer-coverage-text');
      const covPct = document.getElementById('vt-drawer-coverage-pct');
      const covFill = document.getElementById('vt-drawer-coverage-fill');
      const covTrack = document.getElementById('vt-drawer-coverage-track');
      if (covBox) {
        if (archivedCount > 0) {
          const pct = Math.min(100, Math.round((doneCount / archivedCount) * 100));
          covBox.style.display = 'flex';
          if (covText) {
            covText.textContent = t('vt.archived_coverage', { done: doneCount, archived: archivedCount });
          }
          if (covPct) covPct.textContent = `${pct}%`;
          if (covFill) covFill.style.width = `${pct}%`;
          if (covTrack) covTrack.setAttribute('aria-valuenow', String(pct));
        } else {
          covBox.style.display = 'none';
        }
      }

      _syncDrawerLiveProgress(progData);

      const batchBtn = document.getElementById('vt-batch-transcribe-btn');
      if (batchBtn) {
        batchBtn.textContent = t('vt.transcribe_pending_count', { count: pendCount });
        batchBtn.disabled = anyBatchRunning || !isVtConfigured() || pendCount === 0;
      }

      const retryFailedBtn = document.getElementById('vt-retry-failed-chat-btn');
      if (retryFailedBtn) {
        if (failedCount > 0) {
          retryFailedBtn.style.display = 'block';
          retryFailedBtn.textContent = t('vt.retry_failed_count', { count: failedCount });
          retryFailedBtn.disabled = anyBatchRunning || !isVtConfigured();
        } else {
          retryFailedBtn.style.display = 'none';
        }
      }

      const cleanBatchBtn = document.getElementById('vt-batch-cleanup-btn');
      const uncleaned = data.summary?.uncleaned ?? 0;
      if (cleanBatchBtn) {
        if (uncleaned > 0) {
          cleanBatchBtn.style.display = 'block';
          cleanBatchBtn.textContent = t('vt.cleanup_existing_count', { count: uncleaned });
          cleanBatchBtn.disabled = anyBatchRunning || !cleanupConfigured;
          cleanBatchBtn.title = cleanupConfigured ? '' : t('vt.cleanup_unconfigured_hint');
        } else {
          cleanBatchBtn.style.display = 'none';
        }
      }

      const clearChatBtn = document.getElementById('vt-clear-chat-btn');
      if (clearChatBtn) {
        clearChatBtn.disabled = doneCount === 0 || anyBatchRunning;
      }

      const autoTranscribeEl = document.getElementById('vt-chat-auto-transcribe');
      const schedNote = document.getElementById('vt-drawer-schedule-note');
      if (schedNote) {
        if (data.schedule && data.schedule.enabled) {
          schedNote.style.display = 'block';
          schedNote.textContent = t('vt.drawer_schedule_window', {
            start: data.schedule.start,
            end: data.schedule.end
          });
        } else {
          schedNote.style.display = 'none';
        }
      }

      const langEl = document.getElementById('vt-chat-language');
      const promptEl = document.getElementById('vt-chat-prompt');
      const replEl = document.getElementById('vt-chat-replacements');
      const freshOpen = _vtDrawerOrigChatKey !== reqChatKey || !_vtDrawerOrigPrefs;
      const nextOrig = {
        auto_cleanup: Boolean(data.auto_cleanup),
        auto_transcribe: Boolean(data.auto_transcribe),
        language: data.language || '',
        prompt: data.prompt || '',
        replacements: data.replacements || '',
      };
      if (freshOpen || !autoTranscribeEl || autoTranscribeEl.checked === _vtDrawerOrigPrefs.auto_transcribe) {
        if (autoTranscribeEl) autoTranscribeEl.checked = nextOrig.auto_transcribe;
      }
      if (freshOpen || !autoCleanupEl || autoCleanupEl.checked === _vtDrawerOrigPrefs.auto_cleanup) {
        if (autoCleanupEl) autoCleanupEl.checked = nextOrig.auto_cleanup;
      }
      if (freshOpen || !langEl || langEl.value === _vtDrawerOrigPrefs.language) {
        if (langEl) langEl.value = nextOrig.language;
      }
      if (freshOpen || !promptEl || promptEl.value === _vtDrawerOrigPrefs.prompt) {
        if (promptEl) promptEl.value = nextOrig.prompt;
      }
      if (freshOpen || !replEl || replEl.value === _vtDrawerOrigPrefs.replacements) {
        if (replEl) replEl.value = nextOrig.replacements;
      }
      _vtDrawerOrigChatKey = reqChatKey;
      _vtDrawerOrigPrefs = nextOrig;
    } catch (_) {}
  }

  function _hydrateVisibleBatchResults(results) {
    if (!Array.isArray(results) || !results.length) return;
    const scroll = document.getElementById('message-scroll');
    results.forEach(vt => {
      if (!currentChat || String(vt.chat_id) !== String(currentChat.id) || vt.chat_type !== currentChat.type) {
        return;
      }
      const msgObj = msgList.find(m => Number(m.msg_id) === Number(vt.msg_id));
      if (msgObj) {
        delete msgObj._vtStreamState;
        msgObj.transcription = vt;
      }
      const row = document.querySelector(`.msg-row[data-msg-id="${CSS.escape(String(vt.msg_id))}"]`);
      if (!row) return;
      const player = row.querySelector('.voice-player');
      if (!player || typeof player._vtRender !== 'function') return;

      const oldHeight = row.offsetHeight;
      player._vtRender();
      _adjustScrollForRowDelta(scroll, row, oldHeight);
    });
  }

  function _hydrateActiveBatchStream(activeStream) {
    if (!activeStream || !currentChat) return;
    if (!_isVoiceMsgDisplayed(activeStream.chat_id, activeStream.chat_type, activeStream.msg_id)) {
      return;
    }
    const msgObj = msgList.find(m => Number(m.msg_id) === Number(activeStream.msg_id));
    if (msgObj) {
      msgObj._vtStreamState = {
        active: true,
        text: String(activeStream.text || ''),
        stage: String(activeStream.stage || 'transcribing'),
        showLoading: true,
      };
    }
    const row = document.querySelector(`.msg-row[data-msg-id="${CSS.escape(String(activeStream.msg_id))}"]`);
    if (!row) return;
    const player = row.querySelector('.voice-player');
    if (!player || typeof player._vtRenderStreaming !== 'function') return;
    player._vtRenderStreaming(activeStream.text || '', activeStream.stage || 'transcribing');
  }

  const VT_RING_CIRC = 2 * Math.PI * 9.5;

  function _startVtProgressPoll() {
    if (_vtPollTimer) clearTimeout(_vtPollTimer);
    if (_vtBannerHideTimer) {
      clearTimeout(_vtBannerHideTimer);
      _vtBannerHideTimer = null;
    }
    const pill = document.getElementById('vt-toolbar-pill');
    const arcEl = document.getElementById('vt-toolbar-ring-arc');
    const pctEl = document.getElementById('vt-toolbar-pill-pct');

    async function poll() {
      try {
        const visibleIds = _getVisibleVoiceMsgIds();
        const params = new URLSearchParams();
        if (currentChat && visibleIds.length) {
          params.set('chat_id', currentChat.id);
          params.set('chat_type', currentChat.type);
          params.set('visible_ids', visibleIds.join(','));
        }
        const qs = params.toString();
        const res = await fetch(API + '/transcribe/progress' + (qs ? '?' + qs : ''));
        const st = await res.json();
        const isActive = Boolean(st.running || st.sweep_active);
        _vtBatchRunning = isActive;
        _vtBatchPaused = Boolean(st.paused);
        _vtLastState = st;
        if (st.recent_results && st.recent_results.length) {
          _hydrateVisibleBatchResults(st.recent_results);
        }
        if (st.active_stream) {
          _hydrateActiveBatchStream(st.active_stream);
        }
        _syncDrawerLiveProgress(st);
        if (isActive) {
          if (_vtBannerHideTimer) {
            clearTimeout(_vtBannerHideTimer);
            _vtBannerHideTimer = null;
          }
          const total = Math.max(0, Number(st.total) || 0);
          const processed = Math.max(0, Number(st.processed) || 0);
          const pct = total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0;

          if (pill) {
            pill.style.display = 'inline-flex';
            pill.classList.toggle('is-paused', Boolean(st.paused));
            pill.classList.remove('is-error');
            const chatPrefix = st.chat_name ? `${st.chat_name} · ` : '';
            const failPart = st.failed > 0 ? ` · ${t('vt.failed_count', { count: st.failed })}` : '';
            const labelKey = st.paused
              ? 'vt.batch_paused'
              : (st.mode === 'cleanup' ? 'vt.cleanup_progress' : 'vt.batch_progress');
            const tip = chatPrefix + t(labelKey, { done: processed, total }) + failPart;
            pill.title = tip;
            pill.setAttribute('aria-label', tip);
          }
          if (arcEl) {
            arcEl.style.strokeDashoffset = String(VT_RING_CIRC * (1 - pct / 100));
          }
          if (pctEl) pctEl.textContent = `${pct}%`;
          _vtPollTimer = setTimeout(poll, st.active_stream ? 500 : 1200);
        } else {
          if (pill) pill.classList.remove('is-paused');
          if (st.aborted_reason && pill) {
            pill.style.display = 'inline-flex';
            pill.classList.add('is-error');
            pill.title = st.aborted_reason;
            pill.setAttribute('aria-label', st.aborted_reason);
            if (arcEl) arcEl.style.strokeDashoffset = '0';
            if (pctEl) pctEl.textContent = '!';
            _vtBannerHideTimer = setTimeout(() => {
              pill.style.display = 'none';
              pill.classList.remove('is-error');
              _vtBannerHideTimer = null;
            }, 5000);
          } else if (pill) {
            pill.style.display = 'none';
            pill.classList.remove('is-error');
          }
          const drawer = document.getElementById('chat-transcription-drawer');
          if (drawer && drawer.classList.contains('open')) {
            openChatTranscriptionDrawer();
          }
          const settingsModal = document.getElementById('settings-modal');
          if (settingsModal && settingsModal.classList.contains('open')) {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
        _vtPollTimer = setTimeout(poll, 2000);
      }
    }
    poll();
  }

  async function _toggleVtPause() {
    const endpoint = _vtBatchPaused ? '/transcribe/resume' : '/transcribe/pause';
    const drawerPauseEl = document.getElementById('vt-drawer-pause-btn');
    if (drawerPauseEl) drawerPauseEl.disabled = true;
    try {
      const res = await fetch(API + endpoint, { method: 'POST' });
      if (res.ok) {
        _vtBatchPaused = !_vtBatchPaused;
        _startVtProgressPoll();
      }
    } catch (_) {
    } finally {
      if (drawerPauseEl) drawerPauseEl.disabled = false;
    }
  }

  function _cancelVtBatch() {
    const drawerCancelEl = document.getElementById('vt-drawer-cancel-btn');
    if (drawerCancelEl) {
      drawerCancelEl.disabled = true;
      drawerCancelEl.textContent = '…';
    }
    fetch(API + '/transcribe/cancel', { method: 'POST' }).catch(() => {
      if (drawerCancelEl) {
        drawerCancelEl.disabled = false;
        drawerCancelEl.textContent = t('common.cancel');
      }
    });
  }

// ---- voice transcription: drawer actions & clear buttons ---------------

  // ---- Wire DOM Listeners ------------------------------------------------

  const vtToolbarPill = document.getElementById('vt-toolbar-pill');
  if (vtToolbarPill) {
    vtToolbarPill.addEventListener('click', () => {
      const drawer = document.getElementById('chat-transcription-drawer');
      if (drawer && drawer.classList.contains('open')) {
        closeChatTranscriptionDrawer();
      } else {
        openChatTranscriptionDrawer();
      }
    });
  }
  const vtMenuBtn = document.getElementById('chat-transcription-btn');
  if (vtMenuBtn) {
    vtMenuBtn.addEventListener('click', openChatTranscriptionDrawer);
  }
  const vtDrawerClose = document.getElementById('chat-transcription-close');
  if (vtDrawerClose) {
    vtDrawerClose.addEventListener('click', closeChatTranscriptionDrawer);
  }
  const vtDrawerOpenSettings = document.getElementById('vt-drawer-open-settings');
  if (vtDrawerOpenSettings) {
    vtDrawerOpenSettings.addEventListener('click', openSettingsAtVt);
  }
  const vtDrawerPauseBtn = document.getElementById('vt-drawer-pause-btn');
  if (vtDrawerPauseBtn) {
    vtDrawerPauseBtn.addEventListener('click', _toggleVtPause);
  }
  const vtDrawerCancelBtn = document.getElementById('vt-drawer-cancel-btn');
  if (vtDrawerCancelBtn) {
    vtDrawerCancelBtn.addEventListener('click', _cancelVtBatch);
  }
  async function _startChatBatch(onlyFailed, triggerBtn) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    const statusEl = document.getElementById('vt-chat-prefs-status');
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.classList.add('is-loading');
    }
    try {
      const res = await fetch(API + '/transcribe/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chat_id: reqChatId,
          chat_type: reqChatType,
          overwrite: false,
          only_failed: Boolean(onlyFailed)
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      if (!res.ok) {
        if (statusEl) {
          statusEl.classList.add('is-error');
          statusEl.textContent = data.error || 'Batch transcription failed';
        }
        if (triggerBtn) triggerBtn.disabled = false;
        return;
      }
      if (data.total > 0) {
        _vtBatchRunning = true;
        _vtBatchPaused = false;
        _startVtProgressPoll();
      } else {
        openChatTranscriptionDrawer();
      }
    } catch (err) {
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      if (statusEl) {
        statusEl.classList.add('is-error');
        statusEl.textContent = err?.message || 'Batch transcription failed';
      }
      if (triggerBtn) triggerBtn.disabled = false;
    } finally {
      if (triggerBtn) triggerBtn.classList.remove('is-loading');
    }
  }
  const vtBatchBtn = document.getElementById('vt-batch-transcribe-btn');
  if (vtBatchBtn) {
    vtBatchBtn.addEventListener('click', () => _startChatBatch(false, vtBatchBtn));
  }
  const vtRetryFailedChatBtn = document.getElementById('vt-retry-failed-chat-btn');
  if (vtRetryFailedChatBtn) {
    vtRetryFailedChatBtn.addEventListener('click', () => _startChatBatch(true, vtRetryFailedChatBtn));
  }
  const vtBatchCleanBtn = document.getElementById('vt-batch-cleanup-btn');
  if (vtBatchCleanBtn) {
    vtBatchCleanBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      const reqChatId = currentChat.id;
      const reqChatType = currentChat.type;
      const statusEl = document.getElementById('vt-chat-prefs-status');
      vtBatchCleanBtn.disabled = true;
      vtBatchCleanBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/chat/cleanup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: reqChatId, chat_type: reqChatType })
        });
        const data = await res.json().catch(() => ({}));
        if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
        if (!res.ok) {
          if (statusEl) {
            statusEl.classList.add('is-error');
            statusEl.textContent = data.error || 'Batch summary failed';
          }
          vtBatchCleanBtn.disabled = false;
          return;
        }
        if (data.total > 0) {
          _vtBatchRunning = true;
          _startVtProgressPoll();
        } else {
          openChatTranscriptionDrawer();
        }
      } catch (err) {
        if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
        if (statusEl) {
          statusEl.classList.add('is-error');
          statusEl.textContent = err?.message || 'Batch summary failed';
        }
        vtBatchCleanBtn.disabled = false;
      } finally {
        vtBatchCleanBtn.classList.remove('is-loading');
      }
    });
  }
  async function _saveChatVtPrefs() {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    const autoCleanup = Boolean(document.getElementById('vt-chat-auto-cleanup')?.checked);
    const autoTranscribe = Boolean(document.getElementById('vt-chat-auto-transcribe')?.checked);
    const language = document.getElementById('vt-chat-language')?.value || '';
    const prompt = document.getElementById('vt-chat-prompt')?.value || '';
    const replacements = document.getElementById('vt-chat-replacements')?.value || '';
    const statusEl = document.getElementById('vt-chat-prefs-status');
    try {
      const res = await fetch(API + '/transcribe/chat-prefs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chat_id: reqChatId,
          chat_type: reqChatType,
          auto_cleanup: autoCleanup,
          auto_transcribe: autoTranscribe,
          language,
          prompt,
          replacements
        })
      });
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      if (res.ok) {
        _vtDrawerOrigPrefs = {
          auto_cleanup: autoCleanup,
          auto_transcribe: autoTranscribe,
          language,
          prompt,
          replacements,
        };
      }
      if (res.ok && statusEl) {
        statusEl.classList.remove('is-error');
        statusEl.textContent = t('vt.saved');
        setTimeout(() => { statusEl.textContent = ''; }, 1800);
        if (autoTranscribe) {
          _startVtProgressPoll();
        }
      } else if (!res.ok && statusEl) {
        const d = await res.json().catch(() => ({}));
        if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
        statusEl.classList.add('is-error');
        statusEl.textContent = d.error || 'Save failed';
      }
    } catch (err) {
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      if (statusEl) {
        statusEl.classList.add('is-error');
        statusEl.textContent = err?.message || 'Save failed';
      }
    }
  }
  const vtChatSaveBtn = document.getElementById('vt-chat-prefs-save');
  if (vtChatSaveBtn) {
    vtChatSaveBtn.addEventListener('click', _saveChatVtPrefs);
  }
  const vtAutoTranscribeCb = document.getElementById('vt-chat-auto-transcribe');
  if (vtAutoTranscribeCb) {
    vtAutoTranscribeCb.addEventListener('change', _saveChatVtPrefs);
  }

  function _clearRenderedTranscriptions() {
    abortVtRequests();
    if (Array.isArray(msgList)) {
      msgList.forEach(m => {
        if (m) {
          if (m.transcription) m.transcription = null;
          delete m._vtInlineError;
          delete m._vtStreamState;
          delete m._vtBusyStage;
        }
      });
    }
    document.querySelectorAll('.voice-player').forEach(player => {
      _renderVoiceWrapAndAdjustScroll(player, true);
    });
  }

  const vtClearChatBtn = document.getElementById('vt-clear-chat-btn');
  if (vtClearChatBtn) {
    vtClearChatBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      if (!confirm(t('vt.clear_chat_confirm'))) return;
      if (!currentChat) return;
      const reqChatId = currentChat.id;
      const reqChatType = currentChat.type;
      const statusEl = document.getElementById('vt-chat-prefs-status');
      vtClearChatBtn.disabled = true;
      try {
        const res = await fetch(API + '/transcribe/chat', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: reqChatId, chat_type: reqChatType })
        });
        if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
          if (statusEl) {
            statusEl.classList.add('is-error');
            statusEl.textContent = errData.error || 'Clear failed';
          }
          vtClearChatBtn.disabled = false;
          return;
        }
        if (statusEl) {
          statusEl.classList.remove('is-error');
          statusEl.textContent = '';
        }
        _clearRenderedTranscriptions();
        openChatTranscriptionDrawer();
      } catch (err) {
        if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
        if (statusEl) {
          statusEl.classList.add('is-error');
          statusEl.textContent = err?.message || 'Clear failed';
        }
        vtClearChatBtn.disabled = false;
      }
    });
  }

  const vtClearAllBtn = document.getElementById('vt-clear-all-btn');
  if (vtClearAllBtn) {
    vtClearAllBtn.addEventListener('click', async () => {
      if (!confirm(t('vt.clear_all_confirm'))) return;
      vtClearAllBtn.disabled = true;
      const orig = vtClearAllBtn.textContent;
      try {
        const res = await fetch(API + '/transcribe/all', { method: 'DELETE' });
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          vtClearAllBtn.title = errData.error || 'Clear failed';
          vtClearAllBtn.textContent = errData.error || 'Error';
          setTimeout(() => { vtClearAllBtn.textContent = orig; }, 2500);
          return;
        }
        _clearRenderedTranscriptions();
        const drawer = document.getElementById('chat-transcription-drawer');
        if (drawer && drawer.classList.contains('open')) {
          openChatTranscriptionDrawer();
        }
        vtClearAllBtn.title = '';
        vtClearAllBtn.textContent = t('settings.cleared');
        setTimeout(() => { vtClearAllBtn.textContent = orig; }, 2000);
      } catch (err) {
        vtClearAllBtn.title = err?.message || 'Clear failed';
        vtClearAllBtn.textContent = err?.message || 'Error';
        setTimeout(() => { vtClearAllBtn.textContent = orig; }, 2500);
      } finally {
        vtClearAllBtn.disabled = false;
      }
    });
  }

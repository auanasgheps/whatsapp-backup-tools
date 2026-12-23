// ---- voice transcription (caption UI, word sync, drawer & settings) ------

  const VT_CAPTIONS_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M7 10h4"/><path d="M15 10h2"/><path d="M7 14h2"/><path d="M13 14h4"/></svg>';
  const VT_SPIN_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';

  function isVtConfigured() {
    return prefs.vt_enabled === '1' && Boolean((prefs.vt_stt_url || '').trim());
  }

  function isVtCleanupConfigured() {
    return prefs.vt_cleanup_enabled === '1'
      && Boolean((prefs.vt_llm_url || '').trim())
      && Boolean((prefs.vt_llm_model || '').trim());
  }

  function openSettingsAtVt() {
    if (typeof openSettingsModal === 'function') {
      openSettingsModal('voice-ai', 'settings-vt-stt-card');
      return;
    }
    const btn = document.getElementById('settings-btn');
    if (btn) btn.click();
  }

  function refreshVoiceTranscribeButtons() {
    const configured = isVtConfigured();
    document.querySelectorAll('.voice-vt-wrap').forEach(wrapEl => {
      const btn = wrapEl.querySelector('.voice-vt-btn');
      const flyout = wrapEl.querySelector('.vt-unconfigured-flyout');
      if (btn) btn.classList.toggle('is-unconfigured', !configured);
      if (flyout) flyout.style.display = configured ? 'none' : '';
    });
    document.querySelectorAll('.voice-player').forEach(player => {
      if (typeof player._vtRender === 'function') player._vtRender();
    });
    const drawer = document.getElementById('chat-transcription-drawer');
    if (drawer && drawer.classList.contains('open')) {
      openChatTranscriptionDrawer();
    }
  }

  function _resolveLiveWrap(wrap, msg, expectedChatId, expectedChatType) {
    if (expectedChatId !== undefined && expectedChatId !== null) {
      if (!currentChat || String(currentChat.id) !== String(expectedChatId) || currentChat.type !== expectedChatType) {
        return null;
      }
    }
    if (wrap && wrap.isConnected) return wrap;
    if (!currentChat || !msg) return null;
    const row = document.querySelector(`.msg-row[data-msg-id="${CSS.escape(String(msg.msg_id))}"]`);
    return row ? (row.querySelector('.voice-player') || null) : null;
  }

  function _renderVoiceWrapAndAdjustScroll(targetWrap, preferCleaned) {
    if (!targetWrap) return;
    const scroll = document.getElementById('message-scroll');
    const row = targetWrap.closest ? targetWrap.closest('.msg-row') : null;
    const oldHeight = row ? row.offsetHeight : 0;
    if (typeof targetWrap._vtRender === 'function') {
      if (typeof preferCleaned === 'boolean') {
        targetWrap._vtRender(preferCleaned);
      } else {
        targetWrap._vtRender();
      }
    }
    if (scroll && row) {
      _adjustScrollForRowDelta(scroll, row, oldHeight);
    }
  }

  function _setVoiceWrapLoadingAndAdjustScroll(targetWrap, labelKey) {
    if (!targetWrap) return;
    const scroll = document.getElementById('message-scroll');
    const row = targetWrap.closest ? targetWrap.closest('.msg-row') : null;
    const oldHeight = row ? row.offsetHeight : 0;
    if (typeof targetWrap._vtSetLoading === 'function') {
      targetWrap._vtSetLoading(labelKey);
    }
    if (scroll && row) {
      _adjustScrollForRowDelta(scroll, row, oldHeight);
    }
  }

  const _vtActiveControllers = new Set();
  function abortVtRequests() {
    _vtActiveControllers.forEach(ac => {
      try {
        ac.abort();
      } catch (_) {}
    });
    _vtActiveControllers.clear();
  }

  function _isMessageTranscribed(msg) {
    return Boolean(msg && msg.transcription && msg.transcription.status === 'done');
  }

  function _syncVoiceTranscribeBtnState(wrap, msg) {
    if (!wrap) return;
    const btn = wrap.querySelector('.voice-vt-btn');
    if (!btn) return;
    const transcribed = _isMessageTranscribed(msg || wrap._vtMsg);
    btn.classList.toggle('is-transcribed', transcribed);
    btn.disabled = transcribed;
  }

  function _setWrapControlsDisabled(wrap, disabled) {
    if (!wrap) return;
    wrap.querySelectorAll('.vt-action-btn, .vt-seg-btn, .vt-cleanup-pill, .voice-vt-btn').forEach(el => {
      if (!disabled && el.classList.contains('voice-vt-btn') && _isMessageTranscribed(wrap._vtMsg)) {
        el.disabled = true;
        return;
      }
      el.disabled = Boolean(disabled);
    });
  }

  function buildVoiceTranscribeControl(wrap, msg) {
    const container = document.createElement('div');
    container.className = 'voice-vt-wrap';

    const transcribed = _isMessageTranscribed(msg);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'voice-vt-btn'
      + (isVtConfigured() ? '' : ' is-unconfigured')
      + (transcribed ? ' is-transcribed' : '');
    btn.disabled = transcribed;
    btn.innerHTML = VT_CAPTIONS_SVG;
    btn.setAttribute('aria-label', t('vt.transcribe_btn_aria'));
    btn.title = t('vt.transcribe_btn_aria');

    const flyout = document.createElement('div');
    flyout.className = 'vt-unconfigured-flyout';
    if (isVtConfigured()) flyout.style.display = 'none';
    const flyText = document.createElement('span');
    flyText.textContent = t('vt.unconfigured_hint');
    const flyLink = document.createElement('button');
    flyLink.type = 'button';
    flyLink.className = 'vt-link-btn';
    flyLink.textContent = t('vt.open_settings');
    flyLink.addEventListener('click', (e) => {
      e.stopPropagation();
      openSettingsAtVt();
    });
    flyout.appendChild(flyText);
    flyout.appendChild(flyLink);

    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (!isVtConfigured()) {
        openSettingsAtVt();
        return;
      }
      transcribeSingleVoiceMsg(wrap, msg, false, btn);
    });

    container.appendChild(btn);
    container.appendChild(flyout);
    return container;
  }

  function _isMessageScrollVisible() {
    const scroll = document.getElementById('message-scroll');
    if (!scroll || scroll.getClientRects().length === 0) return false;
    const style = getComputedStyle(scroll);
    return style.display !== 'none' && style.visibility !== 'hidden';
  }

  function _isVoiceMsgDisplayed(chatId, chatType, msgId) {
    if (!currentChat || String(currentChat.id) !== String(chatId) || currentChat.type !== chatType) {
      return false;
    }
    if (!_isMessageScrollVisible()) return false;
    const scroll = document.getElementById('message-scroll');
    const escId = CSS.escape(String(msgId));
    const row = scroll.querySelector(`.msg-row[data-msg-id="${escId}"]`);
    if (!row || !row.isConnected || !row.querySelector('.voice-player')) return false;
    const sRect = scroll.getBoundingClientRect();
    const rRect = row.getBoundingClientRect();
    return rRect.bottom > sRect.top && rRect.top < sRect.bottom;
  }

  function _getVisibleVoiceMsgIds() {
    if (!currentChat || !_isMessageScrollVisible()) return [];
    const scroll = document.getElementById('message-scroll');
    const sRect = scroll.getBoundingClientRect();
    const ids = [];
    scroll.querySelectorAll('.msg-row[data-msg-id]').forEach(row => {
      if (!row.querySelector('.voice-player')) return;
      const rRect = row.getBoundingClientRect();
      if (rRect.bottom > sRect.top && rRect.top < sRect.bottom) {
        const idNum = Number(row.dataset.msgId);
        if (Number.isInteger(idNum)) ids.push(idNum);
      }
    });
    return ids;
  }

  function _adjustScrollForRowDelta(scroll, row, oldHeight) {
    if (!scroll || !row) return;
    const newHeight = row.offsetHeight;
    const delta = newHeight - oldHeight;
    if (delta === 0) return;
    const wasAboveViewport = (row.offsetTop + oldHeight < scroll.scrollTop);
    if (isUserAtBottom) {
      suppressScroll = true;
      scroll.scrollTop = scroll.scrollHeight;
      suppressScroll = false;
    } else if (wasAboveViewport) {
      suppressScroll = true;
      scroll.scrollTop += delta;
      suppressScroll = false;
    }
  }

  async function _readTranscribedSseResponse(res, onEvent) {
    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let eventName = '';
    let dataLines = [];
    let streamFinished = false;

    function dispatchEvent() {
      if (!dataLines.length) {
        eventName = '';
        return;
      }
      const rawData = dataLines.join('\n').trim();
      const ev = eventName || 'message';
      eventName = '';
      dataLines = [];
      if (!rawData) return;
      try {
        onEvent(ev, JSON.parse(rawData));
      } catch (_) {}
    }

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          streamFinished = true;
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        let nlIdx;
        while ((nlIdx = buffer.indexOf('\n')) !== -1) {
          const line = buffer.slice(0, nlIdx).replace(/\r$/, '');
          buffer = buffer.slice(nlIdx + 1);
          if (!line) {
            dispatchEvent();
            continue;
          }
          if (line.startsWith(':')) continue;
          const colonIdx = line.indexOf(':');
          const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
          let val = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
          if (val.startsWith(' ')) val = val.slice(1);
          if (field === 'event') {
            eventName = val.trim();
          } else if (field === 'data') {
            dataLines.push(val);
          }
        }
      }
      if (buffer) {
        const rem = buffer.replace(/\r$/, '');
        if (rem.startsWith('data:')) {
          let val = rem.slice(5);
          if (val.startsWith(' ')) val = val.slice(1);
          dataLines.push(val);
        }
      }
      dispatchEvent();
    } finally {
      if (!streamFinished) {
        reader.cancel().catch(() => {});
      }
    }
  }

  function _syncStreamedCaptionToViewport(reqChatId, reqChatType, msg, wrap) {
    if (!_isVoiceMsgDisplayed(reqChatId, reqChatType, msg.msg_id)) return;
    const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
    if (!liveWrap) return;
    const st = msg._vtStreamState;
    if (!st || !st.active) return;
    const stage = st.stage || 'transcribing';
    if (st.text && typeof liveWrap._vtRenderStreaming === 'function') {
      liveWrap._vtRenderStreaming(st.text, stage);
    } else if (st.showLoading && typeof liveWrap._vtSetLoading === 'function') {
      liveWrap._vtSetLoading(stage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing');
    }
  }

  let _vtActiveScrollListener = false;
  function _ensureStreamScrollSync() {
    if (_vtActiveScrollListener) return;
    const scroll = document.getElementById('message-scroll');
    if (!scroll) return;
    _vtActiveScrollListener = true;
    let rafQueued = false;
    scroll.addEventListener('scroll', () => {
      if (rafQueued || !currentChat || !Array.isArray(msgList)) return;
      const hasStreaming = msgList.some(m => m && m._vtStreamState && m._vtStreamState.active);
      if (!hasStreaming) return;
      rafQueued = true;
      requestAnimationFrame(() => {
        rafQueued = false;
        if (!currentChat) return;
        msgList.forEach(m => {
          if (m && m._vtStreamState && m._vtStreamState.active) {
            _syncStreamedCaptionToViewport(currentChat.id, currentChat.type, m, null);
          }
        });
      });
    }, { passive: true });
  }

  async function transcribeSingleVoiceMsg(wrap, msg, overwrite, triggerBtn) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    const prevTranscription = msg.transcription ? Object.assign({}, msg.transcription) : null;
    const hasValidExisting = Boolean(
      prevTranscription
      && prevTranscription.status === 'done'
      && (prevTranscription.raw_text || prevTranscription.cleaned_text || '').trim()
    );
    const showCaptionLoading = !hasValidExisting;
    const canStream = prefs.vt_stream_enabled === '1'
      && _isVoiceMsgDisplayed(reqChatId, reqChatType, msg.msg_id);

    _ensureStreamScrollSync();
    msg._vtBusyStage = 'transcribing';
    msg._vtStreamState = {
      active: true,
      text: '',
      stage: 'transcribing',
      showLoading: showCaptionLoading,
    };

    _setWrapControlsDisabled(wrap, true);
    if (triggerBtn && triggerBtn.classList.contains('voice-vt-btn')) {
      triggerBtn.classList.add('is-loading');
      triggerBtn.innerHTML = VT_SPIN_SVG;
    }
    if (hasValidExisting && typeof wrap._vtRender === 'function') {
      _renderVoiceWrapAndAdjustScroll(wrap);
    } else if (showCaptionLoading && typeof wrap._vtSetLoading === 'function') {
      _setVoiceWrapLoadingAndAdjustScroll(wrap, 'vt.transcribing');
    }

    function applyOutcome(ok, data, fallbackErr) {
      if (!ok || !data || !data.ok) {
        const errMsg = (data && data.error) || fallbackErr || 'Transcription failed';
        if (overwrite && hasValidExisting) {
          msg.transcription = prevTranscription;
          msg._vtInlineError = errMsg;
        } else {
          msg._vtInlineError = null;
          msg.transcription = { status: 'error', error_msg: errMsg };
        }
      } else {
        msg._vtInlineError = null;
        msg.transcription = data.transcription;
      }
    }

    const ac = new AbortController();
    _vtActiveControllers.add(ac);
    try {
      const res = await fetch(API + '/transcribe/message', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: ac.signal,
        body: JSON.stringify({
          msg_id: msg.msg_id,
          chat_id: reqChatId,
          chat_type: reqChatType,
          overwrite: Boolean(overwrite),
          stream: canStream
        })
      });
      const ctype = (res.headers.get('content-type') || '').toLowerCase();
      if (res.ok && ctype.includes('text/event-stream') && res.body) {
        let finalData = null;
        let finalError = '';
        await _readTranscribedSseResponse(res, (ev, payload) => {
          if (!payload || typeof payload !== 'object') return;
          if (ev === 'delta') {
            msg._vtStreamState.text = String(payload.text || '');
            msg._vtStreamState.stage = 'transcribing';
            _syncStreamedCaptionToViewport(reqChatId, reqChatType, msg, wrap);
          } else if (ev === 'status') {
            msg._vtStreamState.stage = String(payload.stage || 'transcribing');
            _syncStreamedCaptionToViewport(reqChatId, reqChatType, msg, wrap);
          } else if (ev === 'done') {
            finalData = payload;
          } else if (ev === 'error') {
            finalError = String(payload.error || 'Transcription failed');
          }
        });
        if (finalData) {
          applyOutcome(true, finalData, '');
        } else {
          applyOutcome(false, null, finalError || 'Transcription stream ended unexpectedly');
        }
      } else {
        const data = await res.json().catch(() => ({}));
        applyOutcome(res.ok && data.ok, data, 'Transcription failed');
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      const errMsg = err?.message || 'Network error';
      applyOutcome(false, null, errMsg);
    } finally {
      _vtActiveControllers.delete(ac);
      delete msg._vtStreamState;
      delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (liveWrap && typeof liveWrap._vtRender === 'function') {
        const hasSummary = Boolean(
          msg.transcription && msg.transcription.cleaned_text && msg.transcription.cleaned_text.trim()
        );
        _renderVoiceWrapAndAdjustScroll(liveWrap, hasSummary ? true : undefined);
      } else if (liveWrap && typeof liveWrap._vtSetLoading === 'function') {
        _setVoiceWrapLoadingAndAdjustScroll(liveWrap, null);
      }
      if (liveWrap) {
        _setWrapControlsDisabled(liveWrap, false);
      }
      if (triggerBtn && triggerBtn.isConnected && triggerBtn.classList.contains('voice-vt-btn')) {
        triggerBtn.classList.remove('is-loading');
        triggerBtn.innerHTML = VT_CAPTIONS_SVG;
        triggerBtn.disabled = _isMessageTranscribed(msg);
      }
    }
  }

  async function cleanupSingleVoiceMsg(wrap, msg, triggerBtn) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    msg._vtBusyStage = 'cleaning_up';
    _setWrapControlsDisabled(wrap, true);
    if (typeof wrap._vtRender === 'function') {
      _renderVoiceWrapAndAdjustScroll(wrap);
    } else if (typeof wrap._vtSetLoading === 'function') {
      _setVoiceWrapLoadingAndAdjustScroll(wrap, 'vt.cleaning_up');
    }
    const ac = new AbortController();
    _vtActiveControllers.add(ac);
    try {
      const res = await fetch(API + '/transcribe/cleanup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: ac.signal,
        body: JSON.stringify({
          msg_id: msg.msg_id,
          chat_id: reqChatId,
          chat_type: reqChatType
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      if (msg._vtBusyStage === 'cleaning_up') delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!res.ok || !data.ok) {
        msg._vtInlineError = data.error || 'Summary failed';
        _renderVoiceWrapAndAdjustScroll(liveWrap);
        return;
      }
      msg._vtInlineError = null;
      msg.transcription = data.transcription;
      _renderVoiceWrapAndAdjustScroll(liveWrap, true);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (msg._vtBusyStage === 'cleaning_up') delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!liveWrap) return;
      msg._vtInlineError = err?.message || 'Summary failed';
      _renderVoiceWrapAndAdjustScroll(liveWrap);
    } finally {
      _vtActiveControllers.delete(ac);
      if (msg._vtBusyStage === 'cleaning_up') delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (liveWrap) _setWrapControlsDisabled(liveWrap, false);
    }
  }

  async function deleteSingleVoiceMsg(wrap, msg) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    _setWrapControlsDisabled(wrap, true);
    const ac = new AbortController();
    _vtActiveControllers.add(ac);
    try {
      const res = await fetch(API + '/transcribe/message', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        signal: ac.signal,
        body: JSON.stringify({
          msg_id: msg.msg_id,
          chat_id: reqChatId,
          chat_type: reqChatType
        })
      });
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (res.ok) {
        msg._vtInlineError = null;
        delete msg.transcription;
        _renderVoiceWrapAndAdjustScroll(liveWrap, true);
      } else {
        const data = await res.json().catch(() => ({}));
        msg._vtInlineError = data.error || 'Delete failed';
        _renderVoiceWrapAndAdjustScroll(liveWrap);
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!liveWrap) return;
      msg._vtInlineError = err?.message || 'Delete failed';
      _renderVoiceWrapAndAdjustScroll(liveWrap);
    } finally {
      _vtActiveControllers.delete(ac);
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (liveWrap) _setWrapControlsDisabled(liveWrap, false);
    }
  }

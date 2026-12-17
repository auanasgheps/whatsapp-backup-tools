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

  function _renderVoiceWrapAndAdjustScroll(targetWrap, preserveExpand) {
    if (!targetWrap) return;
    const scroll = document.getElementById('message-scroll');
    const row = targetWrap.closest ? targetWrap.closest('.msg-row') : null;
    const oldHeight = row ? row.offsetHeight : 0;
    if (typeof targetWrap._vtRender === 'function') {
      targetWrap._vtRender(Boolean(preserveExpand));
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
      _renderVoiceWrapAndAdjustScroll(wrap, false);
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
        _renderVoiceWrapAndAdjustScroll(liveWrap, false);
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
      _renderVoiceWrapAndAdjustScroll(wrap, false);
    } else if (typeof wrap._vtSetLoading === 'function') {
      _setVoiceWrapLoadingAndAdjustScroll(wrap, 'vt.cleaning_up');
    }
    try {
      const res = await fetch(API + '/transcribe/cleanup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          msg_id: msg.msg_id,
          chat_id: reqChatId,
          chat_type: reqChatType
        })
      });
      const data = await res.json().catch(() => ({}));
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!res.ok || !data.ok) {
        msg._vtInlineError = data.error || 'Cleanup failed';
        _renderVoiceWrapAndAdjustScroll(liveWrap, false);
        return;
      }
      msg._vtInlineError = null;
      msg.transcription = data.transcription;
      _renderVoiceWrapAndAdjustScroll(liveWrap, true);
    } catch (err) {
      delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!liveWrap) return;
      msg._vtInlineError = err?.message || 'Cleanup failed';
      _renderVoiceWrapAndAdjustScroll(liveWrap, false);
    } finally {
      delete msg._vtBusyStage;
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (liveWrap) _setWrapControlsDisabled(liveWrap, false);
    }
  }

  async function deleteSingleVoiceMsg(wrap, msg) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    _setWrapControlsDisabled(wrap, true);
    try {
      const res = await fetch(API + '/transcribe/message', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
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
        _renderVoiceWrapAndAdjustScroll(liveWrap, false);
      } else {
        const data = await res.json().catch(() => ({}));
        msg._vtInlineError = data.error || 'Delete failed';
        _renderVoiceWrapAndAdjustScroll(liveWrap, false);
      }
    } catch (err) {
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (!liveWrap) return;
      msg._vtInlineError = err?.message || 'Delete failed';
      _renderVoiceWrapAndAdjustScroll(liveWrap, false);
    } finally {
      const liveWrap = _resolveLiveWrap(wrap, msg, reqChatId, reqChatType);
      if (liveWrap) _setWrapControlsDisabled(liveWrap, false);
    }
  }

  function _findActiveWordIndex(words, t) {
    if (!Array.isArray(words) || words.length === 0) return -1;
    let lo = 0;
    let hi = words.length - 1;
    let best = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const w = words[mid];
      if (t >= w.s && t <= w.e) {
        return mid;
      }
      if (t > w.e) {
        best = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (best >= 0 && best + 1 < words.length && t < words[best + 1].s && (t - words[best].e) < 0.35) {
      return best;
    }
    return -1;
  }

  function attachVoiceCaption(wrap, msg) {
    const captionEl = document.createElement('div');
    captionEl.className = 'vt-caption';
    captionEl.style.display = 'none';
    wrap.appendChild(captionEl);

    let showCleaned = true;
    let isExpanded = false;
    let wasStreamed = false;
    let activeWords = [];
    let wordSpans = [];
    let lastActiveIdx = -1;
    let rafId = null;

    function clearActiveWord() {
      if (lastActiveIdx >= 0 && wordSpans[lastActiveIdx]) {
        wordSpans[lastActiveIdx].classList.remove('is-active');
      }
      lastActiveIdx = -1;
    }

    function syncAtTime(t) {
      if (!wordSpans.length || !activeWords.length) return;
      const idx = _findActiveWordIndex(activeWords, t);
      if (idx === lastActiveIdx) return;
      if (lastActiveIdx >= 0 && wordSpans[lastActiveIdx]) {
        wordSpans[lastActiveIdx].classList.remove('is-active');
      }
      lastActiveIdx = idx;
      if (idx >= 0 && wordSpans[idx]) {
        const span = wordSpans[idx];
        span.classList.add('is-active');
        if (!isExpanded) {
          const textBox = captionEl.querySelector('.vt-caption-text');
          if (textBox && textBox.classList.contains('is-collapsed')) {
            isExpanded = true;
            textBox.classList.remove('is-collapsed');
            const expBtn = captionEl.querySelector('.vt-expand-btn');
            if (expBtn) expBtn.textContent = t('vt.collapse');
          }
        }
        const scroll = document.getElementById('message-scroll');
        if (scroll) {
          const sRect = scroll.getBoundingClientRect();
          const wRect = span.getBoundingClientRect();
          if ((wRect.top < sRect.top || wRect.bottom > sRect.bottom)
              && Math.abs(wRect.top - sRect.top) < sRect.height * 1.5) {
            span.scrollIntoView({ block: 'nearest' });
          }
        }
      }
    }

    function stopRaf() {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
    }

    function tickRaf() {
      if (!wrap.classList.contains('is-playing') || !wrap._vtAudio) {
        rafId = null;
        return;
      }
      syncAtTime(wrap._vtAudio.currentTime);
      rafId = requestAnimationFrame(tickRaf);
    }

    wrap._vtSyncPlayState = (playing) => {
      stopRaf();
      if (playing) {
        tickRaf();
      } else if (wrap._vtAudio && wrap._vtAudio.ended) {
        clearActiveWord();
      }
    };
    wrap._vtSyncTime = (sec) => {
      syncAtTime(sec);
    };

    function _buildStatusBar(labelKey, extraClass) {
      const statusDiv = document.createElement('div');
      statusDiv.className = extraClass ? `vt-status-bar ${extraClass}` : 'vt-status-bar';
      statusDiv.setAttribute('role', 'status');
      statusDiv.setAttribute('aria-live', 'polite');
      const spin = document.createElement('span');
      spin.className = 'vt-progress-spinner';
      spin.setAttribute('aria-hidden', 'true');
      const lbl = document.createElement('span');
      lbl.className = 'vt-status-label';
      lbl.textContent = t(labelKey);
      statusDiv.appendChild(spin);
      statusDiv.appendChild(lbl);
      return statusDiv;
    }

    function renderCaption(preferCleaned) {
      if (typeof preferCleaned === 'boolean') {
        showCleaned = preferCleaned;
      }
      if (wasStreamed) {
        isExpanded = true;
        wasStreamed = false;
      }
      _syncVoiceTranscribeBtnState(wrap, msg);
      const vt = msg.transcription;
      const busyStage = msg._vtBusyStage || null;
      const isBusy = Boolean(busyStage);
      captionEl.innerHTML = '';
      activeWords = [];
      wordSpans = [];
      lastActiveIdx = -1;

      if (!vt) {
        if (isBusy) {
          captionEl.style.display = 'block';
          captionEl.appendChild(_buildStatusBar(
            busyStage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing'
          ));
        } else {
          captionEl.style.display = 'none';
        }
        return;
      }
      captionEl.style.display = 'block';

      if (vt.status === 'error') {
        const errDiv = document.createElement('div');
        errDiv.className = 'vt-caption-error' + (isBusy ? ' is-busy' : '');
        errDiv.textContent = vt.error_msg || t('vt.error_generic');
        captionEl.appendChild(errDiv);

        if (isBusy) {
          captionEl.appendChild(_buildStatusBar(
            busyStage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing'
          ));
          return;
        }

        const errActions = document.createElement('div');
        errActions.className = 'vt-actions';
        const errLeft = document.createElement('div');
        errLeft.className = 'vt-actions-left';
        if (isVtConfigured()) {
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'vt-action-btn';
          retryBtn.textContent = t('vt.retranscribe');
          retryBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            transcribeSingleVoiceMsg(wrap, msg, true, retryBtn);
          });
          errLeft.appendChild(retryBtn);
        }
        errActions.appendChild(errLeft);
        const delErrBtn = document.createElement('button');
        delErrBtn.type = 'button';
        delErrBtn.className = 'vt-action-btn is-danger';
        delErrBtn.textContent = t('vt.delete');
        delErrBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          deleteSingleVoiceMsg(wrap, msg);
        });
        errActions.appendChild(delErrBtn);
        captionEl.appendChild(errActions);
        return;
      }

      const hasCleaned = Boolean(vt.cleaned_text && vt.cleaned_text.trim());
      const usingCleaned = hasCleaned && showCleaned;
      const text = usingCleaned ? vt.cleaned_text : (vt.raw_text || '');
      const words = usingCleaned && Array.isArray(vt.clean_words) && vt.clean_words.length
        ? vt.clean_words
        : (Array.isArray(vt.raw_words) ? vt.raw_words : []);

      if (!text.trim()) {
        const emptyDiv = document.createElement('div');
        emptyDiv.className = 'vt-caption-empty' + (isBusy ? ' is-busy' : '');
        emptyDiv.textContent = t('vt.no_speech');
        captionEl.appendChild(emptyDiv);
      } else {
        const header = document.createElement('div');
        header.className = 'vt-caption-header';

        if (hasCleaned) {
          const seg = document.createElement('div');
          seg.className = 'vt-seg-control';
          seg.setAttribute('role', 'tablist');
          seg.setAttribute('aria-label', t('vt.version_aria'));

          const cleanSegBtn = document.createElement('button');
          cleanSegBtn.type = 'button';
          cleanSegBtn.className = 'vt-seg-btn' + (usingCleaned ? ' is-active' : '');
          cleanSegBtn.setAttribute('role', 'tab');
          cleanSegBtn.setAttribute('aria-selected', usingCleaned ? 'true' : 'false');
          cleanSegBtn.disabled = isBusy;
          cleanSegBtn.textContent = '✨ ' + t('vt.show_cleaned');
          cleanSegBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (!usingCleaned) renderCaption(true);
          });

          const origSegBtn = document.createElement('button');
          origSegBtn.type = 'button';
          origSegBtn.className = 'vt-seg-btn' + (!usingCleaned ? ' is-active is-raw' : '');
          origSegBtn.setAttribute('role', 'tab');
          origSegBtn.setAttribute('aria-selected', !usingCleaned ? 'true' : 'false');
          origSegBtn.disabled = isBusy;
          origSegBtn.textContent = t('vt.show_original');
          origSegBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (usingCleaned) renderCaption(false);
          });

          seg.appendChild(cleanSegBtn);
          seg.appendChild(origSegBtn);
          header.appendChild(seg);
        } else {
          const origBadge = document.createElement('span');
          origBadge.className = 'vt-version-badge';
          origBadge.textContent = t('vt.show_original');
          header.appendChild(origBadge);

          if (isVtCleanupConfigured() && !isBusy) {
            const cleanBtn = document.createElement('button');
            cleanBtn.type = 'button';
            cleanBtn.className = 'vt-cleanup-pill';
            cleanBtn.textContent = '✨ ' + t('vt.clean_up');
            cleanBtn.addEventListener('click', (e) => {
              e.stopPropagation();
              cleanupSingleVoiceMsg(wrap, msg, cleanBtn);
            });
            header.appendChild(cleanBtn);
          }
        }
        captionEl.appendChild(header);

        const textBox = document.createElement('div');
        textBox.className = 'vt-caption-text '
          + (usingCleaned ? 'is-cleaned' : 'is-raw')
          + (isBusy ? ' is-busy' : '');
        const isLong = text.length > 240;
        if (isLong && !isExpanded) {
          textBox.classList.add('is-collapsed');
        }

        if (words.length > 0 && vt.timing_kind !== 'none') {
          activeWords = words;
          words.forEach((wObj, idx) => {
            if (idx > 0) textBox.appendChild(document.createTextNode(' '));
            const span = document.createElement('span');
            span.className = 'vt-word';
            span.textContent = wObj.w;
            span.dataset.start = String(wObj.s);
            span.dataset.end = String(wObj.e);
            span.title = `${Number(wObj.s || 0).toFixed(1)}s`;
            span.addEventListener('click', (e) => {
              e.stopPropagation();
              if (msg._vtBusyStage || !wrap._vtAudio || wrap.classList.contains('is-unavailable')) return;
              const startSec = Math.max(0, Number(wObj.s) || 0);
              wrap._vtAudio.currentTime = startSec;
              if (typeof wrap._vtUpdateProgress === 'function') {
                wrap._vtUpdateProgress(startSec);
              }
              syncAtTime(startSec);
              if (typeof wrap._vtStartPlayback === 'function') {
                wrap._vtStartPlayback();
              }
            });
            textBox.appendChild(span);
            wordSpans.push(span);
          });
        } else {
          textBox.textContent = text;
        }
        captionEl.appendChild(textBox);

        if (isLong) {
          const expBtn = document.createElement('button');
          expBtn.type = 'button';
          expBtn.className = 'vt-expand-btn';
          expBtn.disabled = isBusy;
          expBtn.textContent = isExpanded ? t('vt.collapse') : t('vt.show_more');
          expBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            isExpanded = !isExpanded;
            textBox.classList.toggle('is-collapsed', !isExpanded);
            expBtn.textContent = isExpanded ? t('vt.collapse') : t('vt.show_more');
          });
          captionEl.appendChild(expBtn);
        }
      }

      if (msg._vtInlineError) {
        const inlineErr = document.createElement('div');
        inlineErr.className = 'vt-caption-inline-error';
        inlineErr.setAttribute('role', 'alert');
        inlineErr.textContent = msg._vtInlineError;
        captionEl.appendChild(inlineErr);
      }

      if (isBusy) {
        captionEl.appendChild(_buildStatusBar(
          busyStage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing'
        ));
        return;
      }

      const actions = document.createElement('div');
      actions.className = 'vt-actions';
      const leftActions = document.createElement('div');
      leftActions.className = 'vt-actions-left';

      if (text.trim()) {
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'vt-action-btn';
        copyBtn.textContent = t('vt.copy');
        copyBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(() => {
              const orig = copyBtn.textContent;
              copyBtn.textContent = t('vt.copied');
              setTimeout(() => { copyBtn.textContent = orig; }, 1400);
            }).catch(() => {});
          }
        });
        leftActions.appendChild(copyBtn);
      }

      if (isVtConfigured()) {
        const reBtn = document.createElement('button');
        reBtn.type = 'button';
        reBtn.className = 'vt-action-btn';
        reBtn.textContent = t('vt.retranscribe');
        reBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          transcribeSingleVoiceMsg(wrap, msg, true, reBtn);
        });
        leftActions.appendChild(reBtn);
      }

      actions.appendChild(leftActions);

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'vt-action-btn is-danger';
      delBtn.textContent = t('vt.delete');
      delBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        deleteSingleVoiceMsg(wrap, msg);
      });
      actions.appendChild(delBtn);

      captionEl.appendChild(actions);
    }

    wrap._vtSetLoading = (labelKey) => {
      const existing = captionEl.querySelector('.vt-status-bar');
      if (existing) existing.remove();
      if (!labelKey) {
        if (!msg.transcription) {
          captionEl.style.display = 'none';
        }
        return;
      }
      captionEl.style.display = 'block';
      if (!msg.transcription) {
        captionEl.innerHTML = '';
      }
      captionEl.appendChild(_buildStatusBar(labelKey));
    };

    wrap._vtRenderStreaming = (text, stage) => {
      const safeText = String(text || '');
      const labelKey = stage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing';
      if (!safeText) {
        if (msg.transcription) {
          renderCaption();
        } else {
          wrap._vtSetLoading(labelKey);
        }
        return;
      }
      wasStreamed = true;
      const scroll = document.getElementById('message-scroll');
      const row = wrap.closest('.msg-row');
      const oldHeight = row ? row.offsetHeight : 0;

      captionEl.style.display = 'block';
      let streamBox = captionEl.querySelector('.vt-caption-streaming');
      let textEl;
      let lbl;
      if (!streamBox) {
        captionEl.innerHTML = '';
        streamBox = document.createElement('div');
        streamBox.className = 'vt-caption-streaming';

        textEl = document.createElement('div');
        textEl.className = 'vt-caption-text is-raw vt-caption-streaming-text';
        streamBox.appendChild(textEl);

        const statusRow = _buildStatusBar(labelKey, 'vt-stream-status');
        lbl = statusRow.querySelector('.vt-status-label');
        streamBox.appendChild(statusRow);

        captionEl.appendChild(streamBox);
      } else {
        textEl = streamBox.querySelector('.vt-caption-streaming-text');
        lbl = streamBox.querySelector('.vt-status-label');
      }
      if (textEl && textEl.textContent !== safeText) {
        textEl.textContent = safeText;
      }
      const nextLabel = t(labelKey);
      if (lbl && lbl.textContent !== nextLabel) {
        lbl.textContent = nextLabel;
      }
      if (scroll && row) {
        _adjustScrollForRowDelta(scroll, row, oldHeight);
      }
    };

    wrap._vtRender = renderCaption;
    wrap._vtExpandCaption = () => {
      isExpanded = true;
      const textBox = captionEl.querySelector('.vt-caption-text');
      if (textBox) textBox.classList.remove('is-collapsed');
      const expBtn = captionEl.querySelector('.vt-expand-btn');
      if (expBtn) expBtn.textContent = t('vt.collapse');
    };

    if (msg._vtStreamState && msg._vtStreamState.active) {
      if (msg._vtStreamState.text) {
        wrap._vtRenderStreaming(msg._vtStreamState.text, msg._vtStreamState.stage);
      } else if (msg.transcription) {
        renderCaption(true);
      } else if (msg._vtStreamState.showLoading) {
        wrap._vtSetLoading(
          msg._vtStreamState.stage === 'cleaning_up' ? 'vt.cleaning_up' : 'vt.transcribing'
        );
      }
    } else if (msg.transcription || msg._vtBusyStage) {
      renderCaption(true);
    }
  }

  function highlightAndSeekVoiceMatch(row, query) {
    if (!row || !query) return;
    const player = row.querySelector('.voice-player');
    if (!player) return;
    if (typeof player._vtExpandCaption === 'function') {
      player._vtExpandCaption();
    }
    const qTokens = query.toLowerCase().split(/\s+/).map(s => s.replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, '')).filter(Boolean);
    if (!qTokens.length) return;
    const spans = Array.from(player.querySelectorAll('.vt-word'));
    spans.forEach(s => s.classList.remove('vt-search-hit'));
    let firstHit = null;
    for (const sp of spans) {
      const wNorm = sp.textContent.toLowerCase().replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, '');
      if (qTokens.some(qt => wNorm === qt || (qt.length >= 3 && wNorm.includes(qt)))) {
        sp.classList.add('vt-search-hit');
        if (!firstHit) firstHit = sp;
      }
    }
    if (firstHit && player._vtAudio) {
      const startSec = Math.max(0, Number(firstHit.dataset.start) || 0);
      const applySeek = () => {
        player._vtAudio.currentTime = startSec;
        if (typeof player._vtUpdateProgress === 'function') {
          player._vtUpdateProgress(startSec);
        }
        if (typeof player._vtSyncTime === 'function') {
          player._vtSyncTime(startSec);
        }
      };
      if (player._vtAudio.readyState >= 1) {
        applySeek();
      } else {
        player._vtAudio.addEventListener('loadedmetadata', applySeek, { once: true });
      }
    }
  }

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
          chat_id: currentChat.id,
          chat_type: currentChat.type,
          overwrite: false,
          only_failed: Boolean(onlyFailed)
        })
      });
      const data = await res.json().catch(() => ({}));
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
    } catch (_) {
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
      const statusEl = document.getElementById('vt-chat-prefs-status');
      vtBatchCleanBtn.disabled = true;
      vtBatchCleanBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/chat/cleanup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: currentChat.id, chat_type: currentChat.type })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (statusEl) {
            statusEl.classList.add('is-error');
            statusEl.textContent = data.error || 'Batch cleanup failed';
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
      } catch (_) {
        vtBatchCleanBtn.disabled = false;
      } finally {
        vtBatchCleanBtn.classList.remove('is-loading');
      }
    });
  }
  async function _saveChatVtPrefs() {
    if (!currentChat) return;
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
          chat_id: currentChat.id,
          chat_type: currentChat.type,
          auto_cleanup: autoCleanup,
          auto_transcribe: autoTranscribe,
          language,
          prompt,
          replacements
        })
      });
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
        statusEl.classList.add('is-error');
        statusEl.textContent = d.error || 'Save failed';
      }
    } catch (err) {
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
      _renderVoiceWrapAndAdjustScroll(player, false);
    });
  }

  const vtClearChatBtn = document.getElementById('vt-clear-chat-btn');
  if (vtClearChatBtn) {
    vtClearChatBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      if (!confirm(t('vt.clear_chat_confirm'))) return;
      const statusEl = document.getElementById('vt-chat-prefs-status');
      vtClearChatBtn.disabled = true;
      try {
        const res = await fetch(API + '/transcribe/chat', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: currentChat.id, chat_type: currentChat.type })
        });
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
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

  // Settings form persistence
  const _vtInputBindings = [
    ['vt-stt-url', 'vt_stt_url'],
    ['vt-stt-api-key', 'vt_stt_api_key'],
    ['vt-stt-model', 'vt_stt_model'],
    ['vt-language', 'vt_language'],
    ['vt-prompt', 'vt_prompt'],
    ['vt-replacements', 'vt_replacements'],
    ['vt-convert-wav', 'vt_convert_wav'],
    ['vt-timeout', 'vt_timeout'],
    ['vt-llm-url', 'vt_llm_url'],
    ['vt-llm-api-key', 'vt_llm_api_key'],
    ['vt-llm-model', 'vt_llm_model'],
    ['vt-schedule-start', 'vt_schedule_start'],
    ['vt-schedule-end', 'vt_schedule_end']
  ];
  _vtInputBindings.forEach(([elId, prefKey]) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.addEventListener('change', async () => {
      const prevVal = prefs[prefKey] ?? '';
      const val = el.value.trim();
      let errEl = el.parentElement ? el.parentElement.querySelector('.vt-inline-status[data-vt-validation-error="1"]') : null;
      if (errEl) errEl.remove();
      try {
        const res = await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: prefKey, value: val })
        });
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          el.value = prevVal;
          if (el.parentElement) {
            errEl = document.createElement('div');
            errEl.className = 'vt-inline-status is-error';
            errEl.dataset.vtValidationError = '1';
            errEl.setAttribute('role', 'alert');
            errEl.textContent = d.error || 'Invalid value';
            el.parentElement.appendChild(errEl);
          }
        } else {
          prefs[prefKey] = val;
          refreshVoiceTranscribeButtons();
          if (prefKey === 'vt_schedule_start' || prefKey === 'vt_schedule_end') {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
        el.value = prevVal;
      }
    });
  });

  function _bindTestConnection(btnId, statusId, kind, urlId, keyId, modelId) {
    const btn = document.getElementById(btnId);
    const statusEl = document.getElementById(statusId);
    if (!btn || !statusEl) return;
    btn.addEventListener('click', async () => {
      const url = (document.getElementById(urlId)?.value || '').trim();
      const apiKey = (document.getElementById(keyId)?.value || '').trim();
      const model = (document.getElementById(modelId)?.value || '').trim();
      btn.disabled = true;
      btn.classList.add('is-loading');
      statusEl.style.display = 'block';
      statusEl.textContent = t('vt.testing');
      try {
        const res = await fetch(API + '/transcribe/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ kind, url, api_key: apiKey, model })
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          const modelsHint = data.models && data.models.length
            ? ` (${data.models.slice(0, 3).join(', ')})`
            : '';
          statusEl.textContent = t('vt.test_ok', { endpoint: data.probed }) + modelsHint;
        } else {
          statusEl.textContent = t('vt.test_fail', { error: data.error || 'Failed' });
        }
      } catch (err) {
        statusEl.textContent = t('vt.test_fail', { error: err?.message || 'Network error' });
      } finally {
        btn.disabled = false;
        btn.classList.remove('is-loading');
      }
    });
  }
  _bindTestConnection('vt-test-stt-btn', 'vt-test-stt-status', 'stt', 'vt-stt-url', 'vt-stt-api-key', 'vt-stt-model');
  _bindTestConnection('vt-test-llm-btn', 'vt-test-llm-status', 'llm', 'vt-llm-url', 'vt-llm-api-key', 'vt-llm-model');

  // ---- Schedule Day Pills & Task Log UI ----------------------------------

  function syncVtScheduleDaysUI() {
    const container = document.getElementById('vt-schedule-days');
    if (!container) return;
    const raw = (prefs.vt_schedule_days || '0,1,2,3,4,5,6').split(',').map(s => s.trim()).filter(Boolean);
    const activeSet = new Set(raw);
    container.querySelectorAll('.vt-day-pill').forEach(btn => {
      const isOn = activeSet.has(btn.dataset.day);
      btn.classList.toggle('active', isOn);
      btn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
    });
  }

  const vtSchedDaysEl = document.getElementById('vt-schedule-days');
  if (vtSchedDaysEl) {
    vtSchedDaysEl.addEventListener('click', async (e) => {
      const btn = e.target.closest('.vt-day-pill');
      if (!btn) return;
      const day = btn.dataset.day;
      const cur = new Set((prefs.vt_schedule_days || '0,1,2,3,4,5,6').split(',').map(s => s.trim()).filter(Boolean));
      if (cur.has(day)) {
        if (cur.size <= 1) return; // keep at least one day selected
        cur.delete(day);
      } else {
        cur.add(day);
      }
      const nextVal = Array.from(cur).sort().join(',');
      const prevVal = prefs.vt_schedule_days;
      prefs.vt_schedule_days = nextVal;
      syncVtScheduleDaysUI();
      try {
        const res = await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: 'vt_schedule_days', value: nextVal })
        });
        if (!res.ok) {
          prefs.vt_schedule_days = prevVal;
          syncVtScheduleDaysUI();
          return;
        }
        loadVtTasksAndSchedule();
      } catch (_) {
        prefs.vt_schedule_days = prevVal;
        syncVtScheduleDaysUI();
      }
    });
  }

  function _formatTaskTimestamp(epochSec) {
    if (!epochSec) return '';
    try {
      const d = new Date(epochSec * 1000);
      return d.toLocaleString(undefined, {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
      });
    } catch (_) {
      return '';
    }
  }

  function _formatTaskDuration(startSec, endSec) {
    if (!startSec || !endSec || endSec < startSec) return '';
    const diff = endSec - startSec;
    if (diff < 60) return `${diff}s`;
    const mins = Math.floor(diff / 60);
    const rem = diff % 60;
    return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`;
  }

  async function loadVtTasksAndSchedule() {
    const listEl = document.getElementById('vt-tasks-list');
    const badgeEl = document.getElementById('vt-schedule-status-badge');
    const flaggedEl = document.getElementById('vt-schedule-flagged-count');
    const runNowBtn = document.getElementById('vt-run-scheduled-btn');
    const retryAllBtn = document.getElementById('vt-tasks-retry-all-btn');
    try {
      const res = await fetch(API + '/transcribe/tasks?limit=50');
      if (!res.ok) return;
      const data = await res.json();
      const sched = data.scheduler || {};
      const tasks = Array.isArray(data.tasks) ? data.tasks : [];

      if (badgeEl) {
        badgeEl.className = 'vt-status-pill';
        if (!sched.enabled) {
          badgeEl.textContent = t('vt.schedule_disabled');
        } else if (sched.in_window) {
          badgeEl.classList.add('is-active');
          badgeEl.textContent = t('vt.schedule_in_window');
        } else {
          badgeEl.textContent = t('vt.schedule_outside_window', {
            start: sched.start || '02:00',
            end: sched.end || '06:00'
          });
        }
      }
      if (flaggedEl) {
        flaggedEl.textContent = t('vt.flagged_chats_count', { count: sched.flagged_chats || 0 });
      }
      if (runNowBtn) {
        runNowBtn.disabled = Boolean(sched.running) || !isVtConfigured() || !(sched.flagged_chats > 0);
      }
      const ffmpegHintEl = document.getElementById('vt-ffmpeg-hint');
      if (ffmpegHintEl && typeof data.ffmpeg_available === 'boolean') {
        const showHint = !data.ffmpeg_available && (prefs.vt_convert_wav || 'auto') !== 'off';
        ffmpegHintEl.style.display = showHint ? 'block' : 'none';
      }

      const hasFailedTasks = Boolean(data.has_failed_chats);
      if (retryAllBtn) {
        retryAllBtn.style.display = hasFailedTasks ? 'inline-block' : 'none';
        retryAllBtn.disabled = Boolean(sched.running) || !isVtConfigured();
      }
      const railTasksBadge = document.getElementById('settings-rail-tasks-badge');
      if (railTasksBadge) {
        railTasksBadge.textContent = String(tasks.length);
        railTasksBadge.classList.toggle('is-hidden', tasks.length === 0);
      }
      const subSched = document.getElementById('settings-sub-vt-schedule');
      if (subSched) {
        subSched.dataset.taskCount = String(tasks.length);
        const winText = sched.enabled
          ? `${sched.start || '02:00'}–${sched.end || '06:00'}`
          : t('vt.off');
        subSched.textContent = tasks.length > 0 ? `${winText} · ${tasks.length}` : winText;
      }

      if (!listEl) return;
      listEl.innerHTML = '';
      if (!tasks.length) {
        const emptyDiv = document.createElement('div');
        emptyDiv.id = 'vt-tasks-empty';
        emptyDiv.className = 'vt-tasks-empty';
        emptyDiv.textContent = t('vt.task_log_empty');
        listEl.appendChild(emptyDiv);
        return;
      }

      tasks.forEach(tk => {
        const row = document.createElement('div');
        row.className = 'vt-task-item';

        const main = document.createElement('div');
        main.className = 'vt-task-main';

        const hdr = document.createElement('div');
        hdr.className = 'vt-task-header';

        const chatSpan = document.createElement('span');
        chatSpan.className = 'vt-task-chat';
        chatSpan.textContent = tk.chat_name || tk.chat_id;
        chatSpan.title = tk.chat_name || tk.chat_id;
        hdr.appendChild(chatSpan);

        const trigSpan = document.createElement('span');
        trigSpan.className = 'vt-task-trigger';
        trigSpan.textContent = t('vt.trigger_' + tk.trigger);
        hdr.appendChild(trigSpan);

        const statusSpan = document.createElement('span');
        statusSpan.className = 'vt-status-pill is-' + tk.status;
        statusSpan.textContent = t('vt.status_' + tk.status);
        hdr.appendChild(statusSpan);

        main.appendChild(hdr);

        const meta = document.createElement('div');
        meta.className = 'vt-task-meta';
        const countsText = `${tk.completed} / ${tk.total}`
          + (tk.failed > 0 ? ` · ${t('vt.failed_count', { count: tk.failed })}` : '');
        const countsSpan = document.createElement('span');
        countsSpan.textContent = countsText;
        meta.appendChild(countsSpan);

        const tsText = _formatTaskTimestamp(tk.started_at);
        if (tsText) {
          const tsSpan = document.createElement('span');
          tsSpan.textContent = tsText;
          meta.appendChild(tsSpan);
        }
        const durText = _formatTaskDuration(tk.started_at, tk.finished_at);
        if (durText) {
          const durSpan = document.createElement('span');
          durSpan.textContent = durText;
          meta.appendChild(durSpan);
        }
        main.appendChild(meta);

        if (tk.error_msg) {
          const errDiv = document.createElement('div');
          errDiv.className = 'vt-task-err';
          errDiv.textContent = tk.error_msg;
          main.appendChild(errDiv);
        }

        row.appendChild(main);

        if (tk.can_retry) {
          const actions = document.createElement('div');
          actions.className = 'vt-task-actions';
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'pref-btn vt-task-retry-btn';
          retryBtn.textContent = t('vt.retry');
          retryBtn.disabled = Boolean(sched.running) || !isVtConfigured();
          retryBtn.addEventListener('click', async () => {
            retryBtn.disabled = true;
            retryBtn.classList.add('is-loading');
            try {
              const r = await fetch(API + `/transcribe/tasks/${tk.id}/retry`, { method: 'POST' });
              const d = await r.json().catch(() => ({}));
              if (r.ok && d.total > 0) {
                _vtBatchRunning = true;
                _vtBatchPaused = false;
                _startVtProgressPoll();
              }
              loadVtTasksAndSchedule();
            } catch (_) {
              retryBtn.disabled = false;
            } finally {
              retryBtn.classList.remove('is-loading');
            }
          });
          actions.appendChild(retryBtn);
          row.appendChild(actions);
        }

        listEl.appendChild(row);
      });
    } catch (_) {}
  }

  const vtRunSchedBtn = document.getElementById('vt-run-scheduled-btn');
  if (vtRunSchedBtn) {
    vtRunSchedBtn.addEventListener('click', async () => {
      vtRunSchedBtn.disabled = true;
      vtRunSchedBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/run-scheduled', { method: 'POST' });
        if (res.ok) {
          const data = await res.json().catch(() => ({}));
          if (data.flagged_chats > 0) {
            _startVtProgressPoll();
          } else {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
      } finally {
        vtRunSchedBtn.classList.remove('is-loading');
        vtRunSchedBtn.disabled = false;
      }
    });
  }

  const vtRetryAllBtn = document.getElementById('vt-tasks-retry-all-btn');
  if (vtRetryAllBtn) {
    vtRetryAllBtn.addEventListener('click', async () => {
      vtRetryAllBtn.disabled = true;
      vtRetryAllBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/tasks/retry-failed', { method: 'POST' });
        if (res.ok) {
          const data = await res.json().catch(() => ({}));
          if (data.queued_chats > 0) {
            _startVtProgressPoll();
          } else {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
      } finally {
        vtRetryAllBtn.classList.remove('is-loading');
        vtRetryAllBtn.disabled = false;
      }
    });
  }

  const vtTasksRefreshBtn = document.getElementById('vt-tasks-refresh-btn');
  if (vtTasksRefreshBtn) {
    vtTasksRefreshBtn.addEventListener('click', loadVtTasksAndSchedule);
  }

  const vtTasksClearBtn = document.getElementById('vt-tasks-clear-btn');
  if (vtTasksClearBtn) {
    vtTasksClearBtn.addEventListener('click', async () => {
      vtTasksClearBtn.disabled = true;
      try {
        await fetch(API + '/transcribe/tasks', { method: 'DELETE' });
        loadVtTasksAndSchedule();
      } catch (_) {
      } finally {
        vtTasksClearBtn.disabled = false;
      }
    });
  }

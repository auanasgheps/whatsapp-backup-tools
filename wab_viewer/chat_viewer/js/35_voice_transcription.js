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
    const btn = document.getElementById('settings-btn');
    if (btn) btn.click();
    setTimeout(() => {
      const sec = document.getElementById('settings-vt-section');
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 60);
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

  function _resolveLiveWrap(wrap, msg) {
    if (wrap && wrap.isConnected) return wrap;
    if (!currentChat || !msg) return wrap;
    const row = document.querySelector(`.msg-row[data-msg-id="${msg.msg_id}"]`);
    return row ? (row.querySelector('.voice-player') || wrap) : wrap;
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
    wrap.querySelectorAll('.vt-action-btn, .voice-vt-btn').forEach(el => {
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

  async function transcribeSingleVoiceMsg(wrap, msg, overwrite, triggerBtn) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    _setWrapControlsDisabled(wrap, true);
    if (triggerBtn) {
      triggerBtn.classList.add('is-loading');
      if (triggerBtn.classList.contains('voice-vt-btn')) {
        triggerBtn.innerHTML = VT_SPIN_SVG;
      }
    }
    const showCaptionLoading = !(triggerBtn && triggerBtn.classList.contains('vt-action-btn'));
    if (showCaptionLoading && typeof wrap._vtSetLoading === 'function') {
      wrap._vtSetLoading('vt.transcribing');
    }
    try {
      const res = await fetch(API + '/transcribe/message', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          msg_id: msg.msg_id,
          chat_id: reqChatId,
          chat_type: reqChatType,
          overwrite: Boolean(overwrite)
        })
      });
      const data = await res.json().catch(() => ({}));
      const hasValidExisting = Boolean(
        msg.transcription
        && msg.transcription.status === 'done'
        && (msg.transcription.raw_text || msg.transcription.cleaned_text || '').trim()
      );
      if (!res.ok || !data.ok) {
        const errMsg = data.error || 'Transcription failed';
        if (overwrite && hasValidExisting) {
          msg._vtInlineError = errMsg;
        } else {
          msg._vtInlineError = null;
          msg.transcription = { status: 'error', error_msg: errMsg };
        }
      } else {
        msg._vtInlineError = null;
        msg.transcription = data.transcription;
      }
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (liveWrap && typeof liveWrap._vtRender === 'function') {
        liveWrap._vtRender();
      }
    } catch (err) {
      const hasValidExisting = Boolean(
        msg.transcription
        && msg.transcription.status === 'done'
        && (msg.transcription.raw_text || msg.transcription.cleaned_text || '').trim()
      );
      const errMsg = err?.message || 'Network error';
      if (overwrite && hasValidExisting) {
        msg._vtInlineError = errMsg;
      } else {
        msg._vtInlineError = null;
        msg.transcription = { status: 'error', error_msg: errMsg };
      }
      if (!currentChat || String(currentChat.id) !== String(reqChatId) || currentChat.type !== reqChatType) return;
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (liveWrap && typeof liveWrap._vtRender === 'function') {
        liveWrap._vtRender();
      }
    } finally {
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (liveWrap && typeof liveWrap._vtSetLoading === 'function') {
        liveWrap._vtSetLoading(null);
      }
      _setWrapControlsDisabled(liveWrap, false);
      if (triggerBtn) {
        triggerBtn.classList.remove('is-loading');
        if (triggerBtn.classList.contains('voice-vt-btn')) {
          triggerBtn.innerHTML = VT_CAPTIONS_SVG;
          triggerBtn.disabled = _isMessageTranscribed(msg);
        } else {
          triggerBtn.disabled = false;
        }
      }
    }
  }

  async function cleanupSingleVoiceMsg(wrap, msg, triggerBtn) {
    if (!currentChat) return;
    const reqChatId = currentChat.id;
    const reqChatType = currentChat.type;
    _setWrapControlsDisabled(wrap, true);
    if (triggerBtn) {
      triggerBtn.classList.add('is-loading');
    }
    if (typeof wrap._vtSetLoading === 'function') {
      wrap._vtSetLoading('vt.cleaning_up');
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
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (!res.ok || !data.ok) {
        msg._vtInlineError = data.error || 'Cleanup failed';
        if (liveWrap && typeof liveWrap._vtRender === 'function') {
          liveWrap._vtRender();
        }
        return;
      }
      msg._vtInlineError = null;
      msg.transcription = data.transcription;
      if (liveWrap && typeof liveWrap._vtRender === 'function') {
        liveWrap._vtRender(true);
      }
    } catch (err) {
      const liveWrap = _resolveLiveWrap(wrap, msg);
      msg._vtInlineError = err?.message || 'Cleanup failed';
      if (liveWrap && typeof liveWrap._vtRender === 'function') {
        liveWrap._vtRender();
      }
    } finally {
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (liveWrap && typeof liveWrap._vtSetLoading === 'function') {
        liveWrap._vtSetLoading(null);
      }
      _setWrapControlsDisabled(liveWrap, false);
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.classList.remove('is-loading');
      }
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
      const liveWrap = _resolveLiveWrap(wrap, msg);
      if (res.ok) {
        msg._vtInlineError = null;
        delete msg.transcription;
        if (liveWrap && typeof liveWrap._vtRender === 'function') {
          liveWrap._vtRender();
        }
      } else {
        const data = await res.json().catch(() => ({}));
        msg._vtInlineError = data.error || 'Delete failed';
        if (liveWrap && typeof liveWrap._vtRender === 'function') {
          liveWrap._vtRender();
        }
      }
    } catch (_) {
    } finally {
      _setWrapControlsDisabled(_resolveLiveWrap(wrap, msg), false);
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

    function renderCaption(preferCleaned) {
      if (typeof preferCleaned === 'boolean') {
        showCleaned = preferCleaned;
      }
      _syncVoiceTranscribeBtnState(wrap, msg);
      const vt = msg.transcription;
      captionEl.innerHTML = '';
      activeWords = [];
      wordSpans = [];
      lastActiveIdx = -1;

      if (!vt) {
        captionEl.style.display = 'none';
        return;
      }
      captionEl.style.display = 'block';

      if (vt.status === 'error') {
        const errDiv = document.createElement('div');
        errDiv.className = 'vt-caption-error';
        errDiv.textContent = vt.error_msg || t('vt.error_generic');
        captionEl.appendChild(errDiv);

        const errActions = document.createElement('div');
        errActions.className = 'vt-actions';
        if (isVtConfigured()) {
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'vt-action-btn';
          retryBtn.textContent = t('vt.retranscribe');
          retryBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            transcribeSingleVoiceMsg(wrap, msg, true, retryBtn);
          });
          errActions.appendChild(retryBtn);
        }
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
        emptyDiv.className = 'vt-caption-empty';
        emptyDiv.textContent = t('vt.no_speech');
        captionEl.appendChild(emptyDiv);
      } else {
        const textBox = document.createElement('div');
        textBox.className = 'vt-caption-text';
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
              if (!wrap._vtAudio || wrap.classList.contains('is-unavailable')) return;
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

      const actions = document.createElement('div');
      actions.className = 'vt-actions';

      if (isVtCleanupConfigured() && !hasCleaned && text.trim()) {
        const cleanBtn = document.createElement('button');
        cleanBtn.type = 'button';
        cleanBtn.className = 'vt-action-btn';
        cleanBtn.textContent = '✨ ' + t('vt.clean_up');
        cleanBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          cleanupSingleVoiceMsg(wrap, msg, cleanBtn);
        });
        actions.appendChild(cleanBtn);
      }

      if (hasCleaned) {
        const toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.className = 'vt-action-btn';
        toggleBtn.textContent = usingCleaned ? t('vt.show_original') : t('vt.show_cleaned');
        toggleBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          renderCaption(!usingCleaned);
        });
        actions.appendChild(toggleBtn);
      }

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
        actions.appendChild(copyBtn);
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
        actions.appendChild(reBtn);
      }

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
      const existing = captionEl.querySelector('.vt-caption-loading');
      if (existing) existing.remove();
      if (!labelKey) {
        if (!msg.transcription) {
          captionEl.style.display = 'none';
        }
        return;
      }
      captionEl.style.display = 'block';
      const loadDiv = document.createElement('div');
      loadDiv.className = 'vt-caption-loading';
      loadDiv.setAttribute('role', 'status');
      loadDiv.setAttribute('aria-live', 'polite');
      const spin = document.createElement('span');
      spin.className = 'vt-progress-spinner';
      spin.setAttribute('aria-hidden', 'true');
      const lbl = document.createElement('span');
      lbl.textContent = t(labelKey);
      loadDiv.appendChild(spin);
      loadDiv.appendChild(lbl);
      captionEl.appendChild(loadDiv);
    };

    wrap._vtRender = renderCaption;
    wrap._vtExpandCaption = () => {
      isExpanded = true;
      const textBox = captionEl.querySelector('.vt-caption-text');
      if (textBox) textBox.classList.remove('is-collapsed');
      const expBtn = captionEl.querySelector('.vt-expand-btn');
      if (expBtn) expBtn.textContent = t('vt.collapse');
    };

    if (msg.transcription) {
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

  async function resumeVtProgressPollIfRunning() {
    try {
      const res = await fetch(API + '/transcribe/progress');
      if (!res.ok) return;
      const st = await res.json();
      _vtBatchRunning = Boolean(st.running);
      if (st.running) {
        _startVtProgressPoll();
      }
    } catch (_) {}
  }

  function closeChatTranscriptionDrawer() {
    const drawer = document.getElementById('chat-transcription-drawer');
    if (drawer) {
      drawer.classList.remove('open');
      drawer.style.display = 'none';
    }
  }

  async function openChatTranscriptionDrawer() {
    if (!currentChat) return;
    if (typeof closeChatMenu === 'function') closeChatMenu();
    if (typeof closeChatInfo === 'function') closeChatInfo();
    if (typeof closeChatStarred === 'function') closeChatStarred();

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
      const params = new URLSearchParams({ chat_id: currentChat.id, chat_type: currentChat.type });
      const [res, progRes] = await Promise.all([
        fetch(API + '/transcribe/chat-prefs?' + params),
        fetch(API + '/transcribe/progress').catch(() => null),
      ]);
      const data = await res.json();
      if (!res.ok) return;
      let anyBatchRunning = _vtBatchRunning;
      if (progRes && progRes.ok) {
        const progData = await progRes.json().catch(() => null);
        if (progData) {
          anyBatchRunning = Boolean(progData.running);
          _vtBatchRunning = anyBatchRunning;
        }
      }
      const doneCount = data.summary?.done ?? 0;
      document.getElementById('vt-sum-done').textContent = String(doneCount);
      document.getElementById('vt-sum-pending').textContent = String(data.summary?.pending ?? 0);
      document.getElementById('vt-sum-missing').textContent = String(data.summary?.missing ?? 0);

      const batchBtn = document.getElementById('vt-batch-transcribe-btn');
      const pend = data.summary?.pending ?? 0;
      if (batchBtn) {
        batchBtn.textContent = t('vt.transcribe_pending_count', { count: pend });
        batchBtn.disabled = anyBatchRunning || !isVtConfigured() || pend === 0;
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
        clearChatBtn.disabled = doneCount === 0;
      }

      if (autoCleanupEl) autoCleanupEl.checked = Boolean(data.auto_cleanup);
      const langEl = document.getElementById('vt-chat-language');
      if (langEl) langEl.value = data.language || '';
      const promptEl = document.getElementById('vt-chat-prompt');
      if (promptEl) promptEl.value = data.prompt || '';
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
        msgObj.transcription = vt;
      }
      const row = document.querySelector(`.msg-row[data-msg-id="${vt.msg_id}"]`);
      if (!row) return;
      const player = row.querySelector('.voice-player');
      if (!player || typeof player._vtRender !== 'function') return;

      const oldHeight = row.offsetHeight;
      const wasAboveViewport = scroll && (row.offsetTop + oldHeight < scroll.scrollTop);
      player._vtRender();
      const newHeight = row.offsetHeight;
      const delta = newHeight - oldHeight;
      if (scroll && delta !== 0) {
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
    });
  }

  function _startVtProgressPoll() {
    if (_vtPollTimer) clearTimeout(_vtPollTimer);
    if (_vtBannerHideTimer) {
      clearTimeout(_vtBannerHideTimer);
      _vtBannerHideTimer = null;
    }
    const banner = document.getElementById('vt-progress-banner');
    const textEl = document.getElementById('vt-progress-text');
    const spinnerEl = banner ? banner.querySelector('.vt-spinner') : null;
    const cancelEl = document.getElementById('vt-progress-cancel-btn');

    async function poll() {
      try {
        const res = await fetch(API + '/transcribe/progress');
        const st = await res.json();
        _vtBatchRunning = Boolean(st.running);
        if (st.recent_results && st.recent_results.length) {
          _hydrateVisibleBatchResults(st.recent_results);
        }
        if (st.running) {
          if (_vtBannerHideTimer) {
            clearTimeout(_vtBannerHideTimer);
            _vtBannerHideTimer = null;
          }
          if (banner) banner.style.display = 'flex';
          if (spinnerEl) spinnerEl.style.display = 'inline-block';
          if (cancelEl) {
            cancelEl.style.display = 'inline-block';
            if (!st.cancel_requested) {
              cancelEl.disabled = false;
              cancelEl.textContent = t('vt.cancel');
            }
          }
          if (textEl) {
            const skipPart = st.skipped_missing > 0
              ? ` (${t('vt.skipped_count', { count: st.skipped_missing })})`
              : '';
            const labelKey = st.mode === 'cleanup' ? 'vt.cleanup_progress' : 'vt.batch_progress';
            textEl.textContent = t(labelKey, { done: st.processed, total: st.total }) + skipPart;
          }
          _vtPollTimer = setTimeout(poll, 1200);
        } else {
          if (spinnerEl) spinnerEl.style.display = 'none';
          if (cancelEl) cancelEl.style.display = 'none';
          if (st.aborted_reason && textEl && banner) {
            banner.style.display = 'flex';
            textEl.textContent = st.aborted_reason;
            _vtBannerHideTimer = setTimeout(() => {
              banner.style.display = 'none';
              _vtBannerHideTimer = null;
            }, 5000);
          } else if (banner) {
            banner.style.display = 'none';
          }
          const drawer = document.getElementById('chat-transcription-drawer');
          if (drawer && drawer.classList.contains('open')) {
            openChatTranscriptionDrawer();
          }
        }
      } catch (_) {
        _vtPollTimer = setTimeout(poll, 2000);
      }
    }
    poll();
  }

  // ---- Wire DOM Listeners ------------------------------------------------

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
  const vtCancelBtn = document.getElementById('vt-progress-cancel-btn');
  if (vtCancelBtn) {
    vtCancelBtn.addEventListener('click', () => {
      vtCancelBtn.disabled = true;
      vtCancelBtn.textContent = '…';
      fetch(API + '/transcribe/cancel', { method: 'POST' }).catch(() => {
        vtCancelBtn.disabled = false;
        vtCancelBtn.textContent = t('vt.cancel');
      });
    });
  }
  const vtBatchBtn = document.getElementById('vt-batch-transcribe-btn');
  if (vtBatchBtn) {
    vtBatchBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      const statusEl = document.getElementById('vt-chat-prefs-status');
      vtBatchBtn.disabled = true;
      vtBatchBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: currentChat.id, chat_type: currentChat.type, overwrite: false })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (statusEl) {
            statusEl.classList.add('is-error');
            statusEl.textContent = data.error || 'Batch transcription failed';
          }
          vtBatchBtn.disabled = false;
          return;
        }
        if (data.total > 0) {
          _vtBatchRunning = true;
          _startVtProgressPoll();
        } else {
          openChatTranscriptionDrawer();
        }
      } catch (_) {
        vtBatchBtn.disabled = false;
      } finally {
        vtBatchBtn.classList.remove('is-loading');
      }
    });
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
  const vtChatSaveBtn = document.getElementById('vt-chat-prefs-save');
  if (vtChatSaveBtn) {
    vtChatSaveBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      const autoCleanup = Boolean(document.getElementById('vt-chat-auto-cleanup')?.checked);
      const language = document.getElementById('vt-chat-language')?.value || '';
      const prompt = document.getElementById('vt-chat-prompt')?.value || '';
      const statusEl = document.getElementById('vt-chat-prefs-status');
      try {
        const res = await fetch(API + '/transcribe/chat-prefs', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            chat_id: currentChat.id,
            chat_type: currentChat.type,
            auto_cleanup: autoCleanup,
            language,
            prompt
          })
        });
        if (res.ok && statusEl) {
          statusEl.classList.remove('is-error');
          statusEl.textContent = t('vt.saved');
          setTimeout(() => { statusEl.textContent = ''; }, 1800);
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
    });
  }

  function _clearRenderedTranscriptions() {
    if (Array.isArray(msgList)) {
      msgList.forEach(m => {
        if (m && m.transcription) m.transcription = null;
      });
    }
    document.querySelectorAll('.voice-player').forEach(player => {
      if (typeof player._vtRender === 'function') player._vtRender();
    });
  }

  const vtClearChatBtn = document.getElementById('vt-clear-chat-btn');
  if (vtClearChatBtn) {
    vtClearChatBtn.addEventListener('click', async () => {
      if (!currentChat) return;
      if (!confirm(t('vt.clear_chat_confirm'))) return;
      vtClearChatBtn.disabled = true;
      try {
        const res = await fetch(API + '/transcribe/chat', {
          method: 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: currentChat.id, chat_type: currentChat.type })
        });
        if (!res.ok) {
          vtClearChatBtn.disabled = false;
          return;
        }
        _clearRenderedTranscriptions();
        openChatTranscriptionDrawer();
      } catch (_) {
        vtClearChatBtn.disabled = false;
      }
    });
  }

  const vtClearAllBtn = document.getElementById('vt-clear-all-btn');
  if (vtClearAllBtn) {
    vtClearAllBtn.addEventListener('click', async () => {
      if (!confirm(t('vt.clear_all_confirm'))) return;
      vtClearAllBtn.disabled = true;
      try {
        const res = await fetch(API + '/transcribe/all', { method: 'DELETE' });
        if (!res.ok) return;
        _clearRenderedTranscriptions();
        const drawer = document.getElementById('chat-transcription-drawer');
        if (drawer && drawer.classList.contains('open')) {
          openChatTranscriptionDrawer();
        }
        const orig = vtClearAllBtn.textContent;
        vtClearAllBtn.textContent = t('settings.cleared');
        setTimeout(() => { vtClearAllBtn.textContent = orig; }, 2000);
      } catch (_) {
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
    ['vt-timeout', 'vt_timeout'],
    ['vt-llm-url', 'vt_llm_url'],
    ['vt-llm-api-key', 'vt_llm_api_key'],
    ['vt-llm-model', 'vt_llm_model']
  ];
  _vtInputBindings.forEach(([elId, prefKey]) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.addEventListener('change', async () => {
      const prevVal = prefs[prefKey] ?? '';
      const val = el.value.trim();
      let errEl = el.parentElement ? el.parentElement.querySelector('.vt-inline-status.is-error') : null;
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
            errEl.setAttribute('role', 'alert');
            errEl.textContent = d.error || 'Invalid value';
            el.parentElement.appendChild(errEl);
          }
        } else {
          prefs[prefKey] = val;
          refreshVoiceTranscribeButtons();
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

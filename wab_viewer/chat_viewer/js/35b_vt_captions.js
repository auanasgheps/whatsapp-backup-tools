// ---- voice transcription: captions, word sync & search seek ------------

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

    function syncAtTime(timeSec) {
      if (!wordSpans.length || !activeWords.length) return;
      const idx = _findActiveWordIndex(activeWords, timeSec);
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
      const words = usingCleaned
        ? (Array.isArray(vt.clean_words) ? vt.clean_words : [])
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

          const trimmedText = text.trim();
          const isSummarizable = trimmedText.length >= 120 && trimmedText.split(/\s+/).length >= 20;
          if (isVtCleanupConfigured() && !isBusy && isSummarizable) {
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
    let spans = Array.from(player.querySelectorAll('.vt-word'));
    if (!spans.length && typeof player._vtRender === 'function') {
      const captionEl = player.querySelector('.vt-caption-text');
      const captionText = captionEl ? captionEl.textContent.toLowerCase() : '';
      const matchesSummary = captionEl
        && captionEl.classList.contains('is-cleaned')
        && qTokens.some(qt => captionText.includes(qt));
      if (!matchesSummary) {
        player._vtRender(false);
        if (typeof player._vtExpandCaption === 'function') {
          player._vtExpandCaption();
        }
        spans = Array.from(player.querySelectorAll('.vt-word'));
      }
    }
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

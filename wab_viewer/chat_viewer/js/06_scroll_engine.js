// ---- scroll trigger -------------------------------------------------------

  const SCROLL_VELOCITY_BOOST_PX_MS = 1.5;
  const SCROLL_VELOCITY_MAX_DT_MS = 200;

  let _lastScrollTop = 0;
  let _lastScrollTime = 0;

  /**
   * Synchronize the velocity tracker with the current scroll position after
   * programmatic jumps or anchor restores so they never fabricate velocity spikes.
   */
  function resetScrollTracker() {
    const scroll = document.getElementById('message-scroll');
    _lastScrollTop = scroll ? scroll.scrollTop : 0;
    _lastScrollTime = performance.now();
  }

  function _computeLookahead(clientHeight, scrollHeight, speedPxPerMs) {
    const base = Math.max(800, Math.round(clientHeight * 1.5));
    const raw = (speedPxPerMs > SCROLL_VELOCITY_BOOST_PX_MS)
      ? Math.max(base, Math.round(clientHeight * 2.5))
      : base;
    // Cap lookahead to <= 35% of scrollHeight so pruning 50 rows from the opposite
    // end of the 150-row window can never discard the currently visible anchor row.
    const maxSafe = Math.max(200, Math.floor(scrollHeight * 0.35));
    return Math.min(raw, maxSafe);
  }

  function _evaluateScrollEdge(scroll, btn, allowVelocityBoost) {
    // Batch all layout reads before any DOM writes to avoid forced synchronous reflows.
    const scrollTop = scroll.scrollTop;
    const scrollHeight = scroll.scrollHeight;
    const clientHeight = scroll.clientHeight;
    const offsetTop = scroll.offsetTop;
    const distFromBottom = scrollHeight - scrollTop - clientHeight;

    const now = performance.now();
    const dt = now - _lastScrollTime;
    const delta = scrollTop - _lastScrollTop;
    _lastScrollTop = scrollTop;
    _lastScrollTime = now;

    const speedPxPerMs = (allowVelocityBoost && dt > 0 && dt < SCROLL_VELOCITY_MAX_DT_MS)
      ? Math.abs(delta) / dt
      : 0;
    const lookahead = _computeLookahead(clientHeight, scrollHeight, speedPxPerMs);
    const atBottom = distFromBottom < 100;

    isUserAtBottom = atBottom;
    btn.classList.toggle('visible', !atBottom);
    syncPageHud({ scrollTop, distFromBottom, offsetTop });

    let targetDir = null;
    if (delta < 0) {
      if (scrollTop < lookahead && !noMoreOlder) targetDir = 'older';
    } else if (delta > 0) {
      if (distFromBottom < lookahead && !noMoreNewer) targetDir = 'newer';
    } else {
      if (scrollTop < 100 && !noMoreOlder) targetDir = 'older';
      else if (distFromBottom < 100 && !noMoreNewer) targetDir = 'newer';
    }

    if (!targetDir) return;
    if (loading) {
      _pendingScrollCheck = true;
      return;
    }
    loadMessages(targetDir);
  }

  /**
   * Re-evaluate edge proximity after a page finishes loading during a fast scroll.
   */
  function recheckScrollPosition() {
    if (suppressScroll || loading) return;
    const scroll = document.getElementById('message-scroll');
    const btn = document.getElementById('scroll-to-bottom');
    if (!scroll || !btn) return;
    const scrollTop = scroll.scrollTop;
    const scrollHeight = scroll.scrollHeight;
    const distFromBottom = scrollHeight - scrollTop - scroll.clientHeight;
    const lookahead = _computeLookahead(scroll.clientHeight, scrollHeight, 0);
    if (scrollTop < lookahead && !noMoreOlder && scrollTop <= distFromBottom) {
      loadMessages('older');
    } else if (distFromBottom < lookahead && !noMoreNewer && distFromBottom < scrollTop) {
      loadMessages('newer');
    }
  }

  function setupScrollTrigger() {
    const scroll = document.getElementById('message-scroll');
    const btn = document.getElementById('scroll-to-bottom');
    let scrollRafPending = false;
    scroll.addEventListener('scroll', function () {
      if (suppressScroll || scrollRafPending) return;
      scrollRafPending = true;
      requestAnimationFrame(() => {
        scrollRafPending = false;
        if (suppressScroll) return;
        hideMsgDetails();
        _evaluateScrollEdge(scroll, btn, true);
      });
    }, { passive: true });
    scroll.addEventListener('wheel', function (e) {
      if (e.deltaY < 0 && scroll.scrollTop < 100) {
        if (noMoreOlder) return;
        if (loading) {
          _pendingScrollCheck = true;
          syncPageHud(null);
          return;
        }
        loadMessages('older');
      } else if (e.deltaY > 0 && (scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight) < 100) {
        if (noMoreNewer) return;
        if (loading) {
          _pendingScrollCheck = true;
          syncPageHud(null);
          return;
        }
        loadMessages('newer');
      }
    }, { passive: true });
    btn.addEventListener('click', async () => {
      isUserAtBottom = true;
      if (noMoreNewer) {
        await _pinToBottom(_loadGen);
        resetScrollTracker();
        return;
      }
      if (_jumpAbortController) {
        _jumpAbortController.abort();
      }
      hideJumpHud();
      const gen = ++_loadGen;
      resetMessagePrefetch();
      loading = false;
      msgList = [];
      noMoreOlder = false;
      noMoreNewer = true;
      await loadMessages('older');
      await fillInitialViewport(scroll, gen);
      if (gen !== _loadGen) return;
      suppressScroll = true;
      scroll.scrollTop = scroll.scrollHeight;
      suppressScroll = false;
      resetScrollTracker();
      if (gen !== _loadGen) return;
      await _pinToBottom(gen);
      resetScrollTracker();
      if (gen === _loadGen && !noMoreOlder) {
        schedulePrefetch('older', 300);
      }
    });
  }
  setupScrollTrigger();

  function createMetaPinIcon() {
    const pinIcon = document.createElement('span');
    pinIcon.className = 'msg-meta-icon msg-pinned-icon';
    pinIcon.title = t('msg.pinned_icon');
    pinIcon.setAttribute('aria-label', t('msg.pinned_icon'));
    pinIcon.innerHTML = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="17" x2="12" y2="22"></line><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"></path></svg>';
    return pinIcon;
  }

  function createMetaStarIcon() {
    const starIcon = document.createElement('span');
    starIcon.className = 'msg-meta-icon msg-starred-icon';
    starIcon.title = t('msg.starred_icon');
    starIcon.setAttribute('aria-label', t('msg.starred_icon'));
    starIcon.innerHTML = '<svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>';
    return starIcon;
  }

  function getSenderColorClass(senderName) {
    const key = (senderName || '').trim();
    if (!key || key === 'You') return '';
    let h = 2166136261;
    for (let i = 0; i < key.length; i++) {
      h ^= key.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return 'sender-color-' + ((h >>> 0) % 10);
  }

  function createSenderEl(senderName) {
    const senderEl = document.createElement('div');
    const colorCls = (currentChat && currentChat.type === 'group') ? getSenderColorClass(senderName) : '';
    senderEl.className = colorCls ? ('msg-sender ' + colorCls) : 'msg-sender';
    senderEl.textContent = senderName || '';
    return senderEl;
  }

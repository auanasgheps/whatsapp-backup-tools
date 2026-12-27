// ---- load messages -------------------------------------------------------

  const PAGE_HUD_EDGE_PX = 48;

  let loading = false;
  let _loadingDirection = null;
  let _loadGen = 0;
  let noMoreOlder = false;
  let noMoreNewer = false;
  let isUserAtBottom = true;
  let _pendingScrollCheck = false;
  let _pageFetchController = null;

  function _createPrefetchSlot() {
    return {
      edgeKey: null,
      promise: null,
      data: null,
      usedInclusive: true,
      controller: null,
      gen: 0,
      timerId: null,
      idleId: null,
      usesIdleApi: false
    };
  }

  const _prefetch = {
    older: _createPrefetchSlot(),
    newer: _createPrefetchSlot()
  };

  function _edgeForDirection(direction) {
    if (!msgList.length) return null;
    return direction === 'older' ? msgList[0] : msgList[msgList.length - 1];
  }

  function _edgeKeyFor(edge) {
    if (!edge) return null;
    return `${edge.timestamp_ms}:${edge.msg_id}:${edge.is_preserved ? 1 : 0}`;
  }

  function _cancelPrefetchSlot(direction) {
    const slot = _prefetch[direction];
    if (!slot) return;
    if (slot.timerId !== null) {
      clearTimeout(slot.timerId);
    }
    if (slot.idleId !== null) {
      if (slot.usesIdleApi && typeof window.cancelIdleCallback === 'function') {
        window.cancelIdleCallback(slot.idleId);
      } else {
        clearTimeout(slot.idleId);
      }
    }
    if (slot.controller) {
      slot.controller.abort();
    }
    _prefetch[direction] = _createPrefetchSlot();
  }

  /**
   * Abort all in-flight pagination and prefetch requests and clear cached pages.
   */
  function resetMessagePrefetch() {
    _cancelPrefetchSlot('older');
    _cancelPrefetchSlot('newer');
    if (_pageFetchController) {
      _pageFetchController.abort();
      _pageFetchController = null;
    }
    _pendingScrollCheck = false;
    _loadingDirection = null;
    hidePageHud();
  }

  function hidePageHud() {
    const hud = document.getElementById('chat-page-hud');
    if (hud) {
      hud.classList.remove('visible');
    }
  }

  /**
   * Show the non-shifting floating loading pill only when a pagination fetch is
   * actively in flight and the user has reached the corresponding scroll edge.
   * @param {{scrollTop: number, distFromBottom: number, offsetTop: number}|null} metrics
   */
  function syncPageHud(metrics) {
    const hud = document.getElementById('chat-page-hud');
    const label = document.getElementById('chat-page-hud-text');
    if (!hud || !label) return;
    if (!loading || !_loadingDirection) {
      hud.classList.remove('visible');
      return;
    }
    const chatLoading = document.getElementById('chat-loading');
    const jumpHud = document.getElementById('chat-jump-hud');
    if (
      (chatLoading && chatLoading.style.display === 'flex') ||
      (jumpHud && jumpHud.classList.contains('visible'))
    ) {
      hud.classList.remove('visible');
      return;
    }

    let scrollTop;
    let distFromBottom;
    let offsetTop;
    if (metrics) {
      scrollTop = metrics.scrollTop;
      distFromBottom = metrics.distFromBottom;
      offsetTop = metrics.offsetTop;
    } else {
      const scroll = document.getElementById('message-scroll');
      if (!scroll) {
        hud.classList.remove('visible');
        return;
      }
      scrollTop = scroll.scrollTop;
      distFromBottom = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight;
      offsetTop = scroll.offsetTop;
    }

    const isOlder = _loadingDirection === 'older';
    const atEdge = isOlder ? (scrollTop < PAGE_HUD_EDGE_PX) : (distFromBottom < PAGE_HUD_EDGE_PX);
    if (!atEdge) {
      hud.classList.remove('visible');
      return;
    }

    label.textContent = t(isOlder ? 'chat.loading_older' : 'chat.loading_newer');
    hud.classList.toggle('is-bottom', !isOlder);
    if (isOlder) {
      const topPos = offsetTop > 0 ? (offsetTop + 10) : 70;
      hud.style.top = `${topPos}px`;
    } else {
      hud.style.top = '';
    }
    hud.classList.add('visible');
  }

  /**
   * Fetch a single page of messages from the server.
   * @param {'older'|'newer'} direction
   * @param {object|null} edge
   * @param {boolean} inclusive
   * @param {AbortSignal} signal
   * @returns {Promise<{msgs: Array<object>, usedInclusive: boolean}>}
   */
  async function _fetchMessagesPage(direction, edge, inclusive, signal) {
    const params = new URLSearchParams({
      chat_id: currentChat.id,
      chat_type: currentChat.type,
      limit: 50
    });
    // Live messages carry a positive integer id used as tie-breaker, so pages can
    // advance through many messages that share the same timestamp.
    if (edge) {
      params.set(direction === 'older' ? 'before' : 'after', edge.timestamp_ms);
      if (inclusive) {
        params.set('inclusive', '1');
      }
      if (Number.isInteger(edge.msg_id) && edge.msg_id > 0 && !edge.is_preserved) {
        params.set('cursor_id', edge.msg_id);
      }
    }
    const res = await fetch(API + '/messages?' + params, { signal });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }
    const msgs = await res.json();
    return { msgs, usedInclusive: inclusive };
  }

  function _startPrefetchFetch(direction, gen) {
    if (gen !== _loadGen || loading || !currentChat || !msgList.length) return;
    if (direction === 'older' && noMoreOlder) return;
    if (direction === 'newer' && noMoreNewer) return;

    const edge = _edgeForDirection(direction);
    const edgeKey = _edgeKeyFor(edge);
    const existing = _prefetch[direction];
    if (
      existing.gen === gen &&
      existing.edgeKey === edgeKey &&
      (existing.data !== null || existing.promise !== null)
    ) {
      return;
    }

    _cancelPrefetchSlot(direction);
    const slot = _prefetch[direction];
    slot.edgeKey = edgeKey;
    slot.gen = gen;
    slot.controller = new AbortController();

    slot.promise = (async () => {
      try {
        const result = await _fetchMessagesPage(direction, edge, true, slot.controller.signal);
        if (slot.gen !== _loadGen || _prefetch[direction] !== slot) {
          return null;
        }
        slot.data = result.msgs;
        slot.usedInclusive = result.usedInclusive;
        slot.promise = null;
        slot.controller = null;
        return result;
      } catch (_err) {
        if (_prefetch[direction] === slot) {
          _cancelPrefetchSlot(direction);
        }
        return null;
      }
    })();
  }

  /**
   * Schedule a silent 1-page read-ahead fetch into memory without mutating the DOM.
   * @param {'older'|'newer'} direction
   * @param {number} delayMs
   */
  function schedulePrefetch(direction, delayMs) {
    if (typeof STATIC_EXPORT !== 'undefined' && STATIC_EXPORT) return;
    if (!currentChat || !msgList.length) return;
    if (direction === 'older' && noMoreOlder) return;
    if (direction === 'newer' && noMoreNewer) return;

    const gen = _loadGen;
    const edge = _edgeForDirection(direction);
    const edgeKey = _edgeKeyFor(edge);
    const existing = _prefetch[direction];
    if (
      existing.gen === gen &&
      existing.edgeKey === edgeKey &&
      (existing.data !== null || existing.promise !== null || existing.timerId !== null || existing.idleId !== null)
    ) {
      return;
    }

    _cancelPrefetchSlot(direction);
    const slot = _prefetch[direction];
    slot.edgeKey = edgeKey;
    slot.gen = gen;

    const enqueueIdle = () => {
      if (_prefetch[direction] !== slot || slot.gen !== _loadGen) return;
      slot.timerId = null;
      if (typeof window.requestIdleCallback === 'function') {
        slot.usesIdleApi = true;
        slot.idleId = window.requestIdleCallback(() => {
          slot.idleId = null;
          _startPrefetchFetch(direction, gen);
        }, { timeout: 500 });
      } else {
        slot.usesIdleApi = false;
        slot.idleId = setTimeout(() => {
          slot.idleId = null;
          _startPrefetchFetch(direction, gen);
        }, 50);
      }
    };

    if (delayMs > 0) {
      slot.timerId = setTimeout(enqueueIdle, delayMs);
    } else {
      enqueueIdle();
    }
  }

  async function loadMessages(direction) {
    if (typeof STATIC_EXPORT !== 'undefined' && STATIC_EXPORT) return;
    const gen = _loadGen;
    if (loading) return;
    if (direction === 'older' && noMoreOlder) return;
    if (direction === 'newer' && noMoreNewer) return;
    loading = true;
    _loadingDirection = direction;
    syncPageHud(null);

    let didAddMessages = false;
    const edge = _edgeForDirection(direction);
    const edgeKey = _edgeKeyFor(edge);

    try {
      let pageResult = null;
      if (edge !== null) {
        const slot = _prefetch[direction];
        if (slot.gen === gen && slot.edgeKey === edgeKey && slot.data !== null) {
          pageResult = { msgs: slot.data, usedInclusive: slot.usedInclusive };
          _cancelPrefetchSlot(direction);
        } else if (slot.gen === gen && slot.edgeKey === edgeKey && slot.promise !== null) {
          const awaited = await slot.promise;
          if (gen !== _loadGen) return;
          if (awaited) {
            pageResult = awaited;
            _cancelPrefetchSlot(direction);
          }
        }
      }

      if (!pageResult) {
        if (_pageFetchController) {
          _pageFetchController.abort();
        }
        _pageFetchController = new AbortController();
        pageResult = await _fetchMessagesPage(direction, edge, true, _pageFetchController.signal);
        if (gen !== _loadGen) return;
      }

      let msgs = pageResult.msgs;
      let addedCount = mergePage(msgs);
      if (addedCount === 0 && msgs.length >= 50 && pageResult.usedInclusive && edge !== null) {
        // More than one page shares the boundary timestamp; fall back to strict < / >.
        if (_pageFetchController) {
          _pageFetchController.abort();
        }
        _pageFetchController = new AbortController();
        const strictResult = await _fetchMessagesPage(direction, edge, false, _pageFetchController.signal);
        if (gen !== _loadGen) return;
        msgs = strictResult.msgs;
        addedCount = mergePage(msgs);
      }

      if (!msgs.length || addedCount === 0) {
        if (direction === 'older') {
          noMoreOlder = true;
          _cancelPrefetchSlot('older');
        } else {
          noMoreNewer = true;
          _cancelPrefetchSlot('newer');
        }
        return;
      }

      didAddMessages = true;

      suppressScroll = true;
      try {
        const anchor = captureAnchor(direction);
        const prevLen = msgList.length;
        pruneList(direction);
        if (msgList.length < prevLen) {
          _cancelPrefetchSlot(direction === 'older' ? 'newer' : 'older');
        }
        renderWindow();
        restoreAnchor(anchor);
        if (typeof resetScrollTracker === 'function') {
          resetScrollTracker();
        }
      } finally {
        suppressScroll = false;
      }
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      console.error('loadMessages error:', err);
    } finally {
      if (gen === _loadGen) {
        loading = false;
        _loadingDirection = null;
        _pageFetchController = null;
        hidePageHud();
        if (didAddMessages) {
          if (edge !== null) {
            schedulePrefetch(direction, 0);
          }
          if (_pendingScrollCheck) {
            _pendingScrollCheck = false;
            if (typeof recheckScrollPosition === 'function') {
              requestAnimationFrame(recheckScrollPosition);
            }
          }
        } else {
          _pendingScrollCheck = false;
        }
      }
    }
  }

  /**
   * Fetch older messages when an incomplete initial cache leaves the viewport unscrollable.
   */
  async function fillInitialViewport(scroll, gen) {
    let attempts = 0;
    while (
      gen === _loadGen &&
      !noMoreOlder &&
      msgList.length > 0 &&
      msgList.length < 50 &&
      scroll.scrollHeight <= scroll.clientHeight &&
      attempts < 3
    ) {
      attempts++;
      await loadMessages('older');
    }
  }

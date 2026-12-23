// ---- load messages -------------------------------------------------------

  let loading = false;
  let _loadGen = 0;
  let noMoreOlder = false;
  let noMoreNewer = false;
  let isUserAtBottom = true;

  function showSpinner(position) {
    const el = document.createElement('div');
    el.className = 'load-spinner';
    el.id = 'load-spinner-' + position;
    el.textContent = '⟳';
    const scroll = document.getElementById('message-scroll');
    if (position === 'top') scroll.insertBefore(el, scroll.firstChild);
    else scroll.appendChild(el);
    return el;
  }

  function removeSpinner(position) {
    const el = document.getElementById('load-spinner-' + position);
    if (el) el.remove();
  }

  async function loadMessages(direction) {
    const gen = _loadGen;
    if (loading) return;
    if (direction === 'older' && noMoreOlder) return;
    if (direction === 'newer' && noMoreNewer) return;
    loading = true;

    const params = new URLSearchParams({
      chat_id: currentChat.id,
      chat_type: currentChat.type,
      limit: 50
    });
    // Live messages carry a positive integer id used as tie-breaker, so pages can
    // advance through many messages that share the same timestamp.
    const setCursor = (edge) => {
      if (Number.isInteger(edge.msg_id) && edge.msg_id > 0 && !edge.is_preserved) {
        params.set('cursor_id', edge.msg_id);
      }
    };
    if (direction === 'older' && msgList.length > 0) {
      params.set('before', msgList[0].timestamp_ms);
      params.set('inclusive', '1');
      setCursor(msgList[0]);
    } else if (direction === 'newer' && msgList.length > 0) {
      params.set('after', msgList[msgList.length - 1].timestamp_ms);
      params.set('inclusive', '1');
      setCursor(msgList[msgList.length - 1]);
    }

    showSpinner(direction === 'older' ? 'top' : 'bottom');

    try {
      let res = await fetch(API + '/messages?' + params);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}: ${res.statusText}`);
      }
      let msgs = await res.json();
      if (gen !== _loadGen) {
        removeSpinner(direction === 'older' ? 'top' : 'bottom');
        return;
      }

      let addedCount = mergePage(msgs);
      if (addedCount === 0 && msgs.length >= 50 && params.has('inclusive')) {
        // More than one page shares the boundary timestamp; fall back to strict < / >.
        params.delete('inclusive');
        res = await fetch(API + '/messages?' + params);
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}: ${res.statusText}`);
        }
        msgs = await res.json();
        if (gen !== _loadGen) {
          removeSpinner(direction === 'older' ? 'top' : 'bottom');
          return;
        }
        addedCount = mergePage(msgs);
      }

      removeSpinner(direction === 'older' ? 'top' : 'bottom');

      if (!msgs.length || addedCount === 0) {
        if (direction === 'older') noMoreOlder = true;
        else noMoreNewer = true;
        return;
      }

      suppressScroll = true;
      try {
        const anchor = captureAnchor(direction);
        pruneList(direction);
        renderWindow();
        restoreAnchor(anchor);
      } finally {
        suppressScroll = false;
      }

    } catch (err) {
      removeSpinner(direction === 'older' ? 'top' : 'bottom');
      console.error('loadMessages error:', err);
    } finally {
      if (gen === _loadGen) {
        loading = false;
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

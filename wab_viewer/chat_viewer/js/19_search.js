// ---- sidebar search -------------------------------------------------------

  let searchTimer = null;
  let _globalSearchGen = 0;
  let _chatSearchGen = 0;
  const searchInputEl = document.getElementById('search-input');
  const searchClearBtn = document.getElementById('search-clear');

  function updateSidebarSearchClearBtn() {
    if (searchClearBtn && searchInputEl) {
      searchClearBtn.style.display = searchInputEl.value ? 'flex' : 'none';
    }
  }

  function clearActiveSidebarSearch() {
    if (searchInputEl) {
      searchInputEl.value = '';
    }
    updateSidebarSearchClearBtn();
    if (currentNavTab === 'chats') {
      clearSearchResults();
    } else if (currentNavTab === 'calls') {
      loadCallsList(true);
    } else if (currentNavTab === 'starred') {
      loadStarredList(true);
    } else if (currentNavTab === 'archived') {
      renderArchivedList('');
    }
    if (searchInputEl) {
      searchInputEl.focus();
    }
  }

  if (searchClearBtn) {
    searchClearBtn.addEventListener('click', clearActiveSidebarSearch);
  }

  if (searchInputEl) {
    searchInputEl.addEventListener('input', function () {
      clearTimeout(searchTimer);
      updateSidebarSearchClearBtn();
      const q = this.value.trim();

      if (currentNavTab === 'chats') {
        if (!q) {
          clearSearchResults();
          return;
        }
        searchTimer = setTimeout(() => doSearch(q), 300);
      } else if (currentNavTab === 'calls') {
        searchTimer = setTimeout(() => loadCallsList(true), 250);
      } else if (currentNavTab === 'starred') {
        searchTimer = setTimeout(() => loadStarredList(true), 250);
      } else if (currentNavTab === 'archived') {
        renderArchivedList(q);
      }
    });

    searchInputEl.addEventListener('search', function () {
      updateSidebarSearchClearBtn();
      if (!this.value.trim()) {
        clearActiveSidebarSearch();
      }
    });
  }

  async function doSearch(q) {
    // Chat and contact matches — client-side, instant
    const ql = q.toLowerCase();
    const chatMatches = allChats.filter(c => {
      if (c.display_name && c.display_name.toLowerCase().includes(ql)) return true;
      if (c.business_name && c.business_name.toLowerCase().includes(ql)) return true;
      if (c.id && c.id.toLowerCase().includes(ql)) return true;
      if (c.phone_number && c.phone_number.toLowerCase().includes(ql)) return true;
      if (c.description && c.description.toLowerCase().includes(ql)) return true;
      return false;
    });

    // Show loading state while FTS fetch is in flight
    const container = document.getElementById('search-results');
    container.classList.add('has-results');
    container.innerHTML = `<div class="sr-section-label">${esc(t('search.searching'))}</div>`;

    const gen = ++_globalSearchGen;
    // Full-text search across indexed chats
    const res = await fetch(API + '/search?' + new URLSearchParams({ q }));
    const data = await res.json();
    if (gen !== _globalSearchGen) return;

    renderSearchResults(q, chatMatches, data.results, data.indexed_count);
  }

  function clearSearchResults() {
    _globalSearchGen++;
    document.getElementById('search-results').classList.remove('has-results');
    document.getElementById('search-results').innerHTML = '';
  }

  function makeSectionLabel(text) {
    const el = document.createElement('div');
    el.className = 'sr-section-label';
    el.textContent = text;
    return el;
  }

  function _buildSearchSnippet(rawText, q, maxLen) {
    const collapsed = String(rawText || '').replace(/\s+/g, ' ').trim();
    if (!collapsed || collapsed.length <= maxLen) return collapsed;

    const words = String(q || '').trim().split(/\s+/).filter(Boolean);
    const lower = collapsed.toLowerCase();
    let matchIdx = -1;
    for (const w of words) {
      const idx = lower.indexOf(w.toLowerCase());
      if (idx !== -1 && (matchIdx === -1 || idx < matchIdx)) {
        matchIdx = idx;
      }
    }

    let start = 0;
    if (matchIdx > 0) {
      start = Math.max(0, matchIdx - Math.floor(maxLen * 0.3));
      if (start > 0 && collapsed[start - 1] !== ' ') {
        const nextSpace = collapsed.indexOf(' ', start);
        if (nextSpace !== -1 && nextSpace - start <= 15) {
          start = nextSpace + 1;
        }
      }
    }

    let end = Math.min(collapsed.length, start + maxLen);
    if (end < collapsed.length && collapsed[end] !== ' ') {
      const prevSpace = collapsed.lastIndexOf(' ', end);
      if (prevSpace > start && end - prevSpace <= 15) {
        end = prevSpace;
      }
    }

    let out = collapsed.slice(start, end).trim();
    if (start > 0) out = '…' + out;
    if (end < collapsed.length) out += '…';
    return out;
  }

  function _highlightSearchSnippet(text, q) {
    let html = esc(text || '');
    const words = String(q || '').trim().split(/\s+/).filter(Boolean);
    for (const w of words) {
      const re = new RegExp(w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
      html = html.replace(/(<[^>]+>)|([^<]+)/g, (_, tag, txt) =>
        tag ? tag : txt.replace(re, mm => '<mark>' + mm + '</mark>')
      );
    }
    return html;
  }

  function makeChatResultItem(chat, q) {
    const el = document.createElement('div');
    el.className = 'search-result-item sr-chat-item';

    el.appendChild(_createChatAvatar(chat));

    const formattedPhone = chat.type !== 'group'
      ? formatPhoneNumber(chat.phone_number || chat.id)
      : '';
    const showPhone = Boolean(formattedPhone && formattedPhone !== (chat.display_name || '').trim());
    const phoneHtml = showPhone
      ? `<span class="sr-chat-phone">${_highlightSearchSnippet(formattedPhone, q)}</span>`
      : '';

    const tagHtml = (chat.is_preserved_only
      ? `<span class="chat-preserved-tag" title="${esc(t('sidebar.preserved_badge_title'))}">${esc(t('common.preserved'))}</span>`
      : '')
      + (chat.is_archived
        ? `<span class="chat-archived-tag">${esc(t('chat.archived_badge'))}</span>`
        : '');

    const body = document.createElement('div');
    body.className = 'sr-chat-body';
    body.innerHTML = `<div class="sr-chat-top"><span class="sr-chat-name">${_highlightSearchSnippet(chat.display_name, q)}</span>${phoneHtml}${tagHtml}</div><div class="sr-text">${chatPreview(chat)}</div>`;
    el.appendChild(body);

    el.addEventListener('click', () => {
      document.getElementById('search-input').value = '';
      updateSidebarSearchClearBtn();
      clearSearchResults();
      openChatInSidebar(chat);
    });
    return el;
  }
  const makeContactResultItem = makeChatResultItem;

  function makeTextResultItem(r, q) {
    const el = document.createElement('div');
    el.className = 'search-result-item';
    const matchedChat = _findChatInList(r.chat_id, r.chat_type);
    const chatName = matchedChat?.display_name || r.chat_id;
    const archivedTag = (matchedChat && matchedChat.is_archived)
      ? ` <span class="chat-archived-tag">${esc(t('chat.archived_badge'))}</span>`
      : '';
    const rawSnippet = r.text_body || (r.media_name ? '[📎 ' + r.media_name + ']' : '');
    const resolvedSnippet = resolveMentionsPlainText(rawSnippet, r.mentions, r.chat_type === 'group');
    const trimmedSnippet = _buildSearchSnippet(resolvedSnippet, q, 140);
    el.innerHTML = `
      <div class="sr-chat">${esc(chatName)}${archivedTag}</div>
      <div class="sr-text">${_highlightSearchSnippet(trimmedSnippet, q)}</div>
      <div class="sr-time">${fmtTime(r.timestamp_ms)}</div>
    `;
    el.addEventListener('click', async () => {
      document.getElementById('search-input').value = '';
      updateSidebarSearchClearBtn();
      clearSearchResults();
      const targetChat = _findChatInList(r.chat_id, r.chat_type);
      if (!targetChat) return;
      await openChatInSidebar(targetChat);
      if (!currentChat || String(currentChat.id) !== String(targetChat.id) || currentChat.type !== targetChat.type) return;
      expandMessageRowById(r.msg_id, null);
      const row = await jumpToTimestamp(r.timestamp_ms, r.msg_id, true, 'default');
      if (!currentChat || String(currentChat.id) !== String(targetChat.id) || currentChat.type !== targetChat.type) return;
      if (row) {
        expandMessageRowById(row.dataset.msgId, row);
        if (typeof highlightAndSeekVoiceMatch === 'function') {
          highlightAndSeekVoiceMatch(row, q);
        }
        const bubble = row.querySelector('.msg-bubble, .msg-service-bubble');
        if (bubble) {
          bubble.classList.add('search-jump-highlight');
          const cleanup = () => {
            clearTimeout(fallbackTimer);
            bubble.classList.remove('search-jump-highlight');
          };
          const fallbackTimer = setTimeout(cleanup, 1200);
          bubble.addEventListener('animationend', cleanup, { once: true });
        }
      }
    });
    return el;
  }

  function renderSearchResults(q, chatMatches, textResults, indexedCount) {
    const container = document.getElementById('search-results');
    if (!chatMatches.length && !textResults.length) {
      clearSearchResults();
      return;
    }
    container.classList.add('has-results');
    container.innerHTML = '';

    if (chatMatches.length) {
      container.appendChild(makeSectionLabel(t('search.chats_section')));
      chatMatches.forEach(chat => container.appendChild(makeChatResultItem(chat, q)));
    }

    if (textResults.length) {
      container.appendChild(makeSectionLabel(t('search.messages_section')));
      textResults.slice(0, 50).forEach(r => container.appendChild(makeTextResultItem(r, q)));
    }

    if (indexedCount != null && indexedCount < allChats.length) {
      const notice = document.createElement('div');
      notice.className = 'search-index-notice';
      notice.textContent = t('search.indexed_progress', { indexed: indexedCount, total: allChats.length });
      container.appendChild(notice);
    }
  }

  // ---- in-chat search -------------------------------------------------------

  let chatSearchResults = [];
  let chatSearchIdx = -1;
  let chatSearchTimer = null;

  document.getElementById('chat-search-input').addEventListener('input', function () {
    document.getElementById('chat-search-clear').style.display = this.value ? 'block' : 'none';
    clearTimeout(chatSearchTimer);
    const q = this.value.trim();
    if (!q) {
      clearChatSearch();
      return;
    }
    chatSearchTimer = setTimeout(() => doChatSearch(q), 300);
  });

  document.getElementById('chat-search-clear').addEventListener('click', () => {
    const inp = document.getElementById('chat-search-input');
    inp.value = '';
    document.getElementById('chat-search-clear').style.display = 'none';
    clearChatSearch();
    inp.focus();
  });

  document.getElementById('chat-search-input').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      if (e.shiftKey) navigateChatSearch(-1);
      else navigateChatSearch(1);
    } else if (e.key === 'Escape') {
      clearChatSearch();
      this.value = '';
    }
  });

  document.getElementById('search-prev').addEventListener('click', () => navigateChatSearch(-1));
  document.getElementById('search-next').addEventListener('click', () => navigateChatSearch(1));

  async function doChatSearch(q) {
    if (!currentChat) return;
    const gen = ++_chatSearchGen;
    const reqChat = currentChat;
    const nav = document.getElementById('chat-search-nav');
    const count = document.getElementById('chat-search-count');
    const statusRes = await fetch(API + '/chat-index-status?chat_id=' +
      encodeURIComponent(reqChat.id) + '&chat_type=' + encodeURIComponent(reqChat.type));
    const statusData = await statusRes.json();
    if (gen !== _chatSearchGen || currentChat !== reqChat) return;
    if (statusData.status !== 'done') {
      nav.style.display = 'flex';
      count.textContent = t('search.not_ready');
      document.getElementById('search-prev').disabled = true;
      document.getElementById('search-next').disabled = true;
      return;
    }
    nav.style.display = 'flex';
    count.textContent = t('search.searching');
    document.getElementById('search-prev').disabled = true;
    document.getElementById('search-next').disabled = true;
    const params = new URLSearchParams({ q, chat_id: reqChat.id, chat_type: reqChat.type });
    const res = await fetch(API + '/search?' + params);
    const data = await res.json();
    if (gen !== _chatSearchGen || currentChat !== reqChat) return;
    chatSearchResults = data.results;
    chatSearchIdx = chatSearchResults.length > 0 ? 0 : -1;
    updateChatSearchNav();
    if (chatSearchIdx >= 0) jumpToChatSearchResult(chatSearchIdx);
  }

  function clearChatSearch() {
    _chatSearchGen++;
    chatSearchResults = [];
    chatSearchIdx = -1;
    document.getElementById('chat-search-nav').style.display = 'none';
    document.getElementById('chat-search-count').textContent = '';
    document.querySelectorAll('.search-highlight, .vt-search-hit').forEach(el => {
      el.classList.remove('search-highlight', 'vt-search-hit');
    });
  }

  function navigateChatSearch(delta) {
    if (!chatSearchResults.length) return;
    chatSearchIdx = (chatSearchIdx + delta + chatSearchResults.length) % chatSearchResults.length;
    updateChatSearchNav();
    jumpToChatSearchResult(chatSearchIdx);
  }

  function updateChatSearchNav() {
    const nav = document.getElementById('chat-search-nav');
    const count = document.getElementById('chat-search-count');
    nav.style.display = 'flex';
    if (!chatSearchResults.length) {
      count.textContent = t('search.no_results');
      document.getElementById('search-prev').disabled = true;
      document.getElementById('search-next').disabled = true;
      return;
    }
    count.textContent = `${chatSearchIdx + 1}/${chatSearchResults.length}`;
    document.getElementById('search-prev').disabled = false;
    document.getElementById('search-next').disabled = false;
  }

  async function jumpToChatSearchResult(idx) {
    const result = chatSearchResults[idx];
    if (!result) return;
    document.querySelectorAll('.search-highlight, .vt-search-hit').forEach(el => {
      el.classList.remove('search-highlight', 'vt-search-hit');
    });
    const existing = rowForMsgId(result.msg_id);
    expandMessageRowById(result.msg_id, existing);
    const chatQ = (document.getElementById('chat-search-input')?.value || '').trim();
    if (existing) {
      highlightMessageRow(existing);
      if (typeof highlightAndSeekVoiceMatch === 'function') {
        highlightAndSeekVoiceMatch(existing, chatQ);
      }
      return;
    }
    await jumpToTimestamp(result.timestamp_ms, result.msg_id, true, 'default');
    const loaded = rowForMsgId(result.msg_id);
    if (loaded) {
      highlightMessageRow(loaded);
      if (typeof highlightAndSeekVoiceMatch === 'function') {
        highlightAndSeekVoiceMatch(loaded, chatQ);
      }
    }
  }

  function highlightMessageRow(row) {
    const bubble = row.querySelector('.msg-bubble, .msg-service-bubble');
    if (bubble) bubble.classList.add('search-highlight');
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

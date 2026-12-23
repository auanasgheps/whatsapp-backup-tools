// ---- Contact Management pane & modals -----------------------------------

  let _contactsData = [];
  let _contactsSummary = { total: 0, saved: 0, unsaved_1on1: 0, locked: 0 };
  let _contactsTab = 'unsaved';
  let _contactsEditingNum = null;
  let _contactsEditingGroup = null;
  let _contactsGroupMembers = {};
  let _contactsPendingUpdates = [];
  let _contactsImportParsed = null;
  let _contactsLoadGen = 0;
  let _contactsLoadAbortController = null;

  function closeContactsPane() {
    _contactsLoadGen++;
    if (_contactsLoadAbortController) {
      _contactsLoadAbortController.abort();
      _contactsLoadAbortController = null;
    }
    const pane = document.getElementById('pane-contacts');
    const btn = document.getElementById('contacts-mgmt-btn');
    if (pane) pane.style.display = 'none';
    if (btn) btn.classList.remove('active');
    if (typeof currentNavTab === 'undefined' || currentNavTab === 'chats' || currentNavTab === 'archived') {
      const canRestore = currentNavTab === 'archived' ? Boolean(currentChat && currentChat.is_archived) : Boolean(currentChat);
      if (canRestore) {
        if (typeof _restoreOpenChatPane === 'function') {
          _restoreOpenChatPane();
        } else {
          const hdr = document.getElementById('chat-header');
          const scroll = document.getElementById('message-scroll');
          if (hdr) hdr.style.display = 'flex';
          if (scroll) scroll.style.display = 'flex';
        }
      } else {
        const empty = document.getElementById('empty-pane');
        if (empty) empty.style.display = 'flex';
      }
    }
  }

  function _pauseActiveChatMedia() {
    const scroll = document.getElementById('message-scroll');
    if (!scroll) return;
    scroll.querySelectorAll('video, audio').forEach(el => {
      try {
        el.pause();
        const curSrc = el.getAttribute('src');
        if (curSrc && !el.dataset.stashedSrc) {
          el.dataset.stashedSrc = curSrc;
        }
        el.removeAttribute('src');
        el.load();
      } catch (_) {}
    });
  }

  function _restoreActiveChatMedia() {
    const scroll = document.getElementById('message-scroll');
    if (!scroll) return;
    scroll.querySelectorAll('video, audio').forEach(el => {
      const stashed = el.dataset.stashedSrc;
      if (!stashed) return;
      try {
        delete el.dataset.stashedSrc;
        if (!el.getAttribute('src')) {
          el.setAttribute('src', stashed);
          el.load();
        }
      } catch (_) {}
    });
  }

  async function openContactsPane() {
    const pane = document.getElementById('pane-contacts');
    const body = document.getElementById('contacts-pane-body');
    const sub = document.getElementById('contacts-pane-subtitle');
    const btn = document.getElementById('contacts-mgmt-btn');
    if (!pane || !body) return;

    if (pane.style.display === 'flex') {
      closeContactsPane();
      if (typeof phoneLayout !== 'undefined' && phoneLayout.matches) closeDetailPane();
      return;
    }

    if (typeof closeGlobalStats === 'function') closeGlobalStats();
    if (typeof closeChatStats === 'function') closeChatStats();
    if (typeof closeChatMenu === 'function') closeChatMenu();
    if (typeof closeChatInfo === 'function') closeChatInfo();
    if (typeof closeChatStarred === 'function') closeChatStarred();
    if (typeof closeChatTranscriptionDrawer === 'function') closeChatTranscriptionDrawer();
    if (typeof closeChatExportDrawer === 'function') closeChatExportDrawer();
    if (typeof closeMediaGallery === 'function') closeMediaGallery();
    if (typeof hideMsgDetails === 'function') hideMsgDetails();

    const hdr = document.getElementById('chat-header');
    const scroll = document.getElementById('message-scroll');
    const empty = document.getElementById('empty-pane');
    if (hdr) hdr.style.display = 'none';
    if (scroll) scroll.style.display = 'none';
    if (empty) empty.style.display = 'none';

    showDetailPane();
    pane.style.display = 'flex';
    if (btn) btn.classList.add('active');
    if (sub) sub.textContent = t('common.loading');
    body.innerHTML = `<div class="contacts-empty">${esc(t('common.loading'))}</div>`;

    await _loadContactsData(true);
  }

  async function _loadContactsData(autoSelectTab) {
    const body = document.getElementById('contacts-pane-body');
    const sub = document.getElementById('contacts-pane-subtitle');
    if (_contactsLoadAbortController) {
      _contactsLoadAbortController.abort();
    }
    const controller = new AbortController();
    _contactsLoadAbortController = controller;
    const gen = ++_contactsLoadGen;
    try {
      const res = await fetch(API + '/contacts', { signal: controller.signal });
      const data = await res.json();
      if (gen !== _contactsLoadGen) return;
      if (!res.ok) throw new Error(data.error || t('contacts.load_failed'));
      _contactsData = data.contacts || [];
      _contactsSummary = data.summary || { total: 0, saved: 0, unsaved_1on1: 0, locked: 0 };
      if (autoSelectTab) {
        _contactsTab = _contactsSummary.unsaved_1on1 > 0 ? 'unsaved' : 'saved';
      }
      if (sub) {
        sub.textContent = t('contacts.subtitle', {
          saved: _contactsSummary.saved,
          unsaved: _contactsSummary.unsaved_1on1,
          locked: _contactsSummary.locked,
        });
      }
      _renderContactsPane();
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (gen !== _contactsLoadGen) return;
      if (body) {
        body.innerHTML = `<div class="contacts-error-box">${esc(err.message)}</div>`;
      }
    } finally {
      if (_contactsLoadAbortController === controller) {
        _contactsLoadAbortController = null;
      }
    }
  }

  function _renderContactRowHtml(c, isSubRow) {
    const friendly = formatPhoneNumber(c.number, c.is_e164);
    const isEditing = _contactsEditingNum === c.number;
    const initials = c.display_name
      ? c.display_name.split(/\s+/).map(p => p[0]).slice(0, 2).join('').toUpperCase()
      : '#';
    const folderLabel = c.has_folder_on_disk && c.folder
      ? `Contacts/${c.folder}`
      : t('contacts.no_folder_on_disk');

    const rowCls = isSubRow ? 'contacts-row is-subrow' : 'contacts-row';
    const avatarHtml = isSubRow
      ? ''
      : `<div class="contacts-avatar"${c.has_avatar ? ` data-has-avatar="1" data-avatar-phone="${esc(c.number)}" data-avatar-v="${esc(c.avatar_v || '')}"` : ''}>${esc(initials)}</div>`;
    const nameLineHtml = isSubRow
      ? ''
      : `<div class="contacts-name-line">
           ${c.display_name
             ? `<span class="contacts-name">${esc(c.display_name)}</span>`
             : `<span class="contacts-name is-unsaved">${esc(t('contacts.unsaved_contact'))}</span>${c.push_name ? `<span class="contacts-pushname">~${esc(c.push_name)}</span>` : ''}`}
           ${c.is_user_locked ? `<span class="contacts-badge is-locked">${esc(t('contacts.locked_badge'))}</span>` : ''}
         </div>`;

    const actionsHtml = isEditing
      ? `<div class="contacts-inline-edit">
           <input id="contacts-edit-input-${esc(c.number)}" type="text" class="contacts-inline-input" value="${esc(c.display_name)}" placeholder="${esc(t('contacts.enter_name_placeholder'))}" />
           <button type="button" class="contacts-btn is-primary" data-save-num="${esc(c.number)}">${esc(t('contacts.save'))}</button>
           <button type="button" class="contacts-btn" data-cancel-edit="1">${esc(t('common.cancel'))}</button>
         </div>`
      : `${c.is_user_locked ? `<button type="button" class="contacts-btn" data-unlock-num="${esc(c.number)}">${esc(t('contacts.unlock'))}</button>` : ''}
         <button type="button" class="contacts-btn" data-edit-num="${esc(c.number)}">${esc(c.display_name ? t('contacts.rename') : t('contacts.assign_name'))}</button>`;

    const canOpenChat = Boolean(c.has_1on1_chat && c.chat_id && !isEditing);
    const chatLabel = c.display_name || friendly;
    const leftAttrs = canOpenChat
      ? `class="contacts-row-left is-clickable" data-open-chat="${esc(c.chat_id)}" data-open-name="${esc(chatLabel)}" role="button" tabindex="0" title="${esc(t('contacts.open_chat'))}"`
      : 'class="contacts-row-left"';

    const rowInner = `
      <div class="${rowCls}">
        <div ${leftAttrs}>
          ${avatarHtml}
          <div class="contacts-meta">
            ${nameLineHtml}
            <div class="contacts-subline">
              <span>${esc(friendly)}</span> • <span>${esc(t('contacts.msgs_files', { msgs: c.message_count, files: c.archived_media_count }))}</span>
              ${isSubRow && c.is_user_locked ? `<span class="contacts-badge is-locked">${esc(t('contacts.locked_badge'))}</span>` : ''}
            </div>
            <div class="contacts-folder">${esc(folderLabel)}</div>
          </div>
        </div>
        <div class="contacts-row-actions">${actionsHtml}</div>
      </div>`;

    return isSubRow ? rowInner : `<div class="contacts-card">${rowInner}</div>`;
  }

  function _renderGroupCardHtml(group) {
    const items = group.items;
    const name = items[0].display_name;
    const initials = name.split(/\s+/).map(p => p[0]).slice(0, 2).join('').toUpperCase();
    const totalMsgs = items.reduce((s, x) => s + (x.message_count || 0), 0);
    const totalFiles = items.reduce((s, x) => s + (x.archived_media_count || 0), 0);
    const isEditingGroup = _contactsEditingGroup === group.key;

    const actionsHtml = isEditingGroup
      ? `<div class="contacts-inline-edit">
           <input id="contacts-group-input-${esc(group.key)}" type="text" class="contacts-inline-input" value="${esc(name)}" placeholder="${esc(t('contacts.enter_name_placeholder'))}" />
           <button type="button" class="contacts-btn is-primary" data-save-group="${esc(group.key)}">${esc(t('contacts.save_all'))}</button>
           <button type="button" class="contacts-btn" data-cancel-edit="1">${esc(t('common.cancel'))}</button>
         </div>`
      : `<button type="button" class="contacts-btn" data-edit-group="${esc(group.key)}">${esc(t('contacts.rename_all'))}</button>`;

    const avMember = items.find(x => x.has_avatar);

    return `
      <div class="contacts-card">
        <div class="contacts-row is-group-header">
          <div class="contacts-row-left">
            <div class="contacts-avatar is-group"${avMember ? ` data-has-avatar="1" data-avatar-phone="${esc(avMember.number)}" data-avatar-v="${esc(avMember.avatar_v || '')}"` : ''}>${esc(initials)}</div>
            <div class="contacts-meta">
              <div class="contacts-name-line">
                <span class="contacts-name">${esc(name)}</span>
                <span class="contacts-badge">${esc(t('contacts.numbers_count', { count: items.length }))}</span>
              </div>
              <div class="contacts-subline">${esc(t('contacts.across_chats', { msgs: totalMsgs, files: totalFiles, count: items.length }))}</div>
            </div>
          </div>
          <div class="contacts-row-actions">${actionsHtml}</div>
        </div>
        ${items.map(c => _renderContactRowHtml(c, true)).join('')}
      </div>`;
  }

  function _buildContactsListHtml(q) {
    const filtered = _contactsData.filter(c => {
      if (_contactsTab === 'unsaved' && (c.display_name || !c.has_1on1_chat)) return false;
      if (_contactsTab === 'saved' && !c.display_name) return false;
      if (_contactsTab === 'locked' && !c.is_user_locked) return false;
      if (!q) return true;
      return (
        (c.display_name || '').toLowerCase().includes(q) ||
        (c.push_name || '').toLowerCase().includes(q) ||
        String(c.number).includes(q) ||
        formatPhoneNumber(c.number).toLowerCase().includes(q) ||
        (c.folder || '').toLowerCase().includes(q)
      );
    });

    const buckets = new Map();
    const ordered = [];
    let groupIdx = 0;
    _contactsGroupMembers = {};
    filtered.forEach(c => {
      const norm = (c.display_name || '').trim().toLowerCase();
      if (!norm) {
        ordered.push({ type: 'single', item: c });
        return;
      }
      if (!buckets.has(norm)) {
        const gKey = `g_${groupIdx++}`;
        const entry = { type: 'group', key: gKey, items: [c] };
        buckets.set(norm, entry);
        _contactsGroupMembers[gKey] = entry.items;
        ordered.push(entry);
      } else {
        buckets.get(norm).items.push(c);
      }
    });

    return ordered.length
      ? ordered.map(entry => {
          if (entry.type === 'single') return _renderContactRowHtml(entry.item, false);
          if (entry.items.length === 1) return _renderContactRowHtml(entry.items[0], false);
          return _renderGroupCardHtml(entry);
        }).join('')
      : `<div class="contacts-empty">${esc(t('contacts.no_match'))}</div>`;
  }

  function _renderContactsPane() {
    const body = document.getElementById('contacts-pane-body');
    if (!body) return;

    const prevQuery = (document.querySelector('#contacts-search-input')?.value || '').trim();
    const q = prevQuery.toLowerCase();

    const bannerHtml = _contactsSummary.unsaved_1on1 > 0
      ? `<div class="contacts-banner">
           <div class="contacts-banner-info">
             <div class="contacts-banner-icon" aria-hidden="true">
               <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="8.5" cy="7" r="4"/><line x1="20" y1="8" x2="20" y2="14"/><line x1="23" y1="11" x2="17" y2="11"/></svg>
             </div>
             <div>
               <div class="contacts-banner-title">${esc(t('contacts.banner_title'))}</div>
               <div class="contacts-banner-desc">${esc(t('contacts.banner_desc', { count: _contactsSummary.unsaved_1on1 }))}</div>
             </div>
           </div>
           <div class="contacts-banner-actions">
             <button type="button" id="contacts-banner-unsaved-btn" class="contacts-btn">${esc(t('contacts.show_unsaved'))}</button>
             <button type="button" id="contacts-banner-import-btn" class="contacts-btn is-primary">${esc(t('contacts.import_book'))}</button>
           </div>
         </div>`
      : '';

    const listHtml = _buildContactsListHtml(q);

    body.innerHTML = `
      <div class="contacts-body-wrap">
        ${bannerHtml}
        <div class="contacts-toolbar">
          <div class="contacts-tabs" role="tablist">
            <button type="button" class="filter-btn${_contactsTab === 'unsaved' ? ' active' : ''}" data-ctab="unsaved">${esc(t('contacts.tab_unsaved', { count: _contactsSummary.unsaved_1on1 }))}</button>
            <button type="button" class="filter-btn${_contactsTab === 'saved' ? ' active' : ''}" data-ctab="saved">${esc(t('contacts.tab_saved', { count: _contactsSummary.saved }))}</button>
            <button type="button" class="filter-btn${_contactsTab === 'locked' ? ' active' : ''}" data-ctab="locked">${esc(t('contacts.tab_locked', { count: _contactsSummary.locked }))}</button>
          </div>
          <input id="contacts-search-input" type="search" class="contacts-search-input" value="${esc(prevQuery)}" placeholder="${esc(t('contacts.search_placeholder'))}" autocomplete="off" />
        </div>
        <div class="contacts-list">${listHtml}</div>
      </div>`;

    _bindContactsEvents(body);
  }

  function _bindContactsEvents(body) {
    body.querySelectorAll('[data-ctab]').forEach(btn => {
      btn.addEventListener('click', () => {
        _contactsTab = btn.getAttribute('data-ctab');
        _contactsEditingNum = null;
        _contactsEditingGroup = null;
        _renderContactsPane();
      });
    });

    const searchInp = body.querySelector('#contacts-search-input');
    if (searchInp) {
      searchInp.addEventListener('input', () => {
        const listEl = body.querySelector('.contacts-list');
        if (!listEl) return;
        listEl.innerHTML = _buildContactsListHtml(searchInp.value.trim().toLowerCase());
        _bindContactsListEvents(listEl);
      });
    }

    body.querySelector('#contacts-banner-unsaved-btn')?.addEventListener('click', () => {
      _contactsTab = 'unsaved';
      _renderContactsPane();
    });
    body.querySelector('#contacts-banner-import-btn')?.addEventListener('click', _openImportModal);
    const listEl = body.querySelector('.contacts-list');
    if (listEl) _bindContactsListEvents(listEl);
  }

  function _mountContactsAvatars(container) {
    container.querySelectorAll('.contacts-avatar[data-has-avatar="1"]').forEach(el => {
      applyAvatarMedia(el, {
        chatType: 'contact',
        chatId: '',
        phone: el.dataset.avatarPhone || '',
        avatarV: el.dataset.avatarV || '',
        hasAvatar: true,
      });
    });
  }

  function _invalidateContactsCacheAndRefresh() {
    _contactsData = [];
    const pane = document.getElementById('pane-contacts');
    if (pane && pane.style.display === 'flex') {
      _loadContactsData(false);
    }
  }

  function _bindContactsListEvents(body) {
    _mountContactsAvatars(body);

    function _openContactChat(el) {
      const cid = el.getAttribute('data-open-chat');
      const cname = el.getAttribute('data-open-name') || cid;
      if (!cid || typeof openChatInSidebar !== 'function') return;
      const found = (typeof allChats !== 'undefined' && Array.isArray(allChats))
        ? allChats.find(ch => String(ch.id) === String(cid) && ch.type === 'contact')
        : null;
      const chat = found || { id: String(cid), type: 'contact', display_name: cname };
      openChatInSidebar(chat);
    }

    body.querySelectorAll('[data-open-chat]').forEach(el => {
      el.addEventListener('click', () => _openContactChat(el));
      el.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          _openContactChat(el);
        }
      });
    });

    body.querySelectorAll('[data-edit-num]').forEach(btn => {
      btn.addEventListener('click', () => {
        _contactsEditingNum = btn.getAttribute('data-edit-num');
        _contactsEditingGroup = null;
        _renderContactsPane();
        const inp = document.getElementById(`contacts-edit-input-${_contactsEditingNum}`);
        if (inp) { inp.focus(); inp.select(); }
      });
    });

    body.querySelectorAll('[data-edit-group]').forEach(btn => {
      btn.addEventListener('click', () => {
        _contactsEditingGroup = btn.getAttribute('data-edit-group');
        _contactsEditingNum = null;
        _renderContactsPane();
        const inp = document.getElementById(`contacts-group-input-${_contactsEditingGroup}`);
        if (inp) { inp.focus(); inp.select(); }
      });
    });

    body.querySelectorAll('[data-cancel-edit]').forEach(btn => {
      btn.addEventListener('click', () => {
        _contactsEditingNum = null;
        _contactsEditingGroup = null;
        _renderContactsPane();
      });
    });

    body.querySelectorAll('[data-save-num]').forEach(btn => {
      btn.addEventListener('click', () => {
        const num = btn.getAttribute('data-save-num');
        const val = (document.getElementById(`contacts-edit-input-${num}`)?.value || '').trim();
        if (!val) {
          alert(t('contacts.empty_name_alert'));
          return;
        }
        _openConfirmModal([{ number: num, new_display_name: val }]);
      });
    });

    body.querySelectorAll('[data-save-group]').forEach(btn => {
      btn.addEventListener('click', () => {
        const gKey = btn.getAttribute('data-save-group');
        const val = (document.getElementById(`contacts-group-input-${gKey}`)?.value || '').trim();
        if (!val) {
          alert(t('contacts.empty_name_alert'));
          return;
        }
        const members = _contactsGroupMembers[gKey] || [];
        if (!members.length) return;
        _openConfirmModal(members.map(m => ({ number: m.number, new_display_name: val })));
      });
    });

    body.querySelectorAll('[data-unlock-num]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const num = btn.getAttribute('data-unlock-num');
        try {
          const res = await fetch(API + '/contacts/unlock', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ number: num }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            alert(data.error || t('contacts.unlock_failed'));
            return;
          }
          await _loadContactsData(false);
        } catch (err) {
          alert(t('contacts.unlock_failed') + (err?.message ? ': ' + err.message : ''));
        }
      });
    });
  }

  let _confirmModalGen = 0;

  async function _openConfirmModal(updates) {
    const modal = document.getElementById('contacts-confirm-modal');
    const body = document.getElementById('contacts-confirm-body');
    const applyBtn = document.getElementById('contacts-confirm-apply');
    if (!modal || !body || !applyBtn) return;

    const gen = ++_confirmModalGen;
    _contactsPendingUpdates = updates;
    body.innerHTML = `<div class="contacts-subline">${esc(t('common.loading'))}</div>`;
    applyBtn.disabled = true;
    modal.style.display = 'flex';

    try {
      const res = await fetch(API + '/contacts/preview-update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ updates }),
      });
      const data = await res.json();
      if (gen !== _confirmModalGen || modal.style.display !== 'flex') return;
      if (!res.ok) throw new Error(data.error || t('contacts.preview_failed'));

      const previews = data.previews || [];
      const diffHtml = previews.map(p => {
        const oldName = p.old_display_name || formatPhoneNumber(p.number);
        const oldFld = p.folder_exists_on_disk && p.old_folder ? `Contacts/${p.old_folder}` : t('contacts.no_folder_parens');
        const newFld = p.folder_exists_on_disk ? `Contacts/${p.new_folder}` : t('contacts.will_create_folder', { folder: p.new_folder });
        const colWarn = p.collision ? `<div class="contacts-error-box">${esc(t('contacts.collision_error'))}</div>` : '';
        return `
          <div class="contacts-diff-box">
            <div><strong>${esc(oldName)}</strong> → <strong>${esc(p.new_display_name)}</strong> (${esc(formatPhoneNumber(p.number))})</div>
            <div class="contacts-folder">${esc(oldFld)} → ${esc(newFld)}</div>
            ${p.affected_archive_copies ? `<div class="contacts-subline">${esc(t('contacts.affected_files', { count: p.affected_archive_copies }))}</div>` : ''}
            ${colWarn}
          </div>`;
      }).join('');

      const sweeperNote = data.has_sweeper_db
        ? `<div class="contacts-warn-box">${esc(t('contacts.sweeper_warning'))}</div>`
        : '';

      body.innerHTML = `
        <p style="margin:0;color:var(--text-muted);line-height:1.45;">
          ${esc(t('contacts.confirm_desc'))}
        </p>
        ${diffHtml}
        ${sweeperNote}`;
      applyBtn.disabled = Boolean(data.has_collision);
    } catch (err) {
      if (gen !== _confirmModalGen) return;
      body.innerHTML = `<div class="contacts-error-box">${esc(err.message)}</div>`;
    }
  }

  function _closeConfirmModal() {
    _confirmModalGen++;
    const modal = document.getElementById('contacts-confirm-modal');
    if (modal) modal.style.display = 'none';
  }

  async function _applyPendingUpdates() {
    const applyBtn = document.getElementById('contacts-confirm-apply');
    const body = document.getElementById('contacts-confirm-body');
    if (!_contactsPendingUpdates.length || !applyBtn) return;

    applyBtn.disabled = true;
    _pauseActiveChatMedia();

    try {
      const res = await fetch(API + '/contacts/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ updates: _contactsPendingUpdates, confirmed: true }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || t('contacts.update_failed'));

      _contactsEditingNum = null;
      _contactsEditingGroup = null;
      _contactsPendingUpdates = [];
      _closeConfirmModal();
      await _loadContactsData(false);
      if (typeof loadChats === 'function') await loadChats();
      if (typeof currentChat !== 'undefined' && currentChat && typeof selectChat === 'function') {
        const updatedChat = (typeof allChats !== 'undefined' ? allChats.find(c => c.id === currentChat.id && c.type === currentChat.type) : null) || currentChat;
        const pane = document.getElementById('pane-contacts');
        const wasContactsOpen = pane && pane.style.display === 'flex';
        await selectChat(updatedChat, typeof _findChatListItem === 'function' ? _findChatListItem(updatedChat.id, updatedChat.type) : null);
        if (wasContactsOpen && pane && pane.style.display === 'flex') {
          const hdr = document.getElementById('chat-header');
          const scroll = document.getElementById('message-scroll');
          if (hdr) hdr.style.display = 'none';
          if (scroll) scroll.style.display = 'none';
        }
      } else {
        _restoreActiveChatMedia();
      }
    } catch (err) {
      _restoreActiveChatMedia();
      if (body) {
        body.insertAdjacentHTML('beforeend', `<div class="contacts-error-box">${esc(err.message)}</div>`);
      }
      applyBtn.disabled = false;
    }
  }

  function _openImportModal() {
    const modal = document.getElementById('contacts-import-modal');
    const body = document.getElementById('contacts-import-body');
    const reviewBtn = document.getElementById('contacts-import-review-btn');
    if (!modal || !body || !reviewBtn) return;
    _contactsImportParsed = null;
    reviewBtn.style.display = 'none';
    body.innerHTML = `
      <p style="margin:0;color:var(--text-muted);line-height:1.45;">
        ${esc(t('contacts.import_intro'))}
      </p>
      <div class="contacts-dropzone">
        <div style="font-weight:600;font-size:13px;">${esc(t('contacts.import_dropzone'))}</div>
        <input id="contacts-import-file" type="file" accept=".vcf,.csv" />
      </div>`;
    modal.style.display = 'flex';
    body.querySelector('#contacts-import-file')?.addEventListener('change', _handleImportFileSelected);
  }

  let _importParseGen = 0;

  function _closeImportModal() {
    _importParseGen++;
    const modal = document.getElementById('contacts-import-modal');
    if (modal) modal.style.display = 'none';
  }

  async function _handleImportFileSelected(e) {
    const file = e.target.files?.[0];
    const modal = document.getElementById('contacts-import-modal');
    const body = document.getElementById('contacts-import-body');
    const reviewBtn = document.getElementById('contacts-import-review-btn');
    if (!file || !body || !reviewBtn) return;
    const gen = ++_importParseGen;

    const fd = new FormData();
    fd.append('file', file);
    body.innerHTML = `<div class="contacts-subline">${esc(t('common.loading'))}</div>`;

    try {
      const res = await fetch(API + '/contacts/import/parse', { method: 'POST', body: fd });
      const data = await res.json();
      if (gen !== _importParseGen || !modal || modal.style.display !== 'flex') return;
      if (!res.ok) throw new Error(data.error || t('contacts.import_parse_failed'));
      _contactsImportParsed = data;

      const unsavedHtml = (data.unsaved_matches || []).map(m => `
        <label class="contacts-diff-box" style="cursor:pointer;">
          <div style="display:flex;align-items:center;gap:8px;">
            <input type="checkbox" class="contacts-imp-chk" data-num="${esc(m.number)}" data-name="${esc(m.proposed_name)}" checked />
            <span><strong>${esc(formatPhoneNumber(m.number))}</strong> → <strong>${esc(m.proposed_name)}</strong></span>
          </div>
        </label>`).join('');

      const conflictHtml = (data.conflicts || []).map(cf => `
        <div class="contacts-warn-box">
          <div style="font-weight:600;margin-bottom:4px;">${esc(t('contacts.conflict_title', { number: formatPhoneNumber(cf.number) }))}</div>
          <div style="display:flex;flex-wrap:wrap;gap:10px;">
            ${(cf.candidate_names || []).map(nm => `
              <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
                <input type="radio" name="imp-conflict-${esc(cf.number)}" value="${esc(nm)}" /> ${esc(nm)}
              </label>`).join('')}
            <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
              <input type="radio" name="imp-conflict-${esc(cf.number)}" value="" checked /> ${esc(t('contacts.skip'))}
            </label>
          </div>
        </div>`).join('');

      const savedHtml = (data.saved_matches || []).map(m => `
        <label class="contacts-diff-box" style="cursor:pointer;">
          <div style="display:flex;align-items:center;gap:8px;">
            <input type="checkbox" class="contacts-imp-chk" data-num="${esc(m.number)}" data-name="${esc(m.proposed_name)}" />
            <span><strong>${esc(m.current_name)}</strong> → <strong>${esc(m.proposed_name)}</strong> (${esc(formatPhoneNumber(m.number))})</span>
          </div>
        </label>`).join('');

      body.innerHTML = `
        <div class="contacts-subline">
          ${esc(t('contacts.import_summary', {
            total: data.total_parsed,
            unsaved: (data.unsaved_matches || []).length,
            saved: (data.saved_matches || []).length,
            conflicts: (data.conflicts || []).length,
            unmatched: data.unmatched_count,
          }))}
        </div>
        ${unsavedHtml ? `<div><strong>${esc(t('contacts.import_section_unsaved'))}</strong></div>${unsavedHtml}` : ''}
        ${conflictHtml ? `<div><strong>${esc(t('contacts.import_section_conflicts'))}</strong></div>${conflictHtml}` : ''}
        ${savedHtml ? `<div><strong>${esc(t('contacts.import_section_saved'))}</strong></div>${savedHtml}` : ''}
        ${!unsavedHtml && !conflictHtml && !savedHtml ? `<div class="contacts-empty">${esc(t('contacts.import_no_matches'))}</div>` : ''}`;

      reviewBtn.style.display = (unsavedHtml || conflictHtml || savedHtml) ? 'inline-flex' : 'none';
    } catch (err) {
      if (gen !== _importParseGen) return;
      body.innerHTML = `<div class="contacts-error-box">${esc(err.message)}</div>`;
      reviewBtn.style.display = 'none';
    }
  }

  function _reviewSelectedImport() {
    const selected = [];
    document.querySelectorAll('.contacts-imp-chk:checked').forEach(chk => {
      selected.push({ number: chk.getAttribute('data-num'), new_display_name: chk.getAttribute('data-name') });
    });
    if (_contactsImportParsed && Array.isArray(_contactsImportParsed.conflicts)) {
      _contactsImportParsed.conflicts.forEach(cf => {
        const picked = document.querySelector(`input[name="${CSS.escape('imp-conflict-' + cf.number)}"]:checked`);
        if (picked && picked.value) {
          selected.push({ number: cf.number, new_display_name: picked.value });
        }
      });
    }
    if (!selected.length) {
      alert(t('contacts.import_select_one'));
      return;
    }
    _closeImportModal();
    _openConfirmModal(selected);
  }

  document.getElementById('contacts-mgmt-btn')?.addEventListener('click', openContactsPane);
  document.getElementById('contacts-close-btn')?.addEventListener('click', closeContactsPane);
  document.getElementById('contacts-back-btn')?.addEventListener('click', () => {
    closeContactsPane();
    if (typeof phoneLayout !== 'undefined' && phoneLayout.matches) closeDetailPane();
  });
  document.getElementById('contacts-open-import-btn')?.addEventListener('click', _openImportModal);
  document.getElementById('contacts-confirm-cancel')?.addEventListener('click', _closeConfirmModal);
  document.getElementById('contacts-confirm-close')?.addEventListener('click', _closeConfirmModal);
  document.getElementById('contacts-confirm-apply')?.addEventListener('click', _applyPendingUpdates);
  document.getElementById('contacts-import-cancel')?.addEventListener('click', _closeImportModal);
  document.getElementById('contacts-import-close')?.addEventListener('click', _closeImportModal);
  document.getElementById('contacts-import-review-btn')?.addEventListener('click', _reviewSelectedImport);

  document.getElementById('contacts-confirm-modal')?.addEventListener('click', e => {
    if (e.target.id === 'contacts-confirm-modal') _closeConfirmModal();
  });
  document.getElementById('contacts-import-modal')?.addEventListener('click', e => {
    if (e.target.id === 'contacts-import-modal') _closeImportModal();
  });

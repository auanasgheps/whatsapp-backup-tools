// ---- Contact Management pane & modals -----------------------------------

  let _contactsData = [];
  let _contactsSummary = { total: 0, saved: 0, unsaved_1on1: 0, locked: 0 };
  let _contactsTab = 'unsaved';
  let _contactsEditingNum = null;
  let _contactsEditingGroup = null;
  let _contactsGroupMembers = {};
  let _contactsPendingUpdates = [];
  let _contactsImportParsed = null;

  function closeContactsPane() {
    const pane = document.getElementById('pane-contacts');
    const btn = document.getElementById('contacts-mgmt-btn');
    if (pane) pane.style.display = 'none';
    if (btn) btn.classList.remove('active');
    if (currentChat) {
      const hdr = document.getElementById('chat-header');
      const scroll = document.getElementById('message-scroll');
      if (hdr) hdr.style.display = 'flex';
      if (scroll) scroll.style.display = 'flex';
    } else {
      const empty = document.getElementById('empty-pane');
      if (empty) empty.style.display = 'flex';
    }
  }

  function _pauseActiveChatMedia() {
    const scroll = document.getElementById('message-scroll');
    if (!scroll) return;
    scroll.querySelectorAll('video, audio').forEach(el => {
      try {
        el.pause();
        el.removeAttribute('src');
        el.load();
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
    try {
      const res = await fetch(API + '/api/contacts');
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Failed to load contacts');
      _contactsData = data.contacts || [];
      _contactsSummary = data.summary || { total: 0, saved: 0, unsaved_1on1: 0, locked: 0 };
      if (autoSelectTab) {
        _contactsTab = _contactsSummary.unsaved_1on1 > 0 ? 'unsaved' : 'all';
      }
      if (sub) {
        sub.textContent = `${_contactsSummary.saved} saved • ${_contactsSummary.unsaved_1on1} unsaved 1:1 • ${_contactsSummary.locked} locked`;
      }
      _renderContactsPane();
    } catch (err) {
      if (body) {
        body.innerHTML = `<div class="contacts-error-box">${esc(err.message)}</div>`;
      }
    }
  }

  function _renderContactRowHtml(c, isSubRow) {
    const friendly = formatPhoneNumber(c.number);
    const isEditing = _contactsEditingNum === c.number;
    const initials = c.display_name
      ? c.display_name.split(/\s+/).map(p => p[0]).slice(0, 2).join('').toUpperCase()
      : '#';
    const folderLabel = c.has_folder_on_disk && c.folder
      ? `Contacts/${c.folder}`
      : 'No folder on disk yet';

    const rowCls = isSubRow ? 'contacts-row is-subrow' : 'contacts-row';
    const avatarHtml = isSubRow
      ? ''
      : `<div class="contacts-avatar">${esc(initials)}</div>`;
    const nameLineHtml = isSubRow
      ? ''
      : `<div class="contacts-name-line">
           ${c.display_name
             ? `<span class="contacts-name">${esc(c.display_name)}</span>`
             : `<span class="contacts-name is-unsaved">Unsaved Contact</span>`}
           ${c.is_user_locked ? '<span class="contacts-badge is-locked">Locked</span>' : ''}
         </div>`;

    const actionsHtml = isEditing
      ? `<div class="contacts-inline-edit">
           <input id="contacts-edit-input-${esc(c.number)}" type="text" class="contacts-inline-input" value="${esc(c.display_name)}" placeholder="Enter contact name…" />
           <button type="button" class="contacts-btn is-primary" data-save-num="${esc(c.number)}">Save</button>
           <button type="button" class="contacts-btn" data-cancel-edit="1">Cancel</button>
         </div>`
      : `${c.is_user_locked ? `<button type="button" class="contacts-btn" data-unlock-num="${esc(c.number)}">Unlock</button>` : ''}
         <button type="button" class="contacts-btn" data-edit-num="${esc(c.number)}">${c.display_name ? 'Rename' : 'Assign Name'}</button>`;

    const rowInner = `
      <div class="${rowCls}">
        <div class="contacts-row-left">
          ${avatarHtml}
          <div class="contacts-meta">
            ${nameLineHtml}
            <div class="contacts-subline">
              <span>${esc(friendly)}</span> • <span>${c.message_count} msgs</span> • <span>${c.archived_media_count} files</span>
              ${isSubRow && c.is_user_locked ? '<span class="contacts-badge is-locked">Locked</span>' : ''}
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
           <input id="contacts-group-input-${esc(group.key)}" type="text" class="contacts-inline-input" value="${esc(name)}" placeholder="Enter contact name…" />
           <button type="button" class="contacts-btn is-primary" data-save-group="${esc(group.key)}">Save All</button>
           <button type="button" class="contacts-btn" data-cancel-edit="1">Cancel</button>
         </div>`
      : `<button type="button" class="contacts-btn" data-edit-group="${esc(group.key)}">Rename All</button>`;

    return `
      <div class="contacts-card">
        <div class="contacts-row is-group-header">
          <div class="contacts-row-left">
            <div class="contacts-avatar is-group">${esc(initials)}</div>
            <div class="contacts-meta">
              <div class="contacts-name-line">
                <span class="contacts-name">${esc(name)}</span>
                <span class="contacts-badge">${items.length} numbers</span>
              </div>
              <div class="contacts-subline">${totalMsgs} msgs • ${totalFiles} files across ${items.length} chats</div>
            </div>
          </div>
          <div class="contacts-row-actions">${actionsHtml}</div>
        </div>
        ${items.map(c => _renderContactRowHtml(c, true)).join('')}
      </div>`;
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
               <div class="contacts-banner-title">Suggestion: Name your unsaved 1:1 chats</div>
               <div class="contacts-banner-desc">You have ${_contactsSummary.unsaved_1on1} unsaved 1:1 chat(s) without a contact name. Assign names below or import your Google, Apple, or Microsoft contact book.</div>
             </div>
           </div>
           <div class="contacts-banner-actions">
             <button type="button" id="contacts-banner-unsaved-btn" class="contacts-btn">Show Unsaved</button>
             <button type="button" id="contacts-banner-import-btn" class="contacts-btn is-primary">Import Contact Book</button>
           </div>
         </div>`
      : '';

    const filtered = _contactsData.filter(c => {
      if (_contactsTab === 'unsaved' && (c.display_name || !c.has_1on1_chat)) return false;
      if (_contactsTab === 'locked' && !c.is_user_locked) return false;
      if (!q) return true;
      return (
        (c.display_name || '').toLowerCase().includes(q) ||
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

    const listHtml = ordered.length
      ? ordered.map(entry => {
          if (entry.type === 'single') return _renderContactRowHtml(entry.item, false);
          if (entry.items.length === 1) return _renderContactRowHtml(entry.items[0], false);
          return _renderGroupCardHtml(entry);
        }).join('')
      : '<div class="contacts-empty">No contacts match this filter.</div>';

    body.innerHTML = `
      <div class="contacts-body-wrap">
        ${bannerHtml}
        <div class="contacts-toolbar">
          <div class="contacts-tabs" role="tablist">
            <button type="button" class="filter-btn${_contactsTab === 'unsaved' ? ' active' : ''}" data-ctab="unsaved">Unsaved 1:1 (${_contactsSummary.unsaved_1on1})</button>
            <button type="button" class="filter-btn${_contactsTab === 'all' ? ' active' : ''}" data-ctab="all">All Contacts (${_contactsSummary.total})</button>
            <button type="button" class="filter-btn${_contactsTab === 'locked' ? ' active' : ''}" data-ctab="locked">User-Modified (${_contactsSummary.locked})</button>
          </div>
          <input id="contacts-search-input" type="search" class="contacts-search-input" value="${esc(prevQuery)}" placeholder="Search name, phone, folder…" autocomplete="off" />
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
        const pos = searchInp.selectionStart || 0;
        _renderContactsPane();
        const nextInp = body.querySelector('#contacts-search-input');
        if (nextInp) {
          nextInp.focus();
          nextInp.setSelectionRange(pos, pos);
        }
      });
    }

    body.querySelector('#contacts-banner-unsaved-btn')?.addEventListener('click', () => {
      _contactsTab = 'unsaved';
      _renderContactsPane();
    });
    body.querySelector('#contacts-banner-import-btn')?.addEventListener('click', _openImportModal);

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
          alert('Contact name cannot be empty. Use Unlock to revert to device sync.');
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
          alert('Contact name cannot be empty. Use Unlock to revert to device sync.');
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
        const res = await fetch(API + '/api/contacts/unlock', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ number: num }),
        });
        const data = await res.json();
        if (!res.ok) {
          alert(data.error || 'Failed to unlock contact.');
          return;
        }
        await _loadContactsData(false);
      });
    });
  }

  async function _openConfirmModal(updates) {
    const modal = document.getElementById('contacts-confirm-modal');
    const body = document.getElementById('contacts-confirm-body');
    const applyBtn = document.getElementById('contacts-confirm-apply');
    if (!modal || !body || !applyBtn) return;

    _contactsPendingUpdates = updates;
    body.innerHTML = `<div class="contacts-subline">${esc(t('common.loading'))}</div>`;
    applyBtn.disabled = true;
    modal.style.display = 'flex';

    try {
      const res = await fetch(API + '/api/contacts/preview-update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ updates }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Preview failed');

      const previews = data.previews || [];
      const diffHtml = previews.map(p => {
        const oldName = p.old_display_name || formatPhoneNumber(p.number);
        const oldFld = p.folder_exists_on_disk && p.old_folder ? `Contacts/${p.old_folder}` : '(no folder on disk yet)';
        const newFld = p.folder_exists_on_disk ? `Contacts/${p.new_folder}` : `(will create Contacts/${p.new_folder} when media is archived)`;
        const colWarn = p.collision ? '<div class="contacts-error-box">Collision: target folder already exists on disk!</div>' : '';
        return `
          <div class="contacts-diff-box">
            <div><strong>${esc(oldName)}</strong> → <strong>${esc(p.new_display_name)}</strong> (${esc(formatPhoneNumber(p.number))})</div>
            <div class="contacts-folder">${esc(oldFld)} → ${esc(newFld)}</div>
            ${p.affected_archive_copies ? `<div class="contacts-subline">${p.affected_archive_copies} archived file path(s) will be updated</div>` : ''}
            ${colWarn}
          </div>`;
      }).join('');

      const sweeperNote = data.has_sweeper_db
        ? `<div class="contacts-warn-box">Detected <code>.wab-sweeper.db</code>: sweep/restore paths will be updated automatically. If this contact is listed under <code>[sweep.chat]</code> in <code>wab-sweeper.toml</code>, update its <code>name</code> there before your next sweep.</div>`
        : '';

      body.innerHTML = `
        <p style="margin:0;color:var(--text-muted);line-height:1.45;">
          Confirming updates <code>.wa_media_archiver.db</code>, aligned media paths in <code>preserved_messages.db</code> / <code>.wa_viewer.db</code>, and renames existing folders on disk. Modified contacts are locked against future <code>wab-archiver</code> overwrites.
        </p>
        ${diffHtml}
        ${sweeperNote}`;
      applyBtn.disabled = Boolean(data.has_collision);
    } catch (err) {
      body.innerHTML = `<div class="contacts-error-box">${esc(err.message)}</div>`;
    }
  }

  function _closeConfirmModal() {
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
      const res = await fetch(API + '/api/contacts/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ updates: _contactsPendingUpdates, confirmed: true }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Update failed');

      _contactsEditingNum = null;
      _contactsEditingGroup = null;
      _contactsPendingUpdates = [];
      _closeConfirmModal();
      await _loadContactsData(false);
      if (typeof loadChats === 'function') loadChats();
    } catch (err) {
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
        Upload exports from <strong>Google Contacts</strong> (<code>.vcf</code> or Google <code>.csv</code>), <strong>Apple Contacts / iCloud</strong> (<code>.vcf</code>), or <strong>Microsoft Outlook / People</strong> (<code>.csv</code> or <code>.vcf</code>). Nothing is changed until you review and confirm.
      </p>
      <div class="contacts-dropzone">
        <div style="font-weight:600;font-size:13px;">Select a .vcf or .csv contact book file</div>
        <input id="contacts-import-file" type="file" accept=".vcf,.csv" />
      </div>`;
    modal.style.display = 'flex';
    body.querySelector('#contacts-import-file')?.addEventListener('change', _handleImportFileSelected);
  }

  function _closeImportModal() {
    const modal = document.getElementById('contacts-import-modal');
    if (modal) modal.style.display = 'none';
  }

  async function _handleImportFileSelected(e) {
    const file = e.target.files?.[0];
    const body = document.getElementById('contacts-import-body');
    const reviewBtn = document.getElementById('contacts-import-review-btn');
    if (!file || !body || !reviewBtn) return;

    const fd = new FormData();
    fd.append('file', file);
    body.innerHTML = `<div class="contacts-subline">${esc(t('common.loading'))}</div>`;

    try {
      const res = await fetch(API + '/api/contacts/import/parse', { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Failed to parse contact file');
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
          <div style="font-weight:600;margin-bottom:4px;">Duplicate conflict for ${esc(formatPhoneNumber(cf.number))}:</div>
          <div style="display:flex;flex-wrap:wrap;gap:10px;">
            ${(cf.candidate_names || []).map(nm => `
              <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
                <input type="radio" name="imp-conflict-${esc(cf.number)}" value="${esc(nm)}" /> ${esc(nm)}
              </label>`).join('')}
            <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
              <input type="radio" name="imp-conflict-${esc(cf.number)}" value="" checked /> Skip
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
          Parsed ${data.total_parsed} entries: ${(data.unsaved_matches || []).length} unsaved matched, ${(data.saved_matches || []).length} saved differ, ${(data.conflicts || []).length} conflicts, ${data.unmatched_count} unmatched ignored.
        </div>
        ${unsavedHtml ? `<div><strong>Unsaved 1:1 Chats Matched</strong></div>${unsavedHtml}` : ''}
        ${conflictHtml ? `<div><strong>Duplicate Conflicts</strong></div>${conflictHtml}` : ''}
        ${savedHtml ? `<div><strong>Existing Saved Contacts (opt-in)</strong></div>${savedHtml}` : ''}
        ${!unsavedHtml && !conflictHtml && !savedHtml ? '<div class="contacts-empty">No matching contacts found in this file.</div>' : ''}`;

      reviewBtn.style.display = (unsavedHtml || conflictHtml || savedHtml) ? 'inline-flex' : 'none';
    } catch (err) {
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
        const picked = document.querySelector(`input[name="imp-conflict-${cf.number}"]:checked`);
        if (picked && picked.value) {
          selected.push({ number: cf.number, new_display_name: picked.value });
        }
      });
    }
    if (!selected.length) {
      alert('Select at least one contact to apply.');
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
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      _closeConfirmModal();
      _closeImportModal();
    }
  });

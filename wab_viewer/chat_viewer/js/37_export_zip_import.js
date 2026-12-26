// ---- Export ZIP Import modal (Phase 3) ------------------------------------

(function () {
  const modal = document.getElementById('export-zip-modal');
  if (!modal) return;

  const state = {
    step: 'step1',
    uploadId: null,
    inspection: null,
    selectedMe: new Set(),
    selectedDateOrder: null,
    forceDateChoice: false,
    chatTitle: '',
    forceGroup: false,
    chatTypeOverride: null,
    mergeTarget: '', // '' = standalone, otherwise chat_id
    mergeChoiceTouched: false,
    targetChat: null, // { id, name, type } when opened directly from an existing live chat
    lastTriggerEl: null,
    jobId: null,
    pollTimer: null,
    lastResult: null,
    chatsRefreshPromise: null,
    uploading: false,
  };

  const el = id => document.getElementById(id);

  function _formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
    return (n / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
  }

  function _formatIsoDate(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso).slice(0, 10);
    return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  function _clearPoll() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function _discardStagedUpload() {
    if (!state.uploadId) return;
    const uid = state.uploadId;
    state.uploadId = null;
    try {
      await fetch(API + '/export-import/staging/' + encodeURIComponent(uid), { method: 'DELETE' });
    } catch (_) {}
  }

  function _setStepper(active) {
    [1, 2, 3].forEach(n => {
      const dot = el('ez-step-dot-' + n);
      const lbl = el('ez-step-lbl-' + n);
      if (!dot || !lbl) return;
      dot.classList.remove('is-active', 'is-done');
      lbl.classList.remove('is-active', 'is-done');
      if (n < active) {
        dot.classList.add('is-done');
        lbl.classList.add('is-done');
        dot.textContent = '✓';
      } else if (n === active) {
        dot.classList.add('is-active');
        lbl.classList.add('is-active');
        dot.textContent = String(n);
      } else {
        dot.textContent = String(n);
      }
    });
  }

  function _showView(viewName) {
    state.step = viewName;
    const views = {
      step1: 'ez-view-step1',
      step2: 'ez-view-step2',
      progress: 'ez-view-progress',
      done: 'ez-view-done',
      error: 'ez-view-error',
    };
    Object.entries(views).forEach(([key, id]) => {
      const node = el(id);
      if (node) node.style.display = (key === viewName) ? 'flex' : 'none';
    });

    if (viewName === 'step1') _setStepper(1);
    else if (viewName === 'step2') _setStepper(2);
    else _setStepper(3);

    const cancelBtn = el('ez-cancel-btn');
    const backBtn = el('ez-back-btn');
    const anotherBtn = el('ez-another-btn');
    const startBtn = el('ez-start-btn');
    const openBtn = el('ez-open-chat-btn');
    const closeBtn = el('export-zip-close');

    cancelBtn.style.display = (viewName === 'step1' || viewName === 'step2' || viewName === 'error') ? 'inline-flex' : 'none';
    cancelBtn.disabled = (viewName === 'step1' && state.uploading);
    backBtn.style.display = (viewName === 'step2') ? 'inline-flex' : 'none';
    anotherBtn.style.display = (viewName === 'done' || viewName === 'error') ? 'inline-flex' : 'none';
    startBtn.style.display = (viewName === 'step2') ? 'inline-flex' : 'none';
    openBtn.style.display = (viewName === 'done') ? 'inline-flex' : 'none';
    closeBtn.style.display = (viewName === 'progress') ? 'none' : 'inline-flex';

    _updateFooterHintAndStartState();
  }

  function _updateFooterHintAndStartState() {
    const hint = el('ez-footer-hint');
    const startBtn = el('ez-start-btn');
    if (state.step === 'step1') {
      hint.textContent = t('export_import.footer_step1');
      return;
    }
    if (state.step === 'step2') {
      const hasMe = state.selectedMe.size > 0;
      const hasDate = Boolean(state.selectedDateOrder);
      startBtn.disabled = !(hasMe && hasDate);
      if (!hasMe) {
        hint.textContent = t('export_import.footer_need_me');
      } else if (!hasDate) {
        hint.textContent = t('export_import.footer_need_date');
      } else {
        hint.textContent = t('export_import.footer_selected_me', { count: state.selectedMe.size });
      }
      return;
    }
    if (state.step === 'progress') {
      hint.textContent = t('export_import.footer_running');
      return;
    }
    hint.textContent = '';
  }

  function _resetState() {
    _clearPoll();
    state.inspection = null;
    state.selectedMe = new Set();
    state.selectedDateOrder = null;
    state.forceDateChoice = false;
    state.chatTitle = '';
    state.forceGroup = false;
    state.chatTypeOverride = null;
    state.mergeTarget = '';
    state.mergeChoiceTouched = false;
    state.jobId = null;
    state.lastResult = null;
    state.chatsRefreshPromise = null;
    state.uploading = false;
    el('ez-file-input').value = '';
    el('ez-upload-progress').style.display = 'none';
    el('ez-step1-error').style.display = 'none';
    el('ez-step2-error').style.display = 'none';
    el('ez-exif-timestamps').checked = false;
    el('ez-link-duplicates').checked = false;
    el('ez-timezone').value = '';
    el('ez-extra-markers').value = '';
  }

  function _renderTargetBanner() {
    const banner = el('ez-target-banner');
    if (!banner) return;
    if (!state.targetChat) {
      banner.style.display = 'none';
      return;
    }
    el('ez-target-banner-title').textContent = t('export_import.target_banner_title', { name: state.targetChat.name || state.targetChat.id });
    el('ez-target-banner-sub').textContent = t('export_import.target_banner_sub');
    banner.style.display = 'flex';
  }

  function _isLiveChat(chat) {
    return Boolean(
      chat && chat.id && !chat.is_imported_export && !String(chat.id).startsWith('export:')
    );
  }

  function _focusableElements() {
    return Array.from(
      modal.querySelectorAll('button, input, select, textarea, summary, [tabindex]')
    ).filter(node => {
      if (node.disabled || node.getAttribute('tabindex') === '-1') return false;
      return node.offsetParent !== null;
    });
  }

  window.openExportZipImportModal = function (targetChat) {
    state.lastTriggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    _resetState();
    state.targetChat = _isLiveChat(targetChat)
      ? { id: String(targetChat.id), name: targetChat.name || String(targetChat.id), type: targetChat.type || 'contact' }
      : null;
    _renderTargetBanner();
    _showView('step1');
    modal.style.display = 'flex';
    const dz = el('ez-dropzone');
    if (dz) dz.focus();
  };

  async function _closeModal(discard) {
    if (state.step === 'progress') return;
    _clearPoll();
    modal.style.display = 'none';
    const restoreEl = state.lastTriggerEl;
    state.lastTriggerEl = null;
    if (discard) await _discardStagedUpload();
    _resetState();
    if (restoreEl && restoreEl.isConnected && restoreEl.offsetParent !== null) {
      restoreEl.focus();
    }
  }

  function _renderSpeakers(speakers) {
    const wrap = el('ez-speaker-chips');
    wrap.innerHTML = '';
    (speakers || []).forEach(sp => {
      const btn = document.createElement('button');
      btn.type = 'button';
      const isSelected = state.selectedMe.has(sp.name);
      btn.className = 'ez-choice-card' + (isSelected ? ' is-selected' : '');
      const check = isSelected ? '✓ ' : '';
      btn.innerHTML = '<span>' + check + '<strong>' + esc(sp.name) + '</strong></span>' +
        '<span class="ez-speaker-count">' + esc(tp('export_import.speaker_msgs', sp.count)) + '</span>';
      btn.addEventListener('click', () => {
        if (state.selectedMe.has(sp.name)) state.selectedMe.delete(sp.name);
        else state.selectedMe.add(sp.name);
        _renderSpeakers(speakers);
        _updateFooterHintAndStartState();
      });
      wrap.appendChild(btn);
    });
  }

  function _renderDateSection(info) {
    const autoBox = el('ez-date-auto');
    const ambigBox = el('ez-date-ambig');
    const showChoice = info.date_order_ambiguous || state.forceDateChoice;
    autoBox.style.display = showChoice ? 'none' : 'flex';
    ambigBox.style.display = showChoice ? 'flex' : 'none';

    if (!showChoice) {
      const orderLabel = info.date_order === 'mdy' ? 'MM/DD/YYYY' : (info.date_order === 'ymd' ? 'YYYY/MM/DD' : 'DD/MM/YYYY');
      el('ez-date-auto-text').textContent = t('export_import.date_auto_label', { order: orderLabel });
      return;
    }

    const sample = (info.date_samples && info.date_samples[0]) || null;
    el('ez-date-sample-line').textContent = sample
      ? t('export_import.date_sample', { raw: sample.raw })
      : '';

    const dmyBtn = el('ez-date-dmy-btn');
    const mdyBtn = el('ez-date-mdy-btn');
    const ymdBtn = el('ez-date-ymd-btn');
    dmyBtn.innerHTML = '<strong>DD/MM/YYYY</strong><span class="ez-speaker-count">' + esc(sample ? sample.dmy_label : '25 Jul 2026') + '</span>';
    mdyBtn.innerHTML = '<strong>MM/DD/YYYY</strong><span class="ez-speaker-count">' + esc(sample ? sample.mdy_label : 'Jul 25, 2026') + '</span>';
    ymdBtn.innerHTML = '<strong>YYYY/MM/DD</strong><span class="ez-speaker-count">2026-07-25</span>';
    ymdBtn.style.display = state.forceDateChoice ? 'inline-flex' : 'none';

    [dmyBtn, mdyBtn, ymdBtn].forEach(b => {
      b.classList.toggle('is-selected', b.dataset.order === state.selectedDateOrder);
    });
  }

  function _renderMergeSection(info) {
    const merge = info.merge || { status: 'none', matches: [] };
    const section = el('ez-merge-section');
    const blocked = el('ez-merge-blocked');
    const timeline = el('ez-merge-timeline');
    const badge = el('ez-merge-badge');
    const opts = el('ez-merge-options');
    section.style.display = 'none';
    blocked.style.display = 'none';
    timeline.style.display = 'none';
    badge.style.display = 'none';
    opts.innerHTML = '';

    if (merge.status === 'preserved_only' || merge.status === 'none' || merge.status === 'pending_date_order') {
      state.mergeTarget = '';
      return;
    }

    if (merge.status === 'target_not_found') {
      state.mergeTarget = '';
      blocked.innerHTML =
        '<div class="ez-warn-title">' + esc(t('export_import.target_not_found_title')) + '</div>' +
        '<div>' + esc(t('export_import.target_not_found_body')) + '</div>';
      blocked.style.display = 'block';
      return;
    }

    if (merge.status === 'blocked_overlap' || merge.status === 'blocked_newer') {
      state.mergeTarget = '';
      const isNewer = merge.status === 'blocked_newer';
      const titleKey = isNewer ? 'export_import.merge_blocked_newer_title' : 'export_import.merge_blocked_title';
      const bodyKey = isNewer ? 'export_import.merge_blocked_newer_body' : 'export_import.merge_blocked_overlap_body';
      blocked.innerHTML =
        '<div class="ez-warn-title">' + esc(t(titleKey)) + '</div>' +
        '<div>' + esc(t(bodyKey)) + '</div>';
      blocked.style.display = 'block';
      return;
    }

    const allowed = (merge.matches || []).filter(m => m.can_merge);
    if (allowed.length === 0) {
      state.mergeTarget = '';
      return;
    }

    section.style.display = 'flex';
    const isTargeted = merge.status === 'prepend_targeted' && allowed.length === 1;
    el('ez-merge-title').textContent = isTargeted
      ? t('export_import.merge_targeted_title', { name: allowed[0].display_name })
      : (allowed.length === 1
        ? t('export_import.merge_single_title')
        : t('export_import.merge_multi_title'));
    badge.textContent = t('export_import.merge_safe_badge');
    badge.style.display = 'inline-flex';

    if (allowed.length === 1 && info.export_min_iso && info.export_max_iso) {
      const m = allowed[0];
      const liveStart = new Date(m.live_min_ts).toISOString();
      const liveEnd = new Date(m.live_max_ts).toISOString();
      timeline.style.display = 'flex';
      el('ez-timeline-labels').innerHTML =
        '<span>' + esc(t('export_import.timeline_export', { from: _formatIsoDate(info.export_min_iso), to: _formatIsoDate(info.export_max_iso) })) + '</span>' +
        '<span>' + esc(t('export_import.timeline_gap', { days: m.gap_days })) + '</span>' +
        '<span>' + esc(t('export_import.timeline_live', { from: _formatIsoDate(liveStart), to: _formatIsoDate(liveEnd) })) + '</span>';
    }

    const addOption = (value, labelHtml) => {
      const row = document.createElement('label');
      row.className = 'ez-radio-row';
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'ez-merge-target';
      input.value = value;
      input.checked = state.mergeTarget === value;
      input.addEventListener('change', () => {
        state.mergeChoiceTouched = true;
        state.mergeTarget = value;
      });
      const span = document.createElement('span');
      span.innerHTML = labelHtml;
      row.appendChild(input);
      row.appendChild(span);
      opts.appendChild(row);
    };

    if (isTargeted && !state.mergeChoiceTouched) {
      state.mergeTarget = allowed[0].chat_id;
    } else if (!allowed.some(m => m.chat_id === state.mergeTarget)) {
      state.mergeTarget = '';
    }
    addOption('', '<strong>' + esc(t('export_import.merge_keep_standalone')) + '</strong> <span class="ez-speaker-count">(' + esc(t('export_import.merge_default_hint')) + ')</span>');
    allowed.forEach(m => {
      addOption(
        m.chat_id,
        '<strong>' + esc(t('export_import.merge_into_label', { name: m.display_name })) + '</strong> ' +
        '<span class="ez-speaker-count">(' + esc(m.folder_root) + ')</span>'
      );
    });
  }

  function _renderStep2(info) {
    state.inspection = info;
    state.chatTitle = info.chat_title || '';
    state.forceGroup = info.chat_type === 'group';
    if (!info.date_order_ambiguous && info.date_order) {
      state.selectedDateOrder = info.date_order;
    }

    el('ez-sum-filename').textContent = info.filename || 'export.zip';
    el('ez-sum-platform').textContent = info.platform === 'ios' ? 'iOS' : 'Android';
    const mediaPart = info.media_attached_count > 0
      ? t('export_import.sum_media', { count: info.media_attached_count, size: _formatBytes(info.media_bytes) })
      : t('export_import.sum_no_media');
    const rangePart = (info.export_min_iso && info.export_max_iso)
      ? ' · ' + _formatIsoDate(info.export_min_iso) + ' → ' + _formatIsoDate(info.export_max_iso)
      : '';
    el('ez-sum-stats').textContent = t('export_import.sum_messages', { count: info.message_count }) + ' · ' + mediaPart + rangePart;

    el('ez-chat-title').value = state.chatTitle;
    el('ez-type-contact').classList.toggle('active', !state.forceGroup);
    el('ez-type-group').classList.toggle('active', state.forceGroup);
    el('ez-media-options').style.display = info.media_attached_count > 0 ? 'flex' : 'none';
    el('ez-step2-error').style.display = 'none';

    _renderSpeakers(info.speakers || []);
    _renderDateSection(info);
    _renderMergeSection(info);
    _updateFooterHintAndStartState();
  }

  async function _reInspect(overrides) {
    if (!state.uploadId) return;
    try {
      const payload = Object.assign({
        upload_id: state.uploadId,
        date_order: state.selectedDateOrder,
        chat_title: state.chatTitle || null,
        force_group: state.forceGroup,
        chat_type: state.chatTypeOverride,
        timezone: el('ez-timezone').value.trim() || null,
        extra_markers: el('ez-extra-markers').value.trim() || null,
        target_chat_id: state.targetChat ? state.targetChat.id : null,
      }, overrides || {});
      const res = await fetch(API + '/export-import/inspect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        el('ez-step2-error').textContent = data.error || t('export_import.error_title');
        el('ez-step2-error').style.display = 'block';
        return;
      }
      _renderStep2(data);
    } catch (err) {
      el('ez-step2-error').textContent = String(err.message || err);
      el('ez-step2-error').style.display = 'block';
    }
  }

  function _uploadAndInspect(file) {
    if (!file || state.uploading) return;
    if (!file.name.toLowerCase().endsWith('.zip')) {
      el('ez-step1-error').textContent = t('export_import.err_not_zip');
      el('ez-step1-error').style.display = 'block';
      return;
    }
    state.uploading = true;
    el('ez-step1-error').style.display = 'none';
    el('ez-upload-progress').style.display = 'flex';
    el('ez-upload-bar').style.width = '0%';
    el('ez-upload-text').textContent = t('export_import.uploading');
    el('ez-cancel-btn').disabled = true;

    const params = new URLSearchParams({ filename: file.name });
    const tz = el('ez-timezone').value.trim();
    const extra = el('ez-extra-markers').value.trim();
    if (tz) params.set('timezone', tz);
    if (extra) params.set('extra_markers', extra);
    if (state.targetChat) params.set('target_chat_id', state.targetChat.id);

    const xhr = new XMLHttpRequest();
    xhr.open('POST', API + '/export-import/inspect?' + params.toString());
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) {
        const pct = Math.min(95, Math.round((e.loaded / e.total) * 100));
        el('ez-upload-bar').style.width = pct + '%';
        el('ez-upload-text').textContent = pct >= 95
          ? t('export_import.analyzing')
          : t('export_import.uploading_pct', { pct });
      }
    };
    xhr.onload = () => {
      state.uploading = false;
      el('ez-cancel-btn').disabled = false;
      el('ez-upload-progress').style.display = 'none';
      let data = {};
      try { data = JSON.parse(xhr.responseText || '{}'); } catch (_) {}
      if (xhr.status === 401 && data.login_url && typeof _handleAuthRedirect === 'function') {
        if (_handleAuthRedirect(data.login_url)) return;
      }
      if (xhr.status >= 200 && xhr.status < 300 && data.upload_id) {
        state.uploadId = data.upload_id;
        state.selectedMe = new Set();
        state.selectedDateOrder = data.date_order || null;
        state.forceDateChoice = false;
        state.chatTypeOverride = null;
        state.mergeChoiceTouched = false;
        _showView('step2');
        _renderStep2(data);
      } else {
        el('ez-step1-error').textContent = data.error || t('export_import.error_title');
        el('ez-step1-error').style.display = 'block';
      }
    };
    xhr.onerror = () => {
      state.uploading = false;
      el('ez-cancel-btn').disabled = false;
      el('ez-upload-progress').style.display = 'none';
      el('ez-step1-error').textContent = t('export_import.err_network');
      el('ez-step1-error').style.display = 'block';
    };
    xhr.send(file);
  }

  async function _startImport() {
    if (!state.uploadId || state.selectedMe.size === 0 || !state.selectedDateOrder) return;
    el('ez-step2-error').style.display = 'none';
    const payload = {
      upload_id: state.uploadId,
      me: Array.from(state.selectedMe),
      date_order: state.selectedDateOrder,
      chat_title: el('ez-chat-title').value.trim() || null,
      force_group: state.forceGroup,
      chat_type: state.chatTypeOverride,
      timezone: el('ez-timezone').value.trim() || null,
      extra_markers: el('ez-extra-markers').value.trim() || null,
      exif_timestamps: el('ez-exif-timestamps').checked,
      link_duplicates: el('ez-link-duplicates').checked,
      merge_into: state.mergeTarget || null,
      no_merge: !state.mergeTarget,
    };
    try {
      const res = await fetch(API + '/export-import/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        el('ez-step2-error').textContent = data.error || t('export_import.error_title');
        el('ez-step2-error').style.display = 'block';
        return;
      }
      state.jobId = data.job_id;
      el('ez-job-title').textContent = t('export_import.importing_title', { title: data.chat_title || payload.chat_title || '' });
      el('ez-job-msg').textContent = data.message || '';
      el('ez-job-bar').style.width = (data.percent || 10) + '%';
      _showView('progress');
      _pollJob();
    } catch (err) {
      el('ez-step2-error').textContent = String(err.message || err);
      el('ez-step2-error').style.display = 'block';
    }
  }

  async function _pollJob() {
    if (!state.jobId) return;
    try {
      const res = await fetch(API + '/export-import/status/' + encodeURIComponent(state.jobId));
      const data = await res.json();
      if (!res.ok) {
        el('ez-error-detail').textContent = data.error || t('export_import.error_title');
        _showView('error');
        return;
      }
      el('ez-job-msg').textContent = data.message || '';
      el('ez-job-bar').style.width = (data.percent || 10) + '%';

      if (data.status === 'done' && data.result) {
        state.uploadId = null;
        state.lastResult = data.result;
        const r = data.result;
        el('ez-done-title').textContent = r.merged_into_live
          ? t('export_import.done_merged_title', { title: r.chat_title })
          : t('export_import.done_title', { title: r.chat_title });
        el('ez-done-sub').textContent = r.merged_into_live
          ? t('export_import.done_merged_sub')
          : t('export_import.done_sub');
        el('ez-kpi-inserted').textContent = String(r.messages_inserted || 0);
        el('ez-kpi-upgraded').textContent = String(r.messages_upgraded || 0);
        el('ez-kpi-skipped').textContent = String(r.messages_skipped || 0);
        el('ez-kpi-media').textContent = (r.media_copied || 0) + ' / ' + (r.media_reused || 0);
        let noteText = r.fts_indexed
          ? t('export_import.done_indexed_note')
          : t('export_import.done_no_index_note');
        if (r.media_missing > 0) {
          noteText += ' ' + t('export_import.done_missing_note', { count: r.media_missing });
        }
        el('ez-done-note').textContent = noteText;
        _showView('done');
        state.chatsRefreshPromise = typeof loadChats === 'function' ? loadChats() : null;
        return;
      }
      if (data.status === 'error') {
        state.uploadId = null;
        el('ez-error-detail').textContent = data.error || t('export_import.error_title');
        _showView('error');
        return;
      }
      state.pollTimer = setTimeout(_pollJob, 400);
    } catch (_) {
      state.pollTimer = setTimeout(_pollJob, 1000);
    }
  }

  async function _openImportedChat() {
    const r = state.lastResult;
    const refresh = state.chatsRefreshPromise;
    await _closeModal(false);
    if (!r) return;
    if (refresh) await refresh;
    let target = (allChats || []).find(c => c.id === r.chat_id && c.type === r.chat_type);
    if (!target && typeof loadChats === 'function') {
      await loadChats();
      target = (allChats || []).find(c => c.id === r.chat_id && c.type === r.chat_type);
    }
    if (!target) return;
    if (typeof openChatInSidebar === 'function') {
      openChatInSidebar(target);
      return;
    }
    if (typeof selectChat === 'function') {
      const itemEl = typeof _findChatListItem === 'function'
        ? _findChatListItem(target.id, target.type)
        : null;
      selectChat(target, itemEl);
    }
  }

  // Event bindings
  const settingsBtn = el('settings-import-zip-btn');
  if (settingsBtn) {
    settingsBtn.addEventListener('click', () => {
      if (typeof closeSettings === 'function') closeSettings();
      window.openExportZipImportModal(null);
    });
  }
  const emptyCta = el('empty-pane-import-btn');
  if (emptyCta) emptyCta.addEventListener('click', () => window.openExportZipImportModal(null));
  const chatMenuImportBtn = el('chat-import-zip-btn');
  if (chatMenuImportBtn) {
    chatMenuImportBtn.addEventListener('click', () => {
      if (typeof closeChatMenu === 'function') closeChatMenu();
      window.openExportZipImportModal(typeof currentChat !== 'undefined' ? currentChat : null);
    });
    const chatMenuBtn = el('chat-menu-btn');
    if (chatMenuBtn) {
      chatMenuBtn.addEventListener('click', () => {
        const isLiveChat = typeof currentChat !== 'undefined' && _isLiveChat(currentChat);
        chatMenuImportBtn.style.display = isLiveChat ? 'flex' : 'none';
      });
    }
  }

  el('export-zip-close').addEventListener('click', () => _closeModal(true));
  el('ez-cancel-btn').addEventListener('click', () => _closeModal(true));
  el('ez-back-btn').addEventListener('click', async () => {
    await _discardStagedUpload();
    _resetState();
    _showView('step1');
  });
  el('ez-another-btn').addEventListener('click', async () => {
    await _discardStagedUpload();
    _resetState();
    _showView('step1');
  });
  el('ez-start-btn').addEventListener('click', _startImport);
  el('ez-open-chat-btn').addEventListener('click', _openImportedChat);

  const dropzone = el('ez-dropzone');
  const fileInput = el('ez-file-input');
  el('ez-pick-btn').addEventListener('click', e => {
    e.stopPropagation();
    fileInput.click();
  });
  dropzone.addEventListener('click', () => fileInput.click());
  dropzone.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fileInput.click();
    }
  });
  dropzone.addEventListener('dragover', e => {
    e.preventDefault();
    dropzone.classList.add('is-dragover');
  });
  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('is-dragover'));
  dropzone.addEventListener('drop', e => {
    e.preventDefault();
    dropzone.classList.remove('is-dragover');
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) _uploadAndInspect(file);
  });
  fileInput.addEventListener('change', () => {
    const file = fileInput.files && fileInput.files[0];
    if (file) _uploadAndInspect(file);
  });

  el('ez-type-contact').addEventListener('click', () => {
    if (!state.forceGroup) return;
    state.forceGroup = false;
    state.chatTypeOverride = 'contact';
    _reInspect({ force_group: false, chat_type: 'contact' });
  });
  el('ez-type-group').addEventListener('click', () => {
    if (state.forceGroup) return;
    state.forceGroup = true;
    state.chatTypeOverride = 'group';
    _reInspect({ force_group: true, chat_type: 'group' });
  });
  el('ez-chat-title').addEventListener('change', () => {
    state.chatTitle = el('ez-chat-title').value.trim();
    _reInspect({ chat_title: state.chatTitle || null });
  });
  el('ez-date-change-btn').addEventListener('click', () => {
    state.forceDateChoice = true;
    if (state.inspection) _renderDateSection(state.inspection);
  });
  ['ez-date-dmy-btn', 'ez-date-mdy-btn', 'ez-date-ymd-btn'].forEach(id => {
    el(id).addEventListener('click', () => {
      const order = el(id).dataset.order;
      state.selectedDateOrder = order;
      state.forceDateChoice = false;
      _reInspect({ date_order: order });
    });
  });

  modal.addEventListener('click', e => {
    if (e.target === modal && state.step !== 'progress') _closeModal(true);
  });
  document.addEventListener('keydown', e => {
    if (modal.style.display !== 'flex') return;
    if (e.key === 'Escape' && state.step !== 'progress') {
      _closeModal(true);
      return;
    }
    if (e.key === 'Tab') {
      const items = _focusableElements();
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) {
        e.preventDefault();
        first.focus();
      }
    }
  });
})();

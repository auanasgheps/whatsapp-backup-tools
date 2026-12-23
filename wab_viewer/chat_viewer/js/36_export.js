// ---- Per-Chat Static Export Flyout Drawer --------------------------------
(function initExportDrawer() {
  const drawer = document.getElementById('chat-export-drawer');
  const openBtn = document.getElementById('chat-export-btn');
  const closeBtn = document.getElementById('export-drawer-close');
  const cancelBtn = document.getElementById('export-drawer-cancel');
  const startBtn = document.getElementById('export-drawer-start');
  const jobCancelBtn = document.getElementById('export-job-cancel');
  const fmtCards = document.querySelectorAll('input[name="export-format"]');
  const spanRadios = document.querySelectorAll('input[name="export-span"]');
  const customDatesWrap = document.getElementById('export-custom-dates');
  const fromInput = document.getElementById('export-date-from');
  const toInput = document.getElementById('export-date-to');
  const htmlOptsWrap = document.getElementById('export-html-options');
  const includeMediaCb = document.getElementById('export-include-media');
  const includeVideosWrap = document.getElementById('export-include-videos-wrap');
  const includeVideosCb = document.getElementById('export-include-videos');
  const estimateEl = document.getElementById('export-estimate-summary');
  const progressWrap = document.getElementById('export-progress-wrap');
  const progressBar = document.getElementById('export-progress-bar');
  const progressText = document.getElementById('export-progress-text');
  const errorEl = document.getElementById('export-error-msg');
  const subtitleEl = document.getElementById('export-drawer-subtitle');

  if (!drawer || !openBtn) return;

  let activeJobId = null;
  let pollTimer = null;
  let estimateTimer = null;
  let lastEstimate = null;
  let lastTriggerEl = null;
  let drawerSessionGen = 0;
  let estimateGen = 0;

  function _getSelectedFormat() {
    for (const r of fmtCards) {
      if (r.checked) return r.value;
    }
    return 'md';
  }

  function _getSelectedSpan() {
    for (const r of spanRadios) {
      if (r.checked) return r.value;
    }
    return 'all';
  }

  function _parseDateMs(dateStr, isEnd) {
    if (!dateStr) return null;
    const parts = dateStr.split('-').map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) return null;
    const d = isEnd
      ? new Date(parts[0], parts[1] - 1, parts[2], 23, 59, 59, 999)
      : new Date(parts[0], parts[1] - 1, parts[2], 0, 0, 0, 0);
    return d.getTime();
  }

  function _getTimeRangeParams() {
    if (_getSelectedSpan() !== 'custom') {
      return { start_ms: null, end_ms: null };
    }
    return {
      start_ms: _parseDateMs(fromInput ? fromInput.value : '', false),
      end_ms: _parseDateMs(toInput ? toInput.value : '', true),
    };
  }

  function _syncOptionVisibility() {
    const fmt = _getSelectedFormat();
    const isHtml = fmt === 'html';
    if (htmlOptsWrap) {
      htmlOptsWrap.style.display = isHtml ? 'block' : 'none';
    }
    if (includeVideosWrap && includeMediaCb) {
      includeVideosWrap.style.display = isHtml && includeMediaCb.checked ? 'flex' : 'none';
    }
    if (customDatesWrap) {
      customDatesWrap.style.display = _getSelectedSpan() === 'custom' ? 'flex' : 'none';
    }
    document.querySelectorAll('.export-format-card').forEach(card => {
      const input = card.querySelector('input[name="export-format"]');
      card.classList.toggle('is-selected', Boolean(input && input.checked));
    });
    _renderEstimate();
  }

  function _renderEstimate() {
    if (!estimateEl) return;
    if (!lastEstimate) {
      estimateEl.textContent = t('export.estimating');
      return;
    }
    const msgs = (lastEstimate.message_count || 0).toLocaleString();
    const fmt = _getSelectedFormat();
    if (fmt === 'md') {
      const words = (lastEstimate.estimated_md_words || 0).toLocaleString();
      estimateEl.textContent = t('export.estimate_md', { messages: msgs, words });
      return;
    }
    if (!includeMediaCb || !includeMediaCb.checked) {
      estimateEl.textContent = t('export.estimate_html_no_media', { messages: msgs });
      return;
    }
    let bytes = lastEstimate.media_bytes || 0;
    let count = lastEstimate.media_count || 0;
    if (includeVideosCb && !includeVideosCb.checked) {
      bytes = Math.max(0, bytes - (lastEstimate.video_bytes || 0));
      count = Math.max(0, count - (lastEstimate.video_count || 0));
    }
    const sizeStr = typeof _formatBytes === 'function' ? _formatBytes(bytes) : `${bytes} B`;
    estimateEl.textContent = t('export.estimate_html_media', {
      messages: msgs,
      files: count.toLocaleString(),
      size: sizeStr,
    });
  }

  async function _fetchEstimate() {
    if (!currentChat) return;
    const estGen = ++estimateGen;
    const targetChatId = currentChat.id;
    lastEstimate = null;
    _renderEstimate();
    const { start_ms, end_ms } = _getTimeRangeParams();
    const params = new URLSearchParams({
      chat_id: targetChatId,
      chat_type: currentChat.type || '',
    });
    if (start_ms !== null) params.set('start_ms', String(start_ms));
    if (end_ms !== null) params.set('end_ms', String(end_ms));
    try {
      const res = await fetch(`${API}/export/estimate?${params.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const estData = await res.json();
      if (estGen !== estimateGen || !currentChat || currentChat.id !== targetChatId) return;
      lastEstimate = estData;
      _renderEstimate();
    } catch (_err) {
      if (estGen !== estimateGen) return;
      if (estimateEl) estimateEl.textContent = t('export.estimate_failed');
    }
  }

  function _scheduleEstimate() {
    clearTimeout(estimateTimer);
    estimateTimer = setTimeout(_fetchEstimate, 200);
  }

  function _setExportingState(isExporting) {
    if (startBtn) startBtn.disabled = isExporting;
    if (cancelBtn) cancelBtn.style.display = isExporting ? 'none' : 'inline-block';
    if (progressWrap) progressWrap.style.display = isExporting ? 'block' : 'none';
    if (jobCancelBtn) jobCancelBtn.style.display = isExporting ? 'inline-block' : 'none';
  }

  function _showError(msg) {
    if (!errorEl) return;
    errorEl.textContent = msg;
    errorEl.style.display = 'block';
  }

  function _clearError() {
    if (!errorEl) return;
    errorEl.textContent = '';
    errorEl.style.display = 'none';
  }

  function closeChatExportDrawer() {
    drawerSessionGen++;
    estimateGen++;
    clearTimeout(pollTimer);
    clearTimeout(estimateTimer);
    if (activeJobId) {
      _cancelRunningJob();
    }
    drawer.classList.remove('open');
    drawer.style.display = 'none';
    if (lastTriggerEl && typeof lastTriggerEl.focus === 'function') {
      lastTriggerEl.focus();
    }
  }
  window.closeChatExportDrawer = closeChatExportDrawer;

  function openChatExportDrawer() {
    if (!currentChat) return;
    drawerSessionGen++;
    lastTriggerEl = document.activeElement;
    if (typeof closeChatMenu === 'function') closeChatMenu();
    if (typeof closeChatInfo === 'function') closeChatInfo();
    if (typeof closeChatStarred === 'function') closeChatStarred();
    if (typeof closeChatTranscriptionDrawer === 'function') closeChatTranscriptionDrawer();
    if (typeof closeMediaGallery === 'function') closeMediaGallery();

    _clearError();
    _setExportingState(false);
    if (progressBar) progressBar.style.width = '0%';
    if (progressText) progressText.textContent = '';
    if (subtitleEl) {
      subtitleEl.textContent = currentChat.display_name || currentChat.name || currentChat.id || '';
    }
    _syncOptionVisibility();
    drawer.style.display = 'flex';
    drawer.classList.add('open');
    _fetchEstimate();
    if (closeBtn) closeBtn.focus();
  }

  async function _pollJobStatus(jobId) {
    if (activeJobId !== jobId) return;
    try {
      const res = await fetch(`${API}/export/status/${encodeURIComponent(jobId)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (activeJobId !== jobId) return;

      if (progressBar && data.total > 0) {
        const pct = Math.min(100, Math.round((data.current / data.total) * 100));
        progressBar.style.width = `${pct}%`;
      } else if (progressBar) {
        progressBar.style.width = '50%';
      }
      if (progressText) {
        progressText.textContent = data.total > 0
          ? t('export.progress_items', { current: data.current, total: data.total })
          : t('export.progress_messages', { count: data.current || 0 });
      }

      if (data.status === 'ready') {
        activeJobId = null;
        _setExportingState(false);
        const dlUrl = `${API}/export/download/${encodeURIComponent(jobId)}`;
        const a = document.createElement('a');
        a.href = dlUrl;
        a.download = data.filename || '';
        document.body.appendChild(a);
        a.click();
        a.remove();
        closeChatExportDrawer();
        return;
      }
      if (data.status === 'cancelled') {
        activeJobId = null;
        _setExportingState(false);
        return;
      }
      if (data.status === 'error') {
        activeJobId = null;
        _setExportingState(false);
        _showError(data.error || t('export.failed'));
        return;
      }
      pollTimer = setTimeout(() => _pollJobStatus(jobId), 350);
    } catch (_err) {
      activeJobId = null;
      _setExportingState(false);
      _showError(t('export.failed'));
    }
  }

  async function _startExport() {
    if (!currentChat) return;
    _clearError();
    const fmt = _getSelectedFormat();
    const { start_ms, end_ms } = _getTimeRangeParams();
    if (start_ms !== null && end_ms !== null && start_ms > end_ms) {
      _showError('Start date must be before or equal to end date.');
      return;
    }
    _setExportingState(true);
    if (progressBar) progressBar.style.width = '8%';
    if (progressText) progressText.textContent = t('export.preparing');

    const payload = {
      chat_id: currentChat.id,
      chat_type: currentChat.type || '',
      format: fmt,
      include_media: fmt === 'html' && Boolean(includeMediaCb && includeMediaCb.checked),
      include_videos: fmt === 'html' && Boolean(includeVideosCb && includeVideosCb.checked),
      start_ms,
      end_ms,
    };

    const sessionGen = drawerSessionGen;
    try {
      const res = await fetch(`${API}/export/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (sessionGen !== drawerSessionGen || !drawer.classList.contains('open')) {
        if (res.ok && data && data.job_id) {
          fetch(`${API}/export/cancel/${encodeURIComponent(data.job_id)}`, { method: 'POST' }).catch(() => {});
        }
        return;
      }
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      activeJobId = data.job_id;
      _pollJobStatus(activeJobId);
    } catch (err) {
      if (sessionGen !== drawerSessionGen) return;
      _setExportingState(false);
      _showError(err.message || t('export.failed'));
    }
  }

  async function _cancelRunningJob() {
    if (!activeJobId) return;
    const jobId = activeJobId;
    activeJobId = null;
    clearTimeout(pollTimer);
    try {
      await fetch(`${API}/export/cancel/${encodeURIComponent(jobId)}`, { method: 'POST' });
    } catch (_err) {
      // ignore
    }
    _setExportingState(false);
  }

  openBtn.addEventListener('click', openChatExportDrawer);
  if (closeBtn) closeBtn.addEventListener('click', closeChatExportDrawer);
  if (cancelBtn) cancelBtn.addEventListener('click', closeChatExportDrawer);
  if (startBtn) startBtn.addEventListener('click', _startExport);
  if (jobCancelBtn) jobCancelBtn.addEventListener('click', _cancelRunningJob);

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && drawer.classList.contains('open')) {
      closeChatExportDrawer();
    }
  });

  fmtCards.forEach(r => r.addEventListener('change', _syncOptionVisibility));
  spanRadios.forEach(r => r.addEventListener('change', () => {
    _syncOptionVisibility();
    _scheduleEstimate();
  }));
  if (includeMediaCb) includeMediaCb.addEventListener('change', _syncOptionVisibility);
  if (includeVideosCb) includeVideosCb.addEventListener('change', _syncOptionVisibility);
  if (fromInput) fromInput.addEventListener('change', _scheduleEstimate);
  if (toInput) toInput.addEventListener('change', _scheduleEstimate);
})();

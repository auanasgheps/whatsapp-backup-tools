  // ---- Static Export Runtime Shim & Offline Pagination Engine -------------
  const STATIC_EXPORT = true;
  const API = '';
  const MEDIA = '';

  const STATIC_I18N = {
    'common.you': 'You',
    'common.unknown': 'Unknown',
    'common.unavailable': 'Unavailable',
    'common.preserved': 'Preserved',
    'common.edited': 'Edited',
    'common.forwarded': 'Forwarded',
    'common.frequently_forwarded': 'Frequently forwarded',
    'common.deleted': 'Deleted',
    'common.today': 'Today',
    'common.yesterday': 'Yesterday',
    'msg.quoted_fallback': 'Message',
    'msg.gif_play': 'Play GIF',
    'msg.view_once': 'View once',
    'msg.view_once_photo': 'View-once photo',
    'msg.view_once_video': 'View-once video',
    'msg.view_once_audio': 'View-once audio',
    'msg.voice_note': 'Voice note',
    'msg.audio': 'Audio',
    'msg.voice_msg': 'Voice message',
    'msg.video_msg': 'Video message',
    'msg.playback_speed_aria': 'Playback speed {rate}x',
    'msg.document': 'Document',
    'msg.sticker': 'Sticker',
    'msg.location': 'Location',
    'msg.live_location': 'Live location',
    'msg.shared_location': 'Location',
    'msg.contact': 'Contact',
    'msg.contact_card': 'Contact card',
    'msg.view_contact_vcf': 'Download contact (.vcf)',
    'msg.poll': 'Poll',
    'msg.poll_votes': '{count} votes',
    'msg.missing_media': 'Media unavailable',
    'msg.deleted_you': 'You deleted this message',
    'msg.deleted_other': 'This message was deleted',
    'msg.deleted_admin': 'This message was deleted by an admin',
    'msg.edited': 'Edited',
    'msg.edited_on': 'Edited {time}',
    'msg.pinned_icon': 'Pinned message',
    'msg.starred_icon': 'Starred message',
    'msg.forwarded': 'Forwarded',
    'msg.frequently_forwarded': 'Frequently forwarded',
    'msg.unopened': 'Unopened',
    'msg.opened': 'Opened',
    'msg.jump_to_original': 'Jump to original message',
    'msg.mute': 'Mute',
    'msg.unmute': 'Unmute',
    'msg.mute_video_aria': 'Mute video',
    'msg.unmute_video_aria': 'Unmute video',
    'msg.live': 'Live',
    'msg.live_photo_hint': 'Live Photo',
    'msg.link_preview_aria': 'Open link: {title}',
    'media.photo': 'Photo',
    'media.video': 'Video',
    'media.voice_message': 'Voice message',
    'media.audio': 'Audio',
    'media.document': 'Document',
    'media.sticker': 'Sticker',
    'media.gif': 'GIF',
    'media.contact': 'Contact',
    'media.location': 'Location',
    'media.link': 'Link',
    'details.msg_details': 'Message info',
    'details.call_details': 'Call info',
    'details.preserved_from_backup': 'Preserved from backup',
    'details.reason_msg_deleted': 'Deleted after backup',
    'details.reason_chat_deleted': 'Chat deleted',
    'calls.voice_call': 'Voice call',
    'calls.video_call': 'Video call',
    'calls.group_voice_call': 'Group voice call',
    'calls.group_video_call': 'Group video call',
    'calls.missed_voice': 'Missed voice call',
    'calls.missed_video': 'Missed video call',
    'calls.missed': 'Missed',
    'calls.outgoing': 'Outgoing',
    'calls.incoming': 'Incoming',
    'calls.declined': 'Declined',
    'calls.canceled': 'Canceled',
    'calls.no_answer': 'No answer',
    'map.title': 'Open location',
    'map.google_maps': 'Google Maps',
    'map.apple_maps': 'Apple Maps',
    'map.openstreetmap': 'OpenStreetMap',
    'maps.copy_coords_val': 'Copy {lat}, {lng}',
    'maps.copied': 'Copied!',
    'gallery.zoom_reset': '{pct}% (click to reset)',
    'gallery.zoom_reset_title': 'Click to reset zoom',
  };

  function t(key, vars) {
    let str = STATIC_I18N[key] || key;
    if (vars && typeof vars === 'object') {
      for (const [k, v] of Object.entries(vars)) {
        str = str.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v));
      }
    }
    return str;
  }

  function tp(key, count, vars) {
    return t(key, Object.assign({ count }, vars || {}));
  }

  function getActiveLang() {
    return 'en';
  }

  let currentChat = null;
  let msgList = [];
  let isUserAtBottom = false;
  let suppressScroll = false;
  let currentPage = 1;
  const pageCache = new Map();
  const pendingPageResolvers = new Map();
  const prefs = { date_format: 'DD/MM/YYYY', theme: 'light', font_size: 'medium', voice_speed: '1' };
  const videoThumbCache = new Map();
  const MAX_CONCURRENT_VIDEO_PROBES = 2;
  let activeVideoProbes = 0;
  const videoProbeQueue = [];
  const _chatPins = [];
  const buildVoiceTranscribeControl = null;

  function localizeSender(name) {
    if (name === 'You') return t('common.you');
    if (name === 'Unknown') return t('common.unknown');
    return name || '';
  }

  function formatSystemEventText(msg) {
    if (msg && msg.system_event && msg.system_event.key) {
      const ev = msg.system_event;
      const params = ev.params || {};
      return t(ev.key, params);
    }
    return (msg && msg.text_body) || '';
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

  function _formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  function _sanitizeMediaName(name) {
    if (!name) return '';
    return String(name).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').trim();
  }

  function _getCallMediaSvg(isVideo, size) {
    const px = size || 16;
    if (isVideo) {
      return `<svg width="${px}" height="${px}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>`;
    }
    return `<svg width="${px}" height="${px}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>`;
  }

  function _getCallDirectionSvg(callType) {
    if (callType === 'missed') {
      return '<svg class="call-item-arrow call-icon-missed" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><polyline points="23 6 13.5 15.5 8.5 10.5 1 18"/></svg>';
    }
    if (callType === 'incoming') {
      return '<svg class="call-item-arrow call-icon-in" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><line x1="17" y1="7" x2="7" y2="17"/><polyline points="17 17 7 17 7 7"/></svg>';
    }
    return '<svg class="call-item-arrow call-icon-out" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><line x1="7" y1="17" x2="17" y2="7"/><polyline points="7 7 17 7 17 17"/></svg>';
  }

  function _formatCallOutcomeText(callType, outcome, durationSec) {
    if (callType === 'missed' && (!durationSec || durationSec <= 0)) {
      return t(outcome === 'declined' ? 'calls.declined' : 'calls.missed');
    }
    const dirLabel = t(callType === 'outgoing' ? 'calls.outgoing' : 'calls.incoming');
    if (durationSec > 0) {
      return `${dirLabel} · ${fmtDuration(durationSec)}`;
    }
    if (outcome === 'canceled') {
      return `${dirLabel} · ${t('calls.canceled')}`;
    }
    return `${dirLabel} · ${t('calls.no_answer')}`;
  }

  function renderCallCard(msg) {
    const c = msg.call || {};
    let callType = c.call_type || (msg.from_me ? 'outgoing' : 'incoming');
    if ((c.duration_sec && c.duration_sec > 0) && callType === 'missed') {
      callType = c.from_me ? 'outgoing' : 'incoming';
    }
    const isMissed = callType === 'missed';
    const card = document.createElement('div');
    card.className = 'msg-call-card';
    const iconWrap = document.createElement('div');
    iconWrap.className = 'msg-call-icon' + (isMissed ? ' missed' : '');
    iconWrap.innerHTML = _getCallMediaSvg(!!c.video, 18);
    card.appendChild(iconWrap);
    const body = document.createElement('div');
    body.className = 'msg-call-body';
    const title = document.createElement('div');
    title.className = 'msg-call-title';
    title.textContent = c.video
      ? t(c.is_group ? 'calls.group_video_call' : 'calls.video_call')
      : t(c.is_group ? 'calls.group_voice_call' : 'calls.voice_call');
    body.appendChild(title);
    const status = document.createElement('div');
    status.className = 'msg-call-status' + (isMissed ? ' missed' : '');
    const arrowSpan = document.createElement('span');
    arrowSpan.className = 'msg-call-arrow';
    arrowSpan.innerHTML = _getCallDirectionSvg(callType);
    status.appendChild(arrowSpan);
    const statusLabel = document.createElement('span');
    statusLabel.textContent = _formatCallOutcomeText(callType, c.outcome, c.duration_sec || 0);
    status.appendChild(statusLabel);
    body.appendChild(status);
    card.appendChild(body);
    return card;
  }

  function showMsgDetails() {}
  function showCallDetails() {}
  function showReactionDetails() {}
  function jumpToTimestamp() { return Promise.resolve(null); }

  window.__EXPORT_PAGE_CB = function (pageNum, rows) {
    pageCache.set(pageNum, Array.isArray(rows) ? rows : []);
    const resolvers = pendingPageResolvers.get(pageNum);
    if (resolvers) {
      pendingPageResolvers.delete(pageNum);
      for (const entry of resolvers) entry.resolve(pageCache.get(pageNum));
    }
  };

  function loadExportPage(pageNum) {
    const meta = window.EXPORT_META || {};
    const totalPages = Math.max(1, meta.totalPages || 1);
    const clamped = Math.max(1, Math.min(pageNum, totalPages));
    if (pageCache.has(clamped)) {
      return Promise.resolve(pageCache.get(clamped));
    }
    if (!meta.chunked) {
      const all = Array.isArray(window.EXPORT_MESSAGES) ? window.EXPORT_MESSAGES : [];
      const size = meta.pageSize || 500;
      const start = (clamped - 1) * size;
      const slice = all.slice(start, start + size);
      pageCache.set(clamped, slice);
      return Promise.resolve(slice);
    }
    return new Promise((resolve, reject) => {
      if (!pendingPageResolvers.has(clamped)) {
        pendingPageResolvers.set(clamped, []);
        const script = document.createElement('script');
        const padded = String(clamped).padStart(3, '0');
        script.src = `data/page_${padded}.js`;
        script.onerror = () => {
          const list = pendingPageResolvers.get(clamped) || [];
          pendingPageResolvers.delete(clamped);
          const err = new Error(`Failed to load page ${clamped}`);
          for (const entry of list) entry.reject(err);
        };
        document.body.appendChild(script);
      }
      pendingPageResolvers.get(clamped).push({ resolve, reject });
    });
  }

  function _formatDateHeader(tsMs) {
    const d = new Date(tsMs);
    return d.toLocaleDateString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
  }

  function _renderPaginationBar(container, pageNum, totalPages) {
    if (!container) return;
    if (totalPages <= 1) {
      container.style.display = 'none';
      container.innerHTML = '';
      return;
    }
    container.style.display = 'flex';
    container.innerHTML = '';

    const mkBtn = (label, target, disabled) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'export-page-btn';
      btn.textContent = label;
      btn.disabled = disabled;
      btn.addEventListener('click', () => goToExportPage(target, false));
      return btn;
    };

    container.appendChild(mkBtn('« First', 1, pageNum <= 1));
    container.appendChild(mkBtn('‹ Prev', pageNum - 1, pageNum <= 1));

    const info = document.createElement('span');
    info.className = 'export-page-info';
    info.textContent = `Page ${pageNum} of ${totalPages}`;
    container.appendChild(info);

    container.appendChild(mkBtn('Next ›', pageNum + 1, pageNum >= totalPages));
    container.appendChild(mkBtn('Last »', totalPages, pageNum >= totalPages));
  }

  async function goToExportPage(pageNum, highlightMsgId) {
    const meta = window.EXPORT_META || {};
    const totalPages = Math.max(1, meta.totalPages || 1);
    currentPage = Math.max(1, Math.min(pageNum, totalPages));

    const scroll = document.getElementById('message-scroll');
    if (!scroll) return;
    scroll.innerHTML = '';

    const rows = await loadExportPage(currentPage);
    msgList = rows;

    if (rows.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'export-empty-state';
      empty.textContent = 'No messages in this export.';
      scroll.appendChild(empty);
    } else {
      const grouped = typeof computeRenderUnits === 'function'
        ? computeRenderUnits(rows)
        : rows.map(m => ({ type: 'single', msg: m }));
      let lastDateKey = null;
      const frag = document.createDocumentFragment();
      for (const item of grouped) {
        const firstMsg = item.type === 'group' ? item.members[0] : item.msg;
        const tsMs = firstMsg.timestamp_ms;
        const d = new Date(tsMs);
        const dateKey = `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
        if (dateKey !== lastDateKey) {
          lastDateKey = dateKey;
          const div = document.createElement('div');
          div.className = 'date-divider';
          const span = document.createElement('span');
          span.textContent = _formatDateHeader(tsMs);
          div.appendChild(span);
          frag.appendChild(div);
        }
        const el = renderBubble(item);
        if (el) frag.appendChild(el);
      }
      scroll.appendChild(frag);
    }

    _renderPaginationBar(document.getElementById('export-pagination-top'), currentPage, totalPages);
    _renderPaginationBar(document.getElementById('export-pagination-bottom'), currentPage, totalPages);

    if (highlightMsgId) {
      const targetEl = typeof rowForMsgId === 'function' ? rowForMsgId(highlightMsgId) : null;
      if (targetEl) {
        targetEl.scrollIntoView({ behavior: 'instant', block: 'center' });
        const bubble = targetEl.querySelector('.msg-bubble, .msg-service-bubble') || targetEl;
        bubble.classList.add('jump-highlight-emerald');
        setTimeout(() => bubble.classList.remove('jump-highlight-emerald'), 2200);
        return;
      }
    }
    scroll.scrollTop = 0;
  }

  function jumpToMsg(targetMsgId) {
    if (!targetMsgId) return;
    const key = String(targetMsgId);
    const localEl = typeof rowForMsgId === 'function' ? rowForMsgId(key) : null;
    if (localEl) {
      localEl.scrollIntoView({ behavior: 'instant', block: 'center' });
      const bubble = localEl.querySelector('.msg-bubble, .msg-service-bubble') || localEl;
      bubble.classList.add('jump-highlight-emerald');
      setTimeout(() => bubble.classList.remove('jump-highlight-emerald'), 2200);
      return;
    }
    const meta = window.EXPORT_META || {};
    const qMap = meta.quotedPageMap || {};
    if (qMap[key]) {
      goToExportPage(qMap[key], key);
      return;
    }
    if (!meta.chunked && Array.isArray(window.EXPORT_MESSAGES)) {
      const idx = window.EXPORT_MESSAGES.findIndex(m => String(m.msg_id) === key);
      if (idx !== -1) {
        const targetPage = Math.floor(idx / (meta.pageSize || 500)) + 1;
        goToExportPage(targetPage, key);
      }
    }
  }

  let searchMatches = [];
  let searchIdx = -1;

  function _runOfflineSearch(query) {
    const q = (query || '').trim().toLowerCase();
    const countEl = document.getElementById('export-search-count');
    const prevBtn = document.getElementById('export-search-prev');
    const nextBtn = document.getElementById('export-search-next');
    searchMatches = [];
    searchIdx = -1;

    if (!q) {
      if (countEl) countEl.textContent = '';
      if (prevBtn) prevBtn.style.display = 'none';
      if (nextBtn) nextBtn.style.display = 'none';
      return;
    }

    const meta = window.EXPORT_META || {};
    if (!meta.chunked && Array.isArray(window.EXPORT_MESSAGES)) {
      const pageSize = meta.pageSize || 500;
      window.EXPORT_MESSAGES.forEach((m, idx) => {
        const hay = `${m.text_body || ''} ${m.sender || ''} ${m.sender_name || ''} ${m.media_name || ''} ${m.quoted_text || ''}`.toLowerCase();
        if (hay.includes(q)) {
          searchMatches.push({ page: Math.floor(idx / pageSize) + 1, msgId: m.msg_id });
        }
      });
    } else {
      const loadedPages = Array.from(pageCache.keys()).sort((a, b) => a - b);
      for (const pageNum of loadedPages) {
        const rows = pageCache.get(pageNum) || [];
        for (const m of rows) {
          const hay = `${m.text_body || ''} ${m.sender || ''} ${m.sender_name || ''} ${m.media_name || ''} ${m.quoted_text || ''}`.toLowerCase();
          if (hay.includes(q)) {
            searchMatches.push({ page: pageNum, msgId: m.msg_id });
          }
        }
      }
    }

    if (searchMatches.length > 0) {
      searchIdx = 0;
      if (countEl) countEl.textContent = `1 / ${searchMatches.length}`;
      if (prevBtn) prevBtn.style.display = 'inline-block';
      if (nextBtn) nextBtn.style.display = 'inline-block';
      const first = searchMatches[0];
      goToExportPage(first.page, first.msgId);
    } else {
      if (countEl) countEl.textContent = '0';
      if (prevBtn) prevBtn.style.display = 'none';
      if (nextBtn) nextBtn.style.display = 'none';
    }
  }

  function _stepSearch(delta) {
    if (!searchMatches.length) return;
    searchIdx = (searchIdx + delta + searchMatches.length) % searchMatches.length;
    const countEl = document.getElementById('export-search-count');
    if (countEl) countEl.textContent = `${searchIdx + 1} / ${searchMatches.length}`;
    const hit = searchMatches[searchIdx];
    goToExportPage(hit.page, hit.msgId);
  }

  function initStaticExport() {
    const meta = window.EXPORT_META || {};
    currentChat = {
      id: meta.chatId || '',
      type: meta.chatType || 'contact',
      display_name: meta.chatTitle || 'WhatsApp Chat',
    };

    const subtitle = document.getElementById('export-chat-subtitle');
    if (subtitle) {
      const parts = [];
      parts.push(`${(meta.totalMessages || 0).toLocaleString()} messages`);
      if (meta.firstTsMs && meta.lastTsMs) {
        parts.push(`${_formatDateHeader(meta.firstTsMs)} – ${_formatDateHeader(meta.lastTsMs)}`);
      }
      if (meta.exportedAt) {
        parts.push(`Exported ${meta.exportedAt}`);
      }
      subtitle.textContent = parts.join(' · ');
    }

    const monthSel = document.getElementById('export-month-jump');
    if (monthSel) {
      const pages = Array.isArray(meta.pages) ? meta.pages : [];
      const seenLabels = new Set();
      const defaultOpt = document.createElement('option');
      defaultOpt.value = '';
      defaultOpt.textContent = 'Jump to month…';
      monthSel.appendChild(defaultOpt);
      for (const p of pages) {
        if (!p.label || seenLabels.has(p.label)) continue;
        seenLabels.add(p.label);
        const opt = document.createElement('option');
        opt.value = String(p.page);
        opt.textContent = p.label;
        monthSel.appendChild(opt);
      }
      monthSel.addEventListener('change', () => {
        const val = parseInt(monthSel.value, 10);
        if (!isNaN(val)) {
          goToExportPage(val, false);
        }
      });
    }

    const searchInput = document.getElementById('export-search-input');
    if (searchInput) {
      let timer = null;
      searchInput.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(() => _runOfflineSearch(searchInput.value), 180);
      });
    }
    const prevBtn = document.getElementById('export-search-prev');
    if (prevBtn) prevBtn.addEventListener('click', () => _stepSearch(-1));
    const nextBtn = document.getElementById('export-search-next');
    if (nextBtn) nextBtn.addEventListener('click', () => _stepSearch(1));

    const themeBtn = document.getElementById('export-theme-btn');
    if (themeBtn) {
      themeBtn.addEventListener('click', () => {
        const htmlEl = document.documentElement;
        const next = htmlEl.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        htmlEl.setAttribute('data-theme', next);
        themeBtn.textContent = next === 'dark' ? '☀' : '☾';
      });
    }

    goToExportPage(1, false).catch(err => {
      window.__EXPORT_ERROR = String((err && err.stack) || err);
    });
  }

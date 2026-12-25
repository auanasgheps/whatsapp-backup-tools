function renderBubble(unit) {
    const isGroupChat = Boolean(currentChat && currentChat.type === 'group');
    if (unit.type === 'group') {
      const group = unit.members;
      const msg = group[0];
      const row = document.createElement('div');
      row.className = 'msg-row ' + (msg.from_me ? 'sent' : 'recv');
      row.dataset.msgId = String(msg.msg_id);
      row.dataset.ts = String(msg.timestamp_ms || 0);
      row.dataset.groupIds = group.map(m => String(m.msg_id)).join(' ');

      const bubble = document.createElement('div');
      bubble.className = 'msg-bubble has-media';

      if (!msg.from_me && msg.sender) {
        bubble.appendChild(createSenderEl(msg.sender));
      }
      const isGroupFreqFwd = group.some(m => Boolean(m.is_frequently_forwarded));
      const isGroupFwd = isGroupFreqFwd || group.some(m => Boolean(m.is_forwarded));
      if (isGroupFwd) {
        bubble.appendChild(createForwardedTag(isGroupFreqFwd));
      }

      bubble.appendChild(renderMediaGrid(group));

      const captionMsg = group.find(m => m.text_body && m.text_body.trim());
      if (captionMsg) {
        const cap = document.createElement('div');
        cap.className = 'msg-caption';
        renderCollapsibleMessageText(cap, captionMsg.text_body, captionMsg.msg_id, captionMsg.mentions, isGroupChat);
        bubble.appendChild(cap);
      }

      const meta = document.createElement('div');
      meta.className = 'msg-meta';
      if (msg.from_me) {
        const badge = document.createElement('span');
        badge.className = 'direction-badge sent';
        badge.textContent = t('common.you');
        meta.appendChild(badge);
      }
      const isGroupEdited = unit.members.some(m => m.is_edited);
      if (isGroupEdited) {
        const editedSpan = document.createElement('span');
        editedSpan.className = 'msg-edited';
        editedSpan.textContent = t('msg.edited');
        const editedMember = unit.members.find(m => m.edited_ts || m.original_text_body);
        if (editedMember && editedMember.edited_ts) {
          editedSpan.title = t('msg.edited_on', { time: fmtTime(editedMember.edited_ts) });
        }
        editedSpan.addEventListener('click', e => {
          e.stopPropagation();
          showMsgDetails(
            null,
            editedSpan,
            null,
            null,
            editedMember ? { original_text: editedMember.original_text_body || null, edited_ts: editedMember.edited_ts || null, mentions: editedMember.mentions || null } : null
          );
        });
        meta.appendChild(editedSpan);
      }
      const isGroupPinned = unit.members.some(m => m.is_pinned) || Boolean(
        msg.is_pinned || (_chatPins && _chatPins.some(p => String(p.id) === String(msg.msg_id)))
      );
      if (isGroupPinned) {
        meta.appendChild(createMetaPinIcon());
      }
      const isGroupStarred = unit.members.some(m => m.is_starred) || Boolean(msg.is_starred);
      if (isGroupStarred) {
        meta.appendChild(createMetaStarIcon());
      }
      meta.appendChild(document.createTextNode(fmtTime(msg.timestamp_ms)));
      bubble.appendChild(meta);

      row.appendChild(bubble);
      return row;
    }

    const msg = unit.msg;
    if (currentChat && currentChat.type === 'contact' && msg.media_type === 'service') {
      const sysKey = msg.system_event && msg.system_event.key;
      const isDeletedService = !msg.text_body || !msg.text_body.trim() ||
        (sysKey
          ? (sysKey.includes('subject') || sysKey.includes('desc_') || sysKey.includes('deleted'))
          : (msg.text_body.includes('subject') || msg.text_body.includes('description') || msg.text_body.includes('deleted')));
      if (isDeletedService) {
        msg.media_type = 'deleted';
        msg.text_body = t(msg.from_me ? 'msg.deleted_you' : 'msg.deleted_other');
        msg.system_event = { key: msg.from_me ? 'msg.deleted_you' : 'msg.deleted_other', params: {} };
      }
    }
    if (msg.media_type === 'service') {
      const sysText = formatSystemEventText(msg);
      if (!sysText || !sysText.trim()) {
        return document.createDocumentFragment();
      }
      const row = document.createElement('div');
      row.className = 'msg-row service';
      row.dataset.msgId = String(msg.msg_id);
      row.dataset.ts = String(msg.timestamp_ms || 0);

      const bubble = document.createElement('div');
      bubble.className = 'msg-service-bubble';
      bubble.textContent = sysText;
      if (msg.timestamp_ms) {
        bubble.title = fmtTime(msg.timestamp_ms);
      }

      row.appendChild(bubble);
      return row;
    }

    const row = document.createElement('div');
    row.className = 'msg-row ' + (msg.from_me ? 'sent' : 'recv');
    row.dataset.msgId = String(msg.msg_id);
    row.dataset.ts = String(msg.timestamp_ms || 0);

    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';

    if (msg.sender && !msg.from_me && currentChat && currentChat.type === 'group') {
      bubble.appendChild(createSenderEl(msg.sender));
    }
    if ((msg.is_forwarded || msg.is_frequently_forwarded) && msg.media_type !== 'deleted') {
      bubble.appendChild(createForwardedTag(Boolean(msg.is_frequently_forwarded)));
    }

    if ((msg.quoted_text || msg.quoted_stanza_id || msg.quoted_msg_id) && msg.media_type !== 'deleted') {
      const quote = document.createElement('div');
      const qs = msg.quoted_sender;
      const qColorCls = (currentChat && currentChat.type === 'group') ? getSenderColorClass(qs) : '';
      quote.className = qColorCls ? ('msg-quote ' + qColorCls) : 'msg-quote';
      const qContent = document.createElement('div');
      qContent.className = 'msg-quote-content';
      const qSender = document.createElement('div');
      qSender.className = 'msg-quote-sender';
      qSender.textContent = qs ? localizeSender(qs) : (currentChat && currentChat.type === 'contact' ? currentChat.display_name : '');
      const qText = document.createElement('div');
      qText.className = 'msg-quote-text';
      qText.textContent = resolveMentionsPlainText(msg.quoted_text, msg.mentions, isGroupChat) || (msg.quoted_msg_id ? t('msg.quoted_fallback') : '');
      qContent.appendChild(qSender);
      qContent.appendChild(qText);
      quote.appendChild(qContent);

      if ((typeof STATIC_EXPORT === 'undefined' || !STATIC_EXPORT) && msg.quoted_has_thumb && (msg.quoted_msg_id || msg.msg_id)) {
        const qThumb = document.createElement('img');
        qThumb.className = 'msg-quote-thumb';
        qThumb.alt = '';
        qThumb.loading = 'lazy';
        qThumb.decoding = 'async';
        const primaryId = msg.quoted_msg_id || msg.msg_id;
        const fallbackId = (msg.quoted_msg_id && msg.msg_id && msg.quoted_msg_id !== msg.msg_id) ? msg.msg_id : null;
        const primaryUrl = API + '/thumbnail/' + encodeURIComponent(primaryId) + ((!msg.quoted_msg_id && msg.is_preserved) ? '?quoted=1' : '');
        const fallbackUrl = fallbackId ? (API + '/thumbnail/' + encodeURIComponent(fallbackId) + (msg.is_preserved ? '?quoted=1' : '')) : null;
        let triedFallback = false;
        qThumb.src = primaryUrl;
        qThumb.onerror = () => {
          if (fallbackUrl && !triedFallback) {
            triedFallback = true;
            qThumb.src = fallbackUrl;
          } else {
            qThumb.onerror = null;
            qThumb.remove();
          }
        };
        quote.appendChild(qThumb);
      }

      if (msg.quoted_msg_id || msg.quoted_ts) {
        quote.style.cursor = 'pointer';
        quote.title = t('msg.jump_to_original');
        quote.addEventListener('click', async (e) => {
          e.stopPropagation();
          if (msg.quoted_msg_id) {
            expandMessageRowById(msg.quoted_msg_id, rowForMsgId(msg.quoted_msg_id));
            await jumpToMessage({ msg_id: msg.quoted_msg_id, timestamp_ms: msg.quoted_ts }, 'default');
          } else {
            const targetNear = nearestMsgToTs(msg.quoted_ts);
            if (targetNear) {
              expandMessageRowById(targetNear.msg_id, rowForMsgId(targetNear.msg_id));
            }
            const row = await jumpToTimestamp(msg.quoted_ts, null, true, 'default');
            if (row && row.dataset.msgId) {
              expandMessageRowById(row.dataset.msgId, row);
            }
          }
        });
      }
      bubble.appendChild(quote);
    }

    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    if (msg.from_me) {
      const badge = document.createElement('span');
      badge.className = 'direction-badge sent';
      badge.textContent = t('common.you');
      meta.appendChild(badge);
    }
    const isCallEvent = msg.media_type === 'call' && !!msg.call;
    const showInfo = (typeof STATIC_EXPORT === 'undefined' || !STATIC_EXPORT) && (isCallEvent || msg.media_type !== 'deleted');
    if (showInfo) {
      const infoBtn = document.createElement('button');
      infoBtn.type = 'button';
      infoBtn.className = 'msg-info-btn';
      const detailsLabel = t(isCallEvent ? 'details.call_details' : 'details.msg_details');
      infoBtn.title = detailsLabel;
      infoBtn.setAttribute('aria-label', detailsLabel);
      infoBtn.textContent = 'ⓘ';
      infoBtn.addEventListener('click', e => {
        e.stopPropagation();
        if (isCallEvent) {
          showCallDetails(msg, infoBtn);
          return;
        }
        showMsgDetails(
          (msg.from_me && !msg.is_preserved) ? msg.msg_id : null,
          infoBtn,
          msg.archive_path || null,
          msg.is_preserved ? { reason: msg.preservation_reason, at: msg.preserved_at, platform: msg.source_platform || null } : null,
          msg.is_edited ? { original_text: msg.original_text_body || null, edited_ts: msg.edited_ts || null, mentions: msg.mentions || null } : null,
          msg.text_body ? { textBody: msg.text_body, mentions: msg.mentions || null } : null
        );
      });
      meta.appendChild(infoBtn);
    }
    if (msg.is_preserved && msg.preservation_reason !== 'imported_export') {
      const presSpan = document.createElement('span');
      presSpan.className = 'msg-preserved';
      presSpan.textContent = t('common.preserved');
      const reasonLabel = msg.preservation_reason === 'revoked_by_sender'
        ? t('details.reason_msg_deleted')
        : (msg.preservation_reason === 'chat_deleted'
          ? t('details.reason_chat_deleted')
          : t('details.reason_msg_deleted'));
      const presTs = typeof msg.preserved_at === 'number' ? msg.preserved_at * 1000 : Date.parse(msg.preserved_at);
      const presDate = !isNaN(presTs) ? fmtTime(presTs) : (msg.preserved_at || '');
      const backupPrefix = presDate ? `${t('details.preserved_from_backup')} (${presDate})` : t('details.preserved_from_backup');
      presSpan.title = `${backupPrefix} • ${reasonLabel}`;
      meta.appendChild(presSpan);
    }
    if (msg.is_edited && msg.media_type !== 'deleted') {
      const editedSpan = document.createElement('span');
      editedSpan.className = 'msg-edited';
      editedSpan.textContent = t('msg.edited');
      if (msg.edited_ts) {
        editedSpan.title = t('msg.edited_on', { time: fmtTime(msg.edited_ts) });
      }
      editedSpan.addEventListener('click', e => {
        e.stopPropagation();
        showMsgDetails(
          (msg.from_me && !msg.is_preserved) ? msg.msg_id : null,
          editedSpan,
          msg.archive_path || null,
          msg.is_preserved ? { reason: msg.preservation_reason, at: msg.preserved_at, platform: msg.source_platform || null } : null,
          { original_text: msg.original_text_body || null, edited_ts: msg.edited_ts || null, mentions: msg.mentions || null }
        );
      });
      meta.appendChild(editedSpan);
    }
    const isPinned = Boolean(
      msg.is_pinned || (_chatPins && _chatPins.some(p => String(p.id) === String(msg.msg_id)))
    );
    if (isPinned) {
      meta.appendChild(createMetaPinIcon());
    }
    if (msg.is_starred) {
      meta.appendChild(createMetaStarIcon());
    }
    meta.appendChild(document.createTextNode(fmtTime(msg.timestamp_ms)));
    if (msg.media_type === 'deleted') {
      bubble.classList.add('deleted');
      const delEl = document.createElement('div');
      delEl.className = 'msg-deleted-content';
      const icon = document.createElement('span');
      icon.className = 'deleted-icon';
      icon.textContent = '⃠';
      const txt = document.createElement('span');
      txt.className = 'deleted-text';
      txt.textContent = msg.system_event
        ? formatSystemEventText(msg)
        : (msg.text_body === 'This message was deleted by an admin'
          ? t('msg.deleted_admin')
          : t(msg.from_me ? 'msg.deleted_you' : 'msg.deleted_other'));
      delEl.appendChild(icon);
      delEl.appendChild(document.createTextNode(' '));
      delEl.appendChild(txt);
      bubble.appendChild(delEl);
    } else if (msg.is_view_once && !msg.archive_path) {
      bubble.classList.add('view-once-opened');
      const voEl = document.createElement('div');
      voEl.className = 'msg-view-once-pill';
      const voIcon = document.createElement('span');
      voIcon.className = 'vo-icon';
      voIcon.textContent = '①';
      const voLabel = document.createElement('span');
      voLabel.className = 'vo-label';
      const typeLabel = msg.media_type === 'video' ? t('media.video') : (msg.media_type === 'audio' ? t('media.voice_message') : t('media.photo'));
      const voStateKey = msg.view_once_state === 1 ? 'msg.unopened' : 'msg.opened';
      voLabel.textContent = typeLabel + ' · ' + t(voStateKey);
      voEl.appendChild(voIcon);
      voEl.appendChild(voLabel);
      bubble.appendChild(voEl);
    } else if (isCallEvent) {
      bubble.classList.add('call-event');
      bubble.setAttribute('role', 'article');
      const callMeta = msg.call;
      const callKindLabel = callMeta.is_group
        ? t(callMeta.video ? 'calls.group_video_call' : 'calls.group_voice_call')
        : t(callMeta.video ? 'calls.video_call' : 'calls.voice_call');
      const outcomeLabel = _formatCallOutcomeText(
        callMeta.call_type || (msg.from_me ? 'outgoing' : 'incoming'),
        callMeta.outcome || 'unanswered',
        callMeta.duration_sec || 0
      );
      bubble.setAttribute('aria-label', `${callKindLabel}, ${outcomeLabel}, ${fmtTime(msg.timestamp_ms)}`);
      bubble.appendChild(renderCallCard(msg));
    } else if (msg.media_type === 'poll') {
      bubble.appendChild(renderPoll(msg));
    } else if (msg.media_type === 'location' || msg.media_type === 'live_location') {
      bubble.classList.add('has-media');
      bubble.appendChild(renderLocation(msg));
    } else if (msg.media_type === 'text' || !msg.archive_path) {
      if (!msg.archive_path && msg.media_type !== 'text' && msg.media_type !== 'link') {
        bubble.classList.add('has-media');
        if (msg.media_type === 'audio' && isVoiceNote(msg) && (msg.waveform || msg.audio_waveform)) {
          bubble.appendChild(renderVoiceNoteBubble(msg));
        } else {
          bubble.appendChild(renderMissingMedia(msg));
        }
        if (msg.text_body && msg.media_type !== 'vcard') {
          const cap = document.createElement('div');
          cap.className = 'msg-caption';
          renderCollapsibleMessageText(cap, msg.text_body, msg.msg_id, msg.mentions, isGroupChat);
          bubble.appendChild(cap);
        }
      } else {
        const txt = document.createElement('div');
        txt.className = 'msg-text';
        renderCollapsibleMessageText(txt, msg.text_body, msg.msg_id, msg.mentions, isGroupChat);
        bubble.appendChild(txt);
        if (msg.link_title || msg.link_url || msg.link_desc) {
          bubble.classList.add('has-link-preview');
          bubble.appendChild(renderLinkPreview(msg));
        }
      }
    } else {
      bubble.classList.add('has-media');
      const mediaEl = renderMedia(msg);
      bubble.appendChild(mediaEl);
      if (msg.text_body && msg.media_type !== 'vcard') {
        const cap = document.createElement('div');
        cap.className = 'msg-caption';
        renderCollapsibleMessageText(cap, msg.text_body, msg.msg_id, msg.mentions, isGroupChat);
        bubble.appendChild(cap);
      }
    }

    bubble.appendChild(meta);

    if (msg.reactions && msg.media_type !== 'deleted') {
      const emojis = msg.reactions.split(',').filter(Boolean);
      if (emojis.length) {
        row.classList.add('has-reactions');
        const rxEl = document.createElement('div');
        rxEl.className = 'msg-reactions';
        const distinct = Array.from(new Set(emojis));
        const emojiSpan = document.createElement('span');
        emojiSpan.className = 'rx-emojis';
        emojiSpan.textContent = distinct.slice(0, 3).join(' ');
        rxEl.appendChild(emojiSpan);

        if (emojis.length > 1) {
          const countSpan = document.createElement('span');
          countSpan.className = 'rx-count';
          countSpan.textContent = String(emojis.length);
          rxEl.appendChild(countSpan);
        }

        if (msg.msg_id !== undefined) {
          rxEl.addEventListener('click', e => {
            e.stopPropagation();
            showReactionDetails(msg.msg_id, rxEl);
          });
        }
        bubble.appendChild(rxEl);
      }
    }

    row.appendChild(bubble);
    return row;
  }

  function extractDomain(url) {
    if (!url) return '';
    try {
      const u = new URL(url);
      return u.hostname.replace(/^www\./, '').toUpperCase();
    } catch {
      return '';
    }
  }

  function renderLinkPreview(msg) {
    const card = document.createElement('div');
    const isBanner = Number(msg.link_preview_type) === 1;
    card.className = 'msg-link-preview' + (isBanner ? ' banner' : ' compact');

    const anchor = document.createElement('a');
    anchor.className = 'link-preview-anchor';
    const safeUrl = sanitizeHttpUrl(msg.link_url);
    anchor.href = safeUrl || '#';
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
    if (!safeUrl) {
      anchor.addEventListener('click', e => e.preventDefault());
    }
    const domain = extractDomain(safeUrl);
    const ariaTitle = msg.link_title || domain || t('media.link');
    anchor.setAttribute('aria-label', t('msg.link_preview_aria', { title: ariaTitle }));

    if (msg.has_thumbnail && msg.msg_id) {
      const mediaBox = document.createElement('div');
      mediaBox.className = 'link-preview-media';
      const img = document.createElement('img');
      img.className = 'link-preview-thumb';
      img.src = API + '/thumbnail/' + encodeURIComponent(msg.msg_id);
      img.alt = '';
      img.loading = 'lazy';
      img.onerror = () => {
        mediaBox.style.display = 'none';
      };
      mediaBox.appendChild(img);
      anchor.appendChild(mediaBox);
    }

    const body = document.createElement('div');
    body.className = 'link-preview-body';

    if (domain) {
      const domEl = document.createElement('div');
      domEl.className = 'link-preview-domain';
      domEl.textContent = domain;
      body.appendChild(domEl);
    }

    if (msg.link_title) {
      const titleEl = document.createElement('div');
      titleEl.className = 'link-preview-title';
      titleEl.textContent = msg.link_title;
      body.appendChild(titleEl);
    }

    if (msg.link_desc) {
      const descEl = document.createElement('div');
      descEl.className = 'link-preview-desc';
      descEl.textContent = msg.link_desc;
      body.appendChild(descEl);
    }

    anchor.appendChild(body);
    card.appendChild(anchor);
    return card;
  }

  function renderMissingMedia(msg) {
    const videoNote = msg.media_type === 'video' && isVideoNote(msg);
    const card = document.createElement('div');
    card.className = videoNote ? 'media-missing-card is-video-note' : 'media-missing-card';

    let ratio = msg.aspect_ratio || 0;
    if (!ratio && msg.media_width > 0 && msg.media_height > 0) {
      ratio = msg.media_width / msg.media_height;
    }
    if (videoNote) {
      card.style.aspectRatio = '1 / 1';
    } else if (ratio > 0) {
      card.style.aspectRatio = ratio.toFixed(3);
    } else if (msg.media_type === 'video' || msg.media_type === 'gif') {
      card.style.aspectRatio = '16 / 9';
    } else if (msg.media_type === 'image') {
      card.style.aspectRatio = '4 / 3';
    }

    if (msg.has_thumbnail && (typeof STATIC_EXPORT === 'undefined' || !STATIC_EXPORT)) {
      const img = document.createElement('img');
      img.className = 'media-blurred-bg';
      img.src = API + '/thumbnail/' + encodeURIComponent(msg.msg_id);
      img.loading = 'lazy';
      img.alt = '';
      img.onerror = () => {
        img.style.display = 'none';
      };
      card.appendChild(img);
    }

    const overlay = document.createElement('div');
    overlay.className = 'media-missing-overlay';

    const isVn = msg.media_type === 'audio' && isVoiceNote(msg);
    const badge = document.createElement('div');
    badge.className = 'media-missing-badge';
    const icon = videoNote ? '🎥' :
                 isVn ? '🎤' :
                 msg.media_type === 'video' ? '🎥' :
                 msg.media_type === 'audio' ? '🎵' :
                 msg.media_type === 'sticker' ? '🩹' :
                 msg.media_type === 'gif' ? '🎞️' :
                 msg.media_type === 'vcard' ? '📇' :
                 msg.media_type === 'omitted' ? '📎' :
                 msg.media_type === 'document' ? '📄' : '🖼️';
    badge.textContent = icon;
    overlay.appendChild(badge);

    const info = document.createElement('div');
    info.className = 'media-missing-info';

    const label = document.createElement('div');
    label.className = 'media-missing-label';
    label.textContent = videoNote ? t('msg.video_msg') :
                        isVn ? t('msg.voice_msg') :
                        msg.media_type === 'video' ? t('media.video') :
                        msg.media_type === 'gif' ? t('media.gif') :
                        msg.media_type === 'audio' ? t('media.audio') :
                        msg.media_type === 'document' ? t('media.document') :
                        msg.media_type === 'omitted' ? t('media.omitted') :
                        msg.media_type === 'sticker' ? t('media.sticker') : t('media.photo');
    info.appendChild(label);

    const sizeStr = _formatBytes(msg.media_size);
    const durStr = (msg.media_duration && msg.media_duration > 0) ? _formatTimer(msg.media_duration) : '';

    const metaParts = [];
    if (sizeStr) metaParts.push(sizeStr);
    if (durStr) metaParts.push(durStr);
    if (metaParts.length > 0) {
      const meta = document.createElement('div');
      meta.className = 'media-missing-meta';
      meta.textContent = metaParts.join(' · ');
      info.appendChild(meta);
    }

    overlay.appendChild(info);
    card.appendChild(overlay);
    return card;
  }

  function _extractMsgAspectRatio(msg) {
    let ratio = Number(msg.aspect_ratio) || 0;
    if (!ratio && msg.media_width > 0 && msg.media_height > 0) {
      ratio = msg.media_width / msg.media_height;
    }
    return ratio;
  }

  function _applyMediaOrientationBox(wrap, rawRatio) {
    wrap.classList.remove('is-portrait', 'is-landscape');
    if (rawRatio > 0 && rawRatio < 1) {
      wrap.classList.add('is-portrait');
      const clamped = Math.max(0.75, Math.min(rawRatio, 0.999));
      wrap.style.aspectRatio = clamped.toFixed(3);
    } else if (rawRatio >= 1) {
      wrap.classList.add('is-landscape');
      const clamped = Math.max(1.0, Math.min(rawRatio, 1.778));
      wrap.style.aspectRatio = clamped.toFixed(3);
    } else {
      wrap.classList.add('is-landscape');
      wrap.style.aspectRatio = '1.333';
    }
  }

  function createForwardedTag(isFrequentlyForwarded) {
    const tag = document.createElement('div');
    tag.className = 'msg-forwarded' + (isFrequentlyForwarded ? ' is-frequent' : '');
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.1');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    if (isFrequentlyForwarded) {
      svg.setAttribute('width', '15');
      svg.setAttribute('height', '13');
      svg.setAttribute('viewBox', '0 0 28 24');
      svg.innerHTML = '<polyline points="13 14 18 9 13 4"/><polyline points="20 14 25 9 20 4"/><path d="M4 20v-7a4 4 0 0 1 4-4h10"/>';
    } else {
      svg.setAttribute('width', '13');
      svg.setAttribute('height', '13');
      svg.setAttribute('viewBox', '0 0 24 24');
      svg.innerHTML = '<polyline points="15 14 20 9 15 4"/><path d="M4 20v-7a4 4 0 0 1 4-4h12"/>';
    }
    const label = document.createElement('span');
    label.textContent = t(isFrequentlyForwarded ? 'msg.frequently_forwarded' : 'msg.forwarded');
    tag.appendChild(svg);
    tag.appendChild(label);
    return tag;
  }

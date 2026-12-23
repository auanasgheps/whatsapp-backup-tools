// ---- chat info panel -------------------------------------------------------

  function _formatBytes(bytes) {
    if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + ' GB';
    if (bytes >= 1048576)    return (bytes / 1048576).toFixed(1) + ' MB';
    if (bytes >= 1024)       return (bytes / 1024).toFixed(1) + ' KB';
    return bytes + ' B';
  }

  function _infoRow(label, valueNode) {
    const row = document.createElement('div');
    row.className = 'chat-info-row';
    const lbl = document.createElement('span');
    lbl.className = 'chat-info-label';
    lbl.textContent = label;
    row.appendChild(lbl);
    const val = document.createElement('span');
    val.className = 'chat-info-value';
    if (typeof valueNode === 'string') {
      val.textContent = valueNode;
    } else {
      val.appendChild(valueNode);
    }
    row.appendChild(val);
    return { row, val };
  }

  function _makeCopyBtn(textToCopy, ariaLabel) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chat-info-copy-btn';
    btn.title = ariaLabel;
    btn.setAttribute('aria-label', ariaLabel);
    btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
    btn.addEventListener('click', e => {
      e.stopPropagation();
      copyToClipboard(textToCopy, btn, null);
    });
    return btn;
  }

  function _makeCopyableValue(displayText, copyText, ariaLabel, extraClass) {
    const wrap = document.createElement('span');
    wrap.className = 'chat-info-copy-wrap';
    const txt = document.createElement('span');
    if (extraClass) txt.className = extraClass;
    txt.textContent = displayText;
    wrap.appendChild(txt);
    if (copyText) wrap.appendChild(_makeCopyBtn(copyText, ariaLabel));
    return wrap;
  }

  function _spinner() {
    const s = document.createElement('span');
    s.className = 'chat-info-spinner';
    s.setAttribute('role', 'status');
    s.setAttribute('aria-label', t('common.loading'));
    return s;
  }

  let _chatInfoGen = 0;
  let _chatInfoAbortController = null;

  function closeChatInfo() {
    _chatInfoGen++;
    if (_chatInfoAbortController) {
      _chatInfoAbortController.abort();
      _chatInfoAbortController = null;
    }
    const panel = document.getElementById('chat-info-panel');
    if (panel) {
      panel.classList.remove('open');
      panel.style.display = 'none';
    }
    const desc = document.getElementById('chat-info-desc');
    if (desc) {
      desc.textContent = '';
      desc.style.display = 'none';
    }
  }

  async function openChatInfo() {
    if (!currentChat) return;
    closeChatMenu();
    closeMediaGallery();
    closeChatStarred();
    if (typeof closeChatTranscriptionDrawer === 'function') closeChatTranscriptionDrawer();
    if (typeof closeChatExportDrawer === 'function') closeChatExportDrawer();
    const panel = document.getElementById('chat-info-panel');
    const heading = document.getElementById('chat-info-header-heading');
    const avatar = document.getElementById('chat-info-avatar');
    const title = document.getElementById('chat-info-title');
    const phone = document.getElementById('chat-info-phone');
    const desc  = document.getElementById('chat-info-desc');
    const details = document.getElementById('chat-info-details');
    const closeBtn = document.getElementById('chat-info-close');
    if (!panel || !details) return;

    if (heading) {
      heading.textContent = t(currentChat.type === 'group' ? 'chat_info.title_group' : 'chat_info.title_contact');
    }
    if (avatar) {
      const avatarKey = currentChat.phone_number || currentChat.id || currentChat.display_name;
      avatar.style.backgroundColor = getAvatarColor(avatarKey);
      avatar.textContent = getInitials(currentChat.display_name);
      const isAnn = currentChat.type === 'group' && Number(currentChat.group_type) === 2;
      applyAvatarMedia(avatar, {
        chatType: currentChat.type,
        chatId: currentChat.id,
        phone: currentChat.phone_number,
        avatarV: currentChat.avatar_v,
        hasAvatar: Boolean(currentChat.has_avatar) && !isAnn,
      });
    }
    if (title) {
      title.textContent = currentChat.display_name || '';
    }
    if (phone) {
      if (currentChat.type === 'contact') {
        const fmtPhone = formatPhoneNumber(currentChat.phone_number || currentChat.id);
        phone.textContent = fmtPhone ? fmtPhone : '';
      } else {
        phone.textContent = t('chat.group_conversation');
      }
    }
    if (desc) {
      desc.textContent = '';
      desc.style.display = 'none';
    }
    details.innerHTML = '';

    // Show loading skeleton
    const loadingRow = document.createElement('div');
    loadingRow.className = 'chat-info-loading';
    loadingRow.appendChild(_spinner());
    details.appendChild(loadingRow);

    panel.style.display = 'flex';
    panel.classList.add('open');
    if (closeBtn) closeBtn.focus();

    const params = new URLSearchParams({ chat_id: currentChat.id, chat_type: currentChat.type });
    const chatAtOpen = currentChat;
    if (_chatInfoAbortController) {
      _chatInfoAbortController.abort();
    }
    const controller = new AbortController();
    _chatInfoAbortController = controller;
    const gen = ++_chatInfoGen;

    // Kick off requests in parallel
    const sizePromise = fetch(API + '/chat-info/media-size?' + params, { signal: controller.signal })
      .then(r => r.ok ? r.json() : { bytes: 0 })
      .catch(err => (err && err.name === 'AbortError' ? null : { bytes: 0 }));
    const commonGroupsPromise = currentChat.type === 'contact'
      ? fetch(API + '/chat-info/common-groups?' + new URLSearchParams({ chat_id: currentChat.id }), { signal: controller.signal })
          .then(r => r.ok ? r.json() : { groups: [] })
          .catch(err => (err && err.name === 'AbortError' ? null : { groups: [] }))
      : Promise.resolve({ groups: [] });

    let info;
    try {
      const infoResp = await fetch(API + '/chat-info?' + params, { signal: controller.signal });
      if (!infoResp.ok) {
        throw new Error(`HTTP ${infoResp.status}`);
      }
      info = await infoResp.json();
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (gen === _chatInfoGen && currentChat === chatAtOpen && panel.classList.contains('open')) {
        details.innerHTML = `<div class="chat-info-row" style="color:var(--text-muted)">${esc(t('chat_info.load_failed'))}</div>`;
      }
      return;
    }

    // Panel may have been closed or chat switched while awaiting
    if (gen !== _chatInfoGen || currentChat !== chatAtOpen || !panel.classList.contains('open')) return;

    details.innerHTML = '';

    if (avatar) {
      const isAnnLoaded = currentChat.type === 'group' && Number(currentChat.group_type) === 2;
      applyAvatarMedia(avatar, {
        chatType: currentChat.type,
        chatId: currentChat.id,
        phone: info.number || currentChat.phone_number,
        avatarV: info.avatar_v || currentChat.avatar_v,
        hasAvatar: Boolean(info.has_avatar) && !isAnnLoaded,
      });
    }

    if (currentChat.type === 'group' && info.members && info.members.length) {
      const partLabel = tp('chat.participants', info.members.length);
      if (phone) {
        phone.textContent = partLabel;
      }
      const subEl = document.getElementById('chat-subtitle');
      if (subEl && !currentChat.community_name) {
        let subHtml = esc(partLabel);
        if (currentChat.is_preserved_only) {
          subHtml += ` <span class="chat-preserved-tag" title="${esc(t('sidebar.preserved_badge_title'))}">${esc(t('common.preserved'))}</span>`;
        }
        subEl.innerHTML = subHtml;
      }
    }

    if (currentChat.type === 'group' && info.description && desc) {
      desc.textContent = info.description;
      desc.style.display = 'block';
    }

    const activeLang = (typeof getActiveLang === 'function') ? getActiveLang() : undefined;
    const fmtTs = ts => ts ? new Date(ts).toLocaleDateString(activeLang, { year: 'numeric', month: 'short', day: 'numeric' }) : '—';
    const fmtNum = n => (n === null || n === undefined || n < 0) ? '—' : n.toLocaleString(activeLang);

    // About / Bio card (iOS ContactsV2.sqlite when available)
    if (currentChat.type === 'contact' && info.about) {
      const aboutCard = document.createElement('div');
      aboutCard.className = 'chat-info-card';
      const aboutTitle = document.createElement('div');
      aboutTitle.className = 'chat-info-card-title';
      aboutTitle.textContent = t('chat_info.about');
      aboutCard.appendChild(aboutTitle);

      const aboutText = document.createElement('div');
      aboutText.className = 'chat-info-about-text';
      aboutText.textContent = info.about;
      aboutCard.appendChild(aboutText);

      if (info.about_ts) {
        const aboutTs = document.createElement('div');
        aboutTs.className = 'chat-info-about-ts';
        aboutTs.textContent = fmtTs(info.about_ts);
        aboutCard.appendChild(aboutTs);
      }
      details.appendChild(aboutCard);
    }

    const overviewCard = document.createElement('div');
    overviewCard.className = 'chat-info-card';

    if (currentChat.type === 'contact' && info.number) {
      const phoneStr = '+' + info.number;
      overviewCard.appendChild(
        _infoRow(t('chat_info.phone'), _makeCopyableValue(phoneStr, phoneStr, t('common.copy_phone'), 'chat-info-mono')).row
      );
    }

    if (currentChat.type === 'group' && info.created_ts) {
      overviewCard.appendChild(_infoRow(t('chat_info.group_created'), fmtTs(info.created_ts)).row);
      if (info.creator_number || info.creator_name) {
        const match = info.creator_number ? (info.members || []).find(m => m.number && m.number === info.creator_number) : null;
        const creatorName = (match && match.name) ? match.name : (info.creator_name || (info.creator_number ? '+' + info.creator_number : ''));
        if (creatorName) {
          overviewCard.appendChild(_infoRow(t('chat_info.created_by'), creatorName).row);
        }
      }
    }

    overviewCard.appendChild(_infoRow(t('chat_info.conversation_since'), fmtTs(info.first_ts)).row);

    if (info.first_ts && info.last_ts && info.last_ts !== info.first_ts) {
      const days = Math.round((info.last_ts - info.first_ts) / 86400000);
      const years = Math.floor(days / 365);
      const months = Math.floor((days % 365) / 30);
      let span = '';
      if (years > 0) span += tp('time.years', years);
      if (months > 0) span += (span ? ', ' : '') + tp('time.months', months);
      if (!span) span = tp('time.days', days);
      overviewCard.appendChild(_infoRow(t('calls.duration'), span).row);
    }

    if (currentChat.type === 'contact') {
      const sentReceived = document.createElement('span');
      sentReceived.textContent = t('chat_info.sent_received', { sent: fmtNum(info.sent), received: fmtNum(info.received) });
      overviewCard.appendChild(_infoRow(t('search.messages_section'), sentReceived).row);
    } else {
      overviewCard.appendChild(_infoRow(t('search.messages_section'), fmtNum(info.total)).row);
    }

    if (info.calls_count) {
      overviewCard.appendChild(_infoRow(t('nav.calls'), fmtNum(info.calls_count)).row);
    }

    const ephemDur = Number(info.ephemeral_duration) || 0;
    const ephemVal = document.createElement('span');
    ephemVal.textContent = _formatEphemeralDuration(ephemDur);
    if (ephemDur > 0 && info.has_preservation) {
      ephemVal.title = t('sidebar.disappearing_preserved_note');
    }
    overviewCard.appendChild(_infoRow(t('chat_info.disappearing_messages'), ephemVal).row);

    if (currentChat.type === 'contact' && info.pushname) {
      overviewCard.appendChild(
        _infoRow(t('chat_info.pushname'), '~' + info.pushname).row
      );
    }

    if (currentChat.type === 'contact' && info.is_business) {
      overviewCard.appendChild(
        _infoRow(t('chat_info.business_account'), info.business_name || t('chat.business_badge')).row
      );
      if (info.business_cat) {
        overviewCard.appendChild(_infoRow(t('chat_info.business_category'), info.business_cat).row);
      }
      if (info.business_desc) {
        overviewCard.appendChild(_infoRow(t('chat_info.business_description'), info.business_desc).row);
      }
    }

    // Media size row (placed before gallery link button)
    const sizeRowObj = _infoRow(t('chat_info.media_size'), t('chat_info.calculating'));
    overviewCard.appendChild(sizeRowObj.row);
    sizePromise.then(sizeData => {
      if (!sizeData || gen !== _chatInfoGen || currentChat !== chatAtOpen || !panel.classList.contains('open')) return;
      sizeRowObj.val.textContent = _formatBytes(sizeData.bytes || 0);
    });

    // Gallery link row (last button/row of the overview section)
    const galleryLink = document.createElement('button');
    galleryLink.className = 'chat-info-link';
    galleryLink.textContent = t('chat_info.open_gallery');
    galleryLink.addEventListener('click', () => { closeChatInfo(); openMediaGallery(); });
    overviewCard.appendChild(_infoRow(t('gallery.title'), galleryLink).row);

    details.appendChild(overviewCard);

    // Parent Community & Sibling Groups (Community chats only)
    if (currentChat.type === 'group' && info.community) {
      const comm = info.community;
      const commCard = document.createElement('div');
      commCard.className = 'chat-info-card';
      const commTitle = document.createElement('div');
      commTitle.className = 'chat-info-card-title';
      commTitle.textContent = t('communities.parent_label');
      commCard.appendChild(commTitle);

      const commNameBtn = document.createElement('button');
      commNameBtn.type = 'button';
      commNameBtn.className = 'chat-info-community-header';
      commNameBtn.innerHTML = `<span class="chat-info-community-name">${esc(comm.name || '')}</span><span class="chat-info-community-jump">›</span>`;
      commNameBtn.addEventListener('click', () => {
        closeChatInfo();
        if (typeof jumpToCommunityInSidebar === 'function') {
          jumpToCommunityInSidebar(comm.id);
        }
      });
      commCard.appendChild(commNameBtn);

      if (comm.description) {
        const commDesc = document.createElement('div');
        commDesc.className = 'chat-info-community-desc';
        commDesc.textContent = comm.description;
        commCard.appendChild(commDesc);
      }

      const siblings = Array.isArray(comm.siblings) ? comm.siblings : [];
      if (siblings.length > 0) {
        const renderSiblingRow = sib => {
          const isCurrent = String(sib.id) === String(currentChat.id);
          const isAnn = Number(sib.group_type) === 2;
          const isUnjoined = sib.is_joined === false;
          const item = document.createElement('button');
          item.type = 'button';
          item.className = 'chat-info-common-group'
            + (isCurrent ? ' is-current' : '')
            + (isUnjoined ? ' is-unjoined' : '');
          if (isUnjoined) {
            item.disabled = true;
          }

          const av = document.createElement('span');
          av.className = 'chat-info-common-avatar'
            + (isAnn ? ' is-announcement' : '')
            + (isUnjoined ? ' is-unjoined' : '');
          if (isAnn) {
            av.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11l18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/></svg>';
          } else {
            if (!isUnjoined) {
              av.style.backgroundColor = getAvatarColor(sib.id || sib.name);
            }
            av.textContent = getInitials(sib.name);
            applyAvatarMedia(av, {
              chatType: 'group',
              chatId: sib.id,
              avatarV: sib.avatar_v,
              hasAvatar: Boolean(sib.has_avatar),
            });
          }

          const metaWrap = document.createElement('span');
          metaWrap.className = 'chat-info-common-meta';
          const nameEl = document.createElement('span');
          nameEl.className = 'chat-info-common-name';
          nameEl.textContent = sib.name || '';
          metaWrap.appendChild(nameEl);

          const subParts = [];
          if (sib.member_count && Number(sib.member_count) > 0) {
            subParts.push(t('communities.members_count', { count: Number(sib.member_count).toLocaleString() }));
          } else if (isUnjoined) {
            subParts.push(t('communities.not_joined'));
          }
          if (isAnn) subParts.push(t('communities.announcements'));
          if (isCurrent) subParts.push(t('communities.current_group'));
          if (subParts.length > 0) {
            const subEl = document.createElement('span');
            subEl.className = 'chat-info-common-sub';
            subEl.textContent = subParts.join(' · ');
            metaWrap.appendChild(subEl);
          }

          item.appendChild(av);
          item.appendChild(metaWrap);

          if (!isUnjoined && !isCurrent) {
            const chev = document.createElement('span');
            chev.className = 'chat-info-common-chevron';
            chev.setAttribute('aria-hidden', 'true');
            chev.innerHTML = '&#8250;';
            item.appendChild(chev);
            item.addEventListener('click', () => {
              const target = allChats.find(c => String(c.id) === String(sib.id) && c.type === 'group');
              if (target) {
                closeChatInfo();
                openChatInSidebar(target);
              }
            });
          }
          return item;
        };

        const sibList = document.createElement('div');
        sibList.className = 'chat-info-common-groups';

        const annSibs = siblings.filter(s => Number(s.group_type) === 2 && s.is_joined !== false);
        const joinedSibs = siblings.filter(s => Number(s.group_type) !== 2 && s.is_joined !== false);
        const otherSibs = siblings.filter(s => s.is_joined === false);

        annSibs.forEach(s => sibList.appendChild(renderSiblingRow(s)));

        if (joinedSibs.length > 0) {
          const jHead = document.createElement('div');
          jHead.className = 'chat-info-community-subhead';
          jHead.textContent = t('communities.section_joined');
          sibList.appendChild(jHead);
          joinedSibs.forEach(s => sibList.appendChild(renderSiblingRow(s)));
        }

        if (otherSibs.length > 0) {
          const oHead = document.createElement('div');
          oHead.className = 'chat-info-community-subhead';
          oHead.textContent = t('communities.section_other');
          sibList.appendChild(oHead);
          otherSibs.forEach(s => sibList.appendChild(renderSiblingRow(s)));
        }

        commCard.appendChild(sibList);
      }
      details.appendChild(commCard);
    }

    // Groups in common (1:1 contacts only)
    if (currentChat.type === 'contact') {
      const commonCard = document.createElement('div');
      commonCard.className = 'chat-info-card';
      const commonTitle = document.createElement('div');
      commonTitle.className = 'chat-info-card-title';
      commonTitle.textContent = t('chat_info.groups_in_common');
      commonCard.appendChild(commonTitle);

      const commonBody = document.createElement('div');
      commonBody.className = 'chat-info-common-groups';
      const loadingSpan = document.createElement('div');
      loadingSpan.className = 'chat-info-common-empty';
      loadingSpan.textContent = t('common.loading');
      commonBody.appendChild(loadingSpan);
      commonCard.appendChild(commonBody);
      details.appendChild(commonCard);

      commonGroupsPromise.then(data => {
        if (!data || gen !== _chatInfoGen || currentChat !== chatAtOpen || !panel.classList.contains('open')) return;
        const groups = Array.isArray(data && data.groups) ? data.groups : [];
        commonTitle.textContent = t('chat_info.groups_in_common_count', { count: groups.length });
        commonBody.innerHTML = '';

        if (groups.length === 0) {
          const empty = document.createElement('div');
          empty.className = 'chat-info-common-empty';
          empty.textContent = t('chat_info.no_groups_in_common');
          commonBody.appendChild(empty);
          return;
        }

        const SHOW_GROUPS = 5;
        const renderCommonGroup = g => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'chat-info-common-group';

          const av = document.createElement('span');
          av.className = 'chat-info-common-avatar';
          av.style.backgroundColor = getAvatarColor(g.id || g.display_name);
          av.textContent = getInitials(g.display_name);
          applyAvatarMedia(av, {
            chatType: 'group',
            chatId: g.id,
            avatarV: g.avatar_v,
            hasAvatar: Boolean(g.has_avatar),
          });

          const metaWrap = document.createElement('span');
          metaWrap.className = 'chat-info-common-meta';
          const nameEl = document.createElement('span');
          nameEl.className = 'chat-info-common-name';
          nameEl.textContent = g.display_name || '';
          metaWrap.appendChild(nameEl);
          if (g.member_count > 0) {
            const subEl = document.createElement('span');
            subEl.className = 'chat-info-common-sub';
            subEl.textContent = tp('chat.participants', g.member_count);
            metaWrap.appendChild(subEl);
          }

          const chev = document.createElement('span');
          chev.className = 'chat-info-common-chevron';
          chev.setAttribute('aria-hidden', 'true');
          chev.innerHTML = '&#8250;';

          btn.appendChild(av);
          btn.appendChild(metaWrap);
          btn.appendChild(chev);
          btn.addEventListener('click', () => {
            const targetId = String(g.id);
            const match = (allChats || []).find(c => String(c.id) === targetId && c.type === 'group')
              || { id: targetId, type: 'group', display_name: g.display_name || '' };
            closeChatInfo();
            openChatInSidebar(match);
          });
          return btn;
        };

        groups.slice(0, SHOW_GROUPS).forEach(g => commonBody.appendChild(renderCommonGroup(g)));
        if (groups.length > SHOW_GROUPS) {
          const moreBtn = document.createElement('button');
          moreBtn.type = 'button';
          moreBtn.className = 'chat-info-link';
          moreBtn.style.marginTop = '6px';
          moreBtn.textContent = t('chat_info.more_members', { count: groups.length - SHOW_GROUPS });
          moreBtn.addEventListener('click', () => {
            groups.slice(SHOW_GROUPS).forEach(g => commonBody.insertBefore(renderCommonGroup(g), moreBtn));
            moreBtn.remove();
          });
          commonBody.appendChild(moreBtn);
        }
      });
    }

    // Group members (Card 2: before Top Senders, with grey card background)
    if (currentChat.type === 'group' && info.members && info.members.length > 0) {
      const SHOW = 10;
      const membersCard = document.createElement('div');
      membersCard.className = 'chat-info-card';

      const membersHeaderRow = document.createElement('div');
      membersHeaderRow.className = 'chat-info-card-title-row';
      const membersTitle = document.createElement('div');
      membersTitle.className = 'chat-info-card-title';
      membersTitle.textContent = t('chat_info.members_header', { count: info.members.length });
      membersHeaderRow.appendChild(membersTitle);

      const searchToggleBtn = document.createElement('button');
      searchToggleBtn.type = 'button';
      searchToggleBtn.className = 'chat-info-member-search-btn';
      searchToggleBtn.title = t('chat_info.search_members_placeholder');
      searchToggleBtn.setAttribute('aria-label', t('chat_info.search_members_placeholder'));
      searchToggleBtn.setAttribute('aria-expanded', 'false');
      searchToggleBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>';
      membersHeaderRow.appendChild(searchToggleBtn);
      membersCard.appendChild(membersHeaderRow);

      const searchWrap = document.createElement('div');
      searchWrap.className = 'chat-info-member-search-wrap';
      searchWrap.style.display = 'none';
      const searchInput = document.createElement('input');
      searchInput.type = 'search';
      searchInput.className = 'chat-info-member-search-input';
      searchInput.placeholder = t('chat_info.search_members_placeholder');
      searchInput.autocomplete = 'off';
      searchWrap.appendChild(searchInput);
      membersCard.appendChild(searchWrap);

      const membersWrap = document.createElement('div');
      membersWrap.className = 'chat-info-members';
      const renderMember = m => {
        const el = document.createElement('div');
        el.className = 'chat-info-member chat-info-member-row';

        const left = document.createElement('span');
        left.className = 'chat-info-member-name';
        const displayName = m.name || (m.number ? '+' + m.number : '?');
        const numSuffix = m.number && ('+' + m.number) !== displayName ? ' (+' + m.number + ')' : '';
        left.textContent = displayName + numSuffix;
        el.appendChild(left);

        const right = document.createElement('span');
        right.className = 'chat-info-member-actions';
        if (m.number) {
          const copyMemberBtn = _makeCopyBtn('+' + m.number, t('common.copy_phone'));
          copyMemberBtn.classList.add('chat-info-member-copy');
          right.appendChild(copyMemberBtn);
        }
        if (m.is_creator && m.is_admin) {
          const pill = document.createElement('span');
          pill.className = 'chat-info-role-pill is-creator';
          pill.textContent = t('chat_info.role_creator_admin');
          right.appendChild(pill);
        } else if (m.is_creator) {
          const pill = document.createElement('span');
          pill.className = 'chat-info-role-pill is-creator';
          pill.textContent = t('chat_info.role_creator');
          right.appendChild(pill);
        } else if (m.is_admin) {
          const pill = document.createElement('span');
          pill.className = 'chat-info-role-pill is-admin';
          pill.textContent = t('chat_info.role_admin');
          right.appendChild(pill);
        }
        if (right.childNodes.length > 0) {
          el.appendChild(right);
        }
        return el;
      };

      let isMembersExpanded = false;
      const renderMemberList = query => {
        membersWrap.innerHTML = '';
        const q = (query || '').trim().toLowerCase();
        if (q) {
          const filtered = info.members.filter(m =>
            (m.name || '').toLowerCase().includes(q) || (m.number || '').toLowerCase().includes(q)
          );
          if (filtered.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'chat-info-member-empty';
            empty.textContent = t('chat_info.no_matching_members');
            membersWrap.appendChild(empty);
            return;
          }
          filtered.forEach(m => membersWrap.appendChild(renderMember(m)));
          return;
        }
        const visibleMembers = isMembersExpanded ? info.members : info.members.slice(0, SHOW);
        visibleMembers.forEach(m => membersWrap.appendChild(renderMember(m)));
        if (info.members.length > SHOW) {
          const toggleBtn = document.createElement('button');
          toggleBtn.type = 'button';
          toggleBtn.className = 'chat-info-link';
          toggleBtn.style.marginTop = '6px';
          toggleBtn.textContent = isMembersExpanded
            ? t('chat_info.show_less')
            : t('chat_info.more_members', { count: info.members.length - SHOW });
          toggleBtn.addEventListener('click', () => {
            isMembersExpanded = !isMembersExpanded;
            renderMemberList('');
          });
          membersWrap.appendChild(toggleBtn);
        }
      };

      searchToggleBtn.addEventListener('click', () => {
        const isOpen = searchWrap.style.display === 'block';
        if (isOpen) {
          searchWrap.style.display = 'none';
          searchToggleBtn.classList.remove('active');
          searchToggleBtn.setAttribute('aria-expanded', 'false');
          searchInput.value = '';
          renderMemberList('');
        } else {
          searchWrap.style.display = 'block';
          searchToggleBtn.classList.add('active');
          searchToggleBtn.setAttribute('aria-expanded', 'true');
          searchInput.focus();
        }
      });

      searchInput.addEventListener('input', () => {
        renderMemberList(searchInput.value);
      });

      searchInput.addEventListener('keydown', e => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          searchWrap.style.display = 'none';
          searchToggleBtn.classList.remove('active');
          searchToggleBtn.setAttribute('aria-expanded', 'false');
          searchInput.value = '';
          renderMemberList('');
          searchToggleBtn.focus();
        }
      });

      renderMemberList('');
      membersCard.appendChild(membersWrap);
      details.appendChild(membersCard);
    }
  }

  function toggleChatInfo() {
    const panel = document.getElementById('chat-info-panel');
    if (panel && panel.classList.contains('open')) {
      closeChatInfo();
    } else {
      openChatInfo();
    }
  }

  document.getElementById('chat-info-btn').addEventListener('click', toggleChatInfo);
  const headerInfo = document.getElementById('chat-header-info');
  if (headerInfo) {
    headerInfo.addEventListener('click', toggleChatInfo);
    headerInfo.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        toggleChatInfo();
      }
    });
  }
  document.getElementById('chat-info-close').addEventListener('click', closeChatInfo);

  // Dismiss open drawers and menus when clicking into the conversation or chat pane outside
  document.addEventListener('pointerdown', e => {
    const menuContainer = document.getElementById('chat-menu-container');
    if (menuContainer && !menuContainer.contains(e.target)) {
      closeChatMenu();
    }

    const infoDrawer = document.getElementById('chat-info-panel');
    const starredDrawer = document.getElementById('chat-starred-drawer');

    if (infoDrawer && infoDrawer.classList.contains('open')) {
      const infoBtn = document.getElementById('chat-info-btn');
      const headerInfo = document.getElementById('chat-header-info');
      const isTrigger = (infoBtn && infoBtn.contains(e.target)) || (headerInfo && headerInfo.contains(e.target));
      if (!infoDrawer.contains(e.target) && !isTrigger) {
        closeChatInfo();
      }
    }

    if (starredDrawer && starredDrawer.classList.contains('open')) {
      const starredBtn = document.getElementById('chat-starred-btn');
      const isTrigger = starredBtn && starredBtn.contains(e.target);
      if (!starredDrawer.contains(e.target) && !isTrigger) {
        closeChatStarred();
      }
    }

    const vtDrawer = document.getElementById('chat-transcription-drawer');
    if (vtDrawer && vtDrawer.classList.contains('open')) {
      const vtMenuBtn = document.getElementById('chat-transcription-btn');
      const vtPillBtn = document.getElementById('vt-toolbar-pill');
      const isTrigger = (vtMenuBtn && vtMenuBtn.contains(e.target)) || (vtPillBtn && vtPillBtn.contains(e.target));
      if (!vtDrawer.contains(e.target) && !isTrigger && typeof closeChatTranscriptionDrawer === 'function') {
        closeChatTranscriptionDrawer();
      }
    }

    const exportDrawer = document.getElementById('chat-export-drawer');
    if (exportDrawer && exportDrawer.classList.contains('open')) {
      const exportBtn = document.getElementById('chat-export-btn');
      const isTrigger = exportBtn && exportBtn.contains(e.target);
      if (!exportDrawer.contains(e.target) && !isTrigger && typeof closeChatExportDrawer === 'function') {
        closeChatExportDrawer();
      }
    }
  });

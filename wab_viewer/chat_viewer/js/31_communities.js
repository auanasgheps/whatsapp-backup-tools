// ---- communities tree & badging -------------------------------------------

  const _expandedCommunities = new Set();

  function _hasAnyCommunities() {
    return allChats.some(c => Number(c.group_type) > 0);
  }

  function updateCommunitiesFilterVisibility() {
    const btn = document.querySelector('#sidebar-filters .filter-btn[data-filter="communities"]');
    if (!btn) return;
    const hasComms = _hasAnyCommunities();
    btn.style.display = hasComms ? 'inline-flex' : 'none';
    if (!hasComms && currentFilter === 'communities') {
      resetFilterTo('all');
    }
  }

  function _createCommunityHeaderItem(comm, childrenCount, isExpanded) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'community-tree-header' + (isExpanded ? ' is-expanded' : '');
    btn.dataset.communityId = comm.id;
    btn.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');

    const avatarWrap = document.createElement('div');
    avatarWrap.className = 'chat-item-avatar-wrap';
    const avatar = document.createElement('div');
    avatar.className = 'chat-item-avatar community-avatar';
    avatar.style.backgroundColor = getAvatarColor(comm.id || comm.display_name);
    avatar.textContent = getInitials(comm.display_name);
    avatar.setAttribute('aria-hidden', 'true');
    applyAvatarMedia(avatar, {
      chatType: 'group',
      chatId: comm.id,
      avatarV: comm.avatar_v,
      hasAvatar: Boolean(comm.has_avatar),
    });
    avatarWrap.appendChild(avatar);
    btn.appendChild(avatarWrap);

    const body = document.createElement('div');
    body.className = 'chat-item-body';
    const countLabel = tp('communities.groups_count', childrenCount, { count: childrenCount });
    const membersPart = comm.community_member_count
      ? ` • ${tp('chat.participants', comm.community_member_count, { count: comm.community_member_count })}`
      : '';
    body.innerHTML = `<div class="chat-item-top"><div class="chat-name">${esc(comm.display_name)}</div></div><div class="chat-item-bottom"><div class="chat-meta">${esc(countLabel + membersPart)}</div></div>`;
    btn.appendChild(body);

    const chevron = document.createElement('span');
    chevron.className = 'community-tree-chevron';
    chevron.setAttribute('aria-hidden', 'true');
    chevron.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>';
    btn.appendChild(chevron);

    btn.addEventListener('click', () => {
      if (_expandedCommunities.has(comm.id)) {
        _expandedCommunities.delete(comm.id);
      } else {
        _expandedCommunities.add(comm.id);
      }
      renderCommunitiesList();
    });
    return btn;
  }

  function _createUnjoinedSubgroupItem(chat) {
    const el = document.createElement('div');
    el.className = 'chat-item group community-nested-item is-unjoined';
    el.dataset.id = chat.id;
    el.dataset.type = chat.type;
    el.setAttribute('aria-disabled', 'true');

    const avatarWrap = document.createElement('div');
    avatarWrap.className = 'chat-item-avatar-wrap';
    const avatar = document.createElement('div');
    avatar.className = 'chat-item-avatar';
    avatar.textContent = getInitials(chat.display_name);
    avatar.setAttribute('aria-hidden', 'true');
    applyAvatarMedia(avatar, {
      chatType: 'group',
      chatId: chat.id,
      avatarV: chat.avatar_v,
      hasAvatar: Boolean(chat.has_avatar),
    });
    avatarWrap.appendChild(avatar);
    el.appendChild(avatarWrap);

    const body = document.createElement('div');
    body.className = 'chat-item-body';
    const pill = `<span class="community-unjoined-pill">${esc(t('communities.not_joined'))}</span>`;
    body.innerHTML = `<div class="chat-item-top"><div class="chat-name">${esc(chat.display_name)}</div>${pill}</div><div class="chat-item-bottom"><div class="chat-meta">${esc(t('communities.not_joined_desc'))}</div></div>`;
    el.appendChild(body);
    return el;
  }

  function renderCommunitiesList() {
    const list = document.getElementById('chat-list');
    if (!list) return;
    list.innerHTML = '';

    const roots = allChats.filter(c => Number(c.group_type) === 1);
    if (roots.length === 0) {
      list.innerHTML = `<div class="sidebar-tab-placeholder"><span class="placeholder-icon">🏘</span><strong>${esc(t('communities.empty_title'))}</strong><span>${esc(t('communities.empty_desc'))}</span></div>`;
      return;
    }

    const childrenByParent = new Map();
    allChats.forEach(c => {
      if (Number(c.group_type) === 1 || !c.community_id) return;
      if (!childrenByParent.has(c.community_id)) {
        childrenByParent.set(c.community_id, []);
      }
      childrenByParent.get(c.community_id).push(c);
    });

    roots.sort((a, b) => (Number(b.newest_ts) || 0) - (Number(a.newest_ts) || 0));

    roots.forEach(comm => {
      const children = (childrenByParent.get(comm.id) || []).slice();
      children.sort((a, b) => {
        const aJoined = a.is_joined !== false;
        const bJoined = b.is_joined !== false;
        const aAnn = Number(a.group_type) === 2;
        const bAnn = Number(b.group_type) === 2;
        if (aAnn !== bAnn) return aAnn ? -1 : 1;
        if (aJoined !== bJoined) return aJoined ? -1 : 1;
        return (Number(b.newest_ts) || 0) - (Number(a.newest_ts) || 0);
      });

      const isExpanded = _expandedCommunities.has(comm.id);
      const groupWrap = document.createElement('div');
      groupWrap.className = 'community-tree-group';
      groupWrap.appendChild(_createCommunityHeaderItem(comm, children.length, isExpanded));

      if (isExpanded) {
        const subWrap = document.createElement('div');
        subWrap.className = 'community-tree-children';

        const annItems = children.filter(ch => Number(ch.group_type) === 2 && ch.is_joined !== false);
        const joinedItems = children.filter(ch => Number(ch.group_type) !== 2 && ch.is_joined !== false);
        const otherItems = children.filter(ch => ch.is_joined === false);

        annItems.forEach(ch => {
          subWrap.appendChild(_createChatListItem(ch, { nested: true }));
        });

        if (joinedItems.length > 0) {
          const secJoined = document.createElement('div');
          secJoined.className = 'community-section-label';
          secJoined.textContent = t('communities.section_joined');
          subWrap.appendChild(secJoined);
          joinedItems.forEach(ch => {
            subWrap.appendChild(_createChatListItem(ch, { nested: true }));
          });
        }

        if (otherItems.length > 0) {
          const secOther = document.createElement('div');
          secOther.className = 'community-section-label';
          secOther.textContent = t('communities.section_other');
          subWrap.appendChild(secOther);
          otherItems.forEach(ch => {
            subWrap.appendChild(_createUnjoinedSubgroupItem(ch));
          });
        }

        groupWrap.appendChild(subWrap);
      }

      list.appendChild(groupWrap);
    });
  }

  function jumpToCommunityInSidebar(communityId) {
    if (!communityId) return;
    _expandedCommunities.add(String(communityId));
    if (currentNavTab !== 'chats') {
      switchNavTab('chats');
    }
    currentFilter = 'communities';
    document.querySelectorAll('.filter-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.filter === 'communities');
    });
    renderChatList();
    const hdr = document.querySelector(`.community-tree-header[data-community-id="${CSS.escape(String(communityId))}"]`);
    if (hdr) hdr.scrollIntoView({ block: 'nearest', behavior: 'instant' });
  }

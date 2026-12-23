  const GALLERY_STAT_PILL_TYPES = [
    { key: 'total', type: null, label: 'items' },
    { key: 'image', type: 'image', label: 'images' },
    { key: 'video', type: 'video', label: 'videos' },
    { key: 'voice', type: 'voice', label: 'voice notes' },
    { key: 'audio', type: 'audio', label: 'audio' },
    { key: 'gif', type: 'gif', label: 'GIFs' },
    { key: 'sticker', type: 'sticker', label: 'stickers' },
    { key: 'document', type: 'document', label: 'documents' },
    { key: 'link', type: 'link', label: 'links' },
    { key: 'vcard', type: 'vcard', label: 'contacts' },
  ];

  function _renderSkeletonStatPills() {
    const stats = document.getElementById('media-gallery-stats');
    if (!stats) return;
    stats.innerHTML = '';
    for (const item of GALLERY_STAT_PILL_TYPES) {
      const pill = _makeStatPill(item.key, '--', item.type, 0);
      pill.classList.add('is-loading');
      stats.appendChild(pill);
    }
    _syncStatPills();
  }

  function _formatStatPillHtml(pillKey, count, missing) {
    const numCount = typeof count === 'number' ? count : 0;
    const displayLabel = tp('gallery.pills.' + pillKey, numCount);
    const ms = missing ? ` <span class="gallery-stat-missing">${esc(t('gallery.pills.missing', { count: missing }))}</span>` : '';
    return `<strong>${count}</strong> ${esc(displayLabel)}${ms}`;
  }

  function _hydrateStatPills(counts) {
    if (!counts) return;
    currentGalleryStats = counts;
    const stats = document.getElementById('media-gallery-stats');
    if (!stats) return;

    const typeOrder = ['image', 'video', 'voice', 'audio', 'gif', 'sticker', 'document', 'link', 'vcard'];
    const totalMissing = Object.values(counts.by_type || {}).reduce((acc, d) => acc + (d.missing || 0), 0);

    // Update 'total' pill
    let totalPill = stats.querySelector('.gallery-stat[data-type="total"]');
    if (!totalPill) {
      totalPill = _makeStatPill('total', counts.total, null, totalMissing);
      stats.prepend(totalPill);
    } else {
      totalPill.innerHTML = _formatStatPillHtml('total', counts.total, totalMissing);
      totalPill.classList.remove('is-loading');
      totalPill.style.display = '';
    }

    // Update each type pill
    for (const typeKey of typeOrder) {
      const d = counts.by_type?.[typeKey];
      const count = d?.count || 0;
      const missing = d?.missing || 0;
      let pill = stats.querySelector(`.gallery-stat[data-type="${typeKey}"]`);
      if (!pill) {
        pill = _makeStatPill(typeKey, count, typeKey, missing);
        stats.appendChild(pill);
      } else {
        pill.innerHTML = _formatStatPillHtml(typeKey, count, missing);
        pill.classList.remove('is-loading');
      }
      if (count === 0 && !activeTypes.has(typeKey)) {
        pill.style.display = 'none';
      } else {
        pill.style.display = '';
      }
    }

    _syncStatPills();
    _syncGalleryNotices();
  }

  function _computeArchiveStats(items, direction) {
    const by_type = {};
    let total = 0;
    for (const m of items) {
      if (!m || !m.archive_path || ARCHIVE_EXCLUDED_TYPES.has(m.media_type)) continue;
      if (direction !== null && _archiveItemMeta(m).direction !== direction) continue;
      const t = _archiveItemEffectiveType(m);
      if (!by_type[t]) by_type[t] = { count: 0, missing: 0 };
      by_type[t].count += 1;
      total += 1;
    }
    return { total, by_type };
  }

  function _syncArchiveStatPills() {
    if (!archiveViewActive) return;
    const statsEl = document.getElementById('media-gallery-stats');
    if (!statsEl) return;

    const typeOrder = ['image', 'video', 'voice', 'audio', 'gif', 'sticker', 'document', 'link', 'vcard'];

    if (currentArchiveItems.length === 0 && !archiveAllLoaded) {
      statsEl.querySelectorAll('.gallery-stat').forEach(pill => {
        const t = pill.dataset.type;
        if (t !== 'total' && ARCHIVE_EXCLUDED_TYPES.has(t)) {
          pill.classList.remove('active', 'dimmed', 'is-loading');
          pill.style.display = 'none';
          return;
        }
        pill.innerHTML = _formatStatPillHtml(t, '--', 0);
        pill.classList.add('is-loading');
        pill.style.display = '';
      });
      _syncStatPills();
      return;
    }

    const stats = _computeArchiveStats(currentArchiveItems, activeArchiveDir());

    let totalPill = statsEl.querySelector('.gallery-stat[data-type="total"]');
    if (!totalPill) {
      totalPill = _makeStatPill('total', stats.total, null, 0);
      statsEl.prepend(totalPill);
    } else {
      totalPill.innerHTML = _formatStatPillHtml('total', stats.total, 0);
      totalPill.classList.remove('is-loading');
      totalPill.style.display = '';
    }

    for (const typeKey of typeOrder) {
      let pill = statsEl.querySelector(`.gallery-stat[data-type="${typeKey}"]`);
      if (ARCHIVE_EXCLUDED_TYPES.has(typeKey)) {
        if (pill) {
          pill.classList.remove('active', 'dimmed', 'is-loading');
          pill.style.display = 'none';
        }
        continue;
      }
      const count = stats.by_type[typeKey]?.count || 0;
      if (!pill) {
        pill = _makeStatPill(typeKey, count, typeKey, 0);
        statsEl.appendChild(pill);
      } else {
        pill.innerHTML = _formatStatPillHtml(typeKey, count, 0);
        pill.classList.remove('is-loading');
      }
      pill.style.display = (count === 0 && !activeTypes.has(typeKey)) ? 'none' : '';
    }

    _syncStatPills();
  }

  async function openMediaGallery() {
    if (!currentChat) return;
    closeChatInfo();
    closeChatStarred();
    if (typeof closeChatTranscriptionDrawer === 'function') closeChatTranscriptionDrawer();
    if (typeof closeChatExportDrawer === 'function') closeChatExportDrawer();
    const grid = document.getElementById('media-gallery-grid');
    const switcher = document.getElementById('media-view-switcher');

    const gen = ++galleryOpenGen;
    const requestedChatId = currentChat.id;
    const requestedChatType = currentChat.type;

    if (gallerySessionAbortController) {
      gallerySessionAbortController.abort();
      gallerySessionAbortController = null;
    }
    const sessionController = new AbortController();
    gallerySessionAbortController = sessionController;

    // disconnect any observer/sentinel from a previous open before clearing the grid
    if (galleryObserver) { galleryObserver.disconnect(); galleryObserver = null; }
    if (gallerySentinel) { gallerySentinel = null; }
    teardownMediaObservers();
    clearVideoProbeQueue();
    clearTimeout(galleryScrollIdleTimer);
    galleryIsScrolling = false;

    // reset to classic view each time
    archiveViewActive = false;
    archiveLoadingAll = false;
    galleryBackfillGen++;
    switcher.style.display = 'flex';
    document.getElementById('media-archive-tabs').style.display =
      currentChat.type === 'contact' ? 'flex' : 'none';
    document.querySelectorAll('.archive-tab').forEach(b => {
      b.classList.toggle('active', b.dataset.dir === 'Received');
    });
    document.querySelectorAll('.media-view-btn').forEach((b, i) => b.classList.toggle('active', i === 0));
    grid.style.display = 'grid';
    document.getElementById('media-archive-view').classList.remove('active');

    document.getElementById('media-gallery-title').textContent =
      currentChat.display_name ? t('gallery.title_chat', { name: currentChat.display_name }) : t('gallery.title');

    resetGalleryScrollState(grid);
    grid.innerHTML = `<div class="gallery-filter-loading gallery-initial-loading"><span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_media'))}</span></div>`;
    document.getElementById('media-gallery').classList.add('open');
    document.getElementById('media-gallery-close')?.focus();

    // reset pagination state
    currentGalleryItems = [];
    currentArchiveItems = [];
    currentArchiveItemIds = new Set();
    archiveAllLoaded = false;
    currentGalleryStats = null;
    lightboxItems = [];
    activeTypes = new Set();
    defaultActiveTypes = new Set();
    isDefaultView = true;
    allMediaStreamLoaded = false;
    streamHasFilteredTail = false;
    typesAllLoaded = new Set();
    galleryAllLoaded = false;
    galleryLoadingMore = false;
    linksAllLoaded = false;
    linksLoadingMore = false;

    // Render skeleton pills immediately or hydrate from cache
    const cacheKey = `${requestedChatId}:${requestedChatType}`;
    const cachedCounts = galleryCountsCache.get(cacheKey);

    const typeOrder = ['image', 'video', 'voice', 'audio', 'gif', 'sticker', 'document', 'link', 'vcard'];
    const cachedHasImagesOrVideos = cachedCounts
      ? (cachedCounts.by_type?.['image']?.count || 0) + (cachedCounts.by_type?.['video']?.count || 0) > 0
      : null;

    if (cachedCounts && !cachedHasImagesOrVideos && cachedCounts.total > 0) {
      // Chat has no images or videos, but has secondary objects (links, docs, etc.)
      const firstAvailable = typeOrder.find(t => cachedCounts.by_type?.[t]?.count > 0);
      activeTypes = firstAvailable ? new Set([firstAvailable]) : new Set();
      defaultActiveTypes = new Set(activeTypes);
    } else {
      // Optimistically default to images + videos (filtering out any DEFAULT_DESELECTED_TYPES)
      activeTypes = new Set(['image', 'video'].filter(t => !DEFAULT_DESELECTED_TYPES.has(t)));
      defaultActiveTypes = new Set(activeTypes);
    }
    isDefaultView = true;

    if (cachedCounts) {
      currentGalleryStats = cachedCounts;
      _hydrateStatPills(cachedCounts);
    } else {
      _renderSkeletonStatPills();
    }

    try {
      const qs = 'chat_id=' + encodeURIComponent(requestedChatId) + '&chat_type=' + encodeURIComponent(requestedChatType);

      grid.innerHTML = '';

      // attach IntersectionObserver sentinel at bottom of grid
      gallerySentinel = document.createElement('div');
      gallerySentinel.className = 'gallery-sentinel';
      gallerySentinel.style.height = '1px';
      grid.appendChild(gallerySentinel);
      galleryObserver = new IntersectionObserver(entries => {
        if (entries[0].isIntersecting && !galleryLoadingMore && !linksLoadingMore && galleryScrollDirection === 'down') {
          if (activeTypes.size === 1 && activeTypes.has('link')) {
            _loadMoreLinks();
          } else {
            const cursor = _getOldestCursorForActiveTypes(grid);
            _loadGalleryPage(cursor ? cursor.ts : null, cursor ? cursor.id : null);
          }
        }
      }, { root: grid, threshold: 0.1 });
      galleryObserver.observe(gallerySentinel);

      getGalleryMediaObserver();

      const clearCountLoadingState = () => {
        if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
        grid.querySelectorAll('.gallery-checking-loading').forEach(el => el.remove());
        const statsEl = document.getElementById('media-gallery-stats');
        if (statsEl) {
          statsEl.querySelectorAll('.gallery-stat.is-loading').forEach(p => p.classList.remove('is-loading'));
        }
      };

      // Initiate count aggregation in background without blocking initial media render
      fetch(API + '/media/count?' + qs, { signal: sessionController.signal })
        .then(r => r.ok ? r.json() : null)
        .then(counts => {
          if (!counts) {
            clearCountLoadingState();
            return;
          }
          if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
          if (!document.getElementById('media-gallery').classList.contains('open')) return;

          galleryCountsCache.set(cacheKey, counts);
          currentGalleryStats = counts;
          if (archiveViewActive) {
            grid.querySelectorAll('.gallery-checking-loading').forEach(el => el.remove());
            return;
          }

          const hasImagesOrVideos = (counts.by_type?.['image']?.count || 0) + (counts.by_type?.['video']?.count || 0) > 0;
          let switchedToFirstAvailable = false;
          let targetAvailable = null;

          if (!hasImagesOrVideos && counts.total > 0 && isDefaultView) {
            targetAvailable = typeOrder.find(t => counts.by_type?.[t]?.count > 0);
            if (targetAvailable && (!activeTypes.has(targetAvailable) || (targetAvailable === 'link' && !grid.querySelector('.gallery-item[data-type="link"]')))) {
              activeTypes = new Set([targetAvailable]);
              defaultActiveTypes = new Set([targetAvailable]);
              switchedToFirstAvailable = true;
            }
          }

          _hydrateStatPills(counts);

          // Clear any initial checking media loader
          grid.querySelectorAll('.gallery-checking-loading').forEach(el => el.remove());

          if (switchedToFirstAvailable && targetAvailable) {
            if (galleryCurrentAbortController) {
              galleryCurrentAbortController.abort();
              galleryCurrentAbortController = null;
            }
            galleryLoadingMore = false;

            grid.querySelectorAll('.gallery-filter-loading').forEach(el => el.remove());

            if (targetAvailable === 'link') {
              const loader = document.createElement('div');
              loader.className = 'gallery-filter-loading';
              loader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_type', { type: _galleryTypePlural('link') }))}</span>`;
              const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
              grid.insertBefore(loader, sentinel);
              _loadMoreLinks();
            } else {
              _loadGalleryPage(null);
            }
          } else if (counts.total === 0 && !currentGalleryItems.length && !sessionController.signal.aborted) {
            grid.querySelectorAll('.gallery-filter-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
            const notice = document.createElement('div');
            notice.className = 'gallery-empty-notice';
            notice.textContent = t('gallery.no_media');
            const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
            grid.insertBefore(notice, sentinel);
          }
        })
        .catch(err => {
          if (err.name !== 'AbortError') {
            console.error('Failed to fetch media count:', err);
            clearCountLoadingState();
          }
        });

      if (cachedCounts && cachedCounts.total === 0) {
        const notice = document.createElement('div');
        notice.className = 'gallery-empty-notice';
        notice.textContent = t('gallery.no_media');
        const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
        grid.insertBefore(notice, sentinel);
        return;
      }

      if (activeTypes.size === 1 && activeTypes.has('link')) {
        const loader = document.createElement('div');
        loader.className = 'gallery-filter-loading';
        loader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_type', { type: _galleryTypePlural('link') }))}</span>`;
        const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
        grid.insertBefore(loader, sentinel);
        _loadMoreLinks();
      } else {
        await _loadGalleryPage(null);
      }

      if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
      if (!document.getElementById('media-gallery').classList.contains('open')) return;

      if (activeTypes.size === 1 && activeTypes.has('link')) {
        return;
      }

      if (!currentGalleryItems.length && !sessionController.signal.aborted) {
        if (currentGalleryStats && currentGalleryStats.total === 0) {
          grid.querySelectorAll('.gallery-filter-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
          const notice = document.createElement('div');
          notice.className = 'gallery-empty-notice';
          notice.textContent = t('gallery.no_media');
          const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
          grid.insertBefore(notice, sentinel);
          return;
        } else if (!currentGalleryStats && (activeTypes.has('image') || activeTypes.has('video'))) {
          if (!grid.querySelector('.gallery-filter-loading')) {
            const loader = document.createElement('div');
            loader.className = 'gallery-filter-loading gallery-checking-loading';
            loader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.checking_media'))}</span>`;
            const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
            grid.insertBefore(loader, sentinel);
          }
          return;
        }
      }
    } catch (err) {
      if (err.name === 'AbortError' || sessionController.signal.aborted) {
        return;
      }
      if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
      console.error('Failed to load media gallery:', err);
      grid.querySelectorAll('.gallery-filter-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
      const notice = document.createElement('div');
      notice.className = 'gallery-empty-notice';
      notice.textContent = t('gallery.load_failed');
      const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
      grid.insertBefore(notice, sentinel);
      return;
    }
    if (gen !== galleryOpenGen || !document.getElementById('media-gallery').classList.contains('open')) return;
    _syncMonthHeaders();
    _syncGalleryNotices();
  }

  function _setStatPillsLoading(isLoading) {
    const statsEl = document.getElementById('media-gallery-stats');
    if (!statsEl) return;
    const pills = statsEl.querySelectorAll('.gallery-stat');
    if (!isLoading) {
      pills.forEach(p => {
        const strong = p.querySelector('strong');
        if (!strong || strong.textContent !== '--') {
          p.classList.remove('is-loading');
        }
      });
      return;
    }
    const currentType = activeTypes.size === 1 ? [...activeTypes][0] : (activeTypes.size === 0 ? 'total' : null);
    pills.forEach(p => {
      if (currentType && p.dataset.type === currentType) {
        p.classList.add('is-loading');
      } else if (!currentType && activeTypes.has(p.dataset.type)) {
        p.classList.add('is-loading');
      } else {
        const strong = p.querySelector('strong');
        if (!strong || strong.textContent !== '--') {
          p.classList.remove('is-loading');
        }
      }
    });
  }

  function _syncGalleryNotices() {
    const grid = document.getElementById('media-gallery-grid');
    if (!grid || archiveViewActive) return;
    if (!document.getElementById('media-gallery').classList.contains('open')) return;

    grid.querySelectorAll('.gallery-end-notice, .gallery-empty-notice').forEach(n => n.remove());

    const typesKey = activeTypes.size > 0 ? [...activeTypes].sort().join(',') : 'all';
    const type = activeTypes.size === 1 ? [...activeTypes][0] : null;
    const typeLabel = type
      ? _galleryTypePlural(type)
      : (activeTypes.size > 0
          ? [...activeTypes].map(mt => _galleryTypePlural(mt)).join(t('gallery.or_joiner'))
          : _galleryTypePlural('total'));

    let totalExpected = 0;
    if (currentGalleryStats) {
      if (type) {
        totalExpected = currentGalleryStats.by_type?.[type]?.count || 0;
      } else if (activeTypes.size === 0) {
        totalExpected = currentGalleryStats.total || 0;
      } else {
        totalExpected = [...activeTypes].reduce((acc, t) => acc + (currentGalleryStats.by_type?.[t]?.count || 0), 0);
      }
    }

    const visibleCount = grid.querySelectorAll(
      type
        ? `.gallery-item[data-type="${type}"]:not(.type-hidden), .gallery-link-card[data-type="${type}"]:not(.type-hidden)`
        : '.gallery-item:not(.type-hidden), .gallery-link-card:not(.type-hidden)'
    ).length;

    if (totalExpected > 0 && visibleCount >= totalExpected) {
      typesAllLoaded.add(typesKey);
    }

    const isAllDone = (activeTypes.size === 0 && galleryAllLoaded) ||
                      typesAllLoaded.has(typesKey) ||
                      (activeTypes.size === 1 && activeTypes.has('link') && linksAllLoaded) ||
                      (totalExpected > 0 && visibleCount >= totalExpected);

    const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;

    if (!currentGalleryStats && visibleCount === 0) {
      return;
    }

    if ((currentGalleryStats && totalExpected === 0 && activeTypes.size > 0) || (isAllDone && visibleCount === 0)) {
      const notice = document.createElement('div');
      notice.className = 'gallery-empty-notice';
      notice.textContent = (currentGalleryStats && currentGalleryStats.total === 0)
        ? t('gallery.no_media')
        : t('gallery.no_type', { type: typeLabel });
      grid.insertBefore(notice, sentinel);
    } else if (isAllDone && visibleCount > 0) {
      const notice = document.createElement('div');
      notice.className = 'gallery-end-notice';
      notice.textContent = t('gallery.all_loaded', { count: visibleCount, type: typeLabel });
      grid.insertBefore(notice, sentinel);
    }
  }

  async function _loadGalleryPage(before, beforeId = null) {
    if (galleryLoadingMore) return;
    const typesKey = activeTypes.size > 0 ? [...activeTypes].sort().join(',') : 'all';
    if (typesAllLoaded.has(typesKey)) return;
    if (activeTypes.size === 0 && galleryAllLoaded) return;
    const gen = galleryOpenGen;
    const requestedChatId = currentChat ? currentChat.id : null;
    galleryLoadingMore = true;
    if (!archiveViewActive) {
      _setStatPillsLoading(true);
    }
    const grid = document.getElementById('media-gallery-grid');

    const controller = new AbortController();
    galleryCurrentAbortController = controller;

    let scrollLoader = null;
    if (grid && before != null) {
      scrollLoader = grid.querySelector('.gallery-scroll-loading');
      if (!scrollLoader) {
        scrollLoader = document.createElement('div');
        scrollLoader.className = 'gallery-scroll-loading';
        const typeKey = activeTypes.size === 1 ? [...activeTypes][0] : 'total';
        scrollLoader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_older_type', { type: _galleryTypePlural(typeKey) }))}</span>`;
        const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
        grid.insertBefore(scrollLoader, sentinel);
      }
    }

    let wasAborted = false;
    let hadError = false;
    try {
      const typesParam = activeTypes.size > 0
        ? '&types=' + encodeURIComponent([...activeTypes].join(','))
        : '&types=all';
      const url = API + '/media?chat_id=' + encodeURIComponent(currentChat.id) +
                  '&chat_type=' + encodeURIComponent(currentChat.type) +
                  typesParam +
                  (before != null ? '&before=' + before : '') +
                  (beforeId != null ? '&before_id=' + beforeId : '');
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) throw new Error('Failed to fetch media');
      const items = await res.json();
      if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
      if (!document.getElementById('media-gallery').classList.contains('open')) return;
      if (items.length < 100) {
        typesAllLoaded.add(typesKey);
        if (activeTypes.size === 0) {
          galleryAllLoaded = true;
        }
      }
      if (before != null && activeTypes.size > 0) {
        streamHasFilteredTail = true;
      }
      currentGalleryItems.push(...items);

      if (!archiveViewActive) {
        _insertGalleryGridBatch(grid, items);
      } else {
        _appendToArchiveView(items, activeArchiveDir());
      }
      _syncMonthHeaders();
    } catch (err) {
      if (err.name === 'AbortError') {
        wasAborted = true;
        return;
      }
      if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
      hadError = true;
      console.error('Failed to load gallery page:', err);
    } finally {
      const superseded = (galleryCurrentAbortController && galleryCurrentAbortController !== controller) || gen !== galleryOpenGen;
      if (galleryCurrentAbortController === controller) {
        galleryCurrentAbortController = null;
      }
      if (scrollLoader) scrollLoader.remove();
      if (superseded) return;
      const filterLoader = grid ? grid.querySelector('.gallery-filter-loading:not(.gallery-checking-loading)') : null;
      if (filterLoader) filterLoader.remove();
      _setStatPillsLoading(false);
      galleryLoadingMore = false;
      if (document.getElementById('media-gallery').classList.contains('open')) {
        if (hadError && grid && !archiveViewActive) {
          grid.querySelectorAll('.gallery-checking-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
          const notice = document.createElement('div');
          notice.className = 'gallery-empty-notice';
          notice.textContent = t('gallery.load_failed');
          const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
          grid.insertBefore(notice, sentinel);
        } else {
          _syncGalleryNotices();
        }
      }
      if (!archiveViewActive) {
        scheduleVisibleVideoExtraction();
      }

      // Resolve fast scrolling race condition: if still near bottom going down, continue loading
      if (!wasAborted && !hadError && grid && galleryScrollDirection === 'down' && !typesAllLoaded.has(typesKey)) {
        const distFromBottom = grid.scrollHeight - (grid.scrollTop + grid.clientHeight);
        if (distFromBottom <= 800 || galleryPendingScrollCheck) {
          galleryPendingScrollCheck = false;
          requestAnimationFrame(() => {
            _checkGalleryLoadMore();
          });
        }
      } else {
        galleryPendingScrollCheck = false;
      }
    }
  }

  document.getElementById('media-btn').addEventListener('click', openMediaGallery);
  document.getElementById('media-gallery-close').addEventListener('click', closeMediaGallery);
  document.getElementById('media-gallery-grid').addEventListener('scroll', onGalleryScroll, { passive: true });
  document.getElementById('media-archive-tree').addEventListener('scroll', onGalleryScroll, { passive: true });
  document.addEventListener('keydown', async e => {
    if (document.getElementById('img-lightbox')) {
      if (e.key === 'ArrowLeft') {
        const i = _nextLightboxIndex(lightboxIndex, -1);
        if (i !== -1) { lightboxIndex = i; openLightboxAt(lightboxIndex, -1); }
        return;
      }
      if (e.key === 'ArrowRight') {
        const i = _nextLightboxIndex(lightboxIndex, 1);
        if (i !== -1) {
          lightboxIndex = i; openLightboxAt(lightboxIndex, 1);
        } else {
          await _paginateGalleryLightboxAndAdvance();
        }
        return;
      }
    }
  });

  function _nextLightboxIndex(from, dir) {
    let i = from + dir;
    while (i >= 0 && i < lightboxItems.length) {
      const item = lightboxItems[i];
      if (item && item.is_missing) {
        i += dir;
        continue;
      }
      // activeTypes is a gallery-only filter; in chat context every item in
      // lightboxItems is already a renderable media message, so accept it.
      if (lightboxContext !== 'gallery' || activeTypes.size === 0 || activeTypes.has(item.media_type)) return i;
      i += dir;
    }
    return -1;
  }

  function _makeStatPill(label, count, type, missing) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'gallery-stat';
    btn.dataset.type = type || 'total';
    btn.setAttribute('aria-pressed', 'false');
    btn.innerHTML = _formatStatPillHtml(label, count, missing);
    btn.addEventListener('click', () => _toggleTypeFilter(type));
    return btn;
  }

  function _isDefaultActiveState() {
    return isDefaultView && activeTypes.size > 0;
  }

  function _toggleTypeFilter(type) {
    const grid = document.getElementById('media-gallery-grid');
    const targetTs = grid ? _getMinVisibleGalleryTimestamp(grid) : Infinity;
    const isTogglingPrimary = !isDefaultView && type !== null && PRIMARY_MEDIA_TYPES.has(type) &&
      activeTypes.size > 0 && [...activeTypes].every(t => PRIMARY_MEDIA_TYPES.has(t));
    const isSingleTypeSwitch = !isTogglingPrimary && type !== null && !(activeTypes.size === 1 && activeTypes.has(type));
    const anchorEl = (!isSingleTypeSwitch && grid) ? _findAnchorGalleryElement(grid) : null;
    const anchorTopBefore = anchorEl ? anchorEl.getBoundingClientRect().top : 0;

    if (type === null) {
      // Total: toggle between show-all (empty set) and default media-only state
      if (activeTypes.size === 0 && defaultActiveTypes.size > 0) {
        isDefaultView = true;
        activeTypes = new Set(defaultActiveTypes);
        _applyTypeFilter();
        if (archiveViewActive) {
          _syncArchiveStatPills();
          scheduleVisibleVideoExtraction();
          if (!archiveAllLoaded) _loadAllArchivePages();
          return;
        }
        if (grid && anchorEl && anchorEl.isConnected && !anchorEl.classList.contains('type-hidden')) {
          const delta = anchorEl.getBoundingClientRect().top - anchorTopBefore;
          if (Math.abs(delta) > 1) {
            grid.scrollTop += delta;
            lastGalleryScrollTop = grid.scrollTop;
          }
        }
        _syncStatPills();
        scheduleVisibleVideoExtraction();
        _syncGalleryNotices();
        return;
      } else {
        isDefaultView = false;
        activeTypes.clear();

        if (archiveViewActive) {
          _applyTypeFilter();
          _syncArchiveStatPills();
          scheduleVisibleVideoExtraction();
          if (!archiveAllLoaded) _loadAllArchivePages();
          return;
        }

        _syncStatPills();

        if (allMediaStreamLoaded && !streamHasFilteredTail) {
          _applyTypeFilter();
          _syncMonthHeaders();
          scheduleVisibleVideoExtraction();
          _syncGalleryNotices();
          return;
        }

        // Clean unified stream reload from top
        if (currentGalleryAudio && !currentGalleryAudio.paused) {
          currentGalleryAudio.pause();
          currentGalleryAudio = null;
          if (currentGalleryAudioCell) {
            currentGalleryAudioCell.classList.remove('is-playing');
            currentGalleryAudioCell = null;
          }
        }
        if (galleryCurrentAbortController) {
          galleryCurrentAbortController.abort();
          galleryCurrentAbortController = null;
          galleryLoadingMore = false;
        }

        if (grid) {
          resetGalleryScrollState(grid);
          grid.querySelectorAll('.gallery-filter-loading, .gallery-scroll-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
          const loader = document.createElement('div');
          loader.className = 'gallery-filter-loading';
          loader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_items'))}</span>`;
          grid.innerHTML = '';
          grid.appendChild(loader);
          if (gallerySentinel) {
            grid.appendChild(gallerySentinel);
            galleryObserver?.observe(gallerySentinel);
          }
        }

        currentGalleryItems = [];
        lightboxItems = [];
        galleryAllLoaded = false;
        typesAllLoaded.delete('all');

        const gen = ++galleryBackfillGen;
        _setStatPillsLoading(true);

        _loadGalleryPage(null).then(() => {
          if (gen !== galleryBackfillGen || !document.getElementById('media-gallery').classList.contains('open')) return;
          allMediaStreamLoaded = true;
          streamHasFilteredTail = false;
          if (archiveViewActive) {
            buildArchiveView(currentArchiveItems, activeArchiveDir());
            if (!archiveAllLoaded) _loadAllArchivePages();
          }
          _syncMonthHeaders();
          _syncGalleryNotices();
          scheduleVisibleVideoExtraction();
        });
        return;
      }
    } else if (DEFAULT_DESELECTED_TYPES.has(type)) {
      if (!isDefaultView && activeTypes.size === 1 && activeTypes.has(type)) {
        // Default-deselected type already exclusively active -> restore default
        isDefaultView = true;
        activeTypes = defaultActiveTypes.size > 0 ? new Set(defaultActiveTypes) : new Set();
      } else {
        // Switch exclusively to this deselected type!
        isDefaultView = false;
        activeTypes = new Set([type]);
      }
    } else {
      // Primary visual media type: 'image' or 'video'
      if (isDefaultView) {
        // From default view, clicking image or video isolates it exclusively
        isDefaultView = false;
        activeTypes = new Set([type]);
      } else {
        // Currently in explicit filter mode:
        const hasOnlyPrimary = activeTypes.size > 0 && [...activeTypes].every(t => PRIMARY_MEDIA_TYPES.has(t));
        if (hasOnlyPrimary) {
          if (activeTypes.has(type)) {
            // Already active: deselect it
            activeTypes.delete(type);
            if (activeTypes.size === 0) {
              // Nothing left -> restore default view
              isDefaultView = true;
              activeTypes = new Set(defaultActiveTypes);
            }
          } else {
            // Not yet active: add it to selection (allows image + video together!)
            activeTypes.add(type);
          }
        } else {
          // Was on a secondary/deselected type (e.g. document) -> switch exclusively to this primary type
          isDefaultView = false;
          activeTypes = new Set([type]);
        }
      }
    }
    _applyTypeFilter();
    if (isSingleTypeSwitch && grid) {
      resetGalleryScrollState(grid);
    } else if (grid && anchorEl && anchorEl.isConnected && !anchorEl.classList.contains('type-hidden')) {
      const delta = anchorEl.getBoundingClientRect().top - anchorTopBefore;
      if (Math.abs(delta) > 1) {
        grid.scrollTop += delta;
        lastGalleryScrollTop = grid.scrollTop;
      }
    }
    if (archiveViewActive) {
      _syncArchiveStatPills();
    } else {
      _syncStatPills();
    }
    scheduleVisibleVideoExtraction();

    if (grid && !archiveViewActive) {
      grid.querySelectorAll('.gallery-filter-loading, .gallery-scroll-loading, .gallery-end-notice, .gallery-empty-notice').forEach(el => el.remove());
      if (type !== null && activeTypes.size === 1) {
        const hasMatchingInGrid = Boolean(grid.querySelector(`.gallery-item[data-type="${type}"]:not(.type-hidden), .gallery-link-card[data-type="${type}"]:not(.type-hidden)`));
        const totalExpected = currentGalleryStats?.by_type?.[type]?.count || 0;
        if (!hasMatchingInGrid && totalExpected > 0) {
          const typeName = _galleryTypePlural(type);
          const loader = document.createElement('div');
          loader.className = 'gallery-filter-loading';
          loader.innerHTML = `<span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_type', { type: typeName }))}</span>`;
          const sentinel = (gallerySentinel && gallerySentinel.parentNode === grid) ? gallerySentinel : null;
          grid.insertBefore(loader, sentinel);
          _setStatPillsLoading(true);
        } else {
          _syncGalleryNotices();
        }
      } else {
        _syncGalleryNotices();
      }
    }

    const typesKey = activeTypes.size > 0 ? [...activeTypes].sort().join(',') : 'all';
    if (!archiveViewActive && !typesAllLoaded.has(typesKey) && galleryCurrentAbortController) {
      galleryCurrentAbortController.abort();
      galleryCurrentAbortController = null;
      galleryLoadingMore = false;
    }

    const gen = ++galleryBackfillGen;
    if (activeTypes.size === 1 && activeTypes.has('link')) {
      _loadMoreLinks();
    } else if (!archiveViewActive) {
      _ensureMediaLoadedForViewport(targetTs, anchorEl, anchorTopBefore, gen);
      if (activeTypes.has('link')) {
        _checkGalleryLoadMore();
      }
    }
    if (archiveViewActive) {
      if (!archiveAllLoaded) {
        _loadAllArchivePages();
      }
    }
  }

  function _applyTypeFilter() {
    const items = document.querySelectorAll(
      '#media-gallery-grid .gallery-item, #media-archive-view .gallery-item'
    );
    items.forEach(cell => {
      const shouldHide = activeTypes.size > 0 && !activeTypes.has(cell.dataset.type);
      const isHidden   = cell.classList.contains('type-hidden');
      if (shouldHide && !isHidden) {
        cell.classList.remove('is-appearing');
        cell.classList.add('type-hidden');
      } else if (!shouldHide && isHidden) {
        cell.classList.remove('type-hidden');
        cell.classList.add('is-appearing');
      }
    });
    _syncMonthHeaders();
    _hydrateVisibleGalleryItems();
  }

  function _syncMonthHeaders() {
    document.querySelectorAll('.gallery-month-header').forEach(hdr => {
      let el = hdr.nextElementSibling;
      let hasVisible = false;
      while (el && !el.classList.contains('gallery-month-header')) {
        if (el.classList.contains('gallery-item') && !el.classList.contains('type-hidden')) {
          hasVisible = true;
          break;
        }
        el = el.nextElementSibling;
      }
      hdr.classList.toggle('month-empty', !hasVisible);
    });
    const archiveBlocks = [...document.querySelectorAll('.archive-year')];
    let firstNonEmptyBlock = null;
    let hasOpenNonEmpty = false;
    for (const block of archiveBlocks) {
      let visible = 0;
      if (block._populated) {
        visible = block.querySelectorAll('.gallery-item:not(.type-hidden)').length;
      } else if (block._messages) {
        if (activeTypes.size > 0) {
          visible = block._messages.filter(m => activeTypes.has(_archiveItemEffectiveType(m))).length;
        } else {
          visible = block._messages.length;
        }
      }
      const countEl = block.querySelector('.archive-year-count');
      if (countEl) {
        countEl.textContent = visible;
      }
      block.classList.toggle('archive-year-empty', visible === 0);
      if (visible > 0) {
        if (!firstNonEmptyBlock) firstNonEmptyBlock = block;
        if (block.classList.contains('open')) hasOpenNonEmpty = true;
      }
    }
    if (archiveViewActive) {
      const tree = document.getElementById('media-archive-tree');
      if (tree) {
        if (firstNonEmptyBlock) {
          tree.querySelectorAll('.archive-empty-notice').forEach(el => el.remove());
          if (!hasOpenNonEmpty) {
            firstNonEmptyBlock.classList.add('open');
            firstNonEmptyBlock.querySelector('.archive-year-header')?.setAttribute('aria-expanded', 'true');
            if (!firstNonEmptyBlock._populated) {
              _populateArchiveYear(firstNonEmptyBlock);
            }
          }
        } else if (archiveBlocks.length > 0 && archiveAllLoaded) {
          if (!tree.querySelector('.archive-empty-notice')) {
            const notice = document.createElement('div');
            notice.className = 'archive-empty-notice';
            notice.style.cssText = 'color:var(--text-muted);padding:16px';
            notice.textContent = t('gallery.no_media');
            tree.appendChild(notice);
          }
        }
      }
    }
  }

  function _syncStatPills() {
    const isShowAll = activeTypes.size === 0;

    document.querySelectorAll('#media-gallery-stats .gallery-stat').forEach(pill => {
      const t = pill.dataset.type;
      // excluded types (links) are never archived — hide their pills in archive view
      if (archiveViewActive && t !== 'total' && ARCHIVE_EXCLUDED_TYPES.has(t)) {
        pill.classList.remove('active', 'dimmed');
        pill.style.display = 'none';
        return;
      }
      if (!archiveViewActive && currentGalleryStats && t !== 'total') {
        const count = currentGalleryStats.by_type?.[t]?.count || 0;
        if (count === 0 && !activeTypes.has(t)) {
          pill.classList.remove('active', 'dimmed');
          pill.style.display = 'none';
          return;
        }
        pill.style.display = '';
      } else if (!archiveViewActive) {
        pill.style.display = '';
      }
      if (t === 'total') {
        pill.classList.toggle('active', isShowAll);
        pill.classList.remove('dimmed');
      } else if (isShowAll) {
        pill.classList.remove('active');
        pill.classList.remove('dimmed');
      } else {
        // Category filtering (default image+video or explicit type selection):
        pill.classList.toggle('active', activeTypes.has(t));
        pill.classList.toggle('dimmed', !activeTypes.has(t));
      }
      pill.setAttribute('aria-pressed', pill.classList.contains('active') ? 'true' : 'false');
    });
  }

  let archiveLoadingAll = false;

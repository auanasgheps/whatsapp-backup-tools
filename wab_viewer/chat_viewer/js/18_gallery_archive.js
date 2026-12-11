async function _loadAllArchivePages() {
    if (archiveLoadingAll || archiveAllLoaded) return;
    archiveLoadingAll = true;
    const gen = galleryOpenGen;
    const requestedChatId = currentChat ? currentChat.id : null;
    const tree = document.getElementById('media-archive-tree');
    if (tree && !currentArchiveItems.length) {
      tree.innerHTML = `<div class="gallery-filter-loading"><span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_archive'))}</span></div>`;
    }
    const lastArchItem = currentArchiveItems.length
      ? currentArchiveItems[currentArchiveItems.length - 1]
      : null;
    let before = lastArchItem ? lastArchItem.timestamp_ms : null;
    let beforeId = lastArchItem ? (lastArchItem.msg_id ?? lastArchItem.id ?? null) : null;
    let consecutiveErrors = 0;
    const signal = gallerySessionAbortController ? gallerySessionAbortController.signal : undefined;
    try {
      while (archiveViewActive && consecutiveErrors < 3 && !archiveAllLoaded) {
        if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
        const url = API + '/media?chat_id=' + encodeURIComponent(requestedChatId) +
                    '&chat_type=' + encodeURIComponent(currentChat.type) +
                    '&types=all&archived=1' +
                    (before != null ? '&before=' + before : '') +
                    (beforeId != null ? '&before_id=' + beforeId : '');
        const res = await fetch(url, { signal });
        if (!res.ok) {
          consecutiveErrors++;
          await new Promise(r => setTimeout(r, 200));
          continue;
        }
        const items = await res.json();
        if (gen !== galleryOpenGen || !currentChat || currentChat.id !== requestedChatId) return;
        if (!archiveViewActive) return;

        if (!items || !items.length) {
          archiveAllLoaded = true;
          break;
        }

        consecutiveErrors = 0;
        const newItems = [];
        for (const item of items) {
          const mid = item.msg_id ?? item.id;
          if (mid != null) {
            if (currentArchiveItemIds.has(mid)) continue;
            currentArchiveItemIds.add(mid);
          }
          newItems.push(item);
        }
        currentArchiveItems.push(...newItems);
        const tailItem = items[items.length - 1];
        before = tailItem.timestamp_ms;
        beforeId = tailItem.msg_id ?? tailItem.id ?? null;

        // Render newly available archive items incrementally without rebuilding open year blocks
        _appendToArchiveView(newItems, activeArchiveDir());
        if (activeTypes.size > 0) { _applyTypeFilter(); } else { _syncMonthHeaders(); }
        _syncArchiveStatPills();

        if (items.length < 100) {
          archiveAllLoaded = true;
          break;
        }
        await new Promise(r => setTimeout(r, 10));
      }
    } catch (err) {
      if (err.name === 'AbortError') return;
      console.error('Failed to load archive pages:', err);
    } finally {
      archiveLoadingAll = false;
      if (archiveViewActive && gen === galleryOpenGen && currentChat && currentChat.id === requestedChatId) {
        if (tree && !tree.querySelector('.archive-year')) {
          buildArchiveView(currentArchiveItems, activeArchiveDir());
        }
        if (activeTypes.size > 0) { _applyTypeFilter(); } else { _syncMonthHeaders(); }
        _syncArchiveStatPills();
        scheduleVisibleVideoExtraction();
      }
    }
  }

  document.querySelectorAll('.media-view-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.media-view-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      archiveViewActive = btn.dataset.view === 'archive';
      document.getElementById('media-gallery-grid').style.display = archiveViewActive ? 'none' : 'grid';
      document.getElementById('media-archive-view').classList.toggle('active', archiveViewActive);
      // if the active filter is excluded-types-only (e.g. links), those items don't exist in archive view — reset to default
      if (archiveViewActive && activeTypes.size > 0 && [...activeTypes].every(t => ARCHIVE_EXCLUDED_TYPES.has(t))) {
        activeTypes = new Set(defaultActiveTypes);
        isDefaultView = true;
      }
      if (archiveViewActive) {
        _syncArchiveStatPills();
        buildArchiveView(currentArchiveItems, activeArchiveDir());
        if (activeTypes.size > 0) { _applyTypeFilter(); } else { _syncMonthHeaders(); }
        scheduleVisibleVideoExtraction();
        if (!archiveAllLoaded) {
          _loadAllArchivePages();
        }
      } else {
        if (currentGalleryStats) {
          _hydrateStatPills(currentGalleryStats);
        } else {
          _renderSkeletonStatPills();
        }
        const grid = document.getElementById('media-gallery-grid');
        if (activeTypes.size === 0 && !allMediaStreamLoaded) {
          if (grid) {
            resetGalleryScrollState(grid);
            grid.innerHTML = `<div class="gallery-filter-loading"><span class="gallery-filter-spinner"></span><span>${esc(t('gallery.loading_items'))}</span></div>`;
            if (gallerySentinel) {
              grid.appendChild(gallerySentinel);
              galleryObserver?.observe(gallerySentinel);
            }
          }
          currentGalleryItems = [];
          galleryAllLoaded = false;
          typesAllLoaded.delete('all');
          const gen = ++galleryBackfillGen;
          _setStatPillsLoading(true);
          _loadGalleryPage(null).then(() => {
            if (gen !== galleryBackfillGen || !document.getElementById('media-gallery').classList.contains('open')) return;
            allMediaStreamLoaded = true;
            streamHasFilteredTail = false;
            _syncMonthHeaders();
            _syncGalleryNotices();
            scheduleVisibleVideoExtraction();
          });
        } else if (grid && !grid.querySelector('.gallery-item') && currentGalleryItems.length > 0) {
          _insertGalleryGridBatch(grid, currentGalleryItems);
          _applyTypeFilter();
          _syncMonthHeaders();
          _syncGalleryNotices();
          scheduleVisibleVideoExtraction();
        } else {
          _checkGalleryLoadMore();
        }
      }
    });
  });

  document.querySelectorAll('.archive-tab').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.archive-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _syncArchiveStatPills();
      buildArchiveView(currentArchiveItems, btn.dataset.dir);
      if (activeTypes.size > 0) { _applyTypeFilter(); } else { _syncMonthHeaders(); }
      scheduleVisibleVideoExtraction();
      if (!archiveAllLoaded) {
        _loadAllArchivePages();
      }
    });
  });

  document.getElementById('archive-expand-all').addEventListener('click', () => {
    document.querySelectorAll('.archive-year').forEach(el => {
      el.classList.add('open');
      el.querySelector('.archive-year-header')?.setAttribute('aria-expanded', 'true');
      if (!el._populated) {
        _populateArchiveYear(el);
      }
    });
    _syncMonthHeaders();
    scheduleVisibleVideoExtraction();
  });
  document.getElementById('archive-collapse-all').addEventListener('click', () => {
    document.querySelectorAll('.archive-year').forEach(el => {
      el.classList.remove('open');
      el.querySelector('.archive-year-header')?.setAttribute('aria-expanded', 'false');
    });
  });

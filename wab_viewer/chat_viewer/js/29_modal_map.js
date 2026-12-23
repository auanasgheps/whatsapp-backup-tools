// ---- map provider chooser modal ------------------------------------------
  let activeMapTrigger = null;

  function openMapChooser(locData, triggerEl) {
    activeMapTrigger = triggerEl;
    const modal = document.getElementById('map-chooser-modal');
    if (!modal) return;

    const lat = Number(locData.latitude);
    const lng = Number(locData.longitude);
    if (isNaN(lat) || isNaN(lng)) return;

    const titleEl = document.getElementById('map-chooser-title');
    const subtitleEl = document.getElementById('map-chooser-subtitle');
    const copyTextEl = document.getElementById('map-copy-coords-text');
    const copyBtn = document.getElementById('map-copy-coords-btn');

    const formattedCoords = formatCoordinates(lat, lng);
    const placeName = locData.name ? locData.name.trim() : '';
    const address = locData.address ? locData.address.trim() : '';

    if (titleEl) {
      titleEl.textContent = placeName || t(locData.isLive ? 'msg.live_location' : 'msg.shared_location');
    }
    if (subtitleEl) {
      subtitleEl.textContent = address ? (address + ' · ' + formattedCoords) : formattedCoords;
    }

    // 1. Google Maps: embedded exact coordinates
    const gmapsBtn = document.getElementById('map-provider-google');
    if (gmapsBtn) {
      gmapsBtn.href = 'https://www.google.com/maps/search/?api=1&query=' + lat + ',' + lng;
    }

    // 2. Bing Maps: centers view (cp), sets street zoom (lvl=16), drops named pushpin (sp=point.lat_lng_Name)
    const bingBtn = document.getElementById('map-provider-bing');
    if (bingBtn) {
      const pinLabel = placeName || address || t('media.location');
      bingBtn.href = 'https://www.bing.com/maps?cp=' + lat + '~' + lng + '&lvl=16&sp=point.' + lat + '_' + lng + '_' + encodeURIComponent(pinLabel);
    }

    // 3. OpenStreetMap: sets marker pin (mlat/mlon) and centers map (#map=16/lat/lng)
    const osmBtn = document.getElementById('map-provider-osm');
    if (osmBtn) {
      osmBtn.href = 'https://www.openstreetmap.org/?mlat=' + lat + '&mlon=' + lng + '#map=16/' + lat + '/' + lng;
    }

    // Copy Coordinates button
    if (copyBtn && copyTextEl) {
      const coordsLabel = t('maps.copy_coords_val', { lat: lat.toFixed(4), lng: lng.toFixed(4) });
      copyBtn.classList.remove('copied');
      copyTextEl.textContent = coordsLabel;
      copyBtn.onclick = (e) => {
        e.preventDefault();
        const rawCoords = lat + ', ' + lng;
        navigator.clipboard.writeText(rawCoords).then(() => {
          copyBtn.classList.add('copied');
          copyTextEl.textContent = t('maps.copied');
          setTimeout(() => {
            copyBtn.classList.remove('copied');
            copyTextEl.textContent = coordsLabel;
          }, 2000);
        }).catch(() => {});
      };
    }

    modal.classList.add('open');
    setTimeout(() => {
      gmapsBtn?.focus();
    }, 50);
  }

  function closeMapChooser() {
    const modal = document.getElementById('map-chooser-modal');
    if (!modal || !modal.classList.contains('open')) return;
    modal.classList.remove('open');
    if (activeMapTrigger && typeof activeMapTrigger.focus === 'function') {
      activeMapTrigger.focus();
    }
    activeMapTrigger = null;
  }

  const mapModal = document.getElementById('map-chooser-modal');
  if (mapModal) {
    document.getElementById('map-chooser-close')?.addEventListener('click', closeMapChooser);
    mapModal.addEventListener('click', (e) => {
      if (e.target === mapModal) closeMapChooser();
    });
    mapModal.querySelectorAll('.map-provider-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        setTimeout(closeMapChooser, 150);
      });
    });
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      // 1. Lightbox takes highest priority
      const lb = document.getElementById('img-lightbox');
      if (lb) {
        _closeLb();
        e.preventDefault();
        return;
      }

      // 2. Message details popup
      const detailsPopup = document.getElementById('msg-details-popup');
      if (detailsPopup && detailsPopup.classList.contains('visible')) {
        hideMsgDetails();
        e.preventDefault();
        return;
      }

      // 3. Slide-over drawers (close one active drawer at a time)
      const starredDrawer = document.getElementById('chat-starred-drawer');
      if (starredDrawer && starredDrawer.classList.contains('open')) {
        closeChatStarred();
        e.preventDefault();
        return;
      }
      const infoPanel = document.getElementById('chat-info-panel');
      if (infoPanel && infoPanel.classList.contains('open')) {
        closeChatInfo();
        e.preventDefault();
        return;
      }
      const mediaGallery = document.getElementById('media-gallery');
      if (mediaGallery && mediaGallery.classList.contains('open')) {
        closeMediaGallery();
        e.preventDefault();
        return;
      }

      // 4. Modals (Map chooser, Settings)
      const mapModal = document.getElementById('map-chooser-modal');
      if (mapModal && mapModal.classList.contains('open')) {
        closeMapChooser();
        e.preventDefault();
        return;
      }
      const settingsModal = document.getElementById('settings-modal');
      if (settingsModal && settingsModal.classList.contains('open')) {
        closeSettings();
        e.preventDefault();
        return;
      }
      const contactsConfirmModal = document.getElementById('contacts-confirm-modal');
      if (contactsConfirmModal && contactsConfirmModal.style.display === 'flex') {
        if (typeof _closeConfirmModal === 'function') _closeConfirmModal();
        e.preventDefault();
        return;
      }
      const contactsImportModal = document.getElementById('contacts-import-modal');
      if (contactsImportModal && contactsImportModal.style.display === 'flex') {
        if (typeof _closeImportModal === 'function') _closeImportModal();
        e.preventDefault();
        return;
      }

      // 5. In-chat search input or bar
      const chatSearchInput = document.getElementById('chat-search-input');
      if (chatSearchInput && document.activeElement === chatSearchInput) {
        chatSearchInput.value = '';
        chatSearchInput.blur();
        e.preventDefault();
        return;
      }

      // 6. Phone layout: back from the open chat or call to the list (the sidebar search is hidden behind it)
      if (typeof phoneLayout !== 'undefined' && phoneLayout.matches && document.body.classList.contains('pane-open')) {
        closeDetailPane();
        e.preventDefault();
        return;
      }

      // 7. Global sidebar search input
      const searchInput = document.getElementById('search-input');
      if (searchInput && (document.activeElement === searchInput || searchInput.value)) {
        clearActiveSidebarSearch();
        searchInput.blur();
        e.preventDefault();
        return;
      }
      return;
    }

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      const settingsModal = document.getElementById('settings-modal');
      const mapModalEl = document.getElementById('map-chooser-modal');
      if ((settingsModal && settingsModal.classList.contains('open'))
          || (mapModalEl && mapModalEl.classList.contains('open'))) {
        return;
      }
      e.preventDefault();
      if (typeof phoneLayout !== 'undefined' && phoneLayout.matches) closeDetailPane();
      const searchInput = document.getElementById('search-input');
      if (searchInput) {
        searchInput.focus();
        searchInput.select();
      }
      return;
    }

    if (e.key === '/') {
      const settingsModal = document.getElementById('settings-modal');
      const mapModalEl = document.getElementById('map-chooser-modal');
      if ((settingsModal && settingsModal.classList.contains('open'))
          || (mapModalEl && mapModalEl.classList.contains('open'))) {
        return;
      }
      const tag = document.activeElement ? document.activeElement.tagName.toLowerCase() : '';
      const isEditable = document.activeElement && (document.activeElement.isContentEditable || tag === 'input' || tag === 'textarea' || tag === 'select');
      if (!isEditable) {
        e.preventDefault();
        if (typeof phoneLayout !== 'undefined' && phoneLayout.matches) closeDetailPane();
        const searchInput = document.getElementById('search-input');
        if (searchInput) {
          searchInput.focus();
          searchInput.select();
        }
      }
    }
  });

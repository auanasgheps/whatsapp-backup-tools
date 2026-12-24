---
title: WhatsApp Backup Tools | Free Offline Viewer & Archiver
description: Free, open-source WhatsApp backup viewer and media archiver for Android & iOS. Browse chats offline in a WhatsApp Web-style UI and organize media locally.
hide:
  - navigation
  - toc
---

<div class="wab-hero" markdown="0">
  <img class="wab-hero__logo" src="assets/icon.svg" alt="WhatsApp Backup Tools logo" width="84" height="84">
  <h1 class="wab-hero__title">Like WhatsApp Web, for your local archive.</h1>
  <p class="wab-hero__subtitle">
    Free, open-source tools to archive WhatsApp backups from Android and iOS, and browse years
    of chats offline in a polished web UI. 100% private, zero cloud.
  </p>
  <div class="wab-badges">
    <span class="wab-badge">Free &amp; Open Source (GPL-3.0)</span>
    <span class="wab-badge">100% Local &amp; Private</span>
    <span class="wab-badge">Android &amp; iOS</span>
    <span class="wab-badge">Windows · macOS · Linux</span>
    <span class="wab-badge">Python 3.11+ · Docker</span>
  </div>
  <div class="wab-hero__actions">
    <a class="wab-btn wab-btn--primary" href="prerequisites/">Get Started</a>
    <a class="wab-btn wab-btn--secondary" href="archiver/">Read the Docs</a>
    <a class="wab-btn wab-btn--secondary" href="https://github.com/auanasgheps/whatsapp-backup-tools" target="_blank" rel="noopener">View on GitHub</a>
  </div>
  <div class="wab-screenshot-frame">
    <img src="images/viewer_dark_1_shots_so.png" alt="WhatsApp Backup Viewer running locally in dark mode">
  </div>
</div>

!!! success "Free, open source, and 100% local: no paywalls, no cloud accounts, no telemetry"
    `wab-archiver` only reads from your backup source and `wab-viewer` reads your local archive.
    Your original WhatsApp backup stays untouched.

<div class="wab-section-heading" markdown="0">
  <h2>Everything you expect from WhatsApp, and more</h2>
  <p>A polished, feature-packed offline experience built to keep years of history readable and portable.</p>
</div>

<div class="wab-features" markdown="0">
  <div class="wab-feature">
    <h3 class="wab-feature__title">Authentic Web UI</h3>
    <p class="wab-feature__body">Dark &amp; light themes, Communities, replies, reactions, polls, call logs, and contact avatars.</p>
  </div>
  <div class="wab-feature">
    <h3 class="wab-feature__title">Instant Full-Text Search</h3>
    <p class="wab-feature__body">Find any message across years of chat history in milliseconds, completely offline.</p>
  </div>
  <div class="wab-feature">
    <h3 class="wab-feature__title">Preserve Deleted Messages</h3>
    <p class="wab-feature__body">Keep deleted messages and edit history safe across incremental backup cycles.</p>
  </div>
  <div class="wab-feature">
    <h3 class="wab-feature__title">Offline Voice Transcription</h3>
    <p class="wab-feature__body">Turn voice notes into searchable text locally using built-in on-device AI.</p>
  </div>
  <div class="wab-feature">
    <h3 class="wab-feature__title">Clean Media Folders</h3>
    <p class="wab-feature__body">Photos, videos, and docs sorted by contact or group with original dates, ready for Immich, Google Photos, or Apple Photos.</p>
  </div>
  <div class="wab-feature">
    <h3 class="wab-feature__title">Portable Exports &amp; Cleanup</h3>
    <p class="wab-feature__body">Export chats to Markdown or standalone HTML/ZIP, and safely reclaim Android phone storage.</p>
  </div>
</div>

<div class="wab-section-heading" markdown="0">
  <h2>Four focused tools, one local archive</h2>
  <p>Run them individually or together to keep years of chats and media safe, searchable, and portable.</p>
</div>

<div class="wab-grid" markdown="0">
  <div class="wab-card">
    <div class="wab-card__tag">wab-archiver</div>
    <h3 class="wab-card__title">WhatsApp Backup Archiver</h3>
    <p class="wab-card__body">
      Sorts Android and iOS media into clean <code>Contacts/</code> and <code>Groups/</code> folders
      by year and direction, preserving original timestamps, optional EXIF metadata, and deleted
      messages across incremental backup cycles.
    </p>
    <a class="wab-card__link" href="archiver/">Archiver Guide &rarr;</a>
  </div>
  <div class="wab-card">
    <div class="wab-card__tag">wab-viewer</div>
    <h3 class="wab-card__title">WhatsApp Backup Viewer</h3>
    <p class="wab-card__body">
      Browse, search, and export your archived chats in a responsive local web UI with dark/light
      themes, Communities, call history, interactive polls, offline AI voice transcription, and
      Markdown or HTML/ZIP export.
    </p>
    <a class="wab-card__link" href="viewer/">Viewer Guide &rarr;</a>
  </div>
  <div class="wab-card">
    <div class="wab-card__tag">wab-sweeper</div>
    <h3 class="wab-card__title">WhatsApp Backup Sweeper</h3>
    <p class="wab-card__body">
      Safely reclaim storage on your Android phone by removing media only after verifying it exists
      in your archive with a matching content hash. Dry-run by default with undo support.
    </p>
    <a class="wab-card__link" href="sweeper/">Sweeper Guide &rarr;</a>
  </div>
  <div class="wab-card">
    <div class="wab-card__tag">wab-helper</div>
    <h3 class="wab-card__title">WhatsApp Backup Helper</h3>
    <p class="wab-card__body">
      Lightweight desktop utilities for exporting WhatsApp Web avatars and profile metadata, plus
      downloading end-to-end encrypted iOS backups from iCloud Drive on macOS.
    </p>
    <a class="wab-card__link" href="helper/">Helper Guide &rarr;</a>
  </div>
</div>

## Quick Start

=== "pip (Recommended)"

    ```bash
    pip install whatsapp-backup-tools
    ```

    Then run the archiver against your Android or iOS backup and launch the local viewer:

    ```bash
    # Android (ADB or local folder)
    wab-archiver --output /path/to/archive

    # Start the local web UI
    wab-viewer --archive /path/to/archive
    ```

=== "Docker"

    ```bash
    docker pull ghcr.io/auanasgheps/whatsapp-backup-tools:latest
    ```

    See the [Docker Deployment Guide](docker.md) for `docker-compose.yml` examples, volume mounts,
    and reverse-proxy sub-path configuration.

## See It in Action

<div class="wab-showcase" markdown="0">
  <div class="wab-screenshot-frame">
    <img src="images/archive-structure.png" alt="Clean folder hierarchy created by WhatsApp Backup Archiver">
  </div>
  <div>
    <h3>Clean, human-readable folders</h3>
    <p>
      Every photo, video, voice note, and document is organized into <code>Contacts/</code> and
      <code>Groups/</code> with original dates preserved, ready for Google Photos, Immich, Apple
      Photos, or any file browser.
    </p>
    <a class="wab-card__link" href="archiver/">Explore Archiver features &rarr;</a>
  </div>
</div>

<div class="wab-showcase" markdown="0">
  <div>
    <h3>Fast, faithful offline chat viewer</h3>
    <p>
      Search years of history in milliseconds, replay voice notes with waveforms, inspect edit
      history and deleted messages, view call logs, and export conversations cleanly as Markdown or
      self-contained HTML/ZIP.
    </p>
    <a class="wab-card__link" href="viewer/">Explore Viewer features &rarr;</a>
  </div>
  <div class="wab-screenshot-frame">
    <img src="images/group-demo-1.webp" alt="WhatsApp Backup Viewer demo showing group chat navigation">
  </div>
</div>

## Frequently Asked Questions

??? question "Is WhatsApp Backup Tools really free and open source?"
    Yes. Unlike closed-source, paid WhatsApp extractors from opaque vendors, the entire suite
    (Archiver, Viewer, Sweeper, and Helper) is 100% free and open source under the GPL-3.0
    license. Every line of code is inspectable on GitHub, with no trial limits, paywalls, or
    subscriptions.

??? question "Does it transfer WhatsApp chats between iOS and Android?"
    No. Unlike commercial phone-to-phone migration tools, WhatsApp Backup Tools is built
    specifically for **archiving, browsing, searching, and exporting** your Android and iOS
    backups locally. It does not transfer live chats between devices.

??? question "Which Android and iOS WhatsApp backups are supported?"
    **Android:** Unencrypted `msgstore.db` databases, encrypted `.crypt14` and `.crypt15` local
    backups (with your 64-digit E2E key or `key` file), and direct USB extraction via ADB.

    **iOS:** Unencrypted or encrypted iTunes/Finder local backups (`ChatStorage.sqlite`), direct
    folder backups, and end-to-end encrypted iCloud Drive backups via `wab-helper` on macOS.

??? question "Does any of my data leave my computer?"
    Never. Every tool runs 100% locally on your own machine, including full-text search and offline
    AI voice note transcription. No cloud accounts, no remote servers, and no telemetry.

??? question "How is this different from WhatsApp's built-in chat export?"
    WhatsApp's built-in export creates flat `.txt` files capped at 40,000 messages without media
    (10,000 with media). WhatsApp Backup Tools preserves your entire history (chats, media,
    reactions, replies, polls, Communities, call logs, and even deleted messages across incremental
    cycles) and lets you browse everything in a fast WhatsApp Web-style viewer.

??? question "Can I self-host the viewer on a NAS or home server?"
    Yes. Official multi-arch Docker images are published on GitHub Container Registry (`ghcr.io`)
    with `docker-compose.yml` examples and reverse-proxy support. See the
    [Docker Deployment Guide](docker.md).

<div class="wab-cta-box" markdown="0">
  <h2>Ready to back up your chats?</h2>
  <p>Follow the setup guide for your platform to create your first verified local archive.</p>
  <div class="wab-hero__actions" style="margin-bottom: 0;">
    <a class="wab-btn wab-btn--primary" href="archiver/setup-android/">Android Setup</a>
    <a class="wab-btn wab-btn--secondary" href="archiver/setup-ios/">iOS Setup</a>
    <a class="wab-btn wab-btn--secondary" href="release-notes/">What's New</a>
  </div>
</div>

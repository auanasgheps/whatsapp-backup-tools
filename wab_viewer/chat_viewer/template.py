# HTML template for the WhatsApp chat viewer web UI.

from pathlib import Path

_PICO_CSS = (Path(__file__).parent / "pico.min.css").read_text(encoding="utf-8")
# Strip @charset — invalid inside @layer
_PICO_CSS = _PICO_CSS.replace('@charset "UTF-8";', "", 1)

HTML_TEMPLATE = (
    r"""
<!DOCTYPE html>
<html lang="{{ lang | default('en') }}" data-theme="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta id="meta-color-scheme" name="color-scheme" content="dark">
  <title>{{ t('app.page_title') if t is defined else 'WhatsApp Backup Tools' }}</title>
  <link rel="icon" type="image/svg+xml" href="{{ base_path }}/static/favicon.svg">
  <style>"""
    + _PICO_CSS
    + r"""</style>
  <link rel="stylesheet" href="{{ base_path }}/static/app.css?v={{ version }}">
</head>
<body>
<div id="app">
  {% if schema_alert %}
  <div id="schema-alert-banner" class="schema-alert-banner">
    <div class="schema-alert-content">
      <span class="schema-alert-icon">⚠️</span>
      <div class="schema-alert-text">
        {% if schema_alert.is_legacy %}
        <strong>{{ t('schema_alert.legacy_title') if t is defined else 'Legacy WhatsApp Database Detected:' }}</strong>
        {{ schema_alert.summary }}. {{ t('schema_alert.legacy_body') if t is defined else 'Only modern WhatsApp database backups (Android 2019+ and modern iOS) are supported.' }}
        {% else %}
        <strong>{{ t('schema_alert.incompat_title') if t is defined else 'Unsupported WhatsApp Backup Format:' }}</strong>
        {{ schema_alert.summary }}. {{ t('schema_alert.incompat_body') if t is defined else 'Chats could not be read. Please check for updates:' }} <code>pip install --upgrade whatsapp-backup-tools</code>
        {% endif %}
      </div>
      {% if schema_alert.issue_url %}
      <a href="{{ schema_alert.issue_url }}" target="_blank" rel="noopener noreferrer" class="schema-alert-btn">
        {% if schema_alert.is_legacy %}{{ t('schema_alert.request_support') if t is defined else 'Request Support on GitHub' }}{% else %}{{ t('schema_alert.report_issue') if t is defined else 'Report Issue on GitHub' }}{% endif %}
      </a>
      {% endif %}
    </div>
  </div>
  {% endif %}
  <div id="header">
    <div id="header-brand">
      <h1 data-i18n="app.title">WhatsApp Backup Viewer</h1>
      <span class="subtitle">{{ output_root }}{% if platform_name %} • <span class="platform-badge">{{ platform_name }}</span>{% endif %}</span>
    </div>
    <div id="header-actions">
      <button id="contacts-mgmt-btn" title="Contacts" aria-label="Contacts" data-i18n-title="nav.contacts" data-i18n-aria="nav.contacts">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
        <span class="contacts-btn-label" data-i18n="nav.contacts">Contacts</span>
      </button>
      <button id="global-stats-btn" title="Statistics" aria-label="Statistics" data-i18n-title="nav.statistics" data-i18n-aria="nav.statistics">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
        <span class="stats-btn-label" data-i18n="nav.statistics">Statistics</span>
      </button>
      <button id="settings-btn" title="Settings" aria-label="Settings" data-i18n-title="nav.settings" data-i18n-aria="nav.settings">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
        <span class="settings-btn-label" data-i18n="nav.settings">Settings</span>
      </button>
    </div>
  </div>

  <div id="body">
    <div id="sidebar">
      <div id="search-box">
        <input id="search-input" type="search" placeholder="Search messages &amp; chats…" data-i18n-placeholder="sidebar.search_chats_placeholder" autocomplete="off">
        <button id="search-clear" title="Clear search" aria-label="Clear search" data-i18n-title="sidebar.clear_search" data-i18n-aria="sidebar.clear_search" style="display:none;">&#10005;</button>
      </div>
      <div id="sidebar-filters">
        <button class="filter-btn active" data-filter="all" data-i18n="sidebar.filter_all">All</button>
        <button class="filter-btn" data-filter="contact" data-i18n="sidebar.filter_chats">Chats</button>
        <button class="filter-btn" data-filter="group" data-i18n="sidebar.filter_groups">Groups</button>
        {% if not is_preserved_only_mode %}
        <button class="filter-btn" data-filter="communities" data-i18n="sidebar.filter_communities" style="display:none;">Communities</button>
        <button class="filter-btn" data-filter="unread" data-i18n="sidebar.filter_unread">Unread</button>
        {% endif %}
      </div>
      <div id="search-results"></div>
      <div id="chat-list"></div>
      {% if not is_preserved_only_mode %}
      <nav id="sidebar-bottom-bar" role="tablist" aria-label="Main Navigation" data-i18n-aria="nav.main_aria">
        <button id="tab-btn-chats" class="tab-btn active" role="tab" aria-selected="true" tabindex="0" data-tab="chats" title="Chats" data-i18n-title="nav.chats">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          <span data-i18n="nav.chats">Chats</span>
        </button>
        <button id="tab-btn-calls" class="tab-btn" role="tab" aria-selected="false" tabindex="-1" data-tab="calls" title="Calls" data-i18n-title="nav.calls">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>
          <span data-i18n="nav.calls">Calls</span>
        </button>
        <button id="tab-btn-starred" class="tab-btn" role="tab" aria-selected="false" tabindex="-1" data-tab="starred" title="Starred" data-i18n-title="nav.starred">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
          <span data-i18n="nav.starred">Starred</span>
        </button>
        <button id="tab-btn-archived" class="tab-btn" role="tab" aria-selected="false" tabindex="-1" data-tab="archived" title="Archived" data-i18n-title="nav.archived">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>
          <span data-i18n="nav.archived">Archived</span>
        </button>
      </nav>
      {% endif %}
    </div>

    <div id="chat-pane">
      <div id="chat-header" style="display:none;">
        <button id="chat-back-btn" class="pane-back-btn" type="button" title="Back" aria-label="Back" data-i18n-title="common.back" data-i18n-aria="common.back"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg></button>
        <div id="chat-header-info" tabindex="0" title="Click to view chat info" aria-label="Chat details" data-i18n-title="chat.header_info_title" data-i18n-aria="chat.header_info_aria">
          <div id="chat-header-avatar" class="chat-header-avatar" aria-hidden="true"></div>
          <div class="chat-header-meta">
            <div class="chat-header-title-wrap">
              <h2 id="chat-title"></h2>
              <span id="chat-header-business-badge" class="chat-business-badge" style="display:none;" data-i18n-title="chat.business_badge_title">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="7" width="20" height="14" rx="2"/><path d="M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/></svg>
                <span data-i18n="chat.business_badge">Business</span>
              </span>
              <span id="chat-header-community-badge" class="chat-community-badge" style="display:none;" data-i18n-title="communities.announcements">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11l18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/></svg>
                <span data-i18n="communities.announcements">Announcements</span>
              </span>
              <span class="chat-header-arrow" aria-hidden="true">›</span>
            </div>
            <div id="chat-subtitle" class="chat-header-subtitle"></div>
          </div>
        </div>
        <div id="chat-toolbar">
          <button id="vt-toolbar-pill" type="button" class="vt-toolbar-pill" style="display:none;" title="Voice transcription" aria-label="Voice transcription" data-i18n-title="vt.drawer_title" data-i18n-aria="vt.drawer_title">
            <span class="vt-toolbar-ring-wrap" aria-hidden="true">
              <svg class="vt-toolbar-ring" width="20" height="20" viewBox="0 0 24 24">
                <circle class="vt-toolbar-ring-bg" cx="12" cy="12" r="9.5"/>
                <circle id="vt-toolbar-ring-arc" class="vt-toolbar-ring-arc" cx="12" cy="12" r="9.5" stroke-dasharray="59.69" stroke-dashoffset="59.69"/>
              </svg>
              <svg class="vt-toolbar-ring-icon" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                <rect x="2" y="4" width="20" height="16" rx="2"/>
                <path d="M7 10h4"/><path d="M15 10h2"/>
                <path d="M7 14h2"/><path d="M13 14h4"/>
              </svg>
            </span>
            <span id="vt-toolbar-pill-pct" class="vt-toolbar-pill-pct">0%</span>
          </button>
          <button id="toolbar-toggle" class="chat-toolbar-btn" title="Search &amp; date" aria-label="Search in chat" data-i18n-title="chat.search_and_date" data-i18n-aria="chat.search_in_chat_aria">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="11" cy="11" r="8"/>
              <line x1="21" y1="21" x2="16.65" y2="16.65"/>
            </svg>
          </button>
          <button id="media-btn" class="chat-toolbar-btn" title="Media" aria-label="Media gallery" data-i18n-title="chat.media" data-i18n-aria="chat.media_gallery_aria">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M18 22H4a2 2 0 0 1-2-2V6"/>
              <path d="m22 13-1.296-1.296a2.41 2.41 0 0 0-3.408 0L11 18"/>
              <circle cx="12" cy="8" r="2"/>
              <rect width="16" height="16" x="6" y="2" rx="2"/>
            </svg>
          </button>
          <div id="chat-menu-container" class="chat-menu-container">
            <button id="chat-menu-btn" class="chat-toolbar-btn" title="Menu" aria-label="Chat options" data-i18n-title="chat.menu" data-i18n-aria="chat.chat_options_aria" aria-haspopup="true" aria-expanded="false">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <circle cx="12" cy="5" r="1.75"/>
                <circle cx="12" cy="12" r="1.75"/>
                <circle cx="12" cy="19" r="1.75"/>
              </svg>
            </button>
            <div id="chat-menu-dropdown" class="chat-menu-dropdown" role="menu" aria-label="Chat options" data-i18n-aria="chat.chat_options_aria" style="display:none;">
              <button id="chat-starred-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>
                </svg>
                <span class="chat-menu-item-text" data-i18n="chat.starred_messages">Starred messages</span>
                <span id="chat-starred-badge" class="chat-menu-badge" style="display:none;"></span>
              </button>
              <button id="chat-stats-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <line x1="18" y1="20" x2="18" y2="10"/>
                  <line x1="12" y1="20" x2="12" y2="4"/>
                  <line x1="6" y1="20" x2="6" y2="14"/>
                </svg>
                <span class="chat-menu-item-text" data-i18n="chat.chat_statistics">Chat statistics</span>
              </button>
              <button id="chat-transcription-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="2" y="4" width="20" height="16" rx="2"/>
                  <path d="M7 10h4"/>
                  <path d="M15 10h2"/>
                  <path d="M7 14h2"/>
                  <path d="M13 14h4"/>
                </svg>
                <span class="chat-menu-item-text" data-i18n="vt.menu_item">Voice transcription</span>
              </button>
              {% if not is_preserved_only_mode %}
              <button id="chat-import-zip-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                  <polyline points="17 8 12 3 7 8"/>
                  <line x1="12" y1="3" x2="12" y2="15"/>
                </svg>
                <span class="chat-menu-item-text" data-i18n="export_import.chat_menu_import">Import history (.zip)</span>
              </button>
              {% endif %}
              <button id="chat-export-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                  <polyline points="7 10 12 15 17 10"/>
                  <line x1="12" y1="15" x2="12" y2="3"/>
                </svg>
                <span class="chat-menu-item-text" data-i18n="chat.export_chat">Export chat</span>
              </button>
              <button id="chat-info-btn" class="chat-menu-item" role="menuitem" tabindex="-1">
                <svg class="chat-menu-item-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <circle cx="12" cy="12" r="10"/>
                  <line x1="12" y1="16" x2="12" y2="12"/>
                  <line x1="12" y1="8" x2="12.01" y2="8"/>
                </svg>
                <span id="chat-info-menu-label" class="chat-menu-item-text" data-i18n="chat.chat_info">Chat info</span>
              </button>
            </div>
          </div>
        </div>
        <div id="toolbar-expanded">
          <div id="chat-search-wrap">
            <input id="chat-search-input" type="search" placeholder="Find in chat…" data-i18n-placeholder="chat.find_in_chat_placeholder" autocomplete="off">
            <button id="chat-search-clear" title="Clear search" data-i18n-title="sidebar.clear_search">&#10005;</button>
          </div>
          <div id="chat-search-nav" style="display:none;">
            <button class="nav-btn" id="search-prev" title="Previous" data-i18n-title="common.previous">&#8679;</button>
            <span id="chat-search-count"></span>
            <button class="nav-btn" id="search-next" title="Next" data-i18n-title="common.next">&#8681;</button>
          </div>
          <div id="date-group">
            <input id="date-picker-input" type="date" title="Jump to date" data-i18n-title="chat.jump_to_date">
            <button id="date-go-btn" data-i18n="common.go">Go</button>
            <button id="date-clear-btn" data-i18n="common.clear">Clear</button>
          </div>
        </div>
      </div>
      <div id="pinned-banner" class="pinned-banner-strip" role="region" aria-label="Pinned message" data-i18n-aria="pinned.banner_aria" style="display:none;">
        <div class="pinned-banner-content" tabindex="0" title="Jump to pinned message" data-i18n-title="pinned.jump_title">
          <span class="pinned-banner-icon" aria-hidden="true">📌</span>
          <div class="pinned-banner-text-wrap">
            <span id="pinned-banner-author" class="pinned-banner-author" data-i18n="pinned.label">Pinned</span>
            <span id="pinned-banner-snippet" class="pinned-banner-snippet"></span>
          </div>
        </div>
        <div class="pinned-banner-actions">
          <div id="pinned-banner-nav" class="pinned-banner-nav" style="display:none;">
            <button id="pinned-banner-prev" class="pinned-nav-btn" title="Previous pinned message" aria-label="Previous pinned message" data-i18n-title="pinned.prev_title" data-i18n-aria="pinned.prev_title">&#8249;</button>
            <span id="pinned-banner-count" class="pinned-banner-count">1 of 1</span>
            <button id="pinned-banner-next" class="pinned-nav-btn" title="Next pinned message" aria-label="Next pinned message" data-i18n-title="pinned.next_title" data-i18n-aria="pinned.next_title">&#8250;</button>
          </div>
          <button id="pinned-banner-dismiss" class="pinned-banner-dismiss" title="Dismiss pinned message" aria-label="Dismiss pinned message" data-i18n-title="pinned.dismiss_title" data-i18n-aria="pinned.dismiss_title">&#10005;</button>
        </div>
      </div>
      <div id="context-jump-banner" class="context-jump-banner" role="status" style="display:none;">
        <div class="context-jump-content">
          <span class="context-jump-icon" aria-hidden="true">⭐</span>
          <span id="context-jump-text" class="context-jump-text" data-i18n="chat.context_banner">Viewing message in context</span>
        </div>
        <button id="context-jump-switch-btn" class="context-jump-action-btn" data-i18n="chat.switch_to_chat_view">Switch to Chat View &#8599;</button>
      </div>
      <div id="message-scroll"></div>
      <button id="scroll-to-bottom" title="Jump to latest" data-i18n-title="chat.jump_to_latest">&#8627;</button>
      <div id="chat-jump-hud" class="chat-jump-hud" role="status" aria-live="polite">
        <span class="jump-hud-spinner"></span>
        <span id="chat-jump-hud-text" class="jump-hud-text" data-i18n="chat.jumping">Jumping to message…</span>
      </div>
      <div id="chat-page-hud" class="chat-page-hud" role="status" aria-live="polite">
        <span class="jump-hud-spinner" aria-hidden="true"></span>
        <span id="chat-page-hud-text" class="jump-hud-text" data-i18n="chat.loading_older">Loading older messages…</span>
      </div>
      <div id="empty-pane">
        <span id="empty-pane-text" data-i18n="sidebar.select_chat">Select a chat to browse messages</span>
        <button id="empty-pane-import-btn" type="button" class="contacts-btn empty-pane-import-btn">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          <span data-i18n="export_import.empty_cta">Import a WhatsApp export (.zip)</span>
        </button>
      </div>
      <div id="chat-loading">
        <div class="loading-spinner"></div>
        <span data-i18n="chat.loading">Loading chat…</span>
        <span id="chat-loading-count"></span>
      </div>

      <!-- Call Inspector Detail Card -->
      <div id="pane-call-inspector" class="call-inspector-pane" style="display:none;" role="region" aria-label="Call details" data-i18n-aria="details.call_details">
        <button id="call-back-btn" class="pane-back-btn" type="button" title="Back to calls" aria-label="Back to calls" data-i18n-title="calls.back_to_calls" data-i18n-aria="calls.back_to_calls"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg></button>
        <div class="call-inspector-card">
          <div class="call-inspect-header">
            <div id="call-inspect-avatar" class="call-inspect-avatar">AW</div>
            <div class="call-inspect-caller-info">
              <h3 id="call-inspect-name" class="call-inspect-name">Alice Whitman</h3>
              <p id="call-inspect-phone" class="call-inspect-phone">+1 (555) 234-5678</p>
            </div>
            <div id="call-inspect-badge" class="call-inspect-type-badge">
              <span id="call-inspect-badge-icon">📹</span>
              <span id="call-inspect-badge-label" data-i18n="calls.video_call">Video Call</span>
            </div>
          </div>
          <div class="call-inspect-details">
            <div class="call-inspect-row">
              <span class="call-inspect-label" data-i18n="calls.direction">Call Direction</span>
              <span id="call-inspect-dir" class="call-inspect-val">Incoming</span>
            </div>
            <div class="call-inspect-row">
              <span class="call-inspect-label" data-i18n="calls.timestamp">Timestamp</span>
              <span id="call-inspect-time" class="call-inspect-val">Today at 14:20:18</span>
            </div>
            <div class="call-inspect-row">
              <span class="call-inspect-label" data-i18n="calls.duration">Duration</span>
              <span id="call-inspect-duration" class="call-inspect-val font-mono">12 minutes, 45 seconds</span>
            </div>
            <div id="call-inspect-data-row" class="call-inspect-row" style="display:none;">
              <span class="call-inspect-label" data-i18n="calls.data_transferred">Data Transferred</span>
              <span id="call-inspect-data" class="call-inspect-val font-mono">84.2 MB</span>
            </div>
          </div>
          <div class="call-inspect-actions">
            <button id="call-inspect-jump-btn" class="call-inspect-jump-btn">
              <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
              <span data-i18n="calls.jump_to_moment">Jump to this Moment in Chat &#8599;</span>
            </button>
          </div>
        </div>
      </div>

      <!-- Global Statistics Pane -->
      <section id="pane-global-stats" class="stats-pane" style="display:none;" role="region" aria-label="Archive statistics" data-i18n-aria="stats.global_title">
        <div class="stats-pane-header">
          <div class="stats-pane-header-left">
            <button id="global-stats-back-btn" class="pane-back-btn stats-back-btn" type="button" title="Back" aria-label="Back" data-i18n-title="common.back" data-i18n-aria="common.back"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg></button>
            <div>
              <h2 class="stats-pane-title" data-i18n="stats.global_title">Archive Statistics</h2>
              <div id="global-stats-subtitle" class="stats-pane-subtitle"></div>
            </div>
          </div>
          <div class="stats-pane-actions">
            <label class="stats-toggle-label">
              <input type="checkbox" id="global-stats-archived-toggle" checked>
              <span data-i18n="stats.include_archived">Include archived</span>
            </label>
            <label class="stats-palette-control">
              <span class="stats-palette-label" data-i18n="settings.stats_palette">Statistics colors</span>
              <select id="global-stats-palette-select" class="stats-select stats-palette-select">
                <option value="default" data-i18n="settings.palette_default">Default</option>
                <option value="blue_orange" data-i18n="settings.palette_blue_orange">Blue &amp; Orange</option>
                <option value="teal_magenta" data-i18n="settings.palette_teal_magenta">Teal &amp; Magenta</option>
                <option value="violet_gold" data-i18n="settings.palette_violet_gold">Violet &amp; Gold</option>
                <option value="high_contrast" data-i18n="settings.palette_high_contrast">High Contrast</option>
              </select>
            </label>
            <div id="global-stats-sections-dropdown" class="stats-sections-dropdown">
              <button id="global-stats-sections-btn" class="stats-sections-btn" type="button" aria-expanded="false" aria-controls="global-stats-sections-menu">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <line x1="4" y1="6" x2="20" y2="6"></line>
                  <line x1="4" y1="12" x2="20" y2="12"></line>
                  <line x1="4" y1="18" x2="20" y2="18"></line>
                  <circle cx="9" cy="6" r="2" fill="currentColor"></circle>
                  <circle cx="15" cy="12" r="2" fill="currentColor"></circle>
                  <circle cx="11" cy="18" r="2" fill="currentColor"></circle>
                </svg>
                <span data-i18n="stats.sections_btn">Sections</span>
                <span id="global-stats-sections-badge" class="stats-sections-badge" style="display:none;"></span>
              </button>
              <div id="global-stats-sections-menu" class="stats-sections-menu" role="region" aria-label="Visible sections" data-i18n-aria="settings.global_stats_sections" style="display:none;">
                <div class="stats-sections-menu-header">
                  <span class="stats-sections-menu-title" data-i18n="settings.global_stats_sections">Global statistics sections</span>
                  <button type="button" id="global-stats-sections-show-all" class="stats-sections-reset-btn" data-i18n="stats.sections_show_all">Show all</button>
                </div>
                <div id="global-stats-sections-list" class="stats-sections-menu-list"></div>
              </div>
            </div>
            <button id="global-stats-close-btn" class="stats-close-btn" type="button" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
          </div>
        </div>
        <div id="global-stats-body" class="stats-pane-body"></div>
      </section>

      <!-- Per-Chat Statistics Pane -->
      <section id="pane-chat-stats" class="stats-pane" style="display:none;" role="region" aria-label="Chat statistics" data-i18n-aria="chat.chat_statistics">
        <div class="stats-pane-header">
          <div class="stats-pane-header-left">
            <button id="chat-stats-back-btn" class="stats-chat-back-btn" type="button" title="Back to chat" aria-label="Back to chat" data-i18n-title="stats.back_to_chat" data-i18n-aria="stats.back_to_chat"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg></button>
            <div>
              <h2 id="chat-stats-title" class="stats-pane-title" data-i18n="chat.chat_statistics">Chat statistics</h2>
              <div id="chat-stats-subtitle" class="stats-pane-subtitle"></div>
            </div>
          </div>
          <div class="stats-pane-actions">
            <label class="stats-palette-control">
              <span class="stats-palette-label" data-i18n="settings.stats_palette">Statistics colors</span>
              <select id="chat-stats-palette-select" class="stats-select stats-palette-select">
                <option value="default" data-i18n="settings.palette_default">Default</option>
                <option value="blue_orange" data-i18n="settings.palette_blue_orange">Blue &amp; Orange</option>
                <option value="teal_magenta" data-i18n="settings.palette_teal_magenta">Teal &amp; Magenta</option>
                <option value="violet_gold" data-i18n="settings.palette_violet_gold">Violet &amp; Gold</option>
                <option value="high_contrast" data-i18n="settings.palette_high_contrast">High Contrast</option>
              </select>
            </label>
            <button id="chat-stats-close-btn" class="stats-close-btn" type="button" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
          </div>
        </div>
        <div id="chat-stats-body" class="stats-pane-body"></div>
      </section>

      <!-- Contact Management Pane -->
      <section id="pane-contacts" class="stats-pane" style="display:none;" role="region" aria-label="Contacts" data-i18n-aria="nav.contacts">
        <div class="stats-pane-header">
          <div class="stats-pane-header-left">
            <button id="contacts-back-btn" class="pane-back-btn stats-back-btn" type="button" title="Back" aria-label="Back" data-i18n-title="common.back" data-i18n-aria="common.back"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg></button>
            <div>
              <h2 class="stats-pane-title" data-i18n="nav.contacts">Contacts</h2>
              <div id="contacts-pane-subtitle" class="stats-pane-subtitle"></div>
            </div>
          </div>
          <div class="stats-pane-actions">
            <button id="contacts-open-import-btn" type="button" class="contacts-btn is-primary" data-i18n="contacts.import_btn">Import (.vcf / .csv)</button>
            <button id="contacts-close-btn" class="stats-close-btn" type="button" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
          </div>
        </div>
        <div id="contacts-pane-body" class="stats-pane-body"></div>
      </section>

      <!-- In-Chat Starred Messages Flyout Drawer -->
      <aside id="chat-starred-drawer" class="chat-drawer" role="region" aria-label="Starred messages" data-i18n-aria="chat.starred_messages" style="display:none;">
        <div class="chat-drawer-header">
          <div class="chat-drawer-header-left">
            <svg class="chat-drawer-star-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
            <span class="chat-drawer-title" data-i18n="starred.title">Starred Messages</span>
            <span id="chat-starred-header-count" class="chat-drawer-count-badge">0</span>
          </div>
          <button id="chat-starred-close" class="chat-drawer-close-btn" title="Close starred messages" aria-label="Close starred messages" data-i18n-title="starred.close_aria" data-i18n-aria="starred.close_aria">&#10005;</button>
        </div>
        <div id="chat-starred-body" class="chat-drawer-body"></div>
      </aside>

      <!-- Contact / Chat Info Drawer -->
      <aside id="chat-info-panel" class="chat-drawer" role="region" aria-label="Chat info" data-i18n-aria="chat.chat_info" style="display:none;">
        <div class="chat-drawer-header">
          <div class="chat-drawer-header-left">
            <span id="chat-info-header-heading" class="chat-drawer-title" data-i18n="chat_info.title_contact">Contact Info</span>
          </div>
          <button id="chat-info-close" class="chat-drawer-close-btn" title="Close chat info" aria-label="Close chat info" data-i18n-title="chat_info.close_aria" data-i18n-aria="chat_info.close_aria">&#10005;</button>
        </div>
        <div id="chat-info-body" class="chat-drawer-body">
          <div id="chat-info-hero" class="chat-info-hero">
            <div id="chat-info-avatar" class="chat-info-avatar"></div>
            <h3 id="chat-info-title" class="chat-info-name"></h3>
            <p id="chat-info-phone" class="chat-info-phone"></p>
            <div id="chat-info-desc" class="chat-info-desc" style="display:none"></div>
          </div>
          <div id="chat-info-details" class="chat-info-details"></div>
        </div>
      </aside>

      <!-- Per-Chat Voice Transcription Drawer -->
      <aside id="chat-transcription-drawer" class="chat-drawer" role="region" aria-label="Voice transcription" data-i18n-aria="vt.drawer_title" style="display:none;">
        <div class="chat-drawer-header">
          <div class="chat-drawer-header-left">
            <span class="chat-drawer-title" data-i18n="vt.drawer_title">Voice Transcription</span>
          </div>
          <button id="chat-transcription-close" class="chat-drawer-close-btn" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
        </div>
        <div id="chat-transcription-body" class="chat-drawer-body vt-drawer-body">
          <div class="vt-drawer-section">
            <div class="vt-summary-grid" id="vt-drawer-summary">
              <div class="vt-summary-stat"><span class="vt-summary-val" id="vt-sum-done">0</span><span class="vt-summary-lbl" data-i18n="vt.sum_done">Transcribed</span></div>
              <div class="vt-summary-stat"><span class="vt-summary-val" id="vt-sum-pending">0</span><span class="vt-summary-lbl" data-i18n="vt.sum_pending">Pending</span></div>
              <div class="vt-summary-stat"><span class="vt-summary-val" id="vt-sum-missing">0</span><span class="vt-summary-lbl" data-i18n="vt.sum_missing">Not archived</span></div>
            </div>
            <div id="vt-drawer-coverage" class="vt-drawer-coverage" style="display:none;">
              <div class="vt-drawer-coverage-row">
                <span id="vt-drawer-coverage-text" class="vt-drawer-coverage-text"></span>
                <span id="vt-drawer-coverage-pct" class="vt-drawer-coverage-pct"></span>
              </div>
              <div id="vt-drawer-coverage-track" class="vt-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
                <div id="vt-drawer-coverage-fill" class="vt-progress-fill" style="width:0%"></div>
              </div>
            </div>
            <div id="vt-drawer-live-progress" class="vt-drawer-live-card" style="display:none;">
              <div class="vt-drawer-coverage-row">
                <span id="vt-drawer-live-text" class="vt-drawer-coverage-text"></span>
                <span id="vt-drawer-live-pct" class="vt-drawer-coverage-pct"></span>
              </div>
              <div id="vt-drawer-live-track" class="vt-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
                <div id="vt-drawer-live-fill" class="vt-progress-fill" style="width:0%"></div>
              </div>
              <div class="vt-drawer-live-controls">
                <button id="vt-drawer-pause-btn" type="button" class="pref-btn" data-i18n="vt.pause">Pause</button>
                <button id="vt-drawer-cancel-btn" type="button" class="pref-btn pref-btn-danger" data-i18n="common.cancel">Cancel</button>
              </div>
            </div>
            <div class="vt-drawer-actions">
              <button id="vt-batch-transcribe-btn" type="button" class="pref-btn vt-primary-btn" data-i18n="vt.transcribe_pending">Transcribe pending</button>
              <button id="vt-retry-failed-chat-btn" type="button" class="pref-btn" style="display:none;" data-i18n="vt.retry_failed">Retry failed</button>
              <button id="vt-batch-cleanup-btn" type="button" class="pref-btn" style="display:none;" data-i18n="vt.cleanup_existing">Summarize existing transcripts</button>
              <button id="vt-clear-chat-btn" type="button" class="pref-btn pref-btn-danger" data-i18n="vt.clear_chat">Clear transcribed text</button>
            </div>
            <div id="vt-drawer-unconfigured-note" class="vt-drawer-note" style="display:none;">
              <span data-i18n="vt.unconfigured_hint">Connect a local AI server in Settings to transcribe voice notes.</span>
              <button id="vt-drawer-open-settings" type="button" class="vt-link-btn" data-i18n="vt.open_settings">Open Settings →</button>
            </div>
          </div>
          <div class="vt-drawer-section" id="vt-chat-auto-transcribe-section">
            <label class="vt-toggle-row" id="vt-chat-auto-transcribe-row">
              <input type="checkbox" id="vt-chat-auto-transcribe">
              <span data-i18n="vt.auto_transcribe_chat">Keep chat transcribed automatically</span>
            </label>
            <div class="settings-hint" data-i18n="vt.auto_transcribe_chat_hint">Automatically transcribes new archived voice notes when future archives update this chat. Respects the transcription schedule window when enabled.</div>
            <div id="vt-drawer-schedule-note" class="vt-drawer-schedule-note" style="display:none;"></div>
          </div>
          <div class="vt-drawer-section" id="vt-chat-auto-cleanup-section">
            <label class="vt-toggle-row" id="vt-chat-auto-cleanup-row">
              <input type="checkbox" id="vt-chat-auto-cleanup">
              <span data-i18n="vt.auto_cleanup_chat">Auto-summarize transcripts</span>
            </label>
            <div class="settings-hint" data-i18n="vt.auto_cleanup_chat_hint">Automatically create a short summary for new voice transcripts in this chat</div>
          </div>
          <div class="vt-drawer-section">
            <label class="settings-label" for="vt-chat-language" data-i18n="vt.chat_language">Language for this chat</label>
            <select id="vt-chat-language" class="pref-select">
              <option value="" data-i18n="vt.inherit_global">Same as default</option>
              <option value="auto" data-i18n="vt.lang_auto">Auto detect</option>
              <option value="en">English (en)</option>
              <option value="de">Deutsch (de)</option>
              <option value="fr">Français (fr)</option>
              <option value="it">Italiano (it)</option>
              <option value="es">Español (es)</option>
              <option value="pt">Português (pt)</option>
              <option value="nl">Nederlands (nl)</option>
              <option value="pl">Polski (pl)</option>
              <option value="ru">Русский (ru)</option>
              <option value="uk">Українська (uk)</option>
              <option value="tr">Türkçe (tr)</option>
              <option value="ar">العربية (ar)</option>
              <option value="zh">中文 (zh)</option>
              <option value="ja">日本語 (ja)</option>
              <option value="ko">한국어 (ko)</option>
            </select>
          </div>
          <div class="vt-drawer-section">
            <label class="settings-label" for="vt-chat-prompt" data-i18n="vt.chat_prompt">Custom vocabulary (optional)</label>
            <div class="settings-hint" data-i18n="vt.prompt_hint">Comma-separated names, nicknames, or terms (e.g. Alice, Bob, abbreviations)</div>
            <textarea id="vt-chat-prompt" class="vt-textarea" rows="3" placeholder="Names, local slang, technical terms…" data-i18n-placeholder="vt.prompt_placeholder"></textarea>
          </div>
          <div class="vt-drawer-section">
            <label class="settings-label" for="vt-chat-replacements" data-i18n="vt.chat_replacements">Auto-corrections for this chat</label>
            <div class="settings-hint" data-i18n="vt.chat_replacements_hint">One per line: wrong -&gt; right (advanced: start with re: for patterns). Runs after your global rules.</div>
            <textarea id="vt-chat-replacements" class="vt-textarea" rows="3" placeholder="jon -&gt; John&#10;team -&gt; Team" data-i18n-placeholder="vt.replacements_placeholder"></textarea>
            <div class="vt-drawer-save-row">
              <button id="vt-chat-prefs-save" type="button" class="pref-btn vt-primary-btn" data-i18n="common.save">Save</button>
              <span id="vt-chat-prefs-status" class="vt-inline-status"></span>
            </div>
          </div>
        </div>
      </aside>

      <!-- Per-Chat Export Flyout Drawer -->
      <aside id="chat-export-drawer" class="chat-drawer" role="region" aria-label="Export Chat" data-i18n-aria="export.title" style="display:none;">
        <div class="chat-drawer-header">
          <div class="chat-drawer-header-left">
            <span id="export-drawer-title" class="chat-drawer-title" data-i18n="export.title">Export Chat</span>
          </div>
          <button id="export-drawer-close" type="button" class="chat-drawer-close-btn" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
        </div>
        <div class="chat-drawer-body export-drawer-body">
          <div id="export-drawer-subtitle" class="export-drawer-subtitle"></div>

          <div>
            <div class="export-section-label" data-i18n="export.format_label">Format</div>
            <div class="export-format-grid">
              <label class="export-format-card is-selected">
                <input type="radio" name="export-format" value="md" checked>
                <span class="export-format-title" data-i18n="export.format_md">Markdown (.md)</span>
                <span class="export-format-desc" data-i18n="export.format_md_desc">Clean text for reading or sharing with AI tools. No media, system events, or reactions.</span>
              </label>
              <label class="export-format-card">
                <input type="radio" name="export-format" value="html">
                <span class="export-format-title" data-i18n="export.format_html">Web page (.html / .zip)</span>
                <span class="export-format-desc" data-i18n="export.format_html_desc">Opens offline in any browser with optional media.</span>
              </label>
            </div>
          </div>

          <div>
            <div class="export-section-label" data-i18n="export.timespan_label">Time Span</div>
            <div class="export-span-row">
              <label class="export-radio-label">
                <input type="radio" name="export-span" value="all" checked>
                <span data-i18n="export.span_all">All conversation</span>
              </label>
              <label class="export-radio-label">
                <input type="radio" name="export-span" value="custom">
                <span data-i18n="export.span_custom">Custom date range</span>
              </label>
            </div>
            <div id="export-custom-dates" class="export-custom-dates">
              <label>
                <span data-i18n="export.date_from">From</span>
                <input id="export-date-from" type="date">
              </label>
              <label>
                <span data-i18n="export.date_to">To</span>
                <input id="export-date-to" type="date">
              </label>
            </div>
          </div>

          <div id="export-html-options" class="export-html-options">
            <label class="export-check-label">
              <input id="export-include-media" type="checkbox">
              <span data-i18n="export.include_media">Include media files (creates .zip archive)</span>
            </label>
            <label id="export-include-videos-wrap" class="export-check-label export-sub-check">
              <input id="export-include-videos" type="checkbox" checked>
              <span data-i18n="export.include_videos">Include videos</span>
            </label>
          </div>

          <div id="export-estimate-summary" class="export-estimate-box"></div>

          <div id="export-progress-wrap" class="export-progress-wrap">
            <div class="export-progress-track">
              <div id="export-progress-bar" class="export-progress-bar"></div>
            </div>
            <div id="export-progress-text" class="export-progress-text"></div>
          </div>

          <div id="export-error-msg" class="export-error-msg"></div>
        </div>
        <div class="export-drawer-footer">
          <button id="export-drawer-cancel" type="button" class="contacts-btn" data-i18n="common.cancel">Cancel</button>
          <button id="export-job-cancel" type="button" class="contacts-btn" style="display:none;" data-i18n="export.cancel_export">Cancel export</button>
          <button id="export-drawer-start" type="button" class="contacts-btn is-primary" data-i18n="export.start_btn">Export</button>
        </div>
      </aside>
    </div>
  </div>
</div>

<div id="media-gallery" role="dialog" aria-modal="true" aria-labelledby="media-gallery-title">
  <div id="media-gallery-header">
    <span id="media-gallery-title" data-i18n="gallery.title">Media</span>
    <div id="media-view-switcher" style="display:none">
      <button class="media-view-btn active" data-view="grid" title="Grid view" data-i18n-title="gallery.grid_view">&#8862;</button>
      <button class="media-view-btn" data-view="archive" title="Archive view" data-i18n-title="gallery.archive_view">&#128193;</button>
    </div>
    <button id="media-gallery-close" title="Close" data-i18n-title="common.close">&#10005;</button>
  </div>
  <div id="media-gallery-stats"></div>
  <div id="media-gallery-grid"></div>
  <div id="media-archive-view">
    <div id="media-archive-toolbar">
      <div id="media-archive-tabs">
        <button class="archive-tab active" data-dir="Received" data-i18n="gallery.received">Received</button>
        <button class="archive-tab" data-dir="Sent" data-i18n="gallery.sent">Sent</button>
      </div>
      <div id="media-archive-actions">
        <button id="archive-expand-all" data-i18n="gallery.expand_all">Expand all</button>
        <button id="archive-collapse-all" data-i18n="gallery.collapse_all">Collapse all</button>
      </div>
    </div>
    <div id="media-archive-tree"></div>
  </div>
</div>

<div id="settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-modal-title">
  <div id="settings-panel">
    <div id="settings-header">
      <div class="settings-header-title-wrap">
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="settings-header-icon" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
        <span id="settings-modal-title" data-i18n="settings.title">Settings</span>
      </div>
      <button id="settings-close" type="button" title="Close" aria-label="Close" data-i18n-title="common.close" data-i18n-aria="common.close">&#10005;</button>
    </div>

    <div class="settings-layout">
      <aside id="settings-rail" class="settings-rail" aria-label="Settings categories" data-i18n-aria="settings.nav_aria">
        <div class="settings-rail-search-wrap">
          <div class="settings-rail-search-box">
            <svg class="settings-rail-search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
            <input id="settings-search-input" type="search" class="settings-search-input" placeholder="Search settings…" data-i18n-placeholder="settings.search_placeholder" autocomplete="off">
            <button id="settings-search-clear" type="button" class="settings-search-clear is-hidden" title="Clear search" aria-label="Clear search" data-i18n-title="sidebar.clear_search" data-i18n-aria="sidebar.clear_search">&#10005;</button>
          </div>
        </div>

        <div id="settings-search-results" class="settings-rail-nav is-hidden"></div>

        <nav id="settings-rail-nav" class="settings-rail-nav" role="tablist" aria-orientation="vertical">
          <div class="settings-rail-section-label" role="presentation" data-i18n="settings.nav_group_viewer">Viewer</div>

          <button id="settings-tab-appearance" type="button" class="settings-rail-item active" role="tab" aria-selected="true" aria-controls="settings-page-appearance" data-settings-tab="appearance">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="13.5" cy="6.5" r=".5" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".5" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".5" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".5" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.group_appearance">Appearance</span>
              <span id="settings-sub-appearance" class="settings-rail-sub"></span>
            </span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>

          <button id="settings-tab-language" type="button" class="settings-rail-item" role="tab" aria-selected="false" aria-controls="settings-page-language" data-settings-tab="language">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.group_regional">Language &amp; Format</span>
              <span id="settings-sub-language" class="settings-rail-sub"></span>
            </span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>

          <button id="settings-tab-storage" type="button" class="settings-rail-item" role="tab" aria-selected="false" aria-controls="settings-page-storage" data-settings-tab="storage">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.group_database">Search &amp; Database</span>
              <span id="settings-sub-storage" class="settings-rail-sub" data-i18n="settings.sub_storage">Search index &amp; database</span>
            </span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>

          <div class="settings-rail-section-label" role="presentation" data-i18n="vt.settings_title">Voice Transcription</div>

          <button id="settings-tab-voice-ai" type="button" class="settings-rail-item" role="tab" aria-selected="false" aria-controls="settings-page-voice-ai" data-settings-tab="voice-ai">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.nav_voice_ai">Voice &amp; AI</span>
              <span id="settings-sub-voice-ai" class="settings-rail-sub"></span>
            </span>
            <span id="settings-rail-vt-badge" class="settings-rail-badge" data-i18n="vt.off">Off</span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>

          <button id="settings-tab-vt-schedule" type="button" class="settings-rail-item" role="tab" aria-selected="false" aria-controls="settings-page-vt-schedule" data-settings-tab="vt-schedule">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.nav_schedule_tasks">Schedule &amp; Tasks</span>
              <span id="settings-sub-vt-schedule" class="settings-rail-sub"></span>
            </span>
            <span id="settings-rail-tasks-badge" class="settings-rail-badge is-hidden">0</span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>

          <div class="settings-rail-section-label" role="presentation" data-i18n="settings.nav_group_system">System</div>

          <button id="settings-tab-about" type="button" class="settings-rail-item" role="tab" aria-selected="false" aria-controls="settings-page-about" data-settings-tab="about">
            <svg class="settings-rail-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>
            <span class="settings-rail-text">
              <span class="settings-rail-title" data-i18n="settings.nav_about">About &amp; Shortcuts</span>
              <span class="settings-rail-sub" data-i18n="settings.sub_about">Version, repository &amp; shortcuts</span>
            </span>
            <svg class="settings-rail-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
          </button>
        </nav>

        <div id="settings-rail-footer">
          <div id="settings-app-info">
            <img id="settings-app-logo" src="{{ base_path }}/static/favicon.svg" alt="" width="20" height="20">
            <span id="settings-app-name" data-i18n="app.title">WhatsApp Backup Viewer</span>
          </div>
          <div class="settings-rail-footer-meta">
            <span id="settings-version">v{{ version }}</span>
            <a id="settings-repo-link" href="https://github.com/auanasgheps/whatsapp-backup-tools" target="_blank" rel="noopener noreferrer" data-i18n="app.repository">Info &amp; Repository</a>
          </div>
        </div>
      </aside>

      <div class="settings-content">
        <div class="settings-page-header">
          <div class="settings-page-header-left">
            <button id="settings-mobile-back" type="button" class="settings-mobile-back" title="Back to settings" aria-label="Back to settings" data-i18n-title="settings.back_to_settings" data-i18n-aria="settings.back_to_settings">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>
            </button>
            <div class="settings-page-titles">
              <h3 id="settings-page-title" class="settings-page-title" data-i18n="settings.group_appearance">Appearance</h3>
              <div id="settings-page-subtitle" class="settings-page-subtitle" data-i18n="settings.page_desc_appearance">Theme, chat wallpaper, display size, and chart colors</div>
            </div>
          </div>
          <span id="settings-vt-header-badge" class="vt-status-pill is-hidden"></span>
        </div>

        <div id="settings-body">
          <!-- TAB: Appearance -->
          <section id="settings-page-appearance" class="settings-tab-page" role="tabpanel" aria-labelledby="settings-tab-appearance" data-settings-page="appearance">
            <div class="settings-group" data-settings-item="appearance" data-search-keywords="preview wallpaper theme bubbles">
              <div class="settings-group-title" data-i18n="settings.live_preview">Live preview</div>
              <div id="settings-live-preview" class="settings-live-preview" aria-hidden="true">
                <div class="settings-preview-bubble is-in">
                  <span data-i18n="settings.preview_msg_in">Hey! Did you check the archived photos?</span>
                  <span class="settings-preview-meta">10:14</span>
                </div>
                <div class="settings-preview-bubble is-out">
                  <span data-i18n="settings.preview_msg_out">Yes, this theme and wallpaper look crisp!</span>
                  <span class="settings-preview-meta">10:15 &#10003;&#10003;</span>
                </div>
              </div>
            </div>

            <div class="settings-group">
              <div class="settings-group-title" data-i18n="settings.theme_scaling">Theme &amp; Scaling</div>
              <div class="settings-setting-row" data-settings-item="appearance" data-search-keywords="theme dark light appearance mode">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="settings.theme">Theme</div>
                  <div class="settings-hint" data-i18n="settings.theme_hint">Switch between dark and light mode</div>
                </div>
                <div class="settings-segmented">
                  <button type="button" class="pref-btn" data-pref="theme" data-value="dark" data-i18n="settings.theme_dark">Dark</button>
                  <button type="button" class="pref-btn" data-pref="theme" data-value="light" data-i18n="settings.theme_light">Light</button>
                </div>
              </div>
              <div class="settings-setting-row" data-settings-item="appearance" data-search-keywords="display scale font size small medium large zoom">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="settings.display_scale">Display scale</div>
                  <div class="settings-hint" data-i18n="settings.display_scale_hint">Scales text, sidebar, and media</div>
                </div>
                <div class="settings-segmented">
                  <button type="button" class="pref-btn" data-pref="font_size" data-value="small" data-i18n="settings.scale_small">Small</button>
                  <button type="button" class="pref-btn" data-pref="font_size" data-value="medium" data-i18n="settings.scale_medium">Medium</button>
                  <button type="button" class="pref-btn" data-pref="font_size" data-value="large" data-i18n="settings.scale_large">Large</button>
                </div>
              </div>
            </div>

            <div class="settings-group" data-settings-item="appearance" data-search-keywords="chat background wallpaper pattern doodles geometric botanical solid teal sand">
              <div class="settings-group-title" data-i18n="settings.chat_bg">Chat background</div>
              <div class="settings-label sr-only" data-i18n="settings.chat_bg">Chat background</div>
              <div class="settings-hint" data-i18n="settings.chat_bg_hint">Pattern and tint behind chat messages</div>
              <div class="settings-bg-grid">
                <button type="button" class="pref-btn chat-bg-tile" data-pref="chat_bg" data-value="tinted"><span class="chat-bg-swatch swatch-tinted" aria-hidden="true"></span><span data-i18n="settings.chat_bg_tinted">Teal / Sand</span></button>
                <button type="button" class="pref-btn chat-bg-tile" data-pref="chat_bg" data-value="doodles"><span class="chat-bg-swatch swatch-doodles" aria-hidden="true"></span><span data-i18n="settings.chat_bg_doodles">Doodles</span></button>
                <button type="button" class="pref-btn chat-bg-tile" data-pref="chat_bg" data-value="geometric"><span class="chat-bg-swatch swatch-geometric" aria-hidden="true"></span><span data-i18n="settings.chat_bg_geometric">Geometric</span></button>
                <button type="button" class="pref-btn chat-bg-tile" data-pref="chat_bg" data-value="botanical"><span class="chat-bg-swatch swatch-botanical" aria-hidden="true"></span><span data-i18n="settings.chat_bg_botanical">Botanical</span></button>
                <button type="button" class="pref-btn chat-bg-tile" data-pref="chat_bg" data-value="solid"><span class="chat-bg-swatch swatch-solid" aria-hidden="true"></span><span data-i18n="settings.chat_bg_solid">Solid</span></button>
              </div>
            </div>

            <div class="settings-group" data-settings-item="appearance" data-search-keywords="statistics colors palette charts colorblind accessibility">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="settings.stats_palette">Statistics colors</div>
                  <div class="settings-hint" data-i18n="settings.stats_palette_hint">Color pair used in statistics charts</div>
                </div>
                <div class="settings-row stats-palette-settings-row">
                  <span class="stats-palette-swatch" aria-hidden="true"><i class="sp-c1"></i><i class="sp-c2"></i></span>
                  <select id="pref-stats-palette" class="pref-select stats-palette-select" data-pref="stats_palette" aria-label="Statistics colors" data-i18n-aria="settings.stats_palette">
                    <option value="default" data-i18n="settings.palette_default">Default</option>
                    <option value="blue_orange" data-i18n="settings.palette_blue_orange">Blue &amp; Orange</option>
                    <option value="teal_magenta" data-i18n="settings.palette_teal_magenta">Teal &amp; Magenta</option>
                    <option value="violet_gold" data-i18n="settings.palette_violet_gold">Violet &amp; Gold</option>
                    <option value="high_contrast" data-i18n="settings.palette_high_contrast">High Contrast</option>
                  </select>
                </div>
              </div>
            </div>

            <div class="settings-group" data-settings-item="appearance" data-search-keywords="global statistics sections visible hide show cards customize kpi charts">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="settings.global_stats_sections">Global statistics sections</div>
                  <div class="settings-hint" data-i18n="settings.global_stats_sections_hint">Choose which cards appear in archive statistics</div>
                </div>
                <button type="button" id="settings-stats-sections-show-all" class="stats-sections-settings-reset-btn" data-i18n="stats.sections_show_all">Show all</button>
              </div>
              <div id="settings-global-stats-sections" class="settings-stats-sections-box"></div>
            </div>
          </section>

          <!-- TAB: Language & Format -->
          <section id="settings-page-language" class="settings-tab-page is-hidden" role="tabpanel" aria-labelledby="settings-tab-language" data-settings-page="language">
            <div class="settings-group" data-settings-item="language" data-search-keywords="language locale english deutsch french italian spanish auto">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <label class="settings-label" for="pref-language" data-i18n="settings.language">Language</label>
                  <div class="settings-hint" data-i18n="settings.language_hint">Auto detects your browser language</div>
                </div>
                <select id="pref-language" class="pref-select settings-compact-select" data-pref="language" aria-label="Language" data-i18n-aria="settings.language">
                  <option value="auto" data-i18n="settings.language_auto">Auto (Browser)</option>
                  <option value="en">English</option>
                  <option value="de">Deutsch</option>
                  <option value="fr">Français</option>
                  <option value="it">Italiano</option>
                  <option value="es">Español</option>
                </select>
              </div>
            </div>

            <div class="settings-group" data-settings-item="language" data-search-keywords="date format day month year ddmmyyyy mmddyyyy yyyymmdd">
              <div class="settings-group-title settings-group-title-row">
                <span data-i18n="settings.date_format">Date format</span>
                <span id="settings-date-preview" class="vt-status-pill is-active">Preview: 25/07/2026</span>
              </div>
              <div class="settings-label sr-only" data-i18n="settings.date_format">Date format</div>
              <div class="settings-hint" data-i18n="settings.date_format_hint">Applied to date dividers, date picker, call logs, and exports</div>
              <div class="settings-segmented settings-segmented-full">
                <button type="button" class="pref-btn" data-pref="date_format" data-value="DD/MM/YYYY">DD/MM/YYYY &nbsp;<em>25/07/2026</em></button>
                <button type="button" class="pref-btn" data-pref="date_format" data-value="MM/DD/YYYY">MM/DD/YYYY &nbsp;<em>07/25/2026</em></button>
                <button type="button" class="pref-btn" data-pref="date_format" data-value="YYYY/MM/DD">YYYY/MM/DD &nbsp;<em>2026/07/25</em></button>
              </div>
            </div>
          </section>

          <!-- TAB: Search & Database -->
          <section id="settings-page-storage" class="settings-tab-page is-hidden" role="tabpanel" aria-labelledby="settings-tab-storage" data-settings-page="storage">
            <div class="settings-group" id="settings-web-import-group" data-settings-item="storage" data-search-keywords="whatsapp web browser import bio pushname business avatar profile picture zip">
              <div class="settings-group-title settings-title-with-help">
                <span data-i18n="settings.web_import_title">WhatsApp Web Data</span>
                <a class="settings-help-link" href="https://github.com/auanasgheps/whatsapp-backup-tools" target="_blank" rel="noopener noreferrer" title="Need help exporting from WhatsApp Web? See the documentation on GitHub" aria-label="Need help exporting from WhatsApp Web? See the documentation on GitHub" data-i18n-title="settings.web_import_help_title" data-i18n-aria="settings.web_import_help_title">?</a>
              </div>
              <div class="settings-label sr-only" data-i18n="settings.web_import_title">WhatsApp Web Data</div>
              <div class="settings-hint" data-i18n="settings.web_import_hint">Add profile pictures, profile bios, display names and business info by uploading a WhatsApp Web .zip export</div>
              <div id="web-import-dropzone" class="web-import-dropzone">
                <span class="web-import-drop-hint" data-i18n="settings.web_import_drop_hint">Drag &amp; drop your file here</span>
                <input id="web-import-file-input" type="file" accept=".zip,application/zip" style="display:none;" />
                <button id="web-import-pick-btn" type="button" class="pref-btn" data-i18n="settings.web_import_choose_btn">Choose file…</button>
              </div>
              <div id="web-import-warning" class="web-import-warning" style="display:none;" role="status"></div>
              <div id="web-import-feedback" class="web-import-feedback" style="display:none;" role="status"></div>
              <div class="web-import-status-row">
                <div id="web-import-summary" class="index-progress-label" data-i18n="settings.web_import_none">No WhatsApp Web data imported yet.</div>
                <button id="web-import-clear-btn" type="button" class="pref-btn pref-btn-danger" style="display:none;" data-i18n="settings.web_import_clear">Clear imported data</button>
              </div>
            </div>

            <div class="settings-group" id="settings-export-zip-group" data-settings-item="storage" data-search-keywords="import chat export zip history messages media android ios">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="export_import.settings_card_title">Chat Export (.zip)</div>
                  <div class="settings-hint" data-i18n="export_import.settings_card_hint">Import Android or iOS WhatsApp chat exports (with or without media)</div>
                </div>
                <button id="settings-import-zip-btn" type="button" class="pref-btn" data-i18n="export_import.settings_open_btn">Import chat export…</button>
              </div>
            </div>

            <div class="settings-group" data-settings-item="storage" data-search-keywords="full-text search index fts chats clear">
              <div class="settings-group-title" data-i18n="settings.search_index">Search index</div>
              <div class="settings-label sr-only" data-i18n="settings.search_index">Search index</div>
              <div class="settings-hint" data-i18n="settings.search_index_hint">Prepare all chats for instant search, or reset the saved index</div>
              <div class="settings-row">
                <button id="index-all-btn" type="button" class="pref-btn" data-i18n="settings.index_all">Index all chats for search</button>
                <button id="clear-index-btn" type="button" class="pref-btn pref-btn-danger" data-i18n="settings.clear_index">Clear search index</button>
              </div>
              <div id="index-all-progress" style="display:none;width:100%;margin-top:10px">
                <div class="index-progress-bar-wrap">
                  <div id="index-progress-bar" class="index-progress-bar"></div>
                </div>
                <div id="index-progress-label" class="index-progress-label"></div>
              </div>
            </div>

            <div class="settings-group" data-settings-item="storage" data-search-keywords="storage maintenance compact optimize vacuum database">
              <div class="settings-group-title" data-i18n="settings.storage">Storage maintenance</div>
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="settings.database">Database</div>
                  <div class="settings-hint" data-i18n="settings.database_hint">Frees up disk space and keeps the viewer responsive</div>
                  <div id="optimize-db-status" class="index-progress-label" style="display:none;margin-top:4px;"></div>
                </div>
                <button id="optimize-db-btn" type="button" class="pref-btn" data-i18n="settings.compact_db">Compact &amp; optimize database</button>
              </div>
            </div>
          </section>

          <!-- TAB: Voice & AI -->
          <section id="settings-page-voice-ai" class="settings-tab-page is-hidden" role="tabpanel" aria-labelledby="settings-tab-voice-ai" data-settings-page="voice-ai">
            <div class="settings-group" id="settings-vt-section" data-settings-item="voice-ai" data-search-keywords="voice transcription enable stt speaches whisper ollama lm studio">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-title-with-help settings-label-help-row">
                    <span class="settings-label" data-i18n="vt.settings_title">Voice Transcription</span>
                    <a class="settings-help-link" href="https://github.com/auanasgheps/whatsapp-backup-tools" target="_blank" rel="noopener noreferrer" title="Need help setting up a local AI server? See the documentation on GitHub" aria-label="Need help setting up a local AI server? See the documentation on GitHub" data-i18n-title="vt.help_title" data-i18n-aria="vt.help_title">?</a>
                  </div>
                  <div class="settings-hint" data-i18n="vt.settings_master_hint">Turn voice messages into text using a local transcription app (e.g., Speaches, whisper.cpp, Ollama, or LM Studio)</div>
                </div>
                <div class="settings-segmented" style="flex-shrink:0;">
                  <button type="button" class="pref-btn" data-pref="vt_enabled" data-value="0" data-i18n="vt.off">Off</button>
                  <button type="button" class="pref-btn" data-pref="vt_enabled" data-value="1" data-i18n="vt.on">On</button>
                </div>
              </div>
            </div>

            <div class="settings-group" id="settings-vt-stt-card" data-settings-item="voice-ai" data-search-keywords="stt speech to text server url api key model language vocabulary prompt replacements timeout wav ffmpeg stream streaming live">
              <div class="settings-group-title" data-i18n="vt.stt_group_title">1. Transcription (Voice to Text)</div>
              <div class="settings-form-grid">
                <div class="settings-field">
                  <label class="settings-label" for="vt-stt-url" data-i18n="vt.stt_url">Server URL</label>
                  <input id="vt-stt-url" type="url" class="vt-input" placeholder="http://localhost:8000" autocomplete="off">
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-stt-model" data-i18n="vt.stt_model">Model name (optional)</label>
                  <input id="vt-stt-model" type="text" class="vt-input" placeholder="whisper-1" autocomplete="off">
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-stt-api-key" data-i18n="vt.api_key_optional">API Key (optional)</label>
                  <input id="vt-stt-api-key" type="password" class="vt-input" placeholder="Leave blank if not required" data-i18n-placeholder="vt.api_key_placeholder" autocomplete="off">
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-language" data-i18n="vt.default_language">Default Language</label>
                  <select id="vt-language" class="pref-select" data-pref="vt_language">
                    <option value="auto" data-i18n="vt.lang_auto">Auto detect</option>
                    <option value="en">English (en)</option>
                    <option value="de">Deutsch (de)</option>
                    <option value="fr">Français (fr)</option>
                    <option value="it">Italiano (it)</option>
                    <option value="es">Español (es)</option>
                    <option value="pt">Português (pt)</option>
                    <option value="nl">Nederlands (nl)</option>
                    <option value="pl">Polski (pl)</option>
                    <option value="ru">Русский (ru)</option>
                    <option value="uk">Українська (uk)</option>
                    <option value="tr">Türkçe (tr)</option>
                    <option value="ar">العربية (ar)</option>
                    <option value="zh">中文 (zh)</option>
                    <option value="ja">日本語 (ja)</option>
                    <option value="ko">한국어 (ko)</option>
                  </select>
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-convert-wav" data-i18n="vt.convert_wav">Convert Audio to WAV</label>
                  <select id="vt-convert-wav" class="vt-select">
                    <option value="auto" data-i18n="vt.convert_wav_auto">Auto (only when needed)</option>
                    <option value="always" data-i18n="vt.convert_wav_always">Always convert</option>
                    <option value="off" data-i18n="vt.convert_wav_off">Off</option>
                  </select>
                  <div class="settings-hint" data-i18n="vt.convert_wav_hint">Converts voice notes to standard WAV format before sending. Needs ffmpeg installed (required for parakeet.cpp and basic whisper.cpp servers).</div>
                  <div id="vt-ffmpeg-hint" class="settings-hint vt-inline-status is-error" style="display:none;" data-i18n="vt.ffmpeg_missing_hint">ffmpeg wasn't found. Install it to enable automatic audio conversion.</div>
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-timeout" data-i18n="vt.read_timeout">Timeout (seconds)</label>
                  <input id="vt-timeout" type="number" min="5" max="3600" class="vt-input" value="300">
                </div>
                <div class="settings-field is-full">
                  <label class="settings-label" for="vt-prompt" data-i18n="vt.default_prompt">Custom vocabulary (optional)</label>
                  <div class="settings-hint" data-i18n="vt.prompt_hint">Comma-separated names, nicknames, or terms (e.g. Alice, Bob, abbreviations)</div>
                  <input id="vt-prompt" type="text" class="vt-input" placeholder="Names, local slang, technical terms…" data-i18n-placeholder="vt.prompt_placeholder" autocomplete="off">
                </div>
                <div class="settings-field is-full">
                  <label class="settings-label" for="vt-replacements" data-i18n="vt.default_replacements">Auto-corrections</label>
                  <div class="settings-hint" data-i18n="vt.replacements_hint">Fix repeated mistakes after transcription. One per line: wrong -&gt; right (advanced: start with re: for patterns)</div>
                  <textarea id="vt-replacements" class="vt-textarea" rows="3" placeholder="jon -&gt; John&#10;team -&gt; Team" data-i18n-placeholder="vt.replacements_placeholder"></textarea>
                </div>
              </div>
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="vt.stream_toggle">Show text as it transcribes</div>
                  <div class="settings-hint" data-i18n="vt.stream_toggle_hint">Shows words as a voice note is being processed. Keep Off for parakeet.cpp or whisper.cpp.</div>
                </div>
                <div class="settings-segmented" style="flex-shrink:0;">
                  <button type="button" class="pref-btn" data-pref="vt_stream_enabled" data-value="0" data-i18n="vt.off">Off</button>
                  <button type="button" class="pref-btn" data-pref="vt_stream_enabled" data-value="1" data-i18n="vt.on">On</button>
                </div>
              </div>
              <div class="vt-master-footer">
                <button id="vt-test-stt-btn" type="button" class="pref-btn" data-i18n="vt.test_stt">Test connection</button>
                <div id="vt-test-stt-status" class="index-progress-label" style="display:none;"></div>
              </div>
            </div>

            <div class="settings-group" id="settings-vt-llm-card" data-settings-item="voice-ai" data-search-keywords="summary summarize ai llm ollama server url api key model">
              <div class="settings-group-title" data-i18n="vt.llm_group_title">2. AI Summary (Optional)</div>
              <div class="settings-setting-row" style="margin-bottom:12px;">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="vt.cleanup_toggle">Enable AI summary</div>
                  <div class="settings-hint" data-i18n="vt.cleanup_toggle_hint">Creates a short summary alongside the full transcript</div>
                </div>
                <div class="settings-segmented" style="flex-shrink:0;">
                  <button type="button" class="pref-btn" data-pref="vt_cleanup_enabled" data-value="0" data-i18n="vt.off">Off</button>
                  <button type="button" class="pref-btn" data-pref="vt_cleanup_enabled" data-value="1" data-i18n="vt.on">On</button>
                </div>
              </div>
              <div id="vt-llm-fields" class="settings-form-grid">
                <div class="settings-field">
                  <label class="settings-label" for="vt-llm-url" data-i18n="vt.llm_url">Server URL</label>
                  <input id="vt-llm-url" type="url" class="vt-input" placeholder="http://localhost:11434" autocomplete="off">
                </div>
                <div class="settings-field">
                  <label class="settings-label" for="vt-llm-model" data-i18n="vt.llm_model">Model name</label>
                  <input id="vt-llm-model" type="text" class="vt-input" placeholder="llama3.2" autocomplete="off">
                </div>
                <div class="settings-field is-full">
                  <label class="settings-label" for="vt-llm-api-key" data-i18n="vt.api_key_optional">API Key (optional)</label>
                  <input id="vt-llm-api-key" type="password" class="vt-input" placeholder="Leave blank if not required" data-i18n-placeholder="vt.api_key_placeholder" autocomplete="off">
                </div>
              </div>
              <div class="vt-master-footer">
                <button id="vt-test-llm-btn" type="button" class="pref-btn" data-i18n="vt.test_llm">Test connection</button>
                <div id="vt-test-llm-status" class="index-progress-label" style="display:none;"></div>
              </div>
            </div>

            <div class="settings-group" data-settings-item="voice-ai" data-search-keywords="clear delete all voice transcriptions">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-label" data-i18n="vt.clear_all">Clear all transcribed text</div>
                  <div class="settings-hint" data-i18n="vt.clear_all_hint">Delete all saved voice transcriptions across all chats</div>
                </div>
                <button id="vt-clear-all-btn" type="button" class="pref-btn pref-btn-danger" data-i18n="vt.clear_all_btn">Clear all</button>
              </div>
            </div>
          </section>

          <!-- TAB: Schedule & Tasks -->
          <section id="settings-page-vt-schedule" class="settings-tab-page is-hidden" role="tabpanel" aria-labelledby="settings-tab-vt-schedule" data-settings-page="vt-schedule">
            <div class="settings-group" id="settings-vt-schedule" data-settings-item="vt-schedule" data-search-keywords="schedule quiet window start end days automatic transcription flagged">
              <div class="settings-setting-row">
                <div class="settings-setting-info">
                  <div class="settings-group-title" style="margin-bottom:4px;" data-i18n="vt.schedule_title">Transcription Schedule</div>
                  <div class="settings-hint" style="margin:0;" data-i18n="vt.schedule_hint">Only run auto-transcription during quiet hours (e.g., overnight) for chats you've enabled it on</div>
                </div>
                <div class="settings-segmented" style="flex-shrink:0;">
                  <button type="button" class="pref-btn" data-pref="vt_schedule_enabled" data-value="0" data-i18n="vt.off">Off</button>
                  <button type="button" class="pref-btn" data-pref="vt_schedule_enabled" data-value="1" data-i18n="vt.on">On</button>
                </div>
              </div>
              <div id="vt-schedule-fields" class="vt-schedule-grid">
                <div class="vt-schedule-time-field">
                  <label class="settings-label" for="vt-schedule-start" data-i18n="vt.schedule_start">Start time</label>
                  <input id="vt-schedule-start" type="time" class="vt-input" value="02:00">
                </div>
                <div class="vt-schedule-time-field">
                  <label class="settings-label" for="vt-schedule-end" data-i18n="vt.schedule_end">End time</label>
                  <input id="vt-schedule-end" type="time" class="vt-input" value="06:00">
                </div>
                <div class="vt-schedule-days-field">
                  <div class="settings-label" data-i18n="vt.schedule_days">Active Days</div>
                  <div id="vt-schedule-days" class="vt-day-pills" role="group" aria-label="Active Days" data-i18n-aria="vt.schedule_days">
                    <button type="button" class="vt-day-pill" data-day="0" data-i18n="vt.day_mon">Mon</button>
                    <button type="button" class="vt-day-pill" data-day="1" data-i18n="vt.day_tue">Tue</button>
                    <button type="button" class="vt-day-pill" data-day="2" data-i18n="vt.day_wed">Wed</button>
                    <button type="button" class="vt-day-pill" data-day="3" data-i18n="vt.day_thu">Thu</button>
                    <button type="button" class="vt-day-pill" data-day="4" data-i18n="vt.day_fri">Fri</button>
                    <button type="button" class="vt-day-pill" data-day="5" data-i18n="vt.day_sat">Sat</button>
                    <button type="button" class="vt-day-pill" data-day="6" data-i18n="vt.day_sun">Sun</button>
                  </div>
                </div>
              </div>
              <div class="vt-master-footer">
                <div class="vt-schedule-status-wrap">
                  <span id="vt-schedule-status-badge" class="vt-status-pill"></span>
                  <span id="vt-schedule-flagged-count" class="settings-hint" style="margin:0;"></span>
                </div>
                <button id="vt-run-scheduled-btn" type="button" class="pref-btn" data-i18n="vt.run_scheduled_now">Run auto-transcribe now</button>
              </div>
            </div>

            <div class="settings-group" id="settings-vt-tasks" data-settings-item="vt-schedule" data-search-keywords="task log history retry failed refresh clear">
              <div class="vt-master-bar">
                <div>
                  <div class="settings-group-title" style="margin-bottom:4px;" data-i18n="vt.task_log_title">Transcription history</div>
                  <div class="settings-hint" style="margin:0;" data-i18n="vt.task_log_hint">See recent transcription runs and retry any that failed</div>
                </div>
                <div class="settings-row" style="flex-shrink:0;">
                  <button id="vt-tasks-retry-all-btn" type="button" class="pref-btn vt-primary-btn" style="display:none;" data-i18n="vt.retry_all_failed">Retry failed</button>
                  <button id="vt-tasks-refresh-btn" type="button" class="pref-btn" data-i18n="vt.refresh_log">Refresh</button>
                  <button id="vt-tasks-clear-btn" type="button" class="pref-btn pref-btn-danger" data-i18n="vt.clear_log">Clear history</button>
                </div>
              </div>
              <div id="vt-tasks-list" class="vt-tasks-list">
                <div id="vt-tasks-empty" class="vt-tasks-empty" data-i18n="vt.task_log_empty">No transcription activity yet.</div>
              </div>
            </div>
          </section>

          <!-- TAB: About & Shortcuts -->
          <section id="settings-page-about" class="settings-tab-page is-hidden" role="tabpanel" aria-labelledby="settings-tab-about" data-settings-page="about">
            <div class="settings-group" data-settings-item="about" data-search-keywords="about version repository github whatsapp backup viewer">
              <div class="settings-about-hero">
                <img src="{{ base_path }}/static/favicon.svg" alt="" width="36" height="36" class="settings-about-logo">
                <div class="settings-about-meta">
                  <div class="settings-about-title" data-i18n="app.title">WhatsApp Backup Viewer</div>
                  <div class="settings-hint" style="margin:0;"><span data-i18n="app.subtitle_tools">from WhatsApp Backup Tools</span> &middot; v{{ version }}</div>
                </div>
                <a class="pref-btn settings-about-link" href="https://github.com/auanasgheps/whatsapp-backup-tools" target="_blank" rel="noopener noreferrer" data-i18n="app.repository">Info &amp; Repository</a>
              </div>
            </div>

            <div class="settings-group" data-settings-item="about" data-search-keywords="keyboard shortcuts esc arrows search navigation">
              <div class="settings-group-title" data-i18n="settings.shortcuts_title">Keyboard Shortcuts</div>
              <div class="settings-shortcuts-grid">
                <div class="settings-shortcut-row">
                  <span data-i18n="settings.shortcut_close">Close settings</span>
                  <kbd class="settings-kbd">Esc</kbd>
                </div>
                <div class="settings-shortcut-row">
                  <span data-i18n="settings.shortcut_tabs">Switch categories</span>
                  <kbd class="settings-kbd">&uarr; / &darr;</kbd>
                </div>
                <div class="settings-shortcut-row">
                  <span data-i18n="settings.shortcut_search">Focus settings search</span>
                  <kbd class="settings-kbd">/</kbd>
                </div>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  </div>
</div>



<div id="msg-details-popup"></div>

<div id="map-chooser-modal" role="dialog" aria-modal="true" aria-labelledby="map-chooser-title" aria-describedby="map-chooser-subtitle">
  <div id="map-chooser-panel">
    <div id="map-chooser-header">
      <div class="map-chooser-header-text">
        <h3 id="map-chooser-title" data-i18n="maps.title">Open in Maps</h3>
        <div id="map-chooser-subtitle" class="map-chooser-subtitle"></div>
      </div>
      <button id="map-chooser-close" aria-label="Close dialog" data-i18n-aria="maps.close_aria">&#10005;</button>
    </div>
    <div id="map-chooser-body">
      <div class="map-provider-list">
        <a id="map-provider-google" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
          <span class="map-provider-icon">🌐</span>
          <div class="map-provider-info">
            <span class="map-provider-name" data-i18n="maps.google_name">Google Maps</span>
            <span class="map-provider-desc" data-i18n="maps.google_desc">Open exact coordinates on Google Maps</span>
          </div>
          <span class="map-provider-arrow" aria-hidden="true">↗</span>
        </a>
        <a id="map-provider-bing" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
          <span class="map-provider-icon">🧭</span>
          <div class="map-provider-info">
            <span class="map-provider-name" data-i18n="maps.bing_name">Bing Maps</span>
            <span class="map-provider-desc" data-i18n="maps.bing_desc">Open exact coordinates on Microsoft Bing Maps</span>
          </div>
          <span class="map-provider-arrow" aria-hidden="true">↗</span>
        </a>
        <a id="map-provider-osm" class="map-provider-btn" target="_blank" rel="noopener noreferrer">
          <span class="map-provider-icon">🗺️</span>
          <div class="map-provider-info">
            <span class="map-provider-name" data-i18n="maps.osm_name">OpenStreetMap</span>
            <span class="map-provider-desc" data-i18n="maps.osm_desc">Open exact coordinates on open community map</span>
          </div>
          <span class="map-provider-arrow" aria-hidden="true">↗</span>
        </a>
      </div>
      <div class="map-chooser-footer">
        <button id="map-copy-coords-btn" class="map-copy-btn" type="button">
          <span class="map-copy-icon">📋</span>
          <span id="map-copy-coords-text" data-i18n="maps.copy_coords">Copy Coordinates</span>
        </button>
      </div>
    </div>
  </div>
</div>

<div id="contacts-confirm-modal" class="contacts-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="contacts-confirm-title">
  <div class="contacts-modal-panel">
    <div class="contacts-modal-header">
      <h3 id="contacts-confirm-title" data-i18n="contacts.confirm_title">Confirm Contact &amp; Archive Update</h3>
      <button id="contacts-confirm-close" type="button" class="stats-close-btn" aria-label="Close" data-i18n-aria="common.close">&#10005;</button>
    </div>
    <div id="contacts-confirm-body" class="contacts-modal-body"></div>
    <div class="contacts-modal-footer">
      <button id="contacts-confirm-cancel" type="button" class="contacts-btn" data-i18n="common.cancel">Cancel</button>
      <button id="contacts-confirm-apply" type="button" class="contacts-btn is-primary" data-i18n="contacts.confirm_apply">Confirm &amp; Apply</button>
    </div>
  </div>
</div>

<div id="contacts-import-modal" class="contacts-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="contacts-import-title">
  <div class="contacts-modal-panel">
    <div class="contacts-modal-header">
      <h3 id="contacts-import-title" data-i18n="contacts.import_title">Import Contact Book (.vcf / .csv)</h3>
      <button id="contacts-import-close" type="button" class="stats-close-btn" aria-label="Close" data-i18n-aria="common.close">&#10005;</button>
    </div>
    <div id="contacts-import-body" class="contacts-modal-body"></div>
    <div class="contacts-modal-footer">
      <button id="contacts-import-cancel" type="button" class="contacts-btn" data-i18n="common.cancel">Cancel</button>
      <button id="contacts-import-review-btn" type="button" class="contacts-btn is-primary" style="display:none;" data-i18n="contacts.import_review_btn">Review &amp; Apply Selected</button>
    </div>
  </div>
</div>

<div id="export-zip-modal" class="contacts-modal-backdrop export-zip-backdrop" role="dialog" aria-modal="true" aria-labelledby="export-zip-title">
  <div class="contacts-modal-panel export-zip-panel">
    <div class="contacts-modal-header">
      <div class="export-zip-header-title">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
        <h3 id="export-zip-title" data-i18n="export_import.title">Import WhatsApp Chat Export</h3>
      </div>
      <button id="export-zip-close" type="button" class="stats-close-btn" aria-label="Close" data-i18n-aria="common.close">&#10005;</button>
    </div>

    <div class="export-zip-stepper" aria-hidden="true">
      <span id="ez-step-dot-1" class="ez-step-dot is-active">1</span>
      <span id="ez-step-lbl-1" class="ez-step-label is-active" data-i18n="export_import.step_select">Select ZIP</span>
      <span class="ez-step-line"></span>
      <span id="ez-step-dot-2" class="ez-step-dot">2</span>
      <span id="ez-step-lbl-2" class="ez-step-label" data-i18n="export_import.step_configure">Configure</span>
      <span class="ez-step-line"></span>
      <span id="ez-step-dot-3" class="ez-step-dot">3</span>
      <span id="ez-step-lbl-3" class="ez-step-label" data-i18n="export_import.step_import">Import</span>
    </div>

    <div class="contacts-modal-body export-zip-body">
      <!-- Step 1: Upload & Inspect -->
      <div id="ez-view-step1" class="ez-view">
        <div id="ez-target-banner" class="ez-target-banner" style="display:none;">
          <div id="ez-target-banner-title" class="ez-target-banner-title"></div>
          <div id="ez-target-banner-sub" class="ez-target-banner-sub"></div>
        </div>
        <p class="ez-intro" data-i18n="export_import.intro">Drop an Android or iOS WhatsApp "Export chat" .zip file (with or without media). It is inspected first before anything is written to your archive.</p>
        <div id="ez-dropzone" class="ez-dropzone" tabindex="0" role="button" aria-label="Select WhatsApp export ZIP file" data-i18n-aria="export_import.dropzone_aria">
          <div class="ez-dropzone-icon" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
          </div>
          <div class="ez-dropzone-title" data-i18n="export_import.drop_title">Drag &amp; drop your .zip export here</div>
          <div class="ez-dropzone-sub" data-i18n="export_import.drop_sub">or click to choose a file — large media ZIPs supported</div>
          <input id="ez-file-input" type="file" accept=".zip,application/zip" style="display:none;">
          <button id="ez-pick-btn" type="button" class="contacts-btn" data-i18n="export_import.choose_btn">Choose .zip file…</button>
        </div>

        <div id="ez-upload-progress" class="ez-upload-progress" style="display:none;">
          <div class="ez-progress-track">
            <div id="ez-upload-bar" class="ez-progress-bar"></div>
          </div>
          <div id="ez-upload-text" class="ez-progress-text"></div>
        </div>

        <div id="ez-step1-error" class="contacts-error-box" style="display:none;" role="alert"></div>

        <details class="ez-advanced">
          <summary data-i18n="export_import.advanced_toggle">Advanced options (optional)</summary>
          <div class="ez-advanced-grid">
            <label class="ez-field">
              <span data-i18n="export_import.timezone_label">Timezone</span>
              <input id="ez-timezone" type="text" class="ez-input" placeholder="e.g. Europe/Rome or UTC" autocomplete="off">
            </label>
            <label class="ez-field">
              <span data-i18n="export_import.extra_markers_label">Custom missing-media text</span>
              <textarea id="ez-extra-markers" class="ez-input" rows="2" placeholder="Optional (one per line or phrase)" autocomplete="off"></textarea>
            </label>
          </div>
        </details>
      </div>

      <!-- Step 2: Configure & Confirm -->
      <div id="ez-view-step2" class="ez-view" style="display:none;">
        <div class="ez-summary-card">
          <div class="ez-summary-top">
            <span id="ez-sum-filename" class="ez-sum-filename"></span>
            <span id="ez-sum-platform" class="ez-platform-pill"></span>
          </div>
          <div id="ez-sum-stats" class="ez-sum-stats"></div>
        </div>

        <div class="ez-title-type-grid">
          <label class="ez-field ez-field-grow">
            <span class="ez-field-label" data-i18n="export_import.chat_title_label">Chat title</span>
            <input id="ez-chat-title" type="text" class="ez-input" autocomplete="off">
          </label>
          <div class="ez-field">
            <span class="ez-field-label" data-i18n="export_import.chat_type_label">Chat type</span>
            <div class="ez-segmented">
              <button id="ez-type-contact" type="button" class="ez-seg-btn active" data-i18n="export_import.type_direct">Direct</button>
              <button id="ez-type-group" type="button" class="ez-seg-btn" data-i18n="export_import.type_group">Group</button>
            </div>
          </div>
        </div>

        <div class="ez-section-card">
          <div class="ez-section-head">
            <span class="ez-section-title"><span data-i18n="export_import.me_label">Which sender is you?</span> <span class="ez-required">*</span></span>
            <span class="ez-section-hint" data-i18n="export_import.me_hint">Select 1 or more</span>
          </div>
          <div id="ez-speaker-chips" class="ez-speaker-chips"></div>
        </div>

        <div id="ez-date-auto" class="ez-date-auto" style="display:none;">
          <div id="ez-date-auto-text"></div>
          <button id="ez-date-change-btn" type="button" class="ez-link-btn" data-i18n="export_import.date_change">Change</button>
        </div>

        <div id="ez-date-ambig" class="contacts-warn-box ez-date-ambig" style="display:none;">
          <div class="ez-warn-title" data-i18n="export_import.date_ambig_title">Date order is ambiguous — please choose:</div>
          <div id="ez-date-sample-line" class="ez-date-sample-line"></div>
          <div class="ez-date-choices">
            <button id="ez-date-dmy-btn" type="button" class="ez-choice-card" data-order="dmy"></button>
            <button id="ez-date-mdy-btn" type="button" class="ez-choice-card" data-order="mdy"></button>
            <button id="ez-date-ymd-btn" type="button" class="ez-choice-card" data-order="ymd" style="display:none;"></button>
          </div>
        </div>

        <div id="ez-merge-section" class="ez-section-card" style="display:none;">
          <div class="ez-section-head">
            <span id="ez-merge-title" class="ez-section-title"></span>
            <span id="ez-merge-badge" class="ez-platform-pill" style="display:none;"></span>
          </div>
          <div id="ez-merge-timeline" class="ez-merge-timeline" style="display:none;">
            <div class="ez-timeline-bar">
              <div class="ez-timeline-export"></div>
              <div class="ez-timeline-gap"></div>
              <div class="ez-timeline-live"></div>
            </div>
            <div id="ez-timeline-labels" class="ez-timeline-labels"></div>
          </div>
          <div id="ez-merge-options" class="ez-merge-options"></div>
        </div>

        <div id="ez-merge-blocked" class="contacts-warn-box" style="display:none;"></div>

        <div id="ez-media-options" class="ez-section-card" style="display:none;">
          <div class="ez-section-title" data-i18n="export_import.media_opts_title">Media options</div>
          <label class="ez-check-row">
            <input id="ez-exif-timestamps" type="checkbox">
            <span data-i18n="export_import.exif_label">Save original photo &amp; video dates inside the files (file dates are always updated)</span>
          </label>
          <label class="ez-check-row">
            <input id="ez-link-duplicates" type="checkbox">
            <span data-i18n="export_import.hardlink_label">Share space for duplicate files (avoids storing identical copies twice)</span>
          </label>
        </div>

        <div id="ez-step2-error" class="contacts-error-box" style="display:none;" role="alert"></div>
      </div>

      <!-- Step 3a: Progress -->
      <div id="ez-view-progress" class="ez-view ez-center-view" style="display:none;">
        <div class="ez-spinner"></div>
        <div id="ez-job-title" class="ez-job-title"></div>
        <div id="ez-job-msg" class="ez-job-msg"></div>
        <div class="ez-progress-track">
          <div id="ez-job-bar" class="ez-progress-bar"></div>
        </div>
        <div class="ez-job-note" data-i18n="export_import.keep_open_note">Keep this tab open until the import finishes.</div>
      </div>

      <!-- Step 3b: Done -->
      <div id="ez-view-done" class="ez-view" style="display:none;">
        <div class="ez-done-header">
          <div class="ez-done-icon" aria-hidden="true">&#10003;</div>
          <div>
            <div id="ez-done-title" class="ez-done-title"></div>
            <div id="ez-done-sub" class="ez-done-sub"></div>
          </div>
        </div>
        <div class="ez-kpi-grid">
          <div class="ez-kpi-card"><div id="ez-kpi-inserted" class="ez-kpi-val is-accent">0</div><div class="ez-kpi-lbl" data-i18n="export_import.kpi_inserted">Added</div></div>
          <div class="ez-kpi-card"><div id="ez-kpi-upgraded" class="ez-kpi-val">0</div><div class="ez-kpi-lbl" data-i18n="export_import.kpi_upgraded">Updated</div></div>
          <div class="ez-kpi-card"><div id="ez-kpi-skipped" class="ez-kpi-val">0</div><div class="ez-kpi-lbl" data-i18n="export_import.kpi_skipped">Skipped</div></div>
          <div class="ez-kpi-card"><div id="ez-kpi-media" class="ez-kpi-val">0</div><div class="ez-kpi-lbl" data-i18n="export_import.kpi_media">Copied / Reused</div></div>
        </div>
        <div id="ez-done-note" class="ez-done-note"></div>
      </div>

      <!-- Step 3c: Error -->
      <div id="ez-view-error" class="ez-view" style="display:none;">
        <div class="contacts-error-box">
          <div class="ez-warn-title" data-i18n="export_import.error_title">Import failed — nothing was changed</div>
          <div id="ez-error-detail"></div>
        </div>
        <div class="ez-safety-box">
          <div class="ez-safety-title" data-i18n="export_import.safety_title">Safety status</div>
          <div data-i18n="export_import.safety_rollback">• No changes were saved to your archive.</div>
          <div data-i18n="export_import.safety_cleanup">• Temporary upload file removed automatically.</div>
        </div>
      </div>
    </div>

    <div class="contacts-modal-footer export-zip-footer">
      <div id="ez-footer-hint" class="ez-footer-hint"></div>
      <div class="ez-footer-actions">
        <button id="ez-cancel-btn" type="button" class="contacts-btn" data-i18n="common.cancel">Cancel</button>
        <button id="ez-back-btn" type="button" class="contacts-btn" style="display:none;" data-i18n="common.back">Back</button>
        <button id="ez-another-btn" type="button" class="contacts-btn" style="display:none;" data-i18n="export_import.import_another">Import another</button>
        <button id="ez-start-btn" type="button" class="contacts-btn is-primary" style="display:none;" data-i18n="export_import.import_btn">Import chat</button>
        <button id="ez-open-chat-btn" type="button" class="contacts-btn is-primary" style="display:none;" data-i18n="export_import.open_chat_btn">Open chat</button>
      </div>
    </div>
  </div>
</div>

<script>window.OUTPUT_ROOT = {{ output_root | tojson }};
window.BASE_PATH = {{ base_path | tojson }};
window.INITIAL_LOCALE = {{ (lang | default('en')) | tojson }};
window.LOCALE_DATA = {{ (locale_data | default({})) | tojson }};
window.EN_FALLBACK_DATA = {{ (en_fallback_data | default({})) | tojson }};</script>
<script src="{{ base_path }}/static/app.js?v={{ version }}"></script>

</body>
</html>
"""
)

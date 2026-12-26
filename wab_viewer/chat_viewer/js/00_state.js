const outputRoot = window.OUTPUT_ROOT;
  // Prefix the viewer is served under (--base-path), '' at the root. Every request to the
  // viewer's own routes is built from API and MEDIA, never from a bare /api or /media string.
  const BASE_PATH = window.BASE_PATH || '';
  const API = BASE_PATH + '/api';
  const MEDIA = BASE_PATH + '/media/';
  // Redirect to external IdP login URL if a same-origin API call receives 401 (e.g. expired session).
  let _authRedirecting = false;
  function _handleAuthRedirect(loginUrl) {
    if (_authRedirecting || typeof loginUrl !== 'string') return false;
    const url = loginUrl.trim();
    const isHttp = /^https?:\/\//i.test(url);
    const isRootRelative = url.startsWith('/') && !url.startsWith('//') && !url.startsWith('/\\');
    if (url && (isHttp || isRootRelative)) {
      _authRedirecting = true;
      window.location.assign(url);
      return true;
    }
    return false;
  }
  const _nativeFetch = window.fetch.bind(window);
  window.fetch = async function (...args) {
    const res = await _nativeFetch(...args);
    if (res.status === 401 && !_authRedirecting) {
      let isSameOrigin = false;
      try {
        const rawInput = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
        isSameOrigin = new URL(rawInput, window.location.href).origin === window.location.origin;
      } catch (_e) {
        isSameOrigin = false;
      }
      if (isSameOrigin) {
        try {
          const data = await res.clone().json();
          if (data && data.login_url) _handleAuthRedirect(data.login_url);
        } catch (_e) {
          // Non-JSON 401 response; let caller handle normally.
        }
      }
    }
    return res;
  };
  // Below this width the list and the open chat are two levels (phone layout). Same breakpoint as the
  // max-width: 600px blocks in css/, including 18_phone_layout.css.
  const PHONE_LAYOUT_QUERY = '(max-width: 600px)';
  let allChats = [];
  let currentChat = null;
  let msgList = [];
  let suppressScroll = false;
  let prefs = {
    theme: 'dark',
    chat_bg: 'tinted',
    date_format: 'DD/MM/YYYY',
    font_size: 'medium',
    language: 'auto',
    stats_palette: 'default',
    global_stats_hidden: '',
    vt_enabled: '0',
    vt_stt_url: '',
    vt_stt_api_key: '',
    vt_stt_model: '',
    vt_language: 'auto',
    vt_prompt: '',
    vt_replacements: '',
    vt_convert_wav: 'auto',
    vt_stream_enabled: '0',
    vt_timeout: '300',
    vt_cleanup_enabled: '0',
    vt_llm_url: '',
    vt_llm_api_key: '',
    vt_llm_model: '',
    vt_schedule_enabled: '0',
    vt_schedule_start: '02:00',
    vt_schedule_end: '06:00',
    vt_schedule_days: '0,1,2,3,4,5,6'
  };

  async function loadPrefs() {
    const res = await fetch(API + '/preferences');
    const loaded = await res.json();
    prefs = Object.assign({
      theme: 'dark',
      chat_bg: 'tinted',
      date_format: 'DD/MM/YYYY',
      font_size: 'medium',
      language: 'auto',
      stats_palette: 'default',
      global_stats_hidden: '',
      vt_enabled: '0',
      vt_stt_url: '',
      vt_stt_api_key: '',
      vt_stt_model: '',
      vt_language: 'auto',
      vt_prompt: '',
      vt_replacements: '',
      vt_convert_wav: 'auto',
      vt_stream_enabled: '0',
      vt_timeout: '300',
      vt_cleanup_enabled: '0',
      vt_llm_url: '',
      vt_llm_api_key: '',
      vt_llm_model: '',
      vt_schedule_enabled: '0',
      vt_schedule_start: '02:00',
      vt_schedule_end: '06:00',
      vt_schedule_days: '0,1,2,3,4,5,6'
    }, loaded);
    const resolvedLang = resolveLanguage(prefs.language);
    await ensureLocaleLoaded(resolvedLang);
    applyPrefs();
    applyDOMTranslations();
    if (typeof syncSettingsUI === 'function') {
      syncSettingsUI();
    }
  }

  function applyPrefs() {
    document.documentElement.dataset.theme = prefs.theme;
    document.documentElement.dataset.chatBg = prefs.chat_bg || 'tinted';
    const scheme = prefs.theme === 'light' ? 'light' : 'dark';
    document.documentElement.style.colorScheme = scheme;
    document.getElementById('meta-color-scheme').content = scheme;
    document.getElementById('date-picker-input').style.colorScheme = scheme;
    const sizeMap = { small: '13px', medium: '15px', large: '17px' };
    document.documentElement.style.setProperty('--font-size', sizeMap[prefs.font_size] || '15px');
    const landMap = { small: '280px', medium: '320px', large: '360px' };
    const portMap = { small: '230px', medium: '260px', large: '295px' };
    const landSize = landMap[prefs.font_size] || '320px';
    document.documentElement.style.setProperty('--media-w-land', landSize);
    document.documentElement.style.setProperty('--media-w-port', portMap[prefs.font_size] || '260px');
    document.documentElement.style.setProperty('--media-grid-size', landSize);
    document.documentElement.dataset.fontSize = prefs.font_size || 'medium';
    document.documentElement.dataset.statsPalette = prefs.stats_palette || 'default';
    document.querySelectorAll('.pref-btn').forEach(btn => {
      btn.classList.toggle('active', prefs[btn.dataset.pref] === btn.dataset.value);
    });
    document.querySelectorAll('.stats-palette-select').forEach(sel => {
      sel.value = prefs.stats_palette || 'default';
    });
    const langSelect = document.getElementById('pref-language');
    if (langSelect) {
      langSelect.value = prefs.language || 'auto';
    }
    const vtFieldMap = {
      'vt-stt-url': 'vt_stt_url',
      'vt-stt-api-key': 'vt_stt_api_key',
      'vt-stt-model': 'vt_stt_model',
      'vt-language': 'vt_language',
      'vt-prompt': 'vt_prompt',
      'vt-replacements': 'vt_replacements',
      'vt-convert-wav': 'vt_convert_wav',
      'vt-timeout': 'vt_timeout',
      'vt-llm-url': 'vt_llm_url',
      'vt-llm-api-key': 'vt_llm_api_key',
      'vt-llm-model': 'vt_llm_model',
      'vt-schedule-start': 'vt_schedule_start',
      'vt-schedule-end': 'vt_schedule_end'
    };
    const vtFieldDefaults = {
      vt_language: 'auto',
      vt_convert_wav: 'auto',
      vt_stream_enabled: '0',
      vt_timeout: '300',
      vt_schedule_start: '02:00',
      vt_schedule_end: '06:00'
    };
    Object.entries(vtFieldMap).forEach(([elId, key]) => {
      const el = document.getElementById(elId);
      if (el && document.activeElement !== el) {
        el.value = prefs[key] || vtFieldDefaults[key] || '';
      }
    });
    if (typeof syncVtScheduleDaysUI === 'function') {
      syncVtScheduleDaysUI();
    }
    if (typeof syncSettingsUI === 'function') {
      syncSettingsUI();
    }
    if (typeof syncGlobalStatsVisibilityUI === 'function') {
      syncGlobalStatsVisibilityUI();
    }
    if (typeof refreshVoiceTranscribeButtons === 'function') {
      refreshVoiceTranscribeButtons();
    }
  }
  const MAX_WINDOW = 150;
  const videoThumbCache = new Map();
  const MAX_CONCURRENT_VIDEO_PROBES = 2;
  let activeVideoProbes = 0;
  const videoProbeQueue = [];

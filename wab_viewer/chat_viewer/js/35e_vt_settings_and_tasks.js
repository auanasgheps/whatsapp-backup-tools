// ---- voice transcription: settings form, schedule & task log -----------

  // Settings form persistence
  const _vtInputBindings = [
    ['vt-stt-url', 'vt_stt_url'],
    ['vt-stt-api-key', 'vt_stt_api_key'],
    ['vt-stt-model', 'vt_stt_model'],
    ['vt-language', 'vt_language'],
    ['vt-prompt', 'vt_prompt'],
    ['vt-replacements', 'vt_replacements'],
    ['vt-convert-wav', 'vt_convert_wav'],
    ['vt-timeout', 'vt_timeout'],
    ['vt-llm-url', 'vt_llm_url'],
    ['vt-llm-api-key', 'vt_llm_api_key'],
    ['vt-llm-model', 'vt_llm_model'],
    ['vt-schedule-start', 'vt_schedule_start'],
    ['vt-schedule-end', 'vt_schedule_end']
  ];
  _vtInputBindings.forEach(([elId, prefKey]) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.addEventListener('change', async () => {
      const prevVal = prefs[prefKey] ?? '';
      const val = el.value.trim();
      let errEl = el.parentElement ? el.parentElement.querySelector('.vt-inline-status[data-vt-validation-error="1"]') : null;
      if (errEl) errEl.remove();
      try {
        const res = await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: prefKey, value: val })
        });
        if (!res.ok) {
          const d = await res.json().catch(() => ({}));
          el.value = prevVal;
          if (el.parentElement) {
            errEl = document.createElement('div');
            errEl.className = 'vt-inline-status is-error';
            errEl.dataset.vtValidationError = '1';
            errEl.setAttribute('role', 'alert');
            errEl.textContent = d.error || 'Invalid value';
            el.parentElement.appendChild(errEl);
          }
        } else {
          prefs[prefKey] = val;
          refreshVoiceTranscribeButtons();
          if (prefKey === 'vt_schedule_start' || prefKey === 'vt_schedule_end') {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
        el.value = prevVal;
      }
    });
  });

  function _bindTestConnection(btnId, statusId, kind, urlId, keyId, modelId) {
    const btn = document.getElementById(btnId);
    const statusEl = document.getElementById(statusId);
    if (!btn || !statusEl) return;
    btn.addEventListener('click', async () => {
      const url = (document.getElementById(urlId)?.value || '').trim();
      const apiKey = (document.getElementById(keyId)?.value || '').trim();
      const model = (document.getElementById(modelId)?.value || '').trim();
      btn.disabled = true;
      btn.classList.add('is-loading');
      statusEl.style.display = 'block';
      statusEl.textContent = t('vt.testing');
      try {
        const res = await fetch(API + '/transcribe/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ kind, url, api_key: apiKey, model })
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          const modelsHint = data.models && data.models.length
            ? ` (${data.models.slice(0, 3).join(', ')})`
            : '';
          statusEl.textContent = t('vt.test_ok', { endpoint: data.probed }) + modelsHint;
        } else {
          statusEl.textContent = t('vt.test_fail', { error: data.error || 'Failed' });
        }
      } catch (err) {
        statusEl.textContent = t('vt.test_fail', { error: err?.message || 'Network error' });
      } finally {
        btn.disabled = false;
        btn.classList.remove('is-loading');
      }
    });
  }
  _bindTestConnection('vt-test-stt-btn', 'vt-test-stt-status', 'stt', 'vt-stt-url', 'vt-stt-api-key', 'vt-stt-model');
  _bindTestConnection('vt-test-llm-btn', 'vt-test-llm-status', 'llm', 'vt-llm-url', 'vt-llm-api-key', 'vt-llm-model');

  // ---- Schedule Day Pills & Task Log UI ----------------------------------

  function syncVtScheduleDaysUI() {
    const container = document.getElementById('vt-schedule-days');
    if (!container) return;
    const raw = (prefs.vt_schedule_days || '0,1,2,3,4,5,6').split(',').map(s => s.trim()).filter(Boolean);
    const activeSet = new Set(raw);
    container.querySelectorAll('.vt-day-pill').forEach(btn => {
      const isOn = activeSet.has(btn.dataset.day);
      btn.classList.toggle('active', isOn);
      btn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
    });
  }

  const vtSchedDaysEl = document.getElementById('vt-schedule-days');
  if (vtSchedDaysEl) {
    vtSchedDaysEl.addEventListener('click', async (e) => {
      const btn = e.target.closest('.vt-day-pill');
      if (!btn) return;
      const day = btn.dataset.day;
      const cur = new Set((prefs.vt_schedule_days || '0,1,2,3,4,5,6').split(',').map(s => s.trim()).filter(Boolean));
      if (cur.has(day)) {
        if (cur.size <= 1) return; // keep at least one day selected
        cur.delete(day);
      } else {
        cur.add(day);
      }
      const nextVal = Array.from(cur).sort().join(',');
      const prevVal = prefs.vt_schedule_days;
      prefs.vt_schedule_days = nextVal;
      syncVtScheduleDaysUI();
      try {
        const res = await fetch(API + '/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: 'vt_schedule_days', value: nextVal })
        });
        if (!res.ok) {
          prefs.vt_schedule_days = prevVal;
          syncVtScheduleDaysUI();
          return;
        }
        loadVtTasksAndSchedule();
      } catch (_) {
        prefs.vt_schedule_days = prevVal;
        syncVtScheduleDaysUI();
      }
    });
  }

  function _formatTaskTimestamp(epochSec) {
    if (!epochSec) return '';
    try {
      const d = new Date(epochSec * 1000);
      return d.toLocaleString(undefined, {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
      });
    } catch (_) {
      return '';
    }
  }

  function _formatTaskDuration(startSec, endSec) {
    if (!startSec || !endSec || endSec < startSec) return '';
    const diff = endSec - startSec;
    if (diff < 60) return `${diff}s`;
    const mins = Math.floor(diff / 60);
    const rem = diff % 60;
    return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`;
  }

  async function loadVtTasksAndSchedule() {
    const listEl = document.getElementById('vt-tasks-list');
    const badgeEl = document.getElementById('vt-schedule-status-badge');
    const flaggedEl = document.getElementById('vt-schedule-flagged-count');
    const runNowBtn = document.getElementById('vt-run-scheduled-btn');
    const retryAllBtn = document.getElementById('vt-tasks-retry-all-btn');
    try {
      const res = await fetch(API + '/transcribe/tasks?limit=50');
      if (!res.ok) return;
      const data = await res.json();
      const sched = data.scheduler || {};
      const tasks = Array.isArray(data.tasks) ? data.tasks : [];

      if (badgeEl) {
        badgeEl.className = 'vt-status-pill';
        if (!sched.enabled) {
          badgeEl.textContent = t('vt.schedule_disabled');
        } else if (sched.in_window) {
          badgeEl.classList.add('is-active');
          badgeEl.textContent = t('vt.schedule_in_window');
        } else {
          badgeEl.textContent = t('vt.schedule_outside_window', {
            start: sched.start || '02:00',
            end: sched.end || '06:00'
          });
        }
      }
      if (flaggedEl) {
        flaggedEl.textContent = t('vt.flagged_chats_count', { count: sched.flagged_chats || 0 });
      }
      if (runNowBtn) {
        runNowBtn.disabled = Boolean(sched.running) || !isVtConfigured() || !(sched.flagged_chats > 0);
      }
      const ffmpegHintEl = document.getElementById('vt-ffmpeg-hint');
      if (ffmpegHintEl && typeof data.ffmpeg_available === 'boolean') {
        const showHint = !data.ffmpeg_available && (prefs.vt_convert_wav || 'auto') !== 'off';
        ffmpegHintEl.style.display = showHint ? 'block' : 'none';
      }

      const hasFailedTasks = Boolean(data.has_failed_chats);
      if (retryAllBtn) {
        retryAllBtn.style.display = hasFailedTasks ? 'inline-block' : 'none';
        retryAllBtn.disabled = Boolean(sched.running) || !isVtConfigured();
      }
      const railTasksBadge = document.getElementById('settings-rail-tasks-badge');
      if (railTasksBadge) {
        railTasksBadge.textContent = String(tasks.length);
        railTasksBadge.classList.toggle('is-hidden', tasks.length === 0);
      }
      const subSched = document.getElementById('settings-sub-vt-schedule');
      if (subSched) {
        subSched.dataset.taskCount = String(tasks.length);
        const winText = sched.enabled
          ? `${sched.start || '02:00'}–${sched.end || '06:00'}`
          : t('vt.off');
        subSched.textContent = tasks.length > 0 ? `${winText} · ${tasks.length}` : winText;
      }

      if (!listEl) return;
      listEl.innerHTML = '';
      if (!tasks.length) {
        const emptyDiv = document.createElement('div');
        emptyDiv.id = 'vt-tasks-empty';
        emptyDiv.className = 'vt-tasks-empty';
        emptyDiv.textContent = t('vt.task_log_empty');
        listEl.appendChild(emptyDiv);
        return;
      }

      tasks.forEach(tk => {
        const row = document.createElement('div');
        row.className = 'vt-task-item';

        const main = document.createElement('div');
        main.className = 'vt-task-main';

        const hdr = document.createElement('div');
        hdr.className = 'vt-task-header';

        const chatSpan = document.createElement('span');
        chatSpan.className = 'vt-task-chat';
        chatSpan.textContent = tk.chat_name || tk.chat_id;
        chatSpan.title = tk.chat_name || tk.chat_id;
        hdr.appendChild(chatSpan);

        const trigSpan = document.createElement('span');
        trigSpan.className = 'vt-task-trigger';
        trigSpan.textContent = t('vt.trigger_' + tk.trigger);
        hdr.appendChild(trigSpan);

        const statusSpan = document.createElement('span');
        statusSpan.className = 'vt-status-pill is-' + tk.status;
        statusSpan.textContent = t('vt.status_' + tk.status);
        hdr.appendChild(statusSpan);

        main.appendChild(hdr);

        const meta = document.createElement('div');
        meta.className = 'vt-task-meta';
        const countsText = `${tk.completed} / ${tk.total}`
          + (tk.failed > 0 ? ` · ${t('vt.failed_count', { count: tk.failed })}` : '');
        const countsSpan = document.createElement('span');
        countsSpan.textContent = countsText;
        meta.appendChild(countsSpan);

        const tsText = _formatTaskTimestamp(tk.started_at);
        if (tsText) {
          const tsSpan = document.createElement('span');
          tsSpan.textContent = tsText;
          meta.appendChild(tsSpan);
        }
        const durText = _formatTaskDuration(tk.started_at, tk.finished_at);
        if (durText) {
          const durSpan = document.createElement('span');
          durSpan.textContent = durText;
          meta.appendChild(durSpan);
        }
        main.appendChild(meta);

        if (tk.error_msg) {
          const errDiv = document.createElement('div');
          errDiv.className = 'vt-task-err';
          errDiv.textContent = tk.error_msg;
          main.appendChild(errDiv);
        }

        row.appendChild(main);

        if (tk.can_retry) {
          const actions = document.createElement('div');
          actions.className = 'vt-task-actions';
          const retryBtn = document.createElement('button');
          retryBtn.type = 'button';
          retryBtn.className = 'pref-btn vt-task-retry-btn';
          retryBtn.textContent = t('vt.retry');
          retryBtn.disabled = Boolean(sched.running) || !isVtConfigured();
          retryBtn.addEventListener('click', async () => {
            retryBtn.disabled = true;
            retryBtn.classList.add('is-loading');
            try {
              const r = await fetch(API + `/transcribe/tasks/${tk.id}/retry`, { method: 'POST' });
              const d = await r.json().catch(() => ({}));
              if (r.ok && d.total > 0) {
                _vtBatchRunning = true;
                _vtBatchPaused = false;
                _startVtProgressPoll();
              }
              loadVtTasksAndSchedule();
            } catch (_) {
              retryBtn.disabled = false;
            } finally {
              retryBtn.classList.remove('is-loading');
            }
          });
          actions.appendChild(retryBtn);
          row.appendChild(actions);
        }

        listEl.appendChild(row);
      });
    } catch (_) {}
  }

  const vtRunSchedBtn = document.getElementById('vt-run-scheduled-btn');
  if (vtRunSchedBtn) {
    vtRunSchedBtn.addEventListener('click', async () => {
      vtRunSchedBtn.disabled = true;
      vtRunSchedBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/run-scheduled', { method: 'POST' });
        if (res.ok) {
          const data = await res.json().catch(() => ({}));
          if (data.flagged_chats > 0) {
            _startVtProgressPoll();
          } else {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
      } finally {
        vtRunSchedBtn.classList.remove('is-loading');
        vtRunSchedBtn.disabled = false;
      }
    });
  }

  const vtRetryAllBtn = document.getElementById('vt-tasks-retry-all-btn');
  if (vtRetryAllBtn) {
    vtRetryAllBtn.addEventListener('click', async () => {
      vtRetryAllBtn.disabled = true;
      vtRetryAllBtn.classList.add('is-loading');
      try {
        const res = await fetch(API + '/transcribe/tasks/retry-failed', { method: 'POST' });
        if (res.ok) {
          const data = await res.json().catch(() => ({}));
          if (data.queued_chats > 0) {
            _startVtProgressPoll();
          } else {
            loadVtTasksAndSchedule();
          }
        }
      } catch (_) {
      } finally {
        vtRetryAllBtn.classList.remove('is-loading');
        vtRetryAllBtn.disabled = false;
      }
    });
  }

  const vtTasksRefreshBtn = document.getElementById('vt-tasks-refresh-btn');
  if (vtTasksRefreshBtn) {
    vtTasksRefreshBtn.addEventListener('click', loadVtTasksAndSchedule);
  }

  const vtTasksClearBtn = document.getElementById('vt-tasks-clear-btn');
  if (vtTasksClearBtn) {
    vtTasksClearBtn.addEventListener('click', async () => {
      vtTasksClearBtn.disabled = true;
      try {
        await fetch(API + '/transcribe/tasks', { method: 'DELETE' });
        loadVtTasksAndSchedule();
      } catch (_) {
      } finally {
        vtTasksClearBtn.disabled = false;
      }
    });
  }

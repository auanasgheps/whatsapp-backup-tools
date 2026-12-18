"use strict";
// Import panel: upload WhatsApp export zips and follow the background job.
// All server data is written with textContent; no markup is ever built from strings.
(function (root) {
  var U = root.WabUI, el = U.el;
  var $ = function (id) { return document.getElementById(id); };
  var S = { token: null, enabled: false, files: [], running: false, importReq: 0, timer: null, onDone: null };

  function note(msg) {
    var n = $("import-note");
    n.textContent = msg || "";
    n.hidden = !msg;
  }

  async function call(path, opts) {
    var r;
    try { r = await fetch(path, opts); }
    catch (e) { throw new Error("Could not reach the server. Is wab-import serve still running?"); }
    var body = null;
    try { body = await r.json(); } catch (e) { /* non-JSON error */ }
    if (!r.ok) {
      var err = new Error((body && body.error) || "Request failed (" + r.status + ")");
      err.status = r.status;
      throw err;
    }
    return body;
  }

  function refresh() {
    var ok = S.enabled && !S.running;
    $("import-files").disabled = !S.enabled;
    $("import-me").disabled = !S.enabled;
    $("import-order").disabled = !S.enabled;
    $("import-drop").classList.toggle("disabled", !S.enabled);
    $("import-start").disabled = !(ok && S.files.length);
    $("import-start").textContent = S.running ? "Importing\u2026" : "Start import";
    var list = $("import-selected");
    list.replaceChildren();
    S.files.forEach(function (f) { list.appendChild(el("li", null, f.name + " (" + U.fmtSize(f.size) + ")")); });
  }

  function addFiles(fileList) {
    if (!S.enabled || S.running) return;
    Array.prototype.forEach.call(fileList, function (f) {
      if (!/\.zip$/i.test(f.name)) { note("Only .zip files can be imported: " + f.name); return; }
      S.files.push(f);
      note("");
    });
    refresh();
  }

  function renderJob(job) {
    var ul = $("import-results");
    ul.replaceChildren();
    job.results.forEach(function (r) {
      var text = r.ok ? "OK " + r.name + ": " + r.added + " added, " + r.skipped + " skipped"
                      : "FAILED " + r.name + ": " + (r.error || "unknown error");
      ul.appendChild(el("li", r.ok ? "import-ok" : "import-fail", text));
    });
    if (job.state === "running" && job.current) note("Importing " + job.current + "\u2026");
  }

  function stopPolling() {
    clearTimeout(S.timer);
    S.timer = null;
  }

  async function poll() {
    var tok = ++S.importReq;
    stopPolling();
    try {
      var job = await call("/api/import/job", { headers: { Accept: "application/json" } });
      if (tok !== S.importReq) return;
      renderJob(job);
      S.running = job.state === "running";
      if (S.running) {
        S.timer = setTimeout(poll, 1000);
      } else {
        note("");
        if (job.results.length && S.onDone) S.onDone();
      }
    } catch (e) {
      if (tok !== S.importReq) return;
      S.running = false;
      note(e.message);
    }
    refresh();
  }

  async function start(ev) {
    ev.preventDefault();
    if (!S.enabled || S.running || !S.files.length) return;
    var fd = new FormData();
    S.files.forEach(function (f) { fd.append("files", f, f.name); });
    $("import-me").value.split("\n").forEach(function (line) {
      if (line.trim()) fd.append("me", line.trim());
    });
    fd.append("date_order", $("import-order").value);
    S.running = true;
    note("");
    $("import-results").replaceChildren();
    refresh();
    try {
      await call("/api/import", { method: "POST", headers: { "X-Import-Token": S.token }, body: fd });
      S.files = [];
      $("import-files").value = "";
      await poll();
    } catch (e) {
      if (e.status === 409) { note(e.message); await poll(); return; }
      S.running = false;
      note(e.message);
      refresh();
    }
  }

  async function open() {
    $("import-panel").hidden = false;
    note("");
    try {
      var st = await call("/api/import/status", { headers: { Accept: "application/json" } });
      S.enabled = !!st.enabled;
      S.token = st.token;
      if (!S.enabled) note(st.reason || "Import is not available.");
      if (S.enabled && !$("import-me").value.trim()) $("import-me").value = st.identities.join("\n");
      S.running = !!st.running;
      refresh();
      if (S.running) poll();
    } catch (e) {
      S.enabled = false;
      note(e.message);
      refresh();
    }
  }

  function close() {
    $("import-panel").hidden = true;
    S.importReq++;
    stopPolling();
    $("import-open").focus();
  }

  function init(onDone) {
    S.onDone = onDone;
    $("import-open").addEventListener("click", function () {
      if ($("import-panel").hidden) open(); else close();
    });
    $("import-close").addEventListener("click", close);
    $("import-form").addEventListener("submit", start);
    $("import-files").addEventListener("change", function () { addFiles(this.files); this.value = ""; });
    var drop = $("import-drop");
    drop.addEventListener("click", function () { if (S.enabled && !S.running) $("import-files").click(); });
    drop.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); drop.click(); }
    });
    drop.addEventListener("dragover", function (e) { e.preventDefault(); if (S.enabled) drop.classList.add("over"); });
    drop.addEventListener("dragleave", function () { drop.classList.remove("over"); });
    drop.addEventListener("drop", function (e) {
      e.preventDefault();
      drop.classList.remove("over");
      if (e.dataTransfer) addFiles(e.dataTransfer.files);
    });
    refresh();
  }

  root.WabImport = { init: init };
})(window);

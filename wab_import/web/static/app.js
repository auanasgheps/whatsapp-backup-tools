"use strict";
(function () {
  var U = window.WabUI, el = U.el;
  var $ = function (id) { return document.getElementById(id); };
  var PAGE = 50;

  var S = {
    convs: [], conv: null, msgs: [], hasMore: false, hasNewer: false,
    req: 0, gen: 0, paging: false, searchReq: 0, filterTimer: null, today: ""
  };

  function showBanner(node, msg) {
    node.textContent = msg || "";
    node.hidden = !msg;
  }

  async function api(path) {
    var r;
    try { r = await fetch(path, { headers: { Accept: "application/json" } }); }
    catch (e) { throw new Error("Could not reach the server. Is wab-import serve still running?"); }
    var body = null;
    try { body = await r.json(); } catch (e) { /* non-JSON error */ }
    if (!r.ok) throw new Error((body && body.error) || "Request failed (" + r.status + ")");
    return body;
  }

  // ---- conversation list ----
  async function loadConversations() {
    var q = $("filter").value.trim();
    try {
      var d = await api("/api/conversations" + (q ? "?q=" + encodeURIComponent(q) : ""));
      showBanner($("banner"), "");
      S.convs = d.conversations;
      renderList(q);
    } catch (e) { showBanner($("banner"), e.message); }
  }

  function renderList(q) {
    var ul = $("conv-list");
    ul.replaceChildren();
    $("count").textContent = S.convs.length + (S.convs.length === 1 ? " chat" : " chats");
    var empty = $("list-empty");
    empty.hidden = S.convs.length > 0;
    if (!S.convs.length) {
      empty.textContent = q ? "No chats match your filter."
        : "No conversations yet. Import a chat export with: wab-import add <export.zip>";
    }
    S.convs.forEach(function (c) {
      var li = el("li");
      var b = el("button", "conv" + (S.conv && S.conv.id === c.id ? " active" : ""));
      b.type = "button";
      b.setAttribute("aria-label", "Open " + c.title);
      var top = el("div", "conv-top");
      top.appendChild(el("span", "conv-title", c.title));
      top.appendChild(el("span", "conv-time", U.fmtListTime(c.last_sent_at, S.today)));
      var bot = el("div", "conv-bot");
      bot.appendChild(el("span", "badge", c.platform || "chat"));
      bot.appendChild(el("span", "conv-snip", c.snippet || ""));
      b.appendChild(top); b.appendChild(bot);
      b.addEventListener("click", function () { openConversation(c); });
      li.appendChild(b); ul.appendChild(li);
    });
  }

  // ---- message pane ----
  function openImage(url, name) {
    $("lightbox-img").src = url;
    $("lightbox-img").alt = name;
    $("lightbox").hidden = false;
    $("lightbox-close").focus();
  }
  function closeImage() {
    if ($("lightbox").hidden) return false;
    $("lightbox").hidden = true;
    $("lightbox-img").removeAttribute("src");
    return true;
  }

  // Anything that changes which conversation/window is shown invalidates
  // in-flight paging requests and frees the paging flag.
  function newGen() { S.gen++; S.paging = false; }

  function enterPane(c) {
    newGen();
    S.conv = c; S.msgs = []; S.hasMore = false; S.hasNewer = false;
    $("title").textContent = c.title;
    $("subtitle").textContent = (c.is_group ? "Group \u00b7 " : "") + c.message_count + " messages";
    $("pane-head").hidden = false;
    $("pane-empty").hidden = true;
    $("messages").hidden = false;
    $("scope-this").disabled = false;
    showBanner($("pane-banner"), "");
    $("app").classList.remove("show-list");
    renderList($("filter").value.trim());
  }

  function paneMessage(msg) {
    var box = $("msg-list");
    box.replaceChildren(el("p", "empty", msg));
  }

  // prepend: content was added above, keep the viewport anchored.
  // Otherwise (append / fresh render) scrollTop is left untouched.
  function renderPane(prepend) {
    var sc = $("messages");
    var prevH = sc.scrollHeight, prevT = sc.scrollTop;
    if (!S.msgs.length) paneMessage("No messages in this conversation.");
    else U.renderMessages($("msg-list"), S.msgs, !!S.conv.is_group, openImage);
    $("older").hidden = !S.hasMore;
    $("newer").hidden = !S.hasNewer;
    if (prepend) sc.scrollTop = prevT + (sc.scrollHeight - prevH);
  }

  async function openConversation(c, aroundId) {
    var tok = ++S.req;
    newGen();
    var ok = false;
    try {
      var d = aroundId != null
        ? await api("/api/conversations/" + c.id + "/around/" + aroundId)
        : await api("/api/conversations/" + c.id + "/messages?limit=" + PAGE);
      if (tok !== S.req) return false;
      enterPane(c);
      S.msgs = d.messages; S.hasMore = !!d.has_more; S.hasNewer = !!d.has_more_after;
      renderPane(false);
      ok = true;
      var sc = $("messages");
      var anchor = aroundId != null && d.anchor_id != null
        ? $("msg-list").querySelector('[data-id="' + Number(d.anchor_id) + '"]') : null;
      if (anchor) {
        anchor.scrollIntoView({ block: "center" });
        anchor.classList.add("highlight");
        setTimeout(function () { anchor.classList.remove("highlight"); }, 2500);
      } else {
        sc.scrollTop = sc.scrollHeight;
      }
      if (aroundId != null && !anchor) showBanner($("pane-banner"), "That message is no longer available.");
    } catch (e) {
      if (tok !== S.req) return false;
      if (S.conv && S.conv.id === c.id) showBanner($("pane-banner"), e.message);
      else showBanner($("banner"), e.message);
    }
    return ok;
  }

  async function loadOlder() {
    if (S.paging || !S.hasMore || !S.msgs.length) return;
    S.paging = true;
    var gen = S.gen, cid = S.conv.id;
    var first = S.msgs[0];
    try {
      var d = await api("/api/conversations/" + cid + "/messages?limit=" + PAGE +
        "&before=" + encodeURIComponent(first.sent_at + "|" + first.id));
      if (gen !== S.gen || !S.conv || S.conv.id !== cid) return;
      S.msgs = d.messages.concat(S.msgs);
      S.hasMore = !!d.has_more;
      renderPane(true);
      showBanner($("pane-banner"), "");
    } catch (e) { if (gen === S.gen) showBanner($("pane-banner"), e.message); }
    finally { if (gen === S.gen) S.paging = false; }
  }

  async function loadNewer() {
    if (S.paging || !S.hasNewer || !S.msgs.length) return;
    S.paging = true;
    var gen = S.gen, cid = S.conv.id;
    var last = S.msgs[S.msgs.length - 1];
    try {
      var d = await api("/api/conversations/" + cid + "/around/" + last.id);
      if (gen !== S.gen || !S.conv || S.conv.id !== cid) return;
      var seen = {};
      S.msgs.forEach(function (m) { seen[m.id] = true; });
      d.messages.forEach(function (m) { if (!seen[m.id]) S.msgs.push(m); });
      S.hasNewer = !!d.has_more_after;
      renderPane(false);
      showBanner($("pane-banner"), "");
    } catch (e) { if (gen === S.gen) showBanner($("pane-banner"), e.message); }
    finally { if (gen === S.gen) S.paging = false; }
  }

  async function jumpToDate(ev) {
    ev.preventDefault();
    var v = $("date").value;
    if (!S.conv || !v) return;
    var tok = ++S.req;
    newGen();
    try {
      var d = await api("/api/conversations/" + S.conv.id + "/date/" + encodeURIComponent(v));
      if (tok !== S.req) return;
      if (d.message_id == null) showBanner($("pane-banner"), "No messages on or after " + v + ".");
      else await openConversation(S.conv, d.message_id);
    } catch (e) { if (tok === S.req) showBanner($("pane-banner"), e.message); }
  }

  // ---- search ----
  function clearResults() {
    $("results").hidden = true; $("results-head").hidden = true;
    $("results").replaceChildren();
    $("conv-list").hidden = false;
    $("list-empty").hidden = S.convs.length > 0;
  }

  // Build the snippet with the match highlighted using DOM nodes only.
  function snippetNode(text, q) {
    var span = el("span", "conv-snip");
    var i = text.toLowerCase().indexOf(q.toLowerCase());
    if (i < 0 || !q) { span.textContent = text; return span; }
    span.appendChild(document.createTextNode(text.slice(0, i)));
    span.appendChild(el("mark", null, text.slice(i, i + q.length)));
    span.appendChild(document.createTextNode(text.slice(i + q.length)));
    return span;
  }

  async function runSearch(ev) {
    ev.preventDefault();
    var q = $("q").value.trim();
    if (!q) { clearResults(); return; }
    var stok = ++S.searchReq;
    var scopeThis = document.querySelector('input[name="scope"]:checked').value === "this" && S.conv;
    try {
      var d = await api("/api/search?q=" + encodeURIComponent(q) +
        (scopeThis ? "&conversation=" + S.conv.id : ""));
      if (stok !== S.searchReq) return;
      showBanner($("banner"), "");
      var ul = $("results");
      ul.replaceChildren();
      d.results.forEach(function (r) {
        var li = el("li");
        var b = el("button", "conv result");
        b.type = "button";
        b.setAttribute("aria-label", "Open message in " + r.conversation_title);
        var top = el("div", "conv-top");
        top.appendChild(el("span", "conv-title", r.conversation_title));
        top.appendChild(el("span", "conv-time", U.dayKey(r.sent_at) + " " + U.fmtTime(r.sent_at)));
        var bot = el("div", "conv-bot");
        if (r.sender_name) bot.appendChild(el("span", "badge", r.sender_name));
        bot.appendChild(snippetNode(r.snippet || "", q));
        b.appendChild(top); b.appendChild(bot);
        b.addEventListener("click", function () {
          var c = S.convs.find(function (x) { return x.id === r.conversation_id; }) ||
            { id: r.conversation_id, title: r.conversation_title, is_group: true, message_count: "" };
          openConversation(c, r.message_id);
        });
        li.appendChild(b); ul.appendChild(li);
      });
      $("results-title").textContent = d.results.length
        ? d.results.length + " result" + (d.results.length === 1 ? "" : "s")
        : "No messages match \u201c" + q + "\u201d.";
      $("results-head").hidden = false;
      ul.hidden = false;
      $("conv-list").hidden = true; $("list-empty").hidden = true;
      $("app").classList.add("show-list");
    } catch (e) { if (stok === S.searchReq) showBanner($("banner"), e.message); }
  }

  // ---- wiring ----
  function init() {
    var n = new Date();
    S.today = n.getFullYear() + "-" + String(n.getMonth() + 1).padStart(2, "0") + "-" +
      String(n.getDate()).padStart(2, "0");
    $("filter").addEventListener("input", function () {
      clearTimeout(S.filterTimer);
      S.filterTimer = setTimeout(loadConversations, 200);
    });
    $("search-form").addEventListener("submit", runSearch);
    $("results-close").addEventListener("click", clearResults);
    $("date-form").addEventListener("submit", jumpToDate);
    $("older").addEventListener("click", loadOlder);
    $("newer").addEventListener("click", loadNewer);
    $("back").addEventListener("click", function () { $("app").classList.add("show-list"); });
    $("lightbox-close").addEventListener("click", closeImage);
    $("lightbox").addEventListener("click", function (e) { if (e.target === this) closeImage(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && closeImage()) e.preventDefault(); });
    $("messages").addEventListener("scroll", function () {
      if (this.scrollTop < 40 && S.hasMore) loadOlder();
    });
    $("app").classList.add("show-list");
    if (window.WabImport) window.WabImport.init(loadConversations);
    loadConversations();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

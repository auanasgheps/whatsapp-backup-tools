"use strict";
// Pure helpers and DOM builders. All data goes in via textContent / DOM APIs.
(function (root) {
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  var PALETTE = 12;

  // Stored strings are local times; never go through Date parsing of the string.
  function dayKey(s) { return s ? String(s).slice(0, 10) : ""; }
  function fmtTime(s) { return s && s.length >= 16 ? s.slice(11, 16) : ""; }
  function fmtDay(key) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(key || "");
    if (!m) return key || "";
    var y = +m[1], mo = +m[2], d = +m[3];
    var wd = DAYS[new Date(Date.UTC(y, mo - 1, d)).getUTCDay()];
    return wd + ", " + d + " " + MONTHS[mo - 1] + " " + y;
  }
  function fmtListTime(s, todayKey) {
    if (!s) return "";
    return dayKey(s) === todayKey ? fmtTime(s) : dayKey(s);
  }
  function fmtSize(n) {
    if (typeof n !== "number" || !isFinite(n) || n < 0) return "";
    var u = ["B", "KB", "MB", "GB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 || n >= 10 ? Math.round(n) : Math.round(n * 10) / 10) + " " + u[i];
  }
  function colorClass(id) {
    var h = (Number(id) || 0) * 2654435761 % 4294967296;
    return "c" + (Math.abs(h >>> 0) % PALETTE);
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function attachmentNode(a, openImage) {
    var wrap = el("div", "att att-" + a.kind);
    if (a.status !== "ok") {
      wrap.classList.add("att-missing");
      wrap.appendChild(el("span", "placeholder", "media not included in export"));
      return wrap;
    }
    var url = "/media/" + a.id;
    if (a.kind === "image" || a.kind === "sticker" || a.kind === "gif") {
      var b = el("button", "img-btn");
      b.type = "button";
      b.setAttribute("aria-label", "Open image" + (a.name ? " " + a.name : ""));
      var img = el("img");
      img.src = url; img.alt = a.name || "image"; img.loading = "lazy";
      b.appendChild(img);
      b.addEventListener("click", function () { openImage(url, a.name || ""); });
      wrap.appendChild(b);
    } else if (a.kind === "audio" || a.kind === "video") {
      var p = el(a.kind);
      p.controls = true; p.preload = "none"; p.src = url;
      if (a.kind === "video") p.classList.add("video");
      wrap.appendChild(p);
    } else {
      var link = el("a", "file", (a.name || "attachment") + (a.size != null ? " (" + fmtSize(a.size) + ")" : ""));
      link.href = url; link.download = a.name || "";
      wrap.appendChild(link);
    }
    return wrap;
  }

  function messageNode(m, isGroup, openImage) {
    if (m.kind === "system") {
      var s = el("div", "sys");
      s.dataset.id = m.id;
      s.appendChild(el("span", null, m.text || ""));
      return s;
    }
    var self = !!(m.sender && m.sender.is_self);
    var row = el("div", "msg " + (self ? "self" : "other"));
    row.dataset.id = m.id;
    var bubble = el("div", "bubble");
    if (!self && isGroup && m.sender) {
      bubble.appendChild(el("div", "sender " + colorClass(m.sender.id), m.sender.name || "Unknown"));
    }
    (m.attachments || []).forEach(function (a) { bubble.appendChild(attachmentNode(a, openImage)); });
    if (m.text) bubble.appendChild(el("div", "text", m.text));
    var t = el("time", "time", fmtTime(m.sent_at));
    t.setAttribute("datetime", m.sent_at || "");
    bubble.appendChild(t);
    row.appendChild(bubble);
    return row;
  }

  // Wipes and rebuilds a message list, inserting date dividers.
  function renderMessages(container, msgs, isGroup, openImage) {
    container.replaceChildren();
    var last = "";
    msgs.forEach(function (m) {
      var k = dayKey(m.sent_at);
      if (k !== last) {
        last = k;
        container.appendChild(el("div", "divider", fmtDay(k)));
      }
      container.appendChild(messageNode(m, isGroup, openImage));
    });
  }

  root.WabUI = {
    dayKey: dayKey, fmtTime: fmtTime, fmtDay: fmtDay, fmtListTime: fmtListTime,
    fmtSize: fmtSize, colorClass: colorClass, el: el,
    messageNode: messageNode, renderMessages: renderMessages
  };
})(typeof window !== "undefined" ? window : globalThis);

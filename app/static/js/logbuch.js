/* Empfangslogbuch: gehoerten Satelliten samt Betriebsart per Knopf eintragen (/api/logbuch) */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var out = $("log-liste"); if (!out) { return; }
  var entries = [], days = 3, busy = false, note = null, editing = null, loaded = false;
  var SAME = 30 * 60000;

  function make(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function key(n) { n = String(n || "").trim(); return n.replace(/^0+/, "") || n; }
  function mhz(hz) { return hz ? (hz / 1e6).toFixed(3).replace(".", ",") + " MHz" : ""; }
  function when(ms) { var d = new Date(ms).toISOString(); return d.slice(8, 10) + "." + d.slice(5, 7) + "." + d.slice(0, 4) + " " + d.slice(11, 16) + " UTC"; }
  function call(method, url, body) {
    return fetch(url, { method: method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { if (!r.ok) { throw new Error(typeof d.detail === "string" ? d.detail : "Fehler " + r.status); } return d; }); });
  }
  function message(text) { $("log-meldung").textContent = text || ""; $("log-meldung").hidden = !text; }
  function changed() { paint(); buttons(); document.dispatchEvent(new Event("orbit-logbuch")); }
  function load() {
    return call("GET", "/api/logbuch").then(function (d) { entries = d.entries; days = d.heard_days; loaded = true; message(""); changed(); })
      .catch(function (e) { message("Logbuch nicht geladen: " + e.message); });
  }

  // ---------- Eintragen ----------
  function same(s, at) {
    return entries.filter(function (e) { return e.norad_id === key(s.norad_id) && e.kind === (s.kind || "") && e.downlink_hz === (s.downlink_hz || null) && Math.abs(e.at - at) < SAME; })[0];
  }
  function add(s) {
    if (!s || busy) { return; }
    busy = true; buttons();
    call("POST", "/api/logbuch", { norad_id: String(s.norad_id), name: s.name, kind: s.kind || "", rig_mode: s.rig_mode || "", downlink_hz: s.downlink_hz || null, el: s.el == null ? null : s.el, at: s.at ? Math.round(s.at) : null })
      .then(function () { busy = false; return load(); })
      .catch(function (e) { busy = false; buttons(); message("Nicht eingetragen: " + e.message); $("ic705-log").scrollIntoView({ behavior: "smooth", block: "center" }); });
  }
  function button(b, s) {
    if (!b) { return; }
    b.hidden = !s; if (!s) { return; }
    var done = same(s, s.at || Date.now()), label = done ? "Im Logbuch" : "Ins Logbuch";
    b.disabled = !!done || busy || !loaded; if (b.textContent !== label) { b.textContent = label; }
    b.title = done ? "Eingetragen am " + when(done.at) : [s.name, mhz(s.downlink_hz), s.kind || s.rig_mode].filter(Boolean).join(", ") + " eintragen";
  }
  function sb(what) { return window.OrbitSB && window.OrbitSB[what] ? window.OrbitSB[what]() : null; }
  function buttons() { button($("sb-log"), sb("now")); button($("sb-l-log"), sb("last")); }
  $("sb-log").addEventListener("click", function () { add(sb("now")); });
  $("sb-l-log").addEventListener("click", function () { add(sb("last")); });

  // ---------- Liste ----------
  function saveNote(e, text) {
    editing = null; if (text === e.note) { paint(); return; }
    call("PATCH", "/api/logbuch/" + e.id, { note: text }).then(load).catch(function (x) { message("Notiz nicht gespeichert: " + x.message); paint(); });
  }
  function paint() {
    if (editing) { return; }
    var top = out.scrollTop; out.textContent = "";
    $("log-zahl").textContent = entries.length === 1 ? "1 Eintrag" : entries.length + " Einträge";
    if (!entries.length) { out.appendChild(make("p", "sb-leer", "Noch nichts eingetragen. „Ins Logbuch“ steht oben beim laufenden und beim zuletzt gehörten Satelliten.")); return; }
    entries.forEach(function (e) {
      var r = make("div", "log-zeile"), a = make("div", "log-kopf"), b = make("div", "log-fuss"), n = make("button", "log-notiz", e.note || "Notiz"), x = make("button", "log-weg", "Löschen");
      a.appendChild(make("strong", "", e.name)); a.appendChild(make("span", "", [e.downlink_hz ? mhz(e.downlink_hz) : "", e.kind, e.rig_mode && e.rig_mode !== e.kind ? e.rig_mode : ""].filter(Boolean).join(" ")));
      n.type = x.type = "button"; n.classList.toggle("ist-leer", !e.note); n.title = "Notiz bearbeiten";
      n.addEventListener("click", function () {
        var i = make("input", "icom-input log-eingabe"), end = false; editing = e.id; i.value = e.note; i.maxLength = 300; i.setAttribute("aria-label", "Notiz zu " + e.name);
        function finish(save) { if (end) { return; } end = true; if (save) { saveNote(e, i.value.trim()); } else { editing = null; paint(); } }
        i.addEventListener("keydown", function (k) { if (k.key === "Enter") { finish(true); } else if (k.key === "Escape") { finish(false); } }); i.addEventListener("blur", function () { finish(true); });
        n.replaceWith(i); i.focus();
      });
      x.addEventListener("click", function () {
        if (!x.classList.contains("ist-sicher")) { x.classList.add("ist-sicher"); x.textContent = "Wirklich löschen?"; setTimeout(function () { x.classList.remove("ist-sicher"); x.textContent = "Löschen"; }, 4000); return; }
        x.disabled = true; call("DELETE", "/api/logbuch/" + e.id).then(load).catch(function (f) { message("Nicht gelöscht: " + f.message); load(); });
      });
      b.appendChild(make("span", "", when(e.at) + (e.el != null ? ", " + e.el + "°" : ""))); b.appendChild(n); b.appendChild(x);
      r.appendChild(a); r.appendChild(b); out.appendChild(r);
    });
    out.scrollTop = top;
  }

  /* Eintrag der letzten drei Tage zu einem Satelliten, sonst undefined (Liste ist neueste zuerst) */
  window.OrbitLog = { heard: function (norad) { var k = key(norad), from = Date.now() - days * 86400000; return entries.filter(function (e) { return e.norad_id === k && e.at >= from; })[0]; }, when: when };
  load(); setInterval(buttons, 1000); setInterval(load, 60000);
})();

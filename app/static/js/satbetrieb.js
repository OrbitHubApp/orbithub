/* OrbitHub Satelliten-Betrieb: Automatik, hoerbare Satelliten und Betriebsarten umschalten.
 * Mit Automatik ueber /api/rig/live/*, ohne Automatik ueber /api/rig/tracking/start. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var box = $("sb"); if (!box) { return; }
  var live = null, track = null, over = null, sky = null, tx = {}, heardModes = {}, wantSat = null, wantMode = null, busy = false, oops = "", oopsEnd = 0;
  var peek = null, shown = "", last = null, skyEnd = 0;
  var satSig = "", modeSig = "", lastNorad, lastTrack = null, first = true;

  function make(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text != null) { e.textContent = text; } return e; }
  function mhz(hz) { return hz ? (hz / 1e6).toFixed(3).replace(".", ",") : ""; }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function span(iso) { var s = Math.max(0, Math.round((new Date(iso) - Date.now()) / 1000)), h = Math.floor(s / 3600); return h ? h + ":" + pad(Math.floor(s % 3600 / 60)) + ":" + pad(s % 60) : Math.floor(s / 60) + ":" + pad(s % 60); }
  function clock(iso) { return new Date(iso).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }); }
  function post(url, body) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { if (!r.ok) { throw new Error(d.detail || "Fehler " + r.status); } return d; }); });
  }
  function fail(msg) { oops = msg; oopsEnd = Date.now() + 8000; wantSat = wantMode = null; load(); }
  function again() { [300, 1000, 2200].forEach(function (ms) { setTimeout(load, ms); }); }
  function kind(text, mode, linear) {
    var x = (text + " " + mode).toLowerCase();
    if (linear || /linear|transponder/.test(x)) { return "Transponder"; }
    if (/sstv|ssdv/.test(x)) { return "Bilder (SSTV)"; }
    if (/aprs|digi/.test(x)) { return "APRS"; }
    if (/voice|crew|repeater|\bfm$/.test(x) && !/tlm|telemetry|beacon/.test(x)) { return /crew/.test(x) ? "Crew" : "Sprechfunk"; }
    if (/tlm|telem/.test(x)) { return "Telemetrie"; }
    if (/beacon|cw/.test(x)) { return "Bake"; }
    return "Daten";
  }

  // ---------- Zustand ----------
  function auto() { return !!(live && live.active); }
  function current() {
    if (wantSat && Date.now() < wantSat.end && wantSat.cur) { return wantSat.cur; }
    if (auto()) { return live.current; }
    if (!track || !track.active) { return null; }
    var u = ((over && over.upcoming) || []).filter(function (x) { return String(x.norad_id) === String(track.norad_id); })[0];
    return { key: String(track.norad_id), norad_id: String(track.norad_id), name: u ? u.satellite : (track.satellite_name || "").split(" (")[0], set: u && u.in_range ? u.next_pass.set : null, variants: [] };
  }
  // Hoerbar: mit Automatik laut Server, sonst nach Ueberflugliste
  function audible() {
    if (auto()) { return live.visible || []; }
    var now = Date.now();
    return ((over && over.upcoming) || []).filter(function (u) { return u.usable && new Date(u.next_pass.rise) <= now && new Date(u.next_pass.set) > now; })
      .map(function (u) { return { key: String(u.norad_id), name: u.satellite, set: u.next_pass.set, max: u.next_pass.max_el, modes: u.modes }; });
  }
  // Dieselbe Auswahl wie "Jetzt und demnaechst hoerbar" auf der Uebersicht: /api/globus, 14 Satelliten, 24 h
  function coming(have) {
    var now = Date.now(), all = sky ? sky.map(function (s) {
      var p = (s.passes || []).filter(function (x) { return x.set > now; })[0];
      return p && { norad_id: String(s.id), satellite: s.name, downlink_hz: s.downlink_hz, next_pass: p };
    }).filter(Boolean) : ((over && over.upcoming) || []).filter(function (u) { return u.usable && new Date(u.next_pass.rise) > now; });
    return all.filter(function (u) { return !have.some(function (h) { return h.key === String(u.norad_id); }); })
      .sort(function (a, b) { return new Date(a.next_pass.rise) - new Date(b.next_pass.rise); }).slice(0, Math.max(1, 14 - have.length));
  }
  function loadSky() {
    return fetch("/api/globus").then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); })
      .then(function (d) {
        sky = d.satellites || [];
        if (d.last && (!last || d.last.set >= last.set - 90000 || d.last.id === last.id)) { last = d.last; }
        var now = Date.now(); skyEnd = 0;
        sky.forEach(function (s) { (s.passes || []).forEach(function (p) { if (p.set > now && (!skyEnd || p.set < skyEnd)) { skyEnd = p.set; } }); });
        paint();
      }).catch(function () { setTimeout(loadSky, 20000); });
  }

  function skyOf(id) { return (sky || []).filter(function (s) { return String(s.id) === String(id); })[0]; }

  // ---------- Zuletzt gehoert (wie auf der Uebersicht) ----------
  function ago(m) { return m < 1 ? "gerade eben" : m < 60 ? "vor " + m + " min" : "vor " + Math.floor(m / 60) + " h " + pad(m % 60) + " min"; }
  function paintLast() {
    var now = Date.now();
    if (skyEnd && now > skyEnd + 5000) { skyEnd = 0; loadSky(); setTimeout(loadSky, 65000); } // Server rechnet minutenweise
    $("sb-letzter").hidden = !last; if (!last) { return; }
    text("sb-l-seit", ago(Math.max(0, Math.floor((now - last.set) / 60000)))); text("sb-l-name", last.name);
    text("sb-l-qrg", last.downlink_hz ? mhz(last.downlink_hz) + " " + (last.rig_mode || "") : "");
    text("sb-l-info", "Hörbar " + clock(last.rise) + " bis " + clock(last.set) + ", höchster Stand " + Math.round(last.max_el) + "°" + (last.tracked ? ", vom Funkgerät verfolgt" : "") + ".");
  }
  $("sb-l-melden").addEventListener("click", function () {
    if (last && window.OrbitReport) { window.OrbitReport({ name: (last.amsat[0] || {}).name || "", at: last.top, label: last.name + ", höchster Stand um " + clock(last.top) }); }
  });

  // Kopfhoerer hinter dem Namen: steht in den letzten drei Tagen im eigenen Logbuch
  function logged(n) { return window.OrbitLog && window.OrbitLog.heard(n); }
  function nameOf(name, n) {
    var e = make("strong", "", name), l = logged(n); if (!l) { return e; }
    var o = make("span", "ohr"); o.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 10V8a6 6 0 0 1 12 0v2"/><path class="voll" d="M1.4 9.4h3.2v4.8H3a1.6 1.6 0 0 1-1.6-1.6zM14.6 9.4h-3.2v4.8H13a1.6 1.6 0 0 0 1.6-1.6z"/></svg>'; o.title = "Von dir gehört: " + window.OrbitLog.when(l.at) + (l.kind ? ", " + l.kind : "");
    o.setAttribute("role", "img"); o.setAttribute("aria-label", o.title); e.appendChild(o); return e;
  }

  // ---------- Satelliten ----------
  function pickSat(v) {
    var c = current();
    wantMode = null; peek = null;
    if (auto()) {
      if (v && live.pinned_key === v.key) { return; }
      wantSat = { key: v ? v.key : "", end: Date.now() + 5000, cur: v ? (c && c.key === v.key ? c : Object.assign({ norad_id: v.key, variants: [] }, v)) : null };
      post("/api/rig/live/pin", { key: v ? v.key : "" }).then(again).catch(function (e) { fail("Umschalten nicht möglich: " + e.message); });
    } else {
      if (c && c.key === v.key) { return; }
      var m = v.modes.filter(function (x) { return x.downlink_hz && x.status !== "Not Heard"; })[0] || {};
      wantSat = { key: v.key, end: Date.now() + 5000, cur: { key: v.key, norad_id: v.key, name: v.name, set: v.set, variants: [] } };
      post("/api/rig/tracking/start", { norad_id: v.key, transponder_uuid: m.transponder_uuid || "", mode_override: m.rig_mode || "" }).then(again).catch(function (e) { fail("Umschalten nicht möglich: " + e.message); });
    }
    paint();
  }
  function paintSats() {
    var list = audible(), c = current(), pin = wantSat && Date.now() < wantSat.end ? wantSat.key : (live && live.pinned_key) || "", next = coming(list);
    var sig = JSON.stringify([auto(), c && c.key, pin, list.map(function (v) { return v.key; }).concat(next.map(function (u) { return u.norad_id; })).map(function (n) { return (logged(n) || {}).id; }), list.map(function (v) { return v.key; }), next.map(function (u) { return u.norad_id + u.next_pass.rise; })]), el = $("sb-sats");
    if (sig !== satSig) {
      satSig = sig; el.textContent = "";
      if (auto() && (list.length > 1 || pin)) {
        var a = make("button", "sb-zeile sb-frei"); a.type = "button"; a.setAttribute("aria-pressed", pin ? "false" : "true");
        a.appendChild(make("strong", "", "Automatisch")); a.appendChild(make("span", "", "der höchste zuerst"));
        a.addEventListener("click", function () { pickSat(null); }); el.appendChild(a);
      }
      list.forEach(function (v) {
        var b = make("button", "sb-zeile ist-hoerbar"); b.type = "button"; b.dataset.key = v.key;
        b.setAttribute("aria-pressed", c && c.key === v.key ? "true" : "false");
        b.appendChild(nameOf(v.name, v.key)); b.appendChild(make("span", "sb-hoch")); b.appendChild(make("span", "sb-zeit"));
        b.addEventListener("click", function () { pickSat(audible().filter(function (x) { return x.key === v.key; })[0] || v); }); el.appendChild(b);
      });
      if (!list.length && !next.length) { el.appendChild(make("p", "sb-leer", "Gerade ist kein gemeldeter Satellit hörbar.")); }
      next.forEach(function (u) {
        var d = make("button", "sb-zeile ist-bald"); d.type = "button"; d.dataset.norad = u.norad_id; d.dataset.rise = u.next_pass.rise; d.dataset.set = u.next_pass.set;
        d.title = "Aufgang " + clock(u.next_pass.rise) + ", höchster Stand " + Math.round(u.next_pass.max_el) + "°, Untergang " + clock(u.next_pass.set);
        d.appendChild(nameOf(u.satellite, u.norad_id)); d.appendChild(make("span", "sb-hoch", mhz(u.downlink_hz))); d.appendChild(make("span", "sb-zeit"));
        d.addEventListener("click", function () { peek = peek === u.norad_id ? null : u.norad_id; paint(); }); el.appendChild(d);
      });
    }
    list.forEach(function (v) {
      var b = el.querySelector('[data-key="' + v.key + '"]'); if (!b) { return; }
      var s = skyOf(v.key), hoch = v.el != null ? Math.round(v.el) + "°" : "bis " + Math.round(v.max) + "°";
      b.children[1].textContent = s && s.downlink_hz ? mhz(s.downlink_hz) : hoch; b.title = "Höhe " + hoch;
      b.children[2].textContent = v.set ? "noch " + span(v.set) : "";
    });
    el.querySelectorAll("[data-rise]").forEach(function (d) {
      var on = d.dataset.norad === shown ? "true" : "false"; if (d.getAttribute("aria-pressed") !== on) { d.setAttribute("aria-pressed", on); }
      var a = Number(d.dataset.rise) || Date.parse(d.dataset.rise), b = Number(d.dataset.set) || Date.parse(d.dataset.set), t = Date.now(); d.children[2].textContent = a <= t ? "noch " + span(b) : a - t < 3600000 ? "in " + span(a) : clock(a); });
  }

  // ---------- Betriebsarten ----------
  function loadTx(n) {
    if (tx[n]) { return; } tx[n] = [];
    fetch("/api/rig/transponders?norad_id=" + encodeURIComponent(n)).then(function (r) { return r.json(); }).then(function (d) { tx[n] = d.transponders || []; paint(); }).catch(function () { delete tx[n]; });
  }
  function loadHeard(n) {
    if (heardModes[n]) { return; } heardModes[n] = [];
    fetch("/api/amsat/modes?norad_id=" + encodeURIComponent(n)).then(function (r) { return r.json(); }).then(function (d) { heardModes[n] = d.modes || []; paint(); }).catch(function () { delete heardModes[n]; });
  }
  function choices(c) {
    var n = c.norad_id, out = [], own = (c.variants || []).filter(function (v) { return v.active && v.key.indexOf("__tx__") === 0; })[0];
    loadTx(n);
    if (auto()) {
      (c.variants || []).forEach(function (v) {
        if (v.key.indexOf("__tx__") !== 0) { out.push({ id: "v" + v.key, hz: v.downlink_hz, mode: v.rig_mode || "", name: kind(v.description, v.mode, false), heard: true, on: v.active, url: "/api/rig/live/variant", body: { norad_id: n, key: v.key } }); }
      });
    } else {
      loadHeard(n);
      (heardModes[n] || []).forEach(function (m) {
        out.push({ id: "t" + m.transponder_uuid + m.rig_mode, hz: m.downlink_hz, mode: m.rig_mode || "", name: kind(m.description, m.mode, false), text: m.description, heard: m.heard, url: "/api/rig/tracking/start", body: { norad_id: n, transponder_uuid: m.transponder_uuid, mode_override: m.rig_mode || "" } });
      });
    }
    (tx[n] || []).forEach(function (t) {
      var lo = t.downlink_low, hi = t.downlink_high || lo, mid = Math.round((lo + hi) / 2), on = !!own && own.key.indexOf("__tx__:" + t.uuid) === 0;
      if (!on && (!t.alive || !((lo >= 1e6 && hi <= 2e8) || (lo >= 4e8 && hi <= 47e7)))) { return; }
      var same = out.filter(function (v) { return v.mode === t.rig_mode && (v.hz === mid || (v.hz >= lo && v.hz <= hi)); })[0];
      if (same) { if (hi > lo) { same.hz = mid; same.name = "Transponder"; } return; }
      out.push({ id: "t" + t.uuid + t.rig_mode, hz: mid, mode: t.rig_mode || "", name: kind(t.description, t.mode, hi > lo), text: t.description, on: on,
        url: auto() ? "/api/rig/live/transponder" : "/api/rig/tracking/start", body: { norad_id: n, transponder_uuid: t.uuid } });
    });
    if (!auto() && track) {
      var hit = out.filter(function (v) { return v.text === track.transponder_description && v.mode === track.rig_mode; })[0] || out.filter(function (v) { return v.text === track.transponder_description; })[0];
      if (hit) { hit.on = true; }
    }
    if (wantMode && Date.now() < wantMode.end && wantMode.norad === n) { out.forEach(function (v) { v.on = v.id === wantMode.id; }); }
    return out;
  }
  function pickMode(v, n) {
    if (v.on) { return; }
    wantMode = { id: v.id, norad: n, end: Date.now() + 4000 }; paint();
    post(v.url, v.body).then(again).catch(function (e) { fail("Betriebsart nicht umgestellt: " + e.message); });
  }
  function paintModes() {
    var c = current(), el = $("sb-modes"), all = c ? choices(c) : [], sig = c ? c.norad_id + JSON.stringify(all.map(function (v) { return [v.id, v.hz, v.name, v.on]; })) : "-" + auto();
    $("sb-fuer").textContent = c ? c.name : "";
    if (sig === modeSig) { return; }
    modeSig = sig; var top = el.scrollTop; el.textContent = "";
    all.forEach(function (v) {
      var b = make("button", "sb-zeile sb-qrg"); b.type = "button"; b.setAttribute("aria-pressed", v.on ? "true" : "false");
      b.appendChild(make("strong", "", mhz(v.hz))); b.appendChild(make("span", "sb-was", v.name + (v.heard ? "" : ", nicht gemeldet"))); b.appendChild(make("span", "sb-art", v.mode));
      if (v.text) { b.title = v.text; }
      b.addEventListener("click", function () { pickMode(v, c.norad_id); }); el.appendChild(b);
    });
    if (!all.length) { el.appendChild(make("p", "sb-leer", c ? "Frequenzen werden geladen …" : auto() ? "Die Frequenzen erscheinen, sobald ein Satellit hörbar ist." : "Starte die Automatik oder tippe links einen hörbaren Satelliten an.")); }
    el.scrollTop = top;
    // passenden Dekoder anbieten
    var on = all.filter(function (v) { return v.on; })[0], d = $("sb-dekoder"), art = !on ? "" : on.mode.indexOf("CW") === 0 ? "cw" : /SSTV/.test(on.name) ? "sstv" : on.name === "APRS" ? "aprs" : "";
    d.hidden = !art; d.dataset.art = art; d.textContent = (art || "cw").toUpperCase() + "-Dekoder starten";
  }
  $("sb-dekoder").addEventListener("click", function () {
    var art = this.dataset.art, t = $(art + "-toggle"), card = $("ic705-" + art);
    if (t && !t.classList.contains("is-on")) { t.click(); }
    if (card) { card.scrollIntoView({ behavior: "smooth", block: "center" }); }
  });

  // ---------- Kopf ----------
  function text(id, t) { var e = $(id); if (e.textContent !== t) { e.textContent = t; } }
  function digits(t) { if (window.OrbitRoll) { window.OrbitRoll($("sb-zeit"), t); } else { $("sb-zeit").textContent = t; } }
  function paintHead() {
    var on = auto(), c = current(), n = live && live.next_up, next = coming([]).filter(function (u) { return new Date(u.next_pass.rise) > Date.now(); })[0], held = $("sb-held");
    if (!on && next) { n = { name: next.satellite, rise: next.next_pass.rise, set: next.next_pass.set, max_el: next.next_pass.max_el }; }
    if (!busy) { text("sb-auto", on ? "Automatik beenden" : "Alle automatisch verfolgen"); }
    $("sb-auto").setAttribute("aria-pressed", on ? "true" : "false"); $("sb-auto").classList.toggle("leise", on);
    // Angetippter kommender Satellit: nur Ansicht, das Funkgeraet bleibt unberuehrt
    var look = peek && coming([]).filter(function (u) { return u.norad_id === peek && new Date(u.next_pass.rise) > Date.now(); })[0];
    if (!look) { peek = null; }
    var soon = look || (n && coming([]).filter(function (u) { return u.norad_id === String(n.norad_id || n.key || "") || u.satellite === n.name; })[0]), sk = soon && skyOf(soon.norad_id);
    var qrg = sk && sk.downlink_hz ? mhz(sk.downlink_hz) + " MHz " + (sk.rig_mode || "") : "";
    held.classList.toggle("ist-live", !!c && !look); $("icom-report-btn").hidden = !c || !!look;
    shown = look ? look.norad_id : c || audible().length || !soon ? "" : soon.norad_id;
    if (look) {
      var lp = look.next_pass;
      text("sb-titel", look.satellite + " ist zu hören in"); digits(span(lp.rise));
      text("sb-satz", "Aufgang " + clock(lp.rise) + ", höchster Stand " + Math.round(lp.max_el) + "°, Untergang " + clock(lp.set) + "."); text("sb-qrg", qrg);
    } else if (c) {
      var v = audible().filter(function (x) { return x.key === c.key; })[0], m = choices(c).filter(function (x) { return x.on; })[0];
      text("sb-titel", c.name + (c.set ? " ist jetzt zu hören, noch" : " wird verfolgt")); digits(c.set ? span(c.set) : "–");
      text("sb-satz", c.set ? "Untergang " + clock(c.set) + (v && v.el != null ? ", steht jetzt " + Math.round(v.el) + "°" : "") + "." : "Gerade nicht über dem Funkhorizont.");
      text("sb-qrg", m ? mhz(m.hz) + " MHz " + m.mode : "");
    } else if (audible().length) {
      var h = audible()[0]; held.classList.add("ist-live");
      text("sb-titel", h.name + " ist jetzt zu hören, noch"); digits(h.set ? span(h.set) : "–");
      text("sb-satz", on ? "Das Funkgerät wird eingestellt." : "Tippe ihn in der Liste an oder starte die Automatik."); text("sb-qrg", h.modes && h.modes[0] && h.modes[0].downlink_hz ? mhz(h.modes[0].downlink_hz) + " MHz " + (h.modes[0].rig_mode || "") : "");
    } else if (n) {
      text("sb-titel", n.name + " ist zu hören in"); digits(span(n.rise));
      text("sb-satz", "Aufgang " + clock(n.rise) + (n.max_el ? ", höchster Stand " + Math.round(n.max_el) + "°" : "") + (n.set ? ", Untergang " + clock(n.set) : "") + "."); text("sb-qrg", qrg);
    } else { text("sb-titel", on ? "Automatik läuft" : "Kein Satellit gewählt"); digits("–"); text("sb-satz", on ? "Suche den nächsten Überflug …" : "Zurzeit ist kein Überflug gemeldet."); text("sb-qrg", ""); }
    var lage = oops && Date.now() < oopsEnd ? oops : on && live.error ? live.error : "";
    text("sb-lage", lage || (on && look && !c && n ? "Automatik läuft. Als Nächstes " + n.name + " um " + clock(n.rise) + "." : on ? "Automatik läuft." + (c ? (n ? " Danach " + n.name + " um " + clock(n.rise) + "." : "") : " Bis dahin bleibt die Rauschsperre zu.") : c ? "Von Hand gewählt, die Automatik ist aus." : "Automatik ist aus."));
    $("sb-lage").classList.toggle("ist-fehler", !!lage);
  }
  function paintOthers() {
    var g = $("ic705-andere"); if (!g) { return; }
    var c = current(), NS = "http://www.w3.org/2000/svg"; g.textContent = "";
    audible().forEach(function (v) {
      if (v.az == null || (c && c.key === v.key)) { return; }
      var r = 90 * (90 - v.el) / 90, a = v.az * Math.PI / 180, x = 100 + r * Math.sin(a), y = 100 - r * Math.cos(a), d = document.createElementNS(NS, "circle"), t = document.createElementNS(NS, "text");
      d.setAttribute("cx", x); d.setAttribute("cy", y); d.setAttribute("r", 4); t.setAttribute("x", x); t.setAttribute("y", y - 7); t.textContent = v.name;
      d.addEventListener("click", function () { pickSat(v); }); g.appendChild(d); g.appendChild(t);
    });
  }
  function paint() { if (!live) { return; } paintHead(); paintLast(); paintSats(); paintModes(); }

  function load() {
    return fetch("/api/rig/live/status").then(function (r) { return r.json(); }).then(function (d) {
      live = d.status || {}; track = d.tracking || {};
      if (wantSat && (Date.now() > wantSat.end || (wantSat.key ? (auto() ? (live.current || {}).key : String(track.norad_id)) === wantSat.key : !live.pinned_key))) { wantSat = null; }
      var c = current(); window.OrbitSBset = c && c.set ? { norad: String(c.norad_id), set: c.set } : null;
      document.dispatchEvent(new CustomEvent("ic705-live-status", { detail: d }));
      if (auto()) { document.body.dataset.liveActive = "1"; } else { delete document.body.dataset.liveActive; }
      if (live.hours && auto()) { $("ic705-live-hours").value = String(live.hours); }
      $("ic705-live-hours").disabled = auto();
      var norad = auto() && live.current ? live.current.norad_id : null;
      if (!first && norad && norad !== lastNorad) { window.ic705Chime(live.current.name + " hörbar"); }
      lastNorad = norad; first = false;
      var key = track.active ? track.norad_id + "|" + track.transponder_description : null;
      if (key !== lastTrack) { lastTrack = key; document.dispatchEvent(new Event("rig-tracking-changed")); }
      paint(); paintOthers();
    }).catch(function () {});
  }
  function start(hours) {
    busy = true; $("sb-auto").textContent = "Startet …"; wantSat = wantMode = null;
    return post("/api/rig/live/start", { hours: Number(hours) }).then(function () { busy = false; [200, 1500, 3000].forEach(function (ms) { setTimeout(load, ms); }); })
      .catch(function (e) { busy = false; fail("Start fehlgeschlagen: " + e.message); });
  }
  $("sb-auto").addEventListener("click", function () {
    if (busy) { return; }
    if (!auto()) { start($("ic705-live-hours").value); return; }
    busy = true; this.textContent = "Endet …";
    post("/api/rig/live/stop").then(function () { busy = false; wantSat = wantMode = null; load(); }).catch(function (e) { busy = false; fail("Beenden fehlgeschlagen: " + e.message); });
  });

  // Liste "Kommende 120 min": hoerbaren Satelliten umschalten statt die Automatik abzubrechen
  window.OrbitSB = { take: function (n) { var v = audible().filter(function (x) { return x.key === String(n); })[0]; if (!v) { return false; } pickSat(v); box.scrollIntoView({ behavior: "smooth", block: "start" }); return true; } };
  document.addEventListener("ic705-overview", function (e) { over = e.detail; paint(); });

  // ---------- Fuer das Logbuch: was laeuft gerade, was lief zuletzt ----------
  var used = {};
  window.OrbitSB.current = function () { return live ? current() : null; };
  window.OrbitSB.now = function () {
    if (!live) { return null; }
    var c = current(); if (!c) { return null; }
    var m = choices(c).filter(function (x) { return x.on; })[0], v = audible().filter(function (x) { return x.key === c.key; })[0], t = track && track.active && String(track.norad_id) === String(c.norad_id) ? track : null;
    if (!m && !t) { return null; }
    var s = { norad_id: c.norad_id, name: c.name, downlink_hz: m ? m.hz : null, rig_mode: m ? m.mode : t.rig_mode, kind: m ? m.name : kind(t.transponder_description, t.transponder_mode, false), el: v && v.el != null ? v.el : null };
    used[c.norad_id] = { t: Date.now(), s: s };
    return peek ? null : s;
  };
  window.OrbitSB.last = function () {
    if (!last) { return null; }
    var u = used[last.id], art = ((last.amsat[0] || {}).mode || "").split(" · ")[0];
    var s = u && u.t > last.rise - 60000 && u.t < last.set + 120000 ? u.s : { downlink_hz: last.downlink_hz, rig_mode: last.rig_mode, kind: /^[a-z]+\/[a-z]+$/i.test(art) ? "Transponder" : kind("", art, false) };
    return { norad_id: last.id, name: last.name, downlink_hz: s.downlink_hz, rig_mode: s.rig_mode, kind: s.kind, el: last.max_el, at: last.top };
  };
  document.addEventListener("orbit-logbuch", paint);

  // ---------- Glocke ----------
  var bellOn = $("ic705-bell-on"), bell = null, titleTimer = null, baseTitle = document.title;
  try { bellOn.checked = localStorage.getItem("ic705-bell") !== "0"; } catch (e) { bellOn.checked = true; }
  function audioCtx() {
    if (!bell) { try { bell = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { return null; } }
    if (bell.state === "suspended") { bell.resume(); }
    return bell;
  }
  document.addEventListener("click", audioCtx);
  function strike(c, t0, freq, vol) {
    [[1, 1], [2.76, 0.45], [5.4, 0.2]].forEach(function (p) {
      var o = c.createOscillator(), g = c.createGain();
      o.type = "sine"; o.frequency.value = freq * p[0];
      g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(vol * p[1], t0 + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t0 + 1.8 / p[0] + 0.4);
      o.connect(g); g.connect(c.destination); o.start(t0); o.stop(t0 + 2.4);
    });
  }
  window.ic705Chime = function (label, force) {
    if (!force && !bellOn.checked) { return; }
    var c = audioCtx();
    if (c) { strike(c, c.currentTime + 0.05, 784, 0.35); strike(c, c.currentTime + 0.37, 1047, 0.32); }
    if (label) { document.title = label + " – " + baseTitle; clearTimeout(titleTimer); titleTimer = setTimeout(function () { document.title = baseTitle; }, 60000); }
  };
  bellOn.addEventListener("change", function () { try { localStorage.setItem("ic705-bell", bellOn.checked ? "1" : "0"); } catch (e) {} });
  $("ic705-bell-test").addEventListener("click", function () { window.ic705Chime(null, true); });
  window.addEventListener("focus", function () { document.title = baseTitle; });

  // ---------- Start ----------
  var q = new URLSearchParams(window.location.search);
  if (q.get("live") === "1") {
    var h = q.get("hours") || "24"; q.delete("live"); q.delete("hours");
    window.history.replaceState(null, "", window.location.pathname + (q.toString() ? "?" + q : ""));
    start(h);
  }
  loadSky(); setInterval(loadSky, 300000);
  load(); setInterval(load, 3000); setInterval(paint, 1000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { load(); } });
})();

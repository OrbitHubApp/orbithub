/* OrbitHub Live-Globus: hoerbare Satelliten, Bahn und Empfangskreis rund um den eigenen Standort. */
(function () {
  "use strict";
  var root = document.getElementById("globus");
  if (!root || !window.d3 || !window.topojson) { return; }
  var de = root.dataset.lang !== "en";
  var T = de ? {
    now: "ist jetzt zu hören", next: "ist zu hören in", left: "noch", none: "In den nächsten 24 Stunden kein Überflug",
    rise: "Aufgang", set: "Untergang", max: "höchster Stand", el: "steht jetzt", az: "Richtung", loading: "Satelliten werden geladen …",
    empty: "Zurzeit ist kein Satellit bekannt, der gerade sendet.", err: "Satellitendaten sind gerade nicht erreichbar. Neuer Versuch in einer Minute.",
    ago: function (m) { return m < 1 ? "gerade eben" : m < 60 ? "vor " + m + " min" : "vor " + Math.floor(m / 60) + " h " + pad(m % 60) + " min"; }, was: "Hörbar", to: "bis", up: "höchster Stand", trk: "vom Funkgerät verfolgt",
    autoOn: "Alle automatisch verfolgen", autoOff: "Automatik beenden", autoWait: "Wird gestartet …", mute: "Rauschsperre zu.", auto: "Automatisch", nextUp: "Als Nächstes", tracks: "Verfolgt", at: "um", autoErr: "Automatik nicht erreichbar", gone: "ist gerade nicht hörbar", rigoff: "Funkgerät nicht erreichbar", dirs: ["Norden", "Nordosten", "Osten", "Südosten", "Süden", "Südwesten", "Westen", "Nordwesten"], comma: ","
  } : {
    now: "can be heard now", next: "can be heard in", left: "for", none: "No pass within the next 24 hours",
    rise: "Rise", set: "set", max: "maximum", el: "now at", az: "direction", loading: "Loading satellites …",
    empty: "No active satellite is known right now.", err: "Satellite data is unavailable. Trying again in a minute.",
    ago: function (m) { return m < 1 ? "just now" : m < 60 ? m + " min ago" : Math.floor(m / 60) + " h " + pad(m % 60) + " min ago"; }, was: "Audible", to: "to", up: "maximum", trk: "tracked by the radio",
    autoOn: "Track all automatically", autoOff: "Stop tracking", autoWait: "Starting …", mute: "Squelch closed.", auto: "Automatic", nextUp: "Next", tracks: "Tracking", at: "at", autoErr: "Automatic tracking unavailable", gone: "is not audible right now", rigoff: "Radio not reachable", dirs: ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"], comma: "."
  };
  var C = { sea: "#0B4645", grat: "#1E5F5C", land: "#F1FAF5", ink: "#072E2E", hot: "#FF4B33", ground: "#9FDCC3" };
  var D = Math.PI / 180, RE = 6371;
  var home = [parseFloat(root.dataset.lon), parseFloat(root.dataset.lat)];
  var cv = root.querySelector("canvas"), ctx = cv.getContext("2d");
  var el = function (id) { return document.getElementById("globus-" + id); };
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var base = [home[0] - 8, home[1] - 20], center = base.slice(), anim = null, moved = false;
  var R0 = 1, dirty = true, still = document.createElement("canvas"), stillAt = "", intro = 0;
  var drawn = 0, land = null, sats = [], sel = null, picked = false, skew = 0, W = 0, H = 0, R = 1, cx = 0, cy = 0, hits = [];
  var proj = d3.geoOrthographic().clipAngle(90).precision(0.5), path = d3.geoPath(proj, ctx);
  var grat = d3.geoGraticule().step([15, 15])();

  function now() { return Date.now() + skew; }
  function vec(p) { var a = p[0] * D, b = p[1] * D; return [Math.cos(b) * Math.cos(a), Math.cos(b) * Math.sin(a), Math.sin(b)]; }
  function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
  function lonlat(v) { return [Math.atan2(v[1], v[0]) / D, Math.asin(Math.max(-1, Math.min(1, v[2]))) / D]; }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function span(ms) {
    var s = Math.max(0, Math.round(ms / 1000)), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
    return h ? h + ":" + pad(m) + ":" + pad(s % 60) : m + ":" + pad(s % 60);
  }
  function clock(t) {
    var utc = (document.body.dataset.timeDisplay || "").toLowerCase() === "utc";
    return new Date(t).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: utc ? "UTC" : undefined });
  }
  function num(x, d) { return x.toFixed(d).replace(".", T.comma); }
  function mhz(hz) { return hz ? num(hz / 1e6, 3) : ""; }

  function at(s, t) {
    var f = (t - s.t0) / s.step, i = Math.floor(f), p = s.track;
    if (i < 0 || i >= p.length - 1) { return null; }
    f -= i;
    var a = s.v[i], b = s.v[i + 1], v = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f], n = Math.sqrt(dot(v, v));
    return { v: [v[0] / n, v[1] / n, v[2] / n], h: p[i][2] + (p[i + 1][2] - p[i][2]) * f };
  }
  function look(q) {
    var o = vec(home), c = Math.acos(Math.max(-1, Math.min(1, dot(o, q.v)))), k = RE / (RE + q.h), p = lonlat(q.v);
    var y = Math.sin((p[0] - home[0]) * D) * Math.cos(p[1] * D);
    var x = Math.cos(home[1] * D) * Math.sin(p[1] * D) - Math.sin(home[1] * D) * Math.cos(p[1] * D) * Math.cos((p[0] - home[0]) * D);
    return { el: Math.atan2(Math.cos(c) - k, Math.sin(c)) / D, az: (Math.atan2(y, x) / D + 360) % 360 };
  }
  function pass(s, t) { for (var i = 0; i < s.passes.length; i++) { if (s.passes[i].set > t) { return s.passes[i]; } } return null; }
  /* Laeuft gerade ein Ueberflug, den die Vorhersage (rechnet ab jetzt) nicht mehr kennt? Dann aus der Bahn ergaenzen. */
  function running(s, t) {
    var up = function (x) { var q = at(s, x); return q ? look(q).el : null; }, e = up(t);
    if (e === null || e < 10 || s.passes.some(function (p) { return p.rise <= t && p.set > t; })) { return; }
    var a = t, b = t, top = e, v;
    while ((v = up(a - 10000)) !== null && v >= 10) { a -= 10000; top = Math.max(top, v); }
    while ((v = up(b + 10000)) !== null && v >= 10) { b += 10000; top = Math.max(top, v); }
    if (v === null) { return; } /* geht nicht unter, z. B. geostationaer */
    s.passes = s.passes.filter(function (p) { return p.rise > b; });
    s.passes.unshift({ rise: a, set: b, max_el: top });
  }
  function heard(s, t) { var p = pass(s, t); return !!p && p.rise <= t; }

  function screen(v, h) {
    var a = center[0] * D, b = center[1] * D, f = R * (1 + Math.min(h, 2300) / RE);
    var e = -Math.sin(a) * v[0] + Math.cos(a) * v[1];
    var g = Math.cos(a) * v[0] + Math.sin(a) * v[1];
    var z = Math.cos(b) * g + Math.sin(b) * v[2], n = -Math.sin(b) * g + Math.cos(b) * v[2];
    var x = cx + f * e, y = cy - f * n;
    return { x: x, y: y, on: z > 0 || Math.hypot(x - cx, y - cy) > R };
  }
  function size() {
    var r = cv.getBoundingClientRect(), dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = r.width; H = r.height; cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (W < 620) { R = Math.min(W * 0.42, H * 0.42); cx = W / 2; cy = H * 0.47; }
    else { R = Math.min(H * 0.56, W * 0.5); cx = W * 0.52; cy = H * 0.57; }
    R0 = R; dirty = true; draw();
  }
  function line(from, to, step, s, w, dash) {
    var open = false; ctx.beginPath();
    for (var t = from; t <= to; t += step) {
      var q = at(s, t); if (!q) { open = false; continue; }
      var p = screen(q.v, q.h);
      if (!p.on) { open = false; continue; }
      if (open) { ctx.lineTo(p.x, p.y); } else { ctx.moveTo(p.x, p.y); open = true; }
    }
    ctx.lineWidth = w; ctx.setLineDash(dash || []); ctx.stroke(); ctx.setLineDash([]);
  }
  function tag(x, y, text, bg, fg) {
    ctx.font = "700 15px Archivo, sans-serif";
    var w = ctx.measureText(text).width + 16;
    if (x + w > W - 4) { x -= w + 44; }
    ctx.fillStyle = bg; ctx.beginPath(); ctx.roundRect(x, y - 13, w, 26, 7); ctx.fill(); ctx.fillStyle = fg; ctx.textBaseline = "middle"; ctx.fillText(text, x + 8, y + 1);
  }
  function craft(p, a, k) {
    ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(a); ctx.scale(k, k);
    ctx.lineWidth = 3; ctx.strokeStyle = "#fff"; ctx.fillStyle = C.ink;
    [-44, 24].forEach(function (x) { ctx.fillRect(x, -20, 20, 40); ctx.strokeRect(x, -20, 20, 40); });
    ctx.fillStyle = "#fff"; ctx.fillRect(-24, -3, 48, 6); ctx.fillRect(-8, -17, 16, 34); ctx.strokeStyle = C.ink; ctx.strokeRect(-8, -17, 16, 34);
    ctx.restore();
  }
  function draw() {
    if (!W) { return; }
    var t = now(); hits = [];
    var p1 = performance.now();
    ctx.clearRect(0, 0, W, H);
    proj.scale(R).translate([cx, cy]).rotate([-center[0], -center[1]]);
    var key = [center[0].toFixed(2), center[1].toFixed(2), R.toFixed(1), W, H, land ? 1 : 0, Math.floor(t / 60000)].join();
    if (key !== stillAt) { stillAt = key; paintStill(t); }
    ctx.drawImage(still, 0, 0, W, H);
    var h0 = screen(vec(home), 0), q = sel && at(sel, t);
    if (q) {
      var foot = Math.acos(RE / (RE + q.h)) / D;
      ctx.beginPath(); path(d3.geoCircle().center(lonlat(q.v)).radius(foot)());
      ctx.fillStyle = "rgba(255,75,51,.24)"; ctx.fill(); ctx.strokeStyle = C.hot; ctx.lineWidth = 2; ctx.stroke();
      var reach = drawn ? Math.min(1, (p1 - drawn) / 1400) : 1; reach = 1 - Math.pow(1 - reach, 3);
      ctx.strokeStyle = C.hot; line(t - 6 * 60000, t + (92 * reach) * 60000, 60000, sel, 3.5);
      if (!reduce.matches && reach === 1) { ctx.strokeStyle = "#fff"; ctx.lineDashOffset = -(p1 / 28) % 260; line(t, t + 92 * 60000, 60000, sel, 3.5, [14, 246]); ctx.lineDashOffset = 0; ctx.strokeStyle = C.hot; }
      var p = pass(sel, t);
      if (p && reach > 0.6) { ctx.lineCap = "round"; line(p.rise, p.set, 15000, sel, 12); ctx.lineCap = "butt"; }
    }
    sats.forEach(function (s) {
      var a = at(s, t); if (!a) { return; }
      var b = screen(a.v, a.h), on = heard(s, t); if (!b.on) { return; }
      hits.push({ x: b.x, y: b.y, s: s });
      if (on && h0.on) {
        ctx.beginPath(); ctx.moveTo(h0.x, h0.y); ctx.lineTo(b.x, b.y); ctx.strokeStyle = C.hot; ctx.lineWidth = 3; ctx.setLineDash([4, 7]); ctx.lineDashOffset = reduce.matches ? 0 : (p1 / 45) % 11; ctx.stroke(); ctx.setLineDash([]); ctx.lineDashOffset = 0;
      }
      if (on) { rings(b.x, b.y, 34, p1, 2, 1900); }
      if (s === sel) { return; }
      ctx.beginPath(); ctx.arc(b.x, b.y, on ? 9 : 5.5, 0, 7); ctx.fillStyle = on ? C.hot : C.ink; ctx.fill(); ctx.lineWidth = 2.5; ctx.strokeStyle = "#fff"; ctx.stroke();
      if (on) { tag(b.x + 16, b.y, s.name, C.hot, C.ink); hits.push({ x: b.x, y: b.y, s: s, w: 30 + s.name.length * 10 }); }
    });
    if (h0.on) { rings(h0.x, h0.y, 46, p1, 2, 3200); ctx.beginPath(); ctx.arc(h0.x, h0.y, 7, 0, 7); ctx.fillStyle = C.ink; ctx.fill(); ctx.lineWidth = 3; ctx.strokeStyle = "#fff"; ctx.stroke(); }
    if (q) {
      var m = screen(q.v, q.h), n = at(sel, t + 20000);
      if (m.on && n) { var o = screen(n.v, n.h); craft(m, Math.atan2(o.y - m.y, o.x - m.x), 0.82); tag(m.x + 34, m.y - 32, sel.name, C.ink, "#fff"); }
    }
  }
  /* Kugel, Land und Nachtseite: nur neu zeichnen, wenn sich die Ansicht aendert */
  function paintStill(t) {
    var dpr = cv.width / W, main = ctx, g = still.getContext("2d");
    if (still.width !== cv.width || still.height !== cv.height) { still.width = cv.width; still.height = cv.height; }
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H); path.context(g);
    g.beginPath(); g.arc(cx, cy, R, 0, 7); g.fillStyle = C.sea; g.fill();
    g.beginPath(); path(grat); g.strokeStyle = C.grat; g.lineWidth = 1.1; g.stroke();
    if (land) { g.beginPath(); path(land); g.fillStyle = C.land; g.fill(); }
    var d = (t - Date.UTC(2000, 0, 1, 12)) / 86400000, m = (357.529 + 0.98560028 * d) * D, l = (280.459 + 0.98564736 * d + 1.915 * Math.sin(m) + 0.02 * Math.sin(2 * m)) * D, e = 23.439 * D;
    var dec = Math.asin(Math.sin(e) * Math.sin(l)) / D, ra = Math.atan2(Math.cos(e) * Math.sin(l), Math.cos(l)) / D, gmst = (280.46062 + 360.98564737 * d) % 360;
    var sun = ((ra - gmst) % 360 + 540) % 360 - 180;
    g.beginPath(); path(d3.geoCircle().center([sun + 180, -dec]).radius(89.5)()); g.fillStyle = "rgba(7,46,46,.36)"; g.fill();
    path.context(main);
  }
  /* Ringe, die vom Standort oder einem hoerbaren Satelliten ausgehen */
  function rings(x, y, size, p1, n, speed) {
    if (reduce.matches) { return; }
    for (var i = 0; i < n; i++) {
      var f = (p1 / speed + i / n) % 1;
      ctx.beginPath(); ctx.arc(x, y, 6 + size * f, 0, 7); ctx.strokeStyle = "rgba(255,75,51," + (0.85 * (1 - f)).toFixed(2) + ")"; ctx.lineWidth = 2.5; ctx.stroke();
    }
  }
  function turn(to) {
    if (reduce.matches) { center = to; draw(); return; }
    var from = center.slice(), dl = ((to[0] - from[0] + 540) % 360) - 180, start = performance.now();
    window.cancelAnimationFrame(anim);
    (function step(ts) {
      var f = Math.min(1, Math.max(0, (ts - start) / 800)), e = 1 - Math.pow(1 - f, 3);
      center = [from[0] + dl * e, from[1] + (to[1] - from[1]) * e]; draw();
      if (f < 1) { anim = window.requestAnimationFrame(step); }
    })(start);
  }
  function goHome() { moved = false; el("heim").hidden = true; turn(base.slice()); }
  function choose(s, byHand) {
    if (s !== sel) { drawn = performance.now(); fresh(); } sel = s; if (byHand) { picked = true; }
    var q = at(s, now()), t = base.slice();
    if (byHand && q && !heard(s, now())) {
      var p = lonlat(q.v), c = vec(base);
      if (dot(c, q.v) < 0.3) { t = [p[0], p[1] * 0.6]; moved = true; el("heim").hidden = false; }
    }
    turn(t); text(); list(true); polar();
  }
  function fresh() {
    if (reduce.matches) { return; }
    [el("titel"), el("satz"), el("qrg")].forEach(function (e, i) { e.animate([{ opacity: 0, transform: "translateX(-14px)" }, { opacity: 1, transform: "none" }], { duration: 340, delay: i * 60, easing: "cubic-bezier(.2,.8,.2,1)", fill: "backwards" }); });
  }
  function digits(e, str) { if (window.OrbitRoll) { window.OrbitRoll(e, str); } else { e.textContent = str; } }
  function order(t) {
    return sats.filter(function (s) { return pass(s, t); }).sort(function (a, b) { return pass(a, t).rise - pass(b, t).rise; });
  }
  function auto(t) {
    if (live && live.active && live.current) { var c = sats.filter(function (s) { return s.id === live.current.norad_id; })[0]; if (c) { return c; } }
    var on = sats.filter(function (s) { return heard(s, t) && at(s, t); });
    if (on.length) { return on.sort(function (a, b) { return look(at(b, t)).el - look(at(a, t)).el; })[0]; }
    return order(t)[0] || sats[0];
  }
  function text() {
    if (!sel) { return; }
    var t = now(), p = pass(sel, t), q = at(sel, t);
    if (!p) { el("titel").textContent = sel.name; digits(el("zeit"), "–"); el("satz").textContent = T.none; }
    else if (p.rise <= t) {
      var l = q ? look(q) : { el: 0, az: 0 };
      el("titel").textContent = sel.name + " " + T.now + ", " + T.left; digits(el("zeit"), span(p.set - t));
      el("satz").textContent = T.set + " " + clock(p.set) + ", " + T.el + " " + num(l.el, 0) + "°, " + T.az + " " + T.dirs[Math.round(l.az / 45) % 8] + ".";
    } else {
      el("titel").textContent = sel.name + " " + T.next; digits(el("zeit"), span(p.rise - t));
      el("satz").textContent = T.rise + " " + clock(p.rise) + ", " + T.max + " " + num(p.max_el, 0) + "°, " + T.set + " " + clock(p.set) + ".";
    }
    el("melden").hidden = !(p && p.rise <= t && sel.amsat.length);
    el("text").classList.toggle("ist-live", !!p && p.rise <= t);
    el("qrg").textContent = sel.downlink_hz ? mhz(sel.downlink_hz) + " MHz " + (sel.rig_mode || "") : "";
    el("funk").href = "/ic705?satellite=" + encodeURIComponent(sel.id);
    el("pass").href = "/passes?satellite=" + encodeURIComponent(sel.id);
  }
  /* Polarplot oben rechts: Bahn des Ueberflugs, Position jetzt, alle hoerbaren Satelliten */
  var arc = null, NSVG = "http://www.w3.org/2000/svg";
  function dome(l) { var r = 48 * (90 - Math.max(0, l.el)) / 90, a = l.az * D; return [60 + r * Math.sin(a), 60 - r * Math.cos(a)]; }
  function arcOf(s, p) {
    var key = s.id + p.rise;
    if (arc && arc.key === key) { return arc; }
    var pts = [], el0 = function (x) { var q = at(s, x), l = q && look(q); return l && l.el >= 0 ? l : null; }, a = p.rise, b = p.set, l;
    while (a > p.rise - 900000 && el0(a - 10000)) { a -= 10000; }
    while (b < p.set + 900000 && el0(b + 10000)) { b += 10000; }
    for (var x = a; x <= b; x += 10000) { if ((l = el0(x))) { pts.push({ t: x, p: dome(l) }); } }
    return (arc = { key: key, pts: pts });
  }
  function dpath(pts) { return pts.length > 1 ? "M" + pts.map(function (q) { return q.p[0].toFixed(1) + " " + q.p[1].toFixed(1); }).join("L") : ""; }
  function polar() {
    if (!sel) { return; }
    var t = now(), p = pass(sel, t), q = at(sel, t), l = q && look(q), up = l && l.el >= 0, pts = p ? arcOf(sel, p).pts : [];
    el("polar").hidden = false;
    var here = up ? [{ p: dome(l) }] : [];
    el("p-bahn").setAttribute("d", dpath(pts.filter(function (x) { return x.t <= t; }).concat(here)));
    el("p-rest").setAttribute("d", dpath(here.concat(pts.filter(function (x) { return x.t > t; }))));
    var g = el("p-sats"); g.textContent = "";
    sats.forEach(function (s) {
      var on = heard(s, t), w = at(s, t); if (s === sel ? !up : !on || !w) { return; }
      var c = document.createElementNS(NSVG, "circle"), xy = dome(look(w)), n = document.createElementNS(NSVG, "title");
      c.setAttribute("cx", xy[0].toFixed(1)); c.setAttribute("cy", xy[1].toFixed(1)); c.setAttribute("r", s === sel ? 5 : 3.6);
      c.setAttribute("class", s === sel ? "gp-sat" : "gp-andere"); n.textContent = s.name; c.appendChild(n);
      c.addEventListener("click", function () { take(s); });
      if (s === sel) { g.appendChild(c); } else { g.insertBefore(c, g.firstChild); }
    });
    el("p-text").textContent = sel.name + (up ? " " + num(l.el, 0) + "°, " + T.dirs[Math.round(l.az / 45) % 8] : p ? " " + clock(p.rise) : "");
  }
  var rows = {}, sig = "", seen = false;
  function list() {
    var t = now(), all = order(t), top = all.slice(0, 14);
    var key = top.map(function (s) { return s.id + heard(s, t) + (s.logged ? s.logged.at : ""); }).join();
    if (key !== sig) {
      sig = key; rows = {}; el("liste").textContent = "";
      el("liste").classList.toggle("ruhig", seen); seen = true;
      top.forEach(function (s, n) {
        var b = document.createElement("button"); b.type = "button"; b.style.setProperty("--g-n", n);
        if (heard(s, t)) { b.className = "ist-hoerbar"; }
        ["name", "qrg", "wann"].forEach(function (k) { var e = document.createElement("span"); e.className = "g-" + k; b.appendChild(e); });
        b.children[0].textContent = s.name; b.children[1].textContent = mhz(s.downlink_hz);
        if (s.logged) { /* in den letzten drei Tagen im eigenen Logbuch */
          var o = document.createElement("span"), d = new Date(s.logged.at).toISOString(); o.className = "ohr"; o.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 10V8a6 6 0 0 1 12 0v2"/><path class="voll" d="M1.4 9.4h3.2v4.8H3a1.6 1.6 0 0 1-1.6-1.6zM14.6 9.4h-3.2v4.8H13a1.6 1.6 0 0 0 1.6-1.6z"/></svg>';
          o.title = (de ? "Von dir gehört: " : "Heard by you: ") + d.slice(8, 10) + "." + d.slice(5, 7) + "." + d.slice(0, 4) + " " + d.slice(11, 16) + " UTC" + (s.logged.kind ? ", " + s.logged.kind : "");
          o.setAttribute("role", "img"); o.setAttribute("aria-label", o.title); b.children[0].appendChild(o);
        }
        b.addEventListener("click", function () { take(s); });
        el("liste").appendChild(b); rows[s.id] = b;
      });
      if (!top.length) { el("liste").textContent = T.empty; }
    }
    top.forEach(function (s) { var p = pass(s, t), b = rows[s.id], on = s === sel ? "true" : "false"; if (b.getAttribute("aria-pressed") !== on) { b.setAttribute("aria-pressed", on); } b.children[2].textContent = p.rise <= t ? T.left + " " + span(p.set - t) : (p.rise - t < 3600000 ? "in " + span(p.rise - t) : clock(p.rise)); });
  }
  /* Zuletzt gehoerter Satellit: bleibt fest ueber der Liste stehen */
  var last = null;
  function lastSeen() {
    var t = now();
    sats.forEach(function (s) { /* gerade untergegangen: ohne neue Abfrage uebernehmen */
      var p = s.gone; if (heard(s, t)) { var q = pass(s, t); s.gone = { rise: q.rise, set: q.set, max_el: q.max_el }; return; }
      if (p && p.set <= t) {
        s.gone = null;
        var tracked = !!(live && live.active && was === s.id);
        if (s.amsat.length && (tracked || !(live && live.active)) && (!last || p.set > last.set)) {
          last = { id: s.id, name: s.name, downlink_hz: s.downlink_hz, rig_mode: s.rig_mode, amsat: s.amsat, rise: p.rise, set: p.set, top: (p.rise + p.set) / 2, max_el: p.max_el, tracked: tracked };
        }
      }
    });
    el("letzter").hidden = !last; if (!last) { return; }
    el("l-name").textContent = last.name; el("l-seit").textContent = T.ago(Math.max(0, Math.floor((t - last.set) / 60000)));
    el("l-qrg").textContent = last.downlink_hz ? mhz(last.downlink_hz) + " " + (last.rig_mode || "") : "";
    el("l-info").textContent = T.was + " " + clock(last.rise) + " " + T.to + " " + clock(last.set) + ", " + T.up + " " + num(last.max_el, 0) + "°" + (last.tracked ? ", " + T.trk : "") + ".";
  }
  /* Vorausgefuellter AMSAT-Bericht: OrbitHub sendet nichts selbst */
  var dlg = el("dialog"), form = el("form");
  function report(s, when) {
    var f = form.elements, iso = new Date(Math.min(when, now())).toISOString();
    f.SatName.textContent = "";
    s.amsat.forEach(function (a) { var o = document.createElement("option"); o.value = a.name; o.textContent = s.name + " [" + a.mode + "]"; f.SatName.appendChild(o); });
    el("d-datum").value = iso.slice(0, 10); f.SatTime.value = iso.slice(11, 16); f.SatReport.value = "Heard"; dlg.showModal();
  }
  el("melden").addEventListener("click", function () { report(sel, now()); });
  el("l-melden").addEventListener("click", function () { report(last, last.top); });
  el("d-zu").addEventListener("click", function () { dlg.close(); });
  dlg.addEventListener("click", function (e) { if (e.target === dlg) { dlg.close(); } });
  form.addEventListener("submit", function () {
    var d = el("d-datum").value.split("-"), f = form.elements;
    f.SatYear.value = d[0]; f.SatMonth.value = d[1]; f.SatDay.value = d[2]; window.setTimeout(function () { dlg.close(); }, 50);
  });
  function load() {
    fetch("/api/globus?satellite=" + encodeURIComponent(root.dataset.focus || "")).then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); }).then(function (d) {
      skew = d.now - Date.now();
      sats = d.satellites.map(function (s) { s.v = s.track.map(vec); running(s, d.now); return s; });
      if (d.last && (!last || d.last.set >= last.set - 90000 || d.last.id === last.id)) { last = d.last; }
      window.OrbitGlobus = { now: now, focus: d.focus || root.dataset.focus, sat: function (id) { return sats.filter(function (x) { return x.id === id; })[0]; }, at: function (x, t) { var q = at(x, t); return q && { p: lonlat(q.v), h: q.h, el: look(q).el }; } };
      document.dispatchEvent(new Event("orbit-globus"));
      var id = picked && sel ? sel.id : d.focus, f = sats.filter(function (s) { return s.id === id; })[0];
      sel = f || auto(now()); sig = "";
      arc = null;
      if (sel) { text(); list(); lastSeen(); polar(); draw(); } else { el("titel").textContent = T.empty; }
      window.setTimeout(load, 5 * 60000);
    }).catch(function () { if (!sats.length) { el("titel").textContent = T.err; } window.setTimeout(load, 60000); });
  }
  function rig() {
    if (document.hidden) { return; }
    fetch("/api/rig/state").then(function (r) { return r.json(); }).then(function (d) {
      digits(el("vfo"), d.reachable && d.frequency_hz ? mhz(d.frequency_hz) : "–");
      el("mode").textContent = d.reachable ? "MHz " + (d.mode || "") : T.rigoff;
    }).catch(function () { el("mode").textContent = T.rigoff; });
  }
  /* Automatik: Funkgeraet folgt allen hoerbaren Satelliten, Auswahl umschaltbar */
  var live = null, was = "", busy = false, wahlSig = "";
  function post(url, body) { return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }).then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); }); }
  /* Von Hand umschalten: Anzeige sofort, bis der Server nachgezogen hat gilt die Auswahl */
  var want = null, oops = "", oopsEnd = 0;
  function settle(st) {
    if (want && performance.now() > want.end) { want = null; }
    if (!want || !st.active) { return st; }
    if ((st.pinned_key || "") === want.key && (!want.key || (st.current || {}).key === want.key)) { return st; }
    st.pinned_key = want.key || null;
    if (want.cur) { st.current = want.cur; }
    return st;
  }
  function switchTo(key, name) {
    if (!live || !live.active) { return; }
    var v = live.visible.filter(function (x) { return x.key === key; })[0], c = live.current;
    var mine = want = { key: key, end: performance.now() + 5000, cur: !key ? null : c && c.key === key ? c : v ? Object.assign({ norad_id: key, variants: [] }, v) : null };
    picked = false; oops = ""; live = settle(live); showLive();
    post("/api/rig/live/pin", { key: key }).then(function () {
      [300, 1000, 2200].forEach(function (ms) { window.setTimeout(function () { liveState(); rig(); }, ms); });
    }).catch(function () {
      if (want === mine) { want = null; }
      oops = name + " " + T.gone; oopsEnd = performance.now() + 6000; liveState();
    });
  }
  /* Klick in Liste oder Globus: laeuft die Automatik und ist er hoerbar, wechselt auch das Funkgeraet */
  function take(s) {
    choose(s, true);
    if (!live || !live.active || !heard(s, now())) { return; }
    if (live.visible.length > 1 || (live.current || {}).key !== s.id) { switchTo(s.id, s.name); }
  }
  function showLive() {
    if (!live) { return; }
    var b = el("auto"), on = live.active, note = "";
    if (!busy) { b.textContent = on ? T.autoOff : T.autoOn; }
    b.setAttribute("aria-pressed", on ? "true" : "false"); root.classList.toggle("ist-automatik", on);
    if (on) {
      if (oops && performance.now() < oopsEnd) { note = oops; }
      else if (live.error) { note = live.error; }
      else if (live.current) { note = T.tracks + " " + live.current.name + ", " + num(live.current.el, 0) + "°"; }
      else if (live.next_up) { note = (live.muted ? T.mute + " " : "") + T.nextUp + " " + live.next_up.name + " " + T.at + " " + clock(live.next_up.rise); }
      else { note = T.autoWait; }
    }
    el("autotext").hidden = !note; el("autotext").textContent = note;
    var many = on && live.visible.length > 1, w = el("wahl"); w.hidden = !many;
    var key = many ? live.visible.map(function (v) { return v.key; }).join() + "|" + live.pinned_key + "|" + (live.current || {}).key : "";
    if (many && key !== wahlSig) {
      w.textContent = "";
      [{ key: "", name: T.auto }].concat(live.visible).forEach(function (v) {
        var c = document.createElement("button"), chosen = v.key ? live.pinned_key === v.key : !live.pinned_key;
        c.type = "button"; c.textContent = v.name; c.setAttribute("aria-pressed", chosen ? "true" : "false");
        if (v.key && live.current && live.current.key === v.key) { c.className = "laeuft"; }
        c.addEventListener("click", function () {
          var hit = sats.filter(function (x) { return x.id === v.key; })[0];
          if (hit) { choose(hit, false); }
          switchTo(v.key, v.name);
        });
        w.appendChild(c);
      });
    }
    wahlSig = key; showFreq();
  }
  /* Frequenzen des laufenden Satelliten: AMSAT-gemeldete zuerst, dann die uebrigen aktiven */
  var tx = {}, freqSig = "";
  function kind(text, mode, linear) {
    var x = (text + " " + mode).toLowerCase();
    if (linear || /linear|transponder/.test(x)) { return "Transponder"; }
    if (/sstv|ssdv/.test(x)) { return de ? "Bilder (SSTV)" : "Images (SSTV)"; }
    if (/aprs|digi/.test(x)) { return "APRS"; }
    if (/voice|crew|repeater|\bfm$/.test(x) && !/tlm|telemetry|beacon/.test(x)) { return /crew/.test(x) ? "Crew" : de ? "Sprechfunk" : "Voice"; }
    if (/tlm|telem/.test(x)) { return de ? "Telemetrie" : "Telemetry"; }
    if (/beacon|cw/.test(x)) { return de ? "Bake" : "Beacon"; }
    return de ? "Daten" : "Data";
  }
  function choices(c) {
    var out = (c.variants || []).filter(function (v) { return v.key.indexOf("__tx__") !== 0; }).map(function (v) {
      return { hz: v.downlink_hz, mode: v.rig_mode || "", name: kind(v.description, v.mode, false), on: v.active, url: "variant", body: { norad_id: c.norad_id, key: v.key } };
    }), own = (c.variants || []).filter(function (v) { return v.active && v.key.indexOf("__tx__") === 0; })[0];
    (tx[c.norad_id] || []).forEach(function (t) {
      var lo = t.downlink_low, hi = t.downlink_high || lo, mid = Math.round((lo + hi) / 2), on = !!own && own.key.indexOf("__tx__:" + t.uuid) === 0;
      if (!on && (!t.alive || !((lo >= 1e6 && hi <= 2e8) || (lo >= 4e8 && hi <= 47e7)))) { return; }
      var same = out.filter(function (v) { return v.mode === t.rig_mode && (v.hz === mid || (v.hz >= lo && v.hz <= hi)); })[0];
      if (same) { if (hi > lo) { same.hz = mid; same.name = "Transponder"; } return; }  /* eingestellt wird die Bandmitte */
      out.push({ hz: mid, mode: t.rig_mode || "", name: kind(t.description, t.mode, hi > lo), on: on, url: "transponder", body: { norad_id: c.norad_id, transponder_uuid: t.uuid } });
    });
    return out;
  }
  function showFreq() {
    var box = el("freq"), c = live && live.active && live.current;
    if (c && !tx[c.norad_id]) {
      tx[c.norad_id] = [];
      fetch("/api/rig/transponders?norad_id=" + encodeURIComponent(c.norad_id)).then(function (r) { return r.json(); }).then(function (d) { tx[c.norad_id] = d.transponders || []; showFreq(); }).catch(function () { delete tx[c.norad_id]; });
    }
    var all = c ? choices(c) : [], key = c ? c.norad_id + JSON.stringify(all) : "";
    box.hidden = all.length < 2;
    if (key === freqSig) { return; }
    freqSig = key; var top = box.scrollTop; box.textContent = "";
    all.forEach(function (v) {
      var b = document.createElement("button"), n = document.createElement("strong"), s = document.createElement("span");
      b.type = "button"; b.setAttribute("aria-pressed", v.on ? "true" : "false"); n.textContent = mhz(v.hz); s.textContent = v.name + (v.mode ? " " + v.mode : "");
      b.appendChild(n); b.appendChild(s);
      b.addEventListener("click", function () {
        box.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
        post("/api/rig/live/" + v.url, v.body).then(function () { window.setTimeout(function () { liveState(); rig(); }, 1500); }).catch(function () { freqSig = ""; liveState(); });
      });
      box.appendChild(b);
    });
    box.scrollTop = top;
  }
  function liveState() {
    if (document.hidden) { return Promise.resolve(); }
    return fetch("/api/rig/live/status").then(function (r) { return r.json(); }).then(function (d) { live = settle(d.status); if (live.active && live.current) { was = live.current.norad_id; } showLive(); }).catch(function () {});
  }
  el("auto").addEventListener("click", function () {
    if (busy) { return; }
    var start = !(live && live.active); busy = true; el("auto").textContent = start ? T.autoWait : "…"; picked = false;
    post(start ? "/api/rig/live/start" : "/api/rig/live/stop", start ? { hours: 24 } : {}).then(function (d) { live = d.status; busy = false; showLive(); window.setTimeout(liveState, 1500); rig(); })
      .catch(function () { busy = false; showLive(); el("autotext").hidden = false; el("autotext").textContent = T.autoErr; });
  });
  liveState(); window.setInterval(liveState, 4000);
  fetch("/api/rigs").then(function (r) { return r.json(); }).then(function (d) {
    d.rigs.forEach(function (r) { if (r.id === d.active) { el("rig").textContent = r.name; } });
  }).catch(function () {});
  fetch(root.dataset.land).then(function (r) { return r.json(); }).then(function (w) { land = topojson.feature(w, w.objects.land); if (!reduce.matches) { intro = performance.now(); } });

  var drag = null;
  cv.addEventListener("pointerdown", function (e) { drag = { x: e.clientX, y: e.clientY, c: center.slice(), far: false }; cv.setPointerCapture(e.pointerId); });
  cv.addEventListener("pointermove", function (e) {
    var r = cv.getBoundingClientRect();
    if (drag) {
      var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.hypot(dx, dy) > 5) { drag.far = true; }
      if (drag.far) {
        window.cancelAnimationFrame(anim); center = [drag.c[0] - dx / R / D * 0.8, Math.max(-85, Math.min(85, drag.c[1] + dy / R / D * 0.8))];
        moved = true; el("heim").hidden = false; draw();
      }
      return;
    }
    cv.style.cursor = near(e.clientX - r.left, e.clientY - r.top) ? "pointer" : "grab";
  });
  cv.addEventListener("pointerup", function (e) {
    var r = cv.getBoundingClientRect(), far = drag && drag.far; drag = null;
    if (!far) { var s = near(e.clientX - r.left, e.clientY - r.top); if (s) { take(s); } }
  });
  cv.addEventListener("pointercancel", function () { drag = null; });
  function near(x, y) {
    var best = null, d = 22;
    /* Namensschild zuerst: liegen zwei Satelliten dicht beieinander, ist es eindeutig */
    hits.forEach(function (h) { if (h.w && x > h.x + 12 && x < h.x + h.w && Math.abs(y - h.y) < 15) { best = h.s; } });
    if (best) { return best; }
    hits.forEach(function (h) { var k = Math.hypot(h.x - x, h.y - y); if (k < d) { d = k; best = h.s; } });
    return best;
  }
  el("heim").addEventListener("click", goHome);
  window.setInterval(function () {
    if (document.hidden || !sats.length) { return; }
    if (!picked && !root.dataset.focus) { var a = auto(now()); if (a && a !== sel) { drawn = performance.now(); fresh(); sel = a; } }
    text(); list(); lastSeen(); polar();
  }, 1000);
  /* Laufende Bewegung: 30 Bilder je Sekunde, nur wenn der Globus sichtbar ist */
  var visible = true, tick = 0;
  new IntersectionObserver(function (e) { visible = e[0].isIntersecting; }).observe(cv);
  (function loop(ts) {
    window.requestAnimationFrame(loop);
    if (!visible || ts - tick < (reduce.matches ? 1000 : 32)) { return; }
    tick = ts;
    if (intro && land) {
      var f = Math.min(1, (ts - intro) / 1900), e = 1 - Math.pow(1 - f, 4);
      if (!moved) { center = [base[0] - 150 * (1 - e), base[1]]; }
      R = R0 * (0.72 + 0.28 * e); if (f === 1) { intro = 0; R = R0; drawn = ts; }
    }
    draw();
  })(0);
  new ResizeObserver(size).observe(cv);
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(draw); }
  el("titel").textContent = T.loading;
  load(); rig(); window.setInterval(rig, 5000);
})();

/* OrbitHub Himmel: alle Katalogobjekte als bewegter Schwarm, dazu die Uhr der Bahndaten */
(function () {
  "use strict";
  var root = document.getElementById("himmel");
  if (!root || !window.d3) { return; }
  var de = root.dataset.lang !== "en", el = function (id) { return document.getElementById("himmel-" + id); };
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  var NAMES = de ? ["Weitere Satelliten", "Starlink", "Trümmer", "Raketenstufen", "Im Amateurfunkband", "Geostationär"] : ["Other satellites", "Starlink", "Debris", "Rocket bodies", "Amateur bands", "Geostationary"];
  var COLORS = ["#8CC7B5", "#F1FAF5", "#5F8F84", "#F2C14E", "#FF4B33", "#7CC8FF"], ORDER = [4, 1, 5, 0, 3, 2];
  var earth = el("erde"), dots = el("punkte"), ge = earth.getContext("2d"), gd = dots.getContext("2d");
  var W = 0, H = 0, D = 1, RE = 1, img = null, px = null, N = 0, land = null, solo = -1, born = 0;
  var r, u, w, P, Q, G, t0 = 0, camLon = 40, camLat = 24, drag = null, sim = 0, prev = 0, visible = false;
  var RAD = Math.PI / 180, proj = d3.geoOrthographic().clipAngle(90).precision(0.6), path = d3.geoPath(proj, ge), grat = d3.geoGraticule().step([30, 30])();

  function rgba(h) { return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)]; }
  var RGB = COLORS.map(rgba), BACK = rgba("#072E2E");
  function mix(c, f) { return (255 << 24) | (Math.round(BACK[2] + (c[2] - BACK[2]) * f) << 16) | (Math.round(BACK[1] + (c[1] - BACK[1]) * f) << 8) | Math.round(BACK[0] + (c[0] - BACK[0]) * f); }
  var FRONT = RGB.map(function (c) { return mix(c, 1); }), REAR = RGB.map(function (c) { return mix(c, 0.55); }), DIM = RGB.map(function (c) { return mix(c, 0.16); });

  function unpack(buf) {
    var len = new DataView(buf).getUint32(0, true), head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, len)));
    var a = new Uint16Array(buf, 4 + len); N = head.count; t0 = head.t0;
    r = new Float32Array(N); u = new Float32Array(N); w = new Float32Array(N); P = new Float32Array(N * 3); Q = new Float32Array(N * 3); G = new Uint8Array(N);
    var idx = []; for (var k = 0; k < N; k++) { idx.push(k); }
    var rank = []; ORDER.forEach(function (g, n) { rank[g] = -n; });
    idx.sort(function (x, y) { return rank[a[x * 7 + 6]] - rank[a[y * 7 + 6]]; });
    for (var n = 0; n < N; n++) {
      var i = idx[n] * 7, ax = Math.exp(a[i] / 65535 * 4), e = a[i + 1] / 65535, inc = a[i + 2] / 65535 * Math.PI, om = a[i + 3] / 65535 * 6.283185, ap = a[i + 4] / 65535 * 6.283185, M = a[i + 5] / 65535 * 6.283185;
      var E = M; if (e > 0.02) { for (var j = 0; j < 6; j++) { E -= (E - e * Math.sin(E) - M) / (1 - e * Math.cos(E)); } }
      var nu = e > 0.02 ? 2 * Math.atan2(Math.sqrt(1 + e) * Math.sin(E / 2), Math.sqrt(1 - e) * Math.cos(E / 2)) : M;
      /* Kreisbahn in der aktuellen Hoehe: fuer die Uebersicht genau genug */
      var h = ax * (1 - e * Math.cos(E));
      r[n] = 1 + 0.95 * Math.log(Math.max(1.012, h)); u[n] = ap + nu; w[n] = Math.sqrt(398600.44 / Math.pow(ax * 6378.137, 3)); G[n] = a[i + 6];
      var co = Math.cos(om), so = Math.sin(om), ci = Math.cos(inc), si = Math.sin(inc);
      P[n * 3] = co; P[n * 3 + 1] = so; P[n * 3 + 2] = 0; Q[n * 3] = -so * ci; Q[n * 3 + 1] = co * ci; Q[n * 3 + 2] = si;
    }
    return head;
  }
  function size() {
    var b = dots.getBoundingClientRect(); D = Math.min(window.devicePixelRatio || 1, 2); W = Math.round(b.width * D); H = Math.round(b.height * D);
    if (!W || !H) { return; }
    [earth, dots].forEach(function (c) { c.width = W; c.height = H; });
    img = gd.createImageData(W, H); px = new Uint32Array(img.data.buffer);
    RE = Math.min(W / 2, H * 0.72) / (1 + 0.95 * Math.log(42164 / 6378.137)) * 0.97; paint();
  }
  function paint() {
    if (!W || !px) { return; }
    var gm = (280.46062 + 360.98564737 * ((t0 + sim * 1000) / 86400000 - 10957.5)) % 360, cx = W / 2, cy = H / 2;
    ge.clearRect(0, 0, W, H); proj.scale(RE).translate([cx, cy]).rotate([-(camLon - gm), -camLat]);
    ge.beginPath(); ge.arc(cx, cy, RE, 0, 7); ge.fillStyle = "#0F5F5B"; ge.fill();
    ge.beginPath(); path(grat); ge.strokeStyle = "#1E7772"; ge.lineWidth = D * 0.7; ge.stroke();
    if (land) { ge.beginPath(); path(land); ge.fillStyle = "#9FDCC3"; ge.fill(); }
    px.fill(0);
    if (N) {
      var a = camLon * RAD, b = camLat * RAD, sa = Math.sin(a), ca = Math.cos(a), sb = Math.sin(b), cb = Math.cos(b), re2 = RE * RE;
      var grow = calm.matches || !born ? 1 : Math.min(1, (performance.now() - born) / 1800); grow = 1 - Math.pow(1 - grow, 3);
      for (var n = 0, k = 0; n < N; n++, k += 3) {
        var t = u[n] + w[n] * sim, c = Math.cos(t), s = Math.sin(t), rr = (1 + (r[n] - 1) * grow) * RE;
        var x = P[k] * c + Q[k] * s, y = P[k + 1] * c + Q[k + 1] * s, z = Q[k + 2] * s;
        var f = ca * x + sa * y, X = (ca * y - sa * x) * rr, Y = (cb * z - sb * f) * rr, Z = cb * f + sb * z;
        if (Z < 0 && X * X + Y * Y < re2) { continue; }
        var ix = (cx + X) | 0, iy = (cy - Y) | 0, g = G[n], big = D > 1 ? (g === 4 || g === solo ? 6 : g === 5 || g === 3 ? 4 : g === 2 ? 2 : 3) : (g === 4 || g === solo ? 3 : g === 5 || g === 3 ? 2 : 1);
        if (ix < 0 || iy < 0 || ix > W - 7 || iy > H - 7) { continue; }
        var col = solo >= 0 && g !== solo ? DIM[g] : Z > 0 ? FRONT[g] : REAR[g];
        if (solo >= 0 && g !== solo) { big = D > 1 ? 2 : 1; }
        for (var q = 0; q < big; q++) { var o = (iy + q) * W + ix; for (var m = 0; m < big; m++) { px[o + m] = col; } }
      }
    }
    gd.putImageData(img, 0, 0);
  }
  function chips(head) {
    var box = el("gruppen"); box.textContent = "";
    ORDER.forEach(function (g) {
      var b = document.createElement("button"), i = document.createElement("i"), s = document.createElement("strong");
      b.type = "button"; b.setAttribute("aria-pressed", "false"); i.style.background = COLORS[g]; s.textContent = head.groups[g].toLocaleString(de ? "de-DE" : "en-US");
      b.appendChild(i); b.appendChild(document.createTextNode(NAMES[g] + " ")); b.appendChild(s);
      b.addEventListener("click", function () {
        solo = solo === g ? -1 : g;
        box.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", "false"); }); b.setAttribute("aria-pressed", solo === g ? "true" : "false"); paint();
      });
      box.appendChild(b);
    });
  }
  dots.addEventListener("pointerdown", function (e) { drag = [e.clientX, e.clientY, camLon, camLat]; dots.setPointerCapture(e.pointerId); });
  dots.addEventListener("pointermove", function (e) { if (drag) { camLon = drag[2] - (e.clientX - drag[0]) * 0.35; camLat = Math.max(-88, Math.min(88, drag[3] + (e.clientY - drag[1]) * 0.35)); if (calm.matches) { paint(); } } });
  ["pointerup", "pointercancel"].forEach(function (n) { dots.addEventListener(n, function () { drag = null; }); });
  new IntersectionObserver(function (e) { visible = e[0].isIntersecting; if (visible && !born && N) { born = performance.now(); } prev = 0; }, { threshold: 0.15 }).observe(dots);
  new ResizeObserver(size).observe(dots);
  (function loop(ts) {
    window.requestAnimationFrame(loop);
    if (!visible || calm.matches || ts - prev < 38) { return; }
    var dt = prev ? Math.min(0.1, (ts - prev) / 1000) : 0; prev = ts; sim += dt * 60; if (!drag) { camLon += dt * 2.2; }
    paint();
  })(0);
  fetch(root.dataset.land).then(function (x) { return x.json(); }).then(function (x) { land = topojson.feature(x, x.objects.land); paint(); });
  fetch("/api/himmel").then(function (x) { if (!x.ok) { throw new Error(x.status); } return x.arrayBuffer(); }).then(function (b) { chips(unpack(b)); if (visible) { born = performance.now(); } paint(); })
    .catch(function () { el("gruppen").textContent = de ? "Der Katalog ist gerade nicht verfügbar." : "The catalogue is unavailable right now."; });

  /* Zahl im Titel hochzaehlen */
  (function () {
    var e = el("zahl"), raw = e.textContent.trim(), end = parseInt(raw.replace(/\D/g, ""), 10), start = 0;
    if (calm.matches || !end) { return; }
    var io = new IntersectionObserver(function (l) {
      if (!l[0].isIntersecting) { return; } io.disconnect();
      window.requestAnimationFrame(function step(ts) { start = start || ts; var f = Math.min(1, (ts - start) / 1600); e.textContent = f === 1 ? raw : Math.round(end * (1 - Math.pow(1 - f, 4))).toLocaleString(de ? "de-DE" : "en-US"); if (f < 1) { window.requestAnimationFrame(step); } });
    });
    io.observe(e);
  })();

  /* Uhr: Ring laeuft bis zur naechsten Aktualisierung ab */
  var stand = null, skew = 0, svg = "http://www.w3.org/2000/svg";
  function marks(h) {
    el("striche").textContent = "";
    for (var i = 0; i < h; i++) { var l = document.createElementNS(svg, "line"), a = i / h * 360; l.setAttribute("x1", 80); l.setAttribute("x2", 80); l.setAttribute("y1", 3); l.setAttribute("y2", 21); l.setAttribute("transform", "rotate(" + a + " 80 80)"); el("striche").appendChild(l); }
  }
  function tick() {
    if (!stand || !stand.updated_utc) { return; }
    var now = Date.now() + skew, up = new Date(stand.updated_utc).getTime(), all = stand.refresh_hours * 3600000, rest = Math.max(0, up + all - now), min = Math.max(0, Math.floor((now - up) / 60000));
    var utc = (document.body.dataset.timeDisplay || "") === "utc", at = new Date(up).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: utc ? "UTC" : undefined });
    var hh = Math.floor(rest / 3600000), mm = Math.floor(rest % 3600000 / 60000), ss = Math.floor(rest % 60000 / 1000), two = function (x) { return (x < 10 ? "0" : "") + x; };
    var txt = hh + ":" + two(mm) + ":" + two(ss); if (window.OrbitRoll) { window.OrbitRoll(el("naechstes"), txt); } else { el("naechstes").textContent = txt; }
    el("ring").style.strokeDasharray = (rest / all * 100).toFixed(2) + " 100";
    var ago = min < 1 ? (de ? "gerade eben" : "just now") : min < 60 ? (de ? "vor " + min + " min" : min + " min ago") : (de ? "vor " + Math.floor(min / 60) + " h " + two(min % 60) + " min" : Math.floor(min / 60) + " h " + two(min % 60) + " min ago");
    el("alter").textContent = (de ? "Aktualisiert um " : "Updated at ") + at + (utc ? " UTC" : "") + ", " + ago;
    el("fehler").hidden = !!stand.ok; el("fehler").textContent = stand.ok ? "" : stand.error || "";
  }
  function state() { fetch("/api/himmel/stand").then(function (x) { return x.json(); }).then(function (x) { if (!stand) { marks(x.refresh_hours); } stand = x; skew = new Date(x.now).getTime() - Date.now(); tick(); }).catch(function () {}); }
  state(); window.setInterval(state, 60000); window.setInterval(tick, 1000);
})();

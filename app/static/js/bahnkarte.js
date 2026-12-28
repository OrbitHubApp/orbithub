/* OrbitHub Karte zum Ueberflug: Satellit in Echtzeit, Empfangsbereich, Vorschau des Durchgangs */
document.addEventListener("DOMContentLoaded", function () {
  "use strict";
  var K = window.OrbitBahnkarte, box = document.getElementById("ground-map"), bar = document.getElementById("bahnkarte");
  if (!K || !K.map || !box || !bar || !window.d3) { return; }
  var map = K.map, de = document.documentElement.lang !== "en", calm = window.matchMedia("(prefers-reduced-motion: reduce)"), D = Math.PI / 180;
  var home = [Number(box.dataset.observerLon), Number(box.dataset.observerLat)], note = bar.querySelector("p"), keys = bar.querySelectorAll("button");
  var RED = "#FF4B33", INK = "#072E2E", pass = null, pts = [], fixed = L.layerGroup().addTo(map), orbit = L.layerGroup().addTo(map), follow = false, seen = false, t0 = 0, last = 0;
  var foot = L.polygon([], { color: RED, weight: 2, fillColor: RED, fillOpacity: 0.13, smoothFactor: 0, interactive: false }).addTo(map);
  var sight = L.polyline([], { color: RED, weight: 2, dashArray: "2 7", interactive: false }).addTo(map);
  var sat = L.marker([0, 0], { interactive: false, zIndexOffset: 900, icon: L.divIcon({ className: "bk-sat", iconSize: [44, 44], html: '<i></i><svg viewBox="0 0 44 44"><g transform="rotate(-35 22 22)"><path d="M3 16h12v12H3zM29 16h12v12H29z"/><path class="mitte" d="M17 15h10v14H17z"/></g></svg><b></b>' }) });
  var bead = L.circleMarker([0, 0], { radius: 7, color: INK, weight: 2, fillColor: "#fff", fillOpacity: 1, interactive: false }).bindTooltip("", { permanent: true, direction: "top", offset: [0, -8], opacity: 1, className: "bk-zeit" });

  function utc() { return document.body.dataset.timeDisplay === "utc" ? "UTC" : undefined; }
  function clock(t) { return new Date(t).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: utc() }); }
  function split(list) {
    var out = [[]];
    list.forEach(function (p, i) { if (i && Math.abs(p[1] - list[i - 1][1]) > 180) { out.push([]); } out[out.length - 1].push(p); });
    return out;
  }
  function between(a, b, f) { var p = d3.geoInterpolate([a.lon, a.lat], [b.lon, b.lat])(f); return { ll: [p[1], p[0]], el: a.el + (b.el - a.el) * f }; }
  function along(f) { var x = Math.max(0, Math.min(1, f)) * (pts.length - 1), i = Math.min(pts.length - 2, Math.floor(x)); return between(pts[i], pts[i + 1], x - i); }
  function reach(p, h) {
    var rad = Math.acos(6371 / (6371 + h)) / D, ring = d3.geoCircle().center(p).radius(rad).precision(3)().coordinates[0], prev = p[0], out;
    out = ring.map(function (q) { var x = q[0]; while (x - prev > 180) { x -= 360; } while (x - prev < -180) { x += 360; } prev = x; return [q[1], x]; });
    if (Math.abs(p[1]) + rad > 90) { var top = p[1] > 0 ? 86 : -86; out.push([top, out[out.length - 1][1]], [top, out[0][1]]); }
    return out;
  }
  function tag(p, name, t) {
    L.circleMarker([p.lat, p.lon], { radius: 6, color: INK, weight: 2, fillColor: name === "AOS" ? "#fff" : RED, fillOpacity: 1, interactive: false }).addTo(fixed)
      .bindTooltip(name + " " + clock(t).slice(0, 5), { permanent: true, direction: "right", offset: [8, 0], opacity: 1, className: "bk-marke" });
  }
  function fit() {
    if (!pts.length) { return; }
    var b = L.latLngBounds(pts.map(function (p) { return [p.lat, p.lon]; })); b.extend([home[1], home[0]]);
    map.fitBounds(b, { padding: [44, 44], maxZoom: 5, animate: seen && !calm.matches });
  }
  function draw(p) {
    pass = p; pts = p.track_points || []; fixed.clearLayers(); bead.remove(); t0 = 0;
    if (pts.length < 2) { return; }
    var line = split(pts.map(function (q) { return [q.lat, q.lon]; }));
    L.polyline(line, { color: "#fff", weight: 9, interactive: false }).addTo(fixed);
    var red = L.polyline(line, { color: RED, weight: 5, interactive: false }).addTo(fixed), path = red.getElement();
    tag(pts[0], "AOS", new Date(p.rise_iso)); tag(pts[pts.length - 1], "LOS", new Date(p.set_iso));
    mode(false);
    if (path && path.animate && !calm.matches) {
      var n = path.getTotalLength(); path.style.strokeDasharray = n + " " + n;
      path.animate([{ strokeDashoffset: n }, { strokeDashoffset: 0 }], { duration: 1300, easing: "ease-out" }).onfinish = function () { path.style.strokeDasharray = ""; };
    }
  }
  function mode(on) {
    follow = on; keys[0].setAttribute("aria-pressed", on ? "false" : "true"); keys[1].setAttribute("aria-pressed", on ? "true" : "false");
    if (on) { live(true); } else { fit(); }
  }
  function mine() { var G = window.OrbitGlobus; return G && G.sat(G.focus); }
  function way() {
    var s = mine(), G = window.OrbitGlobus; if (!s) { return; }
    orbit.clearLayers(); var list = [];
    s.track.forEach(function (q, i) { if (s.t0 + i * s.step >= G.now() - 60000) { list.push([q[1], q[0]]); } });
    L.polyline(split(list), { color: INK, weight: 2, opacity: 0.55, dashArray: "1 7", lineCap: "round", interactive: false }).addTo(orbit); orbit.eachLayer(function (l) { l.bringToBack(); });
    keys[1].hidden = false;
  }
  function live(center) {
    var s = mine(), G = window.OrbitGlobus, q = s && G.at(s, G.now()); if (!q) { return; }
    var ll = [q.p[1], q.p[0]], up = q.el > 0; sat.setLatLng(ll);
    if (!map.hasLayer(sat)) { sat.addTo(map); sat.getElement().querySelector("b").textContent = s.name; }
    sat.getElement().classList.toggle("hoerbar", up);
    foot.setLatLngs(reach(q.p, q.h)); sight.setLatLngs(up ? [[home[1], home[0]], ll] : []);
    if (follow && (center || !map.getBounds().pad(-0.25).contains(ll))) { map.setView(ll, 2, { animate: !calm.matches }); }
    var la = Math.abs(q.p[1]).toFixed(0) + "° " + (de ? (q.p[1] < 0 ? "Süd" : "Nord") : (q.p[1] < 0 ? "S" : "N")), lo = Math.abs(q.p[0]).toFixed(0) + "° " + (de ? (q.p[0] < 0 ? "West" : "Ost") : (q.p[0] < 0 ? "W" : "E"));
    var hoch = Math.round(q.h).toLocaleString(de ? "de-DE" : "en-US") + " km";
    note.textContent = de ? s.name + " ist gerade bei " + la + ", " + lo + " in " + hoch + " Höhe" + (up ? " und steht bei dir " + q.el.toFixed(0) + "° hoch." : ", unter deinem Horizont.")
      : s.name + " is now at " + la + ", " + lo + ", altitude " + hoch + (up ? ", " + q.el.toFixed(0) + "° above your horizon." : ", below your horizon.");
  }
  /* Vorschau: weisser Punkt faehrt den gewaehlten Ueberflug in 9 Sekunden ab */
  function run(ts) {
    window.requestAnimationFrame(run);
    if (!seen || document.hidden || ts - last < 40 || pts.length < 2) { return; }
    last = ts; var a = new Date(pass.rise_iso).getTime(), b = new Date(pass.set_iso).getTime(), now = Date.now();
    if (now >= a && now <= b) { bead.remove(); return; }
    t0 = t0 || ts; var f = calm.matches ? 0.5 : Math.min(1, ((ts - t0) % 10500) / 9000), q = along(f);
    if (!map.hasLayer(bead)) { bead.addTo(map); }
    bead.setLatLng(q.ll); bead.setTooltipContent(clock(a + (b - a) * f) + ", " + Math.round(q.el) + "°");
  }
  keys[0].addEventListener("click", function () { mode(false); });
  keys[1].addEventListener("click", function () { mode(true); });
  map.on("dragstart", function () { if (follow) { follow = false; keys[1].setAttribute("aria-pressed", "false"); } });
  map.scrollWheelZoom.disable();
  new IntersectionObserver(function (e) { var was = seen; seen = e[0].isIntersecting; if (seen && !was) { map.invalidateSize(); if (!follow && pass) { draw(pass); } } }, { threshold: 0.2 }).observe(box);
  K.draw = draw; if (K.passes.length) { draw(K.passes[0]); }
  document.addEventListener("orbit-globus", function () { way(); live(); }); way(); live();
  window.setInterval(function () { if (seen && !document.hidden) { live(); } }, 1000);
  window.requestAnimationFrame(run);
});

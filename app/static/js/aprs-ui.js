/* Bedienung des APRS-Dekoders: Audio-Stream oder Aufnahme -> OrbitAPRS.Decoder -> Paketliste */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  if (!window.OrbitAPRS || !$("aprs-toggle")) { return; }
  var toggle = $("aprs-toggle"), out = $("aprs-text"), state = $("aprs-state"), card = $("ic705-aprs");
  var url = "http://" + window.location.hostname + ":" + (window.ORBIT_RIG_AUDIO_PORT || 8766) + "/stream.mp3";
  var home = [parseFloat(card.dataset.lat), parseFloat(card.dataset.lon)], me = (card.dataset.call || "").toUpperCase().split("-")[0];
  var actx = null, audio = null, proc = null, dec = null, timer = null, lines = [], MAX = 300;

  function sat() { var c = window.OrbitSB && window.OrbitSB.now && window.OrbitSB.now(); return c ? c.name : ""; }
  function node(tag, cls, text) { var e = document.createElement(tag); e.className = cls; e.textContent = text; return e; }
  function empty(msg) { if (!lines.length) { out.textContent = ""; out.appendChild(node("p", "cw-leer", msg)); } }
  function buttons() { ["aprs-datei", "aprs-leeren"].forEach(function (id) { $(id).disabled = !lines.length; }); $("aprs-zahl").textContent = lines.length === 1 ? "1 Paket" : lines.length + " Pakete"; }
  function far(p) {
    var r = Math.PI / 180, a = home[0] * r, b = p.lat * r, d = (p.lon - home[1]) * r;
    var km = 6371 * Math.acos(Math.max(-1, Math.min(1, Math.sin(a) * Math.sin(b) + Math.cos(a) * Math.cos(b) * Math.cos(d))));
    var az = (Math.atan2(Math.sin(d) * Math.cos(b), Math.cos(a) * Math.sin(b) - Math.sin(a) * Math.cos(b) * Math.cos(d)) / r + 360) % 360;
    return Math.round(km) + " km, " + Math.round(az) + "°";
  }
  function via(f) { return f.path.map(function (x) { return x.call + (x.used ? "*" : ""); }).join(", "); }
  function readable(a) {
    var place = a.lat != null && isFinite(home[0]) ? far(a) : "";
    return a.kind + (a.name ? " " + a.name : "") + (a.to ? " an " + a.to : "") + (place ? " (" + place + ")" : "") + (a.text ? ": " + a.text : "");
  }
  function add(f) {
    var l = { t: new Date(), sat: sat(), f: f }, p = document.createElement("p"), box = node("span", "cw-inhalt", ""), head = node("strong", "", f.src);
    var leer = out.querySelector(".cw-leer"); if (leer) { leer.remove(); }
    var down = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
    p.appendChild(node("span", "cw-zeit", l.t.toLocaleTimeString("de-DE"))); box.appendChild(head);
    box.appendChild(node("small", "", f.path.length ? "über " + via(f) : "direkt")); box.appendChild(node("span", "aprs-inhalt", readable(f.aprs)));
    p.appendChild(box); p.title = [l.sat, f.src + ">" + f.dst + (f.path.length ? "," + via(f).replace(/, /g, ",") : "") + ":" + f.text, f.fixed ? "ein Bitfehler korrigiert" : ""].filter(Boolean).join("\n");
    if (me && (f.src.split("-")[0] === me || (f.aprs.to || "").split("-")[0] === me)) { p.className = "aprs-ich"; }
    lines.push(l); out.appendChild(p);
    if (lines.length > MAX) { lines.shift(); out.firstChild.remove(); }
    if (down) { out.scrollTop = out.scrollHeight; }
    buttons();
  }
  function show() {
    if (!dec) { return; }
    var quiet = dec.level < 2e-4, busy = dec.busy();
    state.textContent = quiet ? "kein Ton" : busy ? "empfängt" : "lauscht";
    $("aprs-pegel").textContent = quiet ? "Kein Ton, Rauschsperre zu?" : "Pegel " + Math.round(20 * Math.log10(dec.level)) + " dB";
    $("aprs-fill").style.width = Math.max(0, Math.min(100, (20 * Math.log10(dec.level + 1e-6) + 60) / 60 * 100)) + "%";
    $("aprs-fill").classList.toggle("ist-daten", busy && !quiet);
  }
  function fail(msg) { stop(); empty(msg); state.textContent = "Fehler"; $("aprs-pegel").textContent = msg; }
  function start() {
    empty("Verbinde mit dem Ton des Funkgeräts …");
    try {
      actx = actx || new (window.AudioContext || window.webkitAudioContext)();
      audio = new Audio(); audio.crossOrigin = "anonymous"; audio.src = url + "?aprs=" + Date.now();
      var src = actx.createMediaElementSource(audio), mute = actx.createGain(); mute.gain.value = 0;
      proc = actx.createScriptProcessor(4096, 1, 1); dec = new OrbitAPRS.Decoder(actx.sampleRate, { onFrame: add });
      proc.onaudioprocess = function (ev) { if (dec) { dec.process(ev.inputBuffer.getChannelData(0)); } };
      src.connect(proc); proc.connect(mute); mute.connect(actx.destination); actx.resume();
      audio.addEventListener("playing", function () { empty("Lauscht. Jedes vollständig empfangene Paket erscheint hier."); });
      audio.addEventListener("error", function () { if (audio) { fail("Der Ton des Funkgeräts ist nicht erreichbar."); } });
      audio.addEventListener("ended", function () { if (audio) { fail("Der Ton des Funkgeräts wurde unterbrochen. Bitte neu starten."); } });
      audio.play().catch(function (e) { if (audio) { fail("Ton konnte nicht gestartet werden: " + e.message); } });
    } catch (e) { fail("APRS-Dekoder nicht möglich: " + e.message); return; }
    timer = setInterval(show, 200); toggle.textContent = "■ APRS aus"; toggle.classList.add("is-on"); state.textContent = "lauscht";
  }
  function stop() {
    if (timer) { clearInterval(timer); timer = null; }
    if (proc) { proc.onaudioprocess = null; try { proc.disconnect(); } catch (e) {} proc = null; }
    if (dec) { dec.flush(); dec = null; }
    if (audio) { var a = audio; audio = null; a.pause(); a.removeAttribute("src"); a.load(); }
    toggle.textContent = "▶ APRS an"; toggle.classList.remove("is-on"); state.textContent = "aus"; $("aprs-pegel").textContent = ""; $("aprs-fill").style.width = "0";
  }
  toggle.addEventListener("click", function () { if (audio) { stop(); } else { start(); } });
  $("aprs-leeren").addEventListener("click", function () { lines = []; empty(audio ? "Lauscht." : "Dekoder aus."); buttons(); });
  $("aprs-datei").addEventListener("click", function () {
    var t = lines.map(function (l) { return l.t.toISOString().slice(0, 19).replace("T", " ") + " UTC" + (l.sat ? "  " + l.sat : "") + "  " + l.f.src + ">" + l.f.dst + l.f.path.map(function (x) { return "," + x.call + (x.used ? "*" : ""); }).join("") + ":" + l.f.text; }).join("\n") + "\n";
    var a = document.createElement("a"), u = URL.createObjectURL(new Blob([t], { type: "text/plain" }));
    a.href = u; a.download = "APRS_" + new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "_") + "Z.txt"; document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(u); }, 5000);
  });

  function decodeSamples(x, rate) {
    if (audio) { stop(); }
    var d = new OrbitAPRS.Decoder(rate, { onFrame: add }), i = 0, chunk = Math.round(rate * 5), n = lines.length;
    state.textContent = "liest Aufnahme";
    return new Promise(function (done) {
      (function step() {
        d.process(x.subarray(i, Math.min(x.length, i + chunk))); i += chunk;
        if (i < x.length) { setTimeout(step, 0); return; }
        d.flush(); state.textContent = "aus"; if (lines.length === n) { empty("In der Aufnahme wurde kein APRS-Paket gefunden."); } done(d.count);
      })();
    });
  }
  $("aprs-file").addEventListener("change", function (ev) {
    var f = ev.target.files && ev.target.files[0]; if (!f) { return; }
    var c = new (window.AudioContext || window.webkitAudioContext)();
    f.arrayBuffer().then(function (b) { return c.decodeAudioData(b); }).then(function (ab) { decodeSamples(ab.getChannelData(0), ab.sampleRate); c.close(); })
      .catch(function (e) { state.textContent = "Datei nicht lesbar: " + e.message; });
    ev.target.value = "";
  });
  window.addEventListener("beforeunload", function () { if (audio) { var a = audio; audio = null; a.pause(); a.removeAttribute("src"); } });
  window.OrbitAPRSUI = { decodeSamples: decodeSamples };
  empty("Dekoder aus. „APRS an“ hört den Ton des Funkgeräts mit und zeigt die Pakete im Klartext."); buttons();
})();

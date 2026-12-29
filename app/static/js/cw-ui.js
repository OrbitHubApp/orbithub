/* Bedienung des CW-Dekoders: Audio-Stream oder Aufnahme -> OrbitCW.Decoder -> Text */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  if (!window.OrbitCW || !$("cw-toggle")) { return; }
  var toggle = $("cw-toggle"), out = $("cw-text"), state = $("cw-state"), cv = $("cw-band"), ctx = cv.getContext("2d");
  var url = "http://" + window.location.hostname + ":" + (window.ORBIT_RIG_AUDIO_PORT || 8766) + "/stream.mp3";
  var actx = null, audio = null, proc = null, dec = null, timer = null, lines = [], row = null;

  function sat() { var s = ($("icom-sat-name") || {}).textContent || ""; return /kein satellit/i.test(s) ? "" : s.trim(); }
  function hms(d) { return d.toLocaleTimeString("de-DE"); }
  function node(cls, text) { var e = document.createElement("span"); e.className = cls; e.textContent = text; return e; }
  function add(when, name, text, info) {
    var p = document.createElement("p"); p.appendChild(node("cw-zeit", when)); p.appendChild(node("cw-inhalt", text));
    if (name || info) { p.title = [name, info].filter(Boolean).join(", "); }
    return p;
  }
  function empty(msg) { if (!lines.length && !row) { out.textContent = ""; var p = document.createElement("p"); p.className = "cw-leer"; p.textContent = msg; out.appendChild(p); } }
  function buttons() { ["cw-kopie", "cw-datei", "cw-leeren"].forEach(function (id) { $(id).disabled = !lines.length; }); }
  function running(text) {
    var leer = out.querySelector(".cw-leer"); if (leer && text) { leer.remove(); }
    if (!text) { if (row) { row.remove(); row = null; } return; }
    var down = out.scrollHeight - out.scrollTop - out.clientHeight < 40;
    if (!row) { row = add(hms(new Date()), "", ""); row.className = "cw-lauf"; out.appendChild(row); }
    row.children[1].textContent = text;
    if (down) { out.scrollTop = out.scrollHeight; }
  }
  function events() {
    return {
      onUpdate: running,
      onLine: function (text, wpm, tone) {
        var l = { t: new Date(), sat: sat(), text: text, info: wpm + " WPM, " + tone + " Hz" };
        if (row) { row.remove(); row = null; }
        var leer = out.querySelector(".cw-leer"); if (leer) { leer.remove(); }
        lines.push(l); out.appendChild(add(hms(l.t), l.sat, l.text, l.info)); out.scrollTop = out.scrollHeight; buttons();
      },
    };
  }

  // Tastung der letzten 8 Sekunden als Band
  function draw() {
    var w = Math.max(200, cv.clientWidth), h = cv.height; if (cv.width !== w) { cv.width = w; }
    ctx.clearRect(0, 0, w, h);
    if (!dec) { return; }
    var n = 2000, e = dec.env.slice(-n), k = e.length / w, top = 1e-6, x, i;
    for (i = 0; i < e.length; i += 3) { if (e[i] > top) { top = e[i]; } }
    ctx.fillStyle = "#9FDCC3";
    for (x = 0; x < w; x++) {
      var v = 0; for (i = Math.floor(x * k); i < (x + 1) * k && i < e.length; i++) { if (e[i] > v) { v = e[i]; } }
      var y = Math.max(1, v / top * (h - 4)); ctx.fillRect(x, h - y, 1, y);
    }
    var on = dec.locked;
    $("cw-ton").textContent = on ? Math.round(dec.tone) + " Hz" : "kein Ton";
    $("cw-wpm").textContent = on && dec.runs.length > 8 ? dec.wpm() + " WPM" : "– WPM";
    state.textContent = !on ? "lauscht" : dec.readable ? "empfängt" : dec.runs.length > 24 ? "Ton zu schwach zum Lesen" : "Ton gefunden";
  }
  function fail(msg) { stop(); empty(msg); state.textContent = "Fehler"; }
  function start() {
    empty("Verbinde mit dem Ton des Funkgeräts …");
    try {
      actx = actx || new (window.AudioContext || window.webkitAudioContext)();
      audio = new Audio(); audio.crossOrigin = "anonymous"; audio.src = url + "?cw=" + Date.now();
      var src = actx.createMediaElementSource(audio), mute = actx.createGain(); mute.gain.value = 0;
      proc = actx.createScriptProcessor(4096, 1, 1); dec = new OrbitCW.Decoder(actx.sampleRate, events());
      proc.onaudioprocess = function (ev) { if (dec) { dec.process(ev.inputBuffer.getChannelData(0)); } };
      src.connect(proc); proc.connect(mute); mute.connect(actx.destination); actx.resume();
      audio.addEventListener("playing", function () { empty("Lauscht. Der Text erscheint etwa zwei Sekunden nach dem Zeichen."); });
      audio.addEventListener("error", function () { if (audio) { fail("Der Ton des Funkgeräts (Port 8766) ist nicht erreichbar."); } });
      audio.play().catch(function (e) { if (audio) { fail("Ton konnte nicht gestartet werden: " + e.message); } });
    } catch (e) { fail("CW-Dekoder nicht möglich: " + e.message); return; }
    timer = setInterval(draw, 100); toggle.textContent = "■ CW aus"; toggle.classList.add("is-on"); state.textContent = "lauscht";
  }
  function stop() {
    if (timer) { clearInterval(timer); timer = null; }
    if (proc) { proc.onaudioprocess = null; try { proc.disconnect(); } catch (e) {} proc = null; }
    if (dec) { dec.flush(); }
    if (audio) { var a = audio; audio = null; a.pause(); a.removeAttribute("src"); a.load(); }
    dec = null; draw(); toggle.textContent = "▶ CW an"; toggle.classList.remove("is-on"); state.textContent = "aus";
    $("cw-ton").textContent = "– Hz"; $("cw-wpm").textContent = "– WPM";
  }
  toggle.addEventListener("click", function () { if (audio) { stop(); } else { start(); } });

  function asText() { return lines.map(function (l) { return l.t.toISOString().slice(0, 19).replace("T", " ") + " UTC" + (l.sat ? "  " + l.sat : "") + "  " + l.text + "  (" + l.info + ")"; }).join("\n") + "\n"; }
  $("cw-kopie").addEventListener("click", function () {
    var b = this, ta = document.createElement("textarea"); ta.value = asText(); document.body.appendChild(ta); ta.select();
    var ok = document.execCommand("copy"); ta.remove(); b.textContent = ok ? "Kopiert" : "Nicht kopiert"; setTimeout(function () { b.textContent = "Kopieren"; }, 1500);
  });
  $("cw-datei").addEventListener("click", function () {
    var a = document.createElement("a"), u = URL.createObjectURL(new Blob([asText()], { type: "text/plain" }));
    a.href = u; a.download = "CW_" + new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "_") + "Z.txt"; document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(u); }, 5000);
  });
  $("cw-leeren").addEventListener("click", function () { lines = []; row = null; out.textContent = ""; empty(audio ? "Lauscht." : "Dekoder aus."); buttons(); });

  function decodeSamples(x, rate) {
    if (audio) { stop(); }
    dec = new OrbitCW.Decoder(rate, events()); var i = 0, chunk = Math.round(rate * 2), n = lines.length;
    state.textContent = "liest Aufnahme";
    (function step() {
      dec.process(x.subarray(i, Math.min(x.length, i + chunk))); i += chunk; draw();
      if (i < x.length) { setTimeout(step, 0); return; }
      dec.flush(); dec = null; state.textContent = "aus"; if (lines.length === n) { empty("In der Aufnahme wurde kein CW gefunden."); }
    })();
  }
  $("cw-file").addEventListener("change", function (ev) {
    var f = ev.target.files && ev.target.files[0]; if (!f) { return; }
    var c = new (window.AudioContext || window.webkitAudioContext)();
    f.arrayBuffer().then(function (b) { return c.decodeAudioData(b); }).then(function (ab) { decodeSamples(ab.getChannelData(0), ab.sampleRate); c.close(); })
      .catch(function (e) { state.textContent = "Datei nicht lesbar: " + e.message; });
    ev.target.value = "";
  });
  window.addEventListener("beforeunload", function () { if (audio) { var a = audio; audio = null; a.pause(); a.removeAttribute("src"); } });
  window.OrbitCWUI = { decodeSamples: decodeSamples };
  empty("Dekoder aus. „CW an“ hört den Ton des Funkgeräts mit und schreibt die Bake als Text."); buttons();
})();

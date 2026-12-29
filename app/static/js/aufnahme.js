/* Tonaufnahme: MP3-Stream des Funkgeraets unveraendert mitschneiden, Datei in den Download-Ordner.
 * Wechselt der Satellit, beginnt eine neue Datei; ist er untergegangen, endet die Aufnahme. */
(function (root) {
  "use strict";
  /* ffmpeg schreibt an den Anfang ein ID3-Etikett und einen Info-Rahmen ohne gueltige Laenge.
   * Beides weglassen, sonst zeigen manche Player eine falsche Spieldauer. */
  function trim(b) {
    var p = 0, rates = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160], v1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320], hz = [44100, 48000, 32000];
    if (b[0] === 0x49 && b[1] === 0x44 && b[2] === 0x33) { p = 10 + (b[6] << 21 | b[7] << 14 | b[8] << 7 | b[9]); }
    if (b[p] !== 0xff || (b[p + 1] & 0xe0) !== 0xe0) { return b; }
    var ver = b[p + 1] >> 3 & 3, one = ver === 3, kb = (one ? v1 : rates)[b[p + 2] >> 4], sr = hz[b[p + 2] >> 2 & 3] / (one ? 1 : ver === 2 ? 2 : 4);
    var len = Math.floor((one ? 144 : 72) * kb * 1000 / sr) + (b[p + 2] >> 1 & 1), i;
    for (i = p + 4; i < p + 44; i++) { var t = String.fromCharCode(b[i], b[i + 1], b[i + 2], b[i + 3]); if (t === "Info" || t === "Xing") { return b.subarray(p + len); } }
    return b.subarray(p);
  }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function fileName(sat, d) {
    /* Doppelpunkt und Schraegstrich sind in Dateinamen nicht erlaubt */
    return (sat || "Ohne Satellit").replace(/[\/\\:*?"<>|]+/g, "-").trim() + " " + d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " - " + two(d.getHours()) + "-" + two(d.getMinutes()) + ".mp3";
  }
  if (typeof module !== "undefined" && module.exports) { module.exports = { trim: trim, fileName: fileName }; return; }

  var btn = document.getElementById("rec-toggle"), info = document.getElementById("rec-info"); if (!btn) { return; }
  var url = "http://" + window.location.hostname + ":" + (window.ORBIT_RIG_AUDIO_PORT || 8766) + "/stream.mp3";
  var rec = null, lost = 0;

  function sat() { var c = window.OrbitSB && window.OrbitSB.current ? window.OrbitSB.current() : null; return c ? c.name : ""; }
  function save(r) {
    if (r.saved) { return; } r.saved = true;
    if (!r.size) { info.textContent = "Kein Ton empfangen, nichts gespeichert."; return; }
    var all = new Uint8Array(r.size), p = 0; r.parts.forEach(function (x) { all.set(x, p); p += x.length; });
    var a = document.createElement("a"), u = URL.createObjectURL(new Blob([trim(all)], { type: "audio/mpeg" })), name = fileName(r.sat, r.from);
    a.href = u; a.download = name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(u); }, 60000);
    info.textContent = "Gespeichert: " + name;
  }
  function start(name) {
    var r = rec = { sat: name, from: new Date(), parts: [], size: 0, stop: new AbortController(), saved: false }; lost = 0;
    info.textContent = (name || "Ohne Satellit") + " wird aufgenommen."; paint();
    fetch(url + "?rec=" + Date.now(), { signal: r.stop.signal, cache: "no-store" }).then(function (res) {
      if (!res.ok || !res.body) { throw new Error("Fehler " + res.status); }
      var reader = res.body.getReader();
      return (function next() { return reader.read().then(function (x) { if (x.done) { throw new Error("Verbindung beendet"); } if (!r.saved) { r.parts.push(x.value); r.size += x.value.length; } return next(); }); })();
    }).catch(function (e) {
      if (rec !== r) { return; } /* selbst beendet */
      rec = null; save(r); info.textContent = "Ton unterbrochen (" + e.message + "). " + info.textContent; paint();
    });
  }
  function stop() { var r = rec; if (!r) { return; } rec = null; r.stop.abort(); save(r); paint(); }
  function paint() {
    var s = rec ? Math.floor((Date.now() - rec.from) / 1000) : 0;
    btn.textContent = rec ? "■ Stopp " + Math.floor(s / 60) + ":" + two(s % 60) : "● Aufnahme";
    btn.classList.toggle("ist-aufnahme", !!rec); btn.setAttribute("aria-pressed", rec ? "true" : "false");
  }
  btn.addEventListener("click", function () { if (rec) { stop(); } else { start(sat()); } });
  setInterval(function () {
    if (!rec) { return; }
    var now = sat();
    if (now && now !== rec.sat) { stop(); start(now); }
    else if (!now && rec.sat) { if (!lost) { lost = Date.now(); } else if (Date.now() - lost > 10000) { stop(); } }
    else { lost = 0; }
    paint();
  }, 1000);
  /* Seite schliessen wuerde die laufende Aufnahme verwerfen: nachfragen */
  window.addEventListener("beforeunload", function (e) { if (rec) { e.preventDefault(); e.returnValue = ""; } });
  paint();
})(this);

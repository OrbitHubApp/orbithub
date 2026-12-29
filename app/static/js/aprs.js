/* APRS-Dekoder: AFSK 1200 Bd (Bell 202, 1200/2200 Hz) -> AX.25-Rahmen -> APRS-Inhalt.
 * Laeuft im Browser und in Node. Mehrere Entscheider mit verschiedener Gewichtung der
 * beiden Toene arbeiten parallel, weil der FM-Ton des Funkgeraets die Hoehen absenkt. */
(function (root) {
  "use strict";
  var BAUD = 1200, MARK = 1200, SPACE = 2200;
  var GAINS = [0.5, 0.7, 1, 1.4, 2, 2.8, 4];

  function lowpass(n, cut, rate) {
    var h = new Float32Array(n), m = (n - 1) / 2, sum = 0, i;
    for (i = 0; i < n; i++) {
      var x = i - m, s = x === 0 ? 2 * cut / rate : Math.sin(2 * Math.PI * cut / rate * x) / (Math.PI * x);
      h[i] = s * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (n - 1))); sum += h[i];
    }
    for (i = 0; i < n; i++) { h[i] /= sum; }
    return h;
  }
  function crcOk(b) {
    var c = 0xffff, i, k;
    for (i = 0; i < b.length; i++) { c ^= b[i]; for (k = 0; k < 8; k++) { c = c & 1 ? (c >> 1) ^ 0x8408 : c >> 1; } }
    return c === 0xf0b8;
  }
  /* Symbole zwischen zwei Flags (NRZI, mit Stopfbits) -> Bytes oder null */
  function unstuff(sym, flip) {
    var out = [], ones = 0, cur = 0, nbit = 0, prev = sym[0], i, s, bit;
    if (flip === 0) { prev ^= 1; }
    for (i = 1; i < sym.length; i++) {
      s = i === flip ? sym[i] ^ 1 : sym[i]; bit = s === prev ? 1 : 0; prev = s;
      if (bit) { if (++ones > 5) { return null; } } else { if (ones === 5) { ones = 0; continue; } ones = 0; }
      cur |= bit << nbit; if (++nbit === 8) { out.push(cur); cur = 0; nbit = 0; }
    }
    return nbit === 0 && out.length >= 17 ? out : null;
  }
  function address(b, i) {
    var call = "", k, c;
    for (k = 0; k < 6; k++) { if (b[i + k] & 1) { return null; } c = b[i + k] >> 1; if (c !== 32) { call += String.fromCharCode(c); } }
    if (!/^[A-Z0-9]{1,6}$/.test(call)) { return null; }
    var ssid = b[i + 6] >> 1 & 15;
    return { call: call + (ssid ? "-" + ssid : ""), used: !!(b[i + 6] & 0x80), end: !!(b[i + 6] & 1) };
  }
  function frame(b) {
    var list = [], i = 0, a;
    do { if (i + 7 > b.length - 2 || list.length === 10) { return null; } a = address(b, i); if (!a) { return null; } list.push(a); i += 7; } while (!a.end);
    if (list.length < 2) { return null; }
    var control = b[i], ui = (control & 0xef) === 0x03;
    return { dst: list[0].call, src: list[1].call, path: list.slice(2).map(function (x) { return { call: x.call, used: x.used }; }),
      ui: ui, control: control, pid: ui ? b[i + 1] : null, info: b.slice(i + (ui ? 2 : 1), b.length - 2) };
  }
  function infoText(bytes) {
    var u = new Uint8Array(bytes), t;
    try { t = new TextDecoder("utf-8", { fatal: true }).decode(u); } catch (e) { t = Array.prototype.map.call(u, function (c) { return String.fromCharCode(c); }).join(""); }
    return t.replace(/[\r\n]+$/, "");
  }

  function Slicer(owner, gain) { this.o = owner; this.g = gain; this.ph = 0; this.last = 0; this.prev = 0; this.patt = 0; this.sym = []; this.on = false; this.good = 0; }
  Slicer.prototype.push = function (m, s) {
    var level = m > this.g * s ? 1 : 0, o = this.o;
    if (level !== this.last) {
      this.good += ((Math.abs(this.ph) < 0.2 ? 1 : 0) - this.good) * 0.06;
      this.ph *= this.good > 0.7 ? 0.74 : 0.5; this.last = level;
    }
    this.ph += o.step;
    if (this.ph >= 0.5) { this.ph -= 1; this.bit(level); }
  };
  Slicer.prototype.bit = function (level) {
    var bit = level === this.prev ? 1 : 0; this.prev = level;
    this.patt = this.patt >> 1 | bit << 7; this.sym.push(level);
    if (this.patt === 0x7e) {
      /* Die letzten 8 Symbole sind das Flag; das Symbol davor ist Bezug fuer das naechste Paket */
      if (this.on && this.sym.length >= 8 + 17 * 8 + 1) { this.o.candidate(this.sym.slice(0, -8)); }
      this.sym = [level]; this.on = true;
    } else if ((this.patt & 0xfe) === 0xfe) { this.on = false; this.sym = []; } else if (this.sym.length > 3400) { this.on = false; this.sym = []; }
  };

  function Decoder(rate, events) {
    this.ev = events || {}; this.dec = Math.max(1, Math.floor(rate / 11025)); this.rate = rate / this.dec; this.step = BAUD / this.rate;
    this.pre = lowpass(12 * this.dec + 1, 2900, rate); this.buf = new Float32Array(0); this.skip = 0;
    this.n = Math.round(this.rate / BAUD * 1.25); this.win = new Float32Array(this.n);
    var i, sum = 0; for (i = 0; i < this.n; i++) { this.win[i] = 0.5 + 0.5 * Math.sin(Math.PI * (i + 0.5) / this.n); sum += this.win[i]; } for (i = 0; i < this.n; i++) { this.win[i] /= sum; }
    this.hist = [0, 1, 2, 3].map(function () { return new Float32Array(this.n * 2); }, this); this.at = 0;
    this.t = 0; this.level = 0; this.count = 0; this.wait = null; this.done = -1e9; this.lastKey = "";
    this.sl = GAINS.map(function (g) { return new Slicer(this, g); }, this);
  }
  Decoder.prototype.process = function (x) {
    var L = this.pre.length, all = new Float32Array(this.buf.length + x.length), i, k, pos = this.skip;
    all.set(this.buf); all.set(x, this.buf.length);
    for (; pos + L <= all.length; pos += this.dec) { var v = 0; for (k = 0; k < L; k++) { v += this.pre[k] * all[pos + k]; } this.sample(v); }
    var keep = Math.min(pos, all.length); this.buf = all.slice(keep); this.skip = pos - keep;
  };
  Decoder.prototype.sample = function (v) {
    var w = 2 * Math.PI * this.t / this.rate, h = this.hist, n = this.n, p = this.at, k, a = 0, b = 0, c = 0, d = 0, i;
    var q = [v * Math.cos(w * MARK), v * Math.sin(w * MARK), v * Math.cos(w * SPACE), v * Math.sin(w * SPACE)];
    for (i = 0; i < 4; i++) { h[i][p] = h[i][p + n] = q[i]; }
    this.at = p = (p + 1) % n;
    for (k = 0; k < n; k++) { var f = this.win[k]; a += f * h[0][p + k]; b += f * h[1][p + k]; c += f * h[2][p + k]; d += f * h[3][p + k]; }
    this.t++; if (this.t > 1e7 && this.t % Math.round(this.rate) === 0 && !this.wait) { this.t = 0; }
    if (this.wait && this.t > this.wait.end) { this.settle(); }
    this.level += (Math.abs(v) - this.level) * 0.002;
    var m = Math.sqrt(a * a + b * b), s = Math.sqrt(c * c + d * d);
    for (k = 0; k < this.sl.length; k++) { this.sl[k].push(m, s); }
  };
  /* Klingt das gerade nach Paketdaten? Flanken liegen dann im Bitraster. */
  Decoder.prototype.busy = function () { return this.sl.some(function (s) { return s.good > 0.8 && s.on; }); };
  Decoder.prototype.candidate = function (sym) {
    var b = unstuff(sym, -1), fixed = false, f = null, i;
    if (b && crcOk(b)) { f = frame(b); }
    if (!f) {
      /* Ein einzelnes falsches Symbol laesst sich finden: umdrehen, bis die Pruefsumme stimmt.
       * Nur mit plausiblen Rufzeichen, sonst entstuenden Zufallstreffer. */
      for (i = 0; i < sym.length && !f; i++) {
        b = unstuff(sym, i);
        if (b && crcOk(b)) { f = frame(b); if (f && !(f.ui && f.pid === 0xf0 && /^[A-Z0-9]{0,3}\d[A-Z]{1,4}(-\d+)?$/.test(f.src))) { f = null; } }
      }
      fixed = !!f;
    }
    if (!f) { return; }
    f.fixed = fixed; f.key = b.slice(0, -2).join();
    /* Dasselbe Paket kommt aus mehreren Entscheidern fast gleichzeitig. Ein korrigiertes wartet
     * kurz, ob es ein anderer Entscheider fehlerfrei liest; sonst gilt die haeufigste Fassung. */
    if (fixed) { if (!this.wait) { this.wait = { end: this.t + this.rate * 0.05, list: [] }; } this.wait.list.push(f); return; }
    this.wait = null; this.emit(f);
  };
  Decoder.prototype.settle = function () {
    var list = this.wait.list, best = null, top = 0; this.wait = null;
    list.forEach(function (f) { var n = list.filter(function (x) { return x.key === f.key; }).length; if (n > top) { top = n; best = f; } });
    /* Schon fehlerfrei gelesen? Dann ist die korrigierte Fassung hinfaellig */
    if (Math.abs(this.t - this.done) > this.rate * 0.12) { this.emit(best); }
  };
  Decoder.prototype.emit = function (f) {
    var now = this.t, near = this.rate * 0.12;
    if (f.key === this.lastKey && Math.abs(now - this.done) < near) { return; }
    this.lastKey = f.key; this.done = now; this.count++;
    f.text = infoText(f.info); f.aprs = parse(f);
    if (this.ev.onFrame) { this.ev.onFrame(f); }
  };
  Decoder.prototype.flush = function () { if (this.wait) { this.settle(); } };

  // ---------- APRS-Inhalt ----------
  function plain(t) {
    var m = /^(\d\d)([\d ]{2})\.([\d ]{2})([NS])(.)(\d{3})([\d ]{2})\.([\d ]{2})([EW])(.)/.exec(t); if (!m) { return null; }
    var n = function (x) { return x.replace(/ /g, "0"); };
    var lat = +m[1] + parseFloat(n(m[2]) + "." + n(m[3])) / 60, lon = +m[6] + parseFloat(n(m[7]) + "." + n(m[8])) / 60;
    if (lat > 90 || lon > 180) { return null; }
    return { lat: m[4] === "S" ? -lat : lat, lon: m[9] === "W" ? -lon : lon, rest: t.slice(m[0].length) };
  }
  function packed(t) {
    if (!/^[\/\\A-Za-j][!-{]{8}[!-~][ -~]{3}/.test(t)) { return null; }
    var v = function (i) { return (((t.charCodeAt(i) - 33) * 91 + t.charCodeAt(i + 1) - 33) * 91 + t.charCodeAt(i + 2) - 33) * 91 + t.charCodeAt(i + 3) - 33; };
    var lat = 90 - v(1) / 380926, lon = -180 + v(5) / 190463;
    return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? { lat: lat, lon: lon, rest: t.slice(13) } : null;
  }
  function where(t) { return plain(t) || packed(t); }
  function mice(dst, b) {
    var d = dst.split("-")[0], digits = "", north, off, west, i, c;
    if (d.length !== 6 || b.length < 9) { return null; }
    for (i = 0; i < 6; i++) {
      c = d[i];
      if (/\d/.test(c)) { digits += c; } else if (/[A-J]/.test(c)) { digits += c.charCodeAt(0) - 65; } else if (/[P-Y]/.test(c)) { digits += c.charCodeAt(0) - 80; } else if (/[KLZ]/.test(c)) { digits += "0"; } else { return null; }
    }
    north = /[P-Z]/.test(d[3]); off = /[P-Z]/.test(d[4]); west = /[P-Z]/.test(d[5]);
    var deg = b[1] - 28 + (off ? 100 : 0), min = b[2] - 28, hun = b[3] - 28;
    if (deg >= 180 && deg <= 189) { deg -= 80; } else if (deg >= 190 && deg <= 199) { deg -= 190; }
    if (min >= 60) { min -= 60; }
    var lat = +digits.slice(0, 2) + parseFloat(digits.slice(2, 4) + "." + digits.slice(4)) / 60, lon = deg + (min + hun / 100) / 60;
    if (lat > 90 || deg < 0 || lon > 180 || min < 0 || hun < 0 || hun > 99) { return null; }
    var rest = infoText(b.slice(9)).replace(/^[>\]\x60'T]/, "").replace(/^.{3}\}/, "").replace(/(_.|=|\|.|\^)$/, "");
    return { lat: north ? lat : -lat, lon: west ? -lon : lon, rest: rest };
  }
  function parse(f) {
    var t = f.text, c = t[0], p, m;
    if (!f.ui || f.pid !== 0xf0 || !t) { return { kind: "Daten", text: t }; }
    function pos(q, kind) { return q ? { kind: kind || "Position", lat: q.lat, lon: q.lon, text: q.rest.trim() } : null; }
    if (c === "!" || c === "=") { p = pos(where(t.slice(1))); }
    else if ((c === "/" || c === "@") && /^\d{6}[zh\/]/.test(t.slice(1))) { p = pos(where(t.slice(8))); }
    else if (c === "\x60" || c === "'") { p = pos(mice(f.dst, f.info)); }
    else if (c === ";" && t.length > 18) { p = pos(where(t.slice(18)), "Objekt"); if (p) { p.name = t.slice(1, 10).trim(); } }
    else if (c === ">") { p = { kind: "Status", text: t.slice(1).replace(/^\d{6}z/, "").trim() }; }
    else if (c === ":" && (m = /^:([^:]{9}):([\s\S]*)$/.exec(t))) {
      var to = m[1].trim(), body = m[2], a = /^(ack|rej)(\w{1,5})\s*$/.exec(body);
      p = /^BLN/.test(to) ? { kind: "Rundspruch", text: body.trim() } : a ? { kind: a[1] === "ack" ? "Bestätigung" : "Ablehnung", to: to, text: "Nr. " + a[2] } : { kind: "Nachricht", to: to, text: body.replace(/\{\w{1,5}\}?\w*$/, "").trim() };
    }
    else if (c === "T" && t[1] === "#") { p = { kind: "Telemetrie", text: t.slice(2) }; }
    return p || { kind: "Text", text: t };
  }
  var api = { Decoder: Decoder, parse: parse, crcOk: crcOk };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; } else { root.OrbitAPRS = api; }
})(this);

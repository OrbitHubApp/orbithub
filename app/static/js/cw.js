/* OrbitHub CW-Dekoder: Morsetelegrafie (Satellitenbaken) aus dem NF-Signal.
 * Laeuft komplett im Browser, ohne DOM auch in Node testbar.
 *  1. Tonsuche: gemitteltes Spektrum, staerkster schmaler Ton 300-2800 Hz
 *  2. Huellkurve: auf den Ton gemischt, schmal gefiltert; der Ton laeuft voraus,
 *     damit nach einem Sprung der Anfang nicht fehlt
 *  3. Schwelle zwischen Rauschen und Ton im Fenster um den Messpunkt
 *  4. Tempo aus den Zeichenlaengen; die laufende Durchsage wird mit jedem
 *     Zeichen neu gelesen, so korrigiert sich der Anfang selbst */
(function (root) {
  "use strict";
  var CODE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G", "....": "H", "..": "I", ".---": "J",
    "-.-": "K", ".-..": "L", "--": "M", "-.": "N", "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T",
    "..-": "U", "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5", "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", "-..-.": "/", "-...-": "=", ".-.-.": "+", "-....-": "-", "---...": ":", ".--.-.": "@",
    "-.--.": "(", "-.--.-": ")", ".----.": "'", ".-..-.": "\"", "...-.-": "<SK>", "-.-.-": "<KA>", ".-...": "&"
  };
  var N = 1024, HOP = 512, ENV_MS = 4;

  function median(a) { var b = Array.prototype.slice.call(a).sort(function (x, y) { return x - y; }); return b.length ? b[b.length >> 1] : 0; }
  function quant(a, q) { var b = Array.prototype.slice.call(a).sort(function (x, y) { return x - y; }); return b[Math.min(b.length - 1, Math.floor(b.length * q))] || 0; }

  function fft(re, im) {
    var n = re.length, i, j = 0, k, len;
    for (i = 1; i < n; i++) {
      for (k = n >> 1; j & k; k >>= 1) { j ^= k; }
      j ^= k;
      if (i < j) { var t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
    }
    for (len = 2; len <= n; len <<= 1) {
      var a = -2 * Math.PI / len, wr = Math.cos(a), wi = Math.sin(a), h = len >> 1;
      for (i = 0; i < n; i += len) {
        var cr = 1, ci = 0;
        for (k = 0; k < h; k++) {
          var p = i + k, q = p + h, xr = re[q] * cr - im[q] * ci, xi = re[q] * ci + im[q] * cr;
          re[q] = re[p] - xr; im[q] = im[p] - xi; re[p] += xr; im[p] += xi;
          var nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
        }
      }
    }
  }

  function Decoder(rate, opts) {
    opts = opts || {};
    this.onUpdate = opts.onUpdate || function () {};
    this.onLine = opts.onLine || function () {};
    this.dec = Math.max(1, Math.round(rate / 8000));
    this.fs = rate / this.dec;
    // Tiefpass vor dem Ausduennen
    var L = this.dec * 12 + 1, fc = 3300 / rate, sum = 0, i;
    this.h = new Float32Array(L);
    for (i = 0; i < L; i++) {
      var x = i - (L - 1) / 2, s = x ? Math.sin(2 * Math.PI * fc * x) / (Math.PI * x) : 2 * fc;
      this.h[i] = s * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (L - 1))); sum += this.h[i];
    }
    for (i = 0; i < L; i++) { this.h[i] /= sum; }
    this.tail = new Float32Array(L - 1);
    this.phase = 0;
    this.win = new Float32Array(N);
    for (i = 0; i < N; i++) { this.win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / N); }
    this.buf = []; this.base = 0;            // 8-kHz-Signal ab Probe "base"
    this.fpos = 0;                           // naechster FFT-Anfang
    this.spec = null; this.tones = [];       // Ton je FFT-Schritt
    this.tone = 0; this.snr = 0; this.locked = false; this.cand = 0; this.candN = 0; this.lost = 99;
    this.step = Math.round(this.fs * ENV_MS / 1000);
    this.epos = 0; this.env = []; this.ebase = 0; this.dpos = 0;
    this.on = false; this.runs = []; this.runLen = 0; this.sum = 0; this.peak = 0; this.quality = 0;
    this.dot = 60 / ENV_MS; this.level = 0; this.quiet = 0; this.text = "";
  }

  Decoder.prototype.process = function (x) {
    var L = this.h.length, all = new Float32Array(this.tail.length + x.length), i, k;
    all.set(this.tail); all.set(x, this.tail.length);
    for (i = this.phase; i + L <= all.length; i += this.dec) {
      var s = 0; for (k = 0; k < L; k++) { s += all[i + k] * this.h[k]; }
      this.buf.push(s);
    }
    this.phase = i - (all.length - (L - 1));
    this.tail = all.slice(all.length - (L - 1));
    this._tones(); this._envelope(); this._detect(false);
    if (this.buf.length > this.fs * 6) { var cut = Math.min(this.fpos, this.epos) - this.base - N; if (cut > 0) { this.buf.splice(0, cut); this.base += cut; } }
  };

  Decoder.prototype._tones = function () {
    var bw = this.fs / N, lo = Math.ceil(300 / bw), hi = Math.floor(2800 / bw), re, im, i;
    while (this.fpos + N <= this.base + this.buf.length) {
      re = new Float32Array(N); im = new Float32Array(N);
      for (i = 0; i < N; i++) { re[i] = this.buf[this.fpos - this.base + i] * this.win[i]; }
      fft(re, im);
      if (!this.spec) { this.spec = new Float32Array(hi + 2); this.now = new Float32Array(hi + 2); this.first = true; }
      for (i = lo - 1; i <= hi + 1; i++) {
        var p = re[i] * re[i] + im[i] * im[i]; this.now[i] = p;
        this.spec[i] = this.first ? p : this.spec[i] * 0.92 + p * 0.08;
      }
      this.first = false;
      // Rauschen gleich neben dem Ton messen: das CW-Filter des Geraets laesst nur
      // einen Teil des Spektrums durch, am Rand zaehlt die Seite innerhalb
      var best = lo, ratio = 0, side = 18, sp = this.spec;
      for (i = lo; i <= hi; i++) {
        if (sp[i] < sp[i - 1] || sp[i] < sp[i + 1]) { continue; }
        var fl = Math.max(i - lo > 6 ? median(sp.subarray(Math.max(lo, i - 3 - side), i - 2)) : 0, hi - i > 6 ? median(sp.subarray(i + 3, Math.min(hi, i + 3 + side) + 1)) : 0) + 1e-12;
        if (sp[i] / fl > ratio) { ratio = sp[i] / fl; best = i; }
      }
      this.seen = (this.seen || 0) + 1;
      // Schwerpunkt um das Maximum
      var a = this.spec[best - 1], b = this.spec[best], c = this.spec[best + 1], f = (best + (c - a) / (a + b + c)) * bw;
      this.snr = this.seen > 12 ? ratio : 0;
      if (this.snr > (this.locked ? 3.2 : 5)) {
        this.lost = 0;
        if (!this.locked) { this.tone = f; this.locked = true; this.candN = 0; }
        else if (Math.abs(f - this.tone) < 25) { this.tone += (f - this.tone) * 0.25; this.candN = 0; }
        else {
          // anderer Ton staerker: erst nach kurzer Bestaetigung springen
          if (Math.abs(f - this.cand) < 25) { this.candN++; } else { this.candN = 1; }
          this.cand = f;
          if (this.candN >= 5) { this.tone = f; this.candN = 0; }
        }
      } else if (++this.lost > 25) { this.locked = false; }
      this.tones.push({ at: this.fpos, f: this.locked ? this.tone : 0 });
      this.fpos += HOP;
    }
  };

  // Ton fuer Probe n: der Wert, der 0,8 s spaeter gefunden wurde
  Decoder.prototype._toneAt = function (n) {
    var t = this.tones, want = n + this.fs * 0.8;
    while (t.length > 1 && t[1].at <= want) { t.shift(); }
    return t.length ? t[0].f : 0;
  };

  Decoder.prototype._envelope = function () {
    var W = Math.round(this.fs * Math.max(0.012, Math.min(0.03, this.dot * ENV_MS / 1000 * 0.4)));
    while (this.epos + W + this.fs * 0.9 <= this.base + this.buf.length) {
      var f = this._toneAt(this.epos), v = 0;
      if (f) {
        var w = 2 * Math.PI * f / this.fs, cr = 1, ci = 0, wr = Math.cos(w), wi = Math.sin(w), r = 0, q = 0, o = this.epos - this.base, sw = 0;
        for (var i = 0; i < W; i++) {
          var g = 0.5 - 0.5 * Math.cos(2 * Math.PI * (i + 0.5) / W) + 0.15, s = this.buf[o + i] * g; sw += g;
          r += s * cr; q += s * ci; var nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
        }
        v = 2 * Math.sqrt(r * r + q * q) / sw;
      }
      this.env.push(v); this.epos += this.step;
    }
  };

  Decoder.prototype._detect = function (end) {
    var ahead = end ? 0 : Math.round(600 / ENV_MS), back = Math.round(900 / ENV_MS), changed = false;
    while (this.dpos + ahead < this.ebase + this.env.length) {
      var i = this.dpos - this.ebase;
      if (!(this.dpos % 10) || this.hi === undefined) {
        var seg = this.env.slice(Math.max(0, i - back), i + ahead + 1);
        // Pegel oertlich nah messen, damit er bei taumelnden Satelliten mitkommt
        var nh = Math.round(Math.max(75, Math.min(225, this.dot * 5.5)));
        this.hi = quant(this.env.slice(Math.max(0, i - nh), i + Math.min(ahead, nh) + 1), 0.9); this.lo = quant(seg, 0.15);
        // Rauschen allein erreicht etwa das 4-Fache; dazu nie weit unter der letzten Signalstaerke
        this.top = Math.max(this.hi, (this.top || 0) * 0.9965);
      }
      var v = this.env[i], good = this.hi > 1e-5 && this.hi > this.lo * (this.runs.length > 5 ? 3.2 : 4.6) && this.hi > this.top * 0.16, mid = this.lo + (this.hi - this.lo) * (this.on ? 0.42 : 0.55);
      var on = good && v > mid;
      this.level = good ? v / this.hi : 0;
      if (on !== this.on) {
        this.runs.push({ on: this.on, n: this.runLen, v: this.peak || 0, m: this.sum / this.runLen }); this.on = on; this.runLen = 0; this.peak = 0; this.sum = 0; changed = true;
      }
      this.runLen++; this.dpos++; this.sum = (this.sum || 0) + v; if (v > (this.peak || 0)) { this.peak = v; }
      if (!this.on && this.runs.length && this.runLen * ENV_MS === 2800) { this._finish(); changed = false; }
      if (this.runs.length > 700) { this._finish(); }
    }
    if (this.env.length > 2500) { var cut = this.dpos - this.ebase - back - 10; if (cut > 0) { this.env.splice(0, cut); this.ebase += cut; } }
    if (changed) { this.text = this._read(false); this.readable = this.count >= 3 && this.fit < 0.33; this.onUpdate(this.readable ? this.text : "", this.wpm()); }
  };

  Decoder.prototype.wpm = function () { return Math.round(1200 / (this.dot * ENV_MS)); };

  // Laufende Durchsage (Folge von Ton/Pause) in Text umsetzen
  Decoder.prototype._read = function (final) {
    var r = this.runs.map(function (x) { return { on: x.on, n: x.n, v: x.v, m: x.m }; }), i, d = this.dot;
    // Rauschreste am Rand: deutlich schwaecher als die Durchsage selbst
    var ref = quant(r.filter(function (x) { return x.on && x.n > 3; }).map(function (x) { return x.v; }), 0.5) * 0.38;
    function weak(x) { return !x.on || x.v < ref || x.n < 4; }
    while (r.length && weak(r[0])) { r.shift(); }
    while (r.length && weak(r[r.length - 1])) { r.pop(); }
    // Guete: Pegel in den Zeichen gegen Pegel in den Pausen
    var lv = function (o) { return median(r.filter(function (x) { return x.on === o && x.m > 0; }).map(function (x) { return x.m; })); };
    this.quality = r.length > 4 ? lv(true) / (lv(false) + 1e-9) : 0;
    function clean(min) {
      // kuerzeste Stoerung zuerst entfernen, Nachbarn verschmelzen
      for (;;) {
        var k = -1;
        for (var j = 0; j < r.length; j++) { if (r[j].n < min && (k < 0 || r[j].n < r[k].n)) { k = j; } }
        if (k < 0) { return; }
        if (k === 0 || k === r.length - 1) { r.splice(k, 1); if (k === 0 && r.length && !r[0].on) { r.shift(); } }
        else { r[k - 1].n += r[k].n + r[k + 1].n; r.splice(k, 2); }
      }
    }
    clean(3);
    var marks = r.filter(function (x) { return x.on; }).map(function (x) { return x.n; });
    if (!marks.length) { return ""; }
    // laeuft die Durchsage laenger, das Tempo nur noch ab und zu neu bestimmen
    var keep = !final && r.length > 40 && this.runs.length % 8;
    if (!keep) { d = this._dot(marks, r) || d; }
    clean(d * 0.42);
    marks = r.filter(function (x) { return x.on; }).map(function (x) { return x.n; });
    if (!keep) { d = this._dot(marks, r) || d; }
    this.dot = Math.max(6, Math.min(60, d));
    // Pausenlaengen: Grenze zwischen Zeichen und Wort aus dem Bestand
    var out = "", sym = "", bad = 0, cnt = 0;
    function put() { if (!sym) { return; } cnt++; if (CODE[sym]) { out += CODE[sym]; } else { bad++; out += "·"; } sym = ""; }
    var gapD = this.gap || d;
    for (i = 0; i < r.length; i++) {
      var u = r[i].n / d;
      if (r[i].on) { if (u > 9) { put(); out += " "; bad++; } else { sym += u < 2 ? "." : "-"; } }
      else { u = r[i].n / gapD; if (u > 5) { put(); out += " "; } else if (u > 2) { put(); } }
    }
    put();
    this.bad = cnt ? bad / cnt : 1; this.count = cnt;
    return out.replace(/ +/g, " ").trim();
  };

  // Punktlaenge: die, zu der Zeichen (1 oder 3) und Pausen (1, 3 oder 7) am besten passen.
  // Ausreisser zaehlen nur begrenzt, einzelne Stoerspitzen kippen das Tempo also nicht.
  Decoder.prototype._dot = function (marks, r) {
    var gaps = r.filter(function (x) { return !x.on; }).map(function (x) { return x.n; }).slice(-90), self = this, best = 0, low = 1e9;
    marks = marks.slice(-90);
    if (!marks.length) { return 0; }
    function off(n, d, set) { var m = 0.45; for (var k = 0; k < set.length; k++) { m = Math.min(m, Math.abs(Math.log(n / (d * set[k])))); } return m; }
    for (var d = 7; d <= 60; d *= 1.03) {
      var c = 0, g = 0, i, dots = 0;
      for (i = 0; i < marks.length; i++) { c += off(marks[i], d, [1, 3]); if (marks[i] < 2 * d) { dots++; } }
      for (i = 0; i < gaps.length; i++) { g += gaps[i] > 6 * d ? 0.08 : off(gaps[i], d, [1, 3]); }
      var cost = c / marks.length + 0.7 * g / Math.max(1, gaps.length) + 0.05 * Math.abs(Math.log(d / self.dot));
      if (dots / marks.length < 0.15 && marks.length > 12) { cost += 0.15; }
      if (cost < low) { low = cost; best = d; }
    }
    this.fit = low;
    // fein nachstellen
    var ds = marks.filter(function (n) { return n > best * 0.6 && n < best * 1.6; }), da = marks.filter(function (n) { return n > best * 2.1 && n < best * 4.2; });
    var dot = ds.length && da.length ? (median(ds) + median(da) / 3) / 2 : best;
    var inner = gaps.filter(function (n) { return n < dot * 2; });
    this.gap = inner.length > 3 ? (dot + median(inner)) / 2 : dot;
    return dot;
  };

  Decoder.prototype._finish = function () {
    var t = this._read(true), ok = this.count >= 4 && this.bad <= 0.3 && this.wpm() <= 45 && this.fit < 0.33;
    // Rauschen liest sich als Folge von E, T und I
    if (ok && t.replace(/[^A-Z0-9]/g, "").length && t.replace(/[ETI ·]/g, "").length < Math.max(1, this.count * 0.25)) { ok = false; }
    this.runs = []; this.text = ""; this.readable = false;
    if (ok) { this.onLine(t, this.wpm(), Math.round(this.tone)); }
    this.onUpdate("", this.wpm());
  };
  Decoder.prototype.flush = function () {
    var pad = new Float32Array(Math.round(this.fs * this.dec * 5)); this.process(pad); this._detect(true);
    if (this.runs.length) { this.runs.push({ on: this.on, n: this.runLen, v: this.peak || 0, m: (this.sum || 0) / Math.max(1, this.runLen) }); this._finish(); }
  };

  root.OrbitCW = { Decoder: Decoder, CODE: CODE };
  if (typeof module !== "undefined") { module.exports = root.OrbitCW; }
})(typeof window !== "undefined" ? window : globalThis);

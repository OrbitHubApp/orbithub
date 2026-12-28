#!/usr/bin/env python3
"""OrbitHub – Mac-Brücke für den ICOM IC-7300 (USB am Mac).

Läuft auf dem Mac, an dem der IC-7300 per USB hängt, und macht ihn im LAN
für OrbitHub (Q8B) erreichbar – so wie kappanhang den IC-705 per WLAN:

  :4533  rigctld-kompatibler Steuerserver (Hamlib-Zeilenprotokoll), spricht
         CI-V direkt über die USB-Seriellschnittstelle. Versteht dieselben
         OrbitHub-Erweiterungen wie das gepatchte kappanhang (l SQLSTAT,
         l SQLFRESH, l METERS, R/r, O/o, C/c, U/u TONE|TSQL) und zusätzlich
         den Tuner (U/u TUNER, G TUNE, l TUNESTAT).
  :4540  Empfangston: s16le, 12 kHz, mono (beliebig viele Abnehmer)
  :4541  Sendeton:   s16le, 12 kHz, mono (ein Absender)
  :4542  HTTP: GET /status, GET /log, POST /config {max_power_w}, POST /restart

Sicherheit:
  * Leistungsgrenze (Standard 30 W): vor jedem PTT und jedem Abstimmen wird
    die eingestellte Leistung geprüft und bei Bedarf heruntergesetzt;
    „L RFPOWER“ wird auf die Grenze begrenzt.
  * PTT-Wächter: spätestens nach 180 s wird PTT abgeschaltet.

Nur Python-Standardbibliothek; Audio über sox (brew install sox).
Der IC-7300 und der IC-705 haben dieselben CI-V-Meterskalen (Po 213 = 100 %,
ALC 120 = Ende der ALC-Zone, SWR 0/48/80/120 = 1,0/1,5/2,0/3,0).
"""
from __future__ import annotations

import collections
import glob
import json
import logging
import os
import select
import socket
import subprocess
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.6"
BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"

RIG_ADDR = int(os.environ.get("CIV_ADDR", "94"), 16)   # IC-7300 Standard 94h
CTRL_ADDR = 0xE0
CAT_PORT = int(os.environ.get("CAT_PORT", "4533"))
RX_PORT = int(os.environ.get("RX_AUDIO_PORT", "4540"))
TX_PORT = int(os.environ.get("TX_AUDIO_PORT", "4541"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "4542"))
RATE = 12000
PTT_WATCHDOG_S = 180.0

LOG_LINES: collections.deque = collections.deque(maxlen=300)


class _LogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        LOG_LINES.append(self.format(record))


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
_h = _LogHandler()
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_h)
log = logging.getLogger("ic7300")


def load_config() -> dict:
    cfg = {"max_power_w": 30, "serial": "", "baud": 0}
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


CONFIG = load_config()
AUDIO_DEVICE = os.environ.get("AUDIO_DEVICE") or CONFIG.get("audio_device") or "USB Audio CODEC"


# ------------------------------------------------------------------ BCD ---

def bcd_le(value: int, nbytes: int) -> bytes:
    """Zahl als BCD, niederwertigstes Byte zuerst (Frequenzen, Offset)."""
    digits = f"{int(value):0{nbytes * 2}d}"[-nbytes * 2:]
    out = bytearray()
    for i in range(nbytes):
        pair = digits[len(digits) - 2 * (i + 1): len(digits) - 2 * i]
        out.append((int(pair[0]) << 4) | int(pair[1]))
    return bytes(out)


def from_bcd_le(data: bytes) -> int:
    value = 0
    for b in reversed(data):
        value = value * 100 + (b >> 4) * 10 + (b & 0x0F)
    return value


def bcd_be(value: int, nbytes: int) -> bytes:
    """Zahl als BCD, höchstwertiges Byte zuerst (Pegel, CTCSS)."""
    return bytes(reversed(bcd_le(value, nbytes)))


def from_bcd_be(data: bytes) -> int:
    return from_bcd_le(bytes(reversed(data)))


# --------------------------------------------------------------- CI-V ---

class CivError(RuntimeError):
    pass


BAUDS = {115200: termios.B115200, 57600: termios.B57600, 38400: termios.B38400,
         19200: termios.B19200, 9600: termios.B9600}


def find_serial() -> list[str]:
    if CONFIG.get("serial"):
        return [CONFIG["serial"]]
    pats = ["/dev/cu.SLAB_USBtoUART*", "/dev/cu.usbserial-*", "/dev/cu.usbmodem*"]
    found: list[str] = []
    for p in pats:
        found += sorted(glob.glob(p))
    return found


class Civ:
    """CI-V über die USB-Seriellschnittstelle des IC-7300 (ein Befehl zur Zeit)."""

    def __init__(self) -> None:
        self.fd: int | None = None
        self.path = ""
        self.baud = 0
        self.lock = threading.RLock()
        self.error: str | None = "noch nicht verbunden"
        self.last_ok = 0.0
        self.freq_hz = 0
        self.ptt = False
        self.ptt_since = 0.0
        self.meters = {"po": 0, "alc": 0, "swr": 0, "t": 0.0}
        self.rptr_sign = ""

    # -- Verbindung
    def _open(self, path: str, baud: int) -> int:
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, _, _, cc = attrs
        iflag = 0
        oflag = 0
        lflag = 0
        cflag = (cflag & ~(termios.CSIZE | termios.PARENB | termios.CSTOPB | termios.HUPCL)) \
            | termios.CS8 | termios.CREAD | termios.CLOCAL
        if hasattr(termios, "CRTSCTS"):
            cflag &= ~termios.CRTSCTS
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        speed = BAUDS[baud]
        termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, speed, speed, cc])
        termios.tcflush(fd, termios.TCIOFLUSH)
        return fd

    def connect(self) -> bool:
        with self.lock:
            self.close()
            ports = find_serial()
            if not ports:
                self.error = "Keine USB-Seriellschnittstelle gefunden – ist der IC-7300 per USB angeschlossen und eingeschaltet?"
                return False
            bauds = [CONFIG["baud"]] if CONFIG.get("baud") in BAUDS else [115200, 19200, 9600, 38400, 57600]
            for path in ports:
                for baud in bauds:
                    try:
                        self.fd = self._open(path, baud)
                    except OSError as exc:
                        self.error = f"{path}: {exc}"
                        self.fd = None
                        continue
                    self.path, self.baud = path, baud
                    try:
                        self.freq_hz = self.read_freq()
                        self.error = None
                        log.info("IC-7300 an %s mit %d Baud, %d Hz", path, baud, self.freq_hz)
                        return True
                    except CivError:
                        self.close()
            self.error = ("Der IC-7300 antwortet nicht auf CI-V (" + ", ".join(ports) + "). "
                          "Am Gerät prüfen: MENU › SET › Connectors › CI-V: CI-V Address 94h, "
                          "CI-V USB Port = Unlink from [REMOTE], CI-V USB Echo Back = OFF.")
            return False

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd = None

    # -- Rahmen
    def _read_frames(self, timeout: float) -> list[bytes]:
        """Liest alle vollständigen Rahmen, die bis zum Zeitablauf eintreffen."""
        buf = b""
        frames: list[bytes] = []
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], max(0.0, end - time.time()))
            if not r:
                break
            chunk = os.read(self.fd, 256)
            if not chunk:
                continue
            buf += chunk
            while True:
                s = buf.find(b"\xfe\xfe")
                e = buf.find(b"\xfd", s + 2) if s >= 0 else -1
                if s < 0 or e < 0:
                    break
                frames.append(buf[s + 2:e])
                buf = buf[e + 1:]
            if frames and frames[-1][:1] == bytes([CTRL_ADDR]):
                return frames
        return frames

    def request(self, cmd: bytes, timeout: float = 0.35, tries: int = 2) -> bytes:
        """Sendet einen Befehl, gibt die Nutzdaten der Antwort zurück
        (ohne Adressen; bei OK/NG nur 0xFB/0xFA)."""
        with self.lock:
            if self.fd is None and not self.connect():
                raise CivError(self.error or "nicht verbunden")
            frame = b"\xfe\xfe" + bytes([RIG_ADDR, CTRL_ADDR]) + cmd + b"\xfd"
            for attempt in range(tries):
                try:
                    termios.tcflush(self.fd, termios.TCIFLUSH)
                    os.write(self.fd, frame)
                    deadline = time.time() + timeout
                    while time.time() < deadline:
                        for f in self._read_frames(deadline - time.time()):
                            # Antwort an uns, vom Gerät; Echo/Transceive-Meldungen überspringen
                            if len(f) >= 3 and f[0] == CTRL_ADDR and f[1] == RIG_ADDR:
                                body = f[2:]
                                if body[:1] in (b"\xfb", b"\xfa"):
                                    self.last_ok = time.time()
                                    return body[:1]
                                if body[:len(cmd[:2])] == cmd[:min(2, len(cmd))] or body[:1] == cmd[:1]:
                                    self.last_ok = time.time()
                                    return body
                except OSError as exc:
                    self.error = f"Schnittstelle getrennt: {exc}"
                    self.close()
                    if not self.connect():
                        raise CivError(self.error) from exc
            raise CivError("keine Antwort vom IC-7300")

    def cmd_ok(self, cmd: bytes) -> None:
        r = self.request(cmd)
        if r != b"\xfb":
            raise CivError("Gerät lehnt den Befehl ab (NG)")

    # -- Grundfunktionen
    def read_freq(self) -> int:
        r = self.request(b"\x03")
        if len(r) < 6:
            raise CivError("Frequenz unlesbar")
        self.freq_hz = from_bcd_le(r[1:6])
        return self.freq_hz

    def set_freq(self, hz: int) -> None:
        self.cmd_ok(b"\x05" + bcd_le(hz, 5))
        self.freq_hz = hz

    def level(self, sub: bytes) -> int:
        r = self.request(sub)
        return from_bcd_be(r[len(sub):len(sub) + 2])

    def set_level(self, sub: bytes, raw: int) -> None:
        self.cmd_ok(sub + bcd_be(max(0, min(255, int(raw))), 2))

    def max_power_raw(self) -> int:
        return round(max(1, min(100, float(CONFIG.get("max_power_w", 30)))) / 100 * 255)

    def enforce_power(self) -> None:
        cur = self.level(b"\x14\x0a")
        lim = self.max_power_raw()
        if cur > lim:
            self.set_level(b"\x14\x0a", lim)
            log.info("Leistung von %d auf %d (Grenze %s W) gesenkt", cur, lim, CONFIG.get("max_power_w"))

    def set_ptt(self, on: bool) -> None:
        with self.lock:
            if on:
                self.enforce_power()
                self.split_guard()
            self.cmd_ok(b"\x1c\x00" + (b"\x01" if on else b"\x00"))
            self.ptt = on
            self.ptt_since = time.time() if on else 0.0
            log.info("PTT %s", "EIN" if on else "aus")

    # -- Relaisablage über Split (der IC-7300 kennt CI-V 0F 10/11/12 und 0C/0D nicht)
    def split_on(self) -> bool:
        r = self.request(b"\x0f")
        return len(r) > 1 and r[1] == 0x01

    def vfo_b(self) -> int:
        r = self.request(b"\x25\x01")
        return from_bcd_le(r[2:7])

    def set_repeater(self, sign: str) -> None:
        if sign not in ("+", "-"):
            self.cmd_ok(b"\x0f\x00")
            self.rptr_sign = ""
            return
        fa = self.read_freq()
        offs = int(CONFIG.get("rptr_offs_hz") or 100000)
        fb = fa + offs if sign == "+" else fa - offs
        m = self.request(b"\x04")
        mode, fil = (m[1], m[2]) if len(m) > 2 else (0x05, 1)
        self.cmd_ok(b"\x25\x01" + bcd_le(fb, 5))
        self.cmd_ok(b"\x26\x01" + bytes([mode, 0, fil]))
        self.cmd_ok(b"\x0f\x01")
        self.rptr_sign = sign
        log.info("Relaisablage %s%d Hz (Split, VFO B %d Hz)", sign, offs, fb)

    def repeater_shift(self) -> str:
        if not self.split_on():
            return "None"
        return "+" if self.vfo_b() > self.read_freq() else "-"

    def split_guard(self) -> None:
        """Nie außerhalb von FM mit Split senden (FT8 würde sonst auf VFO B landen)."""
        try:
            if self.split_on():
                m = self.request(b"\x04")
                if not (len(m) > 1 and m[1] == 0x05):
                    self.cmd_ok(b"\x0f\x00")
                    log.warning("Split abgeschaltet (kein FM)")
        except CivError:
            pass

    def read_meters(self) -> None:
        po = self.level(b"\x15\x11")
        swr = self.level(b"\x15\x12")
        alc = self.level(b"\x15\x13")
        self.meters = {"po": po, "alc": alc, "swr": swr, "t": time.time()}


CIV = Civ()

S_METER = b"\x15\x02"
RF_POWER = b"\x14\x0a"
AF_GAIN = b"\x14\x01"
USB_AF_LEVEL = b"\x1a\x05\x00\x60"  # IC-7300: ACC/USB AF Output Level

MODES = {"LSB": 0x00, "USB": 0x01, "AM": 0x02, "CW": 0x03, "RTTY": 0x04, "FM": 0x05,
         "CW-R": 0x07, "RTTY-R": 0x08}
MODE_NAMES = {v: k for k, v in MODES.items()}
PASSBANDS = {  # Filterbreiten FIL1/FIL2/FIL3 (Werkseinstellung) für die m-Antwort
    "LSB": (3000, 2400, 1800), "USB": (3000, 2400, 1800), "AM": (9000, 6000, 3000),
    "CW": (1200, 500, 250), "CW-R": (1200, 500, 250), "RTTY": (2400, 500, 250),
    "RTTY-R": (2400, 500, 250), "FM": (15000, 10000, 7000),
}


def swr_from_raw(raw: int) -> float:
    pts = [(0, 1.0), (48, 1.5), (80, 2.0), (120, 3.0), (255, 6.0)]
    for (r0, v0), (r1, v1) in zip(pts, pts[1:]):
        if raw <= r1:
            return v0 + (v1 - v0) * (raw - r0) / (r1 - r0)
    return 6.0


# ------------------------------------------------------ rigctld-Server ---

def handle_command(line: str) -> str:
    parts = line.strip().split()
    if not parts:
        return ""
    c = parts[0]
    a = parts[1:]
    ok = "RPRT 0\n"
    try:
        if c in ("f", "\\get_freq"):
            return f"{CIV.read_freq()}\n"
        if c in ("F", "\\set_freq") and a:
            hz = int(float(a[0]))
            if not 30_000 <= hz <= 74_800_000:
                return "RPRT -1\n"
            CIV.set_freq(hz)
            return ok
        if c in ("m", "\\get_mode"):
            r = CIV.request(b"\x04")
            mode = MODE_NAMES.get(r[1], "USB") if len(r) > 1 else "USB"
            fil = r[2] if len(r) > 2 and 1 <= r[2] <= 3 else 1
            try:
                d = CIV.request(b"\x1a\x06")
                if len(d) > 2 and d[2] == 1 and mode in ("USB", "LSB", "FM", "AM"):
                    mode = "PKT" + mode
            except CivError:
                pass
            base = mode[3:] if mode.startswith("PKT") else mode
            return f"{mode}\n{PASSBANDS.get(base, (3000, 2400, 1800))[fil - 1]}\n"
        if c in ("M", "\\set_mode") and a:
            mode = a[0].upper()
            data = mode.startswith("PKT")
            base = mode[3:] if data else mode
            if base not in MODES:
                return "RPRT -11\n"
            pb = int(float(a[1])) if len(a) > 1 else 0
            if pb <= 0:
                fil = 1
            elif pb <= 1800:  # gleiche Schwellen wie kappanhang beim IC-705
                fil = 3
            elif pb <= 2400:
                fil = 2
            else:
                fil = 1
            CIV.cmd_ok(b"\x06" + bytes([MODES[base], fil]))
            CIV.cmd_ok(b"\x1a\x06" + (bytes([1, fil]) if data else b"\x00\x00"))
            if base != "FM" or data:
                CIV.split_guard()
            return ok
        if c in ("T", "\\set_ptt") and a:
            CIV.set_ptt(a[0] not in ("0",))
            return ok
        if c in ("t", "\\get_ptt"):
            r = CIV.request(b"\x1c\x00")
            CIV.ptt = len(r) > 2 and r[2] == 1
            return f"{1 if CIV.ptt else 0}\n"
        if c in ("l", "\\get_level") and a:
            name = a[0].upper()
            if name == "SQL":
                return f"{CIV.level(bytes([0x14, 0x03])) / 255:.6f}\n"
            if name == "RAWSTR":
                return f"{CIV.level(S_METER)}\n"
            if name == "STRENGTH":
                raw = CIV.level(S_METER)
                db = raw / 120 * 54 - 54 if raw <= 120 else (raw - 120) / 121 * 60
                return f"{round(db)}\n"
            if name in ("SQLSTAT", "SQLFRESH"):
                r = CIV.request(b"\x15\x01")
                return f"{1 if len(r) > 2 and r[2] == 1 else 0}\n"
            if name == "RFPOWER":
                return f"{CIV.level(RF_POWER) / 255:.6f}\n"
            if name == "AF":  # Lautstärke (AF-Regler)
                return f"{CIV.level(AF_GAIN) / 255:.6f}\n"
            if name == "USBAF":  # Menü ACC/USB AF Output Level (Pegel zum Mac)
                r = CIV.request(USB_AF_LEVEL)
                return f"{from_bcd_be(r[4:6]) / 255:.6f}\n"
            if name in ("METERS", "RFPOWER_METER", "ALC", "SWR"):
                if CIV.ptt:
                    CIV.read_meters()
                m = CIV.meters
                if name == "RFPOWER_METER":
                    return f"{min(1, m['po'] / 213):.3f}\n"
                if name == "ALC":
                    return f"{min(1, m['alc'] / 120):.3f}\n"
                if name == "SWR":
                    return f"{swr_from_raw(m['swr']):.2f}\n"
                age = time.time() - m["t"] if m["t"] else 9999.0
                return f"{1 if CIV.ptt else 0} {m['po']} {m['alc']} {m['swr']} {age:.1f}\n"
            if name == "TUNESTAT":
                r = CIV.request(b"\x1c\x01")
                return f"{r[2] if len(r) > 2 else 0}\n"
            return "RPRT -11\n"
        if c in ("L", "\\set_level") and len(a) >= 2:
            name, v = a[0].upper(), float(a[1])
            if not 0 <= v <= 1:
                return "RPRT -1\n"
            if name == "SQL":
                CIV.set_level(b"\x14\x03", round(v * 255))
                return ok
            if name == "RFPOWER":
                CIV.set_level(b"\x14\x0a", min(round(v * 255), CIV.max_power_raw()))
                return ok
            if name == "AF":
                CIV.set_level(AF_GAIN, round(v * 255))
                return ok
            if name == "USBAF":
                CIV.cmd_ok(USB_AF_LEVEL + bcd_be(round(v * 255), 2))
                return ok
            return "RPRT -11\n"
        if c in ("R", "\\set_rptr_shift") and a:
            CIV.set_repeater(a[0])
            return ok
        if c in ("r", "\\get_rptr_shift"):
            return CIV.repeater_shift() + "\n"
        if c in ("O", "\\set_rptr_offs") and a:
            hz = int(float(a[0]))
            if not 0 <= hz <= 10_000_000:
                return "RPRT -1\n"
            CONFIG["rptr_offs_hz"] = hz
            save_config(CONFIG)
            if CIV.split_on() and CIV.rptr_sign:
                CIV.set_repeater(CIV.rptr_sign)
            return ok
        if c in ("o", "\\get_rptr_offs"):
            if CIV.split_on():
                return f"{abs(CIV.vfo_b() - CIV.read_freq())}\n"
            return f"{int(CONFIG.get('rptr_offs_hz') or 100000)}\n"
        if c in ("C", "\\set_ctcss_tone") and a:
            CIV.cmd_ok(b"\x1b\x00" + bcd_be(int(a[0]), 3))
            return ok
        if c in ("c", "\\get_ctcss_tone"):
            r = CIV.request(b"\x1b\x00")
            return f"{from_bcd_be(r[2:5])}\n"
        if c in ("U", "\\set_func") and len(a) >= 2:
            name, on = a[0].upper(), a[1] not in ("0",)
            if name in ("TONE", "TSQL"):
                CIV.cmd_ok(bytes([0x16, 0x42 if name == "TONE" else 0x43, 1 if on else 0]))
                return ok
            if name == "TUNER":
                CIV.cmd_ok(b"\x1c\x01" + (b"\x01" if on else b"\x00"))
                return ok
            return "RPRT -11\n"
        if c in ("u", "\\get_func") and a:
            name = a[0].upper()
            if name in ("TONE", "TSQL"):
                sub = 0x42 if name == "TONE" else 0x43
                r = CIV.request(bytes([0x16, sub]))
                return f"{1 if len(r) > 2 and r[2] == 1 else 0}\n"
            if name == "TUNER":
                r = CIV.request(b"\x1c\x01")
                return f"{1 if len(r) > 2 and r[2] in (1, 2) else 0}\n"
            return "RPRT -11\n"
        if c in ("G", "\\vfo_op") and a and a[0].upper() == "TUNE":
            with CIV.lock:
                CIV.enforce_power()
                CIV.cmd_ok(b"\x1c\x01\x02")
            log.info("Abstimmen gestartet (%d Hz)", CIV.freq_hz)
            return ok
        if c == "W" and a:
            # Diagnose: rohen CI-V-Befehl (Hex, ohne FE FE/Adressen/FD) senden. PTT-Befehle gesperrt.
            raw = bytes.fromhex("".join(a))
            if raw[:2] in (b"\x1c\x00", b"\x1c\x01"):
                return "RPRT -1\n"
            return CIV.request(raw).hex(" ") + "\n"
        if c in ("v", "\\get_vfo"):
            return "VFOA\n"
        if c in ("q", "Q", "\\quit"):
            return ""
        return "RPRT -11\n"
    except CivError as exc:
        log.warning("%s: %s", line.strip(), exc)
        return "RPRT -6\n"
    except (ValueError, IndexError):
        return "RPRT -1\n"


def cat_client(conn: socket.socket) -> None:
    conn.settimeout(30)
    buf = b""
    try:
        while True:
            data = conn.recv(512)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode("ascii", errors="replace").strip()
                if line in ("q", "Q", "\\quit"):
                    return
                if line:
                    conn.sendall(handle_command(line).encode())
    except OSError:
        pass
    finally:
        conn.close()


def serve_tcp(port: int, handler, name: str) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(16)
    log.info("%s auf Port %d", name, port)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=handler, args=(conn,), daemon=True, name=f"{name}-{addr[0]}").start()


def ptt_watchdog() -> None:
    while True:
        time.sleep(1.0)
        if CIV.ptt and time.time() - CIV.ptt_since > PTT_WATCHDOG_S:
            log.warning("PTT-Wächter: nach %d s abgeschaltet", PTT_WATCHDOG_S)
            for _ in range(3):
                try:
                    CIV.set_ptt(False)
                    break
                except CivError:
                    time.sleep(0.3)
        if CIV.fd is None:
            CIV.connect()
            if CIV.fd is None:
                time.sleep(4)


# ---------------------------------------------------------------- Audio ---

class Audio:
    """sox: USB Audio CODEC <-> s16le/12 kHz/mono über TCP."""

    def __init__(self) -> None:
        self.rx_clients: list[socket.socket] = []
        self.rx_lock = threading.Lock()
        self.rx_proc: subprocess.Popen | None = None
        self.tx_proc: subprocess.Popen | None = None
        self.tx_conn: socket.socket | None = None
        self.rx_error: str | None = None
        self.tx_error: str | None = None
        self.rx_level = None
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.rx_fails = 0

    def sox(self) -> str:
        for p in ("/opt/homebrew/bin/sox", "/usr/local/bin/sox"):
            if os.path.exists(p):
                return p
        return "sox"

    def ffmpeg(self) -> str | None:
        for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if os.path.exists(p):
                return p
        return None

    def rx_command(self) -> list[str]:
        """Empfang bevorzugt über ffmpeg/AVFoundation: Das löst die
        Mikrofon-Freigabe von macOS korrekt aus (sox/CoreAudio tut das nicht)."""
        ff = self.ffmpeg()
        if ff:
            return [ff, "-hide_banner", "-loglevel", "error", "-f", "avfoundation",
                    "-i", ":" + AUDIO_DEVICE, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
        return [self.sox(), "-q", "-t", "coreaudio", AUDIO_DEVICE,
                "-t", "raw", "-r", str(RATE), "-e", "signed", "-b", "16", "-c", "1", "-L", "-"]

    def rx_loop(self) -> None:
        while True:
            cmd = self.rx_command()
            try:
                self.rx_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as exc:
                self.rx_error = f"{cmd[0]} nicht startbar: {exc}"
                time.sleep(10)
                continue
            log.info("Empfangston: %s startet (%s)", os.path.basename(cmd[0]), AUDIO_DEVICE)
            while True:
                chunk = self.rx_proc.stdout.read(1200)  # 50 ms
                if not chunk:
                    break
                if self.rx_error or self.rx_fails:
                    self.rx_error, self.rx_fails = None, 0
                    log.info("Empfangston läuft")
                self.rx_bytes += len(chunk)
                if self.rx_bytes % 24000 < 1200:
                    peak = max(abs(int.from_bytes(chunk[i:i + 2], "little", signed=True))
                               for i in range(0, len(chunk) - 1, 2))
                    self.rx_level = peak
                with self.rx_lock:
                    for cl in list(self.rx_clients):
                        try:
                            cl.sendall(chunk)
                        except OSError:
                            self.rx_clients.remove(cl)
                            cl.close()
            err = (self.rx_proc.stderr.read() or b"").decode(errors="replace").strip()
            msg = os.path.basename(cmd[0]) + " (Empfang) beendet: " + (err[-300:] or f"Code {self.rx_proc.poll()}")
            if "audio device properties" in err and not self.ffmpeg():
                msg += " – sox bekommt keinen Mikrofonzugriff; bitte „brew install ffmpeg“, dann /reload."
            if msg != self.rx_error:
                log.warning(msg)
            self.rx_error = msg
            self.rx_fails += 1
            time.sleep(min(30, 3 * self.rx_fails))

    def rx_client(self, conn: socket.socket) -> None:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(2.0)
        with self.rx_lock:
            self.rx_clients.append(conn)
        log.info("Empfangston-Abnehmer verbunden")

    def tx_client(self, conn: socket.socket) -> None:
        if self.tx_conn is not None:
            try:
                self.tx_conn.close()
            except OSError:
                pass
        self.tx_conn = conn
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        cmd = [self.sox(), "-q", "--buffer", "1024", "-t", "raw", "-r", str(RATE), "-e", "signed",
               "-b", "16", "-c", "1", "-L", "-", "-t", "coreaudio", AUDIO_DEVICE]
        log.info("Sendeton-Quelle verbunden")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            self.tx_error = f"sox nicht startbar: {exc}"
            conn.close()
            return
        self.tx_proc, self.tx_error = proc, None
        try:
            while True:
                data = conn.recv(2400)
                if not data:
                    break
                self.tx_bytes += len(data)
                proc.stdin.write(data)
                proc.stdin.flush()
        except (OSError, BrokenPipeError) as exc:
            self.tx_error = f"Sendeton unterbrochen: {exc}"
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.terminate()
            conn.close()
            if self.tx_conn is conn:
                self.tx_conn = None
            log.info("Sendeton-Quelle getrennt")


AUDIO = Audio()


# ------------------------------------------------------------- HTTP ---

def diag() -> dict:
    """Audio-Geräte und Zustand für die Fehlersuche (nur feste, lesende Befehle)."""
    out = {}
    try:
        r = subprocess.run([AUDIO.sox(), "-V6", "-n", "-t", "coreaudio", "orbithub-geraeteliste"],
                           capture_output=True, text=True, timeout=8)
        out["sox_devices"] = [l.strip() for l in (r.stderr + r.stdout).splitlines()
                              if "device" in l.lower() or "fail" in l.lower()][-30:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        out["sox_devices"] = [str(exc)]
    try:
        r = subprocess.run(["system_profiler", "SPAudioDataType"], capture_output=True, text=True, timeout=20)
        out["system_profiler"] = r.stdout[-4000:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        out["system_profiler"] = str(exc)
    ff = AUDIO.ffmpeg()
    if ff:
        try:
            r = subprocess.run([ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                               capture_output=True, text=True, timeout=10)
            out["avfoundation"] = [l.split("] ", 1)[-1] for l in r.stderr.splitlines() if "AVFoundation" in l][-20:]
        except (OSError, subprocess.TimeoutExpired) as exc:
            out["avfoundation"] = [str(exc)]
    out["python"] = sys.executable
    out["sox"] = AUDIO.sox()
    return out


def reload_later() -> None:
    """Brücke beenden; die Schleife in OrbitHub-IC7300.command startet sie nach
    5 s mit neuem Programmcode neu. Bewusst kein os.execv: Danach liefert
    macOS über AVFoundation nur noch Rauschen (Mikrofon-Freigabe geht verloren)."""
    def run() -> None:
        time.sleep(0.5)
        try:
            CIV.set_ptt(False)
        except CivError:
            pass
        CIV.close()
        for proc in (AUDIO.rx_proc, AUDIO.tx_proc):
            if proc is not None:
                proc.kill()
        log.info("Neustart der Brücke (über das Startskript) …")
        os._exit(0)
    threading.Thread(target=run, daemon=True).start()


def status() -> dict:
    return {
        "version": VERSION,
        "rig": "IC-7300",
        "serial": CIV.path, "baud": CIV.baud,
        "connected": CIV.fd is not None and CIV.error is None,
        "error": CIV.error,
        "last_ok_s": round(time.time() - CIV.last_ok, 1) if CIV.last_ok else None,
        "freq_hz": CIV.freq_hz,
        "ptt": CIV.ptt,
        "max_power_w": CONFIG.get("max_power_w"),
        "audio_device": AUDIO_DEVICE,
        "rx_tool": "ffmpeg" if AUDIO.ffmpeg() else "sox",
        "rx_running": AUDIO.rx_proc is not None and AUDIO.rx_proc.poll() is None,
        "rx_error": AUDIO.rx_error,
        "rx_clients": len(AUDIO.rx_clients),
        "rx_peak": AUDIO.rx_level,
        "tx_connected": AUDIO.tx_conn is not None,
        "tx_error": AUDIO.tx_error,
        "serial_candidates": find_serial(),
    }


class Http(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _send(self, code: int, payload, ctype: str = "application/json") -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/status"):
            self._send(200, status())
        elif self.path.startswith("/diag"):
            self._send(200, diag())
        elif self.path.startswith("/log"):
            self._send(200, "\n".join(LOG_LINES).encode(), "text/plain")
        else:
            self._send(404, {"error": "unbekannt"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            data = {}
        if self.path.startswith("/config"):
            if "audio_device" in data:
                CONFIG["audio_device"] = str(data["audio_device"])[:80]
                save_config(CONFIG)
                log.info("Audiogerät: %s (wirkt nach /reload)", CONFIG["audio_device"])
            if "max_power_w" in data:
                CONFIG["max_power_w"] = max(1, min(100, int(float(data["max_power_w"]))))
                save_config(CONFIG)
                log.info("Leistungsgrenze jetzt %d W", CONFIG["max_power_w"])
                try:
                    CIV.enforce_power()
                except CivError:
                    pass
            self._send(200, status())
        elif self.path.startswith("/reload"):
            self._send(200, {"ok": True, "message": "Brücke startet neu"})
            reload_later()
        elif self.path.startswith("/restart"):
            try:
                CIV.set_ptt(False)
            except CivError:
                pass
            ok = CIV.connect()
            self._send(200 if ok else 503, status())
        else:
            self._send(404, {"error": "unbekannt"})


def main() -> None:
    log.info("OrbitHub IC-7300-Brücke %s", VERSION)
    CIV.connect()
    if CIV.error:
        log.warning(CIV.error)
    threading.Thread(target=serve_tcp, args=(CAT_PORT, cat_client, "CAT"), daemon=True).start()
    threading.Thread(target=serve_tcp, args=(RX_PORT, AUDIO.rx_client, "RX-Audio"), daemon=True).start()
    threading.Thread(target=serve_tcp, args=(TX_PORT, AUDIO.tx_client, "TX-Audio"), daemon=True).start()
    threading.Thread(target=AUDIO.rx_loop, daemon=True).start()
    threading.Thread(target=ptt_watchdog, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Http)
    log.info("Status auf http://0.0.0.0:%d/status", HTTP_PORT)
    try:
        srv.serve_forever()
    finally:
        try:
            CIV.set_ptt(False)
        except CivError:
            pass


if __name__ == "__main__":
    main()

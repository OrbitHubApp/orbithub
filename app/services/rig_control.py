"""app/services/rig_control.py

Client fuer kappanhangs eingebauten rigctld-kompatiblen TCP-Server, der den
ICOM IC-705 per WLAN fernsteuert, bzw. fuer die IC-7300-Bruecke auf dem Mac
(tools/ic7300/rig7300_bridge.py, gleiches Protokoll inkl. OrbitHub-
Erweiterungen). `rig_control` zeigt immer auf das aktive Geraet
(app/services/rigs.py).

Protokoll: einfaches Hamlib-rigctld-Zeilenprotokoll (siehe `rigctld(8)`).
Verbindung: TCP zu kappanhang, das auf dem Host laeuft (nicht im
Docker-Container) auf Port 4532. Von innerhalb des orbithub-Containers ueber
`host.docker.internal` erreichbar (siehe docker-compose.yml `extra_hosts`).
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from typing import Tuple

logger = logging.getLogger(__name__)

RIGCTLD_HOST = os.environ.get("RIGCTLD_HOST", "host.docker.internal")
RIGCTLD_PORT = int(os.environ.get("RIGCTLD_PORT", "4532"))
RIGCTLD_TIMEOUT = float(os.environ.get("RIGCTLD_TIMEOUT", "3"))


class RigControlError(RuntimeError):
    """Fehler bei der Kommunikation mit rigctld / dem Funkgeraet."""


class RigControl:
    """Duenner Client fuer rigctld (kappanhang), Thread-sicher durch einen Lock.

    Oeffnet fuer jeden Befehl eine kurze TCP-Verbindung. Das ist bei rigctld
    ausdruecklich erlaubt und robuster als eine langlebige Verbindung ueber
    den Docker-Netzwerk-Hop hinweg.
    """

    def __init__(
        self,
        host: str = RIGCTLD_HOST,
        port: int = RIGCTLD_PORT,
        timeout: float = RIGCTLD_TIMEOUT,
        name: str = "IC-705",
        ranges_hz: list | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._lock = threading.Lock()
        self.name = name
        self.ranges_hz = ranges_hz or []

    def _command(self, cmd: str) -> str:
        with self._lock:
            try:
                with socket.create_connection(
                    (self._host, self._port), timeout=self._timeout
                ) as sock:
                    sock.sendall((cmd + "\n").encode("ascii"))
                    data = sock.recv(256)
            except OSError as exc:
                raise RigControlError(
                    f"Verbindung zu rigctld ({self._host}:{self._port}) "
                    f"fehlgeschlagen: {exc}"
        ) from exc

        reply = data.decode("ascii", errors="replace").strip()
        if reply.startswith("RPRT") and reply != "RPRT 0":
            raise RigControlError(f"rigctld meldet Fehler fuer '{cmd}': {reply}")
        return reply

    def get_frequency(self) -> int:
        """Aktuelle VFO-Frequenz in Hz."""
        reply = self._command("f")
        try:
            return int(reply)
        except ValueError as exc:
            raise RigControlError(f"Unerwartete Antwort auf 'f': {reply!r}") from exc

    def set_frequency(self, hz: int) -> None:
        """Setzt die VFO-Frequenz in Hz."""
        if self.ranges_hz and not any(a <= hz <= b for a, b in self.ranges_hz):
            def de(v: float) -> str:
                return f"{v:g}".replace(".", ",")
            area = " und ".join(f"{de(a / 1e6)}–{de(b / 1e6)} MHz" for a, b in self.ranges_hz)
            raise RigControlError(
                f"{self.name} kann {de(round(hz / 1e6, 4))} MHz nicht einstellen (Empfangsbereich {area})."
            )
        self._command(f"F {int(hz)}")

    def get_mode(self) -> Tuple[str, int]:
        """Aktueller Modus und Passband-Breite in Hz, z. B. ('FM', 15000)."""
        reply = self._command("m")
        parts = reply.splitlines()
        if len(parts) < 2:
            raise RigControlError(f"Unerwartete Antwort auf 'm': {reply!r}")
        mode = parts[0].strip()
        try:
            passband = int(parts[1].strip())
        except ValueError:
            passband = 0
        return mode, passband

    def set_mode(self, mode: str, passband: int = 3000) -> None:
        """Setzt Modus (z. B. 'FM', 'USB', 'LSB') und Passband-Breite.

        kappanhang waehlt das IC-705-Filter anhand der Breite: <=1800 Hz ->
        FIL3 (schmal), <=2400 Hz -> FIL2, sonst FIL1 (breit). Ein Passband
        von 0 (Hamlib-"Standard") landet bei kappanhang daher auf FIL3 -
        deshalb ist der Default hier 3000 (= FIL1).
        """
        self._command(f"M {mode} {passband}")

    def get_meter(self) -> dict:
        """S-Meter und Rauschsperre (braucht die OrbitHub-Erweiterung von
        kappanhang: l SQL / l RAWSTR / l SQLSTAT)."""
        def level(name: str) -> str:
            return self._command(f"l {name}").splitlines()[0].strip()

        try:
            sql = float(level("SQL"))
            s_raw = int(float(level("RAWSTR")))
            sql_open = level("SQLSTAT") == "1"
        except ValueError as exc:
            raise RigControlError(f"Unerwartete Antwort beim Lesen der Pegel: {exc}") from exc
        return {"sql_raw": round(sql * 255), "s_raw": s_raw, "sql_open": sql_open}

    def set_squelch_raw(self, raw: int) -> None:
        """Rauschsperre in voller IC-705-Aufloesung setzen (0 = offen ... 255)."""
        raw = max(0, min(255, int(raw)))
        self._command(f"L SQL {raw / 255:.6f}")

    # ---- Relaisbetrieb (braucht die OrbitHub-Erweiterung von kappanhang:
    # R/r Ablage, O/o Offset, C/c CTCSS-Ton, U/u TONE bzw. TSQL) ----
    def set_repeater(
        self,
        shift: str,
        offset_hz: int | None = None,
        tone_mode: str = "off",
        tone_tenths: int | None = None,
    ) -> None:
        """Ablage ('+', '-' oder '0' = simplex), Offset in Hz, Tonbetrieb
        ('off', 'tone' = Ton beim Senden, 'tsql' = Tonsquelch) und CTCSS-Ton
        in 0,1 Hz setzen. Reihenfolge: Offset und Ton vor dem Einschalten."""
        if shift not in ("+", "-", "0"):
            raise RigControlError(f"Unbekannte Ablage {shift!r}")
        try:
            if offset_hz is not None and shift != "0":
                self._command(f"O {int(offset_hz)}")
            if tone_tenths is not None and tone_mode != "off":
                self._command(f"C {int(tone_tenths)}")
            self._command(f"R {shift}")
            self._command(f"U TONE {1 if tone_mode == 'tone' else 0}")
            self._command(f"U TSQL {1 if tone_mode == 'tsql' else 0}")
        except RigControlError as exc:
            if "RPRT -11" in str(exc):
                raise RigControlError(
                    f"{self.name}: Relais-Befehle werden nicht unterstuetzt – beim IC-705 "
                    "kappanhang mit tools/rig/kappanhang-fixes.patch neu bauen."
                ) from exc
            raise

    def _read_first(self, cmd: str, tries: int = 3) -> str | None:
        """Erste Antwortzeile; kappanhang verliert unter Last gelegentlich eine CI-V-Antwort."""
        for _ in range(tries):
            try:
                line = self._command(cmd).splitlines()[0].strip()
            except (RigControlError, IndexError):
                line = ""
            if line and not line.startswith("RPRT"):
                return line
        return None

    def get_repeater(self) -> dict:
        """Aktuelle Ablage, Offset (Hz), Tonbetrieb und CTCSS-Ton (Hz)."""
        raw = {c: self._read_first(c) for c in ("r", "o", "c", "u TONE", "u TSQL")}
        if all(v is None for v in raw.values()):
            raise RigControlError(f"Relais-Werte nicht lesbar (keine Antwort vom {self.name}).")
        shift = raw["r"] if raw["r"] in ("+", "-") else "0"
        try:
            offset_hz = int(float(raw["o"])) if raw["o"] is not None else 600000
            tone_tenths = int(float(raw["c"])) if raw["c"] is not None else 0
        except ValueError as exc:
            raise RigControlError(f"Unerwartete Antwort beim Lesen der Relais-Werte: {exc}") from exc
        tone_on = raw["u TONE"] == "1"
        tsql_on = raw["u TSQL"] == "1"
        return {
            "shift": shift,
            "offset_hz": offset_hz,
            "tone_mode": "tsql" if tsql_on else ("tone" if tone_on else "off"),
            "tone_hz": tone_tenths / 10 if tone_tenths else None,
        }

    # ---- Tuner und Leistung (IC-7300-Bruecke: U/u TUNER, G TUNE, l TUNESTAT, RFPOWER) ----
    def tuner_state(self) -> int:
        """0 = Tuner aus, 1 = ein, 2 = stimmt gerade ab."""
        return int(float(self._read_first("l TUNESTAT") or 0))

    def set_tuner(self, on: bool) -> None:
        self._command(f"U TUNER {1 if on else 0}")

    def tune(self) -> None:
        self._command("G TUNE")

    def get_power(self) -> float:
        """Eingestellte Sendeleistung 0..1 (IC-7300: 1 = 100 W)."""
        return float(self._read_first("l RFPOWER") or 0)

    def set_power(self, fraction: float) -> None:
        self._command(f"L RFPOWER {max(0.0, min(1.0, fraction)):.4f}")

    def get_level(self, name: str) -> float:
        """Hamlib-Pegel 0..1 (IC-7300-Bruecke: AF = Lautstaerke, USBAF = Pegel zum Mac)."""
        value = self._read_first(f"l {name}")
        if value is None:
            raise RigControlError(f"Pegel {name} nicht lesbar.")
        return float(value)

    def set_level(self, name: str, fraction: float) -> None:
        self._command(f"L {name} {max(0.0, min(1.0, fraction)):.4f}")

    def get_tx_meters(self) -> dict:
        """Letzte Sende-Messwerte (Rohwerte wie beim IC-705: Po 213 = 100 %, ALC 120, SWR)."""
        parts = (self._read_first("l METERS") or "").split()
        if len(parts) < 4:
            raise RigControlError("Messwerte nicht lesbar.")
        return {"ptt": parts[0] == "1", "po": int(parts[1]), "alc": int(parts[2]),
                "swr_raw": int(parts[3]), "age_s": float(parts[4]) if len(parts) > 4 else None}

    def is_reachable(self) -> bool:
        """Prueft ohne Exception, ob rigctld gerade erreichbar ist."""
        try:
            self.get_frequency()
            return True
        except RigControlError:
            return False

    def wait_until_reachable(self, attempts: int = 4, delay_seconds: float = 1.5) -> bool:
        """Versucht mehrfach, rigctld/den IC-705 zu erreichen.

        Gedacht, um dem Funkgeraet ein paar Sekunden Zeit zu geben, aus einem
        Display-Standby aufzuwachen bzw. kappanhang eine kurze Reconnect-Phase
        abzuschliessen, bevor der Aufrufer einen Fehler anzeigt. Kann den echten
        Funkgeraete-Netzwerk-Standby (Geraet komplett ausgeschaltet) nicht
        ueberwinden - dafuer gibt es weder in rigctld noch in kappanhang einen
        Fernstart-Befehl.
        """
        for attempt in range(attempts):
            if self.is_reachable():
                return True
            if attempt < attempts - 1:
                time.sleep(delay_seconds)
        return False


# Betriebsarten, die kappanhangs rigctld fuer den IC-705 kennt (civcontrol.go),
# jeweils auch mit "PKT"-Praefix (Datenmodus) zulaessig.
RIG_MODES = ("LSB", "USB", "AM", "CW", "RTTY", "FM", "WFM", "CW-R", "RTTY-R", "DV")

# Umsetzung von SatNOGS-/Benutzer-Modusbezeichnungen auf IC-705-Betriebsarten.
# Schluessel = erstes Wort der SatNOGS-Bezeichnung (z. B. "AFSK S-Net" -> "AFSK").
_MODE_ALIASES = {
    # FM-Demodulator: Sprache und alle FSK-artigen Datensignale
    "FMN": "FM", "NFM": "FM", "AFSK": "FM", "AFSK1K2": "FM", "FFSK": "FM",
    "FSK": "FM", "GFSK": "FM", "GMSK": "FM", "MSK": "FM", "MFSK": "FM",
    "DUV": "FM", "SSTV": "FM", "APT": "FM", "APRS": "FM", "PACKET": "FM",
    # SSB-Empfang fuer PSK-Varianten, Weak-Signal-Modi u. a.
    "BPSK": "USB", "PSK": "USB", "PSK31": "USB", "QPSK": "USB", "QPSK31": "USB",
    "DQPSK": "USB", "OQPSK": "USB", "WSJT": "USB", "FT8": "USB", "FT4": "USB",
    "OFDM": "USB", "SSB": "USB",
    # sonstige Schreibweisen
    "CWR": "CW-R", "RTTYR": "RTTY-R", "DSTAR": "DV", "D-STAR": "DV",
}


def rig_mode_for(requested: str) -> tuple[str, str | None]:
    """Setzt eine Modusbezeichnung auf eine IC-705-Betriebsart um.

    Gibt (rig_mode, hinweis) zurueck. `hinweis` ist None, wenn der Modus
    unveraendert uebernommen werden konnte, sonst ein kurzer deutscher Text
    fuer die Anzeige (z. B. "AFSK → FM").
    """
    raw = (requested or "").strip().upper()
    if not raw:
        return "FM", "Kein Modus angegeben → FM"

    prefix = ""
    base = raw
    if base.startswith("PKT") and base[3:] in RIG_MODES:
        prefix, base = "PKT", base[3:]
    if base in ("WFM", "DV"):
        # IC-7300 kennt weder WFM noch D-STAR
        try:
            from app.services import rigs
            profile = rigs.active_profile()
            if not profile["vhf_uhf"]:
                return "FM", f"{requested.strip()} → FM ({profile['name']})"
        except Exception:  # noqa: BLE001
            pass
    if base in RIG_MODES:
        return prefix + base, None

    first_word = base.replace("_", " ").split()[0]
    mapped = _MODE_ALIASES.get(first_word) or (first_word if first_word in RIG_MODES else None)
    if mapped:
        return mapped, f"{requested.strip()} → {mapped}"
    return "FM", f"{requested.strip()} ist am Funkgerät unbekannt → FM"


class ActiveRigControl:
    """Leitet alle Aufrufe an den Client des gerade aktiven Geraets weiter
    (siehe app/services/rigs.py). So arbeiten Doppler, Live-Beobachtung,
    Handbetrieb und Scan ohne eigene Anpassung mit IC-705 oder IC-7300."""

    def __init__(self) -> None:
        self._clients: dict[tuple, RigControl] = {}
        self._guard = threading.Lock()

    def client_for(self, profile: dict) -> RigControl:
        key = (profile["id"], profile["host"], profile["port"])
        with self._guard:
            client = self._clients.get(key)
            if client is None:
                client = RigControl(profile["host"], profile["port"], name=profile["name"],
                                    ranges_hz=profile["ranges_hz"])
                self._clients[key] = client
            return client

    def current(self) -> RigControl:
        from app.services import rigs  # spaet importieren (Konfiguration aus data/)
        profile = rigs.active_profile()
        if not profile.get("configured"):
            raise RigControlError(
                f"{profile['name']} ist noch nicht eingerichtet – auf der Seite „Funkgeräte“ die Adresse des Macs eintragen."
            )
        return self.client_for(profile)

    @property
    def name(self) -> str:
        from app.services import rigs
        return rigs.active_profile()["name"]

    def is_reachable(self) -> bool:
        try:
            return self.current().is_reachable()
        except RigControlError:
            return False

    def wait_until_reachable(self, attempts: int = 4, delay_seconds: float = 1.5) -> bool:
        try:
            return self.current().wait_until_reachable(attempts, delay_seconds)
        except RigControlError:
            return False

    def __getattr__(self, attr: str):
        return getattr(self.current(), attr)


# Modulweite Standardinstanz fuer einfache Verwendung in main.py & Co.
rig_control = ActiveRigControl()

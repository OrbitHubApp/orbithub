"""app/services/rig_tracking.py

Hintergrund-Tracking-Loop fuer die Doppler-korrigierte IC-705-Fernsteuerung
waehrend eines aktiven Satelliten-Ueberflugs.

Es gibt genau eine aktive Tracking-Sitzung gleichzeitig (ein Funkgeraet kann
ohnehin nur einen Satelliten gleichzeitig verfolgen) - ein neuer Start
beendet automatisch eine evtl. laufende Sitzung. Der Loop laeuft als
asyncio-Task im bestehenden FastAPI-Event-Loop; alle blockierenden
rigctld-Aufrufe (RigControl aus rig_control.py ist synchron) werden ueber
asyncio.to_thread() ausgelagert, damit der einzige uvicorn-Worker dabei
nicht blockiert wird.

Getunt wird ausschliesslich die aktuelle VFO-Empfangsfrequenz (RX). Die
korrigierte Sendefrequenz (TX) wird berechnet und im Status angezeigt,
aber nicht automatisch gesetzt - dafuer waere Split-/Duplex-Steuerung
(VFO A/B einzeln ansprechen) noetig, die der aktuelle rigctld-Client nicht
unterstuetzt. Bei einem klassischen FM-Transponder mit identischer
Uplink-/Downlink-Frequenz (z. B. der ISS-APRS-Digipeater) ist das ohnehin
irrelevant.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.services.doppler import corrected_transponder_frequencies, range_rate_km_s
from app.services.rig_control import RIG_MODES, RigControlError, rig_control, rig_mode_for

RIG_MODES_SET = set(RIG_MODES) | {"PKT" + m for m in RIG_MODES}

logger = logging.getLogger(__name__)

UPDATE_INTERVAL_SECONDS = 1.0
# VFO-Mitlauf: dreht man waehrend der Verfolgung am IC-705, wird die
# Abweichung zur zuletzt gesetzten Frequenz als Versatz im Passband
# uebernommen (z. B. QSO-Frequenz auf einem linearen Transponder) und
# laeuft ab dann mit dem Doppler mit, statt ueberschrieben zu werden.
VFO_FOLLOW_MIN_HZ = 5
VFO_FOLLOW_MAX_HZ = 300_000
# kappanhang beantwortet rigctld-Befehle auch dann, wenn die Verbindung zum
# IC-705 weg ist (Geraet aus/WLAN getrennt) - "F" scheint zu klappen, "f"
# liefert die letzte bekannte Frequenz. Deshalb wird nach jedem Setzen
# zurueckgelesen: weicht die Frequenz mehrfach hintereinander ab, uebernimmt
# das Funkgeraet die Werte offensichtlich nicht.
READBACK_TOLERANCE_HZ = 500
READBACK_MISMATCH_LIMIT = 3


@dataclass
class TrackingStatus:
    """Momentaufnahme des Tracking-Zustands, ueber die Status-API abrufbar."""

    active: bool = False
    norad_id: str = ""
    satellite_name: str = ""
    transponder_description: str = ""
    transponder_mode: str = ""
    # Tatsaechlich am IC-705 eingestellte Betriebsart (nach Umsetzung, z. B. AFSK -> FM)
    rig_mode: str = ""
    # Dauerhafter Hinweis zur Modus-Umsetzung bzw. zu einem abgelehnten Modus.
    # Bewusst getrennt von `error`, das der Loop bei jedem erfolgreichen
    # Update wieder leert.
    mode_note: str | None = None
    manual: bool = False
    # Am VFO gedrehter Versatz (Hz, bezogen auf die Nominal-Downlinkfrequenz)
    vfo_offset_hz: float = 0.0
    range_rate_km_s: float | None = None
    rx_frequency_hz: float | None = None
    tx_frequency_hz: float | None = None
    last_update_utc: str | None = None
    error: str | None = None


class TrackingSession:
    """Haelt genau eine laufende Doppler-Tracking-Sitzung."""

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._status = TrackingStatus()
        # Gewuenschte Betriebsart (aenderbar waehrend des Trackings)
        self._wanted_mode: str | None = None
        # VFO-Versatz im Passband (Hz, nominal) + Anforderung zum Zuruecksetzen
        self._offset_hz = 0.0
        self._offset_request: float | None = None
        # Fuer die Himmelsposition (Polarplot) des verfolgten Satelliten
        self._satellite: Any = None
        self._observer: Any = None
        self._timescale: Any = None

    @property
    def sky_context(self) -> tuple[Any, Any, Any] | None:
        if not self._status.active or self._satellite is None:
            return None
        return self._satellite, self._observer, self._timescale

    def change_mode(self, mode: str) -> str:
        """Stellt waehrend des Trackings auf eine andere Betriebsart um
        (ohne Neustart, Doppler laeuft weiter). Gibt den IC-705-Modus zurueck."""
        rig_mode, note = rig_mode_for(mode)
        self._wanted_mode = rig_mode
        self._status.mode_note = note
        return rig_mode

    def set_offset(self, offset_hz: float = 0.0) -> None:
        """Setzt den VFO-Versatz (0 = zurueck auf die Satellitenfrequenz).
        Wird im naechsten Durchlauf (<= 1 s) uebernommen."""
        self._offset_request = float(offset_hz)
        self._offset_hz = float(offset_hz)
        self._status.vfo_offset_hz = float(offset_hz)

    @property
    def status(self) -> TrackingStatus:
        return self._status

    def start(
        self,
        *,
        norad_id: str,
        satellite: Any,
        observer: Any,
        timescale: Any,
        transponder: dict[str, Any],
    ) -> None:
        """Startet eine neue Tracking-Sitzung; eine laufende wird zuvor gestoppt."""
        self.stop()
        self._satellite, self._observer, self._timescale = satellite, observer, timescale
        self._offset_hz = 0.0
        self._offset_request = None
        self._wanted_mode = None
        self._status = TrackingStatus(
            active=True,
            norad_id=norad_id,
            satellite_name=getattr(satellite, "name", "") or norad_id,
            transponder_description=str(transponder.get("description") or ""),
            transponder_mode=str(transponder.get("mode") or ""),
            manual=bool(transponder.get("manual")),
        )
        self._task = asyncio.create_task(
            self._loop(satellite, observer, timescale, transponder)
        )

    def stop(self) -> None:
        """Stoppt eine laufende Tracking-Sitzung (falls vorhanden)."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self._status = TrackingStatus(active=False)
        self._satellite = None
        self._wanted_mode = None

    async def _loop(
        self,
        satellite: Any,
        observer: Any,
        timescale: Any,
        transponder: dict[str, Any],
    ) -> None:
        try:
            reachable = await asyncio.to_thread(
                rig_control.wait_until_reachable, 4, 1.5
            )
            if not reachable:
                self._status.error = (
                    "IC-705 antwortet nicht \u2013 bitte pruefen, ob es "
                    "eingeschaltet und im WLAN verbunden ist. Die Doppler-"
                    "Verfolgung versucht automatisch weiter, sobald es "
                    "wieder erreichbar ist."
                )

            # Relais-Einstellungen aus dem Handbetrieb (Ablage/Ton) duerfen
            # beim Satellitenbetrieb nicht stehen bleiben -> simplex, kein Ton
            try:
                await asyncio.to_thread(rig_control.set_repeater, "0")
            except RigControlError as exc:
                logger.info("Doppler-Tracking: Ablage nicht zurueckgesetzt: %r", exc)

            rig_mode, note = rig_mode_for(str(transponder.get("mode") or ""))
            self._status.mode_note = note
            self._wanted_mode = rig_mode
            mode_pending = True
            # Erst wenn das Geraet den Modus einmal bestaetigt hat, gelten
            # spaetere Abweichungen als Absicht (am IC-705 umgestellt).
            mode_confirmed = False
            mismatches = 0
            previous_rx_hz: int | None = None
            # Zuletzt gesetzte Frequenz und ob das Geraet sie bestaetigt hat -
            # nur dann gilt eine Abweichung als "am VFO gedreht" (kappanhang
            # liefert bei getrennter Verbindung sonst alte Werte).
            last_set_hz: int | None = None
            in_sync = False
            # kappanhang liefert nach "F" bis zur naechsten Abfrage noch den
            # vorherigen Wert -> eigene Werte der letzten Durchlaeufe sind kein Drehen
            recent_set_hz: list[int] = []

            while True:
                try:
                    if self._wanted_mode and self._wanted_mode != rig_mode:
                        rig_mode = self._wanted_mode  # in OrbitHub umgestellt
                        mode_pending = True
                        mode_confirmed = False
                    if mode_pending:
                        try:
                            await asyncio.to_thread(rig_control.set_mode, rig_mode)
                            self._status.rig_mode = rig_mode
                        except RigControlError as exc:
                            if "fehlgeschlagen" in str(exc):
                                raise  # nicht erreichbar -> naechster Durchlauf versucht es erneut
                            logger.warning(
                                "Doppler-Tracking: Mode '%s' abgelehnt: %r", rig_mode, exc
                            )
                            self._status.rig_mode = ""
                            self._status.mode_note = (
                                f"Modus {rig_mode} wurde vom IC-705 abgelehnt – "
                                "bitte am Funkgerät von Hand einstellen."
                            )
                        mode_pending = False

                    t = timescale.now()
                    rate = await asyncio.to_thread(
                        range_rate_km_s, satellite, observer, t
                    )
                    if self._offset_request is not None:
                        # "Sat-Frequenz"-Knopf o. Ae.: Versatz uebernehmen, nicht erkennen
                        self._offset_request = None
                    elif last_set_hz is not None and in_sync:
                        current_hz = await asyncio.to_thread(rig_control.get_frequency)
                        delta = current_hz - last_set_hz
                        not_own = all(abs(current_hz - v) > VFO_FOLLOW_MIN_HZ for v in recent_set_hz)
                        if not_own and abs(delta) <= VFO_FOLLOW_MAX_HZ:
                            beta = rate / 299792.458
                            self._offset_hz += delta / (1.0 - beta)
                            logger.warning("Doppler-Tracking: VFO gedreht %+d Hz, Versatz jetzt %+.0f Hz",
                                        delta, self._offset_hz)
                    self._status.vfo_offset_hz = self._offset_hz
                    freqs = corrected_transponder_frequencies(
                        transponder, rate, downlink_offset_hz=self._offset_hz
                    )
                    rx_hz = round(freqs["rx_frequency_hz"])

                    await asyncio.to_thread(rig_control.set_frequency, rx_hz)
                    actual_hz = await asyncio.to_thread(rig_control.get_frequency)
                    # Modus ebenfalls zuruecklesen: war das Geraet beim ersten
                    # Setzen nicht verbunden, hat kappanhang "M" scheinbar
                    # angenommen - dann im naechsten Durchlauf erneut setzen.
                    # Wurde am IC-705 selbst umgestellt (nach Bestaetigung),
                    # wird das uebernommen statt zurueckgestellt.
                    if self._status.rig_mode:
                        actual_mode, _ = await asyncio.to_thread(rig_control.get_mode)
                        if actual_mode == self._status.rig_mode:
                            mode_confirmed = True
                        elif actual_mode and mode_confirmed and actual_mode in RIG_MODES_SET:
                            rig_mode = actual_mode
                            self._wanted_mode = actual_mode
                            self._status.rig_mode = actual_mode
                            self._status.mode_note = f"Am IC-705 auf {actual_mode} umgestellt"
                        elif actual_mode:
                            mode_pending = True

                    self._status.range_rate_km_s = rate
                    self._status.rx_frequency_hz = freqs["rx_frequency_hz"]
                    self._status.tx_frequency_hz = freqs["tx_frequency_hz"]
                    self._status.last_update_utc = datetime.now(timezone.utc).isoformat()

                    targets = [rx_hz] + ([previous_rx_hz] if previous_rx_hz else [])
                    previous_rx_hz = rx_hz
                    last_set_hz = rx_hz
                    recent_set_hz = (recent_set_hz + [rx_hz])[-3:]
                    in_sync = min(abs(actual_hz - target) for target in targets) <= READBACK_TOLERANCE_HZ
                    if min(abs(actual_hz - target) for target in targets) > READBACK_TOLERANCE_HZ:
                        mismatches += 1
                    else:
                        mismatches = 0
                    if mismatches >= READBACK_MISMATCH_LIMIT:
                        self._status.error = (
                            f"Der IC-705 übernimmt die Frequenz nicht (zeigt "
                            f"{actual_hz / 1e6:.6f} MHz) – ist er eingeschaltet und "
                            "im WLAN? Verfolgung versucht automatisch weiter."
                        )
                    else:
                        self._status.error = None
                except RigControlError as exc:
                    in_sync = False
                    logger.warning("Doppler-Tracking: rigctld-Fehler: %r", exc)
                    message = str(exc)
                    if "Connection refused" in message or "fehlgeschlagen" in message:
                        self._status.error = (
                            "IC-705 nicht erreichbar (aus, im Standby oder WLAN "
                            "getrennt?). Verfolgung versucht automatisch weiter."
                        )
                    else:
                        self._status.error = message
                except Exception as exc:  # noqa: BLE001 - der Loop soll nicht sterben
                    logger.exception("Doppler-Tracking: unerwarteter Fehler")
                    self._status.error = str(exc)

                await asyncio.sleep(UPDATE_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise


# Modulweite Standardinstanz - es gibt ohnehin nur eine Sitzung gleichzeitig.
tracking_session = TrackingSession()

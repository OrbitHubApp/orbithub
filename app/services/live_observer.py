"""app/services/live_observer.py

Live-Beobachtung: der IC-705 hoert automatisch die Satelliten mit, die auf
AMSAT Live als "gehoert" gemeldet sind - jeweils den, der gerade am hoechsten
steht.

Ablauf (alle CHECK_INTERVAL_SECONDS):
1. Kandidatenliste (von main.py geliefert, alle REFRESH_INTERVAL_SECONDS neu):
   AMSAT-Eintraege im gewaehlten Zeitraum, letzter Bericht nicht "nicht
   gehoert", mit zugeordnetem Transponder und Bahndaten.
2. Fuer jeden Kandidaten die aktuelle Elevation berechnen. Hoerbar ist er ab
   MIN_ELEVATION_DEG (10 Grad), mindestens aber ab dem Funk-Horizontprofil
   in seiner Richtung.
3. Der hoechste hoerbare Satellit wird per Doppler-Tracking eingestellt.
   Damit bei zwei fast gleich hohen Satelliten nicht staendig hin und her
   geschaltet wird, wechselt die Beobachtung erst, wenn der andere um
   SWITCH_MARGIN_DEG hoeher steht oder der aktuelle unter die Schwelle faellt.
4. Ist keiner hoerbar, wird das Tracking angehalten (der IC-705 bleibt auf
   der letzten Frequenz) und der naechste hoerbare Ueberflug angezeigt.

Hat ein Satellit mehrere gehoerte Betriebsarten (ISS: Crew, FM-Repeater,
SSTV, Digi), startet die Beobachtung mit der zuletzt gemeldeten. Ueber
select_variant() laesst sich jederzeit umschalten; die Wahl gilt fuer diesen
Satelliten, solange die Beobachtung laeuft. select_transponder() stellt
einen beliebigen SatNOGS-Transponder ein (auch nicht gemeldete).

Stehen mehrere Satelliten gleichzeitig ueber der Schwelle, laesst sich einer
per pin() von Hand festhalten - bis er nicht mehr hoerbar ist, danach waehlt
die Beobachtung wieder selbst.

Der Zustand (an/aus, Zeitraum) wird in data/live-observer.json gespeichert,
damit die Beobachtung einen Neustart des Containers uebersteht.
"""
from __future__ import annotations

import asyncio
import json
import threading
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.services.rig_control import rig_control
from app.services.rig_tracking import tracking_session

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 10.0
REFRESH_INTERVAL_SECONDS = 600.0
MIN_ELEVATION_DEG = 10.0
SWITCH_MARGIN_DEG = 5.0

# Liefert {"candidates": [...], "observer": ..., "observer_settings": ..., "timescale": ...}
CandidateProvider = Callable[[int], Awaitable[dict[str, Any]]]


@dataclass
class LiveObserverStatus:
    active: bool = False
    hours: int = 24
    min_elevation_deg: float = MIN_ELEVATION_DEG
    started_at: str | None = None
    candidates_count: int = 0
    candidates_refreshed_at: str | None = None
    current: dict[str, Any] | None = None
    visible: list[dict[str, Any]] = field(default_factory=list)
    next_up: dict[str, Any] | None = None
    switches: int = 0
    # Von Hand festgehaltener Satellit (Schluessel), None = automatisch
    pinned_key: str | None = None
    # Rauschsperre geschlossen, weil gerade kein Satellit hoerbar ist
    muted: bool = False
    error: str | None = None


class LiveObserver:
    def __init__(self, state_file: Path) -> None:
        self._state_file = state_file
        self._task: asyncio.Task[None] | None = None
        self._status = LiveObserverStatus()
        self._provider: CandidateProvider | None = None
        self._variant_choice: dict[str, str] = {}
        # Frei gewaehlter Transponder je Satellit (nicht aus AMSAT gemeldet)
        self._custom_variant: dict[str, dict[str, Any]] = {}
        self._pinned_key: str | None = None
        self._candidates: list[dict[str, Any]] = []
        self._wake: asyncio.Event | None = None
        # Zuletzt verfolgt: NORAD-Nummer -> Unixzeit (fuer "Zuletzt gehoert" am Globus)
        self._heard_file = state_file.with_name("live-heard.json")
        self.heard: dict[str, float] = self._load_heard()
        # Rauschsperre vor dem Stummschalten (ueberlebt einen Neustart)
        self._mute_file = state_file.with_name("live-mute.json")
        self._sql_before, self._sql_open = self._load_mute()
        self._muted: bool | None = None

    @property
    def status(self) -> LiveObserverStatus:
        return self._status

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---------------------------------------------------------------- Zustand
    def _save_state(self) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(
                json.dumps({"active": self._status.active, "hours": self._status.hours}),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("Live-Beobachtung: Zustand nicht gespeichert: %r", exc)

    # -------------------------------------------------------------- Rauschsperre
    def _load_mute(self) -> tuple[int | None, int]:
        try:
            saved = json.loads(self._mute_file.read_text(encoding="utf-8"))
            return int(saved["squelch"]), int(saved.get("open", 0))
        except (OSError, ValueError, KeyError, TypeError):
            return None, 0

    def _keep_mute(self) -> None:
        try:
            if self._sql_before is None:
                self._mute_file.unlink(missing_ok=True)
            else:
                self._mute_file.write_text(json.dumps({"squelch": self._sql_before, "open": self._sql_open}), encoding="utf-8")
        except OSError as exc:
            logger.warning("Live-Beobachtung: Rauschsperre nicht gemerkt: %r", exc)

    @staticmethod
    def _rig() -> Any:
        client = rig_control.current
        return client() if callable(client) else client

    def _set_mute(self, rig: Any, on: bool) -> None:
        """Satellit hoerbar -> Rauschsperre auf, sonst zu. Gestellt wird nur
        beim Wechsel; dreht der Nutzer im Durchgang selbst, gilt sein Wert auch
        fuer die naechsten Satelliten."""
        if self._muted is on:
            return
        try:
            level = int(rig.get_meter()["sql_raw"])
            if self._sql_before is None:
                self._sql_before = level
            elif on and self._muted is False and level < 250:
                self._sql_open = level
            self._keep_mute()
            rig.set_squelch_raw(255 if on else self._sql_open)
            self._muted = on
        except Exception as exc:  # noqa: BLE001 - Geraet aus oder nicht erreichbar
            logger.info("Live-Beobachtung: Rauschsperre nicht gesetzt: %r", exc)

    def _restore_squelch(self, rig: Any) -> None:
        """Automatik beendet: Einstellung von vorher zurueck."""
        before, self._sql_before, self._sql_open, self._muted = self._sql_before, None, 0, None
        try:
            if before is not None:
                rig.set_squelch_raw(before)
        except Exception as exc:  # noqa: BLE001
            logger.info("Live-Beobachtung: Rauschsperre nicht zurueckgestellt: %r", exc)
        self._keep_mute()

    def _load_heard(self) -> dict[str, float]:
        try:
            data = json.loads(self._heard_file.read_text(encoding="utf-8"))
            return {str(k): float(v) for k, v in data.items()}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}

    def _remember(self, norad_id: str) -> None:
        now = time.time()
        fresh = now - self.heard.get(norad_id, 0) > 30
        self.heard = {k: v for k, v in self.heard.items() if now - v < 172800} | {norad_id: now}
        if fresh:
            try:
                self._heard_file.write_text(json.dumps(self.heard), encoding="utf-8")
            except OSError as exc:
                logger.warning("Live-Beobachtung: Verlauf nicht gespeichert: %r", exc)

    def saved_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    # ------------------------------------------------------------ Start/Stop
    def start(self, hours: int, provider: CandidateProvider) -> None:
        self.stop(stop_tracking=False, persist=False, unmute=False)
        self._provider = provider
        self._variant_choice = {}
        self._custom_variant = {}
        self._pinned_key = None
        self._candidates = []
        self._wake = asyncio.Event()
        self._status = LiveObserverStatus(
            active=True,
            hours=hours,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        self._save_state()
        self._task = asyncio.create_task(self._loop())

    def stop(self, *, stop_tracking: bool = True, persist: bool = True, unmute: bool = True) -> None:
        if unmute and self._sql_before is not None:
            # Geraet jetzt festhalten: gleich danach kann umgeschaltet werden
            threading.Thread(target=self._restore_squelch, args=(self._rig(),), daemon=True).start()
        was_active = self.active
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        hours = self._status.hours
        self._status = LiveObserverStatus(active=False, hours=hours)
        if was_active and stop_tracking:
            tracking_session.stop()
        if persist:
            self._save_state()

    # ------------------------------------------------------------- Varianten
    def _variant(self, candidate: dict[str, Any]) -> dict[str, Any]:
        custom = self._custom_variant.get(candidate["norad_id"])
        if custom is not None:
            return custom
        wanted = self._variant_choice.get(candidate["norad_id"])
        for variant in candidate["variants"]:
            if variant["key"] == wanted:
                return variant
        return candidate["variants"][0]

    def select_variant(self, norad_id: str, key: str) -> bool:
        """Waehlt eine andere Betriebsart; wirkt sofort, wenn der Satellit gerade laeuft."""
        candidate = next((c for c in self._candidates if c["norad_id"] == norad_id), None)
        if candidate is None or not any(v["key"] == key for v in candidate["variants"]):
            return False
        self._variant_choice[norad_id] = key
        self._custom_variant.pop(norad_id, None)
        if self._wake is not None:
            self._wake.set()
        return True

    def select_transponder(self, norad_id: str, variant: dict[str, Any]) -> bool:
        """Beliebigen (nicht von AMSAT gemeldeten) Transponder fuer einen
        Satelliten einstellen; wirkt sofort, wenn der Satellit gerade laeuft."""
        if not any(c["norad_id"] == norad_id for c in self._candidates):
            return False
        self._custom_variant[norad_id] = variant
        if self._wake is not None:
            self._wake.set()
        return True

    def pin(self, key: str | None) -> bool:
        """Satelliten von Hand festhalten (key) bzw. zurueck auf automatisch (None).
        Festhalten geht nur fuer einen gerade hoerbaren Satelliten; faellt er
        unter die Schwelle, waehlt die Beobachtung wieder selbst."""
        if key:
            if not any(v.get("key") == key for v in self._status.visible):
                return False
            self._pinned_key = key
        else:
            self._pinned_key = None
        self._status.pinned_key = self._pinned_key
        if self._wake is not None:
            self._wake.set()
        return True

    def _variant_list(self, candidate: dict[str, Any], active_key: str) -> list[dict[str, Any]]:
        variants = list(candidate["variants"])
        custom = self._custom_variant.get(candidate["norad_id"])
        if custom is not None:
            variants.append(custom)
        return [
            {
                "key": v["key"],
                "mode": v["mode"],
                "rig_mode": v["rig_mode"],
                "downlink_hz": v["downlink_hz"],
                "description": v["description"],
                "active": v["key"] == active_key,
            }
            for v in variants
        ]

    # ------------------------------------------------------------------ Loop
    async def _loop(self) -> None:
        candidates: list[dict[str, Any]] = []
        context: dict[str, Any] = {}
        refreshed = 0.0
        current_key: str | None = None
        current_variant: str | None = None
        try:
            while True:
                try:
                    if not candidates or time.monotonic() - refreshed > REFRESH_INTERVAL_SECONDS:
                        assert self._provider is not None
                        context = await self._provider(self._status.hours)
                        candidates = context.get("candidates", [])
                        self._candidates = candidates
                        refreshed = time.monotonic()
                        self._status.candidates_count = len(candidates)
                        self._status.candidates_refreshed_at = datetime.now(timezone.utc).isoformat()

                    positions = await asyncio.to_thread(self._positions, candidates, context, self._variant)
                    audible = [p for p in positions if p["audible"]]
                    audible.sort(key=lambda p: p["el"], reverse=True)
                    self._status.visible = [
                        {k: p[k] for k in ("key", "name", "mode", "el", "az", "rig_mode", "downlink_hz", "set")}
                        for p in audible
                    ]

                    choice = audible[0] if audible else None
                    current = next((p for p in audible if p["key"] == current_key), None)
                    if choice and current and choice is not current:
                        if choice["el"] < current["el"] + SWITCH_MARGIN_DEG:
                            choice = current  # Hysterese: nicht wegen 1-2 Grad wechseln
                    if self._pinned_key is not None:
                        pinned = next((p for p in audible if p["key"] == self._pinned_key), None)
                        if pinned is not None:
                            choice = pinned  # von Hand gewaehlt hat Vorrang
                        else:
                            # nicht mehr hoerbar -> wieder automatisch
                            self._pinned_key = None
                    self._status.pinned_key = self._pinned_key

                    tracking = tracking_session.status
                    if choice is None:
                        if current_key is not None:
                            tracking_session.stop()
                            current_key = None
                            current_variant = None
                        self._status.current = None
                    else:
                        candidate = choice["candidate"]
                        variant = self._variant(candidate)
                        if (
                            choice["key"] != current_key
                            or variant["key"] != current_variant
                            or not tracking.active
                            or tracking.norad_id != candidate["norad_id"]
                        ):
                            tracking_session.start(
                                norad_id=candidate["norad_id"],
                                satellite=candidate["satellite"],
                                observer=context["observer"],
                                timescale=context["timescale"],
                                transponder=variant["transponder"],
                            )
                            current_variant = variant["key"]
                            if current_key is not None and choice["key"] != current_key:
                                self._status.switches += 1
                            current_key = choice["key"]
                            logger.info("Live-Beobachtung: %s (%.0f Grad)", choice["name"], choice["el"])
                        self._status.current = {
                            k: choice[k]
                            for k in ("key", "name", "mode", "el", "az", "rig_mode", "downlink_hz", "set")
                        }
                        self._status.current["norad_id"] = candidate["norad_id"]
                        self._remember(candidate["norad_id"])
                        self._status.current["variants"] = self._variant_list(candidate, variant["key"])

                    await asyncio.to_thread(self._set_mute, self._rig(), choice is None)
                    self._status.muted = bool(self._muted)
                    self._status.next_up = self._next_up(candidates, audible)
                    self._status.error = None
                except Exception as exc:  # noqa: BLE001 - der Loop soll weiterlaufen
                    logger.exception("Live-Beobachtung: Fehler")
                    self._status.error = str(exc)
                    if not candidates:
                        refreshed = 0.0
                # Warten - oder sofort weiter, wenn umgeschaltet wurde
                assert self._wake is not None
                try:
                    await asyncio.wait_for(self._wake.wait(), CHECK_INTERVAL_SECONDS)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
        except asyncio.CancelledError:
            raise

    @staticmethod
    def _positions(
        candidates: list[dict[str, Any]],
        context: dict[str, Any],
        variant_of: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> list[dict[str, Any]]:
        observer = context.get("observer")
        timescale = context.get("timescale")
        settings = context.get("observer_settings")
        if observer is None or timescale is None:
            return []
        t = timescale.now()
        now = datetime.now(timezone.utc)
        result = []
        for candidate in candidates:
            alt, az, _ = (candidate["satellite"] - observer).at(t).altaz()
            el = float(alt.degrees)
            azimuth = float(az.degrees)
            threshold = MIN_ELEVATION_DEG
            if settings is not None:
                threshold = max(threshold, settings.minimum_elevation_at(azimuth))
            current_pass = next(
                (p for p in candidate.get("passes", []) if p["rise"] <= now <= p["set"]),
                None,
            )
            variant = variant_of(candidate)
            result.append(
                {
                    "key": candidate["key"],
                    "name": candidate["name"],
                    "mode": variant["mode"],
                    "rig_mode": variant["rig_mode"],
                    "downlink_hz": variant["downlink_hz"],
                    "el": round(el, 1),
                    "az": round(azimuth, 0),
                    "audible": el >= threshold,
                    "set": current_pass["set"].isoformat() if current_pass else None,
                    "candidate": candidate,
                }
            )
        return result

    @staticmethod
    def _next_up(candidates: list[dict[str, Any]], audible: list[dict[str, Any]]) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        audible_keys = {p["key"] for p in audible}
        best = None
        for candidate in candidates:
            if candidate["key"] in audible_keys:
                continue
            for p in candidate.get("passes", []):
                if p["rise"] > now and p["max_el"] >= MIN_ELEVATION_DEG:
                    if best is None or p["rise"] < best[1]["rise"]:
                        best = (candidate, p)
                    break
        if best is None:
            return None
        candidate, p = best
        return {
            "name": candidate["name"],
            "mode": " / ".join(v["mode"] for v in candidate["variants"]),
            "rise": p["rise"].isoformat(),
            "set": p["set"].isoformat(),
            "max_el": round(p["max_el"], 0),
        }


live_observer = LiveObserver(Path("/app/data/live-observer.json"))

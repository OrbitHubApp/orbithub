"""Empfangslogbuch: selbst gehoerte Satelliten mit Betriebsart (data/logbuch.json)."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

from app.config import DATA_DIR

LOGBOOK_FILE = DATA_DIR / "logbuch.json"
HEARD_DAYS = 3
# Zweiter Klick im selben Ueberflug legt keinen zweiten Eintrag an. Kein LEO-Satellit
# kommt binnen 30 Minuten wieder, auch lange Ueberfluege (RS-44, AO-7) passen hinein.
SAME_PASS_MS = 30 * 60 * 1000


def norad_key(norad_id: object) -> str:
    text = str(norad_id or "").strip()
    return text.lstrip("0") or text


class Logbook:
    def __init__(self, path: Path = LOGBOOK_FILE) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        """Fehlt die Datei, ist das Logbuch leer. Eine unlesbare Datei ist dagegen ein
        Fehler: sonst wuerde der naechste Eintrag das ganze Logbuch ueberschreiben."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(data, list):
            raise ValueError("logbuch.json hat kein gueltiges Format")
        return data

    def _write(self, entries: list[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_name(self._path.name + ".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(entries, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(self._path)

    def entries(self) -> list[dict]:
        with self._lock:
            return sorted(self._read(), key=lambda e: e["at"], reverse=True)

    def add(self, entry: dict) -> tuple[dict, bool]:
        """Liefert (Eintrag, neu). Derselbe Satellit in derselben Betriebsart im
        selben Ueberflug ergibt den vorhandenen Eintrag."""
        with self._lock:
            entries = self._read()
            for old in entries:
                if (
                    old["norad_id"] == entry["norad_id"]
                    and old["kind"] == entry["kind"]
                    and old["downlink_hz"] == entry["downlink_hz"]
                    and abs(old["at"] - entry["at"]) < SAME_PASS_MS
                ):
                    return old, False
            entry = {"id": uuid.uuid4().hex[:12], **entry}
            self._write([*entries, entry])
            return entry, True

    def set_note(self, entry_id: str, note: str) -> dict | None:
        with self._lock:
            entries = self._read()
            for entry in entries:
                if entry["id"] == entry_id:
                    entry["note"] = note
                    self._write(entries)
                    return entry
            return None

    def remove(self, entry_id: str) -> bool:
        with self._lock:
            entries = self._read()
            rest = [e for e in entries if e["id"] != entry_id]
            if len(rest) == len(entries):
                return False
            self._write(rest)
            return True

    def recently_heard(self) -> dict[str, dict]:
        """NORAD-Nummer -> juengster Eintrag der letzten HEARD_DAYS Tage."""
        limit = time.time() * 1000 - HEARD_DAYS * 86400000
        found: dict[str, dict] = {}
        for entry in self.entries():
            if entry["at"] >= limit:
                found.setdefault(entry["norad_id"], {"at": entry["at"], "kind": entry["kind"]})
        return found


logbook = Logbook()

"""Empfangslogbuch der Seite Satelliten-Betrieb."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.logbook import HEARD_DAYS, logbook, norad_key

router = APIRouter()


class NewEntry(BaseModel):
    norad_id: str = Field(min_length=1, max_length=12)
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(default="", max_length=40)
    rig_mode: str = Field(default="", max_length=12)
    downlink_hz: int | None = Field(default=None, ge=0, le=100_000_000_000)
    el: float | None = Field(default=None, ge=-90, le=90)
    at: int | None = None  # Unixzeit in ms, ohne Angabe: jetzt


class Note(BaseModel):
    note: str = Field(default="", max_length=300)


def _broken(exc: Exception) -> HTTPException:
    return HTTPException(500, f"Logbuch nicht lesbar oder nicht beschreibbar: {exc}")


@router.get("/api/logbuch")
def read_logbook() -> dict:
    try:
        return {"entries": logbook.entries(), "heard_days": HEARD_DAYS}
    except (OSError, ValueError, KeyError) as exc:
        raise _broken(exc) from exc


@router.post("/api/logbuch")
def add_entry(new: NewEntry) -> dict:
    now = int(time.time() * 1000)
    at = new.at if new.at is not None else now
    if at > now + 60000 or at < now - 7 * 86400000:
        raise HTTPException(400, "Zeitpunkt liegt in der Zukunft oder mehr als 7 Tage zurück")
    try:
        entry, created = logbook.add(
            {
                "at": min(at, now),
                "norad_id": norad_key(new.norad_id),
                "name": new.name.strip(),
                "kind": new.kind.strip(),
                "rig_mode": new.rig_mode.strip(),
                "downlink_hz": new.downlink_hz,
                "el": None if new.el is None else round(new.el),
                "note": "",
            }
        )
    except (OSError, ValueError, KeyError) as exc:
        raise _broken(exc) from exc
    return {"entry": entry, "created": created}


@router.patch("/api/logbuch/{entry_id}")
def change_note(entry_id: str, change: Note) -> dict:
    try:
        entry = logbook.set_note(entry_id, change.note.strip())
    except (OSError, ValueError, KeyError) as exc:
        raise _broken(exc) from exc
    if entry is None:
        raise HTTPException(404, "Eintrag nicht gefunden")
    return {"entry": entry}


@router.delete("/api/logbuch/{entry_id}")
def delete_entry(entry_id: str) -> dict:
    try:
        removed = logbook.remove(entry_id)
    except (OSError, ValueError, KeyError) as exc:
        raise _broken(exc) from exc
    if not removed:
        raise HTTPException(404, "Eintrag nicht gefunden")
    return {"ok": True}

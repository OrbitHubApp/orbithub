"""Neue Satelliten: in den letzten Monaten gestartet und bereits benannt.

Die TLE-Quellen enthalten jedes katalogisierte Objekt. Interessant sind die
Neulinge, die TinyGS oder SatNOGS schon kennen (Name oder Sender). Die Liste
wird bei jeder Aenderung der Datenbestaende neu berechnet und nicht mehr
fortgeschrieben - sie stimmt damit auch nach Ausfaellen oder spaeten
Nachtraegen der Community.

Startdatum: von SatNOGS; fehlt es, das eines anderen Satelliten desselben
Starts (internationale Kennung, z. B. 26245); sonst nur "nach" dem letzten
davor liegenden Start mit bekanntem Datum.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

NEW_SATELLITE_MAX_AGE_DAYS = 90
_PLACEHOLDER = re.compile(r"^(object\b|unknown\b|tba\b)", re.IGNORECASE)


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _launch_key(record: Any) -> str:
    key = record.line1[9:14].strip()
    return key if len(key) == 5 and key.isdigit() else ""


def find_new_satellites(
    records_by_norad_id: dict,
    satnogs_aliases: dict,
    tinygs_aliases: dict,
    satnogs_launched: dict,
    follow_ids: dict,
    resolve: Callable[[str], Any],
    transponders_for: Callable[[str], list],
    now: datetime | None = None,
    max_age_days: int = NEW_SATELLITE_MAX_AGE_DAYS,
) -> list[dict]:
    """Neueste Starts zuerst."""
    now = now or datetime.now(timezone.utc)
    oldest = now - timedelta(days=max_age_days)

    # Startkennung -> Startdatum aus allen datierten Satelliten
    dates: dict[str, datetime] = {}
    for norad_id, value in satnogs_launched.items():
        record = records_by_norad_id.get(norad_id)
        launched = _date(value)
        key = _launch_key(record) if record is not None else ""
        # Kennung und Datum muessen zum selben Jahr gehoeren (Tippfehler in der DB)
        if key and launched and launched <= now and launched.strftime("%y") == key[:2]:
            dates[key] = min(launched, dates.get(key, launched))

    result: dict[str, dict] = {}
    for norad_id in {*satnogs_aliases, *tinygs_aliases}:
        record = resolve(norad_id)
        if record is None:
            continue
        # vorlaeufige SatNOGS-Nummer, deren echte Nummer ohnehin in der Liste steht
        if norad_id in follow_ids and record.norad_id != norad_id:
            continue
        key = _launch_key(record)
        launched, exact = dates.get(key) or _date(satnogs_launched.get(norad_id)), True
        if launched is None and key:
            before = [k for k in dates if k[:2] == key[:2] and k < key]
            launched, exact = (dates[max(before)] if before else None), False
        if launched is None or not oldest <= launched <= now:
            continue
        name = (tinygs_aliases.get(norad_id) or satnogs_aliases.get(norad_id) or "").strip()
        downlinks = {}
        for transponder in transponders_for(norad_id):
            hz = transponder.get("downlink_low")
            if hz and transponder.get("alive"):
                downlinks.setdefault(int(hz), transponder.get("mode") or "")
        if _PLACEHOLDER.match(name) and not downlinks:
            continue
        result[record.norad_id] = {
            "norad_id": record.norad_id,
            "name": name,
            "catalog_name": record.name,
            "source": "TinyGS" if norad_id in tinygs_aliases else "SatNOGS",
            "launched": launched,
            "launch_exact": exact,
            "launch_key": key,
            "downlinks": [{"hz": hz, "mode": mode} for hz, mode in sorted(downlinks.items())],
        }
    return sorted(
        result.values(),
        key=lambda e: (-e["launched"].timestamp(), e["launch_exact"], e["name"].lower()),
    )

"""app/services/relais_dl3el.py

FM-Relaisliste rund um den eigenen QTH-Locator aus der Datenbank von
Thomas, DL3EL (http://relais.dl3el.de/) - CSV-Export, sortiert nach Entfernung.

Abruf hoechstens einmal pro Tag bzw. wenn sich der Locator aendert; das
Ergebnis wird in data/relais-dl3el.json zwischengespeichert. Ist die Seite
nicht erreichbar, bleibt die letzte Liste stehen.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from app.config import DATA_DIR

logger = logging.getLogger(__name__)

SOURCE_NAME = "relais.dl3el.de (DL3EL, Thomas)"
SOURCE_URL = "http://relais.dl3el.de/"
CACHE_FILE = DATA_DIR / "relais-dl3el.json"
MAX_AGE_SECONDS = 24 * 3600
MAX_ENTRIES = 400
_TIMEOUT = 20

# Baender, die der IC-705 im FM-Relaisbetrieb sinnvoll nutzt
_BANDS = (
    ("10m", 28.0, 29.7),
    ("6m", 50.0, 54.0),
    ("2m", 145.0, 146.0),
    ("70cm", 430.0, 440.0),
)


def _band(mhz: float) -> str | None:
    for name, lo, hi in _BANDS:
        if lo <= mhz <= hi:
            return name
    return None


def _num(text: str) -> float | None:
    text = (text or "").strip().rstrip(".").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _default_shift(band: str, rx: float) -> tuple[str, int]:
    """Uebliche Ablage in DL, falls der Eintrag keine Eingabefrequenz hat."""
    if band == "2m" and 145.5875 <= rx <= 145.8:
        return "-", 600
    if band == "70cm" and 438.65 <= rx <= 439.475:
        return "-", 7600
    if band == "10m" and 29.52 <= rx <= 29.7:
        return "-", 100
    return "0", 0


def _fetch_csv(locator: str) -> str:
    params = {
        "lat_deg": "", "lat_min": "", "lat_NS": "Nord", "lon_deg": "", "lon_min": "", "lon_EW": "Ost",
        "city": "", "sel": "gridsq", "gs": locator, "ctrcall": "", "dxcc": "all",
        "maxgateways": str(MAX_ENTRIES), "printas": "csv",
        "type_el": "1", "type_fr": "1", "type_dl3el": "1", "kmmls": "km",
    }
    url = SOURCE_URL + "cgi-bin/relais.pl?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "OrbitHub (Amateurfunk-Software von DL7AG; Abruf max. 1x taeglich)",
        "Referer": SOURCE_URL,
    })
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        raw = resp.read()
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def parse_csv(text: str) -> list[dict]:
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    out: list[dict] = []
    seen: dict[tuple[str, float], dict] = {}
    for line in text.splitlines():
        cols = [c.strip() for c in line.split(";")]
        if len(cols) < 10 or cols[0].lower() == "call":
            continue
        call, qrg, inp, loc, info, _lat, _lon, ctcss, mode, dist = cols[:10]
        rx = _num(qrg)
        if rx is None:
            continue
        band = _band(rx)
        if not band:
            continue
        mode_l = mode.lower()
        info_l = info.lower()
        # nur analoges FM: DMR (Colorcode/Brandmeister), Tetra und D-Star/Digital-Gateways raus
        if ctcss.upper().startswith("CC") or "bm#" in mode_l or "dm#" in mode_l \
                or "tetra" in info_l or "(di)" in mode_l or "(o)" in mode_l or "dstar" in mode_l:
            continue
        base_call = call.split("-")[0].upper()
        key = (base_call, round(rx, 4))
        tx = _num(inp)
        cross = None
        if tx and abs(tx - rx) > 10:  # Crossband (z. B. Eingabe auf 70 cm)
            cross, tx = tx, None
            shift, offset_khz = "0", 0
        elif tx and abs(tx - rx) > 0.0005:
            shift = "-" if tx < rx else "+"
            offset_khz = round(abs(rx - tx) * 1000)
        elif tx:
            shift, offset_khz = "0", 0
        elif not cross:
            shift, offset_khz = _default_shift(band, rx)
        ctcss_hz = _num(ctcss.lower().replace("hz", "")) if ctcss else None
        km = _num(dist.lower().replace("km", "").replace("miles", ""))
        notes = [f"Eingabe {cross:.4f} MHz (Crossband)".replace(".", ",")] if cross else []
        if "fm-funknetz" in info_l:
            notes.append("FM-Funknetz")
        m = re.search(r"el#(\d+)", mode_l)
        if m:
            notes.append(f"Echolink {m.group(1)}")
        qth = info if info and info != "0" else loc
        qth = re.sub(r"\s*\(FM-Funknetz\)", "", qth)
        qth = re.sub(r"^\[\w+\]\s*[\d.,]+,?\s*", "", qth).strip() or loc
        if key in seen:  # Doppelte Eintraege zusammenfuehren
            prev = seen[key]
            if prev["qth"] == prev["locator"] and qth != loc:
                prev["qth"] = qth
            if not prev["ctcss_hz"] and ctcss_hz:
                prev["ctcss_hz"] = ctcss_hz
            for n in notes:
                if n not in prev["note"]:
                    prev["note"] = " · ".join(x for x in (prev["note"], n) if x)
            continue
        entry = {
            "call": base_call,
            "qth": qth,
            "locator": loc,
            "band": band,
            "rx_mhz": round(rx, 5),
            "shift": shift,
            "offset_khz": offset_khz,
            "ctcss_hz": ctcss_hz,
            "access": "",
            "mode": "FM",
            "dist_km": round(km, 1) if km is not None else None,
            "source": SOURCE_NAME,
            "note": " · ".join(notes),
        }
        seen[key] = entry
        out.append(entry)
    out.sort(key=lambda r: (r["dist_km"] if r["dist_km"] is not None else 99999, r["rx_mhz"]))
    return out


def _read_cache() -> dict | None:
    try:
        return json.loads(Path(CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_relais(locator: str, force: bool = False) -> dict | None:
    """Liste fuer den Locator: aus dem Cache, sonst frisch abrufen.
    Gibt None zurueck, wenn weder Cache noch Abruf etwas liefern."""
    locator = (locator or "").strip().upper()[:6]
    cache = _read_cache()
    fresh = cache and cache.get("locator") == locator and time.time() - cache.get("fetched_at", 0) < MAX_AGE_SECONDS
    if fresh and not force:
        return cache
    try:
        relais = parse_csv(_fetch_csv(locator))
        if not relais:
            raise ValueError("leere Liste")
    except Exception as exc:  # Netzfehler, Format geaendert ...
        logger.warning("DL3EL-Relaisliste nicht abrufbar: %s", exc)
        return cache
    data = {
        "title": f"FM-Relais um {locator}",
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "locator": locator,
        "fetched_at": time.time(),
        "relais": relais,
    }
    tmp = Path(CACHE_FILE).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_FILE)
    return data

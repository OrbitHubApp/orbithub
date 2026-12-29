from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
from pathlib import Path
from math import cos, radians, sin
import re
import asyncio
import time
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from app.api.system import router as system_router
from app.api.stats import router as stats_router
from app.api.update import router as update_router

from app.config import (
    APP_DESCRIPTION,
    APP_NAME,
    APP_SLOGAN,
    BASE_DIR,
    DASHBOARD_REFRESH_SECONDS,
    CUSTOM_SOURCES_FILE,
    DATA_DIR,
    HISTORY_FILE,
    SATNOGS_ALIASES_FILE,
    SATNOGS_TRANSMITTERS_FILE,
    SATNOGS_TLE_FILE,
    TINYGS_ALIASES_FILE,
    SOURCE_SETTINGS_FILE,
    SOURCE_URLS,
    SPACETRACK_CREDENTIALS_FILE,
    TLE_FILE,
    TLE_REFRESH_HOURS,
)
from app.exporters.standard import StandardExporter
from app.exporters.classic import ClassicExporter
from app.exporters.csv_export import CsvExporter
from app.exporters.xml_export import XmlExporter
from app.exporters.json_export import JsonExporter
from app.services.stats_store import (
    append_system_metrics_sample,
    append_tle_update_event,
    prune_old_entries,
)
from app.services.system_metrics import collect_system_metrics
from app.services.tle_parser import TLEParser
from app.services.satnogs_aliases import (
    fetch_and_save_satnogs_aliases,
    load_satnogs_alt_names,
    load_satnogs_aliases,
    load_satnogs_follow_ids,
    load_satnogs_launched,
)
from app.services.transponder_db import (
    best_downlink_transponder,
    fetch_and_save_transponders,
    load_transponders,
)
from app.services.rig_control import RigControlError, rig_control, rig_mode_for
from app.services.doppler import transponder_center_frequencies
from app.services import amsat_status
from app.models.tle_record import TLERecord
from app.services.satnogs_tle import fetch_and_save_satnogs_tles, load_satnogs_tles, satnogs_record
from app.services.rig_tracking import tracking_session
from app.services.relais_scan import relais_scanner
from app.services import relais_dl3el
from app.services import digimode
from app.services.live_observer import MIN_ELEVATION_DEG as LIVE_MIN_ELEVATION_DEG, live_observer
from app.services.tinygs_aliases import (
    fetch_and_save_tinygs_aliases,
    load_tinygs_aliases,
)
from app.services.tinygs_station_status import tinygs_station_page_url
from app.services.catalog_id import catalog_id, catalog_number
from app.services.new_satellites import NEW_SATELLITE_MAX_AGE_DAYS, find_new_satellites
from app.services.pass_predictor import PassPredictor
from skyfield.api import EarthSatellite


_predict_cache: dict = {}
_PREDICT_CACHE_TTL_SECONDS = 900
_PREDICT_TIMEOUT_SECONDS = 90
_predict_semaphore = asyncio.Semaphore(1)


async def _predict_async(predictor, record, **kwargs):
    """Wie ein direkter Aufruf von predictor.predict, aber nicht blockierend und kurz gecacht.

    Die Skyfield-Rechnung (find_events je Satellit) ist auf dem Raspberry Pi
    spuerbar langsam und blockierte bisher synchron die FastAPI-Event-Loop.
    Sie laeuft jetzt in einem Worker-Thread. Zusaetzlich wird das Ergebnis
    kurz zwischengespeichert (siehe _PREDICT_CACHE_TTL_SECONDS), damit
    wiederholtes Laden derselben Seite nicht jedes Mal neu rechnet. Der
    Cache-Key enthaelt die TLE-Zeilen des Satelliten, invalidiert sich also
    automatisch, sobald neue TLE-Daten geladen wurden.
    """
    if record is None:
        return []

    observer_settings = kwargs.get("observer_settings")
    cache_key = (
        record.norad_id,
        record.line1,
        record.line2,
        kwargs.get("hours"),
        kwargs.get("minimum_elevation_deg"),
        getattr(observer_settings, "latitude_deg", None),
        getattr(observer_settings, "longitude_deg", None),
        getattr(observer_settings, "elevation_m", None),
        getattr(observer_settings, "default_minimum_elevation_deg", None),
        getattr(observer_settings, "horizon_segments", None),
        kwargs.get("start_time"),
    )

    now = time.time()
    cached = _predict_cache.get(cache_key)
    if cached is not None and cached[0] > now:
        return cached[1]

    # Nur eine schwere Skyfield-Berechnung gleichzeitig zulassen: mehrere
    # parallele Worker-Threads wuerden sich auf dem Pi sonst gegenseitig die
    # Python-GIL streitig machen und dabei auch leichte Seiten (z. B. die
    # Uebersicht) ausbremsen, obwohl die eigentliche Arbeit in Threads laeuft.
    async with _predict_semaphore:
        now = time.time()
        cached = _predict_cache.get(cache_key)
        if cached is not None and cached[0] > now:
            return cached[1]

        try:
            value = await asyncio.wait_for(
                asyncio.to_thread(predictor.predict, record, **kwargs),
                timeout=_PREDICT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            print(
                f"OrbitHub Predict-Timeout: {record.name} "
                f"(NORAD {record.norad_id}) > {_PREDICT_TIMEOUT_SECONDS}s"
            )
            raise HTTPException(
                status_code=504,
                detail=(
                    f"Berechnung für {record.name} (NORAD {record.norad_id}) "
                    f"hat das Zeitlimit von {_PREDICT_TIMEOUT_SECONDS}s überschritten. "
                    "Bitte später erneut versuchen."
                ),
            ) from None
        _predict_cache[cache_key] = (now + _PREDICT_CACHE_TTL_SECONDS, value)
        return value
from app.services.favorites_store import (
    add_favorite,
    load_favorite_norad_ids,
    remove_favorite,
)
from app.services.satellite_packages import PACKAGE_LABELS, load_package_norad_ids

_SOURCE_DESCRIPTION_KEYS = {
    "satnogs": "source.satnogs_description",
    "celestrak": "source.celestrak_description",
    "celestrak-www": "source.celestrak_www_description",
    "spacetrack": "source.spacetrack_description",
}


def _localize_source(source: dict) -> dict:
    key = _SOURCE_DESCRIPTION_KEYS.get(source.get("id", ""))
    if not key:
        return source
    localized = dict(source)
    localized["description"] = translate_text(key)
    return localized

from app.services.watchlist_selection import (
    load_watchlist_selection,
    save_watchlist_selection,
)
from app.services.visibility import (
    assess_visibility,
    is_known_bright_satellite,
    SUN_ALTITUDE_THRESHOLD_DEG,
)
from app.services.source_manager import SourceManager
from app.services.maidenhead import locator_to_latlon
from app.services.observer_settings import (
    HorizonSegment,
    ObserverSettings,
    load_observer_settings,
    save_observer_settings,
)
from app.services.tle_sources import (
    fetch_source_text,
    find_source,
    load_custom_sources,
    load_source_settings,
    ordered_sources,
    save_custom_sources,
    save_preferred_source,
    delete_spacetrack_credentials,
    has_spacetrack_credentials,
    load_spacetrack_credentials,
    save_spacetrack_credentials,
)
from app.version import CODENAME, VERSION
from app.i18n import SUPPORTED_LANGS, get_current_lang, set_current_lang, t as translate_text


app = FastAPI(
    title=APP_NAME,
    version=VERSION,
    description=APP_DESCRIPTION,
)


@app.middleware("http")
async def _language_middleware(request: Request, call_next):
    set_current_lang(request.cookies.get("lang", "de"))
    return await call_next(request)

app.mount(
    "/static",
    StaticFiles(directory=str(BASE_DIR / "static")),
    name="static",
)

app.include_router(system_router)
app.include_router(stats_router)
app.include_router(update_router)

templates = Jinja2Templates(
    directory=str(BASE_DIR / "templates")
)


def display_satellite_name(name: str) -> str:
    """Strip the leading 3LE '0 ' marker from a satellite name for display."""
    if name.startswith("0 "):
        return name[2:]

    return name


templates.env.filters["display_name"] = display_satellite_name
templates.env.globals["observer_settings"] = load_observer_settings

templates.env.globals["t"] = translate_text
templates.env.globals["lang"] = get_current_lang


@app.get("/set-lang/{lang_code}")
async def set_language(lang_code: str, request: Request):
    if lang_code not in SUPPORTED_LANGS:
        lang_code = "de"
    next_path = request.query_params.get("next") or request.headers.get("referer") or "/"
    parsed = urlparse(next_path)
    safe_path = parsed.path or "/"
    if parsed.query:
        safe_path += "?" + parsed.query
    response = RedirectResponse(url=safe_path, status_code=303)
    response.set_cookie("lang", lang_code, max_age=60 * 60 * 24 * 365, samesite="lax")
    return response


def _polarplot_point(azimuth_deg: float, radius: float) -> tuple[float, float]:
    azimuth_rad = radians(azimuth_deg)
    x = 100 + radius * sin(azimuth_rad)
    y = 100 - radius * cos(azimuth_rad)
    return round(x, 2), round(y, 2)


def _horizon_shadow_path(
    azimuth_from_deg: float,
    azimuth_to_deg: float,
    minimum_elevation_deg: float,
) -> str | None:
    """SVG path for the blocked donut-sector of a horizon segment on the polarplot."""
    span = (azimuth_to_deg - azimuth_from_deg) % 360.0
    if span <= 0:
        return None

    minimum_elevation_deg = max(0.0, min(90.0, minimum_elevation_deg))
    radius_outer = 90.0
    radius_inner = 90.0 - minimum_elevation_deg
    if radius_inner >= radius_outer:
        return None

    azimuth_start = azimuth_from_deg % 360.0
    azimuth_end = azimuth_start + span
    large_arc = 1 if span > 180 else 0

    outer_start = _polarplot_point(azimuth_start, radius_outer)
    outer_end = _polarplot_point(azimuth_end, radius_outer)
    inner_end = _polarplot_point(azimuth_end, radius_inner)
    inner_start = _polarplot_point(azimuth_start, radius_inner)

    return (
        f"M {outer_start[0]} {outer_start[1]} "
        f"A {radius_outer} {radius_outer} 0 {large_arc} 1 {outer_end[0]} {outer_end[1]} "
        f"L {inner_end[0]} {inner_end[1]} "
        f"A {radius_inner} {radius_inner} 0 {large_arc} 0 {inner_start[0]} {inner_start[1]} Z"
    )

source_manager = SourceManager(SOURCE_URLS)


def get_all_sources() -> list[dict]:
    return source_manager.get_all_sources()


status = {
    "ok": False,
    "source": None,
    "source_id": None,
    "preferred_source": None,
    "preferred_source_id": None,
    "fallback_used": False,
    "previous_source": None,
    "source_changed": False,
    "updated_utc": None,
    "records": 0,
    "file_size_bytes": 0,
    "new_satellites": 0,
    "updated_satellites": 0,
    "removed_satellites": 0,
    "unchanged_satellites": 0,
    "last_update_duration_ms": 0,
    "error": "Noch keine Aktualisierung durchgeführt",
}


TLE_MAX_AGE_DAYS = 14


def _check_tle_freshness(text: str) -> None:
    """
    Prüft, ob eine frisch abgerufene TLE-Quelle aktuelle Bahndaten
    liefert. Manche Quellen (z. B. SatNOGS) liefern im Fehlerfall oder
    bei Ausfällen teils monatealte, veraltete Datensätze zurück, statt
    einen Fehler zu melden. Ohne diese Prüfung würden solche Daten
    unbemerkt übernommen und alle Vorhersagen (Aufgangs-, Kulminations-
    und Untergangszeiten) wären falsch.

    Nutzt die ISS (NORAD 25544) als Referenz, da sie durchgehend im
    aktiven Katalog geführt und besonders häufig aktualisiert wird.
    Fällt auf den Median-Wert aller Datensätze zurück, falls die ISS
    in der Quelle fehlt.
    """
    records = TLEParser().parse_text(text)
    if not records:
        return

    now = datetime.now(timezone.utc)

    iss_record = next(
        (record for record in records if record.norad_id == "25544"),
        None,
    )
    reference_records = [iss_record] if iss_record else records

    ages_days = sorted(
        (now - record.epoch_datetime).total_seconds() / 86400.0
        for record in reference_records
        if record.epoch_datetime is not None
    )
    if not ages_days:
        return

    median_age_days = ages_days[len(ages_days) // 2]

    if median_age_days > TLE_MAX_AGE_DAYS:
        raise ValueError(
            "Die gelieferten Bahndaten sind zu alt (Epoche ca. "
            f"{median_age_days:.1f} Tage alt, Grenzwert "
            f"{TLE_MAX_AGE_DAYS} Tage). Diese Quelle liefert offenbar "
            "veraltete TLE-Datensätze und wird übersprungen."
        )


def _deduplicate_by_freshness(records):
    """
    Manche Quellen (z. B. SatNOGS) liefern für denselben Satelliten
    (gleiche NORAD-Katalognummer) mehrere, widersprüchliche
    TLE-Datensätze in derselben Antwort - etwa einen aktuellen und
    einen veralteten Karteileichen-Eintrag. Ohne Bereinigung würde
    OrbitHub den Satelliten doppelt in der Auswahlliste anzeigen und
    sich implizit auf die zufällige Reihenfolge der Quelle verlassen,
    welcher der beiden Datensätze tatsächlich für Vorhersagen
    verwendet wird.

    Behält je NORAD-ID nur den Datensatz mit der aktuellsten Epoche.
    Datensätze ohne auswertbare Epoche gelten dabei als am ältesten.
    """
    best_by_norad = {}

    for record in records:
        existing = best_by_norad.get(record.norad_id)
        if existing is None:
            best_by_norad[record.norad_id] = record
            continue

        existing_epoch = existing.epoch_datetime
        candidate_epoch = record.epoch_datetime

        if candidate_epoch is None:
            continue
        if existing_epoch is None or candidate_epoch > existing_epoch:
            best_by_norad[record.norad_id] = record

    return list(best_by_norad.values())



_TRANSIENT_FETCH_RETRIES = 2
_TRANSIENT_FETCH_RETRY_DELAY_SECONDS = 3.0


async def _fetch_source_text_with_retry(
    client: httpx.AsyncClient,
    source: dict[str, str],
    spacetrack_credentials: dict[str, str] | None,
) -> str:
    """Wie fetch_source_text, aber mit kurzen Wiederholungsversuchen bei
    voruebergehenden Netzwerkproblemen (z. B. DNS-Ausfall durch einen
    Pi-hole-Neustart, abgebrochene Verbindung, Timeout). Erst nach
    _TRANSIENT_FETCH_RETRIES gescheiterten Versuchen wird der Fehler an
    den Aufrufer weitergegeben, sodass update_tle() dann wie bisher auf
    die naechste Quelle zurueckfaellt."""
    last_error: Exception | None = None

    for attempt in range(_TRANSIENT_FETCH_RETRIES + 1):
        try:
            return await fetch_source_text(
                client,
                source,
                spacetrack_credentials=spacetrack_credentials,
            )
        except (httpx.TransportError, OSError) as exc:
            last_error = exc
            if attempt < _TRANSIENT_FETCH_RETRIES:
                await asyncio.sleep(_TRANSIENT_FETCH_RETRY_DELAY_SECONDS)
                continue
            raise

    assert last_error is not None
    raise last_error


async def update_tle() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    settings = load_source_settings(
        SOURCE_SETTINGS_FILE
    )

    preferred_source_id = settings[
        "preferred_source_id"
    ]

    all_sources = get_all_sources()

    preferred_source = find_source(
        all_sources,
        preferred_source_id,
    )

    if preferred_source is None:
        preferred_source = all_sources[0]
        preferred_source_id = preferred_source["id"]

    try:
        start_time = time.perf_counter()
        timeout = httpx.Timeout(
            45.0,
            connect=30.0,
        )

        text = None
        active_source = None
        source_errors: list[str] = []
        source_error_by_id: dict[str, str] = {}
        spacetrack_credentials = load_spacetrack_credentials(
            SPACETRACK_CREDENTIALS_FILE
        )

        source_order = ordered_sources(
            all_sources,
            preferred_source_id,
        )

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "OrbitHub/"
                    f"{VERSION} "
                    "(Amateur Radio Satellite Service)"
                )
            },
        ) as client:
            for source in source_order:
                try:
                    candidate_text = await _fetch_source_text_with_retry(
                        client,
                        source,
                        spacetrack_credentials,
                    )

                    _check_tle_freshness(candidate_text)

                    text = candidate_text
                    active_source = source
                    break

                except Exception as source_exc:
                    source_errors.append(
                        f"{source['name']}: "
                        f"{source_exc!r}"
                    )
                    source_error_by_id[source["id"]] = str(source_exc)

        if text is None or active_source is None:
            raise RuntimeError(
                "Keine TLE-Quelle erreichbar: "
                + " | ".join(source_errors)
            )

        parser = TLEParser()

        old_records = []

        if TLE_FILE.exists():
            old_records = parser.parse_file(
                TLE_FILE
            )

        new_records = parser.parse_text(text)

        if not new_records:
            raise ValueError(
                "Die Quelle enthielt keine "
                "verwertbaren TLE-Datensätze."
            )

        new_records = _deduplicate_by_freshness(new_records)
        text = "".join(record.to_tle() for record in new_records)

        old_by_norad = {
            record.norad_id: record
            for record in old_records
        }

        new_by_norad = {
            record.norad_id: record
            for record in new_records
        }

        old_ids = set(old_by_norad)
        new_ids = set(new_by_norad)

        new_satellites = len(
            new_ids - old_ids
        )

        removed_satellites = len(
            old_ids - new_ids
        )

        updated_satellites = 0
        unchanged_satellites = 0

        for norad_id in new_ids & old_ids:
            old_record = old_by_norad[norad_id]
            new_record = new_by_norad[norad_id]

            if (
                old_record.name != new_record.name
                or old_record.line1
                != new_record.line1
                or old_record.line2
                != new_record.line2
            ):
                updated_satellites += 1
            else:
                unchanged_satellites += 1

        temp_file = TLE_FILE.with_suffix(
            ".tmp"
        )

        temp_file.write_text(
            text + "\n",
            encoding="utf-8",
        )

        temp_file.replace(TLE_FILE)

        previous_source = status["source"]

        update_duration_ms = round(
            (
                time.perf_counter()
                - start_time
            )
            * 1000
        )

        fallback_used = (
            active_source["id"]
            != preferred_source_id
        )

        fallback_reason = (
            source_error_by_id.get(preferred_source_id)
            if fallback_used
            else None
        )

        status.update(
            {
                "ok": True,
                "source": active_source["name"],
                "source_id": active_source["id"],
                "preferred_source": (
                    preferred_source["name"]
                ),
                "preferred_source_id": (
                    preferred_source_id
                ),
                "fallback_used": fallback_used,
                "fallback_reason": fallback_reason,
                "previous_source": previous_source,
                "source_changed": (
                    previous_source is not None
                    and previous_source
                    != active_source["name"]
                ),
                "updated_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "records": len(new_records),
                "file_size_bytes": (
                    TLE_FILE.stat().st_size
                ),
                "new_satellites": (
                    new_satellites
                ),
                "updated_satellites": (
                    updated_satellites
                ),
                "removed_satellites": (
                    removed_satellites
                ),
                "unchanged_satellites": (
                    unchanged_satellites
                ),
                "last_update_duration_ms": (
                    update_duration_ms
                ),
                "error": None,
            }
        )

        append_tle_update_event(
            {
                "source": active_source["name"],
                "source_id": active_source["id"],
                "ok": True,
                "duration_ms": update_duration_ms,
                "records": len(new_records),
                "error": None,
            }
        )

    except Exception as exc:
        status.update(
            {
                "ok": TLE_FILE.exists(),
                "preferred_source": (
                    preferred_source["name"]
                ),
                "preferred_source_id": (
                    preferred_source_id
                ),
                "error": repr(exc),
            }
        )

        append_tle_update_event(
            {
                "source": preferred_source["name"],
                "source_id": preferred_source_id,
                "ok": TLE_FILE.exists(),
                "duration_ms": None,
                "records": None,
                "error": repr(exc),
            }
        )

        print(
            f"OrbitHub update error: {exc!r}"
        )


SYSTEM_METRICS_SAMPLE_SECONDS = 300


async def system_metrics_sampler_loop() -> None:
    while True:
        try:
            metrics = collect_system_metrics()
            append_system_metrics_sample(metrics.to_dict())
        except Exception as exc:
            print(f"OrbitHub Metrik-Sampler-Fehler: {exc!r}")

        await asyncio.sleep(SYSTEM_METRICS_SAMPLE_SECONDS)


async def periodic_tle_refresh_loop() -> None:
    while True:
        await asyncio.sleep(TLE_REFRESH_HOURS * 3600)
        await update_tle()


SATNOGS_ALIAS_REFRESH_HOURS = 24
SATNOGS_TRANSPONDER_REFRESH_HOURS = 24


TINYGS_ALIAS_REFRESH_HOURS = 24


async def update_tinygs_aliases() -> None:
    try:
        await fetch_and_save_tinygs_aliases(TINYGS_ALIASES_FILE)
    except Exception as exc:
        print(f"OrbitHub TinyGS-Alias-Fehler: {exc!r}")


async def periodic_tinygs_alias_refresh_loop() -> None:
    while True:
        await asyncio.sleep(TINYGS_ALIAS_REFRESH_HOURS * 3600)
        await update_tinygs_aliases()


async def update_satnogs_aliases() -> None:
    try:
        await fetch_and_save_satnogs_aliases(SATNOGS_ALIASES_FILE)
    except Exception as exc:
        print(f"OrbitHub SatNOGS-Alias-Fehler: {exc!r}")
    try:
        await fetch_and_save_satnogs_tles(SATNOGS_TLE_FILE)
    except Exception as exc:
        print(f"OrbitHub SatNOGS-TLE-Fehler: {exc!r}")


async def periodic_satnogs_alias_refresh_loop() -> None:
    while True:
        await asyncio.sleep(SATNOGS_ALIAS_REFRESH_HOURS * 3600)
        await update_satnogs_aliases()
        try:
            prune_old_entries()
        except Exception as exc:
            print(f"OrbitHub Statistik-Bereinigung-Fehler: {exc!r}")


async def update_transponders() -> None:
    try:
        await fetch_and_save_transponders(SATNOGS_TRANSMITTERS_FILE)
    except Exception as exc:
        print(f"OrbitHub Transponder-DB-Fehler: {exc!r}")


async def periodic_transponder_refresh_loop() -> None:
    while True:
        await asyncio.sleep(SATNOGS_TRANSPONDER_REFRESH_HOURS * 3600)
        await update_transponders()


BRIGHT_ENTRIES_PREWARM_INTERVAL_SECONDS = 600


async def periodic_bright_entries_prewarm_loop() -> None:
    """Haelt den Favoriten-Cache (_bright_entries_cache) im Hintergrund warm.

    Die 168h-Vorhersage je Favorit ist auf dem Pi spuerbar langsam (mehrere
    Sekunden je Favorit). Ohne Vorwaermen traegt die erste Anfrage nach
    Ablauf von _BRIGHT_ENTRIES_CACHE_TTL_SECONDS auf /passes, /map und
    /visibility diese Kosten synchron. Diese Schleife berechnet das
    Ergebnis stattdessen proaktiv im Hintergrund - lange bevor der Cache
    abgelaufen ist (Intervall deutlich kuerzer als die TTL).
    """
    while True:
        await asyncio.sleep(BRIGHT_ENTRIES_PREWARM_INTERVAL_SECONDS)
        try:
            records = await _get_all_tle_records()
            if records:
                observer = load_observer_settings()
                predictor = PassPredictor(
                    latitude_deg=observer.latitude_deg,
                    longitude_deg=observer.longitude_deg,
                    elevation_m=observer.elevation_m,
                )
                await _get_cached_bright_entries(records, observer, predictor)
        except Exception as exc:
            print(f"OrbitHub Favoriten-Vorwaerm-Fehler: {exc!r}")


WATCHLIST_PASSES_PREWARM_INTERVAL_SECONDS = 600

_watchlist_passes_cache: dict = {"key": None, "expires": 0.0, "value": None}
_WATCHLIST_PASSES_CACHE_TTL_SECONDS = 900


_satellite_watchlist_pass_cache: dict = {}
_SATELLITE_WATCHLIST_PASS_CACHE_TTL_SECONDS = 900


async def _get_cached_satellite_passes(
    watchlist_record, predictor, observer, hours, minimum_elevation
):
    """Wie _predict_async fuer einen einzelnen Watchlist-Satelliten, aber mit
    eigenem Cache PRO Satellit (statt nur fuer die gesamte Favoritenliste).

    Damit kostet das Hinzufuegen/Entfernen EINES Favoriten nicht mehr die
    Neuberechnung ALLER Favoriten - nur ein neu hinzugefuegter Satellit wird
    tatsaechlich frisch gerechnet, der Rest kommt aus diesem Cache.
    """
    import time as _time

    key = (watchlist_record.norad_id, hours, minimum_elevation)
    now = _time.time()
    cached = _satellite_watchlist_pass_cache.get(key)
    if cached and cached["expires"] > now:
        return cached["passes"]

    passes = await _predict_async(
        predictor,
        watchlist_record,
        hours=hours,
        minimum_elevation_deg=minimum_elevation,
        observer_settings=observer,
    )
    _satellite_watchlist_pass_cache[key] = {
        "expires": now + _SATELLITE_WATCHLIST_PASS_CACHE_TTL_SECONDS,
        "passes": passes,
    }
    return passes


async def _build_watchlist_passes(
    records, observer, predictor, favorite_norad_ids, hours, minimum_elevation
):
    """Berechnet die naechsten Ueberfluege aller favorisierten Satelliten.

    Eine Vorhersage pro Favorit kostet auf dem Pi mehrere Sekunden - bei
    vielen Favoriten summiert sich das schnell. Siehe auch
    _get_cached_bright_entries fuer denselben Trick bei /map und /visibility.
    """
    records_by_norad_id = {record.norad_id: record for record in records}
    watchlist_records = [
        records_by_norad_id[norad_id]
        for norad_id in favorite_norad_ids
        if norad_id in records_by_norad_id
    ]
    watchlist_passes = []
    for watchlist_record in watchlist_records:
        for watchlist_pass in await _get_cached_satellite_passes(
            watchlist_record, predictor, observer, hours, minimum_elevation
        ):
            watchlist_passes.append(
                {
                    "rise_time": watchlist_pass.rise_time,
                    "culmination_time": (
                        watchlist_pass.culmination_time
                    ),
                    "set_time": watchlist_pass.set_time,
                    "max_elevation_deg": (
                        watchlist_pass.max_elevation_deg
                    ),
                    "rise_azimuth_deg": (
                        watchlist_pass.rise_azimuth_deg
                    ),
                    "set_azimuth_deg": (
                        watchlist_pass.set_azimuth_deg
                    ),
                    "duration_seconds": (
                        watchlist_pass.duration_seconds
                    ),
                    "track_points": watchlist_pass.track_points,
                    "satellite_name": watchlist_record.name,
                    "satellite_norad_id": (
                        watchlist_record.norad_id
                    ),
                }
            )
    watchlist_passes.sort(key=lambda entry: entry["rise_time"])
    return watchlist_records, watchlist_passes


async def _get_cached_watchlist_passes(
    records, observer, predictor, favorite_norad_ids, hours, minimum_elevation
):
    """Wie _build_watchlist_passes, aber mit kurzem Cache."""
    import time as _time

    key = (tuple(favorite_norad_ids), hours, minimum_elevation)
    now = _time.time()
    cached = _watchlist_passes_cache
    if cached["key"] == key and cached["expires"] > now:
        return cached["value"]

    value = await _build_watchlist_passes(
        records, observer, predictor, favorite_norad_ids, hours, minimum_elevation
    )
    cached["key"] = key
    cached["expires"] = now + _WATCHLIST_PASSES_CACHE_TTL_SECONDS
    cached["value"] = value
    return value


async def periodic_watchlist_passes_prewarm_loop() -> None:
    """Haelt den Favoriten-Ueberflug-Cache im Hintergrund warm (Default-Filter)."""
    while True:
        await asyncio.sleep(WATCHLIST_PASSES_PREWARM_INTERVAL_SECONDS)
        try:
            records = await _get_all_tle_records()
            if records:
                observer = load_observer_settings().for_radio()
                predictor = PassPredictor(
                    latitude_deg=observer.latitude_deg,
                    longitude_deg=observer.longitude_deg,
                    elevation_m=observer.elevation_m,
                )
                favorite_norad_ids = load_favorite_norad_ids()
                await _get_cached_watchlist_passes(
                    records, observer, predictor, favorite_norad_ids, 24, 10.0
                )
        except Exception as exc:
            print(f"OrbitHub Favoriten-Ueberflug-Vorwaerm-Fehler: {exc!r}")


BERLIN_TZ = ZoneInfo("Europe/Berlin")


def _time_display_pref() -> str:
    return load_observer_settings().time_display


def _apply_time_display(value: datetime) -> datetime:
    if _time_display_pref() == "utc":
        return value.astimezone(timezone.utc)

    return value.astimezone(BERLIN_TZ)


def format_time_value(value: datetime, fmt: str) -> str:
    if value is None:
        return ""

    return _apply_time_display(value).strftime(fmt)


def time_zone_label() -> str:
    return "GMT" if _time_display_pref() == "utc" else translate_text("header.local_time")


templates.env.filters["fmt_time"] = format_time_value
templates.env.globals["time_zone_label"] = time_zone_label


def format_de_number(value, decimals: int = 0) -> str:
    """Formatiert eine Zahl im deutschen Format (Punkt=Tausender, Komma=Dezimal)."""
    formatted = f"{value:,.{decimals}f}"
    return (
        formatted.replace(",", "\u00a7")
        .replace(".", ",")
        .replace("\u00a7", ".")
    )


templates.env.filters["fmt_number"] = format_de_number


def format_update_time() -> str:
    updated_utc = status["updated_utc"]

    if not updated_utc:
        return translate_text("status.never")

    updated_datetime = datetime.fromisoformat(
        updated_utc
    )

    updated_local = _apply_time_display(updated_datetime)

    return updated_local.strftime(
        "%d.%m.%Y, %H:%M:%S"
    )


def format_duration() -> str:
    total_seconds = (
        status["last_update_duration_ms"] / 1000
    )

    minutes = int(total_seconds // 60)
    remaining_seconds = total_seconds % 60

    if minutes > 0:
        return (
            f"{minutes} {translate_text("unit.min")} "
            f"{remaining_seconds:.1f} {translate_text("unit.sec")}"
        )

    return f"{remaining_seconds:.1f} {translate_text("unit.sec")}"


def format_tle_file_time() -> str:
    """Format the modification time of the current TLE dataset file."""
    if not TLE_FILE.exists():
        return translate_text("status.never")

    mtime = datetime.fromtimestamp(
        TLE_FILE.stat().st_mtime,
        tz=timezone.utc,
    )
    local = _apply_time_display(mtime)

    return local.strftime("%d.%m.%Y, %H:%M:%S")


@app.on_event("startup")
async def startup_event() -> None:
    await update_tle()
    await update_satnogs_aliases()
    await update_transponders()
    await update_tinygs_aliases()
    await _get_all_tle_records()
    asyncio.create_task(system_metrics_sampler_loop())
    asyncio.create_task(periodic_tle_refresh_loop())
    asyncio.create_task(periodic_satnogs_alias_refresh_loop())
    asyncio.create_task(periodic_transponder_refresh_loop())
    asyncio.create_task(periodic_tinygs_alias_refresh_loop())
    asyncio.create_task(periodic_bright_entries_prewarm_loop())
    asyncio.create_task(periodic_watchlist_passes_prewarm_loop())
    # Live-Beobachtung nach einem Neustart fortsetzen
    saved = live_observer.saved_state()
    if saved.get("active"):
        live_observer.start(int(saved.get("hours") or 24), _live_observer_candidates)


@app.get("/")
async def index(request: Request):
    observer = load_observer_settings()
    tinygs_stations = [
        {
            "station_id": station_id,
            "station_name": station_id.split("@")[0] or station_id,
            "page_url": tinygs_station_page_url(station_id),
        }
        for station_id in observer.tinygs_stations
    ]

    context = {
        "request": request,
        "app_name": APP_NAME,
        "app_slogan": APP_SLOGAN,
        "version": VERSION,
        "codename": CODENAME,
        "refresh_seconds": DASHBOARD_REFRESH_SECONDS,
        "tinygs_stations": tinygs_stations,
        "state": (
            translate_text("state.online")
            if status["ok"]
            else translate_text("state.error")
        ),
        "state_class": (
            "ok"
            if status["ok"]
            else "error"
        ),
        "source": status["source"] or translate_text("value.none"),
        "preferred_source": (
            status["preferred_source"] or translate_text("value.none")
        ),
        "fallback_used": (
            translate_text("value.yes")
            if status["fallback_used"]
            else translate_text("value.no")
        ),
        "previous_source": (
            status["previous_source"] or translate_text("value.none")
        ),
        "source_changed": (
            translate_text("value.yes")
            if status["source_changed"]
            else translate_text("value.no")
        ),
        "records": status["records"],
        "file_size_kib": (
            status["file_size_bytes"] / 1024
        ),
        "file_size_bytes": (
            status["file_size_bytes"]
        ),
        "new_satellites": (
            status["new_satellites"]
        ),
        "updated_satellites": (
            status["updated_satellites"]
        ),
        "removed_satellites": (
            status["removed_satellites"]
        ),
        "unchanged_satellites": (
            status["unchanged_satellites"]
        ),
        "updated_text": format_update_time(),
        "duration_text": format_duration(),
        "error_text": (
            status["error"] or translate_text("status.no_error")
        ),
    }

    return templates.TemplateResponse(
        name="dashboard.html",
        context=context,
    )

def _default_pass_record(records, favorite_norad_ids):
    """Satellit fuer Ueberflug-Seiten ohne Auswahl: erster Eintrag der Merkliste
    (wie auf /ic705), sonst die ISS, sonst der erste Katalog-Eintrag."""
    records_by_norad_id = {record.norad_id: record for record in records}
    for norad_id in favorite_norad_ids:
        record = records_by_norad_id.get(catalog_id(norad_id.lstrip("0") or norad_id))
        if record is not None:
            return record
    return records_by_norad_id.get("25544") or records[0]


@app.get("/passes")
async def passes_page(
    request: Request,
    satellite: str | None = None,
    hours: int = 24,
    minimum_elevation: float = 10.0,
):
    records = await _get_all_tle_records()

    allowed_hours = {24, 48, 72}

    if hours not in allowed_hours:
        hours = 24

    minimum_elevation = max(
        0.0,
        min(minimum_elevation, 90.0),
    )

    selected_record = None
    satellite_passes = []
    watchlist_selection = load_watchlist_selection()
    active_package_label = None
    if watchlist_selection.startswith("package:"):
        package_id = watchlist_selection.split(":", 1)[1]
        favorite_norad_ids = load_package_norad_ids(package_id)
        if favorite_norad_ids:
            active_package_label = PACKAGE_LABELS.get(package_id, package_id)
        else:
            watchlist_selection = "favorites"
            favorite_norad_ids = load_favorite_norad_ids()
    else:
        watchlist_selection = "favorites"
        favorite_norad_ids = load_favorite_norad_ids()
    watchlist_records = []
    watchlist_passes = []
    favorites_count = len(load_favorite_norad_ids())
    package_counts = {
        package_id: len(load_package_norad_ids(package_id))
        for package_id in PACKAGE_LABELS
    }

    if records:
        if satellite:
            selected_record = next(
                (
                    record
                    for record in records
                    if record.norad_id == satellite
                ),
                None,
            )

        if selected_record is None and satellite:
            # neuer Satellit? -> echte Nummer / SatNOGS-Ersatzbahn
            selected_record = _resolve_record(
                satellite, {record.norad_id: record for record in records}
            )
        if selected_record is None:
            selected_record = _default_pass_record(records, favorite_norad_ids)

        # Funk-Horizont-Profil fuer Ueberfluege (siehe ObserverSettings.for_radio)
        observer = load_observer_settings().for_radio()

        predictor = PassPredictor(
            latitude_deg=observer.latitude_deg,
            longitude_deg=observer.longitude_deg,
            elevation_m=observer.elevation_m,
        )

        satellite_passes = await _predict_async(predictor, 
            selected_record,
            hours=hours,
            minimum_elevation_deg=minimum_elevation,
            observer_settings=observer,
        )

        watchlist_records, watchlist_passes = await _get_cached_watchlist_passes(
        records, observer, predictor, favorite_norad_ids, hours, minimum_elevation
    )

    horizon_shadow_segments = [
        {"d": path}
        for path in (
            _horizon_shadow_path(
                segment.azimuth_from_deg,
                segment.azimuth_to_deg,
                max(
                    segment.minimum_elevation_deg,
                    observer.default_minimum_elevation_deg,
                ),
            )
            for segment in observer.horizon_segments
        )
        if path is not None
    ]

    bright_entries, _ = await _get_cached_bright_entries(
        records, load_observer_settings(), predictor
    )

    return templates.TemplateResponse(
        name="passes.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": (
                DASHBOARD_REFRESH_SECONDS
            ),
            "records": status["records"],
            "satellites": records,
            "selected_satellite": (
                selected_record
            ),
            "passes": satellite_passes,
            "watchlist_passes": watchlist_passes,
            "watchlist_satellites": watchlist_records,
            "watchlist_norad_ids": favorite_norad_ids,
            "watchlist_selection": watchlist_selection,
            "available_packages": PACKAGE_LABELS,
            "active_package_label": active_package_label,
            "favorites_count": favorites_count,
            "package_counts": package_counts,
            "horizon_shadow_segments": horizon_shadow_segments,
            "observer_name": observer.qth_name,
            "observer_locator": observer.locator,
            "observer_latitude_deg": observer.latitude_deg,
            "observer_longitude_deg": observer.longitude_deg,
            "minimum_elevation": (
                minimum_elevation
            ),
            "hours": hours,
            "bright_entries": bright_entries,
            "observer_default_minimum_elevation": observer.default_minimum_elevation_deg,
        },
    )
@app.get("/passes/export.txt", include_in_schema=False)
async def passes_export_txt(
    request: Request,
    satellite: str | None = None,
    hours: int = 24,
    minimum_elevation: float = 10.0,
) -> PlainTextResponse:
    """Aktuelle Ueberflugliste als einfache Textdatei exportieren."""
    parser = TLEParser()

    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )

    allowed_hours = {24, 48, 72}

    if hours not in allowed_hours:
        hours = 24

    minimum_elevation = max(
        0.0,
        min(minimum_elevation, 90.0),
    )

    selected_record = None
    satellite_passes = []

    if records:
        if satellite:
            selected_record = next(
                (
                    record
                    for record in records
                    if record.norad_id == satellite
                ),
                None,
            )

        if selected_record is None:
            selected_record = _default_pass_record(records, load_favorite_norad_ids())

        # Funk-Horizont-Profil fuer Ueberfluege (siehe ObserverSettings.for_radio)
        observer = load_observer_settings().for_radio()

        predictor = PassPredictor(
            latitude_deg=observer.latitude_deg,
            longitude_deg=observer.longitude_deg,
            elevation_m=observer.elevation_m,
        )

        satellite_passes = await _predict_async(predictor, 
            selected_record,
            hours=hours,
            minimum_elevation_deg=minimum_elevation,
            observer_settings=observer,
        )
    else:
        observer = load_observer_settings()

    lines = [
        translate_text("passes_export.title_single"),
        "=" * 40,
        "",
        f"{translate_text('passes_export.observer_label')}: {observer.qth_name} ({observer.locator})",
        (
            f"Position: {observer.latitude_deg:.4f}, "
            f"{observer.longitude_deg:.4f}"
        ),
        f"{translate_text('passes.period_label')}: {hours} {translate_text('passes.hours_suffix')}, "
        f"{translate_text('passes.min_elevation_label')} {minimum_elevation:.0f}°",
        translate_text('passes_export.times_in_template').replace('{tz}', time_zone_label()),
        (
            translate_text('passes_export.created_on') + " "
            + format_time_value(
                datetime.now(timezone.utc),
                "%d.%m.%Y %H:%M:%S",
            )
        ),
        "",
    ]

    if selected_record is not None:
        lines.append(
            translate_text('passes_export.satellite_template').replace('{name}', selected_record.name).replace('{id}', str(selected_record.norad_id))
        )
    else:
        lines.append(translate_text('passes_export.no_satellite_data'))

    lines.append("")

    if not satellite_passes:
        lines.append(translate_text('passes_export.no_passes_period'))
    else:
        for index, pass_ in enumerate(satellite_passes, start=1):
            lines.append(translate_text('passes_export.pass_number_template').replace('{index}', str(index)))
            lines.append("-" * 40)
            lines.append(
                f"{translate_text('passes.rise_label')}: "
                + format_time_value(pass_.rise_time, "%d.%m.%Y %H:%M:%S")
                + f"  ({translate_text('passes_export.azimuth_label')} {pass_.rise_azimuth_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes_export.culmination_label')}: "
                + format_time_value(pass_.culmination_time, "%H:%M:%S")
                + f"  ({translate_text('passes_export.max_elevation_inline')} {pass_.max_elevation_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes.set_label')}: "
                + format_time_value(pass_.set_time, "%H:%M:%S")
                + f"  ({translate_text('passes_export.azimuth_label')} {pass_.set_azimuth_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes.duration_label')}: {pass_.duration_seconds // 60} {translate_text('passes.min_short')} "
                f"{pass_.duration_seconds % 60} {translate_text('passes.sec_short')}"
            )
            lines.append("")

    content = "\n".join(lines) + "\n"

    scope_tag = selected_record.norad_id if selected_record is not None else "alle"
    filename = (
        f"OrbitHub-Ueberfluege-{scope_tag}-"
        f"{datetime.now():%Y-%m-%d}.txt"
    )

    return PlainTextResponse(
        content,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get("/passes/export-watchlist.txt", include_in_schema=False)
async def passes_export_watchlist_txt(
    request: Request,
    hours: int = 24,
    minimum_elevation: float = 10.0,
) -> PlainTextResponse:
    """Exportiert die gesammelten Ueberfluege der Merkliste als TXT."""
    parser = TLEParser()
    records = (
        parser.parse_file(TLE_FILE) if TLE_FILE.exists() else []
    )

    allowed_hours = {24, 48, 72}
    if hours not in allowed_hours:
        hours = 24

    minimum_elevation = max(
        0.0,
        min(minimum_elevation, 90.0),
    )

    observer = load_observer_settings().for_radio()
    favorite_norad_ids = load_favorite_norad_ids()
    records_by_norad_id = {
        record.norad_id: record for record in records
    }
    watchlist_records = [
        records_by_norad_id[norad_id]
        for norad_id in favorite_norad_ids
        if norad_id in records_by_norad_id
    ]

    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )

    watchlist_passes = []
    for watchlist_record in watchlist_records:
        for watchlist_pass in await _predict_async(predictor, 
            watchlist_record,
            hours=hours,
            minimum_elevation_deg=minimum_elevation,
            observer_settings=observer,
        ):
            watchlist_passes.append((watchlist_record, watchlist_pass))

    watchlist_passes.sort(key=lambda item: item[1].rise_time)

    lines = [
        translate_text('passes_export.title_watchlist'),
        "=" * 40,
        "",
        f"{translate_text('passes_export.observer_label')}: {observer.qth_name} ({observer.locator})",
        (
            f"Position: {observer.latitude_deg:.4f}, "
            f"{observer.longitude_deg:.4f}"
        ),
        (
            f"{translate_text('passes.period_label')}: {hours} {translate_text('passes.hours_suffix')}, "
            f"{translate_text('passes.min_elevation_label')} {minimum_elevation:.0f}°"
        ),
        translate_text('passes_export.times_in_template').replace('{tz}', time_zone_label()),
        "",
    ]

    if not watchlist_records:
        lines.append(translate_text('passes_export.watchlist_none'))
    else:
        satellite_labels = ", ".join(
            f"{record.name} (NORAD {record.norad_id})"
            for record in watchlist_records
        )
        lines.append(translate_text('passes_export.watchlist_label_template').replace('{labels}', satellite_labels))

    lines.append("")

    if not watchlist_passes:
        lines.append(translate_text('passes_export.no_passes_period'))
    else:
        for index, (record, pass_) in enumerate(
            watchlist_passes, start=1
        ):
            lines.append(translate_text('passes_export.pass_number_template').replace('{index}', str(index)))
            lines.append(
                translate_text('passes_export.satellite_template').replace('{name}', record.name).replace('{id}', str(record.norad_id))
            )
            lines.append("-" * 40)
            lines.append(
                f"{translate_text('passes.rise_label')}: "
                + format_time_value(pass_.rise_time, "%d.%m.%Y %H:%M:%S")
                + f"  ({translate_text('passes_export.azimuth_label')} {pass_.rise_azimuth_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes_export.culmination_label')}: "
                + format_time_value(pass_.culmination_time, "%H:%M:%S")
                + f"  ({translate_text('passes_export.max_elevation_inline')} {pass_.max_elevation_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes.set_label')}: "
                + format_time_value(pass_.set_time, "%H:%M:%S")
                + f"  ({translate_text('passes_export.azimuth_label')} {pass_.set_azimuth_deg:.1f}°)"
            )
            lines.append(
                f"{translate_text('passes.duration_label')}: {pass_.duration_seconds // 60} {translate_text('passes.min_short')} "
                f"{pass_.duration_seconds % 60} {translate_text('passes.sec_short')}"
            )
            lines.append("")

    content = "\n".join(lines) + "\n"

    filename = (
        "OrbitHub-Ueberfluege-meine-satelliten-"
        f"{datetime.now():%Y-%m-%d}.txt"
    )

    return PlainTextResponse(
        content,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{filename}"'
            ),
        },
    )


@app.get("/settings")
async def settings_page(request: Request):
    settings = load_observer_settings()

    horizon_segments_json = json.dumps(
        [asdict(segment) for segment in settings.horizon_segments]
    )
    radio_horizon_segments_json = json.dumps(
        [asdict(segment) for segment in settings.radio_horizon_segments]
    )

    return templates.TemplateResponse(
        name="settings.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "settings": settings,
            "horizon_segments_json": horizon_segments_json,
            "radio_horizon_segments_json": radio_horizon_segments_json,
            "saved": request.query_params.get("saved") == "1",
        },
    )


@app.post("/api/settings/update")
async def update_settings(request: Request) -> dict:
    payload = await request.json()

    def coerce_float(value: object, fallback: float) -> float:
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return fallback

    callsign = str(payload.get("callsign", "")).strip().upper() or "DL0AA"
    locator = str(payload.get("locator", "")).strip().upper()
    qth_name = str(payload.get("qth_name", "")).strip() or "QTH"

    time_display = str(payload.get("time_display", "local")).strip().lower()
    if time_display not in ("local", "utc"):
        time_display = "local"

    latitude_deg = None
    longitude_deg = None

    if payload.get("use_locator") and locator:
        try:
            latitude_deg, longitude_deg = locator_to_latlon(locator)
        except ValueError:
            latitude_deg = None
            longitude_deg = None

    if latitude_deg is None or longitude_deg is None:
        latitude_deg = coerce_float(payload.get("latitude_deg"), 52.45)
        longitude_deg = coerce_float(payload.get("longitude_deg"), 13.35)

    elevation_m = coerce_float(payload.get("elevation_m"), 0.0)

    default_minimum_elevation_deg = max(
        0.0,
        min(90.0, coerce_float(payload.get("default_minimum_elevation_deg"), 10.0)),
    )

    raw_tinygs_stations = payload.get("tinygs_stations") or []
    tinygs_stations = tuple(
        str(station).strip()
        for station in raw_tinygs_stations
        if isinstance(station, str) and str(station).strip()
    )

    def parse_segments(raw_segments) -> tuple:
        parsed = []
        for raw_segment in raw_segments or []:
            if not isinstance(raw_segment, dict):
                continue
            azimuth_from_deg = coerce_float(raw_segment.get("azimuth_from_deg"), 0.0) % 360.0
            azimuth_to_deg = coerce_float(raw_segment.get("azimuth_to_deg"), 0.0) % 360.0
            segment_minimum_elevation_deg = max(
                0.0,
                min(90.0, coerce_float(raw_segment.get("minimum_elevation_deg"), 0.0)),
            )
            parsed.append(
                HorizonSegment(
                    azimuth_from_deg=azimuth_from_deg,
                    azimuth_to_deg=azimuth_to_deg,
                    minimum_elevation_deg=segment_minimum_elevation_deg,
                )
            )
        return tuple(parsed)

    horizon_segments = list(parse_segments(payload.get("horizon_segments")))
    if "radio_horizon_segments" in payload:
        radio_horizon_segments = parse_segments(payload.get("radio_horizon_segments"))
    else:
        # Aeltere Clients senden kein Funk-Profil -> bestehendes behalten
        radio_horizon_segments = load_observer_settings().radio_horizon_segments

    settings = ObserverSettings(
        callsign=callsign,
        locator=locator or "JO62QG",
        qth_name=qth_name,
        latitude_deg=latitude_deg,
        longitude_deg=longitude_deg,
        elevation_m=elevation_m,
        default_minimum_elevation_deg=default_minimum_elevation_deg,
        horizon_segments=tuple(horizon_segments),
        time_display=time_display,
        tinygs_stations=tinygs_stations,
        radio_horizon_segments=radio_horizon_segments,
    )

    save_observer_settings(settings)

    # Horizont-Profile koennen sich geaendert haben -> Pass-Caches verwerfen
    _predict_cache.clear()
    _satellite_watchlist_pass_cache.clear()
    _watchlist_passes_cache["expires"] = 0.0
    _bright_entries_cache["expires"] = 0.0

    return {"ok": True}


@app.get("/satellites")
async def satellites_page(request: Request):
    parser = TLEParser()

    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )

    records = sorted(
        records,
        key=lambda record: display_satellite_name(
            record.name
        ).lower(),
    )

    satellite_alt_names = load_satnogs_alt_names(SATNOGS_ALIASES_FILE)

    return templates.TemplateResponse(
        name="satellites.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": (
                DASHBOARD_REFRESH_SECONDS
            ),
            "records": status["records"],
            "satellites": records,
            "satellite_alt_names": satellite_alt_names,
            "tle_source": status["source"] or translate_text("value.none"),
            "tle_updated_utc": status["updated_utc"],
        },
    )


@app.get("/new-satellites")
async def new_satellites_page(request: Request):
    await _get_all_tle_records()
    entries = [
        entry
        | {
            "number": catalog_number(entry["norad_id"]),
            "receivable": any(_active_rig_receives(d["hz"]) for d in entry["downlinks"]),
        }
        for entry in _new_satellites()
    ]
    favorite_norad_ids = {catalog_id(norad_id) for norad_id in load_favorite_norad_ids()}

    return templates.TemplateResponse(
        name="new_satellites.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": (
                DASHBOARD_REFRESH_SECONDS
            ),
            "new_satellites": entries,
            "max_age_days": NEW_SATELLITE_MAX_AGE_DAYS,
            "favorite_norad_ids": favorite_norad_ids,
        },
    )


@app.get("/sources")
async def sources_page(request: Request):
    settings = load_source_settings(
        SOURCE_SETTINGS_FILE
    )

    preferred_source_id = settings[
        "preferred_source_id"
    ]

    return templates.TemplateResponse(
        name="sources.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": (
                DASHBOARD_REFRESH_SECONDS
            ),
            "records": status["records"],
            "sources": [
                _localize_source(source)
                for source in get_all_sources()
                if source["id"] != "celestrak-www"
            ],
            "preferred_source_id": (
                preferred_source_id
            ),
            "active_source_id": (
                status["source_id"]
            ),
            "active_source": (
                status["source"] or translate_text("sources.none_label")
            ),
            "fallback_used": (
                status["fallback_used"]
            ),
            "fallback_reason": (
                status["fallback_reason"]
            ),
            "spacetrack_has_credentials": (
                has_spacetrack_credentials(
                    SPACETRACK_CREDENTIALS_FILE
                )
            ),
            "spacetrack_status": (
                request.query_params.get("spacetrack")
            ),
        },
    )


@app.post("/api/favorites/add")
async def add_favorite_satellite(request: Request) -> dict:
    payload = await request.json()

    norad_id = str(payload.get("norad_id", "")).strip()
    if not norad_id:
        raise HTTPException(
            status_code=400,
            detail="Keine NORAD-ID angegeben.",
        )

    favorites = add_favorite(catalog_id(norad_id))
    return {"ok": True, "favorites": favorites}


@app.post("/api/favorites/remove")
async def remove_favorite_satellite(request: Request) -> dict:
    payload = await request.json()

    norad_id = str(payload.get("norad_id", "")).strip()
    if not norad_id:
        raise HTTPException(
            status_code=400,
            detail="Keine NORAD-ID angegeben.",
        )

    favorites = remove_favorite(norad_id)
    return {"ok": True, "favorites": favorites}


@app.post("/api/watchlist/select")
async def select_watchlist_source(request: Request) -> dict:
    payload = await request.json()

    selection = str(payload.get("selection", "")).strip() or "favorites"
    if selection != "favorites":
        package_id = (
            selection.split(":", 1)[1]
            if selection.startswith("package:")
            else selection
        )
        if package_id not in PACKAGE_LABELS:
            raise HTTPException(
                status_code=400,
                detail="Unbekanntes Satelliten-Paket.",
            )
        selection = f"package:{package_id}"

    save_watchlist_selection(selection)
    return {"ok": True, "selection": selection}


@app.get("/api/favorites/panel-html")
async def favorites_panel_html(request: Request) -> HTMLResponse:
    parser = TLEParser()
    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )
    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )
    bright_entries, _ = await _get_cached_bright_entries(records, observer, predictor)
    html = templates.get_template("_favorites_panel.html").render(
        {
            "bright_entries": bright_entries,
            "observer_default_minimum_elevation": observer.default_minimum_elevation_deg,
        }
    )
    return HTMLResponse(content=html)


@app.post("/api/sources/add")
async def add_custom_source(
    request: Request,
) -> dict:
    payload = await request.json()

    name = str(
        payload.get("name", "")
    ).strip()

    source_url = str(
        payload.get("url", "")
    ).strip()

    source_type = str(
        payload.get("type", "tle")
    ).strip()

    description = str(
        payload.get("description", "")
    ).strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="Bitte einen Namen eingeben.",
        )

    if len(name) > 80:
        raise HTTPException(
            status_code=400,
            detail=(
                "Der Name darf höchstens "
                "80 Zeichen lang sein."
            ),
        )

    parsed_url = urlparse(source_url)

    if (
        parsed_url.scheme not in {"http", "https"}
        or not parsed_url.netloc
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "Bitte eine gültige HTTP- oder "
                "HTTPS-Adresse eingeben."
            ),
        )

    if source_type not in {
        "tle",
        "satnogs_json",
    }:
        raise HTTPException(
            status_code=400,
            detail="Unbekanntes Datenformat.",
        )

    source_id = re.sub(
        r"[^a-z0-9]+",
        "-",
        name.lower(),
    ).strip("-")

    if not source_id:
        raise HTTPException(
            status_code=400,
            detail=(
                "Aus dem Namen konnte keine "
                "gültige Kennung erzeugt werden."
            ),
        )

    source_id = f"custom-{source_id}"

    all_sources = get_all_sources()

    if find_source(all_sources, source_id):
        raise HTTPException(
            status_code=409,
            detail=(
                "Eine Quelle mit diesem Namen "
                "existiert bereits."
            ),
        )

    if any(
        source["url"].rstrip("/")
        == source_url.rstrip("/")
        for source in all_sources
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Diese Quellenadresse ist bereits "
                "eingetragen."
            ),
        )

    new_source = {
        "id": source_id,
        "name": name,
        "description": (
            description
            or "Benutzerdefinierte TLE-Quelle"
        ),
        "type": source_type,
        "url": source_url,
        "custom": True,
    }

    started = time.perf_counter()

    timeout = httpx.Timeout(
        45.0,
        connect=30.0,
    )

    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "OrbitHub/"
                    f"{VERSION}"
                )
            },
        ) as client:
            candidate_text = (
                await fetch_source_text(
                    client,
                    new_source,
                )
            )

        records = TLEParser().parse_text(
            candidate_text
        )

        if not records:
            raise ValueError(
                "Keine verwertbaren "
                "TLE-Datensätze gefunden."
            )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                "Die Quelle konnte nicht "
                "gespeichert werden: "
                f"{exc}"
            ),
        ) from exc

    try:
        source_manager.add_custom_source(
            new_source
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    duration_ms = round(
        (
            time.perf_counter()
            - started
        )
        * 1000
    )

    return {
        "ok": True,
        "source": new_source,
        "records": len(records),
        "duration_ms": duration_ms,
    }


@app.post("/api/sources/update")
async def update_custom_source(
    request: Request,
) -> dict:
    payload = await request.json()

    source_id = str(
        payload.get("source_id", "")
    ).strip()

    name = str(
        payload.get("name", "")
    ).strip()

    source_url = str(
        payload.get("url", "")
    ).strip()

    source_type = str(
        payload.get("type", "tle")
    ).strip()

    description = str(
        payload.get("description", "")
    ).strip()

    if not source_id:
        raise HTTPException(
            status_code=400,
            detail="Keine Quellenkennung angegeben.",
        )

    source = source_manager.get_source(
        source_id
    )

    if source is None:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte TLE-Quelle.",
        )

    if source_manager.is_builtin_source(
        source_id
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Eingebaute TLE-Quellen "
                "koennen nicht geaendert werden."
            ),
        )

    if not name:
        raise HTTPException(
            status_code=400,
            detail="Der Quellenname fehlt.",
        )

    if not source_url:
        raise HTTPException(
            status_code=400,
            detail="Die Quellenadresse fehlt.",
        )

    if source_type not in {
        "tle",
        "satnogs_json",
    }:
        raise HTTPException(
            status_code=400,
            detail="Unbekanntes Datenformat.",
        )

    updated_source = {
        "id": source_id,
        "name": name,
        "description": (
            description
            or "Benutzerdefinierte TLE-Quelle"
        ),
        "type": source_type,
        "url": source_url,
        "custom": True,
    }

    started = time.perf_counter()

    timeout = httpx.Timeout(
        45.0,
        connect=30.0,
    )

    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "OrbitHub/"
                    f"{VERSION}"
                )
            },
        ) as client:
            candidate_text = (
                await fetch_source_text(
                    client,
                    updated_source,
                )
            )

        records = TLEParser().parse_text(
            candidate_text
        )

        if not records:
            raise ValueError(
                "Keine verwertbaren "
                "TLE-Datensaetze gefunden."
            )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                "Die geaenderte Quelle konnte "
                "nicht gespeichert werden: "
                f"{exc}"
            ),
        ) from exc

    try:
        source_manager.update_custom_source(
            source_id,
            updated_source,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte eigene TLE-Quelle.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        ) from exc

    if source_id == status.get(
        "preferred_source_id"
    ):
        status["preferred_source"] = name

    duration_ms = round(
        (
            time.perf_counter()
            - started
        )
        * 1000
    )

    return {
        "ok": True,
        "source": updated_source,
        "records": len(records),
        "duration_ms": duration_ms,
    }


@app.post("/api/sources/delete")
async def delete_custom_source(
    request: Request,
) -> dict:
    payload = await request.json()

    source_id = str(
        payload.get("source_id", "")
    ).strip()

    if not source_id:
        raise HTTPException(
            status_code=400,
            detail="Keine Quellenkennung angegeben.",
        )

    source = source_manager.get_source(
        source_id
    )

    if source is None:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte TLE-Quelle.",
        )

    if source_manager.is_builtin_source(
        source_id
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Eingebaute TLE-Quellen "
                "koennen nicht geloescht werden."
            ),
        )

    if source_id == status.get(
        "preferred_source_id"
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Die bevorzugte TLE-Quelle "
                "kann nicht geloescht werden. "
                "Waehle zuerst eine andere Quelle."
            ),
        )

    try:
        source_manager.delete_custom_source(
            source_id
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte eigene TLE-Quelle.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        ) from exc

    return {
        "ok": True,
        "source_id": source_id,
        "source_name": source["name"],
    }


@app.post("/api/sources/select")
async def select_source(
    request: Request,
) -> dict:
    payload = await request.json()
    source_id = str(
        payload.get("source_id", "")
    ).strip()

    source = find_source(
        get_all_sources(),
        source_id,
    )

    if source is None:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte TLE-Quelle.",
        )

    save_preferred_source(
        SOURCE_SETTINGS_FILE,
        source_id,
    )

    status["preferred_source"] = (
        source["name"]
    )

    status["preferred_source_id"] = (
        source_id
    )

    return {
        "ok": True,
        "preferred_source_id": source_id,
        "preferred_source": source["name"],
    }


@app.post("/api/sources/test")
async def test_source(
    request: Request,
) -> dict:
    payload = await request.json()
    source_id = str(
        payload.get("source_id", "")
    ).strip()

    source = find_source(
        get_all_sources(),
        source_id,
    )

    if source is None:
        raise HTTPException(
            status_code=404,
            detail="Unbekannte TLE-Quelle.",
        )

    spacetrack_credentials = load_spacetrack_credentials(
        SPACETRACK_CREDENTIALS_FILE
    )

    started = time.perf_counter()

    timeout = httpx.Timeout(
        45.0,
        connect=30.0,
    )

    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "OrbitHub/"
                    f"{VERSION}"
                )
            },
        ) as client:
            candidate_text = (
                await fetch_source_text(
                    client,
                    source,
                    spacetrack_credentials=spacetrack_credentials,
                )
            )

        records = TLEParser().parse_text(
            candidate_text
        )

        duration_ms = round(
            (
                time.perf_counter()
                - started
            )
            * 1000
        )

        return {
            "ok": True,
            "source_id": source_id,
            "source": source["name"],
            "records": len(records),
            "duration_ms": duration_ms,
        }

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                "Quellentest fehlgeschlagen: "
                f"{exc}"
            ),
        ) from exc


@app.post("/api/sources/spacetrack/credentials")
async def save_spacetrack_credentials_route(
    request: Request,
) -> RedirectResponse:
    form = await request.form()
    identity = str(form.get("identity", "")).strip()
    password = str(form.get("password", "")).strip()

    if not identity or not password:
        return RedirectResponse(
            url="/sources?spacetrack=error",
            status_code=303,
        )

    save_spacetrack_credentials(
        SPACETRACK_CREDENTIALS_FILE,
        identity,
        password,
    )

    return RedirectResponse(
        url="/sources?spacetrack=saved",
        status_code=303,
    )


@app.post("/api/sources/spacetrack/credentials/delete")
async def delete_spacetrack_credentials_route() -> (
    RedirectResponse
):
    delete_spacetrack_credentials(
        SPACETRACK_CREDENTIALS_FILE
    )

    return RedirectResponse(
        url="/sources?spacetrack=deleted",
        status_code=303,
    )


@app.post("/api/sources/refresh")
async def update_selected_source() -> dict:
    await update_tle()
    return status


@app.get("/about")
async def about_page(request: Request):
    settings = load_observer_settings()

    return templates.TemplateResponse(
        name="about.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "observer_name": settings.qth_name,
            "observer_locator": settings.locator,
        },
    )


@app.get("/support")
async def support_page(request: Request):
    settings = load_observer_settings()

    return templates.TemplateResponse(
        name="support.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "observer_name": settings.qth_name,
            "observer_locator": settings.locator,
        },
    )


@app.get("/info")
async def info_page(request: Request):
    return templates.TemplateResponse(
        name="info.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
                "version": VERSION,
                "codename": CODENAME,
        },
    )


_GERMAN_MONTHS = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

_ENGLISH_MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def format_history_date(date_str: str) -> str:
    """Formatiert YYYY-MM-DD als deutsches Datum, z. B. 25. Juli 2026."""
    try:
        year, month, day = date_str.split("-")
        if get_current_lang() == "en":
            return f"{_ENGLISH_MONTHS[int(month) - 1]} {int(day)}, {year}"
        return f"{int(day)}. {_GERMAN_MONTHS[int(month) - 1]} {year}"
    except (ValueError, IndexError):
        return date_str


def load_history_entries() -> list[dict]:
    """Lädt die Änderungshistorie aus data/history.json (neueste zuerst)."""
    if not HISTORY_FILE.exists():
        return []
    try:
        raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return raw if isinstance(raw, list) else []


async def _build_bright_entries(records, observer, predictor):
    # Baut die Favoriten-Liste (naechster sichtbarer Durchgang je gemerktem Satellit).
    # Wird sowohl von /map als auch von /visibility verwendet.
    favorite_norad_ids = load_favorite_norad_ids()
    records_by_norad_id = {record.norad_id: record for record in records}
    bright_records = [
        records_by_norad_id[norad_id]
        for norad_id in favorite_norad_ids
        if norad_id in records_by_norad_id
    ]

    bright_entries = []
    upcoming_visible_passes = []
    for record in bright_records:
        candidate_passes = await _predict_async(predictor, 
            record,
            hours=168,
            minimum_elevation_deg=(
                observer.default_minimum_elevation_deg
            ),
            observer_settings=observer,
        )

        next_visible = None
        for candidate in candidate_passes:
            result = assess_visibility(
                record,
                observer.latitude_deg,
                observer.longitude_deg,
                observer.elevation_m,
                candidate.culmination_time,
            )
            if result.visible:
                visible_entry = {
                    "record": record,
                    "pass": candidate,
                    "visibility": result,
                }
                if next_visible is None:
                    next_visible = visible_entry
                upcoming_visible_passes.append(visible_entry)

        bright_entries.append(
            {
                "record": record,
                "next_visible": next_visible,
            }
        )

    upcoming_visible_passes.sort(key=lambda entry: entry["pass"].rise_time)
    return bright_entries, upcoming_visible_passes


_bright_entries_cache: dict = {"key": None, "expires": 0.0, "value": None}
_BRIGHT_ENTRIES_CACHE_TTL_SECONDS = 900


async def _get_cached_bright_entries(records, observer, predictor):
    """Wie _build_bright_entries, aber mit kurzem Cache.

    Die Vorhersage ueber 168 Stunden ist auf schwacher Hardware (Raspberry Pi)
    spuerbar langsam (mehrere Sekunden je Favorit). Damit Karte, Ueberfluege
    und Visuell nicht bei jedem Laden neu rechnen, wird das Ergebnis kurz
    zwischengespeichert. Aendert sich die Favoritenliste (z. B. durch Klick
    auf der Karte), wird sofort neu gerechnet, da sich der Cache-Key aendert.
    """
    import time as _time

    favorite_ids = tuple(load_favorite_norad_ids())
    now = _time.time()
    cached = _bright_entries_cache
    if cached["key"] == favorite_ids and cached["expires"] > now:
        return cached["value"]

    value = await _build_bright_entries(records, observer, predictor)
    cached["key"] = favorite_ids
    cached["expires"] = now + _BRIGHT_ENTRIES_CACHE_TTL_SECONDS
    cached["value"] = value
    return value


@app.get("/map")
async def map_page(request: Request, selection: str = ""):
    parser = TLEParser()

    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )

    records = sorted(
        records,
        key=lambda record: display_satellite_name(
            record.name,
        ).lower(),
    )

    watchlist_selection = selection or load_watchlist_selection()
    preselect_norad_ids: set[str] = set()
    preselect_label = None
    if watchlist_selection.startswith("package:"):
        package_id = watchlist_selection.split(":", 1)[1]
        preselect_norad_ids = set(load_package_norad_ids(package_id))
        preselect_label = PACKAGE_LABELS.get(package_id, package_id)
    if not preselect_norad_ids:
        watchlist_selection = "favorites"
        preselect_norad_ids = set(load_favorite_norad_ids())
        preselect_label = translate_text("map.my_favorites_label")

    preselect_indices = [
        index
        for index, record in enumerate(records)
        if record.norad_id in preselect_norad_ids
    ]

    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )
    bright_entries, _ = await _get_cached_bright_entries(records, observer, predictor)

    return templates.TemplateResponse(
        name="map.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "satellites": records,
            "observer_name": observer.qth_name,
            "observer_locator": observer.locator,
            "observer_latitude_deg": observer.latitude_deg,
            "observer_longitude_deg": observer.longitude_deg,
            "tle_generated": format_tle_file_time(),
            "bright_entries": bright_entries,
            "observer_default_minimum_elevation": observer.default_minimum_elevation_deg,
            "preselect_indices": preselect_indices,
            "preselect_label": preselect_label,
            "watchlist_selection": watchlist_selection,
            "available_packages": PACKAGE_LABELS,
            "favorites_count": len(load_favorite_norad_ids()),
            "package_counts": {
                package_id: len(load_package_norad_ids(package_id))
                for package_id in PACKAGE_LABELS
            },
        },
    )


@app.get("/api/satellites/positions")
async def satellite_positions(indices: str = "") -> dict:
    """Liefert die aktuelle Position (Subpunkt) fuer ausgewaehlte Satelliten.

    Die Auswahl erfolgt ueber den Index in der (alphabetisch sortierten)
    Satellitenliste, nicht ueber die NORAD-ID: Manche Kataloge enthalten
    mehrere Eintraege (z. B. verschiedene ISS-Module) mit derselben
    NORAD-ID, die sich sonst nicht eindeutig auseinanderhalten liessen.
    """
    requested_indices: set[int] = set()
    for value in indices.split(","):
        value = value.strip()
        if not value:
            continue
        try:
            requested_indices.add(int(value))
        except ValueError:
            continue

    if not requested_indices:
        return {"positions": []}

    parser = TLEParser()
    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )
    records = sorted(
        records,
        key=lambda record: display_satellite_name(
            record.name,
        ).lower(),
    )

    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )

    positions = []
    for index in sorted(requested_indices):
        if index < 0 or index >= len(records):
            continue

        record = records[index]
        position = predictor.current_position(record)
        positions.append(
            {
                "id": index,
                "norad_id": record.norad_id,
                "name": display_satellite_name(record.name),
                **position,
            }
        )

    return {"positions": positions}


@app.get("/api/satellites/track")
async def satellite_track(
    index: int,
    minutes_back: float = 15.0,
    minutes_forward: float = 45.0,
) -> dict:
    """Liefert die Bodenspur (Ground-Track) eines Satelliten fuer die Kartenansicht."""
    parser = TLEParser()
    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )
    records = sorted(
        records,
        key=lambda record: display_satellite_name(
            record.name,
        ).lower(),
    )

    if index < 0 or index >= len(records):
        return {"track": []}

    record = records[index]
    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )

    track_points = predictor.ground_track(
        record,
        minutes_back=minutes_back,
        minutes_forward=minutes_forward,
    )

    return {
        "track": [
            {
                "timestamp": point.timestamp.isoformat(),
                "lat_deg": point.lat_deg,
                "lon_deg": point.lon_deg,
            }
            for point in track_points
        ],
    }


def _resolve_record(norad_id: str | None, records_by_norad_id: dict):
    """Findet die Bahndaten zu einer NORAD-Nummer - auch fuer neue Satelliten.

    Feste Reihenfolge fuer neue/unbekannte Satelliten:
    1. Haupt-TLE-Katalog (z. B. Space-Track)
    2. vorlaeufige SatNOGS-Nummer (98xxx) -> echte NORAD-Nummer (norad_follow_id)
    3. Ersatz-Bahndaten von SatNOGS (fuer echte oder vorlaeufige Nummer,
       nur wenn nicht aelter als 30 Tage)
    """
    if not norad_id:
        return None
    norad_id = str(norad_id).strip()
    norad_id = catalog_id(norad_id.lstrip("0") or norad_id)
    record = records_by_norad_id.get(norad_id)
    if record is not None:
        return record
    follow = amsat_status.resolve_follow_id(norad_id, load_satnogs_follow_ids(SATNOGS_ALIASES_FILE))
    if follow and follow != norad_id and follow in records_by_norad_id:
        return records_by_norad_id[follow]
    for candidate in dict.fromkeys((follow, norad_id)):
        record = satnogs_record(candidate, SATNOGS_TLE_FILE)
        if record is not None:
            # SatNOGS-TLEs heissen oft nur "OBJECT E" - Satellitennamen voranstellen
            name = load_satnogs_aliases(SATNOGS_ALIASES_FILE).get(candidate)
            if name and name.upper() not in record.name.upper():
                record = TLERecord(
                    name=f"{name} ({record.name})", line1=record.line1, line2=record.line2
                )
            return record
    return None


def _transponders_for(norad_id: str | None, all_transponders: dict) -> list:
    """SatNOGS-Transponder eines Satelliten - inklusive derer, die SatNOGS noch
    unter einer vorlaeufigen Nummer (98xxx) fuehrt, die per norad_follow_id auf
    diese NORAD-Nummer zeigt (z. B. Marina 98293 -> 69920)."""
    if not norad_id:
        return []
    norad_id = catalog_id(norad_id)
    result = list(all_transponders.get(norad_id, []))
    for temp_id, real_id in load_satnogs_follow_ids(SATNOGS_ALIASES_FILE).items():
        if real_id == norad_id:
            result.extend(all_transponders.get(temp_id, []))
    return result


_RIG_MIN_HZ = 30_000          # IC-705 Empfangsbereich: 30 kHz ...
_RIG_MAX_HZ = 470_000_000     # ... bis 470 MHz


def _parse_mhz_to_hz(value: object, label: str, *, required: bool) -> int | None:
    """Liest eine MHz-Angabe ("145.800" oder "145,800") und liefert Hz."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        if required:
            raise HTTPException(status_code=400, detail=f"Bitte {label} angeben.")
        return None
    try:
        hz = round(float(text) * 1_000_000)
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"{label}: „{text}“ ist keine gültige Frequenz in MHz."
        ) from None
    if not _RIG_MIN_HZ <= hz <= _RIG_MAX_HZ:
        raise HTTPException(
            status_code=400,
            detail=f"{label} {hz / 1e6:.4f} MHz liegt außerhalb des IC-705-Bereichs (0,03–470 MHz).",
        )
    return hz


def _manual_rig_transponder(payload: dict) -> dict:
    """Baut aus einer manuellen Frequenzeingabe ein Transponder-Dict fuer die Doppler-Verfolgung."""
    downlink_hz = _parse_mhz_to_hz(
        payload.get("manual_downlink_mhz"), "RX-Frequenz (Downlink)", required=True
    )
    uplink_hz = _parse_mhz_to_hz(
        payload.get("manual_uplink_mhz"), "TX-Frequenz (Uplink)", required=False
    )
    return {
        "uuid": "__manual__",
        "description": "Manuelle Frequenz",
        "mode": "FM",
        "downlink_low": downlink_hz,
        "downlink_high": None,
        "uplink_low": uplink_hz,
        "uplink_high": None,
        "invert": False,
        "manual": True,
    }


@app.post("/api/rig/tracking/start")
async def start_rig_tracking(request: Request) -> dict:
    """Startet die Doppler-korrigierte IC-705-Verfolgung fuer einen Satelliten."""
    payload = await request.json()
    norad_id = str(payload.get("norad_id", "")).strip()
    if not norad_id:
        raise HTTPException(
            status_code=400,
            detail="Keine NORAD-ID angegeben.",
        )

    records = await _get_all_tle_records()
    records_by_norad_id = {record.norad_id: record for record in records}
    record = _resolve_record(norad_id, records_by_norad_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Satellit mit NORAD-ID {norad_id} nicht gefunden.",
        )

    all_transponders = load_transponders(SATNOGS_TRANSMITTERS_FILE)
    candidates = _transponders_for(norad_id, all_transponders)
    transponder_uuid = str(payload.get("transponder_uuid", "")).strip()
    transponder = None
    if transponder_uuid == "__manual__":
        transponder = _manual_rig_transponder(payload)
    elif transponder_uuid:
        transponder = next(
            (t for t in candidates if t.get("uuid") == transponder_uuid), None
        )
    if transponder is None:
        transponder = best_downlink_transponder(candidates)
    if transponder is None:
        raise HTTPException(
            status_code=404,
            detail=f"Kein aktiver Downlink-Transponder fuer NORAD-ID {norad_id} gefunden.",
        )

    mode_override = str(payload.get("mode_override", "")).strip().upper()
    if mode_override:
        transponder = {**transponder, "mode": mode_override}

    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )
    satellite = EarthSatellite(
        record.line1,
        record.line2,
        record.name,
        predictor.timescale,
    )

    # Manuelles Tracking hat Vorrang vor der automatischen Live-Beobachtung
    live_observer.stop(stop_tracking=False)
    relais_scanner.stop("Doppler-Verfolgung gestartet")
    await digimode.stop_quietly()
    tracking_session.start(
        norad_id=norad_id,
        satellite=satellite,
        observer=predictor.observer,
        timescale=predictor.timescale,
        transponder=transponder,
    )
    return {"ok": True, "status": asdict(tracking_session.status)}


@app.post("/api/rig/tracking/stop")
async def stop_rig_tracking() -> dict:
    """Stoppt eine laufende Doppler-Tracking-Sitzung (und die Live-Beobachtung)."""
    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    return {"ok": True, "status": asdict(tracking_session.status)}


@app.post("/api/rig/tracking/mode")
async def change_rig_tracking_mode(request: Request) -> dict:
    """Betriebsart waehrend des Trackings umstellen (Doppler laeuft weiter)."""
    payload = await request.json()
    mode = str(payload.get("mode", "")).strip()
    if not mode:
        raise HTTPException(status_code=400, detail="Keine Betriebsart angegeben.")
    if not tracking_session.status.active:
        # Ohne Doppler direkt am Funkgeraet umstellen
        rig_mode, _note = rig_mode_for(mode)
        try:
            await asyncio.to_thread(rig_control.set_mode, rig_mode)
        except RigControlError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, "rig_mode": rig_mode, "status": asdict(tracking_session.status)}
    rig_mode = tracking_session.change_mode(mode)
    return {"ok": True, "rig_mode": rig_mode, "status": asdict(tracking_session.status)}


@app.post("/api/rig/tracking/offset")
async def change_rig_tracking_offset(request: Request) -> dict:
    """VFO-Versatz der laufenden Verfolgung setzen - 0 = zurueck auf die
    eingestellte Satellitenfrequenz (Doppler laeuft weiter)."""
    payload = await request.json()
    try:
        offset_hz = float(payload.get("offset_hz", 0) or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Versatz ungültig.")
    if abs(offset_hz) > 300_000:
        raise HTTPException(status_code=400, detail="Versatz zu groß (max. ±300 kHz).")
    if not tracking_session.status.active:
        raise HTTPException(status_code=409, detail="Doppler-Verfolgung läuft nicht.")
    tracking_session.set_offset(offset_hz)
    return {"ok": True, "status": asdict(tracking_session.status)}


@app.get("/api/rig/tracking/sky")
async def rig_tracking_sky() -> dict:
    """Himmelsposition des gerade verfolgten Satelliten + Bahn des aktuellen
    (oder unmittelbar folgenden) Ueberflugs fuer den Polarplot auf /ic705."""
    context = tracking_session.sky_context
    if context is None:
        return {"active": False}
    satellite, observer, timescale = context
    settings = load_observer_settings().for_radio()

    def _compute() -> dict:
        from math import cos, radians, sin

        now = datetime.now(timezone.utc)
        step = 15
        times = [now.timestamp() + s for s in range(-20 * 60, 25 * 60 + 1, step)]
        t = timescale.from_datetimes([datetime.fromtimestamp(x, timezone.utc) for x in times])
        alt, az, _ = (satellite - observer).at(t).altaz()
        els, azs = alt.degrees, az.degrees
        now_index = 20 * 60 // step
        # zusammenhaengendes Stueck ueber dem Horizont um "jetzt" (oder das naechste)
        start = now_index
        if els[start] < 0:
            while start < len(els) and els[start] < 0:
                start += 1
        track = []
        if start < len(els):
            first = start
            while first > 0 and els[first - 1] >= 0:
                first -= 1
            last = start
            while last < len(els) - 1 and els[last + 1] >= 0:
                last += 1
            for i in range(first, last + 1):
                r = 90 * (90 - max(els[i], 0)) / 90
                track.append(
                    {
                        "t": datetime.fromtimestamp(times[i], timezone.utc).isoformat(),
                        "x": round(100 + r * sin(radians(azs[i])), 2),
                        "y": round(100 - r * cos(radians(azs[i])), 2),
                        "el": round(float(els[i]), 1),
                    }
                )
        el_now, az_now = float(els[now_index]), float(azs[now_index])
        r_now = 90 * (90 - max(el_now, 0)) / 90
        return {
            "active": True,
            "norad_id": tracking_session.status.norad_id,
            "name": tracking_session.status.satellite_name,
            "el": round(el_now, 1),
            "az": round(az_now, 1),
            "x": round(100 + r_now * sin(radians(az_now)), 2),
            "y": round(100 - r_now * cos(radians(az_now)), 2),
            "above_horizon": el_now >= 0,
            "min_el": round(settings.minimum_elevation_at(az_now), 1),
            "track": track,
        }

    return await asyncio.to_thread(_compute)


@app.get("/api/rig/tracking/status")
async def rig_tracking_status() -> dict:
    """Liefert den aktuellen Status der Doppler-Tracking-Sitzung."""
    return {"status": asdict(tracking_session.status)}


@app.get("/api/rig/status")
async def rig_status() -> dict:
    """Prueft, ob rigctld (kappanhang/IC-705) aktuell erreichbar ist."""
    reachable = await asyncio.to_thread(rig_control.is_reachable)
    return {"reachable": reachable}


@app.get("/api/rig/state")
async def rig_state() -> dict:
    """Aktuelle VFO-Frequenz und Betriebsart des IC-705 (fuer die Live-Anzeige auf /ic705)."""

    def _read() -> dict:
        try:
            frequency_hz = rig_control.get_frequency()
            mode, passband_hz = rig_control.get_mode()
        except RigControlError as exc:
            return {"reachable": False, "error": str(exc)}
        return {
            "reachable": True,
            "frequency_hz": frequency_hz,
            "mode": mode,
            "passband_hz": passband_hz,
        }

    return await asyncio.to_thread(_read)


_RELAIS_FILE = Path(__file__).resolve().parent / "data" / "relais_berlin.json"


def _load_relais_data(force: bool = False) -> dict:
    """Relaisliste um den eigenen Locator (relais.dl3el.de, taeglich), sonst die
    mitgelieferte Berliner Liste als Rueckfall."""
    data = relais_dl3el.load_relais(load_observer_settings().locator, force=force)
    if data and data.get("relais"):
        return data
    try:
        fallback = json.loads(_RELAIS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"Relaisliste nicht lesbar: {exc}") from exc
    fallback.setdefault("source", "mitgelieferte Liste Berlin + Umland")
    return fallback


@app.get("/api/rig/relais")
async def rig_relais_list(refresh: bool = False) -> dict:
    """FM-Relais rund um den eigenen QTH-Locator fuer den Relaisbetrieb."""
    return await asyncio.to_thread(_load_relais_data, refresh)


@app.post("/api/rig/scan/start")
async def rig_scan_start(request: Request) -> dict:
    """Startet den Relais-Scan durch die Speicherliste (optional nur ein Band)."""
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    band = str(payload.get("band") or "all")
    relais = (await asyncio.to_thread(_load_relais_data)).get("relais", [])
    if band != "all":
        relais = [r for r in relais if r.get("band") == band]
    try:
        max_km = float(payload.get("max_km") or 0)
    except (TypeError, ValueError):
        max_km = 0
    if max_km > 0:
        relais = [r for r in relais if r.get("dist_km") is not None and float(r["dist_km"]) <= max_km]
    if not relais:
        raise HTTPException(status_code=400, detail="Keine Relais für diese Auswahl.")
    # Mehrere Relais auf derselben Frequenz nur einmal abhoeren (das naechste
    # zaehlt) - sonst haelt der Scan auf einem Signal mehrfach hintereinander an.
    by_freq: dict[int, dict] = {}
    for r in sorted(relais, key=lambda r: float(r["dist_km"]) if r.get("dist_km") is not None else 1e9):
        by_freq.setdefault(round(float(r.get("rx_mhz") or 0) * 1e4), r)
    relais = sorted(by_freq.values(), key=lambda r: float(r.get("rx_mhz") or 0))

    def _meter() -> dict:
        return rig_control.get_meter()

    try:
        meter = await asyncio.to_thread(_meter)
    except RigControlError as exc:
        raise HTTPException(status_code=502, detail=f"IC-705 nicht erreichbar: {exc}") from exc
    # Offene Sperre bei Stufe > 0 kann auch ein echtes Signal auf der gerade
    # eingestellten Frequenz sein (z. B. laufendes QSO) - dann trotzdem scannen.
    sql_raw = meter.get("sql_raw", 0)
    if sql_raw == 0 or (meter.get("sql_open") and meter.get("s_raw", 0) < 40):
        raise HTTPException(
            status_code=409,
            detail="Rauschsperre ist offen – der Scan würde auf jedem Relais anhalten. "
            "Bitte die Rauschsperre (SQL) erst so weit schließen, dass das Rauschen weg ist.",
        )
    await digimode.stop_quietly()
    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    relais_scanner.start(relais, band)
    return {"ok": True, "status": relais_scanner.status_dict()}


@app.post("/api/rig/scan/{action}")
async def rig_scan_action(action: str) -> dict:
    """Relais-Scan steuern: stop | hold (auf dem Relais bleiben) | skip (weiter)."""
    if action == "stop":
        relais_scanner.stop("beendet")
    elif action == "hold":
        if not relais_scanner.hold():
            raise HTTPException(status_code=409, detail="Scan läuft nicht.")
        for _ in range(30):  # bis zu 3 s auf das Einstellen warten
            if not relais_scanner.active:
                break
            await asyncio.sleep(0.1)
    elif action == "skip":
        if not relais_scanner.skip():
            raise HTTPException(status_code=409, detail="Scan läuft nicht.")
    else:
        raise HTTPException(status_code=404, detail="Unbekannte Aktion.")
    return {"ok": True, "status": relais_scanner.status_dict()}


@app.get("/api/rig/scan/status")
async def rig_scan_status() -> dict:
    return {"status": relais_scanner.status_dict()}


@app.get("/api/rig/vfo")
async def rig_vfo_state() -> dict:
    """Handbetrieb: Frequenz, Modus und Relais-Einstellungen des IC-705."""

    def _read() -> dict:
        try:
            frequency_hz = rig_control.get_frequency()
            mode, _passband = rig_control.get_mode()
        except RigControlError as exc:
            return {"reachable": False, "error": str(exc)}
        result = {"reachable": True, "frequency_hz": frequency_hz, "mode": mode}
        try:
            result["repeater"] = rig_control.get_repeater()
        except RigControlError as exc:
            result["repeater_error"] = str(exc)
        return result

    return await asyncio.to_thread(_read)


@app.post("/api/rig/vfo")
async def rig_vfo_set(request: Request) -> dict:
    """Handbetrieb ohne Satellit: Frequenz/Modus/Ablage/CTCSS direkt einstellen.
    Beendet dafuer Doppler-Tracking und Live-Beobachtung, damit nichts
    ueberschrieben wird."""
    payload = await request.json()
    frequency_hz = _parse_mhz_to_hz(payload.get("freq_mhz"), "Frequenz", required=True)
    mode = str(payload.get("mode") or "").strip().upper()
    shift = str(payload.get("shift") or "0").strip()
    if shift not in ("+", "-", "0"):
        raise HTTPException(status_code=400, detail="Ablage muss +, - oder 0 sein.")
    offset_hz = None
    if shift != "0":
        try:
            offset_hz = round(float(str(payload.get("offset_khz", "")).replace(",", ".")) * 1000)
        except ValueError:
            raise HTTPException(status_code=400, detail="Ablage-Offset (kHz) fehlt oder ist ungültig.")
        if not 0 < offset_hz <= 99_999_900:
            raise HTTPException(status_code=400, detail="Ablage-Offset außerhalb des gültigen Bereichs.")
        tx_hz = frequency_hz + offset_hz if shift == "+" else frequency_hz - offset_hz
        _parse_mhz_to_hz(tx_hz / 1e6, "Sendefrequenz (mit Ablage)", required=True)
    tone_mode = str(payload.get("tone_mode") or "off").strip().lower()
    if tone_mode not in ("off", "tone", "tsql"):
        raise HTTPException(status_code=400, detail="Tonbetrieb muss off, tone oder tsql sein.")
    tone_tenths = None
    if tone_mode != "off":
        try:
            tone_tenths = round(float(str(payload.get("tone_hz", "")).replace(",", ".")) * 10)
        except ValueError:
            raise HTTPException(status_code=400, detail="CTCSS-Ton fehlt oder ist ungültig.")
        if not 670 <= tone_tenths <= 2541:
            raise HTTPException(status_code=400, detail="CTCSS-Ton muss zwischen 67,0 und 254,1 Hz liegen.")

    # Handbetrieb hat Vorrang: Doppler/Live-Beobachtung/Scan beenden
    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    relais_scanner.stop("von Hand eingestellt")
    await digimode.stop_quietly()

    def _apply() -> dict:
        if mode:
            rig_mode, _note = rig_mode_for(mode)
            rig_control.set_mode(rig_mode)
        rig_control.set_frequency(frequency_hz)
        repeater_error = None
        try:
            rig_control.set_repeater(shift, offset_hz, tone_mode, tone_tenths)
        except RigControlError as exc:
            if shift != "0" or tone_mode != "off":
                raise
            repeater_error = str(exc)  # simplex ohne Ton geht auch ohne Erweiterung
        # kappanhang aktualisiert seinen Frequenz-Zwischenspeicher verzoegert
        actual_hz = rig_control.get_frequency()
        for _ in range(8):
            if abs(actual_hz - frequency_hz) < 10:
                break
            time.sleep(0.25)
            actual_hz = rig_control.get_frequency()
        result = {
            "frequency_hz": actual_hz,
            "mode": rig_control.get_mode()[0],
        }
        if repeater_error:
            result["repeater_error"] = repeater_error
        else:
            try:
                result["repeater"] = rig_control.get_repeater()
            except RigControlError as exc:
                result["repeater_error"] = str(exc)
        return result

    try:
        result = await asyncio.to_thread(_apply)
    except RigControlError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.get("/api/rig/meter")
async def rig_meter() -> dict:
    """S-Meter, Rauschsperren-Stellung und ob die Sperre gerade offen ist."""

    def _read() -> dict:
        try:
            return {"ok": True, **rig_control.get_meter()}
        except RigControlError as exc:
            return {"ok": False, "error": str(exc)}

    return await asyncio.to_thread(_read)


@app.post("/api/rig/squelch")
async def rig_squelch(request: Request) -> dict:
    """Setzt die Rauschsperre des IC-705 (raw 0..255, 0 = offen)."""
    payload = await request.json()
    try:
        raw = int(payload.get("raw"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="raw 0..255 erwartet")
    try:
        await asyncio.to_thread(rig_control.set_squelch_raw, raw)
    except RigControlError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "raw": max(0, min(255, raw))}


@app.get("/ic705")
async def ic705_page(request: Request, satellite: str | None = None):
    """Eigene Seite fuer die IC-705-Steuerung (Doppler-Tracking, Transponder, Ton)."""
    records = await _get_all_tle_records()
    records_by_norad_id = {record.norad_id: record for record in records}

    favorite_ids: list[str] = []
    for norad_id in load_favorite_norad_ids():
        normalized = norad_id.lstrip("0") or norad_id
        if normalized in records_by_norad_id and normalized not in favorite_ids:
            favorite_ids.append(normalized)
    favorite_records = [records_by_norad_id[n] for n in favorite_ids]

    satellite_not_found = None
    selected_record = None
    if satellite:
        wanted = satellite.strip().lstrip("0") or satellite.strip()
        selected_record = _resolve_record(wanted, records_by_norad_id)
        if selected_record is None:
            satellite_not_found = satellite.strip()
    # Ohne Auswahl folgt die Seite dem gerade verfolgten Satelliten (Live-
    # Beobachtung oder Tracking) - kein fest voreingestellter Satellit mehr.
    if selected_record is None and not satellite and tracking_session.status.active:
        tracked = tracking_session.status.norad_id
        if tracked:
            selected_record = _resolve_record(str(tracked), records_by_norad_id)

    passes = []
    observer = load_observer_settings().for_radio()
    if selected_record is not None:
        predictor = PassPredictor(
            latitude_deg=observer.latitude_deg,
            longitude_deg=observer.longitude_deg,
            elevation_m=observer.elevation_m,
        )
        # 30 min zurueck rechnen, damit ein gerade laufender Ueberflug (Aufgang
        # schon vorbei) nicht fehlt; auf 10 min gerundet fuer den Cache
        from datetime import timedelta
        ref = datetime.now(timezone.utc) - timedelta(minutes=30)
        ref = ref.replace(minute=ref.minute - ref.minute % 10, second=0, microsecond=0)
        passes = await _predict_async(
            predictor,
            selected_record,
            hours=25,
            minimum_elevation_deg=observer.default_minimum_elevation_deg,
            observer_settings=observer,
            start_time=ref,
        )

    now_utc = datetime.now(timezone.utc)
    passes = [p for p in passes if p.set_time > now_utc]
    next_pass = passes[0] if passes else None

    # Funk-Horizont als Schatten im Polarplot (wie auf /passes)
    horizon_shadow_segments = [
        {"d": path}
        for path in (
            _horizon_shadow_path(
                segment.azimuth_from_deg,
                segment.azimuth_to_deg,
                max(
                    segment.minimum_elevation_deg,
                    observer.default_minimum_elevation_deg,
                ),
            )
            for segment in observer.horizon_segments
        )
        if path is not None
    ]

    passes_json = [
        {
            "rise": p.rise_time.isoformat(),
            "culmination": p.culmination_time.isoformat(),
            "set": p.set_time.isoformat(),
            "max_el": round(p.max_elevation_deg, 1),
            "rise_az": round(p.rise_azimuth_deg, 1),
            "set_az": round(p.set_azimuth_deg, 1),
            "duration": p.duration_seconds,
            "track": [
                {
                    "t": tp.timestamp.isoformat(),
                    "x": tp.polar_x,
                    "y": tp.polar_y,
                    "el": round(tp.elevation_deg, 1),
                    "az": round(tp.azimuth_deg, 1),
                }
                for tp in p.track_points
            ],
        }
        for p in passes
    ]

    return templates.TemplateResponse(
        name="ic705.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "selected_satellite": selected_record,
            "favorite_records": favorite_records,
            "favorite_ids": favorite_ids,
            "satellite_not_found": satellite_not_found,
            "passes": passes,
            "next_pass": next_pass,
            "passes_json": passes_json,
            "horizon_shadow_segments": horizon_shadow_segments,
        },
    )


# ------------------------------------------------- Digitale Betriebsarten ---

@app.get("/relais")
async def relais_page(request: Request):
    """Relaisbetrieb: FM-Relais-Liste, Handbetrieb (Ablage/Ton) und Relais-Scan."""
    return templates.TemplateResponse(
        name="relais.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
        },
    )


@app.get("/digital")
async def digital_page(request: Request):
    """FT8 / FT4 / WSPR mit dem aktiven Funkgeraet (Digimode-Dienst auf dem Host)."""
    from app.services import rigs as _rigs
    rig = _rigs.active_profile()
    observer = load_observer_settings()
    return templates.TemplateResponse(
        name="digital.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "bands": digimode.BANDS,
            "rig_id": rig["id"],
            "rig_bands": rig["bands"],
            "callsign": observer.callsign,
            "locator": observer.locator,
        },
    )


@app.get("/api/digital/status")
async def digital_status() -> dict:
    try:
        return await digimode.status()
    except digimode.DigimodeError as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/digital/decodes")
async def digital_decodes(since: int = 0) -> dict:
    try:
        return await digimode.decodes(since)
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/rig/reconnect")
async def rig_reconnect() -> dict:
    """Verbindung zum IC-705 neu aufbauen (kappanhang-Neustart). Lief der Digimode-Empfang,
    wird der IC-705 danach wieder auf dessen Frequenz in USB-D gestellt."""
    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    relais_scanner.stop("Neu verbinden")
    try:
        result = await digimode.reconnect()
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    rig = result.get("rig") or {}
    note = f"IC-705 wieder verbunden ({rig.get('seconds', '?')} s)."
    dial = int(rig.get("dial_hz") or 0)
    if rig.get("running") and dial:
        def _retune() -> int:
            _digimode_simplex()
            rig_control.set_mode("PKTUSB", 3000)
            rig_control.set_frequency(dial)
            time.sleep(0.4)
            return rig_control.get_frequency()
        try:
            actual = await asyncio.to_thread(_retune)
            note += f" Digimode wieder auf {dial / 1e6:.3f} MHz USB-D" + ("." if abs(actual - dial) < 10 else f" – Gerät meldet {actual / 1e6:.6f} MHz.")
        except RigControlError as exc:
            note += f" Frequenz konnte nicht gesetzt werden: {exc}"
    return {"ok": True, "message": note, "rig": rig}


def _digimode_simplex() -> None:
    """Relais-Einstellungen (Ablage/CTCSS) zuruecknehmen: mit Ablage sendet der
    IC-705 neben der Dial-Frequenz bzw. ausserhalb des Bandes gar nicht."""
    try:
        rig_control.set_repeater("0", None, "off", None)
    except RigControlError as exc:
        print(f"Digimode: Ablage/Ton nicht zurueckgesetzt: {exc}", flush=True)


@app.post("/api/digital/start")
async def digital_start(request: Request) -> dict:
    """Stellt den IC-705 auf die Standardfrequenz (USB-D) und startet den Empfang.
    Beendet dafuer Doppler-Tracking, Live-Beobachtung und Relais-Scan."""
    payload = await request.json()
    mode = str(payload.get("mode") or "").strip().upper()
    band = str(payload.get("band") or "").strip()
    if mode not in digimode.MODES:
        raise HTTPException(status_code=400, detail="Betriebsart muss FT8, FT4 oder WSPR sein.")
    dial_hz = digimode.dial_for(mode, band)
    if not dial_hz:
        raise HTTPException(status_code=400, detail=f"{mode} ist auf {band or '?'} nicht vorgesehen.")
    from app.services import rigs as _rigs
    rig_profile = _rigs.active_profile()
    if band not in rig_profile["bands"]:
        raise HTTPException(status_code=400, detail=f"Der {rig_profile['name']} hat kein {band}-Band. Bitte ein anderes Band wählen.")
    observer = load_observer_settings()
    callsign = (observer.callsign or "").strip().upper()
    locator = (observer.locator or "").strip().upper()
    if not callsign or callsign == "N0CALL":
        raise HTTPException(status_code=400, detail="Bitte zuerst in den Einstellungen das Rufzeichen eintragen.")

    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    relais_scanner.stop("Digimode gestartet")

    def _tune() -> dict:
        _digimode_simplex()
        rig_control.set_mode("PKTUSB", 3000)
        rig_control.set_frequency(dial_hz)
        actual = rig_control.get_frequency()
        for _ in range(8):
            if abs(actual - dial_hz) < 10:
                break
            time.sleep(0.25)
            actual = rig_control.get_frequency()
        return {"frequency_hz": actual, "mode": rig_control.get_mode()[0]}

    try:
        rig = await asyncio.to_thread(_tune)
    except RigControlError as exc:
        raise HTTPException(status_code=502, detail=f"IC-705 nicht erreichbar: {exc}") from exc
    if abs(rig["frequency_hz"] - dial_hz) >= 10:
        raise HTTPException(
            status_code=502,
            detail=f"IC-705 übernimmt die Frequenz nicht (steht auf {rig['frequency_hz'] / 1e6:.6f} MHz).",
        )
    body = {"mode": mode, "band": band, "dial_hz": dial_hz, "call": callsign, "grid": locator}
    for key in ("upload_psk", "upload_wsprnet"):
        if key in payload:
            body[key] = bool(payload[key])
    try:
        state = await digimode.start(body)
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "rig": rig, "status": state}


@app.post("/api/digital/stop")
async def digital_stop() -> dict:
    try:
        return {"ok": True, "status": await digimode.stop()}
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/digital/tx/{action}")
async def digital_tx(action: str, request: Request) -> dict:
    """Senden: config, cq, call, next, halt (Not-Aus), clear - Pruefungen im Dienst."""
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    try:
        return {"ok": True, "status": await digimode.tx(action, payload if isinstance(payload, dict) else {})}
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=400 if action != "halt" else 502, detail=str(exc)) from exc


@app.get("/api/digital/log")
async def digital_log() -> dict:
    try:
        return await digimode.qso_log()
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/digital/log.adi")
async def digital_log_adif():
    try:
        text = await digimode.adif()
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return PlainTextResponse(
        text, headers={"Content-Disposition": 'attachment; filename="orbithub-dl7ag.adi"'}
    )


@app.post("/api/digital/config")
async def digital_config(request: Request) -> dict:
    payload = await request.json()
    body = {k: bool(payload[k]) for k in ("upload_psk", "upload_wsprnet") if k in payload}
    try:
        return {"ok": True, "status": await digimode.configure(body)}
    except digimode.DigimodeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/amsat")
async def amsat_live_page(request: Request, hours: int = 24):
    """AMSAT Live: aktuelle Hoerberichte von status.amsat.org mit naechstem Ueberflug."""
    if hours not in (6, 12, 24, 48):
        hours = 24
    return templates.TemplateResponse(
        name="amsat.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "hours": hours,
        },
    )


@app.get("/api/amsat/live")
async def amsat_live_data(hours: int = 24) -> dict:
    """AMSAT-Berichte je Satellit/Betriebsart + IC-705-Frequenz + naechster Ueberflug."""
    return await _amsat_live_entries(hours)


async def _amsat_live_entries(hours: int) -> dict:
    try:
        reports = await amsat_status.fetch_reports(hours)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"OrbitHub AMSAT-Status-Fehler: {exc!r}")
        raise HTTPException(
            status_code=502,
            detail=f"status.amsat.org nicht erreichbar: {exc}",
        ) from exc

    entries = amsat_status.summarize(reports)
    records = await _get_all_tle_records()
    records_by_norad_id = {record.norad_id: record for record in records}
    all_transponders = load_transponders(SATNOGS_TRANSMITTERS_FILE)
    name_index = None

    observer = load_observer_settings().for_radio()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )
    min_el = observer.default_minimum_elevation_deg
    now_utc = datetime.now(timezone.utc)
    next_pass_by_norad: dict[str, dict | None] = {}

    follow_ids = load_satnogs_follow_ids(SATNOGS_ALIASES_FILE)
    name_overrides = amsat_status.load_name_overrides(DATA_DIR / "amsat-name-map.json")

    for entry in entries:
        entry["norad_from_name"] = False
        sat_key = amsat_status.normalize_name(entry["satellite"])
        if sat_key in name_overrides:
            entry["norad_id"] = name_overrides[sat_key]
            entry["norad_from_name"] = True
        elif not entry["norad_id"]:
            # AMSAT kennt fuer manche Satelliten (noch) keine NORAD-ID -> ueber den Namen suchen
            if name_index is None:
                name_index = amsat_status.build_name_index(
                    records,
                    load_satnogs_alt_names(SATNOGS_ALIASES_FILE),
                    load_satnogs_aliases(SATNOGS_ALIASES_FILE),
                    follow_ids,
                    {n: item.get("name", "") for n, item in load_satnogs_tles(SATNOGS_TLE_FILE).items()},
                )
            found = name_index.get(sat_key)
            if found:
                entry["norad_id"] = found
                entry["norad_from_name"] = True
        # Bahndaten: Hauptkatalog -> echte Nummer -> SatNOGS-Ersatzbahn
        record = _resolve_record(entry["norad_id"], records_by_norad_id)
        if record is not None:
            entry["norad_id"] = record.norad_id
        norad_id = entry["norad_id"]
        entry["has_tle"] = record is not None
        entry["tle_source"] = (
            "SatNOGS"
            if record is not None and records_by_norad_id.get(record.norad_id) is not record
            else None
        )
        entry["satellite_name"] = display_satellite_name(record.name) if record else None

        match = amsat_status.match_transponder(entry["mode"], _transponders_for(norad_id, all_transponders))
        if match:
            entry["transponder_uuid"] = match["transponder"].get("uuid")
            entry["transponder_description"] = match["transponder"].get("description")
            entry["rig_mode"] = match["rig_mode"]
            entry["downlink_hz"] = match["downlink_hz"]
            entry["uplink_hz"] = match["uplink_hz"]
        else:
            entry["transponder_uuid"] = None
            entry["rig_mode"] = None
            entry["downlink_hz"] = None
            entry["uplink_hz"] = None

        if record is not None and norad_id not in next_pass_by_norad:
            passes = await _get_cached_satellite_passes(record, predictor, observer, 24, min_el)
            upcoming = next((p for p in passes if p.set_time > now_utc), None)
            next_pass_by_norad[norad_id] = (
                {
                    "rise": upcoming.rise_time.isoformat(),
                    "culmination": upcoming.culmination_time.isoformat(),
                    "set": upcoming.set_time.isoformat(),
                    "max_el": round(upcoming.max_elevation_deg, 1),
                    "rise_az": round(upcoming.rise_azimuth_deg, 0),
                    "set_az": round(upcoming.set_azimuth_deg, 0),
                }
                if upcoming
                else None
            )
        entry["next_pass"] = next_pass_by_norad.get(norad_id) if norad_id else None

    def sort_key(entry: dict) -> tuple:
        next_pass = entry.get("next_pass")
        return (0 if next_pass else 1, next_pass["rise"] if next_pass else "", entry["name"])

    entries.sort(key=sort_key)
    return {
        "entries": entries,
        "hours": hours,
        "report_count": len(reports),
        "fetched_at": now_utc.isoformat(),
        "source": "https://status.amsat.org/",
    }


async def _live_observer_candidates(hours: int, only_active_rig: bool = True) -> dict:
    """Kandidaten fuer die Live-Beobachtung: AMSAT-Live-Eintraege, deren letzter
    Bericht im Zeitraum nicht "nicht gehoert" ist, mit Transponder und Bahndaten.
    Je Satellit zaehlt nur ein Eintrag (der zuletzt gehoerte)."""
    data = await _amsat_live_entries(hours)
    records = await _get_all_tle_records()
    records_by_norad_id = {record.norad_id: record for record in records}
    all_transponders = load_transponders(SATNOGS_TRANSMITTERS_FILE)

    settings = load_observer_settings().for_radio()
    predictor = PassPredictor(
        latitude_deg=settings.latitude_deg,
        longitude_deg=settings.longitude_deg,
        elevation_m=settings.elevation_m,
    )
    min_el = max(LIVE_MIN_ELEVATION_DEG, settings.default_minimum_elevation_deg)

    # Alle gehoerten Betriebsarten je Satellit sammeln (z. B. ISS: Crew, FM,
    # SSTV, Digi) - zuletzt gemeldete zuerst; die Live-Beobachtung startet mit
    # der ersten, auf /ic705 kann man jederzeit umschalten.
    entries_by_norad: dict[str, list[dict]] = {}
    for entry in data["entries"]:
        if entry.get("status") == "Not Heard" or not entry.get("transponder_uuid"):
            continue
        if not entry.get("has_tle") or not entry.get("norad_id"):
            continue
        entries_by_norad.setdefault(entry["norad_id"], []).append(entry)

    candidates = []
    for norad_id, entries in entries_by_norad.items():
        record = _resolve_record(norad_id, records_by_norad_id)
        if record is None:
            continue
        entries.sort(key=lambda e: e.get("latest_time") or "", reverse=True)
        transponders = _transponders_for(norad_id, all_transponders)
        variants: list[dict] = []
        for entry in entries:
            transponder = next(
                (t for t in transponders if t.get("uuid") == entry["transponder_uuid"]), None
            )
            if transponder is None:
                continue
            if only_active_rig and not _active_rig_receives(entry.get("downlink_hz")):
                continue  # z. B. IC-7300: keine 2-m-/70-cm-Downlinks
            if entry.get("rig_mode"):
                transponder = {**transponder, "mode": entry["rig_mode"]}
            # Gleiche Frequenz + gleiche Betriebsart (ISS Crew/SSTV auf
            # 145,800 FM) -> ein Knopf mit beiden Bezeichnungen
            same = next(
                (v for v in variants
                 if v["downlink_hz"] == entry.get("downlink_hz")
                 and v["rig_mode"] == entry.get("rig_mode")),
                None,
            )
            if same is not None:
                same["mode"] += " · " + entry["mode"]
                continue
            variants.append(
                {
                    "key": entry["name"],
                    "mode": entry["mode"],
                    "rig_mode": entry.get("rig_mode"),
                    "downlink_hz": entry.get("downlink_hz"),
                    "description": transponder.get("description") or "",
                    "transponder": transponder,
                }
            )
        if not variants:
            continue
        passes = await _get_cached_satellite_passes(record, predictor, settings, 24, min_el)
        candidates.append(
            {
                "key": norad_id,
                "norad_id": norad_id,
                "name": entries[0]["satellite"],
                "variants": variants,
                "satellite": EarthSatellite(record.line1, record.line2, record.name, predictor.timescale),
                "passes": [
                    {"rise": p.rise_time, "set": p.set_time, "max_el": p.max_elevation_deg}
                    for p in passes
                ],
            }
        )
    return {
        "candidates": candidates,
        "observer": predictor.observer,
        "observer_settings": settings,
        "timescale": predictor.timescale,
    }


@app.post("/api/rig/live/start")
async def start_live_observation(request: Request) -> dict:
    """Startet die Live-Beobachtung (AMSAT Live -> IC-705 automatisch)."""
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    try:
        hours = int(payload.get("hours", 24))
    except (TypeError, ValueError):
        hours = 24
    if hours not in (6, 12, 24, 48):
        hours = 24
    relais_scanner.stop("Live-Beobachtung gestartet")
    await digimode.stop_quietly()
    live_observer.start(hours, _live_observer_candidates)
    return {"ok": True, "status": asdict(live_observer.status)}


@app.post("/api/rig/live/stop")
async def stop_live_observation() -> dict:
    """Beendet die Live-Beobachtung und haelt das Tracking an."""
    live_observer.stop()
    return {"ok": True, "status": asdict(live_observer.status)}


@app.post("/api/rig/live/variant")
async def select_live_variant(request: Request) -> dict:
    """Schaltet waehrend der Live-Beobachtung auf eine andere gehoerte
    Betriebsart desselben Satelliten um (z. B. ISS Crew -> FM-Repeater)."""
    payload = await request.json()
    norad_id = str(payload.get("norad_id", "")).strip()
    key = str(payload.get("key", "")).strip()
    if not live_observer.active:
        raise HTTPException(status_code=409, detail="Live-Beobachtung läuft nicht.")
    if not live_observer.select_variant(norad_id, key):
        raise HTTPException(status_code=404, detail="Betriebsart nicht gefunden.")
    return {"ok": True, "status": asdict(live_observer.status)}


@app.post("/api/rig/live/pin")
async def pin_live_satellite(request: Request) -> dict:
    """Haelt waehrend der Live-Beobachtung einen gerade hoerbaren Satelliten
    von Hand fest (key) - leerer key schaltet zurueck auf automatisch."""
    payload = await request.json()
    key = str(payload.get("key", "")).strip()
    if not live_observer.active:
        raise HTTPException(status_code=409, detail="Live-Beobachtung läuft nicht.")
    if not live_observer.pin(key or None):
        raise HTTPException(status_code=404, detail="Satellit ist gerade nicht hörbar.")
    return {"ok": True, "status": asdict(live_observer.status)}


@app.post("/api/rig/live/transponder")
async def select_live_transponder(request: Request) -> dict:
    """Stellt waehrend der Live-Beobachtung einen frei gewaehlten Transponder
    (oder eine manuelle Frequenz) fuer einen Satelliten ein."""
    payload = await request.json()
    norad_id = str(payload.get("norad_id", "")).strip()
    if not live_observer.active:
        raise HTTPException(status_code=409, detail="Live-Beobachtung läuft nicht.")
    transponder_uuid = str(payload.get("transponder_uuid", "")).strip()
    if transponder_uuid == "__manual__":
        transponder = _manual_rig_transponder(payload)
    else:
        candidates = _transponders_for(norad_id, load_transponders(SATNOGS_TRANSMITTERS_FILE))
        transponder = next((t for t in candidates if t.get("uuid") == transponder_uuid), None)
    if transponder is None:
        raise HTTPException(status_code=404, detail="Transponder nicht gefunden.")
    mode_override = str(payload.get("mode_override", "")).strip().upper()
    if mode_override:
        transponder = {**transponder, "mode": mode_override}
    rig_mode, _note = rig_mode_for(str(transponder.get("mode") or ""))
    downlink_hz = transponder_center_frequencies(transponder)["downlink_hz"]
    description = str(transponder.get("description") or "Transponder")
    variant = {
        "key": "__tx__:" + (transponder.get("uuid") or "") + ":" + str(downlink_hz),
        "mode": description,
        "rig_mode": rig_mode,
        "downlink_hz": downlink_hz,
        "description": description,
        "transponder": transponder,
    }
    if not live_observer.select_transponder(norad_id, variant):
        raise HTTPException(status_code=404, detail="Satellit gehört nicht zur Live-Beobachtung.")
    return {"ok": True, "status": asdict(live_observer.status)}


@app.get("/api/rig/live/status")
async def live_observation_status() -> dict:
    return {
        "status": asdict(live_observer.status),
        "tracking": asdict(tracking_session.status),
    }


@app.get("/api/amsat/modes")
async def amsat_modes_for_satellite(norad_id: str, hours: int = 24) -> dict:
    """Laut AMSAT Live gehoerte Betriebsarten eines Satelliten - fuer die
    Schnellwahl im Doppler-Tracking-Panel auf /ic705."""
    if hours not in (6, 12, 24, 48):
        hours = 24
    wanted = norad_id.strip().lstrip("0") or norad_id.strip()
    try:
        data = await _amsat_live_entries(hours)
    except HTTPException:
        return {"modes": [], "error": "status.amsat.org nicht erreichbar"}
    modes: list[dict] = []
    for entry in sorted(data["entries"], key=lambda e: e.get("latest_time") or "", reverse=True):
        if entry.get("norad_id") != wanted or not entry.get("transponder_uuid"):
            continue
        same = next(
            (m for m in modes
             if m["downlink_hz"] == entry.get("downlink_hz") and m["rig_mode"] == entry.get("rig_mode")),
            None,
        )
        heard = entry.get("status") != "Not Heard"
        if same is not None:
            same["mode"] += " · " + entry["mode"]
            same["heard"] = same["heard"] or heard
            continue
        modes.append(
            {
                "mode": entry["mode"],
                "transponder_uuid": entry["transponder_uuid"],
                "rig_mode": entry.get("rig_mode"),
                "downlink_hz": entry.get("downlink_hz"),
                "description": entry.get("transponder_description") or "",
                "heard": heard,
                "last_heard_time": entry.get("last_heard_time"),
            }
        )
    return {"modes": modes, "hours": hours}


@app.get("/api/ic705/overview")
async def ic705_overview() -> dict:
    """Uebersicht fuer /ic705: AMSAT-Berichte der letzten 60 Minuten (wie die
    Kaestchen auf status.amsat.org) und gemeldete Satelliten mit IC-705-Frequenz,
    die in den kommenden 120 Minuten aufgehen (oder gerade im Bereich sind).
    Dazu die Angaben fuer das vorausgefuellte AMSAT-Meldeformular."""
    from datetime import timedelta

    settings = load_observer_settings()
    now = datetime.now(timezone.utc)
    result: dict = {
        "now": now.isoformat(),
        "recent": [],
        "upcoming": [],
        "amsat_names": [],
        "norad_names": {},
        "callsign": settings.callsign,
        "locator": settings.locator,
        "submit_url": amsat_status.AMSAT_SUBMIT_URL,
        "error": None,
    }
    try:
        recent = await _amsat_live_entries(1)
        day = await _amsat_live_entries(24)
        raw_recent = await amsat_status.fetch_reports(1)
    except HTTPException as exc:
        result["error"] = exc.detail
        return result
    result["amsat_names"] = await amsat_status.fetch_satellite_names()

    slots = amsat_status.recent_slots(raw_recent, now)
    for entry in sorted(recent["entries"], key=lambda e: e.get("latest_time") or "", reverse=True):
        result["recent"].append(
            {
                key: entry.get(key)
                for key in (
                    "name", "satellite", "mode", "status", "status_label", "latest_time",
                    "latest_callsign", "latest_grid", "count_heard", "count_tlm",
                    "count_not_heard", "count_total", "norad_id", "satellite_name",
                    "transponder_uuid", "rig_mode", "downlink_hz", "next_pass",
                )
            }
            | {"slots": slots.get(entry["name"], [None, None, None, None])}
        )

    # AMSAT-Namen je NORAD-Nummer (fuer "Gehoert? Melden" beim verfolgten Satelliten)
    for entry in day["entries"]:
        if entry.get("norad_id"):
            names = result["norad_names"].setdefault(entry["norad_id"], [])
            if entry["name"] not in [n["name"] for n in names]:
                names.append(
                    {
                        "name": entry["name"],
                        "mode": entry["mode"],
                        "transponder_uuid": entry.get("transponder_uuid"),
                        "transponder_description": entry.get("transponder_description"),
                        "rig_mode": entry.get("rig_mode"),
                    }
                )

    horizon = now + timedelta(minutes=120)
    by_norad: dict[str, dict] = {}
    for entry in day["entries"]:
        next_pass = entry.get("next_pass")
        if not next_pass or not entry.get("norad_id"):
            continue
        rise = datetime.fromisoformat(next_pass["rise"])
        if rise > horizon:
            continue
        item = by_norad.setdefault(
            entry["norad_id"],
            {
                "norad_id": entry["norad_id"],
                "satellite": entry["satellite"],
                "satellite_name": entry.get("satellite_name"),
                "next_pass": next_pass,
                "in_range": rise <= now,
                "modes": [],
            },
        )
        item["modes"].append(
            {
                "name": entry["name"],
                "mode": entry["mode"],
                "status": entry.get("status"),
                "status_label": entry.get("status_label"),
                "last_heard_time": entry.get("last_heard_time"),
                "transponder_uuid": entry.get("transponder_uuid"),
                "rig_mode": entry.get("rig_mode"),
                "downlink_hz": entry.get("downlink_hz"),
            }
        )
    upcoming = list(by_norad.values())
    for item in upcoming:
        # gehoerte Betriebsarten mit IC-705-Frequenz zuerst
        item["modes"].sort(
            key=lambda m: (m["status"] == "Not Heard", m["downlink_hz"] is None, m["mode"])
        )
        item["usable"] = any(m["downlink_hz"] and m["status"] != "Not Heard" for m in item["modes"])
    upcoming.sort(key=lambda i: i["next_pass"]["rise"])
    result["upcoming"] = upcoming
    return result


@app.get("/api/rig/transponders")
async def list_rig_transponders(norad_id: str) -> dict:
    """Liefert alle bekannten Transponder/Baken eines Satelliten (SatNOGS) fuer die Auswahl im Rig-Control-Panel."""
    all_transponders = load_transponders(SATNOGS_TRANSMITTERS_FILE)
    candidates = _transponders_for(norad_id, all_transponders)
    recommended = best_downlink_transponder(candidates)
    recommended_uuid = recommended.get("uuid") if recommended else None

    def _entry(t: dict) -> dict:
        return {
            "uuid": t.get("uuid"),
            "description": t.get("description") or "",
            "mode": t.get("mode") or "",
            "downlink_low": t.get("downlink_low"),
            "downlink_high": t.get("downlink_high"),
            "uplink_low": t.get("uplink_low"),
            "uplink_high": t.get("uplink_high"),
            "is_beacon": t.get("uplink_low") is None,
            "status": t.get("status"),
            "alive": bool(t.get("alive")),
            "recommended": t.get("uuid") == recommended_uuid,
        }

    entries = [_entry(t) for t in candidates if t.get("downlink_low") is not None]
    entries.sort(key=lambda e: (not e["recommended"], e["is_beacon"], e["description"]))
    for entry in entries:
        rig_mode, _note = rig_mode_for(entry["mode"])
        entry["rig_mode"] = rig_mode
    return {"transponders": entries, "recommended_uuid": recommended_uuid}


@app.get("/update")
async def update_page(request: Request):
    return templates.TemplateResponse(
        name="update.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
                "version": VERSION,
                "codename": CODENAME,
        },
    )


@app.get("/history")
async def history_page(request: Request):
    entries = load_history_entries()

    days: list[dict] = []
    current_date = None
    for entry in entries:
        date = entry.get("date", "")
        if date != current_date:
            days.append(
                {
                    "date": date,
                    "date_label": format_history_date(date),
                    "entries": [],
                }
            )
            current_date = date
        days[-1]["entries"].append(entry)

    return templates.TemplateResponse(
        name="history.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
                "version": VERSION,
                "codename": CODENAME,
            "days": days,
            "total_entries": len(entries),
        },
    )


@app.get("/health")
async def health() -> dict:
    return {
        "status": (
            "ok"
            if status["ok"]
            else "warning"
        ),
        "version": VERSION,
        "codename": CODENAME,
    }


@app.get("/status")
async def get_status() -> dict:
    return status


@app.post("/update")
async def manual_update() -> dict:
    await update_tle()
    return status


@app.get(
    "/tle/all-active.tle",
    response_class=PlainTextResponse,
)
async def all_active_tle():
    if not TLE_FILE.exists():
        raise HTTPException(
            status_code=503,
            detail="Noch keine TLE-Datei verfügbar",
        )

    parser = TLEParser()
    exporter = StandardExporter()

    records = parser.parse_file(TLE_FILE)
    content = exporter.export(records)

    return PlainTextResponse(content)


@app.get(
    "/satgazer/all-active.tle",
    response_class=PlainTextResponse,
)
async def satgazer_all_active():
    if not TLE_FILE.exists():
        raise HTTPException(
            status_code=503,
            detail="Noch keine TLE-Datei verfügbar",
        )

    parser = TLEParser()
    exporter = ClassicExporter()

    records = parser.parse_file(TLE_FILE)
    content = exporter.export(records)

    return PlainTextResponse(content)

@app.get(
    "/visibility",
    include_in_schema=False,
)
async def visibility_page(
    request: Request,
    satellite: str | None = None,
    hours: int = 72,
    minimum_elevation: float = 10.0,
):
    parser = TLEParser()
    records = (
        parser.parse_file(TLE_FILE)
        if TLE_FILE.exists()
        else []
    )
    records = sorted(
        records,
        key=lambda record: display_satellite_name(record.name).lower(),
    )

    allowed_hours = {24, 48, 72, 168}
    if hours not in allowed_hours:
        hours = 72

    minimum_elevation = max(0.0, min(minimum_elevation, 90.0))

    observer = load_observer_settings()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )

    selected_record = None
    satellite_passes = []

    if records:
        if satellite:
            selected_record = next(
                (
                    record
                    for record in records
                    if record.norad_id == satellite
                ),
                None,
            )

            if selected_record is None:
                selected_record = next(
                    (
                        record
                        for record in records
                        if is_known_bright_satellite(record.name)
                    ),
                    records[0],
                )

        if selected_record is not None:
            raw_passes = await _predict_async(predictor, 
                selected_record,
                hours=hours,
                minimum_elevation_deg=minimum_elevation,
                observer_settings=observer,
            )

            for satellite_pass in raw_passes:
                result = assess_visibility(
                    selected_record,
                    observer.latitude_deg,
                    observer.longitude_deg,
                    observer.elevation_m,
                    satellite_pass.culmination_time,
                )
                if result.sun_altitude_deg > SUN_ALTITUDE_THRESHOLD_DEG:
                    continue
                satellite_passes.append(
                    {
                        "pass": satellite_pass,
                        "visibility": result,
                    }
                )

    bright_entries, upcoming_visible_passes = await _get_cached_bright_entries(
        records, observer, predictor
    )

    horizon_shadow_segments = [
        {"d": path}
        for path in (
            _horizon_shadow_path(
                segment.azimuth_from_deg,
                segment.azimuth_to_deg,
                max(
                    segment.minimum_elevation_deg,
                    observer.default_minimum_elevation_deg,
                ),
            )
            for segment in observer.horizon_segments
        )
        if path is not None
    ]

    return templates.TemplateResponse(
        name="visibility.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": DASHBOARD_REFRESH_SECONDS,
            "satellites": records,
            "selected_satellite": selected_record,
            "satellite_passes": satellite_passes,
            "bright_entries": bright_entries,
            "upcoming_visible_passes": upcoming_visible_passes,
            "hours": hours,
            "minimum_elevation": minimum_elevation,
            "observer_default_minimum_elevation": observer.default_minimum_elevation_deg,
            "horizon_shadow_segments": horizon_shadow_segments,
            "observer_name": observer.qth_name,
            "observer_locator": observer.locator,
        },
    )


_downloads_records_cache: dict = {"mtime": None, "value": None}


def _parse_and_sort_tle_records() -> list:
    parser = TLEParser()
    records = parser.parse_file(TLE_FILE)
    return sorted(
        records,
        key=lambda record: display_satellite_name(record.name).lower(),
    )


async def _get_all_tle_records() -> list:
    """Geparste + sortierte TLE-Liste, gecacht anhand der Datei-mtime.

    Die TLE-Datei enthaelt den kompletten aktiven Satellitenkatalog
    (aktuell > 32.000 Eintraege). Parsen + Sortieren kostet auf dem
    Raspberry Pi spuerbar Zeit. Da sich die Datei nur bei einem
    TLE-Update aendert, wird das Ergebnis anhand der Datei-mtime
    zwischengespeichert und nur bei Bedarf in einem Worker-Thread neu
    berechnet, damit die Event-Loop dabei nicht blockiert wird.
    """
    if not TLE_FILE.exists():
        return []
    mtime = TLE_FILE.stat().st_mtime
    cached = _downloads_records_cache
    if cached["mtime"] == mtime and cached["value"] is not None:
        return cached["value"]
    records = await asyncio.to_thread(_parse_and_sort_tle_records)
    cached["mtime"] = mtime
    cached["value"] = records
    return records


def _nav_satellite_count() -> str:
    """Satelliten-Anzahl fuer das Sidebar-Badge.

    Nutzt ausschliesslich den bereits vorhandenen Cache (siehe
    _get_all_tle_records) und parst nie selbst neu, damit die Navigation
    auf JEDER Seite sofort erscheint. Vor dem ersten Befuellen des Caches
    (z. B. kurz nach einem Neustart) liefert die Funktion "-" statt einer
    Zahl.
    """
    cached_records = _downloads_records_cache.get("value")
    if not cached_records:
        return "–"
    return str(len(cached_records))


templates.env.globals["nav_satellite_count"] = _nav_satellite_count


_new_satellites_cache: dict = {"key": None, "value": []}


def _new_satellites() -> list:
    """Neue Satelliten, nur bei geaenderten Datenbestaenden neu berechnet.
    Nutzt den vorhandenen TLE-Cache und parst nie selbst."""
    records = _downloads_records_cache.get("value")
    if not records:
        return []
    files = (SATNOGS_ALIASES_FILE, SATNOGS_TRANSMITTERS_FILE, SATNOGS_TLE_FILE, TINYGS_ALIASES_FILE)
    key = (
        _downloads_records_cache["mtime"],
        *(path.stat().st_mtime if path.exists() else 0 for path in files),
        datetime.now(timezone.utc).date(),
    )
    if _new_satellites_cache["key"] != key:
        by_id = {record.norad_id: record for record in records}
        transponders = load_transponders(SATNOGS_TRANSMITTERS_FILE)
        _new_satellites_cache["value"] = find_new_satellites(
            by_id,
            load_satnogs_aliases(SATNOGS_ALIASES_FILE),
            load_tinygs_aliases(TINYGS_ALIASES_FILE),
            load_satnogs_launched(SATNOGS_ALIASES_FILE),
            load_satnogs_follow_ids(SATNOGS_ALIASES_FILE),
            lambda norad_id: _resolve_record(norad_id, by_id),
            lambda norad_id: _transponders_for(norad_id, transponders),
        )
        _new_satellites_cache["key"] = key
    return _new_satellites_cache["value"]


def _nav_new_satellite_count() -> str:
    """Anzahl der neuen, noch nicht gemerkten Satelliten fuer das Menue."""
    favorites = {catalog_id(norad_id) for norad_id in load_favorite_norad_ids()}
    pending = sum(1 for entry in _new_satellites() if entry["norad_id"] not in favorites)
    return str(pending) if pending else "-"


templates.env.globals["nav_new_satellite_count"] = _nav_new_satellite_count


@app.get(
    "/downloads",
    include_in_schema=False,
)
async def downloads_page(request: Request):
    records = await _get_all_tle_records()
    return templates.TemplateResponse(
        name="downloads.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": DASHBOARD_REFRESH_SECONDS,
            "satellite_count": len(records),
        },
    )


@app.get(
    "/downloads/tle",
    include_in_schema=False,
)
async def download_tle_export(
    format: str = "neu",
    ids: str = "",
) -> PlainTextResponse:
    from datetime import datetime

    if not TLE_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail="Noch keine TLE-Datei vorhanden.",
        )

    records = await _get_all_tle_records()

    selected_ids = {
        part.strip()
        for part in ids.split(",")
        if part.strip()
    }
    if selected_ids:
        records = [
            record
            for record in records
            if record.norad_id in selected_ids
        ]
        if not records:
            raise HTTPException(
                status_code=404,
                detail="Keine passenden Satelliten in der Auswahl gefunden.",
            )

    exporters = {
        "alt": (ClassicExporter(), "2LE", "txt", "text/plain"),
        "satgazer": (ClassicExporter(), "2LE", "txt", "text/plain"),
        "csv": (CsvExporter(), "CSV", "csv", "text/csv"),
        "xml": (XmlExporter(), "XML", "xml", "application/xml"),
        "json": (JsonExporter(), "JSON", "json", "application/json"),
    }
    exporter, format_tag, extension, media_type = exporters.get(
        format, (StandardExporter(), "3LE", "txt", "text/plain")
    )

    if format in ('alt', 'satgazer'):
        records = [r for r in records if r.norad_id.isdigit()]
        if not records:
            raise HTTPException(
                status_code=404,
                detail='Keine SatGazer-kompatiblen Satelliten (ohne Alpha-5-Katalognummer) gefunden.',
            )

    content = exporter.export(records)
    scope_tag = "Auswahl" if selected_ids else "alle"
    filename = (
        f"OrbitHub-TLE-{scope_tag}-{format_tag}-"
        f"{datetime.now():%Y-%m-%d}.{extension}"
    )

    return PlainTextResponse(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get(
    "/downloads/search",
    include_in_schema=False,
)
async def downloads_search(q: str = "", limit: int = 250):
    """Liefert passende Satelliten fuers Suchfeld auf der Downloads-Seite.

    Die volle Liste (>32.000 Eintraege) wird bewusst NICHT mehr komplett
    an den Browser geschickt (siehe downloads_page). Stattdessen sucht
    das Frontend hier bei Eingabe im Suchfeld nach, das Ergebnis wird auf
    `limit` Treffer begrenzt.
    """
    records = await _get_all_tle_records()
    query = q.strip().lower()
    if query:
        matches = [
            record
            for record in records
            if query in display_satellite_name(record.name).lower()
            or query in record.norad_id.lower()
        ]
    else:
        matches = records

    limit = max(0, limit)
    limited = matches[:limit]
    return {
        "total": len(matches),
        "truncated": len(matches) > len(limited),
        "results": [
            {
                "name": display_satellite_name(record.name),
                "norad_id": record.norad_id,
            }
            for record in limited
        ],
    }


@app.get(
    "/statistics",
    include_in_schema=False,
)
async def statistics_page(request: Request):
    return templates.TemplateResponse(
        name="statistics.html",
        context={
            "request": request,
            "app_name": APP_NAME,
            "app_slogan": APP_SLOGAN,
            "version": VERSION,
            "codename": CODENAME,
            "refresh_seconds": DASHBOARD_REFRESH_SECONDS,
        },
    )


@app.get(
    "/downloads/orbithub-tle.txt",
    include_in_schema=False,
)
def download_orbithub_tle_txt() -> FileResponse:
    """Download the current TLE dataset as a TXT file."""
    from datetime import datetime

    if not TLE_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail="Noch keine TLE-Datei vorhanden.",
        )

    filename = (
        "OrbitHub-all-active-"
        f"{datetime.now():%Y-%m-%d}.txt"
    )

    return FileResponse(
        path=str(TLE_FILE),
        media_type="text/plain; charset=utf-8",
        filename=filename,
    )


# ---- Funkgeräte: IC-705 / IC-7300 (app/api/rigs.py, app/services/rigs.py) ----
def _active_rig_receives(hz) -> bool:
    from app.services import rigs as _rigs
    try:
        return bool(hz) and _rigs.in_range(_rigs.active_profile(), int(hz))
    except (TypeError, ValueError):
        return False


from app.api.rigs import router as rigs_router  # noqa: E402

app.include_router(rigs_router)

from app.api.logbuch import router as logbuch_router  # noqa: E402
from app.services.logbook import logbook, norad_key  # noqa: E402

app.include_router(logbuch_router)


def _active_rig_for_templates() -> dict:
    from app.services import rigs as _rigs
    return _rigs.active_profile()


templates.env.globals["active_rig"] = _active_rig_for_templates


# ---------------------------------------------------------------------------
# Live-Globus (Startseite und Ueberfluege)
# ---------------------------------------------------------------------------
def _globus_track(satellite, timescale, start: datetime) -> list:
    """Subpunkt und Hoehe minutenweise: 10 min zurueck bis 110 min voraus."""
    from skyfield.api import wgs84

    times = timescale.from_datetimes([start + timedelta(minutes=i) for i in range(121)])
    position = satellite.at(times)
    points = wgs84.subpoint_of(position)
    heights = wgs84.height_of(position).km
    return [
        [round(float(lon), 2), round(float(lat), 2), round(float(alt), 0)]
        for lon, lat, alt in zip(points.longitude.degrees, points.latitude.degrees, heights)
        if lon == lon and lat == lat and alt == alt
    ]


def _globus_last_pass(satellite, observer, timescale, now: datetime, min_el: float) -> dict | None:
    """Letzter beendeter Ueberflug der vergangenen 24 h (minutenweise, Grenzen interpoliert)."""
    start = now - timedelta(hours=24)
    elevations = (
        (satellite - observer)
        .at(timescale.from_datetimes([start + timedelta(minutes=i) for i in range(1441)]))
        .altaz()[0]
        .degrees
    )
    end = len(elevations) - 1
    while end >= 0 and elevations[end] >= min_el:
        end -= 1  # laeuft gerade noch
    while end >= 0 and not elevations[end] >= min_el:
        end -= 1
    if end < 0:
        return None
    first = end
    while first > 0 and elevations[first - 1] >= min_el:
        first -= 1
    if first == 0:
        return None

    def crossing(low: int, high: int) -> datetime:
        part = (min_el - elevations[low]) / (elevations[high] - elevations[low])
        return start + timedelta(minutes=low + float(part))

    top = max(range(first, end + 1), key=lambda i: elevations[i])
    return {
        "rise": int(crossing(first - 1, first).timestamp() * 1000),
        "set": int(crossing(end, end + 1).timestamp() * 1000),
        "top": int((start + timedelta(minutes=top)).timestamp() * 1000),
        "max_el": round(float(elevations[top]), 1),
    }


@app.get("/api/globus")
async def globus_data(satellite: str = "") -> dict:
    """Satelliten fuer den Globus: bei AMSAT als gehoert gemeldete (24 h), dazu
    die Merkliste und der ausgewaehlte Satellit - mit Bahn und Ueberfluegen."""
    now_utc = datetime.now(timezone.utc)
    start = now_utc - timedelta(minutes=10)
    items: dict[str, dict] = {}
    try:
        live = await _live_observer_candidates(24, only_active_rig=False)
        for candidate in live["candidates"]:
            variant = candidate["variants"][0]
            items[candidate["norad_id"]] = {
                "name": candidate["name"],
                "downlink_hz": variant["downlink_hz"],
                "rig_mode": variant["rig_mode"],
                "satellite": candidate["satellite"],
                "passes": candidate["passes"],
                "amsat": [{"name": v["key"], "mode": v["mode"]} for v in candidate["variants"]],
            }
    except HTTPException as exc:
        print(f"OrbitHub Globus: AMSAT nicht verfuegbar ({exc.detail})")

    records = await _get_all_tle_records()
    records_by_norad_id = {record.norad_id: record for record in records}
    observer = load_observer_settings().for_radio()
    predictor = PassPredictor(
        latitude_deg=observer.latitude_deg,
        longitude_deg=observer.longitude_deg,
        elevation_m=observer.elevation_m,
    )
    min_el = max(LIVE_MIN_ELEVATION_DEG, observer.default_minimum_elevation_deg)
    focus = ""
    for norad_id in [satellite, *load_favorite_norad_ids()[:12]]:
        record = _resolve_record(norad_id, records_by_norad_id)
        if record is None:
            continue
        if norad_id == satellite:
            focus = record.norad_id
        if record.norad_id in items:
            continue
        passes = await _get_cached_satellite_passes(record, predictor, observer, 24, min_el)
        items[record.norad_id] = {
            "name": display_satellite_name(record.name),
            "downlink_hz": None,
            "rig_mode": None,
            "satellite": EarthSatellite(record.line1, record.line2, record.name, predictor.timescale),
            "passes": [
                {"rise": p.rise_time, "set": p.set_time, "max_el": p.max_elevation_deg} for p in passes
            ],
        }

    try:
        logged = await asyncio.to_thread(logbook.recently_heard)
    except (OSError, ValueError, KeyError) as exc:
        print(f"OrbitHub Globus: Logbuch nicht lesbar ({exc})")
        logged = {}

    def build() -> list:
        result = []
        for norad_id, item in items.items():
            track = _globus_track(item["satellite"], predictor.timescale, start)
            if len(track) != 121:
                continue
            result.append(
                {
                    "id": norad_id,
                    "name": item["name"],
                    "downlink_hz": item["downlink_hz"],
                    "rig_mode": item["rig_mode"],
                    "amsat": item.get("amsat", []),
                    "logged": logged.get(norad_key(norad_id)),
                    "t0": int(start.timestamp() * 1000),
                    "step": 60000,
                    "track": track,
                    "passes": [
                        {
                            "rise": int(p["rise"].timestamp() * 1000),
                            "set": int(p["set"].timestamp() * 1000),
                            "max_el": round(p["max_el"], 1),
                        }
                        for p in item["passes"]
                        if p["set"] > now_utc
                    ],
                }
            )
        return result

    def build_last() -> dict | None:
        """Zuletzt gehoerter Satellit: mit laufender Automatik der zuletzt verfolgte,
        sonst der, dessen Ueberflug zuletzt zu Ende ging."""
        ended = []
        for norad_id, item in items.items():
            if not item.get("amsat"):
                continue
            last = _globus_last_pass(item["satellite"], predictor.observer, predictor.timescale, now_utc, min_el)
            if last:
                ended.append(
                    {key: item.get(key) for key in ("name", "downlink_hz", "rig_mode", "amsat")}
                    | {"id": norad_id, "tracked": False}
                    | last
                )
        for entry in ended:
            heard_at = live_observer.heard.get(entry["id"], 0)
            entry["tracked"] = entry["rise"] - 60000 <= heard_at * 1000 <= entry["set"] + 60000
        tracked = [e for e in ended if e["tracked"]]
        pool = tracked if live_observer.active and tracked else ended
        return max(pool, key=lambda e: e["set"], default=None)

    return {
        "last": await asyncio.to_thread(build_last),
        "now": int(now_utc.timestamp() * 1000),
        "focus": focus,
        "satellites": await asyncio.to_thread(build),
    }


# ---------------------------------------------------------------------------
# Himmel-Ansicht der Startseite: alle Objekte des Katalogs auf einmal
# ---------------------------------------------------------------------------
_himmel_cache: dict = {"mtime": None, "body": None}
_AMATEUR_BANDS = ((29.3e6, 29.7e6), (144e6, 146e6), (435e6, 438e6), (2.4e9, 2.45e9), (10.45e9, 10.5e9))


def _himmel_body(records: list) -> bytes:
    """Kompakte Bahnelemente aller Objekte: 4 Byte Laenge + JSON-Kopf + je Objekt
    sieben uint16 (Halbachse logarithmisch, Exzentrizitaet, Inklination, Knoten,
    Perigaeum, mittlere Anomalie, Gruppe), auf den Abfragezeitpunkt gerechnet."""
    import numpy as np

    amateur = {
        norad_id.lstrip("0")
        for norad_id, transponders in load_transponders(SATNOGS_TRANSMITTERS_FILE).items()
        if any(
            t.get("alive") is not False
            and any(low <= float(t.get("downlink_low") or 0) <= high for low, high in _AMATEUR_BANDS)
            for t in transponders
        )
    }
    now = datetime.now(timezone.utc)
    rows = []
    for record in records:
        line = record.line2
        epoch = record.epoch_datetime
        try:
            values = (
                float(line[52:63]), float("0." + line[26:33].strip()), float(line[8:16]),
                float(line[17:25]), float(line[34:42]), float(line[43:51]),
            )
        except ValueError:
            continue
        if epoch is None or values[0] <= 0:
            continue
        name = record.name.upper()
        if record.norad_id.lstrip("0") in amateur:
            group = 4
        elif name.startswith("STARLINK"):
            group = 1
        elif " DEB" in name or name.startswith("DEB"):
            group = 2
        elif "R/B" in name:
            group = 3
        else:
            group = 0
        rows.append((*values, (now - epoch).total_seconds() / 86400.0, group))
    data = np.array(rows, dtype=np.float64).reshape(-1, 8)
    n, e, inc, raan, argp, anomaly, age, group = data.T
    axis = (398600.4418 / (n * 2 * np.pi / 86400.0) ** 2) ** (1 / 3)
    ring = (np.abs(axis - 42164) < 500) & (e < 0.05) & (group == 0)
    group = np.where(ring, 5, group)
    j2 = 0.00108263 * (6378.137 / (axis * (1 - e**2))) ** 2 * n * 360.0
    raan = raan - 1.5 * j2 * np.cos(np.radians(inc)) * age
    argp = argp + 0.75 * j2 * (4 - 5 * np.sin(np.radians(inc)) ** 2) * age
    anomaly = anomaly + n * 360.0 * age

    def angle(x):
        return np.mod(x, 360.0) / 360.0 * 65535

    packed = np.stack(
        [
            np.clip(np.log(axis / 6378.137) / 4.0, 0, 1) * 65535,
            np.clip(e, 0, 1) * 65535,
            inc / 180.0 * 65535,
            angle(raan), angle(argp), angle(anomaly), group,
        ],
        axis=1,
    ).astype("<u2")
    head = json.dumps(
        {
            "t0": int(now.timestamp() * 1000),
            "count": len(rows),
            "groups": [int((group == k).sum()) for k in range(6)],
        }
    ).encode()
    head += b" " * (-len(head) % 4)
    return len(head).to_bytes(4, "little") + head + packed.tobytes()


@app.get("/api/himmel")
async def himmel_data():
    from fastapi.responses import Response

    records = await _get_all_tle_records()
    mtime = TLE_FILE.stat().st_mtime if TLE_FILE.exists() else None
    if _himmel_cache["body"] is None or _himmel_cache["mtime"] != mtime:
        _himmel_cache["body"] = await asyncio.to_thread(_himmel_body, records)
        _himmel_cache["mtime"] = mtime
    return Response(_himmel_cache["body"], media_type="application/octet-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/himmel/stand")
async def himmel_status() -> dict:
    """Stand der Bahndaten fuer die Uhr auf der Startseite (Zeiten in UTC)."""
    return {
        "now": datetime.now(timezone.utc).isoformat(),
        "updated_utc": status["updated_utc"],
        "refresh_hours": TLE_REFRESH_HOURS,
        "ok": status["ok"],
        "error": status["error"],
    }

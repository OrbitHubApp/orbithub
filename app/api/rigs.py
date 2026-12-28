"""Funkgeräte: Auswahl IC-705 / IC-7300, Status, Tuner und Leistungsgrenze.

Wird am Ende von app/main.py eingebunden (`include_router`), damit die
Seite /rigs dieselben Template-Hilfen wie die übrigen Seiten nutzt.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import time

import httpx
from fastapi import APIRouter, HTTPException, Request

from app.services import digimode, rigs
from app.services.rig_control import RigControlError, rig_control

router = APIRouter()

# Mac-Brücke bei Bedarf starten: Die App legt eine Anforderungsdatei in data/ ab,
# auf dem Host startet die systemd-Pfad-Unit ic7300-wake.path dann per SSH
# ~/OrbitHub-IC7300/remote-start.sh auf dem Mac (tools/ic7300/wake_mac.sh).
_DATA_DIR = __import__("pathlib").Path(__file__).resolve().parents[2] / "data"
_WAKE_REQUEST = _DATA_DIR / "ic7300-start.request"
_WAKE_RESULT = _DATA_DIR / "ic7300-start.result"
_WAKE_MIN_INTERVAL = 60.0


def _request_bridge_start(force: bool = False) -> bool:
    """Startanforderung schreiben (höchstens alle 60 s). True = neu angefordert."""
    try:
        if not force and _WAKE_REQUEST.exists() and time.time() - _WAKE_REQUEST.stat().st_mtime < _WAKE_MIN_INTERVAL:
            return False
        _WAKE_REQUEST.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def _wake_info() -> dict | None:
    try:
        import json
        info = json.loads(_WAKE_RESULT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    if _WAKE_REQUEST.exists():
        info["requested_at"] = _WAKE_REQUEST.stat().st_mtime
    return info or None


def _check_host(host: str) -> str:
    host = (host or "").strip()
    if not host:
        return ""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host):
            return host
    raise HTTPException(status_code=400, detail="Ungültige Adresse – bitte IP-Adresse des Macs eintragen, z. B. 192.168.178.50.")


async def _bridge(method: str, path: str, payload: dict | None = None, timeout: float = 2.5) -> dict | None:
    url = rigs.profiles()["ic7300"]["bridge_url"]
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, url + path, json=payload)
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return {"error": f"Mac-Brücke nicht erreichbar ({url}): {exc.__class__.__name__}", "unreachable": True}


def _rig_state(profile: dict) -> dict:
    if not profile.get("configured"):
        return {"reachable": False, "error": "nicht eingerichtet"}
    client = rig_control.client_for(profile)
    try:
        freq = client.get_frequency()
        mode, passband = client.get_mode()
        return {"reachable": True, "frequency_hz": freq, "mode": mode, "passband_hz": passband}
    except RigControlError as exc:
        return {"reachable": False, "error": str(exc)}


@router.get("/api/rigs")
async def rigs_overview(details: int = 0) -> dict:
    profiles = rigs.profiles()
    out = []
    for p in profiles.values():
        entry = rigs.public_profile(p)
        if details:
            entry["state"] = await asyncio.to_thread(_rig_state, p)
        out.append(entry)
    result = {"active": rigs.active_id(), "rigs": out, "settings": {"ic7300_host": rigs.load_settings().get("ic7300_host", "")}}
    if details:
        result["bridge"] = await _bridge("GET", "/status")
        if rigs.active_id() == "ic7300" and rigs.profiles()["ic7300"]["configured"] \
                and isinstance(result["bridge"], dict) and result["bridge"].get("unreachable"):
            result["bridge_start_requested"] = _request_bridge_start()
            result["bridge_start"] = _wake_info()
        if rigs.active_profile()["tuner"]:
            try:
                result["tuner"] = await asyncio.to_thread(rig_control.tuner_state)
            except RigControlError:
                result["tuner"] = None
    return result


async def _stop_activities(reason: str) -> None:
    # spät importieren: die Dienste leben in main.py-nahen Modulen
    from app.services.live_observer import live_observer
    from app.services.relais_scan import relais_scanner
    from app.services.rig_tracking import tracking_session

    live_observer.stop(stop_tracking=False)
    tracking_session.stop()
    relais_scanner.stop(reason)
    await digimode.stop_quietly()


@router.post("/api/rigs/select")
async def rigs_select(payload: dict) -> dict:
    rid = str(payload.get("rig") or "")
    if rid not in rigs.profiles():
        raise HTTPException(status_code=400, detail="Unbekanntes Funkgerät.")
    if rid != rigs.active_id():
        await _stop_activities("Funkgerät gewechselt")
        rigs.save_settings({"active": rid})
    p = rigs.active_profile()
    note = f"{p['name']} ist jetzt aktiv."
    if not p["configured"]:
        note += " Bitte noch die Adresse des Macs eintragen."
    elif rid == "ic7300":
        st = await _bridge("GET", "/status")
        if isinstance(st, dict) and st.get("unreachable"):
            _request_bridge_start(force=True)
            note += " Die Brücke auf dem Mac wird gestartet – bitte ein paar Sekunden warten."
    return {"ok": True, "active": rid, "message": note}


@router.post("/api/rigs/settings")
async def rigs_settings(payload: dict) -> dict:
    changes = {}
    if "ic7300_host" in payload:
        changes["ic7300_host"] = _check_host(str(payload.get("ic7300_host") or ""))
    rigs.save_settings(changes)
    return await rigs_overview(details=1)


@router.post("/api/rigs/power")
async def rigs_power(payload: dict) -> dict:
    """Leistungsgrenze des IC-7300 (wird in der Mac-Brücke durchgesetzt)."""
    try:
        watts = int(float(payload.get("max_power_w")))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Leistung in Watt angeben.") from exc
    if not 1 <= watts <= 100:
        raise HTTPException(status_code=400, detail="Leistungsgrenze muss zwischen 1 und 100 W liegen.")
    res = await _bridge("POST", "/config", {"max_power_w": watts})
    if res is None:
        raise HTTPException(status_code=400, detail="IC-7300 ist noch nicht eingerichtet.")
    if res.get("unreachable"):
        raise HTTPException(status_code=502, detail=res["error"])
    return {"ok": True, "bridge": res}


@router.post("/api/rigs/tuner")
async def rigs_tuner(payload: dict) -> dict:
    """Tuner des aktiven Geräts: on / off / tune (Abstimmen sendet kurz einen Träger)."""
    p = rigs.active_profile()
    if not p["tuner"]:
        raise HTTPException(status_code=400, detail=f"{p['name']} hat keinen eingebauten Tuner.")
    action = str(payload.get("action") or "")
    if action not in ("on", "off", "tune"):
        raise HTTPException(status_code=400, detail="Unbekannte Tuner-Funktion.")

    def _run() -> dict:
        if action in ("on", "off"):
            rig_control.set_tuner(action == "on")
            return {"state": rig_control.tuner_state()}
        freq = rig_control.get_frequency()
        rig_control.tune()
        t0 = time.time()
        state = 2
        time.sleep(0.8)
        while time.time() - t0 < 15:
            state = rig_control.tuner_state()
            if state != 2:
                break
            time.sleep(0.5)
        return {"state": state, "seconds": round(time.time() - t0, 1), "frequency_hz": freq}

    try:
        result = await asyncio.to_thread(_run)
    except RigControlError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if action == "tune":
        mhz = f"{result['frequency_hz'] / 1e6:.3f}".replace(".", ",")
        secs = f"{result['seconds']:.1f}".replace(".", ",")
        if result["state"] == 1:
            result["message"] = f"Abgestimmt auf {mhz} MHz ({secs} s). Der IC-7300 merkt sich die Werte."
        elif result["state"] == 2:
            result["message"] = "Abstimmen dauert ungewöhnlich lange – bitte am Gerät prüfen."
        else:
            result["message"] = f"Abstimmen auf {mhz} MHz fehlgeschlagen (SWR zu hoch?) – Tuner überbrückt."
    return {"ok": True, **result}


@router.get("/api/rigs/volume")
async def rigs_volume_get() -> dict:
    p = rigs.active_profile()
    if not p.get("volume"):
        return {"supported": False, "rig": p["name"]}

    def _read() -> dict:
        return {"af": rig_control.get_level("AF"), "usb_af": rig_control.get_level("USBAF")}

    try:
        return {"supported": True, "rig": p["name"], **(await asyncio.to_thread(_read))}
    except RigControlError as exc:
        return {"supported": True, "rig": p["name"], "error": str(exc)}


@router.post("/api/rigs/volume")
async def rigs_volume_set(payload: dict) -> dict:
    """Lautstärke (AF-Regler) bzw. USB-Pegel zum Mac des aktiven Geräts, je 0..1."""
    p = rigs.active_profile()
    if not p.get("volume"):
        raise HTTPException(status_code=400, detail=f"Lautstärke lässt sich am {p['name']} nicht fernsteuern.")

    def _set() -> None:
        for key, name in (("af", "AF"), ("usb_af", "USBAF")):
            if key in payload:
                rig_control.set_level(name, float(payload[key]))

    try:
        await asyncio.to_thread(_set)
    except (RigControlError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return await rigs_volume_get()


@router.get("/rigs")
async def rigs_page(request: Request):
    from app import main as m

    return m.templates.TemplateResponse(
        name="rigs.html",
        context={
            "request": request,
            "app_name": m.APP_NAME,
            "app_slogan": m.APP_SLOGAN,
            "version": m.VERSION,
            "codename": m.CODENAME,
        },
    )


@router.post("/api/rigs/ic7300/start")
async def rigs_ic7300_start() -> dict:
    """Mac-Brücke von Hand anstoßen (startet nur, wenn sie nicht schon läuft)."""
    if not rigs.profiles()["ic7300"]["configured"]:
        raise HTTPException(status_code=400, detail="Bitte zuerst die Adresse des Macs eintragen.")
    return {"ok": _request_bridge_start(force=True), "last": _wake_info()}

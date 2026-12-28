"""app/services/rigs.py

Funkgeräte in OrbitHub: IC-705 (WLAN, kappanhang auf dem Q8B) und IC-7300
(USB am Mac, tools/ic7300/rig7300_bridge.py). Genau ein Gerät ist „aktiv“;
alle Funktionen (Doppler, Live-Beobachtung, Handbetrieb, Relais-Scan,
Digimode) arbeiten mit dem aktiven Gerät.

Einstellungen in data/rig-settings.json:
  {"active": "ic705", "ic7300_host": "192.168.178.x"}
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from app.config import DATA_DIR

SETTINGS_FILE = Path(DATA_DIR) / "rig-settings.json"
_lock = threading.Lock()
_cache: dict | None = None
_cache_mtime = 0.0

DOCKER_HOST = "host.docker.internal"

# Frequenzbereiche (Hz), in denen das Gerät empfangen kann
_IC705_RANGES = [(30_000, 199_999_000), (400_000_000, 470_000_000)]
_IC7300_RANGES = [(30_000, 74_800_000)]

# Amateurfunkbänder, die das Gerät senden kann (für Anzeige/Digimode-Auswahl)
_HF_BANDS = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"]


def _defaults() -> dict:
    return {"active": "ic705", "ic7300_host": os.environ.get("IC7300_HOST", "")}


def load_settings() -> dict:
    global _cache, _cache_mtime
    with _lock:
        try:
            mtime = SETTINGS_FILE.stat().st_mtime
        except OSError:
            mtime = 0.0
        if _cache is None or mtime != _cache_mtime:
            data = _defaults()
            if mtime:
                try:
                    data.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    pass
            _cache, _cache_mtime = data, mtime
        return dict(_cache)


def save_settings(changes: dict) -> dict:
    global _cache
    data = load_settings()
    data.update(changes)
    with _lock:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
        _cache = None
    return load_settings()


def profiles() -> dict[str, dict]:
    s = load_settings()
    mac = (s.get("ic7300_host") or "").strip()
    return {
        "ic705": {
            "id": "ic705",
            "name": "IC-705",
            "connection": "WLAN · kappanhang auf dem Q8B",
            "host": os.environ.get("RIGCTLD_HOST", DOCKER_HOST),
            "port": int(os.environ.get("RIGCTLD_PORT", "4532")),
            "digimode_url": os.environ.get("DIGIMODE_URL", f"http://{DOCKER_HOST}:8767").rstrip("/"),
            "audio_port": 8766,
            "bridge_url": None,
            "ranges_hz": _IC705_RANGES,
            "bands": _HF_BANDS + ["2m", "70cm"],
            "vhf_uhf": True,
            "tuner": False,
            "volume": False,
            "max_power_w": 10,
            "configured": True,
        },
        "ic7300": {
            "id": "ic7300",
            "name": "IC-7300",
            "connection": "USB am Mac · OrbitHub-Brücke",
            "host": mac or "0.0.0.0",
            "port": 4533,
            "digimode_url": os.environ.get("DIGIMODE_7300_URL", f"http://{DOCKER_HOST}:8768").rstrip("/"),
            "audio_port": 8769,
            "bridge_url": f"http://{mac}:4542" if mac else None,
            "ranges_hz": _IC7300_RANGES,
            "bands": list(_HF_BANDS),
            "vhf_uhf": False,
            "tuner": True,
            "volume": True,
            "max_power_w": 100,
            "configured": bool(mac),
        },
    }


def active_id() -> str:
    rid = load_settings().get("active") or "ic705"
    return rid if rid in ("ic705", "ic7300") else "ic705"


def active_profile() -> dict:
    return profiles()[active_id()]


def public_profile(p: dict) -> dict:
    """Für die Oberfläche (ohne interne URLs)."""
    return {k: p[k] for k in ("id", "name", "connection", "bands", "vhf_uhf", "tuner", "volume", "max_power_w", "configured", "audio_port")} | {
        "ranges_mhz": [[a / 1e6, b / 1e6] for a, b in p["ranges_hz"]],
    }


def in_range(p: dict, hz: int | float) -> bool:
    return any(a <= hz <= b for a, b in p["ranges_hz"])


def range_text(p: dict) -> str:
    def mhz(v: float) -> str:
        return f"{v / 1e6:.3f}".rstrip("0").rstrip(".").replace(".", ",")
    return " und ".join(f"{mhz(a)}–{mhz(b)} MHz" for a, b in p["ranges_hz"])

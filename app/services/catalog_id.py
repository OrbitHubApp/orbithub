"""Einheitliche Katalognummern.

Seit 2026 vergibt der NORAD-Katalog Nummern ab 100000. Im TLE-Format ist nur
Platz fuer fuenf Zeichen, dort stehen sie als "Alpha-5": 101397 -> "A1397"
(ohne die Buchstaben I und O). SatNOGS und AMSAT fuehren dagegen die lange
Zahl. OrbitHub rechnet intern immer mit der TLE-Schreibweise.
"""
from __future__ import annotations

_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def catalog_id(value: object) -> str:
    """101397 -> "A1397"; alles andere bleibt, wie es ist."""
    text = str(value if value is not None else "").strip()
    if text.isdigit() and 100000 <= int(text) < 340000:
        number = int(text)
        return f"{_LETTERS[number // 10000 - 10]}{number % 10000:04d}"
    return text


def catalog_number(value: object) -> str:
    """"A1397" -> "101397" (zum Anzeigen); alles andere bleibt."""
    text = str(value if value is not None else "").strip().upper()
    if len(text) == 5 and text[0] in _LETTERS and text[1:].isdigit():
        return str((_LETTERS.index(text[0]) + 10) * 10000 + int(text[1:]))
    return text


def rekey(table: dict) -> dict:
    """Schluessel einer Nummer->Wert-Tabelle auf die TLE-Schreibweise bringen."""
    return {catalog_id(key): value for key, value in table.items()}

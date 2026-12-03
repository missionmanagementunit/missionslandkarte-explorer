"""
Ortsmittelpunkt je Gemeindekennziffer (gkz) — die Rückfallebene für Organisationen ohne Adresse.

Der Datenbank-Export kennt für die meisten Nicht-EU-Beteiligungen nur die Gemeinde (gkz, Statistik Austria,
Gebietsstand 2026). Dieses Skript fragt OpenStreetMap (Nominatim) einmal je gkz nach der Gemeinde und
übernimmt einen Treffer nur, wenn die OSM-Gemeindegrenze dieselbe Kennziffer trägt (Tag ref:at:gkz).
Der Punkt ist der Ortsmittelpunkt, den OSM der Gemeinde zuordnet (Hauptort), nicht die Flächenmitte.

Jedes Ergebnis — auch Fehlschläge — landet in build_inputs/municipality_centres.json.

Ausführung (braucht Netz, ~1 Anfrage pro Sekunde laut Nominatim-Nutzungsrichtlinie):
    .venv/bin/python geocode_municipalities.py            # nur noch nicht abgefragte Kennziffern
    .venv/bin/python geocode_municipalities.py --retry    # auch frühere Fehlschläge erneut abfragen
"""

import datetime
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from dotenv import load_dotenv

from geocode_orgs import NOMINATIM_URL, REQUEST_INTERVAL_S, REQUEST_TIMEOUT_S, USER_AGENT

PROJECT_DIR = Path(__file__).resolve().parent
ENV_FILE = PROJECT_DIR / ".env"
CACHE_FILE = PROJECT_DIR / "build_inputs" / "municipality_centres.json"
CANDIDATES = 5   # mehrere Treffer holen: gleichnamige Gemeinden (z. B. "Sankt Johann") stehen oft vorne
RETRY_WAITS_S = (30, 120, 300)   # Netz- oder Serverfehler: warten und erneut versuchen, dann abbrechen


def load_export_dir():
    """Read EXPORT_DIR from .env and fail clearly if it is missing."""
    load_dotenv(ENV_FILE)
    value = os.environ.get("EXPORT_DIR")
    if not value or not Path(value).is_dir():
        raise SystemExit(f"EXPORT_DIR fehlt oder ist kein Ordner — in {ENV_FILE.name} eintragen (siehe .env.example)")
    return Path(value)


def municipalities_in_export(export_dir):
    """Distinct (gkz, gemeinde, bundesland) of all participations in the export."""
    found = {}
    with open(export_dir / "participations.jsonl", encoding="utf-8") as f:
        for line in f:
            p = json.loads(line)
            if p["gkz"]:
                found[p["gkz"]] = (p["gemeinde"], p["bundesland_from_gkz"])
    return found


def nominatim_candidates(params):
    """Query Nominatim via curl with OSM extra tags; returns the list of hits. Retries, then raises."""
    query = urllib.parse.urlencode({**params, "format": "jsonv2", "limit": CANDIDATES, "extratags": 1,
                                    "countrycodes": "at"})
    for attempt, wait in enumerate((*RETRY_WAITS_S, None), 1):
        try:
            result = subprocess.run(
                ["curl", "-sS", "--max-time", str(REQUEST_TIMEOUT_S), "-A", USER_AGENT, f"{NOMINATIM_URL}?{query}"],
                capture_output=True, text=True, check=True)
            return json.loads(result.stdout)
        except (subprocess.CalledProcessError, json.JSONDecodeError) as err:
            if wait is None:
                raise
            print(f"  Nominatim-Fehler ({type(err).__name__}), Versuch {attempt} — warte {wait} s", flush=True)
            time.sleep(wait)


def lookup(gkz, gemeinde, bundesland):
    """Find the OSM municipality whose ref:at:gkz equals gkz; returns the cache record."""
    queries = [
        {"q": f"{gemeinde}, {bundesland}", "featureType": "settlement"},
        {"city": gemeinde, "state": bundesland},
        {"q": gemeinde},
    ]
    if gemeinde.startswith("Sankt "):
        # OSM schreibt manche Gemeinden abgekürzt ("St. Peter ob Judenburg"), Statistik Austria nie
        queries.append({"q": f"St. {gemeinde[len('Sankt '):]}, {bundesland}"})
    for params in queries:
        hits = nominatim_candidates(params)
        time.sleep(REQUEST_INTERVAL_S)
        for hit in hits:
            if (hit.get("extratags") or {}).get("ref:at:gkz") == gkz:
                return {"gemeinde": gemeinde, "bundesland": bundesland,
                        "lat": round(float(hit["lat"]), 5), "lng": round(float(hit["lon"]), 5),
                        "osm": f"{hit['osm_type']}/{hit['osm_id']}", "osm_name": hit.get("name")}
    return {"gemeinde": gemeinde, "bundesland": bundesland, "lat": None, "lng": None,
            "reason": "keine OSM-Gemeinde mit dieser Kennziffer gefunden"}


def main():
    """Look up every municipality code of the export that is not cached yet."""
    retry = "--retry" in sys.argv
    wanted = municipalities_in_export(load_export_dir())
    cache = json.loads(CACHE_FILE.read_text(encoding="utf-8")) if CACHE_FILE.exists() else {}
    todo = [g for g in sorted(wanted) if g not in cache or (retry and cache[g]["lat"] is None)]
    print(f"{len(wanted)} Kennziffern im Export, {len(todo)} abzufragen")
    for i, gkz in enumerate(todo, 1):
        record = lookup(gkz, *wanted[gkz])
        record["checked"] = datetime.date.today().isoformat()
        cache[gkz] = record
        # Nach jedem Eintrag speichern: ein Abbruch kostet so nur die laufende Abfrage
        CACHE_FILE.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=1) + "\n",
                              encoding="utf-8")
        status = f"{record['lat']}, {record['lng']}" if record["lat"] is not None else record["reason"]
        print(f"[{i}/{len(todo)}] {gkz} {record['gemeinde']}: {status}", flush=True)
    missing = [g for g in wanted if cache[g]["lat"] is None]
    print(f"Fertig. Ohne Ortsmittelpunkt: {len(missing)} {missing}")


if __name__ == "__main__":
    main()

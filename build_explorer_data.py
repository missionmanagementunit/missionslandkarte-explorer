"""
Erzeugt die Daten des Explorers aus dem Export der Mission-Labeling-Datenbank und den CORDIS-Bulk-Exporten.

Eingaben (lokal, nichts davon wird eingecheckt):
  - EXPORT_DIR aus .env          Datenbank-Export: projects.jsonl, participations.jsonl, meta.json
                                 (welche Projekte, welche Mission, österreichische Beteiligte mit Gemeinde)
  - cache/cordis/<programm>/     CORDIS-Bulk-Exporte, geladen von ./fetch_sources.sh
Eingaben (eingecheckt, build_inputs/):
  - manual_projects.json         Projekte ohne Datenbank-Eintrag, von Hand gepflegt (E15)
  - org_addresses.json           recherchierte Adressen für Organisationen, die der Export nur mit Gemeinde kennt
  - municipality_centres.json    Ortsmittelpunkt je Gemeindekennziffer (geocode_municipalities.py)
  - org_geocodes.json            Adresskoordinaten für CORDIS-Organisationen auf Ortsebene (geocode_orgs.py)
  - city_coords.csv              Ortskoordinaten als Rückfallebene für CORDIS-Orte

Ausgaben (öffentlich, werden ausgeliefert):
  - data/projects.json        ein Eintrag pro Projekt
  - data/participations.json  ein Eintrag pro österreichischer Beteiligung — das sind die Punkte der Karte
  - data/abstracts.json       Kurzbeschreibung je Projekt, wird erst beim Öffnen einer Karte geladen
  - data/meta.json            Datenstand, Zählungen, Quellenangaben

Lokaler Bericht (nicht öffentlich): reports/explorer_build_report_<datum>.md

Grundsatz (E15): Der Export entscheidet, welche Projekte der Explorer zeigt und mit welcher Mission.
Für EU-Projekte bleibt CORDIS die Quelle für Rollen, Förderung je Organisation, genaue Daten, Adressen
und Kurzbeschreibung. Für alle anderen Quellen gilt der Export.

Standort einer Nicht-EU-Beteiligung, in dieser Reihenfolge:
  1. gleichnamige österreichische CORDIS-Organisation im selben Bundesland   geo_source "org_match"
  2. recherchierte und geprüfte Adresse (org_addresses.json)                 geo_source "address"
  3. Ortsmittelpunkt der Gemeinde (municipality_centres.json)                geo_source "municipality"
  4. kein Punkt, nur auf der Projektkarte                                     geo_source "none"

Ausführung:
    .venv/bin/python build_explorer_data.py
"""

import csv
import datetime
import html
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from geo_utils import bundesland_at, city_level_participations, load_bundesland_polygons, org_key

PROJECT_DIR = Path(__file__).resolve().parent
ENV_FILE = PROJECT_DIR / ".env"
CORDIS_DIR = PROJECT_DIR / "cache" / "cordis"
BUILD_INPUTS_DIR = PROJECT_DIR / "build_inputs"
CITY_COORDS_FILE = BUILD_INPUTS_DIR / "city_coords.csv"
# Adresskoordinaten für CORDIS-Organisationen auf Ortsebene — erzeugt von geocode_orgs.py (braucht Netz)
ORG_GEOCODES_FILE = BUILD_INPUTS_DIR / "org_geocodes.json"
MANUAL_PROJECTS_FILE = BUILD_INPUTS_DIR / "manual_projects.json"
ORG_ADDRESSES_FILE = BUILD_INPUTS_DIR / "org_addresses.json"
MUNICIPALITY_CENTRES_FILE = BUILD_INPUTS_DIR / "municipality_centres.json"
OUTPUT_DIR = PROJECT_DIR / "data"
REPORT_DIR = PROJECT_DIR / "reports"

# CORDIS-Ordnername -> Anzeigename des Rahmenprogramms
CORDIS_PROGRAMMES = {"HORIZON": "Horizon Europe", "h2020": "Horizon 2020"}

# project.csv von CORDIS setzt Semikolons im Feld "objective" nicht in Anführungszeichen.
# Davor stehen immer 15 Felder, danach 6 — alles dazwischen gehört zu "objective".
CORDIS_FIELDS_BEFORE_OBJECTIVE = 15
CORDIS_FIELDS_AFTER_OBJECTIVE = 6

# NUTS-2-Code (erste 4 Zeichen) -> Bundesland
NUTS2_TO_BUNDESLAND = {
    "AT11": "Burgenland",
    "AT12": "Niederösterreich",
    "AT13": "Wien",
    "AT21": "Kärnten",
    "AT22": "Steiermark",
    "AT31": "Oberösterreich",
    "AT32": "Salzburg",
    "AT33": "Tirol",
    "AT34": "Vorarlberg",
}

# Quelle im Datenbank-Export -> Quelle im Explorer ("heu" = Horizon 2020 + Horizon Europe aus CORDIS)
EXPORT_SOURCES = {
    "heu": "eu_fp",
    "ffg": "ffg",
    "life": "life",
    "fwf": "fwf",
    "wwtf": "wwtf",
    "nzrl": "nzrl",
    "innovfund": "innovfund",
}
EU_EXPORT_SOURCE = "heu"

# Nur Projekte, die 2015 oder später beginnen (Entscheidung des Nutzers, 2026-12-03). Fehlt das Startjahr,
# zählt das Endjahr; Projekte ganz ohne Jahr fallen weg. Die manuellen Projekte sind davon ausgenommen.
MIN_START_YEAR = 2015
MANUAL_SOURCE = "other"

MISSION_ALIASES = {"waters": "water"}
MISSIONS = {"climate", "cities", "cancer", "soil", "water"}

# Ländernamen der Koordination im Export -> ISO-Code (wie CORDIS ihn liefert)
COUNTRY_CODES = {
    "Austria": "AT", "Australia": "AU", "Belgium": "BE", "Canada": "CA", "Denmark": "DK", "Germany": "DE",
    "Switzerland": "CH", "United Kingdom": "GB", "United States": "US",
}

# Reihenfolge der Beteiligten auf der Projektkarte
ROLE_ORDER = {
    "coordinator": 0,
    "sole_applicant": 0,
    "participant": 1,
    "partner": 1,
    "thirdParty": 2,
    "associatedPartner": 3,
    "internationalPartner": 4,
    None: 5,
}

CITY_ALIASES = {"Tulln": "Tulln an der Donau", "Villach-Innere Stadt": "Villach", "Vienna": "Wien"}

# CORDIS-Standorte, bei denen schon der NUTS-Code falsch ist — die allgemeine Regel
# (Punkt liegt nicht im angegebenen Bundesland -> Ortskoordinaten) greift dort nicht.
# Geprüft am 2026-10-22 anhand von Postleitzahl und Straße. coords None = CORDIS-Punkt ist richtig.
ORG_GEO_CORRECTIONS = {
    # NIEDERRANNA 41, 4085: Punkt stimmt, NUTS AT224 (Oststeiermark) ist falsch
    "903432102": {"city": "Niederranna", "bundesland": "Oberösterreich", "coords": None},
    # BRAND 44, 3531 (Waldhausen, Bezirk Zwettl): NUTS AT341 (Vorarlberg) und Punkt (OÖ) falsch
    "879870802": {"city": "Brand", "bundesland": "Niederösterreich", "coords": (48.5403, 15.3105)},
    # BODEN 34, 6731 (Sonntag, Großes Walsertal): NUTS AT130 (Wien) und Punkt (NÖ) falsch
    "912587350": {"city": "Sonntag", "bundesland": "Vorarlberg", "coords": (47.2378, 9.8959)},
}

# CORDIS setzt Organisationen ohne verwertbare Adresse auf den Mittelpunkt Österreichs (Pongau).
# Solche Koordinaten gelten als fehlend.
AT_COUNTRY_CENTROID = (47.20003, 13.19996)

# Manuelle Vorgaben je Projekt-ID (Stand 2026-10-13, wie in der Präsentation)
NAME_OVERRIDES = {"101104368": "AMooRe"}

# Ein CORDIS-Name gilt erst ab dieser Länge als "Mutter" einer Untereinheit ("TECHNISCHE UNIVERSITAT WIEN"
# für "… Institut für …") — kurze Namen wie "AIT" würden zu vieles treffen. Gleich wie beim Bau der Rechercheliste.
PARENT_NAME_MIN = 12

# Bedeutung des Projektbetrags für EU-Projekte — gleiche Bezeichnung wie budget_semantics im Export
EU_BUDGET_KIND = "eu_funding_to_austrian_participants"

# Natürliche Personen (meist Einzelunternehmen) übernimmt der Explorer so, wie die Förderstelle sie
# veröffentlicht — mit Namen (Entscheidung 2026-10-22). Für manche unterdrückt CORDIS die Adresse
# (kein Ort, Punkt im Landesmittelpunkt); die bekommen keinen Punkt auf der Karte (geo_source "none").

COORD_DECIMALS = 5     # ~1 m — genauer sind die Quellen nicht
FUNDING_DECIMALS = 2   # Cent

# Felder, in denen der ursprüngliche Standort erhalten bleibt, wenn ihn eine Adresse ersetzt (E13)
SOURCE_FIELDS = ("source_lat", "source_lng", "source_geo", "source_bundesland")


# ── Einlesen ───────────────────────────────────────────────────────────────────

def load_export_dir():
    """Read EXPORT_DIR from .env and fail clearly if it is missing."""
    load_dotenv(ENV_FILE)
    value = os.environ.get("EXPORT_DIR")
    if not value:
        raise SystemExit(f"EXPORT_DIR fehlt — .env.example nach {ENV_FILE.name} kopieren und Pfad eintragen.")
    path = Path(value)
    for name in ("projects.jsonl", "participations.jsonl", "meta.json"):
        if not (path / name).exists():
            raise SystemExit(f"{name} fehlt in EXPORT_DIR: {path}")
    return path


def read_jsonl(path):
    """Read a JSON Lines file into a list of dicts."""
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def project_year(project):
    """Year that decides the time filter: start year, else end year, else None."""
    return project["start_year"] or project["end_year"]


def in_time_window(project):
    """True if the export project starts in MIN_START_YEAR or later."""
    year = project_year(project)
    return year is not None and year >= MIN_START_YEAR


def load_export(export_dir):
    """Load and sanity-check the database export; prints shape and null counts of the key fields."""
    projects = read_jsonl(export_dir / "projects.jsonl")
    participations = read_jsonl(export_dir / "participations.jsonl")
    meta = json.loads((export_dir / "meta.json").read_text(encoding="utf-8"))
    print(f"Export Lauf {meta['run']} ({meta['run_date']}): {len(projects)} Projekte, {len(participations)} Beteiligungen")
    print("  Projekte je Quelle:", dict(Counter(p["source"] for p in projects)))
    for label, rows, fields in (("Projekte", projects, ("acronym", "title", "url", "start_year", "budget_eur")),
                                ("Beteiligungen", participations, ("org_name", "gkz", "bundesland_from_gkz", "city"))):
        print(f"  {label}, leere Felder:", {f: sum(r[f] in (None, "") for r in rows) for f in fields})

    if meta.get("projects") != len(projects) or meta.get("participations") != len(participations):
        raise SystemExit("Export unvollständig: Zeilenzahl weicht von meta.json ab")
    unknown = {p["source"] for p in projects} - set(EXPORT_SOURCES)
    if unknown:
        raise SystemExit(f"Unbekannte Quellen im Export: {unknown}")
    ids = Counter(p["project_id"] for p in projects)
    if max(ids.values()) > 1:
        raise SystemExit(f"Doppelte Projekt-IDs im Export: {[k for k, c in ids.items() if c > 1][:5]}")
    bad_missions = {p["mission"] for p in projects} - {"waters", *MISSIONS}
    if bad_missions:
        raise SystemExit(f"Unbekannte Missionen im Export: {bad_missions}")
    if any(p["label_status"] != "positive" for p in projects):
        raise SystemExit("Export enthält Projekte ohne positives Label")

    parts_by_project = defaultdict(list)
    for x in participations:
        if x["project_id"] not in ids:
            raise SystemExit(f"Beteiligung ohne Projekt im Export: {x['project_id']}")
        parts_by_project[x["project_id"]].append(x)

    kept = [p for p in projects if in_time_window(p)]
    dropped = Counter((p["source"], "ohne Jahr" if project_year(p) is None else f"vor {MIN_START_YEAR}")
                      for p in projects if not in_time_window(p))
    print(f"Zeitfilter ab {MIN_START_YEAR}: {len(kept)} von {len(projects)} Projekten bleiben; weggelassen: {dict(dropped)}")
    kept_ids = {p["project_id"] for p in kept}
    return kept, {pid: rows for pid, rows in parts_by_project.items() if pid in kept_ids}, meta


def read_cordis_csv(path, repair_objective):
    """Read a CORDIS bulk CSV with the csv module; optionally re-join an unquoted objective field."""
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f, delimiter=";")
        header = next(reader)
        rows, repaired = [], 0
        for row in reader:
            if len(row) != len(header):
                if not repair_objective:
                    raise ValueError(f"{path}: Zeile mit {len(row)} statt {len(header)} Feldern")
                cut_end = len(row) - CORDIS_FIELDS_AFTER_OBJECTIVE
                row = (row[:CORDIS_FIELDS_BEFORE_OBJECTIVE]
                       + [";".join(row[CORDIS_FIELDS_BEFORE_OBJECTIVE:cut_end])]
                       + row[cut_end:])
                repaired += 1
            rows.append(row)
    return pd.DataFrame(rows, columns=header), repaired


def load_cordis():
    """Load organisation and project tables of all CORDIS programmes plus their data dates."""
    orgs, projects, data_dates, repaired_total = [], [], {}, 0
    for folder, label in CORDIS_PROGRAMMES.items():
        org_df, _ = read_cordis_csv(CORDIS_DIR / folder / "organization.csv", repair_objective=False)
        prj_df, repaired = read_cordis_csv(CORDIS_DIR / folder / "project.csv", repair_objective=True)
        prj_df["programme_label"] = label
        orgs.append(org_df)
        projects.append(prj_df)
        repaired_total += repaired
        date_file = CORDIS_DIR / f"{folder}.last-modified"
        data_dates[folder] = date_file.read_text().strip() if date_file.exists() else ""
    return pd.concat(orgs, ignore_index=True), pd.concat(projects, ignore_index=True), data_dates, repaired_total


def load_city_coords():
    """Load the fallback table (city, bundesland) -> (lat, lng)."""
    table = {}
    with open(CITY_COORDS_FILE, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            table[(row["city"], row["bundesland"])] = (float(row["lat"]), float(row["lng"]))
    return table


def load_municipality_centres():
    """Load gkz -> (lat, lng) for every municipality that geocode_municipalities.py could place."""
    if not MUNICIPALITY_CENTRES_FILE.exists():
        raise SystemExit("build_inputs/municipality_centres.json fehlt — geocode_municipalities.py ausführen")
    data = json.loads(MUNICIPALITY_CENTRES_FILE.read_text(encoding="utf-8"))
    return {gkz: (r["lat"], r["lng"]) for gkz, r in data.items() if r["lat"] is not None}


def load_org_addresses():
    """Index the researched addresses by (normalised name, gkz) for every name the organisation goes by."""
    if not ORG_ADDRESSES_FILE.exists():
        print("Hinweis: build_inputs/org_addresses.json fehlt — Organisationen bleiben am Ortsmittelpunkt")
        return {}
    index = {}
    for record in json.loads(ORG_ADDRESSES_FILE.read_text(encoding="utf-8"))["addresses"]:
        for name in record["names"]:
            index[(normalise_name(name), record["gkz"])] = record
    return index


# ── Hilfsfunktionen ────────────────────────────────────────────────────────────

def normalise_name(name):
    """Fold an organisation name to a comparison key (case, umlauts, punctuation, bracketed suffixes)."""
    s = html.unescape(str(name)).upper()
    s = re.sub(r"\(.*?\)", " ", s)
    for a, b in (("Ä", "AE"), ("Ö", "OE"), ("Ü", "UE"), ("ß", "SS")):
        s = s.replace(a, b)
    # CORDIS schreibt Umlaute mal als "UE", mal als "U" — beides auf "U" bringen.
    for a, b in (("AE", "A"), ("OE", "O"), ("UE", "U")):
        s = s.replace(a, b)
    return re.sub(r"[^A-Z0-9]", "", s)


def parse_geolocation(value):
    """Parse CORDIS 'lat,lng' into a rounded tuple, or None when empty or set to the country centroid."""
    if not value or "," not in value:
        return None
    lat, lng = value.split(",", 1)
    coords = round(float(lat), COORD_DECIMALS), round(float(lng), COORD_DECIMALS)
    return None if coords == AT_COUNTRY_CENTROID else coords


def bundesland_from_nuts(code):
    """Map a NUTS code to its Bundesland, or None."""
    return NUTS2_TO_BUNDESLAND.get((code or "")[:4])


def display_city(city):
    """Title-case all-caps CORDIS city names ('WIEN' -> 'Wien') and apply CITY_ALIASES."""
    city = (city or "").strip()
    city = city.title() if city.isupper() else city
    return CITY_ALIASES.get(city, city)


def clean_text(value):
    """Collapse whitespace; return '' for missing values."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return re.sub(r"\s+", " ", html.unescape(str(value))).strip()


def to_amount(value):
    """Parse a funding value into a rounded float, or None when empty or zero."""
    if value is None or value == "" or (isinstance(value, float) and pd.isna(value)):
        return None
    amount = round(float(value), FUNDING_DECIMALS)
    return amount if amount > 0 else None


def eu_funding(role, ec_contribution):
    """Return (funding_eur, funding_status) for a CORDIS participation."""
    if role == "thirdParty":
        # Verbundene Dritte haben keinen eigenen Betrag; ihre Förderung läuft über den Partner.
        return None, "third_party"
    amount = to_amount(ec_contribution)
    if amount is not None:
        return amount, "amount"
    return None, "no_eu_funding"


def city_coords_for(city, bundesland, city_table):
    """Look up fallback coordinates by (city, bundesland), then by city alone if unambiguous."""
    city = CITY_ALIASES.get(city, city)
    if (city, bundesland) in city_table:
        return city_table[(city, bundesland)]
    candidates = [v for (c, _), v in city_table.items() if c.lower() == city.lower()]
    return candidates[0] if len(candidates) == 1 else None


def mission_key(value):
    """Normalise the mission key ('waters' -> 'water')."""
    value = str(value).strip()
    return MISSION_ALIASES.get(value, value)


def year_text(value):
    """Export years are integers or null; the explorer stores '2024' or ''."""
    return str(value) if value else ""


def empty_participation(project_id, name, role):
    """A participation record with every output field present and no location yet."""
    return {
        "project_id": project_id, "org_id": None, "name": name, "short_name": None, "role": role,
        "city": "", "bundesland": None, "lat": None, "lng": None, "geo_source": "none",
        "funding_eur": None, "funding_status": "unknown", "ended": False, "cordis_listed": False,
        **{field: None for field in SOURCE_FIELDS},
    }


# ── EU-Projekte (CORDIS) ───────────────────────────────────────────────────────

def fallback_point(city, bundesland, export_row, city_table, centres):
    """
    Point for a CORDIS organisation without usable coordinates: the municipality centre of the matching
    export row (same Bundesland), else the city table. Returns (coords, geo_source) or (None, None).
    """
    if export_row and export_row["gkz"] in centres and export_row["bundesland_from_gkz"] == bundesland:
        return centres[export_row["gkz"]], "municipality"
    coords = city_coords_for(city, bundesland, city_table) if bundesland else None
    return (coords, "city") if coords else (None, None)


def build_eu_projects(export_projects, export_parts, orgs, cordis_projects, city_table, centres, polygons,
                      report, missing_coords):
    """Build project, participation and abstract records for the EU projects of the export."""
    projects, participations, abstracts = [], [], {}
    orgs_by_project = {pid: grp for pid, grp in orgs.groupby("projectID")}
    cordis_by_id = cordis_projects.drop_duplicates("id").set_index("id")

    for ep in export_projects:
        pid = ep["project_id"]
        if pid not in cordis_by_id.index or pid not in orgs_by_project:
            raise SystemExit(f"EU-Projekt {pid} ({ep['acronym']}) fehlt in den CORDIS-Exporten — ./fetch_sources.sh ausführen?")
        cp = cordis_by_id.loc[pid]
        all_orgs = orgs_by_project[pid]
        coordinators = all_orgs[all_orgs["role"] == "coordinator"]
        if len(coordinators) != 1:
            raise SystemExit(f"EU-Projekt {pid}: {len(coordinators)} Koordinatoren in CORDIS statt genau einem")
        coord = coordinators.iloc[0]
        at_orgs = all_orgs[all_orgs["country"] == "AT"]
        # CORDIS führt verbundene Dritte einmal je Partner, mit dem sie verbunden sind (z. B. RESOLVE) —
        # auf der Karte zählt die Organisation einmal, mit ihrer wichtigsten Rolle.
        at_orgs = (at_orgs.assign(_rank=at_orgs["role"].map(lambda r: ROLE_ORDER.get(r, 5)))
                   .sort_values("_rank", kind="stable").drop_duplicates("organisationID"))
        if len(at_orgs) < (all_orgs["country"] == "AT").sum():
            report["cordis_duplicates"].append((pid, ep["acronym"], int((all_orgs["country"] == "AT").sum()), len(at_orgs)))

        # Export-Zeilen dienen hier nur als Gemeinde-Angabe für CORDIS-Organisationen ohne Ort
        export_by_name = {}
        for row in export_parts.get(pid, []):
            for name in (row["org_name_raw"], row["org_name"]):
                if name:
                    export_by_name.setdefault(normalise_name(name), row)
        export_orgs = {row["org_canonical_id"] for row in export_parts.get(pid, [])}
        if len(export_orgs) != at_orgs["organisationID"].nunique():
            report["export_vs_cordis"].append((pid, ep["acronym"], len(export_orgs), at_orgs["organisationID"].nunique()))

        budget = 0.0
        for _, org in at_orgs.iterrows():
            bundesland = bundesland_from_nuts(org["nutsCode"])
            city = display_city(org["city"])
            export_row = export_by_name.get(normalise_name(org["name"]))
            if not city and export_row and export_row["gkz"]:
                # CORDIS ohne Ort (unterdrückte Adresse) — die Gemeinde aus dem Export ist dann die beste Angabe.
                city = export_row["city"] or export_row["gemeinde"]
                bundesland = bundesland or export_row["bundesland_from_gkz"]
            coords, geo_source = parse_geolocation(org["geolocation"]), "cordis"
            if org["organisationID"] in ORG_GEO_CORRECTIONS:
                fix = ORG_GEO_CORRECTIONS[org["organisationID"]]
                city, bundesland = fix["city"], fix["bundesland"]
                if fix["coords"] is not None:
                    coords, geo_source = fix["coords"], "city"
                report["geo_corrected"].append((pid, ep["acronym"], org["name"], city, bundesland))
            elif coords is None and not city:
                # CORDIS veröffentlicht weder Punkt noch Ort (so bei manchen Einzelunternehmen) — kein Punkt.
                geo_source = "none"
                report["unlocatable"].append((pid, ep["acronym"], org["name"], org["role"]))
            elif coords is None:
                coords, geo_source = fallback_point(city, bundesland, export_row, city_table, centres)
            elif bundesland and bundesland_at(coords[0], coords[1], polygons) != bundesland:
                # CORDIS hat die Adresse im falschen Ort gefunden (z. B. "Wien…" in Wiener Neustadt).
                report["coords_replaced"].append((pid, ep["acronym"], org["name"], coords,
                                                  bundesland_at(coords[0], coords[1], polygons), bundesland))
                coords, geo_source = fallback_point(city, bundesland, export_row, city_table, centres)
            if coords is None and geo_source != "none":
                missing_coords.append((pid, ep["acronym"], org["name"], city, bundesland))
                continue
            if bundesland is None and coords is not None:
                bundesland = bundesland_at(coords[0], coords[1], polygons)
                report["bundesland_from_point"].append((pid, ep["acronym"], org["name"], org["nutsCode"], bundesland))

            funding_eur, funding_status = eu_funding(org["role"], org["ecContribution"])
            budget += funding_eur or 0.0
            participations.append({
                **empty_participation(pid, clean_text(org["name"]), org["role"]),
                "org_id": org["organisationID"],
                "short_name": clean_text(org["shortName"]) or None,
                "city": city,
                "bundesland": bundesland,
                "lat": coords[0] if coords else None,
                "lng": coords[1] if coords else None,
                "geo_source": geo_source,
                "funding_eur": funding_eur,
                "funding_status": funding_status,
                "ended": org["endOfParticipation"] == "true",
                "cordis_listed": True,
            })

        projects.append({
            "id": pid,
            "acronym": NAME_OVERRIDES.get(pid, clean_text(ep["acronym"]) or clean_text(cp["acronym"])),
            "title": clean_text(cp["title"]),
            "mission": mission_key(ep["mission"]),
            "source": "eu_fp",
            "programme": cp["programme_label"],
            "start": cp["startDate"][:10],
            "end": cp["endDate"][:10],
            "link": f"https://cordis.europa.eu/project/id/{pid}",
            "coordinator": {"name": clean_text(coord["name"]), "country": coord["country"]},
            "partners_complete": True,
            "budget_eur": round(budget, FUNDING_DECIMALS),
            "budget_kind": EU_BUDGET_KIND,
        })
        objective = clean_text(cp["objective"]) or clean_text(ep["abstract_en"])
        if objective:
            abstracts[pid] = {"lang": "en", "text": objective}
        else:
            report["missing_abstract"].append((pid, ep["acronym"]))

    return projects, participations, abstracts


# ── Alle anderen Quellen (Datenbank-Export) ────────────────────────────────────

def build_org_index(orgs):
    """Index all Austrian CORDIS organisations by normalised name -> (org_id, most common coordinates, short name)."""
    at = orgs[(orgs["country"] == "AT") & (orgs["geolocation"] != "")]
    index = {}
    for key, grp in at.groupby(at["name"].map(normalise_name)):
        coords = Counter(parse_geolocation(g) for g in grp["geolocation"]).most_common(1)[0][0]
        if coords is None:
            continue   # nur der Landesmittelpunkt — kein Standort
        org_id = grp["organisationID"].mode().iloc[0]
        short_names = grp["shortName"][grp["shortName"] != ""]
        short_name = clean_text(short_names.mode().iloc[0]) if len(short_names) else None
        index[key] = (org_id, coords, short_name)
    return index


def build_parent_index(org_index):
    """Long CORDIS name keys grouped by their first PARENT_NAME_MIN characters, longest first."""
    index = defaultdict(list)
    for key in sorted((k for k in org_index if len(k) >= PARENT_NAME_MIN), key=len, reverse=True):
        index[key[:PARENT_NAME_MIN]].append(key)
    return index


def parent_point(key, org_index, geocodes):
    """Best point of a CORDIS organisation: its geocoded address if there is one, else its CORDIS point."""
    org_id, coords, _ = org_index[key]
    record = geocodes.get(org_id) or {}
    return (record["lat"], record["lng"]) if record.get("lat") is not None else coords


def names_by_organisation(export_parts):
    """Every name an organisation goes by in the export (canonical and as written by each source)."""
    names = defaultdict(set)
    for rows in export_parts.values():
        for row in rows:
            names[row["org_canonical_id"]].update(n for n in (row["org_name"], row["org_name_raw"]) if n)
    return names


def one_row_per_org(rows):
    """
    The export lists one row per organisation *row* of the source; institutes merged into one entity
    therefore appear twice. Keep one row per organisation, the coordinator row first.
    """
    best = {}
    for row in rows:
        key = row["org_canonical_id"]
        if key not in best or (row["role"] == "coordinator" and best[key]["role"] != "coordinator"):
            best[key] = row
    return list(best.values())


def export_coordinator(ep, parts):
    """Coordinator object for the project card: from the export's list, or the single FFG applicant."""
    names = [clean_text(c["name"]) for c in ep["coordinators"] if c.get("name")]
    if names:
        countries = {c.get("country") for c in ep["coordinators"]}
        country = COUNTRY_CODES.get(countries.pop()) if len(countries) == 1 else None
        return {"name": "; ".join(names), "country": country}
    leads = [p for p in parts if p["role"] == "sole_applicant"]
    return {"name": leads[0]["name"], "country": "AT"} if leads else None


def place_export_row(part, row, names, lookups, polygons, report):
    """Set the location of one export participation (see the order in the module docstring)."""
    org_index, parent_index, geocodes, centres, addresses = lookups
    gkz, bundesland = row["gkz"], row["bundesland_from_gkz"]
    part["city"] = row["city"] or row["gemeinde"] or ""
    part["bundesland"] = bundesland
    if not bundesland:
        # Ohne Gemeinde (WWTF veröffentlicht keine Standorte; FWF-Forschungsstätten im Ausland) — nur Karte.
        report["no_municipality"].append((part["project_id"], part["name"], part["city"] or "–"))
        return
    keys = sorted({normalise_name(n) for n in names})
    part["_names"] = sorted(names)   # für apply_address_geocodes; wird vor dem Schreiben entfernt

    match = next((org_index[k] for k in keys if k in org_index), None)
    if match and bundesland_at(match[1][0], match[1][1], polygons) == bundesland:
        part["org_id"], part["short_name"] = match[0], match[2]
        part["lat"], part["lng"], part["geo_source"] = match[1][0], match[1][1], "org_match"
        return
    if match:
        report["name_match_other_bundesland"].append((part["project_id"], part["name"], bundesland,
                                                      bundesland_at(match[1][0], match[1][1], polygons)))

    # Untereinheit einer CORDIS-Organisation ("TU Wien Institut für …") -> Standort der Mutter.
    # Keine org_id: Institut und Universität dürfen nebeneinander im selben Projekt stehen.
    parent = next((c for k in keys for c in parent_index.get(k[:PARENT_NAME_MIN], ()) if k != c and k.startswith(c)), None)
    if parent:
        point = parent_point(parent, org_index, geocodes)
        if bundesland_at(point[0], point[1], polygons) == bundesland:
            part["lat"], part["lng"], part["geo_source"] = point[0], point[1], "org_match"
            report["parent_match"].append((part["project_id"], part["name"], parent))
            return

    if gkz not in centres:
        report["no_centre"].append((part["project_id"], part["name"], gkz, row["gemeinde"]))
        return
    part["lat"], part["lng"] = centres[gkz]
    part["geo_source"] = "municipality"

    address = next((addresses[(k, gkz)] for k in keys if (k, gkz) in addresses), None)
    if address is None:
        return
    target = address.get("bundesland") or bundesland
    if bundesland_at(address["lat"], address["lng"], polygons) != target:
        report["address_rejected"].append((part["project_id"], part["name"], address["address"], target))
        return
    part["source_lat"], part["source_lng"], part["source_geo"] = part["lat"], part["lng"], "municipality"
    part["lat"], part["lng"], part["geo_source"] = address["lat"], address["lng"], "address"
    if target != bundesland:
        # Adresse bestätigt ein anderes Bundesland als die Gemeindekennziffer (vom Nutzer entschieden)
        part["source_bundesland"], part["bundesland"] = bundesland, target
        report["bundesland_corrected"].append((part["project_id"], part["name"], bundesland, target))
    if address.get("city"):
        part["city"] = address["city"]
    report["research_address"].append((part["project_id"], part["name"], address["address"]))


def build_export_projects(export_projects, export_parts, lookups, polygons, report):
    """Build records for all non-EU sources straight from the export."""
    projects, participations, abstracts = [], [], {}
    org_names = names_by_organisation(export_parts)
    for ep in export_projects:
        pid = ep["project_id"]
        source = EXPORT_SOURCES[ep["source"]]
        rows = one_row_per_org(export_parts.get(pid, []))
        if len(rows) != len(export_parts.get(pid, [])):
            report["merged_rows"].append((pid, ep["acronym"] or ep["title"][:40], len(export_parts[pid]), len(rows)))
        # FFG führt Einzelantragsteller als "participant" ohne Koordination
        sole = source == "ffg" and len(rows) == 1 and rows[0]["role"] != "coordinator"

        parts = []
        for row in rows:
            role = "sole_applicant" if sole else row["role"]
            part = empty_participation(pid, clean_text(row["org_name"]), role)
            part["funding_status"] = "not_public" if source == "ffg" else "project_level"
            place_export_row(part, row, org_names[row["org_canonical_id"]], lookups, polygons, report)
            parts.append(part)
        if not parts:
            report["no_participants"].append((pid, ep["acronym"] or ep["title"][:40], source))
        participations += parts

        title = clean_text(ep["title"])
        projects.append({
            "id": pid,
            "acronym": NAME_OVERRIDES.get(pid, clean_text(ep["acronym"]) or title),
            "title": title,
            "mission": mission_key(ep["mission"]),
            "source": source,
            "programme": clean_text(ep["programme"]),
            "start": year_text(ep["start_year"]),
            "end": year_text(ep["end_year"]),
            "link": clean_text(ep["url"]),
            "coordinator": export_coordinator(ep, parts),
            "partners_complete": True,
            "budget_eur": ep["budget_eur"],
            "budget_kind": None if ep["budget_semantics"] == "not_public" else ep["budget_semantics"],
        })
        text_de, text_en = clean_text(ep["abstract_de"]), clean_text(ep["abstract_en"])
        if text_de or text_en:
            abstracts[pid] = {"lang": "de" if text_de else "en", "text": text_de or text_en}
        else:
            report["missing_abstract"].append((pid, ep["acronym"] or title[:40]))
    return projects, participations, abstracts


# ── Von Hand gepflegte Projekte ────────────────────────────────────────────────

def build_manual_projects(org_index, city_table, polygons, report, missing_coords):
    """Projects without a database entry (build_inputs/manual_projects.json), placed like before E15."""
    data = json.loads(MANUAL_PROJECTS_FILE.read_text(encoding="utf-8"))
    projects, participations, abstracts = [], [], {}
    for entry in data["projects"]:
        project = {**entry["project"], "source": MANUAL_SOURCE, "budget_eur": None, "budget_kind": None}
        pid = project["id"]
        for given in entry["participations"]:
            part = empty_participation(pid, given["name"], given["role"])
            part.update(short_name=given["short_name"], city=given["city"], bundesland=given["bundesland"])
            match = org_index.get(normalise_name(given["name"]))
            if match and bundesland_at(match[1][0], match[1][1], polygons) == given["bundesland"]:
                part["org_id"], part["short_name"] = match[0], part["short_name"] or match[2]
                (part["lat"], part["lng"]), part["geo_source"] = match[1], "org_match"
            else:
                coords = city_coords_for(given["city"], given["bundesland"], city_table)
                if coords is None:
                    missing_coords.append((pid, project["acronym"], given["name"], given["city"], given["bundesland"]))
                    continue
                (part["lat"], part["lng"]), part["geo_source"] = coords, "city"
            participations.append(part)
        projects.append(project)
        if entry.get("abstract"):
            abstracts[pid] = entry["abstract"]
        else:
            report["missing_abstract"].append((pid, project["acronym"]))
    return projects, participations, abstracts


# ── Adressen aus geocode_orgs.py ───────────────────────────────────────────────

def apply_address_geocodes(participations, polygons, report):
    """
    Replace city-level dots with the geocoded address of their organisation, where one was found.
    The original point is kept in source_lat/source_lng/source_geo (and source_bundesland if corrected).
    """
    if not ORG_GEOCODES_FILE.exists():
        print("Hinweis: build_inputs/org_geocodes.json fehlt — Punkte auf Ortsebene bleiben (geocode_orgs.py ausführen)")
        return
    cache = json.loads(ORG_GEOCODES_FILE.read_text(encoding="utf-8"))
    # Dieselbe Organisation kann im Cache unter anderer Schreibweise stehen ("IBO …" im Workbook, "Ibo …" im Export)
    by_name = {}
    for record in cache.values():
        if record.get("lat") is not None:
            by_name.setdefault(normalise_name(record["name"]), record)
    for p in city_level_participations(participations):
        if p["geo_source"] == "address":
            continue   # schon eine geprüfte Adresse — der ursprüngliche Punkt steht bereits in source_*
        record = cache.get(org_key(p))
        if not record or record.get("lat") is None:
            record = next((by_name[k] for k in map(normalise_name, p.get("_names", [p["name"]])) if k in by_name), record)
        if not record or record.get("lat") is None:
            report["still_city_level"].append((p["project_id"], p["name"], p["city"],
                                               (record or {}).get("reason", "nicht abgefragt")))
            continue
        corrected = record.get("bundesland_corrected")
        if corrected == p["bundesland"]:
            corrected = None   # stimmt schon — nichts zu korrigieren
        if corrected and "_names" in p:
            # Export-Organisation: das Bundesland der Gemeindekennziffer gilt; eine Cache-Korrektur nicht übernehmen
            report["still_city_level"].append((p["project_id"], p["name"], p["city"], f"Adresse in {corrected}, Gemeinde in {p['bundesland']}"))
            continue
        if corrected and bundesland_at(record["lat"], record["lng"], polygons) == corrected:
            # Adresse samt Postleitzahl bestätigt ein anderes Bundesland als angegeben (siehe geocode_orgs.py)
            report["bundesland_corrected"].append((p["project_id"], p["name"], p["bundesland"], corrected))
            p["source_bundesland"] = p["bundesland"]
            p["bundesland"] = corrected
        # Nochmals prüfen: der Treffer muss im Bundesland der Beteiligung liegen
        if bundesland_at(record["lat"], record["lng"], polygons) != p["bundesland"]:
            report["still_city_level"].append((p["project_id"], p["name"], p["city"], "anderes Bundesland"))
            continue
        p["source_lat"], p["source_lng"], p["source_geo"] = p["lat"], p["lng"], p["geo_source"]
        p["lat"], p["lng"], p["geo_source"] = record["lat"], record["lng"], "address"
        report["address_geocoded"].append((p["project_id"], p["name"], record.get("query", "")))


# ── Ausgabe ────────────────────────────────────────────────────────────────────

def write_json_lines(path, records):
    """Write a JSON array with one record per line, so git diffs stay readable."""
    with open(path, "w", encoding="utf-8") as f:
        f.write("[\n")
        f.write(",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records))
        f.write("\n]\n")


REPORT_SECTIONS = [
    ("export_vs_cordis", "EU-Projekt: Zahl der österreichischen Organisationen Export ≠ CORDIS (Explorer zeigt CORDIS)",
     ["Projekt-ID", "Projekt", "Export", "CORDIS"]),
    ("cordis_duplicates", "CORDIS nennt dieselbe Organisation mehrfach im Projekt — einmal übernommen",
     ["Projekt-ID", "Projekt", "Zeilen", "Organisationen"]),
    ("unlocatable", "Ohne Punkt — CORDIS veröffentlicht weder Koordinaten noch Ort",
     ["Projekt-ID", "Projekt", "Organisation", "Rolle"]),
    ("bundesland_from_point", "Bundesland aus Koordinaten bestimmt (kein NUTS-Code)",
     ["Projekt-ID", "Projekt", "Organisation", "NUTS", "Bundesland"]),
    ("coords_replaced", "CORDIS-Punkt im falschen Bundesland — durch Ortskoordinaten ersetzt",
     ["Projekt-ID", "Projekt", "Organisation", "CORDIS-Punkt", "liegt in", "angegeben"]),
    ("geo_corrected", "Von Hand korrigierte Standorte (ORG_GEO_CORRECTIONS)",
     ["Projekt-ID", "Projekt", "Organisation", "Ort", "Bundesland"]),
    ("merged_rows", "Export: mehrere Zeilen derselben Organisation zusammengefasst",
     ["Projekt-ID", "Projekt", "Zeilen", "Organisationen"]),
    ("no_participants", "Projekt ohne Beteiligte im Export", ["Projekt-ID", "Projekt", "Quelle"]),
    ("no_municipality", "Ohne Gemeinde — nur auf der Projektkarte", ["Projekt-ID", "Organisation", "Ort laut Quelle"]),
    ("name_match_other_bundesland", "Gleichnamige CORDIS-Organisation in anderem Bundesland — nicht übernommen",
     ["Projekt-ID", "Organisation", "Bundesland (Gemeinde)", "CORDIS-Punkt liegt in"]),
    ("no_centre", "Gemeinde ohne Ortsmittelpunkt — kein Punkt", ["Projekt-ID", "Organisation", "gkz", "Gemeinde"]),
    ("parent_match", "Untereinheit am Standort der CORDIS-Mutterorganisation", ["Projekt-ID", "Organisation", "Mutter (Schlüssel)"]),
    ("research_address", "Recherchierte Adresse übernommen", ["Projekt-ID", "Organisation", "Adresse"]),
    ("address_rejected", "Recherchierte Adresse liegt nicht im Bundesland — nicht übernommen",
     ["Projekt-ID", "Organisation", "Adresse", "Bundesland"]),
    ("address_geocoded", "Punkt von Ortsebene auf Adresse verbessert (geocode_orgs.py)",
     ["Projekt-ID", "Organisation", "Adresse"]),
    ("still_city_level", "Weiterhin nur Orts- oder Gemeindeebene", ["Projekt-ID", "Organisation", "Ort", "Grund"]),
    ("bundesland_corrected", "Bundesland laut Adresse korrigiert", ["Projekt-ID", "Organisation", "vorher", "nachher"]),
    ("missing_abstract", "Ohne Kurzbeschreibung", ["Projekt-ID", "Projekt"]),
]


def write_report(path, report, counts):
    """Write the local build report as Markdown (contains internal comparisons, stays out of git)."""
    lines = [f"# Explorer-Build {datetime.date.today().isoformat()}", "", "## Zählungen", ""]
    lines += [f"- {k}: {v}" for k, v in counts.items()]
    for key, title, header in REPORT_SECTIONS:
        rows = report[key]
        lines += ["", f"## {title} ({len(rows)})", ""]
        if rows:
            lines.append("| " + " | ".join(header) + " |")
            lines.append("|" + "---|" * len(header))
            lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    """Run the full build: read sources, build records, write outputs and the report."""
    export_projects, export_parts, export_meta = load_export(load_export_dir())
    orgs, cordis_projects, data_dates, repaired = load_cordis()
    print(f"CORDIS: {len(orgs)} Beteiligungen, {len(cordis_projects)} Projekte, {repaired} Zeilen mit Semikolon im Abstract repariert")
    city_table = load_city_coords()
    centres = load_municipality_centres()
    addresses = load_org_addresses()
    polygons = load_bundesland_polygons()
    org_index = build_org_index(orgs)
    geocodes = json.loads(ORG_GEOCODES_FILE.read_text(encoding="utf-8")) if ORG_GEOCODES_FILE.exists() else {}
    lookups = (org_index, build_parent_index(org_index), geocodes, centres, addresses)

    report = {key: [] for key, _, _ in REPORT_SECTIONS}
    missing_coords = []   # nicht leer -> Abbruch; nichts wird stillschweigend weggelassen

    is_eu = [p["source"] == EU_EXPORT_SOURCE for p in export_projects]
    eu_projects, eu_parts, eu_abstracts = build_eu_projects(
        [p for p, eu in zip(export_projects, is_eu) if eu], export_parts, orgs, cordis_projects,
        city_table, centres, polygons, report, missing_coords)
    other_projects, other_parts, other_abstracts = build_export_projects(
        [p for p, eu in zip(export_projects, is_eu) if not eu], export_parts, lookups, polygons, report)
    manual_projects, manual_parts, manual_abstracts = build_manual_projects(
        org_index, city_table, polygons, report, missing_coords)

    if missing_coords:
        lines = "\n".join(f"  {pid} {name}: {org} — {city} ({bl})" for pid, name, org, city, bl in missing_coords)
        raise SystemExit(f"{len(missing_coords)} Beteiligungen ohne Koordinaten — "
                         f"build_inputs/city_coords.csv oder CITY_ALIASES ergänzen:\n{lines}")
    all_ids = [p["id"] for p in eu_projects + other_projects + manual_projects]
    if len(all_ids) != len(set(all_ids)):
        raise SystemExit("Projekt-ID doppelt (manuelles Projekt mit gleicher ID wie im Export?)")

    apply_address_geocodes(eu_parts + other_parts + manual_parts, polygons, report)
    for p in other_parts:
        p.pop("_names", None)

    projects = sorted(eu_projects + other_projects + manual_projects, key=lambda p: p["id"])
    participations = sorted(eu_parts + other_parts + manual_parts,
                            key=lambda p: (p["project_id"], ROLE_ORDER.get(p["role"], 5), p["name"]))
    abstracts = {**eu_abstracts, **other_abstracts, **manual_abstracts}

    source_by_project = {p["id"]: p["source"] for p in projects}
    counts = {
        "projects": len(projects),
        "projects_by_source": dict(Counter(p["source"] for p in projects)),
        "projects_by_mission": dict(Counter(p["mission"] for p in projects)),
        "participations": len(participations),
        "participations_by_source": dict(Counter(source_by_project[p["project_id"]] for p in participations)),
        "participations_by_role": dict(Counter(str(p["role"]) for p in participations)),
        "funding_status": dict(Counter(p["funding_status"] for p in participations)),
        "geo_source": dict(Counter(p["geo_source"] for p in participations)),
        "abstracts": len(abstracts),
    }

    OUTPUT_DIR.mkdir(exist_ok=True)
    write_json_lines(OUTPUT_DIR / "projects.json", projects)
    write_json_lines(OUTPUT_DIR / "participations.json", participations)
    with open(OUTPUT_DIR / "abstracts.json", "w", encoding="utf-8") as f:
        json.dump(abstracts, f, ensure_ascii=False, separators=(",", ":"))
    meta = {
        "built": datetime.date.today().isoformat(),
        "export_run": export_meta["run"],
        "export_run_date": export_meta["run_date"],
        "cordis_data_dates": data_dates,
        "counts": counts,
        "attribution": "Projektauswahl und Missionen: Mission-Labeling-Datenbank (Lauf "
                       f"{export_meta['run']}). Daten: CORDIS, Europäische Kommission (CC BY 4.0); "
                       "FFG-Projektdatenbank; FWF; WWTF; LIFE-Projektdatenbank; Netzwerk Zukunftsraum Land; "
                       "EU-Innovationsfonds. Gemeinden und Bundesländer: Quelle: STATISTIK AUSTRIA (CC BY 4.0). "
                       "Ortsmittelpunkte und Adressen geokodiert mit OpenStreetMap (© OpenStreetMap-Mitwirkende, ODbL).",
    }
    (OUTPUT_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    REPORT_DIR.mkdir(exist_ok=True)
    report_path = REPORT_DIR / f"explorer_build_report_{datetime.date.today().isoformat()}.md"
    write_report(report_path, report, counts)

    print(json.dumps(counts, ensure_ascii=False, indent=2))
    for key, rows in report.items():
        print(f"{key}: {len(rows)}")
    print(f"Bericht: {report_path}")


if __name__ == "__main__":
    main()

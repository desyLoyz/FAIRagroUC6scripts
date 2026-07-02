#!/usr/bin/env python3
"""
Liest das Metadaten-Sheet aus der Excel-Datei (erweiterter Export des
CKANAgriHubClient) und erstellt daraus ein Mapping gemäß der
Anbietungsliste_Forschungsdaten-Vorlage. Das Ergebnis wird als neues
Tabellenblatt in dieselbe Excel-Datei geschrieben.

Angepasst an Export-Version mit Spalten:
    Titel, Art der Daten, Herkunft der Daten, Autor, Maintainer,
    Dateiformat, Erhebungsbeginn, Erhebungsende, Metadaten erstellt,
    Metadaten geändert, Speicherort, Beschreibung, Beschreibung (vollständig),
    Tags, Lizenz, Lizenzvereinbarung, Räumlicher Bezug, Zugriffsbeschränkt,
    Traversal_Depth, Relationship_Count, Package_ID, Package_Name
"""

import argparse
import logging
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# KONFIGURATION
# --------------------------------------------------------------------------- #

DEFAULT_INPUT = Path("output/UC6_Metadaten_Archivierung.xlsx")
SOURCE_SHEET_PREFERRED = "Metadaten"
TARGET_SHEET_NAME = "Anbietungsliste"

# Ab dieser Kantenzahl gilt ein Package im UC6-Graphen als „stark vernetzt“
# (kalibriert für ~20 Packages, typisch 2–10 Kanten pro Knoten).
HIGH_RELATIONSHIP_COUNT = 5

EMAIL_PATTERN = re.compile(r"[\w\.\-]+@[\w\.\-]+")

# Spaltennamen 1:1 aus dem tatsächlichen Export (kein Fuzzy-Matching mehr
# nötig, da Spaltennamen jetzt stabil und dokumentiert sind)
COL_TITLE = "Titel"
COL_ART = "Art der Daten"
COL_HERKUNFT = "Herkunft der Daten"
COL_AUTOR = "Autor"
COL_MAINTAINER = "Maintainer"
COL_FORMAT = "Dateiformat"
COL_BEGIN = "Erhebungsbeginn"
COL_END = "Erhebungsende"
COL_SPEICHERORT = "Speicherort"
COL_BESCHREIBUNG = "Beschreibung (vollständig)"
COL_TAGS = "Tags"
COL_LIZENZ = "Lizenz"
COL_ZUGRIFF = "Zugriffsbeschränkt"
COL_DEPTH = "Traversal_Depth"
COL_REL_COUNT = "Relationship_Count"
COL_PACKAGE_NAME = "Package_Name"

REQUIRED_COLUMNS = [
    COL_TITLE, COL_ART, COL_HERKUNFT, COL_AUTOR, COL_MAINTAINER,
    COL_FORMAT, COL_BEGIN, COL_END, COL_SPEICHERORT, COL_BESCHREIBUNG,
    COL_TAGS, COL_LIZENZ, COL_ZUGRIFF,
]

# Herkunfts-Zuordnung über eindeutige Substrings im Organisationsnamen
ORIGIN_KEYWORDS = [
    (["eisenmann"], "HEF (eigene Daten)"),
    (["weihenstephan-triesdorf", "hswt"], "Extern (HSWT)"),
    (["geoinformatik", "lrg"], "Extern (LRG/TUM)"),
]

# Kategorien für Archivwert-Einschätzung (case-insensitive Substring-Suche)
HIGH_PRIORITY_KEYWORDS = {"methode", "online-anwendung", "online-dienst"}
LOW_PRIORITY_KEYWORDS = {"gerät", "ding", "landschaftsobjekt"}

# Tags, die auf hohe Nachnutzbarkeit hindeuten (ETL-/Transformationsskripte)
REUSE_TAG_KEYWORDS = {"etl", "transform", "data mapping", "data integration", "extract"}


# --------------------------------------------------------------------------- #
# Hilfsfunktionen
# --------------------------------------------------------------------------- #

def check_required_columns(df: pd.DataFrame) -> None:
    """Bricht mit klarer Fehlermeldung ab, falls Spalten fehlen."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        logger.error("Folgende erwartete Spalten fehlen im Sheet: %s", missing)
        logger.error("Vorhandene Spalten: %s", list(df.columns))
        sys.exit(1)


def safe_str(value, default: str = "") -> str:
    """Wandelt einen Zellenwert sicher in einen String um (NaN-sicher)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return default
    return str(value).strip()


def extract_email(*raw_values) -> Optional[str]:
    """Extrahiert die erste E-Mail-Adresse aus einem oder mehreren Feldern,
    unabhängig davon ob als Klartext oder als Dict-String vorliegend
    (z.B. "{'maintainer_email': 'x@y.de'}")."""
    combined = " ".join(safe_str(v) for v in raw_values)
    match = EMAIL_PATTERN.search(combined)
    return match.group(0) if match else None


def classify_origin(org_title: str) -> str:
    """Ordnet die Organisation einer Herkunftskategorie zu (HEF vs. extern)."""
    if not org_title:
        return "Unbekannt"
    lowered = org_title.lower()
    for keywords, label in ORIGIN_KEYWORDS:
        if any(kw in lowered for kw in keywords):
            return label
    return f"Extern ({org_title})"


def build_collection_period(begin_date: str, end_date: str) -> str:
    """Formatiert den Erhebungszeitraum; erkennt Platzhalter '-'."""
    begin_valid = begin_date and begin_date != "-"
    end_valid = end_date and end_date != "-"
    if begin_valid and end_valid:
        return f"{begin_date} – {end_date}"
    if begin_valid:
        return f"ab {begin_date}"
    if end_valid:
        return f"bis {end_date}"
    return "Keine Angabe"


def detect_personal_data(autor: str, maintainer: str) -> str:
    """Prüft Autor- UND Maintainer-Felder auf enthaltene E-Mail-Adressen,
    unabhängig vom Format (Klartext oder Dict-String)."""
    email = extract_email(autor, maintainer)
    return f"Ja ({email})" if email else "Nein"


def detect_reuse_potential(tags: str, beschreibung: str) -> str:
    """Schätzt Nachnutzbarkeit über ETL-/Transform-Tags oder GitHub-Links."""
    combined = f"{tags} {beschreibung}".lower()
    if "github.com" in combined:
        return "Hoch (Quellcode auf GitHub verlinkt)"
    if any(keyword in combined for keyword in REUSE_TAG_KEYWORDS):
        return "Hoch (ETL-/Transformationsskript)"
    return "Zu prüfen"


def suggest_archival_value(art_der_daten: str, zugriffsbeschraenkt: str,
                            lizenz: str, relationship_count) -> str:
    """Leitet eine Archivwert-Empfehlung aus Kategorie, Zugriff, Lizenz
    und Vernetzungsgrad ab."""
    categories = [c.strip().lower() for c in art_der_daten.split(",")]

    if any(cat in HIGH_PRIORITY_KEYWORDS for cat in categories):
        base = "A (archivwürdig)"
    elif any(any(kw in cat for kw in LOW_PRIORITY_KEYWORDS) for cat in categories):
        base = "B (niedrig priorisiert)"
    else:
        base = "C (zu prüfen)"

    # Zusatzhinweise anhängen, ohne die Grundkategorie zu verändern
    flags = []
    if safe_str(zugriffsbeschraenkt).lower() == "ja":
        flags.append("Zugriffsbeschränkung prüfen")
    if "not specified" in safe_str(lizenz).lower():
        flags.append("Lizenz fehlt")
    try:
        if int(relationship_count) >= HIGH_RELATIONSHIP_COUNT:
            flags.append("stark vernetzt")
    except (ValueError, TypeError):
        pass

    return f"{base}" + (f" [{', '.join(flags)}]" if flags else "")


# --------------------------------------------------------------------------- #
# Kernlogik
# --------------------------------------------------------------------------- #

def resolve_source_sheet(input_path: Path, sheet_name: Optional[str]) -> str:
    """Ermittelt das Metadaten-Sheet per Name oder Spaltenerkennung."""
    workbook = pd.ExcelFile(input_path)
    candidates: List[str] = []
    if sheet_name:
        candidates.append(sheet_name)
    if SOURCE_SHEET_PREFERRED not in candidates:
        candidates.append(SOURCE_SHEET_PREFERRED)
    candidates.extend(
        name for name in workbook.sheet_names
        if name not in candidates and name != TARGET_SHEET_NAME
    )

    for name in candidates:
        if name not in workbook.sheet_names:
            continue
        header = pd.read_excel(input_path, sheet_name=name, nrows=0)
        if all(column in header.columns for column in REQUIRED_COLUMNS):
            if sheet_name and name != sheet_name:
                logger.warning(
                    "Sheet '%s' ungeeignet oder fehlend, verwende '%s'.",
                    sheet_name,
                    name,
                )
            elif not sheet_name and name != SOURCE_SHEET_PREFERRED:
                logger.info("Quell-Sheet automatisch erkannt: '%s'", name)
            return name

    logger.error(
        "Kein Sheet mit erforderlichen Metadaten-Spalten gefunden. Verfügbar: %s",
        workbook.sheet_names,
    )
    sys.exit(1)


def load_metadata(input_path: Path, sheet_name: Optional[str]) -> Tuple[pd.DataFrame, str]:
    if not input_path.exists():
        logger.error("Eingabedatei nicht gefunden: %s", input_path)
        sys.exit(1)
    resolved_sheet = resolve_source_sheet(input_path, sheet_name)
    try:
        df = pd.read_excel(input_path, sheet_name=resolved_sheet)
    except ValueError as exc:
        logger.error("Sheet '%s' nicht lesbar in %s: %s", resolved_sheet, input_path, exc)
        sys.exit(1)
    logger.info("Geladen: %d Zeilen aus Sheet '%s'", len(df), resolved_sheet)
    return df, resolved_sheet


def map_row(row: pd.Series) -> dict:
    """Wendet das Mapping aus der Anbietungsliste-Spezifikation auf eine Zeile an."""
    title = safe_str(row.get(COL_TITLE))
    art = safe_str(row.get(COL_ART))
    herkunft = safe_str(row.get(COL_HERKUNFT))
    autor = safe_str(row.get(COL_AUTOR))
    maintainer = safe_str(row.get(COL_MAINTAINER))
    dateiformat = safe_str(row.get(COL_FORMAT), default="Keine Angabe")
    begin = safe_str(row.get(COL_BEGIN))
    end = safe_str(row.get(COL_END))
    speicherort = safe_str(row.get(COL_SPEICHERORT))
    beschreibung = safe_str(row.get(COL_BESCHREIBUNG))
    tags = safe_str(row.get(COL_TAGS))
    lizenz = safe_str(row.get(COL_LIZENZ))
    zugriff = safe_str(row.get(COL_ZUGRIFF))
    rel_count = row.get(COL_REL_COUNT, 0)

    return {
        "Teilprojekt": title,
        "Art der Daten": art if art else "Keine Angabe",
        "Herkunft der Daten": classify_origin(herkunft),
        "Dateiformat": dateiformat if dateiformat != "(kein Format angegeben)" else "Keine Angabe",
        "Erhebungszeitraum": build_collection_period(begin, end),
        "Speicherort": speicherort,
        "Personenbezogene Daten": detect_personal_data(autor, maintainer),
        "Nachnutzung": detect_reuse_potential(tags, beschreibung),
        "Vorschlag Archivwert": suggest_archival_value(art, zugriff, lizenz, rel_count),
    }


def build_anbietungsliste(df: pd.DataFrame) -> pd.DataFrame:
    mapped_rows = [map_row(row) for _, row in df.iterrows()]
    result_df = pd.DataFrame(mapped_rows)
    logger.info("Mapping abgeschlossen: %d Zeilen erzeugt", len(result_df))
    return result_df


def write_sheet(output_path: Path, mapped_df: pd.DataFrame, sheet_name: str) -> None:
    with pd.ExcelWriter(
        output_path, engine="openpyxl", mode="a", if_sheet_exists="replace"
    ) as writer:
        mapped_df.to_excel(writer, sheet_name=sheet_name, index=False)
    logger.info("Sheet '%s' in %s gespeichert", sheet_name, output_path)


def style_sheet(output_path: Path, sheet_name: str) -> None:
    wb = load_workbook(output_path)
    ws = wb[sheet_name]

    for cell in ws[1]:
        cell.font = Font(bold=True)

    for col_idx, column_cells in enumerate(ws.columns, start=1):
        max_length = max((len(str(c.value)) for c in column_cells if c.value), default=10)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_length + 4, 60)

    wb.save(output_path)
    logger.info("Formatierung angewendet auf Sheet '%s'", sheet_name)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mapped Metadaten-Sheet auf Anbietungsliste-Vorlage."
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument(
        "--source-sheet",
        type=str,
        default=None,
        help=f"Quell-Sheet (Standard: '{SOURCE_SHEET_PREFERRED}' oder Auto-Erkennung)",
    )
    parser.add_argument("--target-sheet", type=str, default=TARGET_SHEET_NAME)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    df, source_sheet = load_metadata(args.input, args.source_sheet)
    check_required_columns(df)
    mapped_df = build_anbietungsliste(df)

    if args.dry_run:
        logger.info("Dry-Run aktiv — Quell-Sheet '%s', Vorschau:", source_sheet)
        with pd.option_context("display.max_columns", None, "display.width", 200):
            print(mapped_df.head(10))
        return

    write_sheet(args.input, mapped_df, args.target_sheet)
    style_sheet(args.input, args.target_sheet)
    logger.info("Fertig. Sheet '%s' aktualisiert in %s", args.target_sheet, args.input)


if __name__ == "__main__":
    main()

# FAIRagro UC6 Metadaten-Harvesting

Dieses Projekt enthält ein Python-Script zur systematischen Erfassung von Metadaten und Relationship-Graphen für den FAIRagro Use Case 6 (UC6) auf der [HEF AgriHUB CKAN-Instanz](https://agrihub.gis.lrg.tum.de) der TUM.

Das Script startet beim Projekt-Datensatz `fairagro-uc6`, traversiert per Breadth-First-Search (BFS) alle verknüpften Assets und exportiert die Ergebnisse für Archivbewertungen und Datenkatalogisierung.

## Zweck

UC6 fokussiert FAIR Research Data Management für Crop Modeling. Auf AgriHUB sind zahlreiche Datensätze (ETL-Pipelines, SensorHub, Wetterstationen, Bodensonden, Versuchsparzellen usw.) über CKAN-Relationships miteinander verknüpft.

Das Script `agrihub-uc6.py` erfüllt folgende Aufgaben:

- Authentifizierter Zugriff auf die CKAN-API (inkl. privater Datensätze, sofern berechtigt)
- Vollständige Erfassung aller vom UC6-Root erreichbaren Packages
- Zusammenführung inkonsistenter Relationship-Quellen der AgriHUB-Instanz
- Export einer Archivierungstabelle (Excel) und eines Relationship-Graphen (CSV/JSON)

**Standard-Einstiegspunkt:** `fairagro-uc6` (Titel: *FAIRagro UC6*)

## Setup

### Voraussetzungen

- Python 3.9+
- AgriHUB API-Token (erzeugbar unter AgriHUB → Benutzerprofil → API-Tokens)

### Installation

```bash
git clone <repository-url>
cd uc6-cat
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Konfiguration (`.env`)

Kopiere die Vorlage und trage deinen API-Token ein:

```bash
cp .env.example .env
```

Inhalt von `.env`:

```env
AGRIHUB_API_TOKEN=dein-token-hier
AGRIHUB_BASE_URL=https://agrihub.gis.lrg.tum.de
UC6_ROOT_PACKAGE=fairagro-uc6
```

| Variable | Beschreibung | Standard |
|----------|--------------|----------|
| `AGRIHUB_API_TOKEN` | API-Token für den `Authorization`-Header | *(erforderlich)* |
| `AGRIHUB_BASE_URL` | CKAN-Basis-URL | `https://agrihub.gis.lrg.tum.de` |
| `UC6_ROOT_PACKAGE` | Name-Slug des Harvest-Root-Packages | `fairagro-uc6` |

**Sicherheit:** Die Datei `.env` ist in `.gitignore` eingetragen und darf nicht ins Repository committed werden. Nutze `.env.example` als dokumentierte Vorlage ohne echte Secrets.

### Abhängigkeiten (`requirements.txt`)

| Paket | Zweck |
|-------|-------|
| `requests` | HTTP-Client für CKAN-API |
| `pandas` | Tabellenaufbereitung und Export |
| `openpyxl` | Excel-Export (`.xlsx`) |
| `python-dotenv` | Laden der `.env`-Konfiguration |
| `networkx` | Graph-Visualisierung (`visualise-relations.py`) |
| `matplotlib` | Graph-Rendering (`visualise-relations.py`) |

## Pipeline (empfohlene Reihenfolge)

```bash
# 1. Metadaten von AgriHUB harvesten
python agrihub-uc6.py

# 2. Anbietungsliste-Tab in die Excel-Datei schreiben
python map-to-anbietungsliste.py

# 3. Optional: Relationship-Graph visualisieren
python visualise-relations.py
```

## CLI-Nutzung

### 1. Metadaten harvesten (`agrihub-uc6.py`)

```bash
python agrihub-uc6.py
```

Das Script:

1. Lädt die Konfiguration aus `.env`
2. Verbindet sich authentifiziert mit AgriHUB
3. Startet BFS-Traversierung ab `UC6_ROOT_PACKAGE`
4. Schreibt alle Ausgabedateien in das Verzeichnis `output/`

**Erwartete Log-Ausgabe:**

```
INFO: Starte Harvesting ab: FAIRagro UC6 (fairagro-uc6)
INFO: 21 packages, 94 relationships, 28 resources exported.
INFO: Metadata: output/UC6_Metadaten_Archivierung.xlsx
INFO: Graph: output/UC6_Relationship_Graph.csv
INFO: Resources: output/UC6_Resources.csv
INFO: Package JSON: 21 files in output/packages
```

### 2. Anbietungsliste mappen (`map-to-anbietungsliste.py`)

Liest das Sheet `Metadaten` aus der Harvest-Excel und schreibt ein zweites Sheet `Anbietungsliste` mit archivspezifischen Spalten (Herkunft, Erhebungszeitraum, personenbezogene Daten, Nachnutzung, Archivwert-Vorschlag).

```bash
python map-to-anbietungsliste.py
```

**CLI-Optionen:**

| Flag | Standard | Beschreibung |
|------|----------|--------------|
| `--input` | `output/UC6_Metadaten_Archivierung.xlsx` | Eingabe-Excel |
| `--source-sheet` | `Metadaten` (Auto-Erkennung als Fallback) | Quell-Sheet mit Roh-Metadaten |
| `--target-sheet` | `Anbietungsliste` | Ziel-Sheet für das Mapping |
| `--dry-run` | — | Vorschau in der Konsole, keine Dateiänderung |

```bash
# Vorschau ohne Schreiben
python map-to-anbietungsliste.py --dry-run

# Anderes Quell-Sheet (falls umbenannt)
python map-to-anbietungsliste.py --source-sheet Metadaten
```

Das Quell-Sheet wird bevorzugt unter dem Namen `Metadaten` gesucht. Fehlt es, erkennt das Script automatisch das erste Sheet mit den erwarteten Spalten (außer `Anbietungsliste`).

**Archivwert-Vorschlag und Flag „stark vernetzt“**

Die Spalte `Vorschlag Archivwert` setzt sich aus einer Grundkategorie (A/B/C, abgeleitet aus `Art der Daten`) und optionalen Zusatzhinweisen in eckigen Klammern zusammen. Der Hinweis **`stark vernetzt`** wird angehängt, wenn `Relationship_Count >= 5`.

| Aspekt | Erklärung |
|--------|-----------|
| **Funktion** | Kennzeichnet Packages, die im UC6-Relationship-Graphen viele Verknüpfungen haben — typischerweise zentrale ETL-Schritte oder Hubs. Er ändert die Grundkategorie (A/B/C) nicht, sondern ergänzt sie nur. |
| **Wert** | `Relationship_Count` aus dem Harvest: Anzahl Kanten, an denen das Package als Quelle oder Ziel vorkommt. |
| **Schwellwert** | `5` (`HIGH_RELATIONSHIP_COUNT` in `map-to-anbietungsliste.py`), kalibriert für den UC6-Graphen (~20 Packages). |

Beispiel: `A (archivwürdig) [stark vernetzt, Lizenz fehlt]`

### Umgebungsvariablen ohne `.env`

```bash
AGRIHUB_API_TOKEN="dein-token" \
AGRIHUB_BASE_URL="https://agrihub.gis.lrg.tum.de" \
UC6_ROOT_PACKAGE="fairagro-uc6" \
python agrihub-uc6.py
```

### Anderen Root-Datensatz harvesten

```bash
# In .env:
UC6_ROOT_PACKAGE=sensorhub-sensor-management-platform
```

```bash
python agrihub-uc6.py
```

### Programmatische Nutzung

```python
from dotenv import load_dotenv
import os

# Script als Modul importieren erfordert dynamischen Import wegen des Dateinamens:
import importlib.util
spec = importlib.util.spec_from_file_location("uc6", "agrihub-uc6.py")
uc6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc6)

load_dotenv()
client = uc6.CKANAgriHubClient(
    os.environ["AGRIHUB_BASE_URL"],
    os.environ["AGRIHUB_API_TOKEN"],
)
root = client.get_package("fairagro-uc6")
packages, edges = client.harvest_linked_assets(root["id"])
df = uc6.build_archiving_table(client, packages, edges)
graph_df = uc6.build_relationship_graph(edges, packages)
```

## Ausgabedateien

| Datei | Inhalt |
|-------|--------|
| `output/UC6_Metadaten_Archivierung.xlsx` | Sheet `Metadaten`: Roh-Metadaten; Sheet `Anbietungsliste`: nach `map-to-anbietungsliste.py` |
| `output/UC6_Relationship_Graph.csv` | Kantenliste des Relationship-Graphen |
| `output/UC6_Relationship_Graph.json` | Gleicher Graph als JSON |
| `output/UC6_Resources.csv` | Ressourcen-Tabelle (Dateien/APIs pro Package) |
| `output/packages/*.json` | Vollständige `package_show`-Metadaten je Datensatz |

Die Excel-Tabelle enthält u. a. Titel, Autor, Maintainer, Formate, Lizenz, Lizenzvereinbarung, räumlichen Bezug (GeoJSON), Speicherort, `Traversal_Depth` und `Relationship_Count`.

Der Graph enthält pro Kante: `source_id`, `source_name`, `target_id`, `target_name`, `relationship_type`, `depth`.

## Architekturübersicht

```
.env ──► agrihub-uc6.py ──► output/ (Excel, CSV, JSON, packages/)
                                │
                                ▼
                    map-to-anbietungsliste.py ──► Sheet „Anbietungsliste“
                                │
                                ▼
                    visualise-relations.py ──► output/uc6_relationship_graph.png
```

```
.env ──► _load_config()
              │
              ▼
       CKANAgriHubClient          ◄── HTTP + Auth + Retry
              │
              ▼
       harvest_linked_assets()     ◄── BFS-Traversierung
              │
      ┌───────┼───────┬──────────────┐
      ▼       ▼       ▼              ▼
build_archiving_table()  build_relationship_graph()  build_resources_table()  export_package_json()
      │       │       │              │
      ▼       ▼       ▼              ▼
  output/*.xlsx  output/*.csv/json  output/UC6_Resources.csv  output/packages/*.json
      │
      ▼
map-to-anbietungsliste.py  ──►  Sheet „Anbietungsliste“ in derselben Excel-Datei
```

### 1. Client (`CKANAgriHubClient`)

Zentrale Schnittstelle zur CKAN-API:

- **`_request()`** — authentifizierte HTTP-Anfragen mit Retry und strukturiertem Logging
- **`get_package()`** — Metadaten per UUID oder Name-Slug
- **`get_relationships()`** — kombiniert `package_show` und `package_relationships_list`
- **`harvest_linked_assets()`** — BFS über den gesamten verknüpften Graphen

### 2. Graph-Builder

- **`RelationshipEdge`** — Dataclass für Kanten (`source_id`, `target_id`, `relationship_type`, `depth`)
- **`get_relationships()`** — normalisiert Slugs zu UUIDs, dedupliziert Kanten
- **`build_relationship_graph()`** — wandelt Kanten in einen exportierbaren DataFrame um

### 3. Export

- **`build_archiving_table()`** — erzeugt die Archivierungstabelle aus gecachten Package-Metadaten (kein doppelter API-Abruf)
- **`main`** — schreibt Excel (Sheet `Metadaten`), CSV, JSON und Package-JSON-Dumps

### 4. Anbietungsliste (`map-to-anbietungsliste.py`)

- Mappt Roh-Metadaten auf die Vorlage *Anbietungsliste_Forschungsdaten*
- Heuristiken für Herkunft, personenbezogene Daten, Nachnutzung und Archivwert
- Schreibt formatiertes Sheet `Anbietungsliste` in dieselbe Excel-Datei

### Traversierungslogik

1. Root-Package laden und in die BFS-Queue legen (Tiefe 0)
2. Für jedes Package Relationships aus beiden CKAN-Quellen sammeln
3. Nachbarn enqueuen, sofern noch nicht besucht (Zyklenschutz)
4. Metadaten und Kanten cachen bis die Queue leer ist

## Bekannte Einschränkungen

### Inkonsistente Relationship-IDs

Die AgriHUB-Instanz liefert Relationships über zwei Wege mit unterschiedlichen Eigenschaften:

| Quelle | Identifier | Relationship-Typen (Beispiele) |
|--------|------------|-------------------------------|
| `package_relationships_list` | Name-Slugs (`subject`/`object`) | `linked_from` |
| `package_show` (embedded) | UUIDs in `__extras` | `links_to` |

Dieselbe fachliche Verknüpfung kann daher mit unterschiedlichen Typen und Identifier-Formaten erscheinen. Das Script löst Slugs per `package_show` auf und dedupliziert nach `(source_id, target_id, relationship_type)`, kann aber semantisch identische Kanten mit unterschiedlichem `relationship_type` nicht zusammenführen.

### Unvollständige Abdeckung bei nur einer Quelle

Vor der Vereinheitlichung reichte allein `package_show` nicht aus, um alle UC6-verknüpften Assets zu finden (z. B. `weather-station-002098a6-weidenbach` nur über `package_relationships_list`). Das Script kombiniert beide Quellen bewusst; Änderungen an der AgriHUB-API können den Harvest erneut beeinflussen.

### Berechtigungen und 403-Fehler

Packages oder Relationships ohne Zugriffsrecht werden mit einer Warnung übersprungen, der Harvest läuft für erreichbare Teile weiter. Ein unvollständiger Graph deutet oft auf fehlende Token-Berechtigungen hin.

### Kein dediziertes CLI-Interface

Das Script hat aktuell keine `argparse`-Parameter. Ausgabepfade und Root-Package werden über `.env` bzw. Umgebungsvariablen gesteuert; Ausgabedateien werden im Verzeichnis `output/` abgelegt.

### Rate Limiting und Laufzeit

Die BFS-Traversierung führt pro Package mehrere API-Aufrufe aus. Bei großen Graphen kann der Lauf mehrere Minuten dauern. Transiente HTTP-Fehler (429, 5xx) werden bis zu dreimal mit exponentiellem Backoff wiederholt.

## Visualizing the Relationship Graph

The `visualise-relations.py` script generates a directed network graph from the
exported relationship edge list, showing how datasets, ETL processes, sensors,
and trial parcels are interconnected within the UC6 pipeline.

### Prerequisites

Install the required dependencies (already included in `requirements.txt`):

```bash
pip install -r requirements.txt
```

Required packages: `networkx`, `matplotlib`

### Input/Output

| | Path | Description |
|---|---|---|
| **Input** | `output/UC6_Relationship_Graph.json` | Edge list generated by the metadata extraction script (contains `source_id`, `source_name`, `target_id`, `target_name`, `relationship_type`, `depth`) |
| **Output** | `output/uc6_relationship_graph.png` | Rendered PNG visualization of the graph |

### Basic Usage

Run with default settings (spring layout, `fairagro-uc6` as root node):

```bash
python visualise-relations.py
```

This reads `output/UC6_Relationship_Graph.json` and writes
`output/uc6_relationship_graph.png`.

### CLI Options

| Flag | Type | Default | Description |
|---|---|---|---|
| `--input` | `Path` | `output/UC6_Relationship_Graph.json` | Path to the input JSON edge list |
| `--output` | `Path` | `output/uc6_relationship_graph.png` | Path where the output PNG is saved |
| `--layout` | `str` | `spring` | Layout algorithm — one of `spring`, `kamada_kawai`, `circular`, `shell` |
| `--root` | `str` | `fairagro-uc6` | Node name to highlight in yellow as the graph's root/central node |

### Examples

**Use a different layout algorithm** (better spacing for dense graphs):
```bash
python visualise-relations.py --layout kamada_kawai
```

**Arrange nodes in concentric rings by traversal depth** (uses the `depth`
field from the BFS traversal to group nodes by distance from the root):
```bash
python visualise-relations.py --layout shell
```

**Visualize a custom input/output file:**
```bash
python visualise-relations.py --input output/other_graph.json --output output/other_graph.png
```

**Highlight a different root node** (e.g. a sensor hub instead of the use case):
```bash
python visualise-relations.py --root sensorhub-sensor-management-platform
```

**Combine multiple options:**
```bash
python visualise-relations.py --layout shell --root fairagro-uc6 --output output/uc6_depth_view.png
```

### Color Legend

| Color | Relationship Type / Element |
|---|---|
| 🔵 Blue | `links_to` |
| ⚪ Gray | `linked_from` |
| 🔴 Red | `depends_on` |
| 🟠 Orange | `dependency_of` |
| 🟡 Yellow | Root node (highlighted) |
| 🟢 Green | Regular node |

Node size scales with the number of connections (degree) — highly connected
datasets (e.g. hub-like ETL processes) appear larger.

### Notes

- The script exits with a non-zero status code and logs an error if the input
  JSON is missing or empty — safe to use in CI/CD pipelines.
- Layouts are deterministic (`seed=42` for `spring` layout), so re-running the
  script on unchanged data produces the same image.

## Weiterführende Links

- [AgriHUB](https://agrihub.gis.lrg.tum.de)
- [CKAN API Guide (2.11)](https://docs.ckan.org/en/2.11/api/)
- UC6 Root-Dataset: https://agrihub.gis.lrg.tum.de/dataset/fairagro-uc6

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- AgriHUB API-Token-Authentifizierung via `.env` (`AGRIHUB_API_TOKEN`, `AGRIHUB_BASE_URL`, `UC6_ROOT_PACKAGE`)
- `.env.example`, `.gitignore` und `requirements.txt`
- BFS-Harvesting ab `fairagro-uc6` mit `harvest_linked_assets()`
- `get_relationships()` kombiniert `package_show` und `package_relationships_list` zu deduplizierten `RelationshipEdge`-Objekten
- Export von `UC6_Metadaten_Archivierung.xlsx`, `UC6_Relationship_Graph.csv` und `UC6_Relationship_Graph.json`
- Vollständige `package_show`-JSON-Dumps unter `output/packages/`
- Ressourcen-Export als `output/UC6_Resources.csv`
- `map-to-anbietungsliste.py` — mappt den Metadaten-Export auf die Anbietungsliste_Forschungsdaten-Vorlage und schreibt ein formatiertes Tabellenblatt `Anbietungsliste` in dieselbe Excel-Datei (Auto-Erkennung des Quell-Sheets als Fallback)
- Strukturiertes Request-Logging mit Authorization-Redaction (`_log_request_failure`, `_AuthorizationRedactionFilter`)
- Google-Style-Docstrings für alle Methoden in `CKANAgriHubClient`
- Projektdokumentation unter `docs/README.md`

### Changed

- Root-Auflösung von fragiler `package_search`-Heuristik auf stabilen Slug `fairagro-uc6` umgestellt
- `_request()`-Retry-Logik vereinfacht: einheitlicher `except requests.RequestException`-Block mit `_is_retryable()`
- Metadaten-Export nutzt gecachte `package_show`-Ergebnisse statt doppelter API-Aufrufe
- Excel-Tabelle um `Traversal_Depth`, `Relationship_Count` und geparste Autorennamen erweitert
- Excel-Tabelle um Maintainer, vollständige Beschreibung, Lizenzvereinbarung und räumlichen Bezug erweitert
- Harvest-Excel nutzt benanntes Sheet `Metadaten` statt pandas-Default `Sheet1`

### Fixed

- **Backoff-Fix:** `_request()` führt jetzt vollständig `MAX_RETRIES` (3) Versuche mit exponentiellem Backoff (`2 ** attempt` Sekunden) zwischen jedem Versuch aus, bevor die Exception geworfen wird; Magic Number durch Klassenattribut `MAX_RETRIES` ersetzt
- **Relationship-Handling:** Vereinheitlichte Erfassung über beide CKAN-Quellen behebt fehlende Assets (z. B. `weather-station-*`), die nur via `package_relationships_list` verknüpft waren; Slugs werden zu UUIDs aufgelöst, Zyklen werden per BFS-Visited-Set abgefangen

### Removed

- Überlappende Traversierungsmethoden `collect_related_recursive()` und `collect_related_via_package()`
- Hilfsmethode `_neighbors()` (Logik in `get_relationships()` integriert)

### Security

- API-Token wird ausschließlich aus `.env` geladen; `.env` ist von Git ausgeschlossen
- Authorization-Header und Token-ähnliche Query-Parameter werden in Logs maskiert

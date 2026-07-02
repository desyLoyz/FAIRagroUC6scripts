import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import pandas as pd
import requests
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_SENSITIVE_QUERY_PARAMS = frozenset({
    "apikey", "api_key", "token", "access_token", "authorization",
})


def _sanitize_log_message(message: str) -> str:
    """Redact authorization material from log messages."""
    message = re.sub(r"(?i)(Authorization\s*[:=]\s*)[^\s,;'\"]+", r"\1***", message)
    message = re.sub(r"(?i)Bearer\s+\S+", "Bearer ***", message)
    return message


class _AuthorizationRedactionFilter(logging.Filter):
    """Ensure Authorization headers or tokens never appear in log output."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _sanitize_log_message(record.getMessage())
        record.args = ()
        return True


logger.addFilter(_AuthorizationRedactionFilter())

OUTPUT_DIR = Path("output")


def _safe_log_url(url: str) -> str:
    """Return URL with sensitive query parameters masked."""
    parsed = urlparse(url)
    if not parsed.query:
        return url
    params = [
        (key, "***" if key.lower() in _SENSITIVE_QUERY_PARAMS else value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
    ]
    return urlunparse(parsed._replace(query=urlencode(params)))


@dataclass
class RelationshipEdge:
    source_id: str
    target_id: str
    relationship_type: str
    depth: int


class CKANAgriHubClient:
    """Client für die HEF AgriHUB CKAN-Instanz (TUM).

    Kapselt authentifizierte HTTP-Anfragen an die CKAN-API, das Abrufen von
    Package-Metadaten sowie die BFS-Traversierung verknüpfter Datensätze.

    Verifizierte Basis-URL: https://agrihub.gis.lrg.tum.de
    API-Referenz: https://docs.ckan.org/en/2.11/api/

    Attributes:
        MAX_RETRIES: Maximale Anzahl HTTP-Versuche pro Anfrage.
        TRANSIENT_STATUS_CODES: HTTP-Statuscodes, die einen Retry auslösen.
        base_url: Normalisierte CKAN-Basis-URL ohne trailing slash.
        api_url: Vollständige URL des CKAN-Action-API-Endpunkts.
        session: Wiederverwendbare ``requests.Session`` mit Authorization-Header.
    """

    MAX_RETRIES = 3
    TRANSIENT_STATUS_CODES = (429, 500, 502, 503, 504)

    def __init__(self, base_url: str, api_token: str):
        """Initialisiert den CKAN-Client mit Basis-URL und API-Token.

        Args:
            base_url: CKAN-Instanz-URL, z. B.
                ``https://agrihub.gis.lrg.tum.de``.
            api_token: AgriHUB API-Token für den ``Authorization``-Header.
        """
        self.base_url = base_url.rstrip("/")
        self.api_url = f"{self.base_url}/api/3/action"
        self.session = requests.Session()
        self.session.headers.update({"Authorization": api_token})

    def _is_retryable(self, exc: requests.RequestException) -> bool:
        """Prüft, ob nach einer RequestException ein Retry sinnvoll ist.

        Args:
            exc: Aufgetretene Request- oder HTTP-Exception.

        Returns:
            ``True``, wenn bei ``HTTPError`` der Statuscode in
            ``TRANSIENT_STATUS_CODES`` liegt oder bei anderen
            ``RequestException``-Typen (z. B. Timeout, Verbindungsfehler).
            ``False`` bei nicht-transienten HTTP-Fehlern (z. B. 403, 404).
        """
        if isinstance(exc, requests.HTTPError):
            return (
                exc.response is not None
                and exc.response.status_code in self.TRANSIENT_STATUS_CODES
            )
        return True

    @staticmethod
    def _request_error_status(exc: requests.RequestException) -> Optional[int]:
        """Extrahiert den HTTP-Statuscode aus einer RequestException.

        Args:
            exc: Aufgetretene Request- oder HTTP-Exception.

        Returns:
            HTTP-Statuscode bei ``HTTPError`` mit Response, sonst ``None``.
        """
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            return exc.response.status_code
        return None

    def _log_request_failure(
        self,
        method: str,
        url: str,
        exc: requests.RequestException,
        attempt: int,
        remaining_retries: int,
        *,
        will_retry: bool,
        wait_time: Optional[float] = None,
    ) -> None:
        """Protokolliert einen fehlgeschlagenen HTTP-Versuch strukturiert.

        Schreibt Statuscode, URL (ohne Token), Versuchsnummer, verbleibende
        Retries und ggf. Wartezeit ins Log. Der Authorization-Header wird
        nicht protokolliert.

        Args:
            method: HTTP-Methode, z. B. ``GET``.
            url: Angefragte URL.
            exc: Aufgetretene Request- oder HTTP-Exception.
            attempt: Nullbasierter Index des aktuellen Versuchs.
            remaining_retries: Anzahl verbleibender Retries nach diesem Versuch.
            will_retry: ``True``, wenn ein weiterer Versuch folgt.
            wait_time: Geplante Wartezeit in Sekunden vor dem nächsten Versuch.
                ``None``, wenn kein Retry erfolgt.
        """
        status_code = self._request_error_status(exc)
        fields = [
            f"method={method}",
            f"url={_safe_log_url(url)}",
            f"attempt={attempt + 1}/{self.MAX_RETRIES}",
            f"remaining_retries={remaining_retries}",
        ]
        if status_code is not None:
            fields.append(f"status_code={status_code}")
        else:
            fields.append(f"error_type={type(exc).__name__}")
        if wait_time is not None:
            fields.append(f"wait_time_s={wait_time}")

        message = ", ".join(fields)
        if will_retry:
            logger.warning("Request failed, retry pending: %s", message)
        else:
            logger.error("Request failed, no retries left: %s", message)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Führt einen authentifizierten HTTP-Request mit Retry-Logik aus.

        Wiederholt transient fehlgeschlagene Anfragen bis zu ``MAX_RETRIES``
        Mal mit exponentiellem Backoff (``2 ** attempt`` Sekunden). Nicht-
        retrybare Fehler und endgültige Fehlschläge werden strukturiert
        geloggt und als Exception weitergereicht.

        Args:
            method: HTTP-Methode, z. B. ``GET`` oder ``POST``.
            url: Ziel-URL der Anfrage.
            **kwargs: Weitere Argumente für ``requests.Session.request``,
                z. B. ``params`` oder ``json``.

        Returns:
            Erfolgreiche HTTP-Response mit Statuscode < 400.

        Raises:
            requests.HTTPError: Bei nicht-retrybarem HTTP-Fehler oder nach
                Ausschöpfen aller Versuche.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                aller Versuche.
        """
        last_error: Optional[Exception] = None

        for attempt in range(self.MAX_RETRIES):
            remaining_retries = self.MAX_RETRIES - attempt - 1
            try:
                resp = self.session.request(method, url, timeout=15, **kwargs)
                resp.raise_for_status()
                return resp
            except requests.RequestException as exc:
                last_error = exc
                if not self._is_retryable(exc):
                    self._log_request_failure(
                        method,
                        url,
                        exc,
                        attempt,
                        remaining_retries,
                        will_retry=False,
                    )
                    raise

                if attempt < self.MAX_RETRIES - 1:
                    wait_time = float(2 ** attempt)
                    self._log_request_failure(
                        method,
                        url,
                        exc,
                        attempt,
                        remaining_retries,
                        will_retry=True,
                        wait_time=wait_time,
                    )
                    time.sleep(wait_time)
                else:
                    self._log_request_failure(
                        method,
                        url,
                        exc,
                        attempt,
                        remaining_retries,
                        will_retry=False,
                    )
                    raise last_error  # type: ignore[misc]

        raise last_error  # type: ignore[misc]

    def search_packages(self, query: str, rows: int = 100) -> List[Dict]:
        """Sucht CKAN-Packages anhand einer Suchanfrage.

        Ruft ``package_search`` auf und schließt private Datensätze ein, sofern
        der API-Token die erforderlichen Berechtigungen hat.

        Args:
            query: CKAN-Suchstring, z. B. ``FAIRagro UC6``.
            rows: Maximale Anzahl zurückgegebener Ergebnisse. Standard: 100.

        Returns:
            Liste der Package-Dicts aus dem ``results``-Feld der CKAN-Response.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern nach Ausschöpfen der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
            RuntimeError: Wenn CKAN ``success: false`` zurückgibt.
        """
        resp = self._request(
            "GET",
            f"{self.api_url}/package_search",
            params={"q": query, "rows": rows, "include_private": True},
        )
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"CKAN API Fehler: {data}")
        return data["result"]["results"]

    def get_package(self, package_id: str) -> Dict:
        """Lädt vollständige Metadaten eines Packages.

        Args:
            package_id: Package-UUID oder Name-Slug, z. B.
                ``fairagro-uc6``.

        Returns:
            Package-Dict aus dem ``result``-Feld von ``package_show``.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern nach Ausschöpfen der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
            RuntimeError: Wenn CKAN ``success: false`` zurückgibt.
        """
        resp = self._request(
            "GET",
            f"{self.api_url}/package_show",
            params={"id": package_id},
        )
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"CKAN package_show Fehler für {package_id}: {data}")
        return data["result"]

    def _fetch_relationships_list(self, package_id: str) -> List[Dict]:
        """Ruft Rohdaten von ``package_relationships_list`` ab.

        AgriHUB liefert in diesem Endpunkt teils Name-Slugs statt UUIDs in den
        Feldern ``subject`` und ``object``. Relationship-Typen umfassen z. B.
        ``linked_from``.

        Args:
            package_id: Package-UUID oder Name-Slug.

        Returns:
            Liste der Relationship-Dicts aus dem ``result``-Feld. Leere Liste,
            wenn kein ``result`` vorhanden ist.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern nach Ausschöpfen der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
        """
        resp = self._request(
            "GET",
            f"{self.api_url}/package_relationships_list",
            params={"id": package_id},
        )
        return resp.json().get("result", [])

    def _resolve_package_uuid(
        self,
        identifier: str,
        uuid_cache: Dict[str, str],
    ) -> Optional[str]:
        """Löst einen Package-Identifier in die kanonische UUID auf.

        Nutzt einen Cache, um wiederholte ``package_show``-Aufrufe für bereits
        bekannte Slugs oder UUIDs zu vermeiden.

        Args:
            identifier: Package-UUID oder Name-Slug.
            uuid_cache: Mapping von bekannten Identifiern zu UUIDs; wird bei
                erfolgreicher Auflösung erweitert.

        Returns:
            Kanonische Package-UUID oder ``None``, wenn der Zugriff mit 403
            verweigert wird.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern außer 403 nach Ausschöpfen
                der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
            RuntimeError: Wenn CKAN ``success: false`` bei ``package_show``
                zurückgibt.
        """
        if identifier in uuid_cache:
            return uuid_cache[identifier]
        try:
            resolved = self.get_package(identifier)["id"]
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 403:
                logger.warning("Kein Zugriff auf Package %s – übersprungen", identifier)
                return None
            raise
        uuid_cache[identifier] = resolved
        return resolved

    def get_relationships(
        self,
        package_id: str,
        depth: int,
        meta: Optional[Dict] = None,
        uuid_cache: Optional[Dict[str, str]] = None,
    ) -> List[RelationshipEdge]:
        """Kombiniert und dedupliziert alle Relationships eines Packages.

        Vereinheitlicht Daten aus ``package_show`` (``relationships_as_subject``
        / ``relationships_as_object`` mit UUIDs) und
        ``package_relationships_list`` (teils Slugs). Slugs werden über
        ``package_show`` in UUIDs aufgelöst.

        Args:
            package_id: Package-UUID oder Name-Slug des Ausgangspackages.
            depth: BFS-Tiefe des Ausgangspackages relativ zum Harvest-Root.
            meta: Bereits geladene Package-Metadaten. Wenn ``None``, wird
                ``get_package(package_id)`` aufgerufen.
            uuid_cache: Optionaler Cache für Slug-zu-UUID-Auflösungen. Wird
                während der Traversierung gemeinsam genutzt.

        Returns:
            Deduplizierte Liste von ``RelationshipEdge``-Objekten mit
            kanonischen UUIDs in ``source_id`` und ``target_id``. Self-Loops
            und doppelte Kanten mit gleichem Typ werden ausgeschlossen.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern außer 403 auf
                ``package_relationships_list`` nach Ausschöpfen der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
            RuntimeError: Wenn ``package_show`` fehlschlägt und ``meta`` nicht
                übergeben wurde.
        """
        if meta is None:
            meta = self.get_package(package_id)

        pkg_uuid = meta["id"]
        cache = uuid_cache if uuid_cache is not None else {}
        cache.setdefault(pkg_uuid, pkg_uuid)
        cache.setdefault(meta["name"], pkg_uuid)

        seen_edges: Set[Tuple[str, str, str]] = set()
        edges: List[RelationshipEdge] = []

        def add_edge(source: str, target: str, rel_type: str) -> None:
            if source == target:
                return
            key = (source, target, rel_type)
            if key in seen_edges:
                return
            seen_edges.add(key)
            edges.append(RelationshipEdge(source, target, rel_type, depth))

        for rel in meta.get("relationships_as_subject", []) + meta.get("relationships_as_object", []):
            rel_type = rel.get("type", "unknown")
            extras = rel.get("__extras", {})
            subject = extras.get("subject_package_id")
            target = extras.get("object_package_id")
            if subject and target:
                add_edge(subject, target, rel_type)

        seen_list_rels: Set[Tuple[str, str, str]] = set()
        for lookup_id in (pkg_uuid, meta["name"]):
            try:
                list_rels = self._fetch_relationships_list(lookup_id)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 403:
                    logger.warning("Kein Zugriff auf Relationships für %s", lookup_id)
                    continue
                raise
            for rel in list_rels:
                rel_key = (rel.get("subject"), rel.get("object"), rel.get("type"))
                if rel_key in seen_list_rels:
                    continue
                seen_list_rels.add(rel_key)
                rel_type = rel.get("type", "unknown")
                subject = self._resolve_package_uuid(rel["subject"], cache) if rel.get("subject") else None
                target = self._resolve_package_uuid(rel["object"], cache) if rel.get("object") else None
                if subject and target:
                    add_edge(subject, target, rel_type)

        return edges

    def harvest_linked_assets(self, root_id: str) -> Tuple[Dict[str, Dict], List[RelationshipEdge]]:
        """Traversiert rekursiv alle mit dem Root verknüpften Packages (BFS).

        Startet beim angegebenen Root-Package und folgt allen Kanten aus
        ``get_relationships``. Bereits besuchte Packages werden nicht erneut
        traversiert, wodurch Zyklen im Relationship-Graphen keine
        Endlosschleifen verursachen.

        Args:
            root_id: UUID oder Name-Slug des Einstiegs-Packages, z. B.
                ``fairagro-uc6``.

        Returns:
            Tuple aus:
                - ``packages``: Dict ``{uuid: package_show-Dict}`` aller
                  erreichbaren Packages. Jedes Dict enthält zusätzlich
                  ``_traversal_depth``.
                - ``edges``: Deduplizierte Liste aller ``RelationshipEdge``-
                  Objekte entlang der Traversierung.

        Raises:
            requests.HTTPError: Bei HTTP-Fehlern außer 403 auf einzelnen
                Packages nach Ausschöpfen der Retries.
            requests.RequestException: Bei Netzwerkfehlern nach Ausschöpfen
                der Retries.
            RuntimeError: Wenn ``package_show`` für das Root-Package fehlschlägt.
        """
        packages: Dict[str, Dict] = {}
        depths: Dict[str, int] = {}
        edges: List[RelationshipEdge] = []
        seen_edges: Set[Tuple[str, str, str]] = set()
        uuid_cache: Dict[str, str] = {}
        queue: deque = deque([(root_id, 0)])

        while queue:
            current_id, depth = queue.popleft()

            try:
                meta = self.get_package(current_id)
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 403:
                    logger.warning("Kein Zugriff auf Package %s – übersprungen", current_id)
                    continue
                raise

            pkg_uuid = meta["id"]
            if pkg_uuid in packages:
                continue

            packages[pkg_uuid] = meta
            depths[pkg_uuid] = depth

            for edge in self.get_relationships(pkg_uuid, depth, meta=meta, uuid_cache=uuid_cache):
                edge_key = (edge.source_id, edge.target_id, edge.relationship_type)
                if edge_key not in seen_edges:
                    seen_edges.add(edge_key)
                    edges.append(edge)

                for neighbor_uuid in (edge.source_id, edge.target_id):
                    if neighbor_uuid != pkg_uuid and neighbor_uuid not in packages:
                        queue.append((neighbor_uuid, depth + 1))

        for meta in packages.values():
            meta["_traversal_depth"] = depths[meta["id"]]

        return packages, edges


def _parse_person_field(person_field, name_key: str) -> str:
    """Parse AgriHUB person field (JSON string or list) into readable names."""
    if not person_field:
        return ""
    if isinstance(person_field, str):
        try:
            person_field = json.loads(person_field)
        except json.JSONDecodeError:
            return person_field
    if isinstance(person_field, list):
        names = []
        for entry in person_field:
            if isinstance(entry, dict):
                names.append(entry.get(name_key, ""))
            else:
                names.append(str(entry))
        return ", ".join(n for n in names if n)
    return str(person_field)


def _parse_author(author_field) -> str:
    """Parse AgriHUB author field (JSON string or list) into readable names."""
    return _parse_person_field(author_field, "author_name")


def _parse_maintainer(maintainer_field) -> str:
    """Parse AgriHUB maintainer field (JSON string or list) into readable names."""
    return _parse_person_field(maintainer_field, "maintainer_name")


def _format_licence_agreement(licence_agreement) -> str:
    """Format licence_agreement list or scalar as readable string."""
    if not licence_agreement:
        return ""
    if isinstance(licence_agreement, list):
        return ", ".join(str(item) for item in licence_agreement)
    return str(licence_agreement)


def _format_spatial(spatial) -> str:
    """Serialize spatial metadata (GeoJSON string or dict) for export."""
    if not spatial:
        return ""
    if isinstance(spatial, dict):
        return json.dumps(spatial, ensure_ascii=False)
    return str(spatial)


def _relationship_count(pkg_id: str, edges: List[RelationshipEdge]) -> int:
    return sum(1 for e in edges if e.source_id == pkg_id or e.target_id == pkg_id)


def build_archiving_table(
    client: CKANAgriHubClient,
    packages: Dict[str, Dict],
    edges: List[RelationshipEdge],
) -> pd.DataFrame:
    """Erstellt Tabelle im Format der Anbietungsliste_Forschungsdaten."""
    rows = []
    for pkg_id, meta in sorted(packages.items(), key=lambda x: x[1].get("_traversal_depth", 0)):
        art_der_daten = ", ".join(g["title"] for g in meta.get("groups", []))
        formate = ", ".join(sorted({r.get("format", "") for r in meta.get("resources", []) if r.get("format")}))
        restricted = any(r.get("restricted_level") not in (None, "public") for r in meta.get("resources", []))

        rows.append({
            "Titel": meta.get("title"),
            "Art der Daten": art_der_daten,
            "Herkunft der Daten": (meta.get("organization") or {}).get("title"),
            "Autor": _parse_author(meta.get("author")),
            "Maintainer": _parse_maintainer(meta.get("maintainer")),
            "Dateiformat": formate or "(kein Format angegeben)",
            "Erhebungsbeginn": meta.get("begin_collection_date", "-"),
            "Erhebungsende": meta.get("end_collection_date", "-"),
            "Metadaten erstellt": meta.get("metadata_created"),
            "Metadaten geändert": meta.get("metadata_modified"),
            "Speicherort": f"{client.base_url}/dataset/{meta.get('name')}",
            "Beschreibung": (meta.get("notes") or "").split("\n")[0][:150],
            "Beschreibung (vollständig)": meta.get("notes") or "",
            "Tags": ", ".join(t["name"] for t in meta.get("tags", [])),
            "Lizenz": meta.get("license_title"),
            "Lizenzvereinbarung": _format_licence_agreement(meta.get("licence_agreement")),
            "Räumlicher Bezug": _format_spatial(meta.get("spatial")),
            "Zugriffsbeschränkt": "Ja" if restricted else "Nein",
            "Traversal_Depth": meta.get("_traversal_depth", 0),
            "Relationship_Count": _relationship_count(pkg_id, edges),
            "Package_ID": pkg_id,
            "Package_Name": meta.get("name"),
        })
    return pd.DataFrame(rows)


def build_resources_table(packages: Dict[str, Dict]) -> pd.DataFrame:
    """Flatten package resources into a tabular export."""
    rows = []
    for pkg_id, meta in sorted(packages.items(), key=lambda x: x[1].get("_traversal_depth", 0)):
        for resource in meta.get("resources", []):
            rows.append({
                "Package_ID": pkg_id,
                "Package_Name": meta.get("name"),
                "Resource_ID": resource.get("id"),
                "Resource_Name": resource.get("name"),
                "Description": resource.get("description"),
                "Format": resource.get("format"),
                "MIME_Type": resource.get("mimetype"),
                "Size": resource.get("size"),
                "URL": resource.get("url"),
                "URL_Type": resource.get("url_type"),
                "Restricted_Level": resource.get("restricted_level"),
                "Resource_Type": resource.get("resource_type"),
                "Position": resource.get("position"),
                "Created": resource.get("created"),
                "Last_Modified": resource.get("last_modified"),
                "Metadata_Modified": resource.get("metadata_modified"),
                "Datastore_Active": resource.get("datastore_active"),
            })
    return pd.DataFrame(rows)


def export_package_json(packages: Dict[str, Dict], output_dir: Path) -> int:
    """Write full package_show dicts to output_dir/packages/{name}.json."""
    packages_dir = output_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)
    for meta in packages.values():
        export_meta = {key: value for key, value in meta.items() if not key.startswith("_")}
        path = packages_dir / f"{meta['name']}.json"
        with path.open("w", encoding="utf-8") as handle:
            json.dump(export_meta, handle, ensure_ascii=False, indent=2)
    return len(packages)


def build_relationship_graph(
    edges: List[RelationshipEdge],
    packages: Dict[str, Dict],
) -> pd.DataFrame:
    """Build relationship graph DataFrame for CSV/JSON export."""
    id_to_name = {pid: meta["name"] for pid, meta in packages.items()}
    rows = []
    for edge in edges:
        rows.append({
            "source_id": edge.source_id,
            "source_name": id_to_name.get(edge.source_id, edge.source_id),
            "target_id": edge.target_id,
            "target_name": id_to_name.get(edge.target_id, edge.target_id),
            "relationship_type": edge.relationship_type,
            "depth": edge.depth,
        })
    return pd.DataFrame(rows)


def _load_config() -> Tuple[str, str, str]:
    load_dotenv()
    token = os.environ.get("AGRIHUB_API_TOKEN")
    if not token:
        raise RuntimeError(
            "AGRIHUB_API_TOKEN not set. Copy .env.example to .env and add your token."
        )
    base_url = os.environ.get("AGRIHUB_BASE_URL", "https://agrihub.gis.lrg.tum.de")
    root_package = os.environ.get("UC6_ROOT_PACKAGE", "fairagro-uc6")
    return base_url, token, root_package


if __name__ == "__main__":
    base_url, token, root_package = _load_config()
    client = CKANAgriHubClient(base_url, token)

    root = client.get_package(root_package)
    logger.info("Starte Harvesting ab: %s (%s)", root["title"], root["name"])

    packages, edges = client.harvest_linked_assets(root["id"])

    df = build_archiving_table(client, packages, edges)
    graph_df = build_relationship_graph(edges, packages)
    resources_df = build_resources_table(packages)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    metadata_path = OUTPUT_DIR / "UC6_Metadaten_Archivierung.xlsx"
    graph_csv_path = OUTPUT_DIR / "UC6_Relationship_Graph.csv"
    graph_json_path = OUTPUT_DIR / "UC6_Relationship_Graph.json"
    resources_path = OUTPUT_DIR / "UC6_Resources.csv"
    packages_dir = OUTPUT_DIR / "packages"

    df.to_excel(metadata_path, index=False, sheet_name="Metadaten")
    graph_df.to_csv(graph_csv_path, index=False)
    graph_df.to_json(graph_json_path, orient="records", indent=2)
    resources_df.to_csv(resources_path, index=False)
    package_json_count = export_package_json(packages, OUTPUT_DIR)

    logger.info(
        "%d packages, %d relationships, %d resources exported.",
        len(df),
        len(graph_df),
        len(resources_df),
    )
    logger.info("Metadata: %s", metadata_path)
    logger.info("Graph: %s", graph_csv_path)
    logger.info("Resources: %s", resources_path)
    logger.info("Package JSON: %d files in %s", package_json_count, packages_dir)

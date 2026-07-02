#!/usr/bin/env python3
"""
visualise-relations.py

Visualisiert den FAIRagro UC6 Relationship Graph aus einer JSON-Edge-Liste
als gerichteten Netzwerkgraphen.

Erwartet:
    output/UC6_Relationship_Graph.json  (Liste von Edge-Dicts mit
        source_id, source_name, target_id, target_name,
        relationship_type, depth)

Erzeugt:
    output/uc6_relationship_graph.png

Nutzung:
    python visualise-relations.py
    python visualise-relations.py --input custom.json --output custom.png
    python visualise-relations.py --layout shell
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt
import networkx as nx

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Konfiguration
# --------------------------------------------------------------------------- #

DEFAULT_INPUT = Path("output/UC6_Relationship_Graph.json")
DEFAULT_OUTPUT = Path("output/uc6_relationship_graph.png")

REL_TYPE_COLORS: Dict[str, str] = {
    "links_to": "#3498db",       # blau
    "linked_from": "#95a5a6",    # grau
    "depends_on": "#e74c3c",     # rot
    "dependency_of": "#e67e22",  # orange
}
DEFAULT_EDGE_COLOR = "#333333"
ROOT_NODE_COLOR = "#f1c40f"      # gelb
DEFAULT_NODE_COLOR = "#2ecc71"   # grün

FIGSIZE = (18, 14)
DPI = 150


# --------------------------------------------------------------------------- #
# Kernlogik
# --------------------------------------------------------------------------- #

def load_edges(input_path: Path) -> List[Dict]:
    """Lädt die Edge-Liste aus der JSON-Datei."""
    if not input_path.exists():
        logger.error("Eingabedatei nicht gefunden: %s", input_path)
        sys.exit(1)

    with input_path.open("r", encoding="utf-8") as f:
        edges = json.load(f)

    if not isinstance(edges, list) or not edges:
        logger.error("JSON-Datei enthält keine gültige Edge-Liste.")
        sys.exit(1)

    logger.info("Geladen: %d Kanten aus %s", len(edges), input_path)
    return edges


def build_graph(edges: List[Dict]) -> nx.DiGraph:
    """Baut einen gerichteten networkx-Graphen aus der Edge-Liste auf."""
    graph = nx.DiGraph()
    for edge in edges:
        source = edge.get("source_name", edge.get("source_id", "unknown"))
        target = edge.get("target_name", edge.get("target_id", "unknown"))
        graph.add_edge(
            source,
            target,
            rel_type=edge.get("relationship_type", "unknown"),
            depth=edge.get("depth", 0),
        )
    logger.info("Graph aufgebaut: %d Knoten, %d Kanten",
                graph.number_of_nodes(), graph.number_of_edges())
    return graph


def compute_layout(graph: nx.DiGraph, layout: str, edges: List[Dict]) -> Dict:
    """Berechnet die Knotenposition je nach gewähltem Layout-Algorithmus."""
    if layout == "spring":
        return nx.spring_layout(graph, k=1.2, seed=42, iterations=100)
    if layout == "kamada_kawai":
        return nx.kamada_kawai_layout(graph)
    if layout == "circular":
        return nx.circular_layout(graph)
    if layout == "shell":
        # Ringe nach dem depth-Feld aus der ursprünglichen JSON gruppieren
        depth_groups: Dict[int, set] = {}
        for edge in edges:
            d = edge.get("depth", 0)
            depth_groups.setdefault(d, set()).add(edge["source_name"])
            depth_groups.setdefault(d, set()).add(edge["target_name"])
        nlist = [sorted(depth_groups[d]) for d in sorted(depth_groups.keys())]
        return nx.shell_layout(graph, nlist=nlist)

    logger.warning("Unbekanntes Layout '%s', verwende 'spring' als Fallback.", layout)
    return nx.spring_layout(graph, k=1.2, seed=42, iterations=100)


def draw_graph(graph: nx.DiGraph, pos: Dict, root_node: str, output_path: Path) -> None:
    """Rendert und speichert den Graphen als PNG."""
    edge_colors = [
        REL_TYPE_COLORS.get(graph[u][v]["rel_type"], DEFAULT_EDGE_COLOR)
        for u, v in graph.edges()
    ]
    node_degrees = dict(graph.degree())
    node_sizes = [300 + node_degrees[n] * 150 for n in graph.nodes()]
    node_colors = [
        ROOT_NODE_COLOR if n == root_node else DEFAULT_NODE_COLOR
        for n in graph.nodes()
    ]

    plt.figure(figsize=FIGSIZE)

    nx.draw_networkx_nodes(
        graph, pos, node_size=node_sizes, node_color=node_colors,
        edgecolors="black", linewidths=1.2, alpha=0.9,
    )
    nx.draw_networkx_edges(
        graph, pos, edge_color=edge_colors, arrows=True,
        arrowsize=12, alpha=0.5, width=1.2,
        connectionstyle="arc3,rad=0.1",
    )
    nx.draw_networkx_labels(graph, pos, font_size=8, font_weight="bold")

    legend_elements = [
        plt.Line2D([0], [0], color=c, lw=3, label=t)
        for t, c in REL_TYPE_COLORS.items()
    ]
    legend_elements.append(
        plt.scatter([], [], c=ROOT_NODE_COLOR, s=100,
                    edgecolors="black", label=f"Root: {root_node}")
    )
    plt.legend(handles=legend_elements, loc="upper left",
               fontsize=10, framealpha=0.9)

    plt.title("UC6 Relationship Graph — FAIRagro Datenlineage (AgriHub)",
              fontsize=16, fontweight="bold")
    plt.axis("off")
    plt.tight_layout()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_path, dpi=DPI, bbox_inches="tight")
    plt.close()

    logger.info("Grafik gespeichert unter: %s", output_path)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Visualisiert den UC6 Relationship Graph aus einer JSON-Edge-Liste."
    )
    parser.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT,
        help=f"Pfad zur Eingabe-JSON (Standard: {DEFAULT_INPUT})",
    )
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT,
        help=f"Pfad zur Ausgabe-PNG (Standard: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--layout", type=str, default="spring",
        choices=["spring", "kamada_kawai", "circular", "shell"],
        help="Layout-Algorithmus für die Knotenanordnung (Standard: spring)",
    )
    parser.add_argument(
        "--root", type=str, default="fairagro-uc6",
        help="Name des Root-Knotens, der farblich hervorgehoben wird.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    edges = load_edges(args.input)
    graph = build_graph(edges)
    pos = compute_layout(graph, args.layout, edges)
    draw_graph(graph, pos, args.root, args.output)


if __name__ == "__main__":
    main()

"""
graph_loader.py
===============
Loads the Graphify-generated graph.json into a NetworkX graph object.
Also loads .graphify_analysis.json for community data and god-node info.

PURPOSE:
--------
This module is the "data layer" of the agent. It reads the JSON files that
Graphify produced and converts them into an in-memory graph that the
query_engine can traverse efficiently.

WHAT IT DOES:
- Reads graph.json (nodes = classes/functions/files, edges = calls/imports/uses)
- Reads .graphify_analysis.json (community clusters, god nodes, cohesion scores)
- Reads manifest.json (file hashes for change detection)
- Provides helper methods to access raw node/edge data
"""

import json
import pathlib
from typing import Any, Dict, List, Optional

try:
    import networkx as nx
    from networkx.readwrite import json_graph
    HAS_NETWORKX = True
except ImportError:
    HAS_NETWORKX = False


class GraphLoader:
    """
    Loads and manages the Graphify knowledge graph from disk.

    Attributes:
        graph_path:     Path to graphify-out/graph.json
        analysis_path:  Path to graphify-out/.graphify_analysis.json
        manifest_path:  Path to graphify-out/manifest.json
        root_path:      Path to graphify-out/.graphify_root (project root)
        graph:          NetworkX Graph object (or raw dict if networkx unavailable)
        analysis:       Parsed analysis JSON (communities, gods, cohesion)
        manifest:       Parsed manifest JSON (file hashes and timestamps)
        project_root:   Absolute path to the analyzed source project
    """

    def __init__(self, graphify_out_dir: str):
        """
        Initialize the loader by pointing it at a graphify-out directory.

        Args:
            graphify_out_dir: Absolute path to the graphify-out folder
                              e.g., "C:/Users/.../sample-python-repository/graphify-out"
        """
        self.base_dir = pathlib.Path(graphify_out_dir)
        self.graph_path = self.base_dir / "graph.json"
        self.analysis_path = self.base_dir / ".graphify_analysis.json"
        self.manifest_path = self.base_dir / "manifest.json"
        self.root_path = self.base_dir / ".graphify_root"
        self.shared_graph_path = (
            self.base_dir if self.base_dir.name == "shared_graph.json"
            else self.base_dir / "shared_graph.json"
        )

        # Data holders (populated by load())
        self.graph = None          # NetworkX graph or raw dict
        self.raw_graph_data = None # Raw JSON dict from graph.json
        self.analysis = None       # Parsed analysis data
        self.manifest = None       # Parsed manifest data
        self.project_root = None   # String path from .graphify_root
        self.is_shared_graph = False

    def load(self) -> "GraphLoader":
        """
        Load all Graphify output files into memory.
        Returns self for method chaining.

        Raises:
            FileNotFoundError: If graph.json doesn't exist.
        """
        if self.shared_graph_path.is_file():
            with self.shared_graph_path.open("r", encoding="utf-8") as graph_file:
                self.raw_graph_data = json.load(graph_file)
            if self.raw_graph_data.get("schema_version") != "1.0":
                raise ValueError(
                    f"Unsupported shared graph schema version: "
                    f"{self.raw_graph_data.get('schema_version')}"
                )
            if not isinstance(self.raw_graph_data.get("nodes"), list) or not isinstance(
                self.raw_graph_data.get("edges"), list
            ):
                raise ValueError("Shared graph requires nodes and edges arrays")
            self.is_shared_graph = True
            metadata = self.raw_graph_data.get("metadata", {})
            self.project_root = metadata.get("repository_root")
            self.analysis = metadata.get("analysis", {}).get("Graphify", {})
            self.manifest = {}
            if HAS_NETWORKX:
                self.graph = nx.MultiDiGraph()
                for node in self.raw_graph_data["nodes"]:
                    self.graph.add_node(node["id"], **node)
                for edge in self.raw_graph_data["edges"]:
                    self.graph.add_edge(edge["source"], edge["target"], key=edge["id"], **edge)
            else:
                self.graph = self.raw_graph_data
            print(
                f"[GraphLoader] Loaded shared graph: {len(self.raw_graph_data['nodes'])} nodes, "
                f"{len(self.raw_graph_data['edges'])} edges"
            )
            return self

        # --- 1. Load graph.json ---
        if not self.graph_path.exists():
            raise FileNotFoundError(
                f"graph.json not found at {self.graph_path}. "
                f"Run Graphify first on the target repository."
            )

        with open(self.graph_path, "r", encoding="utf-8") as f:
            self.raw_graph_data = json.load(f)

        # Convert to NetworkX graph if available
        if HAS_NETWORKX:
            # NetworkX 3.x expects 'edges' key, but Graphify outputs 'links'.
            # Create a copy with the correct key name.
            graph_data_for_nx = dict(self.raw_graph_data)
            if "links" in graph_data_for_nx and "edges" not in graph_data_for_nx:
                graph_data_for_nx["edges"] = graph_data_for_nx.pop("links")
            self.graph = json_graph.node_link_graph(graph_data_for_nx)
            print(f"[GraphLoader] Loaded NetworkX graph: "
                  f"{self.graph.number_of_nodes()} nodes, "
                  f"{self.graph.number_of_edges()} edges")
        else:
            # Fallback: use raw dicts for queries
            self.graph = self.raw_graph_data
            node_count = len(self.raw_graph_data.get("nodes", []))
            edge_count = len(self.raw_graph_data.get("links", []))
            print(f"[GraphLoader] Loaded raw graph: {node_count} nodes, {edge_count} edges")

        # --- 2. Load .graphify_analysis.json (optional) ---
        if self.analysis_path.exists():
            with open(self.analysis_path, "r", encoding="utf-8") as f:
                self.analysis = json.load(f)
            print(f"[GraphLoader] Loaded analysis data "
                  f"({len(self.analysis.get('gods', []))} god nodes)")
        else:
            self.analysis = {}
            print("[GraphLoader] No analysis file found (optional)")

        # --- 3. Load manifest.json (optional) ---
        if self.manifest_path.exists():
            with open(self.manifest_path, "r", encoding="utf-8") as f:
                self.manifest = json.load(f)
            print(f"[GraphLoader] Loaded manifest ({len(self.manifest)} tracked files)")
        else:
            self.manifest = {}

        # --- 4. Load .graphify_root (optional) ---
        if self.root_path.exists():
            stored_root = pathlib.Path(
                self.root_path.read_text(encoding="utf-8").strip()
            )
            if stored_root.is_dir():
                self.project_root = str(stored_root)
            else:
                candidate = self.base_dir.parent
                self.project_root = str(candidate) if candidate.is_dir() else None
        elif self.base_dir.parent.is_dir():
            self.project_root = str(self.base_dir.parent)
        else:
            self.project_root = None
        if self.project_root:
            print(f"[GraphLoader] Project root: {self.project_root}")

        return self

    def get_all_nodes(self) -> List[Dict[str, Any]]:
        """Return all nodes as a list of dicts."""
        if self.is_shared_graph:
            return self.raw_graph_data.get("nodes", [])
        if HAS_NETWORKX and isinstance(self.graph, nx.Graph):
            return [{"id": n, **self.graph.nodes[n]} for n in self.graph.nodes()]
        else:
            return self.raw_graph_data.get("nodes", [])

    def get_all_edges(self) -> List[Dict[str, Any]]:
        """Return all edges as a list of dicts."""
        if self.is_shared_graph:
            return self.raw_graph_data.get("edges", [])
        if HAS_NETWORKX and isinstance(self.graph, nx.Graph):
            return [{"source": u, "target": v, **d}
                    for u, v, d in self.graph.edges(data=True)]
        else:
            return self.raw_graph_data.get("links", [])

    def get_node_by_id(self, node_id: str) -> Optional[Dict[str, Any]]:
        """Lookup a specific node by its unique ID."""
        if self.is_shared_graph:
            for node in self.raw_graph_data.get("nodes", []):
                if node.get("id") == node_id:
                    return node
            return None
        if HAS_NETWORKX and isinstance(self.graph, nx.Graph):
            if node_id in self.graph.nodes:
                return {"id": node_id, **self.graph.nodes[node_id]}
        else:
            for node in self.raw_graph_data.get("nodes", []):
                if node.get("id") == node_id:
                    return node
        return None

    def get_neighbors(self, node_id: str) -> List[str]:
        """Get all directly connected node IDs."""
        if self.is_shared_graph:
            neighbors = set()
            for edge in self.raw_graph_data.get("edges", []):
                if edge.get("source") == node_id:
                    neighbors.add(edge.get("target"))
                elif edge.get("target") == node_id:
                    neighbors.add(edge.get("source"))
            return sorted(neighbor for neighbor in neighbors if neighbor)
        if HAS_NETWORKX and isinstance(self.graph, nx.Graph):
            if node_id in self.graph.nodes:
                return list(self.graph.neighbors(node_id))
        else:
            neighbors = set()
            for link in self.raw_graph_data.get("links", []):
                if link.get("source") == node_id:
                    neighbors.add(link.get("target"))
                elif link.get("target") == node_id:
                    neighbors.add(link.get("source"))
            return list(neighbors)
        return []

    def get_god_nodes(self) -> List[Dict[str, Any]]:
        """Return the 'god nodes' (highest-degree hub nodes) from analysis."""
        if self.is_shared_graph:
            return self.analysis.get("gods", [])
        return self.analysis.get("gods", [])

    def get_communities(self) -> Dict[str, List[str]]:
        """Return the community clusters from analysis."""
        return self.analysis.get("communities", {})

    def get_cohesion_scores(self) -> Dict[str, float]:
        """Return community cohesion scores from analysis."""
        return self.analysis.get("cohesion", {})

    def get_tracked_files(self) -> List[str]:
        """Return list of file paths tracked in the manifest."""
        return list(self.manifest.keys()) if self.manifest else []

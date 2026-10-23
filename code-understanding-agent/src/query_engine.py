"""
query_engine.py
===============
High-level query interface on top of the GraphLoader.

PURPOSE:
--------
This is the "business logic" layer. It provides human-friendly query methods
that an MCP server or CLI can call. Each method takes simple parameters
(a search string, a node ID, etc.) and returns structured results.

WHAT IT DOES:
- search_symbol:       Find nodes by name (fuzzy matching)
- get_node_info:       Full details for a specific node
- get_dependencies:    Incoming/outgoing/both edges for a node
- get_community_nodes: All nodes in a community cluster
- get_god_nodes:       Hub nodes with highest connectivity
- get_file_symbols:    All symbols defined in a specific source file
- read_source_code:    Read actual lines from source files
- get_call_chain:      Trace caller→callee chains (BFS)
- get_project_summary: High-level stats about the codebase
"""

import pathlib
from typing import Any, Dict, List, Optional

try:
    import networkx as nx
    HAS_NETWORKX = True
except ImportError:
    HAS_NETWORKX = False

from .graph_loader import GraphLoader


class QueryEngine:
    """
    Provides high-level query methods over the code knowledge graph.

    Usage:
        loader = GraphLoader("path/to/graphify-out").load()
        engine = QueryEngine(loader)
        results = engine.search_symbol("User")
    """

    def __init__(self, loader: GraphLoader):
        self.loader = loader

    # ──────────────────────────────────────────────
    # 1. SEARCH: Find nodes by name
    # ──────────────────────────────────────────────
    def search_symbol(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """
        Search for nodes whose label or ID contains the query string.

        Args:
            query:  Search term (case-insensitive)
            limit:  Max number of results to return

        Returns:
            List of matching nodes with id, label, source_file, community
        """
        query_lower = query.lower()
        results = []

        for node in self.loader.get_all_nodes():
            label = str(node.get("name") or node.get("label") or "").lower()
            node_id = node.get("id", "").lower()
            norm_label = node.get("norm_label", "").lower()

            if (query_lower in label or
                query_lower in node_id or
                query_lower in norm_label):
                results.append({
                    "id": node.get("id"),
                    "label": node.get("name") or node.get("label"),
                    "source_file": node.get("file_path") or node.get("source_file", "unknown"),
                    "source_location": node.get("source_location") or (
                        f"L{node['line_number']}" if node.get("line_number") is not None else ""
                    ),
                    "community": node.get("community"),
                    "type": node.get("type") or (
                        "class" if node.get("_callable_class") else
                        "function" if node.get("_callable") else "symbol"
                    ),
                    "sources": node.get("sources", []),
                    "entry_point_status": node.get("entry_point_status", "unknown"),
                })

            if len(results) >= limit:
                break

        return results

    # ──────────────────────────────────────────────
    # 2. NODE INFO: Full details for one node
    # ──────────────────────────────────────────────
    def get_node_info(self, node_id: str) -> Optional[Dict[str, Any]]:
        """
        Get complete information about a specific node.

        Args:
            node_id: The unique node identifier (e.g., "src_models_user_user")

        Returns:
            Dict with all node properties + neighbor count + neighbor list
        """
        node = self.loader.get_node_by_id(node_id)
        if not node:
            return None

        neighbors = self.loader.get_neighbors(node_id)
        neighbor_details = []
        for nid in neighbors:
            n = self.loader.get_node_by_id(nid)
            if n:
                neighbor_details.append({
                    "id": nid,
                    "label": n.get("name") or n.get("label", nid),
                })

        return {
            **node,
            "degree": len(neighbors),
            "neighbors": neighbor_details,
        }

    # ──────────────────────────────────────────────
    # 3. DEPENDENCIES: Edges for a node
    # ──────────────────────────────────────────────
    def get_dependencies(
        self, node_id: str, direction: str = "both"
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Get dependencies (edges) for a node.

        Args:
            node_id:   Node to query
            direction: "outgoing" (what this node uses),
                       "incoming" (what uses this node),
                       "both" (all connections)

        Returns:
            Dict with "outgoing" and/or "incoming" edge lists
        """
        all_edges = self.loader.get_all_edges()
        outgoing = []
        incoming = []

        for edge in all_edges:
            source = edge.get("source")
            target = edge.get("target")
            edge_info = {
                "source": source,
                "target": target,
                "relation": edge.get("type") or edge.get("relation", "connected"),
                "sources": edge.get("sources", []),
                "properties": edge.get("properties", {}),
            }

            if source == node_id:
                outgoing.append(edge_info)
            if target == node_id:
                incoming.append(edge_info)

        result = {}
        if direction in ("outgoing", "both"):
            result["outgoing"] = outgoing
        if direction in ("incoming", "both"):
            result["incoming"] = incoming

        return result

    # ──────────────────────────────────────────────
    # 4. COMMUNITY: All nodes in a cluster
    # ──────────────────────────────────────────────
    def get_community_nodes(self, community_id: int) -> List[Dict[str, Any]]:
        """
        Get all nodes belonging to a specific community cluster.

        Args:
            community_id: The community number (0, 1, 2, ...)

        Returns:
            List of nodes in that community
        """
        results = []
        for node in self.loader.get_all_nodes():
            community = node.get("community")
            source_properties = node.get("properties", {}).get("Graphify", {})
            if community is None:
                community = source_properties.get("community")
            if str(community) == str(community_id):
                results.append({
                    "id": node.get("id"),
                    "label": node.get("name") or node.get("label"),
                    "source_file": node.get("file_path") or node.get("source_file", "unknown"),
                    "type": node.get("type") or (
                        "class" if node.get("_callable_class") else
                        "function" if node.get("_callable") else "symbol"
                    ),
                })
        return results

    # ──────────────────────────────────────────────
    # 5. GOD NODES: Hub nodes with highest degree
    # ──────────────────────────────────────────────
    def get_god_nodes(self) -> List[Dict[str, Any]]:
        """
        Get the highest-degree hub nodes ("god nodes").
        These are the most interconnected symbols in the codebase.

        Returns:
            List of god nodes with id, label, degree
        """
        return self.loader.get_god_nodes()

    # ──────────────────────────────────────────────
    # 6. FILE SYMBOLS: All symbols in a source file
    # ──────────────────────────────────────────────
    def get_file_symbols(self, file_path: str) -> List[Dict[str, Any]]:
        """
        Get all symbols (classes, functions) defined in a specific file.

        Args:
            file_path: Relative file path (e.g., "src/models/user.py")

        Returns:
            List of nodes whose source_file matches
        """
        results = []
        for node in self.loader.get_all_nodes():
            node_path = node.get("file_path") or node.get("source_file", "")
            if node_path.replace("\\", "/") == file_path.replace("\\", "/"):
                results.append({
                    "id": node.get("id"),
                    "label": node.get("name") or node.get("label"),
                    "source_location": node.get("source_location") or (
                        f"L{node['line_number']}" if node.get("line_number") is not None else ""
                    ),
                    "type": node.get("type") or (
                        "class" if node.get("_callable_class") else
                        "function" if node.get("_callable") else "symbol"
                    ),
                })
        return results

    # ──────────────────────────────────────────────
    # 7. READ SOURCE CODE: Get actual code lines
    # ──────────────────────────────────────────────
    def read_source_code(
        self, file_path: str, start_line: int = 1, end_line: int = 50
    ) -> Optional[Dict[str, Any]]:
        """
        Read actual source code lines from a file in the project.

        Args:
            file_path:  Relative path within the project (e.g., "src/models/user.py")
            start_line: First line to read (1-indexed)
            end_line:   Last line to read (1-indexed, inclusive)

        Returns:
            Dict with file_path, start_line, end_line, and the code content
        """
        if not self.loader.project_root:
            return {"error": "Project root not found in .graphify_root"}

        full_path = pathlib.Path(self.loader.project_root) / file_path
        if not full_path.exists():
            return {"error": f"File not found: {full_path}"}

        try:
            with open(full_path, "r", encoding="utf-8") as f:
                all_lines = f.readlines()

            # Clamp line numbers
            start_idx = max(0, start_line - 1)
            end_idx = min(len(all_lines), end_line)
            selected_lines = all_lines[start_idx:end_idx]

            return {
                "file_path": file_path,
                "start_line": start_line,
                "end_line": end_line,
                "total_lines": len(all_lines),
                "content": "".join(selected_lines),
            }
        except Exception as e:
            return {"error": str(e)}

    # ──────────────────────────────────────────────
    # 8. CALL CHAIN: BFS traversal from a node
    # ──────────────────────────────────────────────
    def get_call_chain(self, node_id: str, max_depth: int = 3) -> Dict[str, Any]:
        """
        Trace the call chain from a node using BFS.
        Shows what a function/class calls, and what those call, etc.

        Args:
            node_id:   Starting node
            max_depth: How many levels deep to traverse

        Returns:
            Dict with the root node and a nested tree of callees
        """
        visited = set()
        chain = self._bfs_chain(node_id, max_depth, 0, visited)
        return chain

    def _bfs_chain(
        self, node_id: str, max_depth: int, current_depth: int, visited: set
    ) -> Dict[str, Any]:
        """Recursive BFS helper for call chain traversal."""
        if current_depth >= max_depth or node_id in visited:
            return {"id": node_id, "label": self._get_label(node_id), "children": []}

        visited.add(node_id)
        neighbors = [
            edge.get("target")
            for edge in self.loader.get_all_edges()
            if edge.get("source") == node_id
            and str(edge.get("type") or edge.get("relation", "")).casefold() in {"calls", "call"}
        ]
        children = []

        for nid in neighbors:
            if nid not in visited:
                child = self._bfs_chain(nid, max_depth, current_depth + 1, visited)
                children.append(child)

        return {
            "id": node_id,
            "label": self._get_label(node_id),
            "depth": current_depth,
            "children": children,
        }

    def _get_label(self, node_id: str) -> str:
        """Get human-readable label for a node."""
        node = self.loader.get_node_by_id(node_id)
        return (node.get("name") or node.get("label", node_id)) if node else node_id

    def get_callers(self, node_id: str) -> List[Dict[str, Any]]:
        """Return direct callers represented by call relationships."""
        return [
            edge for edge in self.loader.get_all_edges()
            if edge.get("target") == node_id
            and str(edge.get("type") or edge.get("relation", "")).casefold() in {"calls", "call"}
        ]

    def get_callees(self, node_id: str) -> List[Dict[str, Any]]:
        """Return direct callees represented by call relationships."""
        return [
            edge for edge in self.loader.get_all_edges()
            if edge.get("source") == node_id
            and str(edge.get("type") or edge.get("relation", "")).casefold() in {"calls", "call"}
        ]

    def get_entry_points(self) -> List[Dict[str, Any]]:
        """Return only entry points explicitly reported by a source tool."""
        return [
            node for node in self.loader.get_all_nodes()
            if node.get("entry_point_status") in {"reported_true", "inferred_true"}
            or (node.get("entry_point_status") != "conflict" and any(
                fact.get("property") == "entry_point" and fact.get("value") is True
                for fact in node.get("source_facts", [])
            ))
        ]

    def get_change_impact(self, node_id: str, max_depth: int = 3) -> Dict[str, Any]:
        """Traverse incoming relationships to identify recorded downstream impact."""
        if max_depth < 1:
            return {"target": node_id, "impacted": [], "max_depth": max_depth}
        seen = {node_id}
        frontier = [(node_id, 0)]
        impacted = []
        edges = self.loader.get_all_edges()
        while frontier:
            current, depth = frontier.pop(0)
            if depth >= max_depth:
                continue
            for edge in edges:
                if edge.get("target") != current:
                    continue
                source = edge.get("source")
                if source in seen:
                    continue
                seen.add(source)
                item = self.loader.get_node_by_id(source) or {"id": source}
                impacted.append({
                    "id": source,
                    "name": item.get("name") or item.get("label", source),
                    "file_path": item.get("file_path") or item.get("source_file"),
                    "depth": depth + 1,
                    "via": edge.get("type") or edge.get("relation", "RELATED"),
                    "sources": edge.get("sources", []),
                })
                frontier.append((source, depth + 1))
        return {"target": node_id, "impacted": impacted, "max_depth": max_depth}

    def get_provenance(self, record_id: str) -> Optional[Dict[str, Any]]:
        """Return source attribution and native facts for a node or edge ID."""
        node = self.loader.get_node_by_id(record_id)
        if node:
            return {
                "id": record_id,
                "sources": node.get("sources", []),
                "properties": node.get("properties", {}),
                "source_facts": node.get("source_facts", []),
            }
        for edge in self.loader.get_all_edges():
            if edge.get("id") == record_id:
                return {
                    "id": record_id,
                    "sources": edge.get("sources", []),
                    "properties": edge.get("properties", {}),
                    "source_facts": edge.get("source_facts", []),
                }
        return None

    # ──────────────────────────────────────────────
    # 9. PROJECT SUMMARY: High-level stats
    # ──────────────────────────────────────────────
    def get_project_summary(self) -> Dict[str, Any]:
        """
        Get a high-level summary of the entire project graph.

        Returns:
            Dict with node count, edge count, file count, community count,
            god nodes, and community details
        """
        all_nodes = self.loader.get_all_nodes()
        all_edges = self.loader.get_all_edges()

        # Count by type
        classes = [
            n for n in all_nodes
            if n.get("type") == "class" or n.get("_callable_class")
        ]
        functions = [
            n for n in all_nodes
            if n.get("type") == "function" or (n.get("_callable") and not n.get("_callable_class"))
        ]

        # Unique source files
        source_files = set()
        for n in all_nodes:
            sf = n.get("file_path") or n.get("source_file")
            if sf:
                source_files.add(sf)

        # Community count
        communities = set()
        for n in all_nodes:
            c = n.get("community")
            if c is None:
                c = n.get("properties", {}).get("Graphify", {}).get("community")
            if c is not None:
                communities.add(c)

        return {
            "project_root": self.loader.project_root or "unknown",
            "total_nodes": len(all_nodes),
            "total_edges": len(all_edges),
            "total_classes": len(classes),
            "total_functions": len(functions),
            "total_source_files": len(source_files),
            "source_files": sorted(source_files),
            "total_communities": len(communities),
            "god_nodes": self.loader.get_god_nodes(),
            "entry_point_count": len(self.get_entry_points()),
            "contributing_sources": sorted({
                source for record in [*all_nodes, *all_edges] for source in record.get("sources", [])
            }),
            "tool_status": self.loader.raw_graph_data.get("metadata", {}).get("tool_status", {}),
            "tracked_files_in_manifest": len(self.loader.get_tracked_files()),
        }

"""Expose the persisted shared graph over the MCP stdio transport."""

import argparse
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List

from mcp.server.fastmcp import FastMCP

from .graph_loader import GraphLoader
from .query_engine import QueryEngine


APP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GRAPH = APP_ROOT / "artifacts" / "sample-python-repository" / "shared_graph.json"


def create_server(graph_path: Path) -> FastMCP:
    """Load one shared graph and expose its query operations as MCP tools."""
    with redirect_stdout(sys.stderr):
        engine = QueryEngine(GraphLoader(str(graph_path)).load())

    server = FastMCP(
        "Code Understanding Shared Graph",
        instructions=(
            "Query the prebuilt canonical shared graph. This server does not run CodeGraphContext "
            "or Graphify; run the analysis pipeline separately to refresh the graph."
        ),
    )

    @server.tool()
    def search_symbol(query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Find graph nodes by symbol name or canonical ID."""
        return engine.search_symbol(query, limit)

    @server.tool()
    def get_project_summary() -> Dict[str, Any]:
        """Return graph counts, analysis sources, and reported entry-point totals."""
        return engine.get_project_summary()

    @server.tool()
    def get_node_info(node_id: str) -> Dict[str, Any]:
        """Return a node and its neighbors, including source provenance."""
        return engine.get_node_info(node_id) or {"error": f"Node not found: {node_id}"}

    @server.tool()
    def get_dependencies(node_id: str, direction: str = "both") -> Dict[str, Any]:
        """Return incoming and/or outgoing relationships for a node."""
        return engine.get_dependencies(node_id, direction)

    @server.tool()
    def get_callers(node_id: str) -> List[Dict[str, Any]]:
        """Return direct callers of a function node."""
        return engine.get_callers(node_id)

    @server.tool()
    def get_callees(node_id: str) -> List[Dict[str, Any]]:
        """Return direct callees of a function node."""
        return engine.get_callees(node_id)

    @server.tool()
    def get_call_chain(node_id: str, max_depth: int = 3) -> Dict[str, Any]:
        """Trace calls from a node to the requested depth."""
        return engine.get_call_chain(node_id, max_depth)

    @server.tool()
    def get_entry_points() -> List[Dict[str, Any]]:
        """List explicitly reported and statically inferred entry points."""
        return engine.get_entry_points()

    @server.tool()
    def get_change_impact(node_id: str, max_depth: int = 3) -> Dict[str, Any]:
        """Trace reverse dependencies from a changed node."""
        return engine.get_change_impact(node_id, max_depth)

    @server.tool()
    def get_provenance(record_id: str) -> Dict[str, Any]:
        """Return source tools, original properties, and facts for a node or edge."""
        return engine.get_provenance(record_id) or {"error": f"Record not found: {record_id}"}

    @server.tool()
    def get_file_symbols(file_path: str) -> List[Dict[str, Any]]:
        """List graph symbols located in a repository-relative file path."""
        return engine.get_file_symbols(file_path)

    @server.tool()
    def get_community_nodes(community_id: int) -> List[Dict[str, Any]]:
        """List nodes assigned to a Graphify community."""
        return engine.get_community_nodes(community_id)

    @server.tool()
    def get_god_nodes() -> List[Dict[str, Any]]:
        """Return the most connected nodes recorded in Graphify analysis."""
        return engine.get_god_nodes()

    @server.tool()
    def read_source_code(file_path: str, start_line: int = 1, end_line: int = 50) -> Dict[str, Any]:
        """Read source lines from the analyzed repository associated with this graph."""
        if not engine.loader.project_root:
            return {"error": "Project root is not recorded in this shared graph."}
        project_root = Path(engine.loader.project_root).resolve()
        source_path = (project_root / file_path).resolve()
        try:
            relative_path = source_path.relative_to(project_root).as_posix()
        except ValueError:
            return {"error": "Source path must remain inside the analyzed repository."}
        return engine.read_source_code(relative_path, start_line, end_line) or {
            "error": f"Source file not available: {file_path}"
        }

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve a persisted shared graph over MCP stdio.")
    parser.add_argument(
        "--graph",
        type=Path,
        default=Path(os.environ.get("SHARED_GRAPH_PATH", DEFAULT_GRAPH)),
        help="Path to shared_graph.json (defaults to SHARED_GRAPH_PATH or the sample artifact).",
    )
    args = parser.parse_args()
    graph_path = args.graph.expanduser().resolve()
    if not graph_path.is_file():
        parser.error(f"Shared graph not found: {graph_path}")
    create_server(graph_path).run(transport="stdio")


if __name__ == "__main__":
    main()

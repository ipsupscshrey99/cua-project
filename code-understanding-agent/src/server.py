"""
server.py
=========
HTTP JSON-RPC server that exposes the query engine for a prebuilt shared graph.

PURPOSE:
--------
This optional HTTP transport serves the canonical shared graph by default. It is
not an MCP server and is separate from the analysis pipeline and stdio MCP server.

HOW TO RUN:
-----------
    python -m src.server

    This starts the server on http://localhost:8765 by default.
    AI agents can then call methods like:
        POST http://localhost:8765/rpc
        {"jsonrpc": "2.0", "method": "search_symbol", "params": {"query": "User"}, "id": 1}

AVAILABLE RPC METHODS:
    - search_symbol(query, limit?)
    - get_node_info(node_id)
    - get_dependencies(node_id, direction?)
    - get_community_nodes(community_id)
    - get_god_nodes()
    - get_file_symbols(file_path)
    - read_source_code(file_path, start_line?, end_line?)
    - get_call_chain(node_id, max_depth?)
    - get_project_summary()
"""

import json
import sys
import os
import pathlib
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Any, Dict

# Add parent dir to path so we can import src package
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from src.graph_loader import GraphLoader
from src.query_engine import QueryEngine
from src.visualizer import render_shared_graph_visualization, render_visualization


# ─────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────
DEFAULT_PORT = 8765

APP_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_SHARED_GRAPH = APP_ROOT / "artifacts" / "sample-python-repository" / "shared_graph.json"
SHARED_GRAPH_PATH = pathlib.Path(os.environ.get("SHARED_GRAPH_PATH", str(DEFAULT_SHARED_GRAPH)))
LEGACY_GRAPHIFY_OUT = os.environ.get("GRAPHIFY_OUT_DIR")


# ─────────────────────────────────────────────
# Initialize the graph + query engine (once)
# ─────────────────────────────────────────────
def create_engine() -> QueryEngine:
    """Load the graph and create the query engine."""
    print(f"\n{'='*60}")
    print(f"  Code Understanding Agent - MCP Server")
    print(f"{'='*60}")
    graph_path = pathlib.Path(LEGACY_GRAPHIFY_OUT) if LEGACY_GRAPHIFY_OUT else SHARED_GRAPH_PATH
    print(f"  Loading {'legacy Graphify graph' if LEGACY_GRAPHIFY_OUT else 'shared graph'} from: {graph_path}")
    print(f"{'='*60}\n")

    if not graph_path.exists():
        raise FileNotFoundError(
            f"Shared graph not found at {graph_path}. Run main.py <repository> first."
        )
    loader = GraphLoader(str(graph_path)).load()
    engine = QueryEngine(loader)

    # Print summary on startup
    summary = engine.get_project_summary()
    print(f"\n  Project: {summary['project_root']}")
    print(f"  Nodes:   {summary['total_nodes']}")
    print(f"  Edges:   {summary['total_edges']}")
    print(f"  Classes: {summary['total_classes']}")
    print(f"  Functions: {summary['total_functions']}")
    print(f"  Files:   {summary['total_source_files']}")
    print(f"  Communities: {summary['total_communities']}")
    print(f"  God Nodes: {[g['label'] for g in summary['god_nodes']]}")
    print()

    return engine


# ─────────────────────────────────────────────
# JSON-RPC Handler
# ─────────────────────────────────────────────
class RPCHandler(BaseHTTPRequestHandler):
    """
    HTTP request handler that processes JSON-RPC 2.0 requests.
    Routes method names to QueryEngine methods.
    """

    engine: QueryEngine = None  # Set after initialization

    def do_POST(self):
        """Handle POST requests to /rpc endpoint."""
        if self.path not in ("/rpc", "/"):
            self._send_error(404, "Not found. Use POST /rpc")
            return

        try:
            # Read request body
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            request = json.loads(body)

            method = request.get("method", "")
            params = request.get("params", {})
            req_id = request.get("id", None)

            print(f"  [RPC] {method}({json.dumps(params)[:80]}...)")

            # Route to query engine
            result = self._dispatch(method, params)

            # Send JSON-RPC response
            response = {
                "jsonrpc": "2.0",
                "result": result,
                "id": req_id,
            }
            self._send_json(200, response)

        except json.JSONDecodeError:
            self._send_rpc_error(-32700, "Parse error: invalid JSON", request.get("id"))
        except Exception as e:
            self._send_rpc_error(-32603, f"Internal error: {str(e)}", request.get("id") if 'request' in dir() else None)

    def do_GET(self):
        """Handle GET requests for the service info and graph visualizer."""
        route = self.path.split("?", 1)[0].rstrip("/")
        if route == "/visualize":
            try:
                graph_data = RPCHandler.engine.loader.raw_graph_data
                if RPCHandler.engine.loader.is_shared_graph:
                    page = render_shared_graph_visualization(graph_data)
                else:
                    page = render_visualization(graph_data)
                body = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._send_error(500, f"Could not render graph: {e}")
            return

        if route not in ("", "/"):
            self._send_error(404, "Not found. Open /visualize or / for service info.")
            return

        info = {
            "service": "Code Understanding Agent",
            "version": "1.0.0",
            "status": "running",
            "shared_graph": str(SHARED_GRAPH_PATH),
            "legacy_graphify_out": LEGACY_GRAPHIFY_OUT,
            "available_methods": [
                {
                    "name": "search_symbol",
                    "params": {"query": "string", "limit": "int (optional, default 20)"},
                    "description": "Search for classes, functions, or symbols by name",
                },
                {
                    "name": "get_node_info",
                    "params": {"node_id": "string"},
                    "description": "Get full details for a specific graph node",
                },
                {
                    "name": "get_dependencies",
                    "params": {"node_id": "string", "direction": "string (incoming|outgoing|both)"},
                    "description": "Get incoming/outgoing dependencies for a node",
                },
                {
                    "name": "get_community_nodes",
                    "params": {"community_id": "int"},
                    "description": "List all nodes in a community cluster",
                },
                {
                    "name": "get_god_nodes",
                    "params": {},
                    "description": "Get the most connected hub nodes in the codebase",
                },
                {
                    "name": "get_file_symbols",
                    "params": {"file_path": "string (e.g., src/models/user.py)"},
                    "description": "List all symbols defined in a file",
                },
                {
                    "name": "read_source_code",
                    "params": {"file_path": "string", "start_line": "int", "end_line": "int"},
                    "description": "Read actual source code lines from the project",
                },
                {
                    "name": "get_call_chain",
                    "params": {"node_id": "string", "max_depth": "int (optional, default 3)"},
                    "description": "Trace call chain from a node (BFS traversal)",
                },
                {
                    "name": "get_project_summary",
                    "params": {},
                    "description": "High-level project statistics and overview",
                },
                {
                    "name": "get_callers",
                    "params": {"node_id": "string"},
                    "description": "Find direct callers from the shared graph",
                },
                {
                    "name": "get_callees",
                    "params": {"node_id": "string"},
                    "description": "Find direct callees from the shared graph",
                },
                {
                    "name": "get_entry_points",
                    "params": {},
                    "description": "List entry points explicitly reported by a tool",
                },
                {
                    "name": "get_change_impact",
                    "params": {"node_id": "string", "max_depth": "int (optional, default 3)"},
                    "description": "Trace recorded reverse dependencies for change impact",
                },
                {
                    "name": "get_provenance",
                    "params": {"record_id": "string"},
                    "description": "Inspect the sources and facts for a node or edge",
                },
            ],
            "usage_example": {
                "url": f"POST http://localhost:{DEFAULT_PORT}/rpc",
                "body": {
                    "jsonrpc": "2.0",
                    "method": "search_symbol",
                    "params": {"query": "User"},
                    "id": 1,
                },
            },
        }
        self._send_json(200, info)

    def _dispatch(self, method: str, params: dict) -> Any:
        """Route a JSON-RPC method to the correct QueryEngine method."""
        engine = RPCHandler.engine

        method_map = {
            "search_symbol": lambda p: engine.search_symbol(
                p.get("query", ""), p.get("limit", 20)
            ),
            "get_node_info": lambda p: engine.get_node_info(
                p.get("node_id", "")
            ),
            "get_dependencies": lambda p: engine.get_dependencies(
                p.get("node_id", ""), p.get("direction", "both")
            ),
            "get_community_nodes": lambda p: engine.get_community_nodes(
                p.get("community_id", 0)
            ),
            "get_god_nodes": lambda p: engine.get_god_nodes(),
            "get_file_symbols": lambda p: engine.get_file_symbols(
                p.get("file_path", "")
            ),
            "read_source_code": lambda p: engine.read_source_code(
                p.get("file_path", ""),
                p.get("start_line", 1),
                p.get("end_line", 50),
            ),
            "get_call_chain": lambda p: engine.get_call_chain(
                p.get("node_id", ""), p.get("max_depth", 3)
            ),
            "get_project_summary": lambda p: engine.get_project_summary(),
            "get_callers": lambda p: engine.get_callers(p.get("node_id", "")),
            "get_callees": lambda p: engine.get_callees(p.get("node_id", "")),
            "get_entry_points": lambda p: engine.get_entry_points(),
            "get_change_impact": lambda p: engine.get_change_impact(
                p.get("node_id", ""), p.get("max_depth", 3)
            ),
            "get_provenance": lambda p: engine.get_provenance(p.get("record_id", "")),
        }

        if method not in method_map:
            raise ValueError(
                f"Unknown method '{method}'. "
                f"Available: {list(method_map.keys())}"
            )

        return method_map[method](params)

    def _send_json(self, status: int, data: dict):
        """Send a JSON HTTP response."""
        body = json.dumps(data, indent=2, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: int, message: str):
        """Send a plain error response."""
        self._send_json(status, {"error": message})

    def _send_rpc_error(self, code: int, message: str, req_id=None):
        """Send a JSON-RPC error response."""
        response = {
            "jsonrpc": "2.0",
            "error": {"code": code, "message": message},
            "id": req_id,
        }
        self._send_json(200, response)

    def log_message(self, format, *args):
        """Override to suppress default HTTP logging (we do our own)."""
        pass


# ─────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────
def main():
    """Start the HTTP JSON-RPC server."""
    port = int(os.environ.get("PORT", DEFAULT_PORT))

    # Initialize the engine
    RPCHandler.engine = create_engine()

    # Start the HTTP server
    server = HTTPServer(("0.0.0.0", port), RPCHandler)
    print(f"  🚀 Server running at http://localhost:{port}")
    print(f"  📡 RPC endpoint:    http://localhost:{port}/rpc")
    print(f"  📋 Info endpoint:   http://localhost:{port}/")
    print(f"  Visualization:     http://localhost:{port}/visualize")
    print(f"\n  Press Ctrl+C to stop.\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Server stopped.")
        server.server_close()


if __name__ == "__main__":
    main()

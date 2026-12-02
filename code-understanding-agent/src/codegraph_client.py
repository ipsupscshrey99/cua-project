"""Run CodeGraphContext through its MCP stdio interface."""

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.shared.exceptions import McpError
except ImportError:  # pragma: no cover
    ClientSession = None
    StdioServerParameters = None
    stdio_client = None
    McpError = Exception

from .graphify_client import run_graphify_analysis
from .analysis_runtime import AnalysisCancelled, raise_if_cancelled
from .entry_points import detect_python_entry_points
from .shared_graph import (
    merge_normalized_graphs,
    normalize_codegraphcontext,
    normalize_graphify,
    normalize_lsp,
    save_merge_report,
    save_shared_graph,
    write_json_atomic,
)
from .lsp_analyzer import run_lsp_analysis
from .language_detector import detect_repository_languages, DetectionReport
from .language_support import LEGACY_LANGUAGE_EXTENSIONS
from .capability_registry import CapabilityRegistry
from .routing_engine import RoutingPlan, RoutingPolicy, create_routing_plan
from .visualizer import (
    build_visualization_data,
    render_diagram_visualization,
    render_shared_graph_visualization,
)


PAGE_SIZE = 40
JOB_POLL_INTERVAL_SECONDS = 1
DEFAULT_JOB_TIMEOUT_SECONDS = 7200
NODE_PROPERTY_NAMES = (
    "uid", "name", "path", "relative_path", "line_number", "occurrence_index",
    "end_line", "docstring", "lang", "cyclomatic_complexity", "context",
    "context_type", "class_context", "class_context_line", "module_context",
    "is_dependency", "decorators", "args", "arg_types", "http_method",
    "http_path", "visibility", "modifiers", "is_composable", "node_type",
    "function_line_number", "value", "full_import_name", "package_name",
    "language", "indexed_at", "commit_hash", "fqn", "datasource_name",
    "table_type", "comment", "kind", "host", "env", "type", "nullable",
    "is_primary_key", "pattern", "key_type", "example_key", "count",
    "build_file", "repo_path", "group_id", "artifact_id", "version", "packaging",
)
RELATIONSHIP_PROPERTY_NAMES = (
    "confidence_label", "confidence", "resolution_tier", "resolution_method",
    "called_name", "full_call_name", "args_key", "args", "line_number",
    "alias", "full_import_name", "imported_name", "lang", "provider",
    "field_name", "inject_line", "datastore",
)


def _format_error(error: BaseException) -> str:
    """Format exceptions, unpacking ExceptionGroups to show the underlying error message."""
    if hasattr(error, "exceptions"):
        messages = [_format_error(sub) for sub in getattr(error, "exceptions", [])]
        return " | ".join(m for m in messages if m) or str(error)
    return str(error) or repr(error)


def _decode_tool_result(result: Any) -> Dict[str, Any]:
    if result.isError:
        error_text = "\n".join(
            item.text for item in result.content if hasattr(item, "text")
        )
        raise RuntimeError(
            f"CodeGraphContext MCP tool returned an error: {error_text or 'no details'}"
        )

    text = "\n".join(item.text for item in result.content if hasattr(item, "text"))
    if not text:
        raise RuntimeError("CodeGraphContext MCP tool returned no JSON content")

    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise RuntimeError("CodeGraphContext MCP tool returned an unexpected response")
    if payload.get("error"):
        details = payload.get("details")
        query = payload.get("query")
        message = str(payload["error"])
        if details:
            message += f": {details}"
        if query:
            message += f" (query: {query})"
        raise RuntimeError(message)
    return payload


async def _call_tool(session: ClientSession, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    try:
        result = await session.call_tool(name, arguments=arguments)
    except McpError as error:
        raise RuntimeError(f"CodeGraphContext tool '{name}' failed: {error}") from error
    return _decode_tool_result(result)


async def _wait_for_index(
    session: ClientSession,
    job_id: str,
    timeout: int,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    poll_interval = 0.15
    while time.monotonic() < deadline:
        raise_if_cancelled(cancel_event)
        remaining = deadline - time.monotonic()
        try:
            response = await asyncio.wait_for(
                _call_tool(session, "check_job_status", {"job_id": job_id}),
                timeout=min(remaining, 1.0),
            )
        except asyncio.TimeoutError as error:
            raise_if_cancelled(cancel_event)
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"CodeGraphContext indexing exceeded {timeout} seconds while waiting for job status"
                ) from error
            await asyncio.sleep(poll_interval)
            continue
        job = response.get("job", response)
        status = job.get("status")
        if status == "completed":
            raise_if_cancelled(cancel_event)
            return job
        if status in {"failed", "cancelled", "not_found"}:
            errors = job.get("errors", [])
            raise RuntimeError(f"CodeGraphContext indexing {status}: {errors or job}")
        await asyncio.sleep(poll_interval)
        poll_interval = min(JOB_POLL_INTERVAL_SECONDS, poll_interval * 1.8)

    raise TimeoutError(f"CodeGraphContext indexing exceeded {timeout} seconds")


async def _query_edges(session: ClientSession, max_edges: int) -> List[Dict[str, Any]]:
    edges: List[Dict[str, Any]] = []
    offset = 0

    while len(edges) < max_edges:
        page_limit = min(PAGE_SIZE, max_edges - len(edges))
        query = (
            "MATCH (source)-[relationship]->(target) "
            "RETURN labels(source) AS source_labels, "
            + ", ".join(f"source.{name} AS source_{name}" for name in NODE_PROPERTY_NAMES)
            + ", type(relationship) AS relation, "
            + ", ".join(
                f"relationship.{name} AS relationship_{name}"
                for name in RELATIONSHIP_PROPERTY_NAMES
            )
            + ", labels(target) AS target_labels, "
            + ", ".join(f"target.{name} AS target_{name}" for name in NODE_PROPERTY_NAMES)
            + " "
            "ORDER BY source.path, source.name, relation, target.path, target.name "
            f"SKIP {offset} LIMIT {page_limit}"
        )
        response = await _call_tool(
            session,
            "execute_cypher_query",
            {"cypher_query": query, "params": {}},
        )
        page = response.get("results", [])
        if not isinstance(page, list):
            raise RuntimeError("CodeGraphContext query returned an invalid edge list")
        for edge in page:
            if not isinstance(edge, dict):
                continue
            for side in ("source", "target"):
                edge[f"{side}_properties"] = {
                    name: edge[f"{side}_{name}"]
                    for name in NODE_PROPERTY_NAMES
                    if edge.get(f"{side}_{name}") is not None
                }
            edge["relationship_properties"] = {
                name: edge[f"relationship_{name}"]
                for name in RELATIONSHIP_PROPERTY_NAMES
                if edge.get(f"relationship_{name}") is not None
            }
            edge["source_name"] = edge["source_properties"].get("name")
            edge["source_path"] = edge["source_properties"].get("path")
            edge["target_name"] = edge["target_properties"].get("name")
            edge["target_path"] = edge["target_properties"].get("path")
            edges.append(edge)
        if len(page) < page_limit:
            break
        offset += len(page)

    return edges


async def _query_nodes(session: ClientSession, max_nodes: int = 100_000) -> Tuple[List[Dict[str, Any]], bool]:
    """Read CGC nodes and native properties, including isolated nodes.

    Returns (nodes, truncated) where truncated is True when the cap was hit.
    """
    nodes: List[Dict[str, Any]] = []
    offset = 0
    truncated = False
    while len(nodes) < max_nodes:
        page_limit = min(PAGE_SIZE, max_nodes - len(nodes))
        response = await _call_tool(
            session,
            "execute_cypher_query",
            {
                "cypher_query": (
                    "MATCH (node) "
                    "RETURN labels(node) AS labels, "
                    + ", ".join(f"node.{name} AS {name}" for name in NODE_PROPERTY_NAMES)
                    + " "
                    "ORDER BY node.path, node.name "
                    f"SKIP {offset} LIMIT {page_limit}"
                ),
                "params": {},
            },
        )
        page = response.get("results", [])
        if not isinstance(page, list):
            raise RuntimeError("CodeGraphContext query returned an invalid node list")
        for row in page:
            if not isinstance(row, dict):
                continue
            properties = {
                name: row[name]
                for name in NODE_PROPERTY_NAMES
                if row.get(name) is not None
            }
            native_id = properties.get("uid") or properties.get("path")
            nodes.append(
                {"id": native_id, "labels": row.get("labels", []), "properties": properties}
            )
        if len(page) < page_limit:
            break
        offset += len(page)
        if len(nodes) >= max_nodes:
            truncated = True
            break
    if len(nodes) >= max_nodes:
        truncated = True
    return nodes, truncated


async def _count_edges(session: ClientSession, calls_only: bool = False) -> int:
    relation_filter = (
        " WHERE type(relationship) IN ['CALLS', 'HEURISTIC_CALLS']"
        if calls_only
        else ""
    )
    response = await _call_tool(
        session,
        "execute_cypher_query",
        {
            "cypher_query": (
                "MATCH ()-[relationship]->()"
                f"{relation_filter} "
                "RETURN count(relationship) AS edge_count"
            ),
            "params": {},
        },
    )
    rows = response.get("results", [])
    if not rows or not isinstance(rows[0], dict):
        return 0
    return int(rows[0].get("edge_count", 0))


def _mermaid_diagram(edges: List[Dict[str, Any]], file_level: bool = False) -> str:
    nodes: Dict[str, str] = {}
    diagram_edges = []

    for edge in edges:
        source_name = edge.get("source_name") or edge.get("source_path") or "unknown"
        target_name = edge.get("target_name") or edge.get("target_path") or "unknown"
        source_path = edge.get("source_path") or source_name
        target_path = edge.get("target_path") or target_name
        source_key = source_path if file_level else f"{source_path}::{source_name}"
        target_key = target_path if file_level else f"{target_path}::{target_name}"
        source_label = source_path if file_level else source_name
        target_label = target_path if file_level else target_name
        relation = str(edge.get("relation") or "RELATED").upper()

        nodes[source_key] = source_label
        nodes[target_key] = target_label
        diagram_edges.append((source_key, target_key, relation))

    identifiers = {key: f"n{index}" for index, key in enumerate(nodes)}
    lines = ["graph LR"]
    seen_edges = set()

    for source_key, target_key, relation in diagram_edges:
        edge_key = (source_key, target_key, relation)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        source_id = identifiers[source_key]
        target_id = identifiers[target_key]
        source_label = nodes[source_key].replace('"', "'").replace("\n", " ")
        target_label = nodes[target_key].replace('"', "'").replace("\n", " ")
        lines.append(
            f'    {source_id}["{source_label}"] -->|{relation}| '
            f'{target_id}["{target_label}"]'
        )

    return "\n".join(lines) + "\n"


async def _analyze_with_mcp(
    repository: Path,
    output_dir: Path,
    database: str,
    max_edges: int,
    source_url: Optional[str],
    source_branch: Optional[str],
    job_timeout_seconds: int = DEFAULT_JOB_TIMEOUT_SECONDS,
    max_nodes: int = 100_000,
    cancel_event: Optional[threading.Event] = None,
) -> List[Path]:
    raise_if_cancelled(cancel_event)
    with tempfile.TemporaryDirectory(prefix="code-understanding-") as temporary_db:
        db_path = Path(temporary_db) / "codegraphcontext.db"
        env = os.environ.copy()
        env["CGC_RUNTIME_DB_TYPE"] = database
        env["CGC_RUNTIME_DB_PATH"] = str(db_path)
        compat_dir = Path(__file__).resolve().parents[1] / "scripts" / "cgc_compat"
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(compat_dir), existing_pythonpath) if part
        )

        native_library = Path(__file__).resolve().parents[1] / "lib" / "lbug_shared.dll"
        if database == "ladybugdb" and native_library.exists():
            env["LBUG_C_API_LIB_PATH"] = str(native_library)

        allowed_roots = {
            entry.strip()
            for entry in env.get("CGC_ALLOWED_ROOTS", "").split(os.pathsep)
            if entry.strip()
        }
        allowed_roots.update((str(repository), str(output_dir)))
        env["CGC_ALLOWED_ROOTS"] = os.pathsep.join(sorted(allowed_roots))

        server = StdioServerParameters(
            command=os.fspath(Path(sys.executable).resolve()),
            args=[
                "-m",
                "codegraphcontext",
                "--db",
                database,
                "--path",
                str(db_path),
                "mcp",
                "start",
            ],
            env=env,
            cwd=str(repository.parent),
        )

        async with stdio_client(server) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                raise_if_cancelled(cancel_event)
                tool_names = {tool.name for tool in (await session.list_tools()).tools}
                required_tools = {
                    "add_code_to_graph",
                    "check_job_status",
                    "execute_cypher_query",
                    "generate_report",
                }
                missing_tools = required_tools - tool_names
                if missing_tools:
                    raise RuntimeError(
                        f"CodeGraphContext MCP server is missing tools: {sorted(missing_tools)}"
                    )

                index_result = await _call_tool(
                    session,
                    "add_code_to_graph",
                    {"repo_path": str(repository), "is_dependency": False},
                )
                raise_if_cancelled(cancel_event)
                job_id = index_result.get("job_id")
                if not job_id:
                    raise RuntimeError(f"Index tool did not return a job ID: {index_result}")
                job = await _wait_for_index(
                    session, str(job_id), job_timeout_seconds, cancel_event
                )

                raise_if_cancelled(cancel_event)
                edges = []
                nodes = []
                nodes_truncated = False
                total_edge_count = 0
                total_call_edge_count = 0
                query_errors: List[str] = []
                try:
                    edges, (nodes, nodes_truncated), total_edge_count, total_call_edge_count = (
                        await asyncio.gather(
                            _query_edges(session, max_edges),
                            _query_nodes(session, max_nodes),
                            _count_edges(session),
                            _count_edges(session, calls_only=True),
                        )
                    )
                except (RuntimeError, TimeoutError, OSError, ValueError) as error:
                    query_errors.append(str(error))
                raise_if_cancelled(cancel_event)
                call_edges = [
                    edge for edge in edges
                    if str(edge.get("relation", "")).casefold()
                    in {"calls", "heuristic_calls"}
                ]

                artifacts = {
                    "knowledge_graph": output_dir / "knowledge_graph.mmd",
                    "call_graph": output_dir / "call_graph.mmd",
                    "knowledge_graph_html": output_dir / "knowledge_graph.html",
                    "call_graph_html": output_dir / "call_graph.html",
                    "graph_data": output_dir / "knowledge_graph.json",
                    "native_graph": output_dir / "codegraphcontext_graph.json",
                    "report": output_dir / "CGC_REPORT.md",
                }
                knowledge_diagram = _mermaid_diagram(edges, file_level=True)
                call_diagram = _mermaid_diagram(call_edges)
                knowledge_view = build_visualization_data(edges)
                artifacts["knowledge_graph"].write_text(knowledge_diagram, encoding="utf-8")
                artifacts["call_graph"].write_text(call_diagram, encoding="utf-8")
                artifacts["knowledge_graph_html"].write_text(
                    render_diagram_visualization(
                        edges,
                        "Knowledge Graph",
                        repository.name,
                        total_edge_count,
                    ),
                    encoding="utf-8",
                )
                artifacts["call_graph_html"].write_text(
                    render_diagram_visualization(
                        call_edges,
                        "Call Graph",
                        repository.name,
                        total_call_edge_count,
                    ),
                    encoding="utf-8",
                )
                artifacts["graph_data"].write_text(
                    json.dumps(
                        {
                            "nodes": sorted(
                                {
                                    str(value)
                                    for edge in edges
                                    for value in (
                                        edge.get("source_path") or edge.get("source_name"),
                                        edge.get("target_path") or edge.get("target_name"),
                                    )
                                    if value
                                }
                            ),
                            "node_details": knowledge_view["nodes"],
                            "edges": knowledge_view["edges"],
                            "total_edge_count": total_edge_count,
                            "total_call_edge_count": total_call_edge_count,
                            "edge_limit": max_edges,
                            "truncated": total_edge_count > len(edges),
                            "call_graph_truncated": total_call_edge_count > len(call_edges),
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                artifacts["native_graph"].write_text(
                    json.dumps(
                        {
                            "nodes": nodes,
                            "edges": edges,
                            "total_node_count": len(nodes),
                            "total_edge_count": total_edge_count,
                            "edge_limit": max_edges,
                            "node_limit": max_nodes,
                            "nodes_truncated": nodes_truncated,
                            "truncated": total_edge_count > len(edges),
                            "query_errors": query_errors,
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )

                raise_if_cancelled(cancel_event)
                report = await _call_tool(
                    session,
                    "generate_report",
                    {"output_path": str(artifacts["report"])},
                )
                if report.get("success") is False or not artifacts["report"].is_file():
                    raise RuntimeError(f"CodeGraphContext did not write the report: {report}")

    manifest_path = output_dir / "analysis_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "repository": source_url or str(repository),
                "analysis_path": str(repository),
                "source_url": source_url,
                "source_branch": source_branch,
                "database": database,
                "integration": "CodeGraphContext MCP stdio",
                "index_job_id": job.get("job_id"),
                "index_status": job.get("status"),
                "edge_count": len(edges),
                "total_edge_count": total_edge_count,
                "graph_truncated": total_edge_count > len(edges),
                "call_edge_count": len(call_edges),
                "total_call_edge_count": total_call_edge_count,
                "call_graph_truncated": total_call_edge_count > len(call_edges),
                "node_count": len(nodes),
                "edge_limit": max_edges,
                "artifacts": {name: str(path) for name, path in artifacts.items()},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    index_path = output_dir / "index.html"
    index_path.write_text(
        "<!doctype html>\n"
        "<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>Code understanding artifacts</title>"
        "<style>body{font:16px 'Segoe UI',sans-serif;max-width:760px;margin:64px auto;"
        "padding:0 24px;color:#263238;background:#f5f7f4}h1{font-size:28px}"
        "nav{display:grid;gap:12px;margin-top:32px}a{color:#176b5b;padding:16px;"
        "border:1px solid #c8d1cc;text-decoration:none;background:#fff}"
        "a:hover{border-color:#176b5b}</style></head><body>"
        "<h1>Code understanding artifacts</h1><nav>"
        "<a href=\"knowledge_graph.html\">Knowledge graph</a>"
        "<a href=\"call_graph.html\">Call graph</a>"
        "<a href=\"CGC_REPORT.md\">Analysis report</a>"
        "<a href=\"knowledge_graph.json\">Graph data</a>"
        "<a href=\"codegraphcontext_graph.json\">Native graph data</a>"
        "<a href=\"analysis_manifest.json\">Run manifest</a>"
        "</nav></body></html>\n",
        encoding="utf-8",
    )

    return [*artifacts.values(), manifest_path, index_path]


def aggregate_analyzer_execution_status(
    tool_status: Dict[str, Any],
    selected_analyzers: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Aggregate CodeGraphContext, Graphify, and LSP statuses without overwriting primary results."""
    analyzers: Dict[str, Dict[str, Any]] = {}
    tracked = ("CodeGraphContext", "Graphify", "LSP")
    selected_set = set(selected_analyzers) if selected_analyzers is not None else None

    for name in tracked:
        entry = tool_status.get(name)
        if not isinstance(entry, dict):
            continue
        is_skipped = bool(entry.get("skipped"))
        is_unavailable = bool(entry.get("unavailable"))
        success = entry.get("success")
        state = entry.get("state")
        if is_skipped:
            normalized_state = "skipped"
        elif is_unavailable:
            normalized_state = "unavailable"
        elif success is True and state == "partial":
            normalized_state = "partial_success"
        elif success is True:
            normalized_state = "success"
        else:
            normalized_state = "failed"
        analyzers[name] = {
            "status": normalized_state,
            "success": bool(success) if success is not None else False,
            "skipped": is_skipped,
            "unavailable": is_unavailable,
            "reason": entry.get("reason") or entry.get("error"),
        }

    primary_names = ("CodeGraphContext", "Graphify")
    optional_names = ("LSP",)

    def _is_active(name: str) -> bool:
        if name not in analyzers:
            return False
        if selected_set is not None and name not in selected_set:
            return False
        return not analyzers[name]["skipped"] and not analyzers[name]["unavailable"]

    primary_active = [name for name in primary_names if _is_active(name)]
    optional_active = [name for name in optional_names if _is_active(name)]

    primary_succeeded = any(analyzers[name]["success"] for name in primary_active)
    primary_failed = any(not analyzers[name]["success"] for name in primary_active)
    optional_succeeded = any(analyzers[name]["success"] for name in optional_active)
    optional_failed = any(
        not analyzers[name]["success"] or analyzers[name]["status"] == "partial_success"
        for name in optional_active
    )

    selected_entries = [
        analyzers[name]
        for name in (selected_analyzers or tracked)
        if name in analyzers
    ]
    all_skipped = bool(selected_entries) and all(item["skipped"] for item in selected_entries)

    if primary_succeeded and not primary_failed:
        overall = "partial_success" if optional_failed else "success"
    elif primary_succeeded and primary_failed:
        overall = "partial_success"
    elif all_skipped:
        overall = "skipped"
    elif optional_succeeded:
        overall = "partial_success" if (primary_failed or optional_failed) else "success"
    else:
        overall = "failed"

    return {
        "status": overall,
        "analyzers": analyzers,
    }


def analyze_repository(
    repository: Path,
    output_dir: Path,
    database: str = "ladybugdb",
    max_edges: int = 2000,
    source_url: Optional[str] = None,
    source_branch: Optional[str] = None,
    lsp_enabled: bool = True,
    lsp_servers: Optional[Mapping[str, str]] = None,
    lsp_timeout: float = 30.0,
    lsp_workspace_root: Optional[Path] = None,
    lsp_selected_files: Optional[List[Path]] = None,
    routing_policy: str = "selective",
    required_capabilities: Optional[List[str]] = None,
    dry_run: bool = False,
    routing_plan: Optional[RoutingPlan] = None,
    execution_callbacks: Optional[Dict[str, Any]] = None,
    cgc_timeout: int = DEFAULT_JOB_TIMEOUT_SECONDS,
    legacy_integration_enabled: bool = True,
    cancel_event: Optional[threading.Event] = None,
) -> List[Path]:
    repository = repository.expanduser().resolve()
    if not repository.is_dir():
        raise ValueError(f"Repository folder does not exist: {repository}")
    if max_edges < 1:
        raise ValueError("Maximum graph edges must be greater than zero")
    if cgc_timeout < 1:
        raise ValueError("CodeGraphContext timeout must be greater than zero")

    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if routing_plan is not None:
        plan = routing_plan
        detection_report = getattr(plan, "detected_languages", {})
    else:
        detection_report = detect_repository_languages(repository)
        plan = create_routing_plan(
            repository_root=repository,
            detection_report=detection_report,
            policy=routing_policy,
            required_capabilities=required_capabilities,
            lsp_enabled=lsp_enabled,
            lsp_servers=lsp_servers,
            database=database,
        )

    manifest_path = output_dir / "analysis_manifest.json"
    if dry_run:
        manifest = {
            "dry_run": True,
            "repository": str(repository),
            "source_url": source_url,
            "source_branch": source_branch,
            "cgc_timeout_seconds": cgc_timeout,
            "routing_policy": plan.policy,
            "routing_plan": plan.to_dict(),
            "detected_languages": detection_report.to_dict() if hasattr(detection_report, "to_dict") else detection_report,
            "selected_analyzers": plan.selected_analyzers,
            "skipped_analyzers": plan.skipped_analyzers,
            "unavailable_analyzers": plan.unavailable_analyzers,
            "unsupported_capabilities": plan.unsupported_capabilities,
            "limitations": plan.limitations,
            "expected_outputs": plan.expected_outputs,
        }
        write_json_atomic(manifest_path, manifest)
        return [manifest_path]

    stages: Dict[str, float] = {}
    tool_status: Dict[str, Dict[str, Any]] = {}
    normalized: Dict[str, Dict[str, Any]] = {}
    raw_counts: Dict[str, Dict[str, int]] = {}
    generated: List[Path] = []
    lsp_report: Dict[str, Any] = {
        "enabled": "LSP" in plan.selected_analyzers,
        "detected_languages": {},
        "unsupported_languages": [],
        "source_status": {},
    }

    # Record skipped and unavailable analyzers
    for name, reason in plan.skipped_analyzers.items():
        tool_status[name] = {
            "success": True,
            "skipped": True,
            "state": "skipped",
            "reason": reason,
        }
    for name, reason in plan.unavailable_analyzers.items():
        tool_status[name] = {
            "success": False,
            "unavailable": True,
            "state": "unavailable",
            "reason": reason,
        }

    # Execute CodeGraphContext ONLY if selected
    if "CodeGraphContext" in plan.selected_analyzers:
        raise_if_cancelled(cancel_event)
        if execution_callbacks and "on_start" in execution_callbacks:
            execution_callbacks["on_start"]("CodeGraphContext")
        started = time.monotonic()
        try:
            generated.extend(asyncio.run(
                _analyze_with_mcp(
                    repository, output_dir, database, max_edges, source_url, source_branch,
                    job_timeout_seconds=cgc_timeout,
                    cancel_event=cancel_event,
                )
            ))
            cgc_path = output_dir / "codegraphcontext_graph.json"
            cgc_data = json.loads(cgc_path.read_text(encoding="utf-8"))
            raw_counts["CodeGraphContext"] = {
                "nodes": int(cgc_data.get("total_node_count", len(cgc_data.get("nodes", [])))),
                "edges": int(cgc_data.get("total_edge_count", len(cgc_data.get("edges", [])))),
            }
            stages["codegraphcontext"] = time.monotonic() - started
            tool_status["CodeGraphContext"] = {
                "success": True,
                "state": "success",
                "raw_node_count": raw_counts["CodeGraphContext"]["nodes"],
                "raw_edge_count": raw_counts["CodeGraphContext"]["edges"],
                "exported_edge_count": len(cgc_data.get("edges", [])),
                "truncated": bool(cgc_data.get("truncated", False)),
            }
        except AnalysisCancelled:
            raise
        except Exception as error:
            stages["codegraphcontext"] = time.monotonic() - started
            tool_status["CodeGraphContext"] = {"success": False, "state": "failed", "error": _format_error(error)}
        else:
            started = time.monotonic()
            try:
                normalized["CodeGraphContext"] = normalize_codegraphcontext(cgc_data, repository)
                tool_status["CodeGraphContext"]["normalization_success"] = True
            except Exception as error:
                tool_status["CodeGraphContext"]["normalization_success"] = False
                tool_status["CodeGraphContext"]["normalization_error"] = str(error)
            stages["cgc_normalization"] = time.monotonic() - started
        if execution_callbacks and "on_finish" in execution_callbacks:
            execution_callbacks["on_finish"]("CodeGraphContext", tool_status["CodeGraphContext"].get("success"))

    # Execute Graphify ONLY if selected
    if "Graphify" in plan.selected_analyzers:
        raise_if_cancelled(cancel_event)
        if execution_callbacks and "on_start" in execution_callbacks:
            execution_callbacks["on_start"]("Graphify")
        started = time.monotonic()
        graphify_result = None
        try:
            graphify_result = run_graphify_analysis(
                repository, output_dir, force=True, cancel_event=cancel_event
            )
            raw_graph = graphify_result["graph"]
            raw_counts["Graphify"] = {
                "nodes": len(raw_graph["nodes"]),
                "edges": len(raw_graph["links"]),
            }
            stages["graphify"] = time.monotonic() - started
            tool_status["Graphify"] = {
                "success": True,
                "state": "success",
                "raw_node_count": raw_counts["Graphify"]["nodes"],
                "raw_edge_count": raw_counts["Graphify"]["edges"],
                "graph_path": str(graphify_result["graph_path"]),
                "analysis_path": str(graphify_result["analysis_path"]) if graphify_result.get("analysis_path") else None,
            }
        except AnalysisCancelled:
            raise
        except Exception as error:
            stages["graphify"] = time.monotonic() - started
            tool_status["Graphify"] = {"success": False, "state": "failed", "error": _format_error(error)}
        if graphify_result is not None:
            started = time.monotonic()
            try:
                normalized["Graphify"] = normalize_graphify(
                    graphify_result["graph"], repository, graphify_result.get("analysis")
                )
                tool_status["Graphify"]["normalization_success"] = True
            except Exception as error:
                tool_status["Graphify"]["normalization_success"] = False
                tool_status["Graphify"]["normalization_error"] = str(error)
            stages["graphify_normalization"] = time.monotonic() - started
        if execution_callbacks and "on_finish" in execution_callbacks:
            execution_callbacks["on_finish"]("Graphify", tool_status["Graphify"].get("success"))

    # Execute LSP ONLY if selected
    if "LSP" in plan.selected_analyzers:
        raise_if_cancelled(cancel_event)
        if execution_callbacks and "on_start" in execution_callbacks:
            execution_callbacks["on_start"]("LSP")
        started = time.monotonic()
        try:
            lsp_result = run_lsp_analysis(
                (lsp_workspace_root or repository).expanduser().resolve(),
                lsp_servers,
                lsp_timeout,
                selected_files=lsp_selected_files,
                cancel_event=cancel_event,
            )
            lsp_report["detected_languages"] = lsp_result.get("detected_languages", {})
            lsp_report["unsupported_languages"] = lsp_result.get("unsupported_languages", [])
            for source, status in lsp_result.get("tool_status", {}).items():
                tool_status[source] = dict(status)
            for source, lsp_data in lsp_result.get("analyses", {}).items():
                raw_counts[source] = {
                    "nodes": len(lsp_data.get("nodes", [])),
                    "edges": len(lsp_data.get("edges", [])),
                }
                status = tool_status.setdefault(source, {"success": True})
                try:
                    normalized[source] = normalize_lsp(lsp_data, repository, source)
                    status["normalization_success"] = True
                except AnalysisCancelled:
                    raise
                except Exception as error:
                    status["normalization_success"] = False
                    status["normalization_error"] = str(error)
            lsp_source_status = {
                source: status for source, status in tool_status.items()
                if source.startswith("LSP:")
            }
            if lsp_result.get("status") == "skipped":
                lsp_report["status"] = "skipped"
                lsp_report["reason"] = lsp_result.get(
                    "reason", "No configured LSP servers for selected file languages"
                )
                lsp_report["selected_file_count"] = lsp_result.get("selected_file_count", 0)
                lsp_report["detected_selected_languages"] = lsp_result.get(
                    "detected_selected_languages", {}
                )
                tool_status["LSP"] = {
                    "success": True,
                    "skipped": True,
                    "state": "skipped",
                    "reason": lsp_report["reason"],
                    "selected_file_count": lsp_report["selected_file_count"],
                    "detected_selected_languages": lsp_report["detected_selected_languages"],
                    "unsupported_language_count": len(lsp_report["unsupported_languages"]),
                }
            else:
                lsp_succeeded = any(
                    status.get("success") is True
                    and status.get("normalization_success") is not False
                    for status in lsp_source_status.values()
                )
                lsp_partial = bool(lsp_report["unsupported_languages"]) or any(
                    status.get("success") is not True
                    or status.get("partial")
                    or status.get("normalization_success") is False
                    for status in lsp_source_status.values()
                )
                tool_status["LSP"] = {
                    "success": lsp_succeeded,
                    "state": (
                        "failed" if not lsp_succeeded
                        else "partial" if lsp_partial
                        else "success"
                    ),
                    "unsupported_language_count": len(lsp_report["unsupported_languages"]),
                }
        except Exception as error:
            tool_status["LSP:integration"] = {"success": False, "error": str(error)}
            tool_status["LSP"] = {"success": False, "state": "failed", "error": str(error)}
        stages["lsp"] = time.monotonic() - started
        lsp_report["source_status"] = {
            source: status for source, status in tool_status.items() if source.startswith("LSP:")
        }
        lsp_report["stage_duration_seconds"] = stages["lsp"]
        if execution_callbacks and "on_finish" in execution_callbacks:
            execution_callbacks["on_finish"]("LSP", tool_status["LSP"].get("success"))

    raise_if_cancelled(cancel_event)
    analyzer_execution_summary = aggregate_analyzer_execution_status(
        tool_status, plan.selected_analyzers
    )
    if execution_callbacks and "on_complete" in execution_callbacks:
        execution_callbacks["on_complete"](analyzer_execution_summary)

    started = time.monotonic()
    inferred_entry_points = detect_python_entry_points(repository)
    stages["entry_point_detection"] = time.monotonic() - started

    started = time.monotonic()
    shared_graph, merge_report = merge_normalized_graphs(
        normalized, repository, tool_status, stages, raw_counts, inferred_entry_points
    )
    detected_language_names = set(getattr(detection_report, "languages", {}))
    if not detected_language_names and isinstance(detection_report, dict):
        detected_language_names = set(detection_report.get("languages", {}))
    legacy_result = None
    legacy_languages = detected_language_names.intersection(LEGACY_LANGUAGE_EXTENSIONS)
    if legacy_integration_enabled and legacy_languages:
        started = time.monotonic()
        try:
            from .selective_analysis import integrate_legacy_repository_analysis

            legacy_result = integrate_legacy_repository_analysis(shared_graph, repository)
            if legacy_result is not None:
                legacy_summary = legacy_result["summary"]
                legacy_file_statuses = legacy_summary["files"]
                legacy_has_results = any(
                    item["status"] in {"success", "partial", "empty"}
                    for item in legacy_file_statuses.values()
                )
                tool_status["LegacyDependencyResolver"] = {
                    "success": legacy_has_results,
                    "state": (
                        legacy_summary["status"] if legacy_has_results else "failed"
                    ),
                    "partial": legacy_summary["status"] == "partial",
                    "file_count": legacy_summary["legacy_file_count"],
                    "relationship_count": legacy_summary["relationship_count"],
                    "source_fact_count": legacy_summary["source_fact_count"],
                    "error": (
                        None if legacy_has_results
                        else "No legacy file could be analyzed."
                    ),
                }
                shared_graph["metadata"]["legacy_analysis"] = legacy_summary
                merge_report["legacy_analysis"] = legacy_summary
                if legacy_summary["status"] == "partial":
                    merge_report["warnings"].append(
                        "Legacy dependency analysis is partial; inspect per-file statuses."
                    )
        except Exception as error:
            error_message = _format_error(error)
            tool_status["LegacyDependencyResolver"] = {
                "success": False,
                "state": "failed",
                "error": error_message,
            }
            merge_report["warnings"].append(
                f"Legacy dependency analysis failed: {error_message}"
            )
        stages["legacy_integration"] = time.monotonic() - started

    shared_graph["metadata"]["lsp"] = lsp_report
    shared_graph["metadata"]["routing"] = plan.to_dict()
    shared_graph["metadata"]["routing_policy"] = plan.policy
    shared_graph["metadata"]["limitations"] = plan.limitations
    shared_graph["metadata"]["unsupported_capabilities"] = plan.unsupported_capabilities
    shared_graph["metadata"]["analyzer_execution"] = analyzer_execution_summary
    shared_graph["metadata"]["tool_status"] = tool_status

    merge_report["lsp"] = lsp_report
    merge_report["routing"] = plan.to_dict()
    merge_report["routing_policy"] = plan.policy
    merge_report["cgc_timeout_seconds"] = cgc_timeout
    merge_report["limitations"] = plan.limitations
    merge_report["unsupported_capabilities"] = plan.unsupported_capabilities
    merge_report["analyzer_execution"] = analyzer_execution_summary
    merge_report["tool_status"] = tool_status

    for unsupported in lsp_report["unsupported_languages"]:
        merge_report["warnings"].append(
            f"LSP has no registered server for {unsupported['language']}"
        )
    for source, status in lsp_report["source_status"].items():
        if status.get("success") is not True:
            merge_report["warnings"].append(
                f"{source} analysis failed: {status.get('error', 'unknown error')}"
            )
        elif status.get("normalization_success") is False:
            merge_report["warnings"].append(
                f"{source} output could not be normalized: {status.get('normalization_error', 'unknown error')}"
            )
        elif status.get("partial"):
            unsupported = ", ".join(status.get("unsupported_capabilities", [])) or "request errors"
            merge_report["warnings"].append(
                f"{source} analysis is partial; unsupported or failed capabilities: {unsupported}"
            )
    for lim in plan.limitations:
        merge_report["warnings"].append(f"Routing limitation: {lim}")

    legacy_artifacts: Dict[str, Path] = {}
    if legacy_result is not None:
        legacy_summary = legacy_result["summary"]
        relationships = legacy_result["legacy_relationships"]
        graph_edges = list(legacy_result["merged_edges"].values())
        dependency_data = legacy_result["dependency_data"]
        control_flow_edges = [
            edge for edge in graph_edges
            if str(edge.get("type", "")).casefold()
            in {"performs", "go_to", "conditional_flow"}
        ]
        data_lineage_edges = [
            edge for edge in graph_edges
            if str(edge.get("type", "")).casefold() in {"reads", "writes", "updates"}
        ]
        relevant_extensions = frozenset().union(*LEGACY_LANGUAGE_EXTENSIONS.values())
        external_references = [
            item for item in dependency_data["outgoing"]
            if Path(item["source_file"]).suffix.casefold() in relevant_extensions
        ]
        unresolved_references = [
            item for item in relationships
            if item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
        ]
        artifact_payloads = {
            "legacy_analysis": {
                "summary": legacy_summary,
                "files": legacy_summary["files"],
                "relationships": relationships,
                "graph_edges": graph_edges,
            },
            "source_facts": {"source_facts": legacy_result["source_facts"]},
            "external_references": {"references": external_references},
            "unresolved_references": {"references": unresolved_references},
            "control_flow_graph": {
                "edges": control_flow_edges,
                "empty_reason": (
                    None if control_flow_edges else
                    "No supported PERFORM, GO TO, or conditional-flow relationships were found."
                ),
            },
            "data_lineage_graph": {
                "edges": data_lineage_edges,
                "empty_reason": (
                    None if data_lineage_edges else
                    "No direction-specific READS, WRITES, or UPDATES relationships were resolved."
                ),
            },
        }
        for artifact_name, payload in artifact_payloads.items():
            artifact_path = output_dir / f"{artifact_name}.json"
            try:
                write_json_atomic(artifact_path, payload)
            except (OSError, TypeError, ValueError) as error:
                tool_status["LegacyArtifacts"] = {
                    "success": False,
                    "state": "failed",
                    "error": str(error),
                }
                merge_report["warnings"].append(
                    f"Could not write {artifact_name}.json: {error}"
                )
                break
            else:
                legacy_artifacts[artifact_name] = artifact_path
        if len(legacy_artifacts) == len(artifact_payloads):
            tool_status["LegacyArtifacts"] = {
                "success": True,
                "state": "success",
                "file_count": len(legacy_artifacts),
            }

    stages["merge"] = time.monotonic() - started
    shared_path = output_dir / "shared_graph.json"
    report_path = output_dir / "merge_report.json"
    started = time.monotonic()
    try:
        save_shared_graph(shared_path, shared_graph)
        merge_report["shared_graph_saved"] = True
        merge_report["shared_graph_path"] = str(shared_path)
    except OSError as error:
        merge_report["warnings"].append(f"Could not save shared graph: {error}")
        merge_report["shared_graph_saved"] = False
    stages["persistence"] = time.monotonic() - started
    merge_report["stage_durations_seconds"] = dict(stages)
    shared_graph["metadata"]["stage_durations_seconds"] = dict(stages)
    if merge_report["shared_graph_saved"]:
        try:
            save_shared_graph(shared_path, shared_graph)
        except OSError as error:
            merge_report["shared_graph_saved"] = False
            merge_report["warnings"].append(f"Could not update shared graph metadata: {error}")
    try:
        save_merge_report(report_path, merge_report)
    except OSError as error:
        tool_status["integration"] = {"success": False, "error": f"Could not save merge report: {error}"}

    manifest_path = output_dir / "analysis_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        manifest = {}
    manifest.update({
        "repository": str(repository),
        "integration": "Intelligent Selective Routing Shared Graph",
        "routing_policy": plan.policy,
        "cgc_timeout_seconds": cgc_timeout,
        "routing_plan": plan.to_dict(),
        "detected_languages": detection_report.to_dict() if hasattr(detection_report, "to_dict") else detection_report,
        "selected_analyzers": plan.selected_analyzers,
        "skipped_analyzers": plan.skipped_analyzers,
        "unavailable_analyzers": plan.unavailable_analyzers,
        "unsupported_capabilities": plan.unsupported_capabilities,
        "limitations": plan.limitations,
        "tool_status": tool_status,
        "stage_durations_seconds": stages,
        "lsp": lsp_report,
        "shared_graph": str(shared_path),
        "merge_report": str(report_path),
    })
    if legacy_result is not None:
        manifest["legacy_analysis"] = legacy_result["summary"]
        manifest.setdefault("artifacts", {}).update({
            name: str(path) for name, path in legacy_artifacts.items()
        })
    write_json_atomic(manifest_path, manifest)

    shared_visualization = output_dir / "shared_graph.html"
    shared_visualization.write_text(
        render_shared_graph_visualization(shared_graph), encoding="utf-8"
    )
    manifest.setdefault("artifacts", {})["shared_graph_visualization"] = str(shared_visualization)
    index_path = output_dir / "index.html"
    index_links = [
        ("Canonical shared graph visualization", "shared_graph.html"),
        ("Canonical shared graph data", "shared_graph.json"),
        ("Merge and quality report", "merge_report.json"),
        ("Run manifest", "analysis_manifest.json"),
        ("CodeGraphContext native view", "knowledge_graph.html"),
        ("CodeGraphContext call graph", "call_graph.html"),
        ("CodeGraphContext report", "CGC_REPORT.md"),
        ("CodeGraphContext native graph data", "codegraphcontext_graph.json"),
        ("Legacy analysis", "legacy_analysis.json"),
        ("Legacy source facts", "source_facts.json"),
        ("Legacy external references", "external_references.json"),
        ("Legacy unresolved references", "unresolved_references.json"),
        ("Legacy control flow", "control_flow_graph.json"),
        ("Legacy data lineage", "data_lineage_graph.json"),
    ]
    link_markup = "".join(
        f'<a href="{href}">{label}</a>'
        for label, href in index_links if (output_dir / href).is_file()
    )

    # Build human-readable execution summary for index.html
    summary_html = f"""
    <div style="background:#fff;border:1px solid #c8d1cc;padding:16px;margin-top:20px;border-radius:4px;">
      <h2 style="margin-top:0;font-size:18px;color:#176b5b;">Analyzer Execution Summary</h2>
      <p><strong>Routing Policy:</strong> <code>{plan.policy}</code></p>
      <p><strong>Detected Languages:</strong> {', '.join(f'{k} ({v.file_count if hasattr(v, "file_count") else v.get("file_count", 0)} files)' for k, v in plan.detected_languages.get("languages", {}).items()) or 'None'}</p>
      <p><strong>Selected Analyzers:</strong> {', '.join(plan.selected_analyzers) or 'None'}</p>
      <p><strong>Skipped Analyzers:</strong> {', '.join(f'{k} ({v})' for k, v in plan.skipped_analyzers.items()) or 'None'}</p>
      {f'<p style="color:#d9534f;"><strong>Limitations / Unsupported:</strong> {"; ".join(plan.limitations)}</p>' if plan.limitations else ''}
    </div>
    """

    index_path.write_text(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>Shared graph artifacts</title>"
        "<style>body{font:16px Segoe UI,sans-serif;max-width:800px;margin:48px auto;padding:0 20px;"
        "color:#263238;background:#f5f7f4}nav{display:grid;gap:10px;margin-top:28px}"
        "a{color:#176b5b;padding:14px;border:1px solid #c8d1cc;text-decoration:none;background:#fff}"
        "a:hover{border-color:#176b5b}</style></head><body><h1>Shared graph analysis</h1>"
        f"{summary_html}<nav>{link_markup}</nav></body></html>\n",
        encoding="utf-8",
    )
    manifest["artifacts"]["index"] = str(index_path)
    write_json_atomic(manifest_path, manifest)

    generated.extend(path for path in (shared_path, report_path, manifest_path)
                     if path.is_file() and path not in generated)
    generated.extend(path for path in (shared_visualization, index_path) if path not in generated)
    generated.extend(
        path for path in legacy_artifacts.values() if path not in generated
    )
    graphify_dir = output_dir / "graphify-out"
    if tool_status.get("Graphify", {}).get("success"):
        for path in (graphify_dir / "graph.json", graphify_dir / ".graphify_analysis.json", graphify_dir / "manifest.json"):
            if path.is_file() and path not in generated:
                generated.append(path)
    return generated

"""Bounded evidence retrieval from scoped graph artifacts, documentation, and source files."""

import json
import re
from functools import lru_cache
from heapq import nlargest
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple


MAX_CONTEXT_CHARS = 28_000
MAX_SOURCE_FILES = 6
MAX_SOURCE_LINES = 100
TOKEN_PATTERN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$.-]{1,}")
ARCHITECTURE_TERMS = {
    "architecture", "overview", "structure", "components", "interact",
    "project", "module", "summarize", "summary", "documentation", "readme",
}


def _tokens(text: str) -> Set[str]:
    tokens: Set[str] = set()
    for match in TOKEN_PATTERN.finditer(text):
        token = match.group(0).casefold().strip("._-")
        if token:
            tokens.add(token)
            tokens.update(part for part in re.split(r"[./-]", token) if part)
    return tokens


def _rank(record: Dict[str, Any], terms: Set[str]) -> int:
    searchable = " ".join(
        str(record.get(key, ""))
        for key in (
            "name", "qualified_name", "file_path", "source_file", "target_file",
            "type", "label", "symbol", "evidence", "reference_type", "boundary",
        )
    ).casefold()
    words = _tokens(searchable)
    return len(words & terms)


@lru_cache(maxsize=10)
def _load_json_cached(path: str, _modified_ns: int, _size: int) -> Any:
    try:
        artifact = Path(path)
        stat = artifact.stat()
        if stat.st_mtime_ns != _modified_ns or stat.st_size != _size:
            return None
        return json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _load_json(path: Path) -> Any:
    try:
        resolved = path.resolve()
        stat = resolved.stat()
    except OSError:
        return None
    return _load_json_cached(str(resolved), stat.st_mtime_ns, stat.st_size)


def _records(data: Any, key: str) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    records = data.get(key, [])
    return [record for record in records if isinstance(record, dict)] if isinstance(records, list) else []


def _unique_records(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[str] = set()
    unique = []
    for record in records:
        identity = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
        if identity not in seen:
            seen.add(identity)
            unique.append(record)
    return unique


def _line_ranges(line_numbers: List[int], total_lines: int) -> List[Tuple[int, int]]:
    ranges: List[Tuple[int, int]] = []
    for line_number in line_numbers or [1]:
        start = max(1, line_number - 4)
        end = min(total_lines, start + 44)
        if ranges and start <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
        else:
            ranges.append((start, end))
    bounded: List[Tuple[int, int]] = []
    remaining = MAX_SOURCE_LINES
    for start, end in ranges:
        if remaining <= 0:
            break
        bounded_end = min(end, start + remaining - 1)
        bounded.append((start, bounded_end))
        remaining -= bounded_end - start + 1
    return bounded


def _read_source_excerpt(path: Path, relative_path: str, line_numbers: List[int]) -> Optional[Dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    valid_lines = sorted({
        line for line in line_numbers
        if isinstance(line, int) and 1 <= line <= len(lines)
    })
    ranges = _line_ranges(valid_lines, len(lines))
    excerpts = []
    for start, end in ranges:
        if excerpts:
            excerpts.append("...")
        excerpts.extend(f"{number}: {lines[number - 1]}" for number in range(start, end + 1))
    return {
        "path": relative_path,
        "start_line": ranges[0][0],
        "end_line": ranges[-1][1],
        "content": "\n".join(excerpts)[:12_000],
    }


def _read_document(path: Path, repository_root: Path, max_chars: int = 5_000) -> Optional[Dict[str, Any]]:
    try:
        path.resolve().relative_to(repository_root)
        content = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    if not content.strip():
        return None
    return {
        "path": path.resolve().relative_to(repository_root).as_posix(),
        "content": "\n".join(content.splitlines()[:120])[:max_chars],
    }


def _read_artifact_document(path: Path, name: str, max_chars: int = 5_000) -> Optional[Dict[str, Any]]:
    try:
        resolved = path.resolve()
        resolved.relative_to(path.parent.resolve())
        content = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    except ValueError:
        return None
    if not content.strip():
        return None
    return {
        "path": name,
        "content": "\n".join(content.splitlines()[:120])[:max_chars],
    }


def retrieve_evidence(
    question: str,
    repository_root: Path,
    scope: Path,
    output_dir: Path,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return relevant graph relationships, references, docs, and bounded source excerpts."""
    root = repository_root.resolve()
    resolved_scope = scope.resolve()
    scope_root = resolved_scope if resolved_scope.is_dir() else resolved_scope.parent
    try:
        relative_scope = resolved_scope.relative_to(root).as_posix()
    except ValueError as error:
        raise ValueError("The retrieval scope must be inside the repository.") from error

    retrieval_query = question
    for item in (history or [])[-6:]:
        content = item.get("content")
        if isinstance(content, str):
            retrieval_query += " " + content[-800:]
    terms = _tokens(retrieval_query)

    graph = _load_json(output_dir / "graph.json")
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        graph = _load_json(output_dir / "shared_graph.json")
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        graph = _load_json(output_dir / "knowledge_graph.json")
    graph = graph if isinstance(graph, dict) else {}
    graph_nodes = _records(graph, "nodes")
    graph_edges = _records(graph, "edges")
    symbols_data = _load_json(output_dir / "symbols.json") or {}
    symbol_records = _records(symbols_data, "symbols")
    nodes_by_id: Dict[str, Dict[str, Any]] = {}
    unlocated_nodes = []
    for node in [*graph_nodes, *symbol_records]:
        node_id = node.get("id")
        if isinstance(node_id, str):
            nodes_by_id[node_id] = {**nodes_by_id.get(node_id, {}), **node}
        else:
            unlocated_nodes.append(node)
    nodes = [*nodes_by_id.values(), *_unique_records(unlocated_nodes)]
    node_by_id = {
        node["id"]: node for node in nodes
        if isinstance(node.get("id"), str)
    }

    dependency_graph = _load_json(output_dir / "dependency_graph.json") or {}
    call_graph = _load_json(output_dir / "call_graph.json") or {}
    internal_dependencies = _load_json(output_dir / "internal_dependencies.json") or {}
    external = _load_json(output_dir / "external_dependencies.json") or {}
    evidence_file = _load_json(output_dir / "evidence.json") or {}
    analysis_manifest_data = _load_json(output_dir / "analysis_manifest.json")
    language_analysis_data = _load_json(output_dir / "language_analysis.json")
    merge_report_data = _load_json(output_dir / "merge_report.json")
    analysis_manifest = analysis_manifest_data if isinstance(analysis_manifest_data, dict) else {}
    language_analysis = language_analysis_data if isinstance(language_analysis_data, dict) else {}
    merge_report = merge_report_data if isinstance(merge_report_data, dict) else {}
    edge_records = _unique_records([
        *graph_edges,
        *_records(call_graph, "edges"),
        *_records(internal_dependencies, "edges"),
        *_records(dependency_graph, "internal"),
        *_records(dependency_graph, "outgoing_external"),
        *_records(dependency_graph, "incoming_external"),
        *_records(dependency_graph, "unresolved"),
        *_records(evidence_file, "graph_edges"),
    ])
    dependency_records = _unique_records([
        *_records(external, "outgoing"),
        *_records(external, "incoming"),
        *_records(external, "incoming_candidates"),
        *_records(dependency_graph, "outgoing_external"),
        *_records(dependency_graph, "incoming_external"),
        *_records(evidence_file, "imports"),
    ])

    ranked_symbols = nlargest(
        30,
        ((node, _rank(node, terms)) for node in nodes),
        key=lambda item: item[1],
    )
    matching_symbols = [node for node, score in ranked_symbols if score > 0]
    architecture_query = bool(terms & ARCHITECTURE_TERMS)
    if architecture_query and len(matching_symbols) < 8:
        degree: Dict[str, int] = {}
        for edge in edge_records:
            for endpoint in (edge.get("source"), edge.get("target")):
                if isinstance(endpoint, str):
                    degree[endpoint] = degree.get(endpoint, 0) + 1
        structural_nodes = nlargest(
            30,
            (node for node in nodes if isinstance(node.get("id"), str)),
            key=lambda node: degree.get(node.get("id"), 0),
        )
        included = {node.get("id") for node in matching_symbols}
        matching_symbols.extend(
            node for node in structural_nodes
            if node.get("id") not in included
        )
        matching_symbols = matching_symbols[:30]

    relevant_ids = {node.get("id") for node in matching_symbols}
    ranked_dependencies = nlargest(
        30,
        ((item, _rank(item, terms)) for item in dependency_records),
        key=lambda item: item[1],
    )
    relevant_dependencies = [
        item for item, score in ranked_dependencies if score > 0
    ][:30]
    dependency_evidence = [
        {
            key: item.get(key)
            for key in (
                "source_file", "source_line", "symbol", "reference_type", "target_file",
                "target_candidates", "resolution_status", "boundary", "evidence",
            )
            if key in item
        }
        for item in relevant_dependencies
    ]
    relevant_edges = []
    for edge in edge_records:
        source_id, target_id = edge.get("source"), edge.get("target")
        if (
            (isinstance(source_id, str) and source_id in relevant_ids)
            or (isinstance(target_id, str) and target_id in relevant_ids)
            or _rank(edge, terms) > 0
        ):
            relevant_edges.append(edge)
        if len(relevant_edges) >= 50:
            break

    def label_for(node_id: Any) -> Any:
        node = node_by_id.get(node_id, {}) if isinstance(node_id, str) else {}
        return node.get("name") or node.get("qualified_name") or node.get("label") or node_id

    relationship_evidence = [
        {
            "type": edge.get("type") or edge.get("relation") or edge.get("reference_type"),
            "source": edge.get("source"),
            "source_name": label_for(edge.get("source")),
            "target": edge.get("target"),
            "target_name": label_for(edge.get("target")),
            "source_file": edge.get("source_file"),
            "target_file": edge.get("target_file"),
            "source_line": edge.get("source_line") or edge.get("line_number"),
            "evidence": edge.get("evidence"),
            "sources": edge.get("sources", []),
        }
        for edge in relevant_edges
    ]

    file_scores: Dict[str, Tuple[int, List[int]]] = {}

    def add_file(path_value: Any, score: int, line_number: Any) -> None:
        if not isinstance(path_value, str) or not path_value.strip():
            return
        path = path_value.replace("\\", "/").lstrip("/")
        if path.startswith("../") or "/../" in path:
            return
        current_score, current_lines = file_scores.get(path, (0, []))
        valid_line = line_number if isinstance(line_number, int) and line_number > 0 else None
        file_scores[path] = (
            max(current_score, score),
            current_lines + ([valid_line] if valid_line else []),
        )

    for record in matching_symbols:
        add_file(record.get("file_path") or record.get("source_file"), _rank(record, terms), record.get("line_number"))
    for record in relevant_dependencies:
        score = _rank(record, terms)
        add_file(record.get("source_file"), score, record.get("source_line"))
        add_file(record.get("target_file"), score, record.get("target_line"))

    snippets: List[Dict[str, Any]] = []
    for relative_path, (_, line_numbers) in sorted(
        file_scores.items(), key=lambda item: item[1][0], reverse=True
    ):
        if len(snippets) >= MAX_SOURCE_FILES:
            break
        candidate = (root / relative_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if not candidate.is_file():
            candidate = (scope_root / relative_path).resolve()
            try:
                candidate.relative_to(scope_root)
            except ValueError:
                continue
        snippet = _read_source_excerpt(
            candidate,
            candidate.relative_to(root).as_posix(),
            sorted(set(line_numbers), reverse=True),
        )
        if snippet:
            snippets.append(snippet)

    documentation: List[Dict[str, Any]] = []
    if terms & ARCHITECTURE_TERMS:
        for candidate in (
            scope_root / "README.md",
            scope_root / "README.rst",
            root / "README.md",
            root / "README.rst",
        ):
            if candidate.is_file():
                document = _read_document(candidate, root)
                if document and all(item["path"] != document["path"] for item in documentation):
                    documentation.append(document)
                if len(documentation) >= 2:
                    break
        report = _read_artifact_document(output_dir / "CGC_REPORT.md", "CGC_REPORT.md")
        if report:
            documentation.append(report)

    artifact_names = [
        name for name in (
            "graph.json", "symbols.json", "call_graph.json", "dependency_graph.json",
            "external_dependencies.json", "internal_dependencies.json", "evidence.json",
            "language_analysis.json", "analysis_manifest.json", "merge_report.json",
            "shared_graph.json", "knowledge_graph.json", "codegraphcontext_graph.json",
            "CGC_REPORT.md",
        )
        if (output_dir / name).is_file()
    ]
    context = {
        "scope": relative_scope or ".",
        "analysis_metadata": {
            "analysis_status": analysis_manifest.get("analysis_status"),
            "selected_tools": analysis_manifest.get("selected_tools", []),
            "detected_languages": (
                analysis_manifest.get("detected_languages")
                or language_analysis.get("languages", {})
            ),
            "tool_status": merge_report.get("tool_status", {}),
        },
        "matching_symbols": [
            {
                "id": item.get("id"),
                "name": item.get("name") or item.get("qualified_name") or item.get("label"),
                "type": item.get("type"),
                "file_path": item.get("file_path") or item.get("source_file"),
                "line_number": item.get("line_number"),
                "qualified_name": item.get("qualified_name"),
                "sources": item.get("sources", []),
            }
            for item in matching_symbols
        ],
        "graph_relationships": relationship_evidence,
        "external_references": dependency_evidence,
        "source_excerpts": snippets,
        "documentation": documentation,
        "retrieved_artifacts": artifact_names,
        "has_evidence": bool(
            matching_symbols or relevant_dependencies or relationship_evidence
            or snippets or documentation
        ),
        "limitations": [
            "Only matching graph records, targeted references, bounded documentation, and source excerpts were retrieved.",
            "Cross-folder symbol references may be text-based candidates when the analyzer did not resolve them.",
        ],
    }
    context["matching_symbols"] = context["matching_symbols"][:20]
    context["graph_relationships"] = context["graph_relationships"][:25]
    context["external_references"] = context["external_references"][:20]
    for snippet in context["source_excerpts"]:
        snippet["content"] = snippet["content"][:3_500]
    for document in context["documentation"]:
        document["content"] = document["content"][:2_500]
    while len(json.dumps(context, ensure_ascii=False)) > MAX_CONTEXT_CHARS:
        if context["source_excerpts"]:
            context["source_excerpts"].pop()
        elif context["documentation"]:
            context["documentation"].pop()
        elif context["graph_relationships"]:
            context["graph_relationships"].pop()
        elif context["external_references"]:
            context["external_references"].pop()
        elif context["matching_symbols"]:
            context["matching_symbols"].pop()
        else:
            break
    return context


def format_evidence_context(context: Dict[str, Any]) -> str:
    return json.dumps(context, ensure_ascii=False, indent=2)[:MAX_CONTEXT_CHARS]

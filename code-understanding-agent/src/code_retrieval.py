"""Bounded evidence retrieval from scoped graph artifacts and source files."""

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple


MAX_CONTEXT_CHARS = 28_000
MAX_SOURCE_FILES = 6
MAX_SOURCE_LINES = 100
TOKEN_PATTERN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$.-]{1,}")


def _tokens(text: str) -> Set[str]:
    return {match.group(0).casefold() for match in TOKEN_PATTERN.finditer(text)}


def _rank(record: Dict[str, Any], terms: Set[str]) -> int:
    searchable = " ".join(
        str(record.get(key, "")) for key in
        ("name", "qualified_name", "file_path", "type", "label", "symbol", "evidence")
    ).casefold()
    words = _tokens(searchable)
    return len(words & terms) + (3 if any(term in searchable for term in terms if len(term) > 4) else 0)


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def retrieve_evidence(question: str, repository_root: Path, scope: Path,
                      output_dir: Path) -> Dict[str, Any]:
    """Return only high-ranking graph evidence and bounded source excerpts."""
    root = repository_root.resolve()
    scope_root = scope.resolve() if scope.is_dir() else scope.parent.resolve()
    terms = _tokens(question)
    graph = _load_json(output_dir / "graph.json") or {}
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    edges = graph.get("edges", []) if isinstance(graph, dict) else []
    external = _load_json(output_dir / "external_dependencies.json") or {}
    dependency_records = [
        *external.get("outgoing", []), *external.get("incoming", [])
    ] if isinstance(external, dict) else []
    symbols = sorted(
        (node for node in nodes if isinstance(node, dict)),
        key=lambda node: _rank(node, terms),
        reverse=True,
    )
    matching_symbols = [node for node in symbols if _rank(node, terms) > 0][:30]
    relevant_ids = {node.get("id") for node in matching_symbols}
    relevant_edges = [
        edge for edge in edges if isinstance(edge, dict)
        and (edge.get("source") in relevant_ids or edge.get("target") in relevant_ids)
    ][:50]
    ranked_dependencies = sorted(
        (item for item in dependency_records if isinstance(item, dict)),
        key=lambda item: _rank(item, terms),
        reverse=True,
    )
    relevant_dependencies = [
        item for item in ranked_dependencies if _rank(item, terms) > 0
    ][:30]

    file_scores: Dict[str, int] = {}
    for record in [*matching_symbols, *relevant_dependencies]:
        path = record.get("file_path") or record.get("source_file")
        if isinstance(path, str):
            file_scores[path] = max(file_scores.get(path, 0), _rank(record, terms))
    for record in relevant_dependencies:
        path = record.get("target_file")
        if isinstance(path, str):
            file_scores[path] = max(file_scores.get(path, 0), _rank(record, terms))

    snippets: List[Dict[str, Any]] = []
    used_chars = 0
    for relative_path, _score in sorted(file_scores.items(), key=lambda pair: pair[1], reverse=True):
        if len(snippets) >= MAX_SOURCE_FILES or used_chars >= MAX_CONTEXT_CHARS:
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
        try:
            content = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = content.splitlines()
        selected = lines[:MAX_SOURCE_LINES]
        excerpt = "\n".join(f"{index + 1}: {line}" for index, line in enumerate(selected))
        excerpt = excerpt[: max(0, MAX_CONTEXT_CHARS - used_chars)]
        if not excerpt:
            break
        snippets.append({
            "path": str(candidate.relative_to(root)).replace("\\", "/"),
            "start_line": 1,
            "end_line": len(selected),
            "content": excerpt,
        })
        used_chars += len(excerpt)

    context = {
        "scope": str(scope.resolve().relative_to(root)).replace("\\", "/"),
        "matching_symbols": [
            {
                "name": item.get("name"),
                "type": item.get("type"),
                "file_path": item.get("file_path"),
                "line_number": item.get("line_number"),
                "qualified_name": item.get("qualified_name"),
            }
            for item in matching_symbols
        ],
        "graph_relationships": [
            {
                "type": edge.get("type"),
                "source": edge.get("source"),
                "target": edge.get("target"),
                "sources": edge.get("sources", []),
            }
            for edge in relevant_edges
        ],
        "external_references": relevant_dependencies,
        "source_excerpts": snippets,
        "limitations": [
            "Only selected-scope artifacts, targeted external references, and a bounded number of source excerpts were retrieved."
        ],
    }
    return context


def format_evidence_context(context: Dict[str, Any]) -> str:
    return json.dumps(context, ensure_ascii=False, indent=2)[:MAX_CONTEXT_CHARS]

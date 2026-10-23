"""Versioned normalization and persistence for the shared code graph."""

import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote

SCHEMA_VERSION = "1.0"
ENTRY_POINT_KEYS = {"entry_point", "entrypoint", "is_entry_point", "is_entrypoint"}


def _normal_path(value: Any, root: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    path = Path(value.replace("\\", "/"))
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return path.as_posix().removeprefix("./") if not path.is_absolute() else path.as_posix()


def _kind(labels: Any, properties: Mapping[str, Any], name: str) -> str:
    values = labels if isinstance(labels, list) else [labels]
    combined = " ".join(str(value).casefold() for value in values if value)
    combined += " " + str(properties.get("kind") or properties.get("type") or "").casefold()
    label_types = {
        "variable": "variable", "trait": "trait", "interface": "interface", "macro": "macro",
        "struct": "struct", "enum": "enum", "enummember": "enum_member", "union": "union",
        "annotation": "annotation", "record": "record", "property": "property",
        "parameter": "parameter", "mixin": "mixin", "extension": "extension", "object": "object",
        "dbtable": "db_table", "datasource": "datasource", "dbcolumn": "db_column",
        "externalclass": "external_class", "gradlemodule": "gradle_module",
        "mavenmodule": "maven_module", "externallibrary": "external_library",
        "rediskeypattern": "redis_key_pattern",
    }
    for value in values:
        normalized_label = re.sub(r"[^a-z0-9]", "", str(value).casefold())
        if normalized_label in label_types:
            return label_types[normalized_label]
    if properties.get("_callable_class") or re.search(r"\bclass\b", combined):
        return "class"
    if properties.get("_callable") or re.search(r"\b(function|method|callable)\b", combined):
        return "function"
    for value in ("repository", "file", "directory", "module", "package"):
        if re.search(rf"\b{value}\b", combined):
            return value
    return "symbol" if name else "unknown"


def _line(value: Any, location: Any = None) -> Optional[int]:
    if isinstance(value, int):
        return value
    match = re.search(r"(?:^|\D)L?(\d+)(?:\D|$)", str(location or ""))
    return int(match.group(1)) if match else None


def _facts(properties: Mapping[str, Any], source: str) -> List[Dict[str, Any]]:
    facts = []
    for key, value in properties.items():
        if str(key).casefold() not in ENTRY_POINT_KEYS:
            continue
        if isinstance(value, str) and value.casefold() in {"true", "false"}:
            value = value.casefold() == "true"
        facts.append({
            "property": "entry_point", "value": value, "source": source,
            "evidence": f"properties.{key}", "confidence": "reported",
        })
    return facts


def _node(source: str, original_id: Any, labels: Any, properties: Mapping[str, Any], root: Path,
          name_value: Any = None, path_value: Any = None, line_value: Any = None) -> Dict[str, Any]:
    name = str(name_value or properties.get("name") or properties.get("label") or "").strip()
    node_type = _kind(labels, properties, name)
    if node_type == "function":
        name = name.lstrip(".")
        if name.endswith("()"):
            name = name[:-2]
    path = _normal_path(
        path_value or properties.get("file_path") or properties.get("source_file") or properties.get("path"), root
    )
    line_number = _line(line_value or properties.get("line_number"), properties.get("source_location"))
    qualified_name = properties.get("qualified_name") or properties.get("qualifiedName")
    identity = str(qualified_name or name)
    if node_type in {"function", "class"} and line_number is not None:
        identity = f"{identity}@{line_number}"
    elif node_type in {"function", "class"} and not qualified_name:
        identity = f"{identity}@native:{original_id or 'unidentified'}"
    if node_type == "parameter":
        function_line = properties.get("function_line_number")
        if function_line is not None:
            identity = f"{identity}@function:{function_line}"
    if not path:
        identity = f"{identity}@{original_id or 'unlocated'}"
    if node_type in {"repository", "file", "directory", "module", "package"} and path:
        node_id = f"{node_type}:{quote(path, safe='/._-')}"
    else:
        node_id = f"{node_type}:{quote(path or 'unlocated', safe='/._-')}:{quote(identity or str(original_id or 'unnamed'), safe='._-')}"
    return {
        "id": node_id, "type": node_type, "name": name or str(original_id or "unnamed"),
        "file_path": path or None, "qualified_name": str(qualified_name) if qualified_name else None,
        "line_number": line_number, "sources": [source], "properties": {source: dict(properties)},
        "source_facts": _facts(properties, source),
        "original_ids": {source: [str(original_id)]} if original_id is not None else {},
        "normalization": {"source": "Integration", "schema_version": SCHEMA_VERSION},
    }


def _disambiguate(nodes: List[Dict[str, Any]], source: str) -> None:
    counts = Counter(node["id"] for node in nodes)
    for node in nodes:
        if counts[node["id"]] > 1:
            original = node.get("original_ids", {}).get(source, [node["name"]])[0]
            node["id"] += f"@native:{quote(original, safe='._-')}"


def _relation(value: Any) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "_", str(value or "RELATED")).strip("_").upper()
    return {"CALL": "CALLS", "IMPORT": "IMPORTS", "INHERIT": "INHERITS",
            "CONTAIN": "CONTAINS", "USE": "USES", "DEPEND": "DEPENDS_ON"}.get(name, name or "RELATED")


def _edge(source_id: str, target_id: str, relation: Any, source: str,
          properties: Mapping[str, Any], original_id: Any) -> Dict[str, Any]:
    relation_type = _relation(relation)
    return {
        "id": f"edge:{source_id}-[{relation_type}]->{target_id}", "source": source_id,
        "target": target_id, "type": relation_type, "sources": [source],
        "properties": {source: dict(properties)}, "source_facts": [],
        "original_ids": {source: [str(original_id)]} if original_id is not None else {},
        "normalization": {"source": "Integration", "schema_version": SCHEMA_VERSION},
    }


def normalize_graphify(graph_data: Any, repository_root: Path,
                       analysis_data: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Validate and adapt Graphify's nodes/links and optional analysis sidecar."""
    if not isinstance(graph_data, dict):
        raise ValueError("Graphify graph.json must contain a JSON object")
    raw_nodes, raw_edges = graph_data.get("nodes"), graph_data.get("links")
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise ValueError("Graphify graph.json requires 'nodes' and 'links' arrays")
    nodes, invalid, unmatched = [], [], []
    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict) or raw.get("id") is None:
            invalid.append(f"Graphify node {index} is not an object with an id")
            continue
        nodes.append(_node(
            "Graphify", raw["id"],
            "Class" if raw.get("_callable_class") else "Function" if raw.get("_callable") else "Symbol",
            raw, repository_root, raw.get("label") or raw.get("name"),
            raw.get("source_file") or raw.get("path"), raw.get("source_location") or raw.get("line_number"),
        ))
    _disambiguate(nodes, "Graphify")
    id_map = {original: node["id"] for node in nodes
              for original in node.get("original_ids", {}).get("Graphify", [])}
    edges = []
    for index, raw in enumerate(raw_edges):
        if not isinstance(raw, dict):
            invalid.append(f"Graphify link {index} is not an object")
            continue
        source_id, target_id = id_map.get(str(raw.get("source"))), id_map.get(str(raw.get("target")))
        if not source_id or not target_id:
            unmatched.append(f"Graphify link {index} references a missing node")
            continue
        edges.append(_edge(source_id, target_id, raw.get("relation"), "Graphify", raw, raw.get("id")))
    return {"nodes": nodes, "edges": edges, "invalid_records": invalid,
            "unmatched_records": unmatched, "analysis": dict(analysis_data or {})}


def normalize_codegraphcontext(graph_data: Any, repository_root: Path) -> Dict[str, Any]:
    """Normalize CGC's explicit node/edge projection or its existing visualizer export."""
    if not isinstance(graph_data, dict):
        raise ValueError("CodeGraphContext graph data must contain a JSON object")
    raw_nodes = graph_data.get("nodes")
    if not isinstance(raw_nodes, list):
        raw_nodes = graph_data.get("node_details")
    raw_edges = graph_data.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise ValueError("CodeGraphContext graph data requires node and edge arrays")
    nodes, invalid, unmatched = [], [], []
    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            invalid.append(f"CodeGraphContext node {index} is not an object")
            continue
        properties = raw.get("properties") or raw.get("node_properties") or {}
        properties = dict(properties) if isinstance(properties, dict) else {}
        if isinstance(raw.get("kind"), str):
            properties.setdefault("kind", raw["kind"])
        node = _node(
            "CodeGraphContext", raw.get("id"), raw.get("labels") or raw.get("kind"), properties,
            repository_root,
            raw.get("name") or raw.get("label") or properties.get("name"),
            raw.get("path") or properties.get("path"), raw.get("line_number") or properties.get("line_number"),
        )
        if node["type"] == "unknown" or not node["name"]:
            invalid.append(f"CodeGraphContext node {index} has no usable symbol identity")
            continue
        nodes.append(node)
    _disambiguate(nodes, "CodeGraphContext")
    id_map = {original: node["id"] for node in nodes
              for original in node.get("original_ids", {}).get("CodeGraphContext", [])}
    known_ids = {node["id"] for node in nodes}
    edges = []
    for index, raw in enumerate(raw_edges):
        if not isinstance(raw, dict):
            invalid.append(f"CodeGraphContext edge {index} is not an object")
            continue
        source_id = id_map.get(str(raw.get("source") or raw.get("from")))
        target_id = id_map.get(str(raw.get("target") or raw.get("to")))
        for side in ("source", "target"):
            endpoint_props = raw.get(f"{side}_properties")
            endpoint_props = endpoint_props if isinstance(endpoint_props, dict) else {}
            endpoint = _node(
                "CodeGraphContext", None, raw.get(f"{side}_labels"), endpoint_props, repository_root,
                raw.get(f"{side}_name") or endpoint_props.get("name"),
                raw.get(f"{side}_path") or endpoint_props.get("path"),
                endpoint_props.get("line_number"),
            )
            if side == "source" and not source_id:
                source_id = endpoint["id"]
            if side == "target" and not target_id:
                target_id = endpoint["id"]
            if endpoint["id"] not in known_ids:
                nodes.append(endpoint)
                known_ids.add(endpoint["id"])
        if not source_id or not target_id:
            unmatched.append(f"CodeGraphContext edge {index} has unresolved endpoints")
            continue
        properties = raw.get("relationship_properties") or raw.get("properties") or {}
        properties = properties if isinstance(properties, dict) else {}
        edges.append(_edge(source_id, target_id, raw.get("relation") or raw.get("type"),
                           "CodeGraphContext", properties, raw.get("id")))
    return {"nodes": nodes, "edges": edges, "invalid_records": invalid,
            "unmatched_records": unmatched, "analysis": {}}


def normalize_lsp(
    graph_data: Any, repository_root: Path, source: str
) -> Dict[str, Any]:
    """Validate LSP findings and adapt them to the shared graph contract."""
    if not isinstance(graph_data, dict):
        raise ValueError("LSP graph data must contain a JSON object")
    raw_nodes, raw_edges = graph_data.get("nodes"), graph_data.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise ValueError("LSP graph data requires 'nodes' and 'edges' arrays")
    nodes, invalid, unmatched = [], [], []
    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict) or raw.get("id") is None:
            invalid.append(f"{source} node {index} is not an object with an id")
            continue
        properties = raw.get("properties")
        properties = dict(properties) if isinstance(properties, dict) else {}
        node = _node(
            source, raw["id"], raw.get("kind"), properties, repository_root,
            raw.get("name") or properties.get("name"),
            raw.get("file_path") or properties.get("path"),
            raw.get("line_number") or properties.get("line_number"),
        )
        if node["type"] == "unknown" or not node["name"]:
            invalid.append(f"{source} node {index} has no usable symbol identity")
            continue
        nodes.append(node)
    _disambiguate(nodes, source)
    id_map = {
        original: node["id"]
        for node in nodes
        for original in node.get("original_ids", {}).get(source, [])
    }
    edges = []
    for index, raw in enumerate(raw_edges):
        if not isinstance(raw, dict):
            invalid.append(f"{source} edge {index} is not an object")
            continue
        source_id = id_map.get(str(raw.get("source")))
        target_id = id_map.get(str(raw.get("target")))
        if not source_id or not target_id:
            unmatched.append(f"{source} edge {index} references a missing node")
            continue
        properties = raw.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        edges.append(_edge(
            source_id, target_id, raw.get("type"), source, properties, raw.get("id")
        ))
    return {
        "nodes": nodes,
        "edges": edges,
        "invalid_records": invalid,
        "unmatched_records": unmatched,
        "analysis": dict(graph_data.get("analysis") or {}),
    }


def _stable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _merge_record(target: Dict[str, Any], incoming: Dict[str, Any]) -> None:
    target["sources"] = sorted(set(target.get("sources", [])) | set(incoming.get("sources", [])))
    for source, properties in incoming.get("properties", {}).items():
        retained = target.setdefault("properties", {}).setdefault(source, {})
        for name, value in properties.items():
            if name not in retained:
                retained[name] = value
            elif _stable(retained[name]) != _stable(value):
                for variant in (retained[name], value):
                    fact = {
                        "property": str(name), "value": variant, "source": source,
                        "evidence": f"properties.{name}", "confidence": "reported",
                    }
                    if _stable(fact) not in {_stable(existing) for existing in target.get("source_facts", [])}:
                        target.setdefault("source_facts", []).append(fact)
    for source, ids in incoming.get("original_ids", {}).items():
        target.setdefault("original_ids", {}).setdefault(source, [])
        target["original_ids"][source] = sorted(set(target["original_ids"][source]) | set(ids))
    facts = {_stable(fact): fact for fact in target.get("source_facts", []) + incoming.get("source_facts", [])}
    target["source_facts"] = [facts[key] for key in sorted(facts)]


def _conflicts(record: Mapping[str, Any]) -> List[Dict[str, Any]]:
    variants: Dict[str, Dict[str, List[Any]]] = {}
    for source, properties in record.get("properties", {}).items():
        if isinstance(properties, dict):
            for name, value in properties.items():
                variants.setdefault(str(name), {}).setdefault(source, []).append(value)
    for fact in record.get("source_facts", []):
        variants.setdefault(str(fact.get("property")), {}).setdefault(str(fact.get("source")), []).append(fact.get("value"))
    conflicts = []
    for name, source_values in sorted(variants.items()):
        normalized = {
            source: { _stable(value): value for value in values }
            for source, values in source_values.items()
        }
        all_values = {value for values in normalized.values() for value in values}
        if len(all_values) > 1:
            conflicts.append({
                "record_id": record["id"], "property": name,
                "values": {
                    source: next(iter(values.values())) if len(values) == 1 else list(values.values())
                    for source, values in normalized.items()
                },
            })
    return conflicts


def merge_normalized_graphs(
    normalized_sources: Mapping[str, Mapping[str, Any]], repository_root: Path,
    tool_status: Mapping[str, Any], stage_durations: Mapping[str, float],
    raw_counts: Optional[Mapping[str, Mapping[str, int]]] = None,
    inferred_entry_points: Optional[List[Mapping[str, Any]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Merge by canonical node ID and (source, relation type, target)."""
    merged_nodes, merged_edges, source_counts = {}, {}, {}
    invalid, unmatched, analysis = [], [], {}
    for source in sorted(normalized_sources):
        data = normalized_sources[source]
        source_nodes, source_edges = data.get("nodes", []), data.get("edges", [])
        counts = (raw_counts or {}).get(source, {})
        source_counts[source] = {
            "raw_nodes": int(counts.get("nodes", 0)), "raw_edges": int(counts.get("edges", 0)),
            "normalized_nodes": len(source_nodes), "normalized_edges": len(source_edges),
        }
        invalid.extend({"source": source, "record": str(item)} for item in data.get("invalid_records", []))
        unmatched.extend({"source": source, "record": str(item)} for item in data.get("unmatched_records", []))
        if data.get("analysis"):
            analysis[source] = data["analysis"]
        for node in source_nodes:
            if node["id"] in merged_nodes:
                _merge_record(merged_nodes[node["id"]], node)
            else:
                merged_nodes[node["id"]] = json.loads(_stable(node))
        for edge in source_edges:
            if edge["id"] in merged_edges:
                _merge_record(merged_edges[edge["id"]], edge)
            else:
                merged_edges[edge["id"]] = json.loads(_stable(edge))
    for source, status in tool_status.items():
        if source not in source_counts:
            raw = (raw_counts or {}).get(source, {})
            available = isinstance(status, dict) and status.get("success") is True
            source_counts[source] = {
                "raw_nodes": int(raw["nodes"]) if available and "nodes" in raw else None,
                "raw_edges": int(raw["edges"]) if available and "edges" in raw else None,
                "normalized_nodes": 0,
                "normalized_edges": 0,
            }
    nodes = [merged_nodes[key] for key in sorted(merged_nodes)]
    edges = [merged_edges[key] for key in sorted(merged_edges)]
    unresolved_entry_points = []
    for finding in inferred_entry_points or []:
        path = _normal_path(finding.get("file_path"), repository_root)
        matches = [
            node for node in nodes
            if node.get("type") == "function"
            and node.get("file_path") == path
            and node.get("name") == finding.get("name")
            and node.get("line_number") == finding.get("line_number")
        ]
        if len(matches) != 1:
            unresolved_entry_points.append(dict(finding))
            continue
        matches[0].setdefault("source_facts", []).append({
            "property": "entry_point", "value": True, "source": "Integration",
            "evidence": finding.get("evidence", "Static Python __main__ guard analysis"),
            "confidence": "inferred",
        })
    for node in nodes:
        entry_point_facts = [fact for fact in node.get("source_facts", [])
                             if fact.get("property") == "entry_point"]
        values = {fact.get("value") for fact in entry_point_facts}
        node["entry_point_status"] = (
            "conflict" if True in values and False in values else
            "reported_true" if any(fact.get("value") is True and fact.get("confidence") != "inferred"
                                   for fact in entry_point_facts) else
            "inferred_true" if True in values else
            "reported_false" if False in values else "unknown"
        )
        node.setdefault("source_facts", []).append({
            "property": "entry_point_status",
            "value": node["entry_point_status"],
            "source": "Integration",
            "evidence": "Derived from explicit entry_point facts; absent tool facts remain unknown.",
            "confidence": "derived",
        })
    conflicts = [item for record in [*nodes, *edges] for item in _conflicts(record)]
    graph = {
        "schema_version": SCHEMA_VERSION,
        "metadata": {
            "repository_root": str(repository_root.resolve()), "repository_name": repository_root.resolve().name,
            "analysis_sources": sorted(normalized_sources), "tool_status": dict(tool_status),
            "stage_durations_seconds": dict(stage_durations), "analysis": analysis,
        },
        "nodes": nodes, "edges": edges,
    }
    report = {
        "schema_version": SCHEMA_VERSION, "tool_status": dict(tool_status), "source_counts": source_counts,
        "normalized_counts": {
            "nodes": sum(item["normalized_nodes"] for item in source_counts.values()),
            "edges": sum(item["normalized_edges"] for item in source_counts.values()),
        },
        "shared_counts": {"unique_nodes": len(nodes), "unique_edges": len(edges)},
        "merged_duplicates": {
            "nodes": sum(item["normalized_nodes"] for item in source_counts.values()) - len(nodes),
            "edges": sum(item["normalized_edges"] for item in source_counts.values()) - len(edges),
        },
        "unmatched_records": unmatched, "unmatched_record_count": len(unmatched),
        "invalid_records": invalid, "invalid_record_count": len(invalid),
        "conflicting_facts": conflicts, "conflicting_fact_count": len(conflicts),
        "entry_point_findings": [
            {"node_id": node["id"], "name": node["name"], "file_path": node.get("file_path"), **fact}
            for node in nodes for fact in node.get("source_facts", [])
            if fact.get("property") == "entry_point"
        ],
        "unresolved_entry_points": unresolved_entry_points,
        "unresolved_entry_point_count": len(unresolved_entry_points),
        "entry_point_unknown_count": sum(node["entry_point_status"] == "unknown" for node in nodes),
        "warnings": [],
        "stage_durations_seconds": dict(stage_durations), "shared_graph_saved": False,
        "deduplication_rules": [
            "Node identity uses normalized file path and type, qualified name when available, and declaration line for functions/classes or owning-function line for parameters when available.",
            "Relationships are deduplicated only when canonical source, normalized relationship type, and canonical target all match.",
            "Properties are retained under their producing tool; differing values are listed as conflicts.",
        ],
        "entry_point_detection": "Explicit analyzer facts are retained; Python functions called by module-level __main__ guards are added as inferred facts when a unique graph node matches.",
    }
    for source, status in tool_status.items():
        if not isinstance(status, dict) or status.get("success") is not True:
            report["warnings"].append(f"{source} analysis did not complete successfully")
        elif status.get("normalization_success") is False:
            report["warnings"].append(f"{source} output could not be normalized")
        elif status.get("truncated"):
            report["warnings"].append(f"{source} export is truncated by its configured output limit")
    report["skipped_records"] = []
    report["skipped_record_count"] = 0
    report["record_disposition"] = (
        "No separate skip filter is applied; malformed records and unresolved endpoints are "
        "reported as invalid or unmatched."
    )
    graph["metadata"]["warnings"] = list(report["warnings"])
    graph["metadata"]["errors"] = {
        source: status["error"]
        for source, status in tool_status.items()
        if isinstance(status, dict) and status.get("success") is not True and status.get("error")
    }
    return graph, report


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write JSON through a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(payload, temporary, indent=2, ensure_ascii=False, default=str)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def save_shared_graph(path: Path, graph: Mapping[str, Any]) -> None:
    write_json_atomic(path, graph)


def save_merge_report(path: Path, report: Mapping[str, Any]) -> None:
    write_json_atomic(path, report)

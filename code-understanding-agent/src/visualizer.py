"""Render the loaded code graph as a self-contained interactive HTML page."""

import html
import hashlib
import json
import re
from collections import Counter
from typing import Any, Dict, List

try:
    from pyvis.network import Network
except ImportError:  # pragma: no cover
    Network = None  # type: ignore


_SENSITIVE_PROPERTY = re.compile(
    r"(?:secret|password|passwd|token|api[_-]?key|credential|private[_-]?key|authorization)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{24,})\b"
)
_GROUP_COLORS = {
    "repository": ("#ff886d", "#7a352f"),
    "file": ("#50d6c3", "#1b756a"),
    "function": ("#f3c76a", "#8a6225"),
    "class": ("#91baff", "#3e6097"),
    "variable": ("#d1a0f3", "#77509b"),
    "property": ("#ff99bd", "#8c4a69"),
}


def _safe_properties(properties: Any) -> Any:
    def sanitize(value: Any) -> Any:
        if isinstance(value, dict):
            safe = {}
            for key, nested_value in value.items():
                key = str(key)
                safe[key] = "[REDACTED]" if _SENSITIVE_PROPERTY.search(key) else sanitize(nested_value)
            return safe
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if isinstance(value, str):
            value = _SECRET_VALUE.sub("[REDACTED]", value)
            return value if len(value) <= 1200 else value[:1200] + "... [truncated]"
        return value

    return sanitize(properties)


def build_visualization_data(edges: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Build stable, display-safe node and edge records from CodeGraph rows."""
    nodes: Dict[str, Dict[str, Any]] = {}
    display_edges = []

    for edge_index, edge in enumerate(edges):
        endpoints = []
        for side in ("source", "target"):
            properties = _safe_properties(edge.get(f"{side}_properties"))
            name = str(properties.get("name") or edge.get(f"{side}_name") or "unknown")
            path = str(properties.get("path") or edge.get(f"{side}_path") or "")
            labels = edge.get(f"{side}_labels") or []
            if isinstance(labels, str):
                kind = labels
            else:
                kind = str(labels[0] if labels else properties.get("kind") or "Symbol")
            line = properties.get("line_number")
            identity = "|".join(
                (kind, path, name, str(line or ""), str(properties.get("occurrence_index", "")))
            )
            node_id = "node-" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
            node = nodes.setdefault(
                node_id,
                {
                    "id": node_id,
                    "name": name,
                    "path": path,
                    "kind": kind,
                    "line_number": line,
                    "properties": properties,
                },
            )
            endpoints.append(node["id"])

        relation = str(edge.get("relation") or "RELATED").upper()
        relation_properties = _safe_properties(edge.get("relationship_properties"))
        display_edges.append(
            {
                "id": f"edge-{edge_index}",
                "from": endpoints[0],
                "to": endpoints[1],
                "relation": relation,
                "properties": relation_properties,
            }
        )

    return {"nodes": list(nodes.values()), "edges": display_edges}


def _script_json(value: Any) -> str:
    return (
        json.dumps(value, ensure_ascii=False, default=str)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def render_diagram_visualization(
    edges: List[Dict[str, Any]],
    title: str,
    repository: str,
    total_edges: int,
) -> str:
    """Render a self-contained, detailed CodeGraphContext graph page."""
    graph_data = build_visualization_data(edges)
    nodes = graph_data["nodes"]
    display_edges = graph_data["edges"]
    degrees = Counter()
    relations = Counter(edge["relation"] for edge in display_edges)
    for edge in display_edges:
        degrees[edge["from"]] += 1
        degrees[edge["to"]] += 1

    network = Network(
        height="100vh",
        width="100%",
        directed=True,
        bgcolor="#0b1115",
        font_color="#e6f0ef",
        cdn_resources="in_line",
        heading="",
    )
    node_details = {}
    edge_details = {}
    for node in nodes:
        kind = node["kind"].casefold()
        color, border = _GROUP_COLORS.get(kind, ("#91aab5", "#435963"))
        node_id = node["id"]
        node_details[node_id] = node
        network.add_node(
            node_id,
            label=node["name"],
            title=html.escape(f"{node['kind']} · {node['path']}"),
            color={"background": color, "border": border, "highlight": {"background": "#ffffff", "border": color}},
            borderWidth=1,
            size=16 + min(degrees[node_id], 10),
            font={"color": "#f4f7f7", "face": "Segoe UI, sans-serif", "size": 13},
        )
    for edge in display_edges:
        edge_id = edge["id"]
        edge_details[edge_id] = edge
        network.add_edge(
            edge["from"],
            edge["to"],
            id=edge_id,
            arrows="to",
            label=edge["relation"],
            title=html.escape(edge["relation"]),
            color={"color": "#53636b", "highlight": "#66dbc8", "hover": "#f3c76a"},
            font={"color": "#aab8bd", "size": 10, "strokeWidth": 0},
        )

    network.set_options(
        json.dumps(
            {
                "nodes": {"shape": "dot", "borderWidth": 1, "shadow": {"enabled": True, "color": "#000000", "size": 9, "x": 0, "y": 3}},
                "edges": {"smooth": {"type": "dynamic"}, "selectionWidth": 2},
                "physics": {
                    "stabilization": {"iterations": 180},
                    "barnesHut": {"gravitationalConstant": -5000, "springLength": 150},
                },
                "interaction": {"hover": True, "navigationButtons": True, "keyboard": True, "multiselect": True},
            }
        )
    )

    html_doc = network.generate_html(notebook=False)
    counts = Counter(node["kind"] for node in nodes)
    relation_summary = ", ".join(
        f"{name}: {count}" for name, count in relations.most_common(5)
    ) or "No relationships in this graph"
    hidden_count = max(0, total_edges - len(display_edges))
    status = (
        f"Showing {len(display_edges):,} of {total_edges:,} relationships"
        if hidden_count
        else f"{len(display_edges):,} relationships"
    )
    counts_text = " · ".join(f"{kind}: {count}" for kind, count in counts.most_common(5))
    safe_title = html.escape(title)
    safe_repository = html.escape(repository)
    safe_status = html.escape(status)
    safe_relation_summary = html.escape(relation_summary)
    node_json = _script_json(node_details)
    edge_json = _script_json(edge_details)

    styles = """
<style>
:root{color-scheme:dark;--bg:#0b1115;--panel:#121c22;--panel-2:#18252c;--line:#293940;--text:#edf4f3;--muted:#99aaaf;--mint:#66dbc8;--amber:#f3c76a;--coral:#ff886d}
*{box-sizing:border-box}html,body{height:100%;margin:0;background:var(--bg);color:var(--text);font:14px "Segoe UI",sans-serif;letter-spacing:0}
body{overflow:hidden;background-image:linear-gradient(rgba(125,158,165,.035) 1px,transparent 1px),linear-gradient(90deg,rgba(125,158,165,.035) 1px,transparent 1px);background-size:28px 28px}
.topbar{height:68px;position:fixed;z-index:10;inset:0 0 auto;display:flex;align-items:center;gap:18px;padding:0 22px;background:rgba(11,17,21,.94);border-bottom:1px solid var(--line);backdrop-filter:blur(12px)}
.brand-mark{width:10px;height:28px;border-radius:2px;background:linear-gradient(180deg,var(--mint),var(--amber));flex:none}.brand{min-width:190px}.brand h1{font-size:17px;line-height:1.2;margin:0;font-weight:650}.brand p{margin:4px 0 0;color:var(--muted);font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:300px}
.status{color:var(--muted);font-size:12px;white-space:nowrap}.search{margin-left:auto;display:flex;gap:8px;align-items:center}.search input{width:min(270px,28vw);height:36px;background:var(--panel);border:1px solid var(--line);border-radius:5px;color:var(--text);padding:0 11px;outline:none}.search input:focus{border-color:var(--mint)}button{height:36px;border:1px solid var(--line);border-radius:5px;background:var(--panel-2);color:var(--text);padding:0 11px;cursor:pointer}button:hover{border-color:var(--mint);color:var(--mint)}
#mynetwork{position:fixed!important;inset:68px 370px 0 0;width:auto!important;height:auto!important;background-color:transparent!important;background-image:radial-gradient(rgba(102,219,200,.14) .7px,transparent .7px);background-size:22px 22px}
.card{height:100vh;margin:0!important;border:0!important;background:transparent!important;box-shadow:none!important}.card-body{padding:0!important;background:transparent!important}#config{display:none!important}
.inspector{position:fixed;z-index:5;right:16px;top:84px;bottom:16px;width:338px;overflow:auto;background:rgba(18,28,34,.97);border:1px solid var(--line);border-radius:7px;padding:17px 16px;box-shadow:0 14px 40px rgba(0,0,0,.26)}
.eyebrow{color:var(--mint);font-size:10px;text-transform:uppercase;letter-spacing:1px;font-weight:700}.inspector h2{font-size:17px;line-height:1.35;margin:8px 0 5px;overflow-wrap:anywhere}.muted{color:var(--muted);line-height:1.5;overflow-wrap:anywhere}.stats{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:16px 0}.stat{padding:10px;background:var(--panel-2);border:1px solid var(--line);border-radius:5px}.stat strong{display:block;font-size:18px;color:var(--text)}.stat span{font-size:10px;color:var(--muted);text-transform:uppercase}
.section-title{font-size:11px;text-transform:uppercase;color:var(--muted);margin:18px 0 8px}.legend{display:flex;flex-wrap:wrap;gap:7px}.chip{border:1px solid var(--line);border-radius:4px;padding:5px 7px;color:var(--muted);font-size:11px}.chip i{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px}.property{padding:9px 0;border-top:1px solid var(--line)}.property dt{color:var(--mint);font-size:11px;margin-bottom:4px;overflow-wrap:anywhere}.property dd{margin:0;color:#d9e2e2;line-height:1.45;overflow-wrap:anywhere;white-space:pre-wrap}.property dd.code{font:11px/1.5 Consolas,monospace;color:#c5d4d5;background:#0c1418;padding:8px;border-radius:4px;max-height:190px;overflow:auto}
.notice{padding:9px 10px;background:rgba(243,199,106,.08);border-left:2px solid var(--amber);color:#d6c9a9;font-size:11px;line-height:1.45;margin-top:13px}.empty{font-size:12px;color:var(--muted);line-height:1.55;margin:10px 0}
@media(max-width:850px){.topbar{height:60px;padding:0 12px;gap:10px}.brand{min-width:0;flex:1}.brand p{max-width:45vw}.status{display:none}.search input{width:min(180px,34vw)}#mynetwork{inset:60px 0 260px!important}.inspector{left:10px;right:10px;top:auto;bottom:10px;width:auto;max-height:240px;padding:12px}.stats{display:none}.section-title{margin-top:12px}}
</style>
"""
    header = f"""
<header class="topbar"><span class="brand-mark"></span><div class="brand"><h1>{safe_title}</h1><p>{safe_repository}</p></div>
<span class="status">{safe_status}</span><div class="search"><input id="graph-search" type="search" placeholder="Find a symbol or file" aria-label="Find a symbol or file"><button id="reset-view" type="button">Reset view</button></div></header>
<aside class="inspector" aria-live="polite"><div class="eyebrow" id="detail-kind">Graph overview</div><h2 id="detail-title">Explore the relationships</h2>
<p class="muted" id="detail-path">Select a node to inspect its CodeGraph properties. Select an edge to inspect the relationship.</p>
<div class="stats"><div class="stat"><strong>{len(nodes):,}</strong><span>Connected symbols</span></div><div class="stat"><strong>{len(display_edges):,}</strong><span>Relationships shown</span></div></div>
<div class="section-title">Node types</div><div class="legend">{''.join(f'<span class="chip"><i style="background:{_GROUP_COLORS.get(kind.casefold(), ("#91aab5", "#435963"))[0]}"></i>{html.escape(kind)} · {count}</span>' for kind, count in counts.most_common(8)) or '<span class="empty">No nodes returned</span>'}</div>
<div class="section-title">Relationship types</div><p class="muted" id="relation-summary">{safe_relation_summary}</p>
<div class="notice" id="edge-notice">{html.escape(f"{hidden_count:,} relationships are not displayed because of the --max-edges limit." if hidden_count else "The graph contains only relationships returned by CodeGraphContext for this run.")}</div>
<div id="detail-properties"><p class="empty">Click a graph item to see its details here.</p></div></aside>
"""
    script = f"""
<script>
const nodeDetails={node_json};
const edgeDetails={edge_json};
function escapeHtml(value){{return String(value).replace(/[&<>\"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',"'":'&#39;'}}[c]));}}
function showProperties(properties){{
 const target=document.getElementById('detail-properties');
 const entries=Object.entries(properties||{{}});
 if(!entries.length){{target.innerHTML='<p class="empty">CodeGraph returned no additional properties for this item.</p>';return;}}
 target.innerHTML=entries.map(([key,value])=>{{const formatted=typeof value==='object'?JSON.stringify(value,null,2):String(value);const code=['source','body','content'].includes(key.toLowerCase())?' code':'';return '<dl class="property"><dt>'+escapeHtml(key)+'</dt><dd class="'+code.trim()+'">'+escapeHtml(formatted)+'</dd></dl>';}}).join('');
}}
function showNode(nodeId){{const item=nodeDetails[nodeId];if(!item)return;document.getElementById('detail-kind').textContent=item.kind;document.getElementById('detail-title').textContent=item.name;document.getElementById('detail-path').textContent=item.path||'Repository-level symbol';showProperties(item.properties);}}
function showEdge(edgeId){{const item=edgeDetails[edgeId];if(!item)return;const from=nodeDetails[item.from],to=nodeDetails[item.to];document.getElementById('detail-kind').textContent='Relationship';document.getElementById('detail-title').textContent=item.relation;document.getElementById('detail-path').textContent=(from?from.name:'?')+'  →  '+(to?to.name:'?');showProperties(item.properties);}}
network.on('click',params=>{{if(params.nodes.length)showNode(params.nodes[0]);else if(params.edges.length)showEdge(params.edges[0]);}});
document.getElementById('reset-view').addEventListener('click',()=>network.fit({{animation:{{duration:350}}}}));
document.getElementById('graph-search').addEventListener('keydown',event=>{{if(event.key!=='Enter')return;const query=event.target.value.trim().toLowerCase();const match=Object.values(nodeDetails).find(item=>(item.name+' '+item.path+' '+item.kind).toLowerCase().includes(query));if(match){{network.selectNodes([match.id]);network.focus(match.id,{{scale:1.15,animation:{{duration:350}}}});showNode(match.id);}}}});
</script>
"""
    html_doc = html_doc.replace("</head>", styles + "</head>", 1)
    html_doc = re.sub(r"<body[^>]*>", lambda match: match.group(0) + header, html_doc, count=1)
    return html_doc.replace("</body>", script + "</body>", 1)


def render_shared_graph_visualization(shared_graph: Dict[str, Any]) -> str:
    """Render the canonical shared graph while retaining provenance in node and edge details."""
    if shared_graph.get("schema_version") != "1.0":
        raise ValueError("Unsupported shared graph schema version")

    nodes = []
    for record in shared_graph.get("nodes", []):
        properties = record.get("properties", {})
        graphify_properties = properties.get("Graphify", {}) if isinstance(properties, dict) else {}
        nodes.append({
            "id": record["id"],
            "label": record.get("name") or record["id"],
            "source_file": record.get("file_path") or "",
            "source_location": f"L{record['line_number']}" if record.get("line_number") else "",
            "community": graphify_properties.get("community", "unassigned"),
            "_callable": record.get("type") == "function",
            "_callable_class": record.get("type") == "class",
            "_sources": record.get("sources", []),
            "_entry_point_status": record.get("entry_point_status", "unknown"),
            "_properties": properties,
            "_source_facts": record.get("source_facts", []),
        })

    edges = [
        {
            "source": record["source"],
            "target": record["target"],
            "relation": record.get("type", "RELATED"),
            "_sources": record.get("sources", []),
            "_properties": record.get("properties", {}),
            "_source_facts": record.get("source_facts", []),
        }
        for record in shared_graph.get("edges", [])
    ]
    rendered = render_visualization({"directed": True, "nodes": nodes, "links": edges})
    if edges:
        return rendered

    metadata = shared_graph.get("metadata", {})
    legacy_analysis = metadata.get("legacy_analysis", {}) if isinstance(metadata, dict) else {}
    message = None
    if isinstance(legacy_analysis, dict):
        message = legacy_analysis.get("empty_reason") or legacy_analysis.get("analysis_note")
    if not message:
        tool_status = metadata.get("tool_status", {}) if isinstance(metadata, dict) else {}
        failed_tools = [
            name for name, status in tool_status.items()
            if isinstance(status, dict) and status.get("state") in {"failed", "error"}
        ] if isinstance(tool_status, dict) else []
        if failed_tools:
            message = "No relationship edges were generated. Analyzer failures: " + ", ".join(
                failed_tools
            )
        else:
            message = (
                "No relationship edges were generated. Check analyzer capabilities and "
                "per-file statuses for this analysis."
            )
    notice = (
        '<div style="position:fixed;top:64px;left:16px;z-index:10;padding:10px 14px;'
        'background:#fff3cd;border:1px solid #d6b656;border-radius:4px;color:#3b3215">'
        + html.escape(str(message))
        + "</div>"
    )
    return rendered.replace("</body>", notice + "</body>", 1)


def render_visualization(graph_data: Dict[str, Any]) -> str:
    """Build an interactive graph page from Graphify's raw nodes and links."""
    network = Network(
        height="calc(100vh - 64px)",
        width="100%",
        directed=graph_data.get("directed", True),
        bgcolor="#f5f7f4",
        font_color="#263238",
        select_menu=True,
        filter_menu=True,
        cdn_resources="in_line",
        heading="Code Knowledge Graph",
    )

    groups = {
        "class": {"color": {"background": "#f1c75b", "border": "#9a6b00"}},
        "function": {"color": {"background": "#63b6a5", "border": "#237868"}},
        "symbol": {"color": {"background": "#83a9d1", "border": "#456b91"}},
        "external": {"color": {"background": "#e28743", "border": "#b34700"}},
    }

    for node in graph_data.get("nodes", []):
        props = node.get("_properties", {})
        is_external = bool(
            props.get("LegacyDependencyResolver", {}).get("external")
            or props.get("external")
        )
        is_class = node.get("_callable_class", False)
        is_function = node.get("_callable", False) and not is_class
        group = "external" if is_external else "class" if is_class else "function" if is_function else "symbol"
        label = str(node.get("label", node.get("id", "")))
        ext_tag = " [External]" if is_external else ""
        details = "<br>".join(
            html.escape(value)
            for value in (
                f"Type: {group}{ext_tag}",
                f"External: {'Yes' if is_external else 'No'}",
                f"File: {node.get('source_file', 'unknown')}",
                f"Location: {node.get('source_location', '')}",
                f"Community: {node.get('community', 'unassigned')}",
                f"Sources: {', '.join(node.get('_sources', []))}" if node.get("_sources") else "",
                f"Entry point: {node.get('_entry_point_status')}"
                if node.get("_entry_point_status") not in (None, "unknown") else "",
                "Properties: " + json.dumps(_safe_properties(node.get("_properties", {})), default=str)[:1500]
                if node.get("_properties") else "",
                "Facts: " + json.dumps(_safe_properties(node.get("_source_facts", [])), default=str)[:1500]
                if node.get("_source_facts") else "",
            )
            if value
        )
        network.add_node(
            node["id"],
            label=label,
            title=f"<b>{html.escape(label)}</b><br>{details}",
            group=group,
        )

    for edge in graph_data.get("links", []):
        relation = str(edge.get("relation", "related"))
        title = "<br>".join(
            html.escape(value)
            for value in (
                f"Relation: {relation}",
                f"File: {edge.get('source_file', 'unknown')}",
                f"Location: {edge.get('source_location', '')}",
                f"Sources: {', '.join(edge.get('_sources', []))}" if edge.get("_sources") else "",
                "Properties: " + json.dumps(_safe_properties(edge.get("_properties", {})), default=str)[:1500]
                if edge.get("_properties") else "",
                "Facts: " + json.dumps(_safe_properties(edge.get("_source_facts", [])), default=str)[:1500]
                if edge.get("_source_facts") else "",
            )
            if value
        )
        network.add_edge(
            edge["source"],
            edge["target"],
            label=relation,
            title=title,
            arrows=(
                "to"
                if graph_data.get("directed", False)
                or relation.casefold() in {"call", "calls"}
                else ""
            ),
        )

    options = {
        "groups": groups,
        "nodes": {"font": {"face": "Segoe UI, sans-serif", "size": 14}, "borderWidth": 1},
        "edges": {
            "color": {"color": "#89939a", "highlight": "#d05a3a"},
            "font": {"size": 10, "strokeWidth": 3, "strokeColor": "#f5f7f4"},
            "smooth": {"type": "dynamic"},
        },
        "physics": {
            "enabled": True,
            "stabilization": {"iterations": 180},
            "barnesHut": {"gravitationalConstant": -4200, "springLength": 135},
        },
        "interaction": {"hover": True, "navigationButtons": True, "keyboard": True},
    }
    network.set_options(json.dumps(options))

    return network.generate_html(notebook=False)
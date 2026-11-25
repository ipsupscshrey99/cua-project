"""Run existing analyzers against a confirmed scope and emit scoped artifacts."""

import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .codegraph_client import analyze_repository
from .language_detector import (
    BINARY_EXTENSIONS,
    IGNORED_DIRECTORIES,
    detect_repository_languages,
)
from .repository_discovery import SOURCE_SUFFIXES
from .shared_graph import save_merge_report, write_json_atomic


ProgressCallback = Callable[[str, str, Dict[str, Any]], None]
MAX_REFERENCE_FILES = 20_000
MAX_REFERENCE_FILE_BYTES = 1_000_000
MAX_INCOMING_REFERENCES = 500
IMPORT_PATTERNS = (
    re.compile(r"^\s*import\s+(?:static\s+)?([\w.$*]+)", re.MULTILINE),
    re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.MULTILINE),
    re.compile(r"^\s*(?:import|export)\s+(?:[\w*{},\s]+\s+from\s+)?['\"]([^'\"]+)['\"]", re.MULTILINE),
)
DECLARATION_PATTERN = re.compile(
    r"^\s*(?:public\s+|protected\s+|private\s+|abstract\s+|final\s+|static\s+)*"
    r"(?:class|interface|enum|record|struct|trait)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)


def _report_progress(callback: Optional[ProgressCallback], stage: str, state: str,
                     **details: Any) -> None:
    if callback:
        callback(stage, state, details)


def _source_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames
            if name.casefold() not in IGNORED_DIRECTORIES
            and not (current / name).is_symlink()
        ]
        for filename in filenames:
            path = current / filename
            suffix = path.suffix.casefold()
            if suffix in SOURCE_SUFFIXES and suffix not in BINARY_EXTENSIONS:
                yield path


def _selected_source_files(scope: Path) -> List[Path]:
    if scope.is_file():
        return [scope]
    return sorted(_source_files(scope), key=lambda path: str(path).casefold())


def _read_text(path: Path) -> Optional[str]:
    try:
        if path.stat().st_size > MAX_REFERENCE_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _imports(content: str) -> List[Tuple[str, int]]:
    found: Dict[Tuple[str, int], None] = {}
    for pattern in IMPORT_PATTERNS:
        for match in pattern.finditer(content):
            imported = next((value for value in match.groups() if value), "")
            if imported:
                found[(imported, _line_number(content, match.start()))] = None
    return sorted(found)


def _resolve_import(import_name: str, file_index: Dict[str, Path]) -> Optional[Path]:
    clean = import_name.strip().strip("\"'")
    if clean.startswith((".", "/")) or "://" in clean:
        return None
    dotted = clean.replace(".", "/")
    candidates = [dotted]
    if not clean.endswith(("*",)):
        candidates.extend((dotted + ".java", dotted + ".py", dotted + ".ts", dotted + ".js"))
    else:
        candidates.append(dotted[:-1].rstrip("/"))
    for candidate in candidates:
        normalized = candidate.casefold().replace("\\", "/").lstrip("/")
        if normalized in file_index:
            return file_index[normalized]
        suffix = "/" + normalized
        matching = [path for key, path in file_index.items() if key.endswith(suffix)]
        if len(matching) == 1:
            return matching[0]
    return None


def _cross_references(repository_root: Path, scope_root: Path, selected_files: List[Path]
                      ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Resolve direct imports and search selected type names outside the scope."""
    file_index: Dict[str, Path] = {}
    repository_files = []
    truncated = False
    for index, path in enumerate(_source_files(repository_root)):
        if index >= MAX_REFERENCE_FILES:
            truncated = True
            break
        relative = path.relative_to(repository_root).as_posix()
        file_index[relative.casefold()] = path
        repository_files.append(path)

    selected_set = {path.resolve() for path in selected_files}
    external_outgoing: List[Dict[str, Any]] = []
    declarations: Set[str] = set()
    declaration_files: Dict[str, Set[str]] = {}
    evidence: List[Dict[str, Any]] = []
    for path in selected_files:
        content = _read_text(path)
        if content is None:
            continue
        relative = path.relative_to(repository_root).as_posix()
        for name in DECLARATION_PATTERN.findall(content):
            declarations.add(name)
            declaration_files.setdefault(name, set()).add(relative)
        for imported, line in _imports(content):
            target = _resolve_import(imported, file_index)
            target_relative = target.relative_to(repository_root).as_posix() if target else None
            external = target is not None and target.resolve() not in selected_set
            item = {
                "source_file": relative,
                "source_line": line,
                "symbol": imported,
                "reference_type": "import",
                "target_file": target_relative,
                "resolution_status": "resolved" if target else "unresolved",
                "boundary": "outgoing" if external else ("internal" if target else "unresolved"),
                "evidence": content.splitlines()[line - 1].strip()[:500] if content.splitlines() else "",
            }
            if external or target is None:
                external_outgoing.append(item)
            evidence.append(item)

    incoming: List[Dict[str, Any]] = []
    if declarations:
        alternatives = "|".join(re.escape(name) for name in sorted(declarations, key=len, reverse=True)[:150])
        token_pattern = re.compile(rf"\b({alternatives})\b") if alternatives else None
        if token_pattern:
            for path in repository_files:
                if path.resolve() in selected_set:
                    continue
                content = _read_text(path)
                if content is None:
                    continue
                for line_number, line in enumerate(content.splitlines(), start=1):
                    for match in token_pattern.finditer(line):
                        target_candidates = sorted(declaration_files[match.group(1)])
                        incoming.append({
                            "source_file": path.relative_to(repository_root).as_posix(),
                            "source_line": line_number,
                            "symbol": match.group(1),
                            "reference_type": "textual_symbol_reference",
                            "target_file": target_candidates[0] if len(target_candidates) == 1 else None,
                            "target_candidates": target_candidates,
                            "resolution_status": "candidate",
                            "boundary": "incoming",
                            "evidence": line.strip()[:500],
                        })
                        if len(incoming) >= MAX_INCOMING_REFERENCES:
                            break
                    if len(incoming) >= MAX_INCOMING_REFERENCES:
                        break
                if len(incoming) >= MAX_INCOMING_REFERENCES:
                    break

    return {
        "outgoing": external_outgoing,
        "incoming": incoming,
        "indexed_source_file_count": len(repository_files),
        "incoming_search_scope": "source files in repository, names of declared selected-scope types only",
        "incoming_search_truncated": len(incoming) >= MAX_INCOMING_REFERENCES,
        "file_index_truncated": truncated,
        "limitations": [
            "Incoming references are text matches for selected type names; they are candidates, not compiler-resolved references."
        ],
    }, evidence


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def run_scoped_analysis(
    repository_root: Path,
    scope: Path,
    output_dir: Path,
    routing_policy: str = "selective",
    cgc_timeout: int = 7200,
    lsp_enabled: bool = False,
    lsp_servers: Optional[Dict[str, str]] = None,
    lsp_timeout: float = 30.0,
    progress: Optional[ProgressCallback] = None,
) -> Dict[str, Any]:
    """Analyze only a user-confirmed directory/file and create module-specific outputs."""
    started = time.monotonic()
    started_at = datetime.now(timezone.utc).isoformat()
    _report_progress(progress, "scope_validation", "running")
    repository_root = repository_root.expanduser().resolve(strict=True)
    scope = scope.expanduser().resolve(strict=True)
    if not repository_root.is_dir():
        raise ValueError(f"Repository path is not a directory: {repository_root}")
    try:
        relative_scope = scope.relative_to(repository_root)
    except ValueError as error:
        raise ValueError("Selected analysis scope must be inside the repository.") from error
    if not scope.is_dir() and not (scope.is_file() and scope.suffix.casefold() in SOURCE_SUFFIXES):
        raise ValueError("Select a repository folder or a supported source-code file.")

    selected_files = _selected_source_files(scope)
    if not selected_files:
        raise ValueError(f"No supported source files were found in selected scope: {relative_scope}")
    _report_progress(progress, "scope_validation", "completed",
                     selected_path=relative_scope.as_posix(), file_count=len(selected_files))

    analysis_root = scope
    staging: Optional[tempfile.TemporaryDirectory[str]] = None
    if scope.is_file():
        staging = tempfile.TemporaryDirectory(prefix="code-understanding-file-scope-")
        analysis_root = Path(staging.name) / "scope"
        analysis_root.mkdir()
        staged_file = analysis_root / scope.name
        shutil.copyfile(scope, staged_file)
        selected_files = [staged_file]

    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    _report_progress(progress, "language_detection", "running")
    languages = detect_repository_languages(analysis_root)
    _report_progress(progress, "language_detection", "completed",
                     languages={key: item.file_count for key, item in languages.languages.items()})
    _report_progress(progress, "capability_routing", "running")
    report_path = output_dir / "merge_report.json"
    try:
        analyze_repository(
            repository=analysis_root,
            output_dir=output_dir,
            routing_policy=routing_policy,
            lsp_enabled=lsp_enabled,
            lsp_servers=lsp_servers,
            lsp_timeout=lsp_timeout,
            cgc_timeout=cgc_timeout,
            execution_callbacks={
                "on_start": lambda tool: _report_progress(
                    progress, "analyzer_execution", "running", tool=tool
                ),
                "on_finish": lambda tool, success: _report_progress(
                    progress, "analyzer_execution", "completed" if success else "failed",
                    tool=tool, success=success,
                ),
            },
        )
        try:
            initial_report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            initial_report = {}
        try:
            initial_manifest = json.loads(
                (output_dir / "analysis_manifest.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            initial_manifest = {}
        initial_plan = initial_manifest.get("routing_plan", {})
        _report_progress(
            progress,
            "capability_routing",
            "completed",
            selected_analyzers=initial_plan.get("selected_analyzers", []),
            reasons=initial_plan.get("reasons", {}),
        )
        initial_status = initial_report.get("tool_status", {})
        has_success = any(
            isinstance(item, dict) and item.get("success") is True and not item.get("skipped")
            for item in initial_status.values()
        )
        cgc_failure = initial_status.get("CodeGraphContext", {})
        if (
            not has_success
            and isinstance(cgc_failure, dict)
            and cgc_failure.get("success") is False
            and cgc_failure.get("unavailable") is not True
        ):
            _report_progress(progress, "analyzer_fallback", "running",
                             reason="CodeGraphContext failed; trying the registered Graphify fallback.")
            analyze_repository(
                repository=analysis_root,
                output_dir=output_dir,
                routing_policy="graphify_only",
                cgc_timeout=cgc_timeout,
                execution_callbacks={
                    "on_start": lambda tool: _report_progress(
                        progress, "analyzer_execution", "running", tool=tool, fallback=True
                    ),
                    "on_finish": lambda tool, success: _report_progress(
                        progress, "analyzer_execution", "completed" if success else "failed",
                        tool=tool, success=success, fallback=True,
                    ),
                },
            )
            retry_report = json.loads(report_path.read_text(encoding="utf-8"))
            retry_report.setdefault("tool_status", {})["CodeGraphContext"] = cgc_failure
            retry_report.setdefault("warnings", []).append(
                "CodeGraphContext failed; Graphify fallback was attempted. Java analysis coverage may be experimental."
            )
            save_merge_report(report_path, retry_report)
            retry_manifest_path = output_dir / "analysis_manifest.json"
            retry_manifest = json.loads(retry_manifest_path.read_text(encoding="utf-8"))
            retry_manifest.setdefault("tool_status", {})["CodeGraphContext"] = cgc_failure
            retry_manifest.setdefault("fallbacks", []).append({
                "tool": "Graphify",
                "reason": cgc_failure.get("error", "CodeGraphContext was unavailable"),
                "experimental_languages": list(languages.languages),
            })
            write_json_atomic(retry_manifest_path, retry_manifest)
            _report_progress(progress, "analyzer_fallback", "completed",
                             tool_status=retry_report["tool_status"].get("Graphify"))
    finally:
        if staging:
            staging.cleanup()

    _report_progress(progress, "cross_boundary_references", "running")
    dependency_data, evidence = _cross_references(repository_root, scope, _selected_source_files(scope))
    _report_progress(progress, "cross_boundary_references", "completed",
                     outgoing=len(dependency_data["outgoing"]),
                     incoming=len(dependency_data["incoming"]))
    _report_progress(progress, "artifact_generation", "running")
    try:
        shared_graph = json.loads((output_dir / "shared_graph.json").read_text(encoding="utf-8"))
        merge_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Analysis did not produce valid graph artifacts: {error}") from error

    nodes = shared_graph.get("nodes", [])
    edges = shared_graph.get("edges", [])
    scope_prefix = relative_scope.as_posix().rstrip("/")
    if scope.is_file():
        scope_prefix = relative_scope.parent.as_posix()
    symbol_records = [
        {
            "id": node.get("id"),
            "name": node.get("name"),
            "type": node.get("type"),
            "file_path": node.get("file_path"),
            "line_number": node.get("line_number"),
            "qualified_name": node.get("qualified_name"),
            "sources": node.get("sources", []),
        }
        for node in nodes
    ]
    internal_edges = []
    call_edges = []
    for edge in edges:
        source = next((node for node in nodes if node.get("id") == edge.get("source")), {})
        target = next((node for node in nodes if node.get("id") == edge.get("target")), {})
        source_file, target_file = source.get("file_path"), target.get("file_path")
        (internal_edges if source_file and target_file else dependency_data["outgoing"]).append(edge)
        if str(edge.get("type", "")).casefold() in {"calls", "call"}:
            call_edges.append(edge)

    manifest = json.loads((output_dir / "analysis_manifest.json").read_text(encoding="utf-8"))
    tool_status = merge_report.get("tool_status", {})
    failed_tools = {
        name: status.get("error") or status.get("reason")
        for name, status in tool_status.items()
        if isinstance(status, dict) and status.get("success") is False
    }
    successful_tools = [
        name for name, status in tool_status.items()
        if isinstance(status, dict) and status.get("success") is True
        and not status.get("skipped")
    ]
    status = "partial" if successful_tools and failed_tools else "success" if successful_tools else "failed"
    manifest.update({
        "repository": str(repository_root),
        "repository_name": repository_root.name,
        "selected_module": scope.name,
        "selected_path": relative_scope.as_posix(),
        "scope": {
            "path": relative_scope.as_posix(),
            "type": "file" if scope.is_file() else "directory",
            "source_files": len(_selected_source_files(scope)),
            "analyzed_file_count": len(_selected_source_files(scope)),
            "skipped_file_count": max(
                0, dependency_data["indexed_source_file_count"] - len(_selected_source_files(scope))
            ),
            "selection_restricted": True,
            "external_dependency_search": "targeted imports and selected type-name references",
        },
        "analysis_started_at": started_at,
        "analysis_duration_seconds": round(time.monotonic() - started, 3),
        "analysis_status": status,
        "selected_tools": successful_tools,
        "tool_errors": failed_tools,
        "detected_languages": languages.to_dict(),
        "cross_boundary_reference_search": {
            "indexed_source_file_count": dependency_data["indexed_source_file_count"],
            "incoming_search_truncated": dependency_data["incoming_search_truncated"],
            "file_index_truncated": dependency_data["file_index_truncated"],
        },
    })
    manifest["artifacts"] = {
        **manifest.get("artifacts", {}),
        "graph": str(output_dir / "graph.json"),
        "dependency_graph": str(output_dir / "dependency_graph.json"),
        "call_graph": str(output_dir / "call_graph.json"),
        "symbols": str(output_dir / "symbols.json"),
        "external_dependencies": str(output_dir / "external_dependencies.json"),
        "internal_dependencies": str(output_dir / "internal_dependencies.json"),
        "language_analysis": str(output_dir / "language_analysis.json"),
        "evidence": str(output_dir / "evidence.json"),
        "report": str(output_dir / "CGC_REPORT.md"),
    }

    _write_json(output_dir / "graph.json", shared_graph)
    _write_json(output_dir / "dependency_graph.json", {
        "internal": internal_edges,
        "outgoing_external": dependency_data["outgoing"],
        "incoming_external": dependency_data["incoming"],
        "unresolved": [
            item for item in dependency_data["outgoing"]
            if item.get("resolution_status") == "unresolved"
        ],
        "limitations": dependency_data["limitations"],
    })
    _write_json(output_dir / "call_graph.json", {"edges": call_edges})
    _write_json(output_dir / "symbols.json", {"symbols": symbol_records})
    _write_json(output_dir / "external_dependencies.json", dependency_data)
    _write_json(output_dir / "internal_dependencies.json", {"edges": internal_edges})
    _write_json(output_dir / "language_analysis.json", {
        "scope": relative_scope.as_posix(),
        "languages": languages.to_dict(),
    })
    _write_json(output_dir / "evidence.json", {
        "imports": evidence,
        "graph_edges": [
            {
                "id": edge.get("id"),
                "type": edge.get("type"),
                "source": edge.get("source"),
                "target": edge.get("target"),
                "sources": edge.get("sources", []),
                "source_facts": edge.get("source_facts", []),
            }
            for edge in edges
        ],
    })

    classes = [item for item in symbol_records if item.get("type") == "class"]
    functions = [item for item in symbol_records if item.get("type") in {"function", "method"}]
    report_lines = [
        f"# Analysis report: {scope.name}",
        "",
        f"- Repository: `{repository_root.name}`",
        f"- Selected path: `{relative_scope.as_posix()}`",
        f"- Analysis status: **{status}**",
        f"- Analyzed source files: {len(_selected_source_files(scope))}",
        f"- Languages: {', '.join(languages.languages) or 'none detected'}",
        f"- Selected tools: {', '.join(successful_tools) or 'none'}",
        "",
        "## Graph summary",
        "",
        f"- Symbols: {len(symbol_records)}",
        f"- Relationships: {len(edges)}",
        f"- Calls: {len(call_edges)}",
        f"- Internal dependencies: {len(internal_edges)}",
        f"- Outgoing external references: {len(dependency_data['outgoing'])}",
        f"- Incoming external candidates: {len(dependency_data['incoming'])}",
        "",
        "## Main classes",
        "",
    ]
    report_lines.extend(
        f"- `{item.get('name')}` — `{item.get('file_path')}`"
        + (f":{item.get('line_number')}" if item.get("line_number") else "")
        for item in classes[:100]
    )
    report_lines.extend(["", "## Main functions and methods", ""])
    report_lines.extend(
        f"- `{item.get('name')}` — `{item.get('file_path')}`"
        + (f":{item.get('line_number')}" if item.get("line_number") else "")
        for item in functions[:100]
    )
    report_lines.extend(["", "## External reference limitations", ""])
    report_lines.extend(f"- {item}" for item in dependency_data["limitations"])
    if failed_tools:
        report_lines.extend(["", "## Tool errors", ""])
        report_lines.extend(f"- {name}: {error}" for name, error in failed_tools.items())
    (output_dir / "CGC_REPORT.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    _write_json(output_dir / "analysis_manifest.json", manifest)
    _report_progress(progress, "artifact_generation", "completed",
                     artifacts=sorted(manifest["artifacts"]))
    return {
        "status": status,
        "output_dir": str(output_dir),
        "manifest": manifest,
        "merge_report": merge_report,
        "artifacts": manifest["artifacts"],
        "analysis_duration_seconds": manifest["analysis_duration_seconds"],
        "graph": shared_graph,
    }

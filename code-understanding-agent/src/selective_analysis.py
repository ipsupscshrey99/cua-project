"""Run existing analyzers against a confirmed scope and emit scoped artifacts."""

import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

import yaml

from .analysis_cache import AnalysisCache
from .capability_registry import CapabilityRegistry, resolve_language_parser
from .antlr_engine import (
    PARSER_TIMEOUT_SECONDS,
    ParserExecutionResult,
    mapa_jcl_jar_path,
    proleap_jar_path,
    run_legacy_antlr,
)
from .analysis_runtime import AnalysisCancelled, raise_if_cancelled
from .codegraph_client import aggregate_analyzer_execution_status, analyze_repository
from .language_extractors import (
    FileExtractionResult,
    extract_config_or_doc_file,
    extract_sql_file,
    index_sql_definitions,
)
from .legacy_extractors import extract_legacy_file
from .language_support import LEGACY_LANGUAGE_EXTENSIONS, classify_file_language
from .language_detector import (
    BINARY_EXTENSIONS,
    IGNORED_DIRECTORIES,
    detect_repository_languages,
)
from .repository_discovery import SOURCE_SUFFIXES
from .routing_engine import create_routing_plan
from .shared_graph import save_merge_report, write_json_atomic
from .visualizer import render_shared_graph_visualization


LOGGER = logging.getLogger(__name__)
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
COBOL_EXTENSIONS = frozenset(LEGACY_LANGUAGE_EXTENSIONS["cobol"])
COBOL_COPYBOOK_EXTENSIONS = frozenset({".cpy", ".copy", ".copybook", ".cobcopy"})
JCL_EXTENSIONS = frozenset(LEGACY_LANGUAGE_EXTENSIONS["jcl"])
COBOL_PROGRAM_PATTERN = re.compile(
    r"^\s*(?:\d{6}\s*)?PROGRAM-ID\.\s*(?:IS\s+)?['\"]?([A-Z0-9][A-Z0-9_-]*)",
    re.IGNORECASE,
)
COBOL_COPY_PATTERN = re.compile(
    r"^\s*(?:\d{6}\s*)?COPY\s+(?:['\"]([^'\"]+)['\"]|([A-Z0-9][A-Z0-9_-]*))"
    r"(?:\s+(?:IN|OF)\s+([A-Z0-9][A-Z0-9_-]*))?",
    re.IGNORECASE,
)
COBOL_CALL_PATTERN = re.compile(
    r"\bCALL\s+(?:'([^']+)'|\"([^\"]+)\"|([A-Z0-9][A-Z0-9_-]*))",
    re.IGNORECASE,
)
COBOL_PERFORM_PATTERN = re.compile(
    r"\bPERFORM\s+([A-Z0-9][A-Z0-9_-]*)",
    re.IGNORECASE,
)
COBOL_PARAGRAPH_PATTERN = re.compile(
    r"^\s*(?:\d{6}\s*)?([A-Z0-9][A-Z0-9_-]*)\s*(?:SECTION\s*)?\.\s*$",
    re.IGNORECASE,
)
JCL_STATEMENT_PATTERN = re.compile(
    r"^//\s*(?P<name>[A-Z0-9#$@_.-]+)\s+"
    r"(?P<operation>EXEC|PROC|INCLUDE|DD)\b(?P<parameters>.*)$",
    re.IGNORECASE,
)
JCL_CONTROL_PATTERN = re.compile(
    r"^//\s*[A-Z0-9#$@_.-]+\s+(?:JOB|EXEC|PROC|DD|INCLUDE)\b",
    re.IGNORECASE,
)
JCL_PROC_PATTERN = re.compile(
    r"^//(?P<name>[A-Z0-9#$@_.-]+)\s+PROC\b",
    re.IGNORECASE | re.MULTILINE,
)
JCL_PARAMETER_PATTERNS = {
    "pgm": re.compile(r"\bPGM\s*=\s*(?:'([^']+)'|\"([^\"]+)\"|([^,\s]+))", re.IGNORECASE),
    "proc": re.compile(r"\bPROC\s*=\s*(?:'([^']+)'|\"([^\"]+)\"|([^,\s]+))", re.IGNORECASE),
    "member": re.compile(r"\bMEMBER\s*=\s*(?:'([^']+)'|\"([^\"]+)\"|([^,\s]+))", re.IGNORECASE),
    "dataset": re.compile(r"\b(?:DSN|DSNAME)\s*=\s*(?:'([^']+)'|\"([^\"]+)\"|([^,\s]+))", re.IGNORECASE),
}
PL1_INCLUDE_PATTERN = re.compile(
    r"^\s*%?\s*INCLUDE\s+(?:['\"]([^'\"]+)['\"]|([A-Z0-9_$#@.-]+))",
    re.IGNORECASE,
)
PL1_CALL_PATTERN = re.compile(
    r"\bCALL\s+(?:['\"]([^'\"]+)['\"]|([A-Z0-9_$#@.-]+))",
    re.IGNORECASE,
)
PL1_PROCEDURE_PATTERN = re.compile(
    r"^\s*([A-Z0-9_$#@.-]+)\s*:\s*PROC\b",
    re.IGNORECASE | re.MULTILINE,
)
PL1_EXTERNAL_ENTRY_PATTERN = re.compile(
    r"\b(?:DCL|DECLARE)\s+([A-Z0-9_$#@.-]+)\s+EXTERNAL\s+ENTRY\b",
    re.IGNORECASE,
)
HLASM_COPY_PATTERN = re.compile(
    r"^\s*COPY\s+([A-Z0-9_$#@.-]+)\b",
    re.IGNORECASE,
)
HLASM_MACRO_DEFINITION_PATTERN = re.compile(
    r"^\s*([A-Z0-9_$#@.-]+)\s+MACRO\b",
    re.IGNORECASE | re.MULTILINE,
)
REXX_PROCEDURE_PATTERN = re.compile(
    r"^\s*([A-Z0-9_$#@.-]+)\s*:\s*$",
    re.IGNORECASE | re.MULTILINE,
)
REXX_INCLUDE_PATTERN = re.compile(
    r"/\*\s*%\s*INCLUDE\s+"
    r"(?:(?P<library>[A-Z0-9_$#@.-]+)\s*\(\s*(?P<member>[A-Z0-9_$#@.-]+)\s*\)"
    r"|(?P<name>['\"]?[A-Z0-9_$#@./\\-]+['\"]?))\s*\*/",
    re.IGNORECASE,
)
REXX_CALL_PATTERN = re.compile(
    r"\bCALL\s+(?:['\"]([^'\"]+)['\"]|([A-Z0-9_$#@.-]+))",
    re.IGNORECASE,
)
REXX_EXTERNAL_EXEC_PATTERN = re.compile(
    r"\b(?:EXEC|EX)\s+(?:['\"]([^'\"]+)['\"]|([A-Z0-9_$#@.-]+))",
    re.IGNORECASE,
)
REXX_ADDRESS_PATTERN = re.compile(
    r"\bADDRESS\s+[A-Z0-9_$#@.-]+\s+['\"]([^'\"]+)['\"]",
    re.IGNORECASE,
)
JAVA_PACKAGE_PATTERN = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
SQL_EXTENSIONS = frozenset({".sql", ".ddl", ".dml", ".psql", ".tsql", ".plsql"})
CONFIG_DOC_LANGUAGES = frozenset({"yaml", "json", "xml", "markdown"})
SOURCE_IMPORT_EXTENSIONS = (
    ".java", ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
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
        with open(path, "rb") as handle:
            if os.fstat(handle.fileno()).st_size > MAX_REFERENCE_FILE_BYTES:
                return None
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


DYNAMIC_IMPORT_PATTERNS = (
    re.compile(r"\brequire\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"),
    re.compile(r"\bimport\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"),
)
LEGACY_ALL_EXTENSIONS = frozenset().union(*LEGACY_LANGUAGE_EXTENSIONS.values())


def _imports(content: str) -> List[Tuple[str, int]]:
    found: Dict[Tuple[str, int], None] = {}
    for pattern in IMPORT_PATTERNS:
        for match in pattern.finditer(content):
            imported = next((value for value in match.groups() if value), "")
            if imported:
                found[(imported, _line_number(content, match.start()))] = None
    for pattern in DYNAMIC_IMPORT_PATTERNS:
        for match in pattern.finditer(content):
            found[(match.group(1), _line_number(content, match.start()))] = None
    return sorted(found)


EXTERNAL_JAVA_IMPORT_PREFIXES = (
    "java.", "javax.", "jakarta.", "sun.", "com.sun.", "jdk.",
    "org.w3c.", "org.xml.", "org.ietf.", "org.omg.",
    "org.springframework.", "org.slf4j.", "org.apache.commons.", "org.apache.logging.",
    "com.google.", "com.fasterxml.", "io.swagger.", "lombok.",
    "org.junit.", "junit.", "org.mockito.", "org.assertj.",
    "org.hibernate.", "io.micrometer.", "net.bytebuddy.",
    "org.eclipse.", "org.postgresql.", "com.mysql.", "org.mariadb.",
    "org.flywaydb.", "liquibase.",
)
PYTHON_STDLIB_MODULES = frozenset(getattr(sys, "stdlib_module_names", ()))
JS_BUILTIN_MODULES = frozenset({
    "assert", "buffer", "child_process", "cluster", "crypto", "dgram", "dns",
    "events", "fs", "http", "https", "net", "os", "path", "process", "querystring",
    "readline", "stream", "string_decoder", "timers", "tls", "tty", "url", "util",
    "v8", "vm", "zlib",
})


@dataclass
class RepositoryLookupIndex:
    """Single-pass O(N) lookup indexes for fast cross-module reference resolution."""
    by_normalized_path: Dict[str, Path] = field(default_factory=dict)
    by_resolved_path: Dict[str, Path] = field(default_factory=dict)
    by_stem: Dict[str, List[Path]] = field(default_factory=dict)
    by_basename: Dict[str, List[Path]] = field(default_factory=dict)
    by_extension: Dict[str, List[Path]] = field(default_factory=dict)
    by_import_suffix: Dict[str, List[Path]] = field(default_factory=dict)
    package_dirs: Set[str] = field(default_factory=set)
    import_cache: Dict[Tuple[str, Optional[Path]], Tuple[Optional[Path], str]] = field(default_factory=dict)


def _build_repository_lookup_index(
    repository_root: Path,
    repository_files: List[Path],
) -> RepositoryLookupIndex:
    """Build reusable O(1) lookup structures in a single pass over repository files."""
    index = RepositoryLookupIndex()
    seen_stems: Dict[str, Set[Path]] = {}
    seen_basenames: Dict[str, Set[Path]] = {}
    seen_suffixes: Dict[str, Set[Path]] = {}

    for path in repository_files:
        relative = path.relative_to(repository_root).as_posix()
        rel_lower = relative.casefold()
        index.by_normalized_path[rel_lower] = path
        index.by_resolved_path[os.path.normcase(os.path.abspath(path)).casefold()] = path

        suffix = path.suffix.casefold()
        if suffix:
            index.by_extension.setdefault(suffix, []).append(path)

        basename = path.name.casefold()
        if basename not in seen_basenames:
            seen_basenames[basename] = {path}
            index.by_basename[basename] = [path]
        elif path not in seen_basenames[basename]:
            seen_basenames[basename].add(path)
            index.by_basename[basename].append(path)

        stem = path.stem.casefold()
        if stem not in seen_stems:
            seen_stems[stem] = {path}
            index.by_stem[stem] = [path]
        elif path not in seen_stems[stem]:
            seen_stems[stem].add(path)
            index.by_stem[stem].append(path)

        # Populate suffix index for O(1) package/module suffix resolution
        no_ext = rel_lower[:-len(suffix)] if suffix else rel_lower
        for candidate_rel in (rel_lower, no_ext):
            parts = candidate_rel.split("/")
            for start in range(len(parts)):
                sub = "/".join(parts[start:])
                if not sub:
                    continue
                bucket = seen_suffixes.get(sub)
                if bucket is None:
                    seen_suffixes[sub] = {path}
                    index.by_import_suffix[sub] = [path]
                elif path not in bucket:
                    bucket.add(path)
                    index.by_import_suffix[sub].append(path)

        dir_parts = rel_lower.split("/")[:-1]
        for start in range(len(dir_parts)):
            dir_sub = "/".join(dir_parts[start:])
            if dir_sub:
                index.package_dirs.add(dir_sub)

    return index


def _is_external_library_import(clean: str, source_suffix: str = "") -> bool:
    """Return True when an unresolved import clearly refers to standard-library or third-party packages."""
    lower = clean.casefold()
    if lower.startswith(EXTERNAL_JAVA_IMPORT_PREFIXES):
        return True
    top_level = lower.split(".", 1)[0].split("/", 1)[0]
    if source_suffix in {".py", ".pyi"} and top_level in PYTHON_STDLIB_MODULES:
        return True
    if source_suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}:
        if lower.startswith("node:") or top_level in JS_BUILTIN_MODULES:
            return True
        if not clean.startswith((".", "/")) and (clean.startswith("@") or "/" not in clean or "." not in clean):
            return True
    return False


def _resolve_import_detailed(
    import_name: str,
    file_index: Dict[str, Path],
    source_file: Optional[Path] = None,
    lookup_index: Optional[RepositoryLookupIndex] = None,
) -> Tuple[Optional[Path], str]:
    """Resolve an import statement using O(1) lookup indexes and caching.

    Returns (target_path_or_None, status) where status is
    'resolved', 'external_library', or 'unresolved'.
    """
    clean = import_name.strip().strip("\"'")
    if not clean or "://" in clean:
        return None, "unresolved"

    source_suffix = source_file.suffix.casefold() if source_file else ""
    is_relative = clean.startswith(".")
    cache_key: Optional[Tuple[str, Optional[Path]]] = None
    if lookup_index is not None:
        cache_key = (clean.casefold(), source_file.parent if (is_relative and source_file) else None)
        cached = lookup_index.import_cache.get(cache_key)
        if cached is not None:
            return cached

    def _cache_and_return(result: Tuple[Optional[Path], str]) -> Tuple[Optional[Path], str]:
        if lookup_index is not None and cache_key is not None:
            lookup_index.import_cache[cache_key] = result
        return result

    if is_relative and source_file:
        level = len(clean) - len(clean.lstrip("."))
        module = clean[level:].replace(".", "/")
        base = source_file.parent
        for _ in range(max(0, level - 1)):
            base = base.parent
        module_path = base / module
        candidates = [
            Path(str(module_path) + extension).resolve()
            for extension in SOURCE_IMPORT_EXTENSIONS
        ]
        candidates.append((module_path / "__init__.py").resolve())
        candidates.extend(
            (module_path / f"index{extension}").resolve()
            for extension in SOURCE_IMPORT_EXTENSIONS
        )
        exact_paths = (
            lookup_index.by_resolved_path
            if lookup_index is not None
            else {str(path).casefold(): path for path in file_index.values()}
        )
        found = next(
            (exact_paths.get(str(path).casefold()) for path in candidates if str(path).casefold() in exact_paths),
            None,
        )
        return _cache_and_return((found, "resolved" if found else "unresolved"))

    if clean.startswith("/"):
        return _cache_and_return((None, "unresolved"))

    dotted = clean.replace(".", "/")
    is_wildcard = clean.endswith("*")

    if lookup_index is not None:
        if not is_wildcard:
            normalized_dotted = dotted.casefold().replace("\\", "/").lstrip("/")
            # 1. Exact path or suffix match via precomputed O(1) index
            matches = lookup_index.by_import_suffix.get(normalized_dotted)
            if matches:
                source_ext_matches = [
                    p for p in matches if p.suffix.casefold() in SOURCE_IMPORT_EXTENSIONS
                ]
                if len(source_ext_matches) == 1:
                    return _cache_and_return((source_ext_matches[0], "resolved"))
                if len(matches) == 1:
                    return _cache_and_return((matches[0], "resolved"))
            # 2. Static Java import (import static pkg.Class.MEMBER) -> check pkg/Class
            if "." in clean:
                parent_dotted = clean.rsplit(".", 1)[0].replace(".", "/").casefold().lstrip("/")
                parent_matches = lookup_index.by_import_suffix.get(parent_dotted)
                if parent_matches:
                    source_ext_matches = [
                        p for p in parent_matches if p.suffix.casefold() in SOURCE_IMPORT_EXTENSIONS
                    ]
                    if len(source_ext_matches) == 1:
                        return _cache_and_return((source_ext_matches[0], "resolved"))
            # 3. Direct normalized file path (e.g. 'module-a/foo.py')
            exact = lookup_index.by_normalized_path.get(normalized_dotted)
            if exact:
                return _cache_and_return((exact, "resolved"))
        else:
            pkg = dotted[:-1].rstrip("/").casefold().lstrip("/")
            init_matches = lookup_index.by_import_suffix.get(f"{pkg}/__init__")
            if init_matches and len(init_matches) == 1:
                return _cache_and_return((init_matches[0], "resolved"))
            if pkg in lookup_index.package_dirs:
                return _cache_and_return((None, "external_library" if _is_external_library_import(clean, source_suffix) else "unresolved"))

        # 4. External/stdlib classification before any stem fallback
        if _is_external_library_import(clean, source_suffix):
            return _cache_and_return((None, "external_library"))

        # 5. Bounded stem fallback only for single-segment imports (avoid false filename matches on dotted packages)
        if not is_wildcard and "." not in clean:
            leaf = clean.rsplit(".", 1)[-1]
            fallback, _ = _resolve_named_file(
                leaf, file_index, set(SOURCE_IMPORT_EXTENSIONS), lookup_index=lookup_index
            )
            if fallback:
                return _cache_and_return((fallback, "resolved"))
        return _cache_and_return((None, "unresolved"))

    # Fallback path when called directly without lookup_index
    candidates = [dotted]
    if not is_wildcard:
        candidates.extend(dotted + extension for extension in SOURCE_IMPORT_EXTENSIONS)
    else:
        candidates.append(dotted[:-1].rstrip("/"))
    for candidate in candidates:
        normalized = candidate.casefold().replace("\\", "/").lstrip("/")
        if normalized in file_index:
            return file_index[normalized], "resolved"
        suffix = "/" + normalized
        matching = [path for key, path in file_index.items() if key.endswith(suffix)]
        if len(matching) == 1:
            return matching[0], "resolved"
    if _is_external_library_import(clean, source_suffix):
        return None, "external_library"
    if not is_wildcard and clean.count(".") <= 1:
        leaf = clean.rsplit(".", 1)[-1]
        fallback, _ = _resolve_named_file(leaf, file_index, set(SOURCE_IMPORT_EXTENSIONS))
        if fallback:
            return fallback, "resolved"
    return None, "unresolved"


def _resolve_import(
    import_name: str,
    file_index: Dict[str, Path],
    source_file: Optional[Path] = None,
    lookup_index: Optional[RepositoryLookupIndex] = None,
) -> Optional[Path]:
    target, _ = _resolve_import_detailed(import_name, file_index, source_file, lookup_index)
    return target


def _cobol_code_lines(content: str) -> Iterable[Tuple[int, str]]:
    for line_number, line in enumerate(content.splitlines(), start=1):
        if len(line) > 6 and line[6] in {"*", "/"}:
            continue
        code = line.split("*>", 1)[0]
        if code.strip():
            yield line_number, code


def _jcl_statements(content: str) -> Iterable[Tuple[int, str, str]]:
    active: Optional[Tuple[int, str, str]] = None
    for line_number, line in enumerate(content.splitlines(), start=1):
        if line.startswith("//*"):
            continue
        match = JCL_STATEMENT_PATTERN.match(line)
        if match:
            if active:
                yield active
            active = (line_number, match.group("operation").casefold(), match.group("parameters"))
        elif active and line.startswith("//") and re.match(r"^//\s{2,}", line):
            if not JCL_CONTROL_PATTERN.match(line):
                active = (active[0], active[1], active[2] + " " + line[2:].strip())
            else:
                yield active
                active = None
        elif line.startswith("//") and active:
            yield active
            active = None
    if active:
        yield active


def _unique_paths(paths: Iterable[Path]) -> List[Path]:
    unique: Dict[str, Path] = {}
    for path in paths:
        unique[str(path.resolve()).casefold()] = path
    return list(unique.values())


def _resolve_named_file(
    name: str,
    file_index: Dict[str, Path],
    extensions: Optional[Set[str]] = None,
    preferred_paths: Optional[Set[Path]] = None,
    lookup_index: Optional[RepositoryLookupIndex] = None,
) -> Tuple[Optional[Path], List[Path]]:
    clean = name.strip().strip("\"'").rstrip(".").replace("\\", "/")
    if not clean:
        return None, []
    allowed = {extension.casefold() for extension in extensions} if extensions else None
    norm_key = clean.casefold().lstrip("/")
    exact = (
        lookup_index.by_normalized_path.get(norm_key)
        if lookup_index is not None
        else file_index.get(norm_key)
    )
    if exact and (allowed is None or exact.suffix.casefold() in allowed):
        return exact, [exact]

    basename = Path(clean).name.casefold()
    stem = Path(clean).stem.casefold()
    if lookup_index is not None:
        raw_candidates: List[Path] = []
        raw_candidates.extend(lookup_index.by_basename.get(basename, ()))
        raw_candidates.extend(lookup_index.by_stem.get(stem, ()))
        candidates = _unique_paths(
            path for path in raw_candidates
            if allowed is None or path.suffix.casefold() in allowed
        )
    else:
        candidates = _unique_paths(
            path for path in file_index.values()
            if (allowed is None or path.suffix.casefold() in allowed)
            and (path.name.casefold() == basename or path.stem.casefold() == stem)
        )
    if preferred_paths:
        preferred = _unique_paths(
            path for path in candidates
            if any(_path_is_within(path, directory) for directory in preferred_paths)
        )
        if preferred:
            candidates = preferred
        elif candidates:
            return None, candidates
    return (candidates[0], candidates) if len(candidates) == 1 else (None, candidates)


def _path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _configured_local_libraries(
    repository_root: Path,
    source_file: Path,
    language: str,
    config_paths: List[Path],
    parsed_configs: Dict[Tuple[Path, str], Dict[str, Set[Path]]],
    warnings: List[str],
) -> Dict[str, Set[Path]]:
    configs = [
        path for path in config_paths
        if _path_is_within(source_file, path.parent)
    ]
    if not configs:
        return {}

    config_path = max(configs, key=lambda path: len(path.parent.parts))
    cache_key = (config_path, language.casefold())
    if cache_key in parsed_configs:
        return parsed_configs[cache_key]
    try:
        config_text = config_path.read_text(encoding="utf-8")
        config = (
            json.loads(config_text)
            if config_path.suffix.casefold() == ".json"
            else yaml.safe_load(config_text)
        ) or {}
    except (OSError, json.JSONDecodeError, yaml.YAMLError) as error:
        warnings.append(f"Could not read {config_path.name}: {error}")
        parsed_configs[cache_key] = {}
        return parsed_configs[cache_key]
    if not isinstance(config, dict):
        warnings.append(f"Ignored invalid project configuration: {config_path.name}")
        parsed_configs[cache_key] = {}
        return parsed_configs[cache_key]

    libraries: Dict[str, Set[Path]] = {}
    groups = config.get("propertyGroups", [])
    if not isinstance(groups, list):
        warnings.append(f"Invalid propertyGroups in {config_path.name}")
        parsed_configs[cache_key] = libraries
        return libraries
    for group in groups:
        configured_language = str(group.get("language", "")).casefold() if isinstance(group, dict) else ""
        language_aliases = {
            "pl1": {"pl1", "pli"},
            "hlasm": {"hlasm", "assembler"},
            "cobol": {"cobol"},
        }
        if not isinstance(group, dict) or configured_language not in language_aliases.get(language, {language}):
            continue
        entries = group.get("libraries", [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or str(entry.get("type", "")).casefold() != "local":
                continue
            name = str(entry.get("name", "syslib")).casefold()
            locations = entry.get("locations", [])
            if not isinstance(locations, list):
                continue
            for location in locations:
                if not isinstance(location, str) or "$" in location:
                    continue
                try:
                    matches = list(config_path.parent.glob(location))
                    if not matches and not Path(location).is_absolute():
                        matches = list(repository_root.glob(f"**/{location}"))
                except (OSError, ValueError) as error:
                    warnings.append(
                        f"Could not resolve library location '{location}' in {config_path.name}: {error}"
                    )
                    continue
                for match in matches:
                    if match.exists():
                        libraries.setdefault(name, set()).add(match.resolve())
    parsed_configs[cache_key] = libraries
    return libraries


def _resolve_legacy_name(
    name: str,
    declarations: Dict[str, List[Path]],
    file_index: Dict[str, Path],
    fallback_extensions: Set[str],
    lookup_index: Optional[RepositoryLookupIndex] = None,
) -> Tuple[Optional[Path], List[Path]]:
    clean = name.strip().strip("\"'").rstrip(".")
    declared = _unique_paths(declarations.get(clean.casefold(), []))
    if len(declared) == 1:
        return declared[0], declared
    if declared:
        return None, declared
    return _resolve_named_file(clean, file_index, fallback_extensions, lookup_index=lookup_index)


def _legacy_reference(
    source: Path,
    repository_root: Path,
    line_number: int,
    line: str,
    symbol: str,
    reference_type: str,
    relation: str,
    target: Optional[Path],
    candidates: List[Path],
    qualifier: Optional[str] = None,
    target_kind: Optional[str] = None,
    resolution_status: Optional[str] = None,
    target_symbol: Optional[str] = None,
    target_line: Optional[int] = None,
    confidence: Optional[float] = None,
    extraction_method: str = "language_syntax",
) -> Dict[str, Any]:
    status = resolution_status or (
        "resolved" if target else "ambiguous" if candidates else "unresolved"
    )
    reference = {
        "source_file": source.relative_to(repository_root).as_posix(),
        "source_line": line_number,
        "symbol": symbol,
        "reference_type": reference_type,
        "type": relation,
        "qualifier": qualifier,
        "target_file": target.relative_to(repository_root).as_posix() if target else None,
        "target_candidates": sorted(
            candidate.relative_to(repository_root).as_posix() for candidate in candidates
        ),
        "resolution_status": status,
        "evidence": line.strip()[:500],
        "original_statement": line.strip()[:500],
        "target_symbol": target_symbol or symbol,
        "target_line": target_line,
        "confidence": confidence if confidence is not None else (
            0.95 if status == "resolved" else 0.5 if status == "ambiguous" else 0.4
        ),
        "extraction_method": extraction_method,
        "provenance": "LegacyDependencyResolver",
    }
    if target_kind:
        reference["target_kind"] = target_kind
    return reference


def _legacy_references(
    path: Path,
    content: str,
    repository_root: Path,
    file_index: Dict[str, Path],
    programs: Dict[str, List[Path]],
    procedures: Dict[str, List[Path]],
    paragraphs: Dict[str, List[Path]],
    cobol_libraries: Optional[Dict[str, Set[Path]]] = None,
    pli_procedures: Optional[Dict[str, List[Path]]] = None,
    hlasm_macros: Optional[Dict[str, List[Path]]] = None,
    rexx_procedures: Optional[Dict[str, List[Path]]] = None,
    include_libraries: Optional[Dict[str, Set[Path]]] = None,
) -> List[Dict[str, Any]]:
    suffix = path.suffix.casefold()
    references: List[Dict[str, Any]] = []
    if suffix in COBOL_EXTENSIONS:
        reserved_performs = {
            "THRU", "THROUGH", "UNTIL", "VARYING", "WITH", "TEST", "TIMES"
        }
        for line_number, line in _cobol_code_lines(content):
            for match in COBOL_COPY_PATTERN.finditer(line):
                name = match.group(1) or match.group(2) or ""
                qualifier = match.group(3)
                library_name = (qualifier or "syslib").casefold()
                target, candidates = _resolve_named_file(
                    name,
                    file_index,
                    set(COBOL_COPYBOOK_EXTENSIONS),
                    (cobol_libraries or {}).get(library_name),
                )
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "cobol_copy", "INCLUDES", target, candidates, qualifier,
                ))
            for match in COBOL_CALL_PATTERN.finditer(line):
                name = next((value for value in match.groups() if value), "")
                is_dynamic = not (match.group(1) or match.group(2))
                if is_dynamic:
                    references.append(_legacy_reference(
                        path, repository_root, line_number, line, name,
                        "cobol_call_dynamic", "CALLS", None, [],
                        target_kind="dynamic_program", resolution_status="dynamic",
                        confidence=0.35,
                    ))
                else:
                    target, candidates = _resolve_legacy_name(
                        name, programs, file_index, set(COBOL_EXTENSIONS)
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, line, name,
                        "cobol_call_static", "CALLS", target, candidates,
                        target_kind="program",
                    ))
            for match in COBOL_PERFORM_PATTERN.finditer(line):
                name = match.group(1)
                if name.upper() in reserved_performs or name.isdigit():
                    continue
                candidates = _unique_paths(paragraphs.get(name.casefold(), []))
                same_file = [candidate for candidate in candidates if candidate == path]
                if same_file:
                    candidates = same_file
                target = candidates[0] if len(candidates) == 1 else None
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "cobol_perform", "PERFORMS", target, candidates,
                    target_kind="paragraph", target_line=_symbol_line(
                        content, name, COBOL_PARAGRAPH_PATTERN
                    ),
                ))
    elif suffix in JCL_EXTENSIONS:
        for line_number, operation, parameters in _jcl_statements(content):
            if operation == "exec":
                pgm_match = JCL_PARAMETER_PATTERNS["pgm"].search(parameters)
                proc_match = JCL_PARAMETER_PATTERNS["proc"].search(parameters)
                if pgm_match:
                    name = next((value for value in pgm_match.groups() if value), "")
                    target, candidates = _resolve_legacy_name(
                        name, programs, file_index, set(COBOL_EXTENSIONS)
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, f"EXEC {parameters.strip()}", name,
                        "jcl_exec_pgm", "EXECUTES", target, candidates,
                        target_kind="program",
                    ))
                elif proc_match:
                    name = next((value for value in proc_match.groups() if value), "")
                    target, candidates = _resolve_legacy_name(
                        name, procedures, file_index, set(JCL_EXTENSIONS)
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, f"EXEC {parameters.strip()}", name,
                        "jcl_exec_proc", "USES_PROC", target, candidates,
                        target_kind="procedure",
                    ))
                else:
                    bare = re.match(r"\s*([A-Z0-9#$@_.-]+)", parameters, re.IGNORECASE)
                    if bare:
                        name = bare.group(1)
                        target, candidates = _resolve_legacy_name(
                            name, procedures, file_index, set(JCL_EXTENSIONS)
                        )
                        references.append(_legacy_reference(
                            path, repository_root, line_number, f"EXEC {parameters.strip()}", name,
                            "jcl_exec_proc", "USES_PROC", target, candidates,
                            target_kind="procedure",
                        ))
            elif operation == "include":
                member_match = JCL_PARAMETER_PATTERNS["member"].search(parameters)
                if member_match:
                    name = next((value for value in member_match.groups() if value), "")
                    target, candidates = _resolve_named_file(
                        name, file_index, set(JCL_EXTENSIONS)
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, f"INCLUDE {parameters.strip()}", name,
                        "jcl_include", "INCLUDES", target, candidates,
                        target_kind="member",
                    ))
            elif operation == "dd":
                for match in JCL_PARAMETER_PATTERNS["dataset"].finditer(parameters):
                    name = next((value for value in match.groups() if value), "")
                    references.append(_legacy_reference(
                        path, repository_root, line_number, parameters, name,
                        "jcl_dataset", "USES_DATASET", None, [],
                        target_kind="dataset",
                        resolution_status="external_resource",
                    ))
    elif suffix in LEGACY_LANGUAGE_EXTENSIONS["pl1"]:
        uncommented = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
        for line_number, line in enumerate(uncommented.splitlines(), start=1):
            include_match = PL1_INCLUDE_PATTERN.match(line)
            if include_match:
                name = include_match.group(1) or include_match.group(2) or ""
                target, candidates = _resolve_named_file(
                    name,
                    file_index,
                    set(LEGACY_LANGUAGE_EXTENSIONS["pl1"]),
                    (
                        (include_libraries or {}).get("syslib")
                        or set().union(*(include_libraries or {}).values())
                    ),
                )
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "pl1_include", "INCLUDES", target, candidates,
                    target_kind="include",
                ))
            for match in PL1_CALL_PATTERN.finditer(line):
                name = match.group(1) or match.group(2) or ""
                target, candidates = _resolve_legacy_name(
                    name, pli_procedures or {}, file_index,
                    set(LEGACY_LANGUAGE_EXTENSIONS["pl1"]),
                )
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "pl1_call", "CALLS", target, candidates,
                    target_kind="procedure",
                ))
        for match in PL1_EXTERNAL_ENTRY_PATTERN.finditer(uncommented):
            name = match.group(1)
            references.append(_legacy_reference(
                path, repository_root, _line_number(uncommented, match.start()),
                _line_at(content, _line_number(uncommented, match.start())),
                name, "pl1_external_entry", "REFERENCES", None, [],
                target_kind="external_entry", resolution_status="external_resource",
            ))
    elif suffix in LEGACY_LANGUAGE_EXTENSIONS["hlasm"]:
        for line_number, line in enumerate(content.splitlines(), start=1):
            if not line.strip() or line.startswith("*"):
                continue
            copy_match = HLASM_COPY_PATTERN.match(line)
            if copy_match:
                name = copy_match.group(1)
                target, candidates = _resolve_named_file(
                    name,
                    file_index,
                    set(LEGACY_LANGUAGE_EXTENSIONS["hlasm"]),
                    (
                        (include_libraries or {}).get("syslib")
                        or set().union(*(include_libraries or {}).values())
                    ),
                )
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "hlasm_copy", "INCLUDES", target, candidates,
                    target_kind="macro_library",
                ))
                continue
            tokens = line.split()
            if not tokens:
                continue
            opcode = (
                line[8:16].strip()
                if len(line) > 8 and line[:1].isspace()
                else tokens[1] if len(tokens) > 1 else tokens[0]
            )
            if not opcode:
                opcode = tokens[0]
            macro_paths = _unique_paths((hlasm_macros or {}).get(opcode.casefold(), []))
            if not macro_paths:
                continue
            target = macro_paths[0] if len(macro_paths) == 1 else None
            references.append(_legacy_reference(
                path, repository_root, line_number, line, opcode,
                "hlasm_macro_call", "CALLS", target, macro_paths,
                target_kind="macro",
            ))
    elif suffix in LEGACY_LANGUAGE_EXTENSIONS["rexx"]:
        for match in REXX_INCLUDE_PATTERN.finditer(content):
            library = match.group("library")
            name = match.group("member") or match.group("name") or ""
            name = name.strip().strip("\"'")
            target, candidates = _resolve_named_file(
                name,
                file_index,
                set(LEGACY_LANGUAGE_EXTENSIONS["rexx"]),
                (include_libraries or {}).get((library or "syslib").casefold()),
            )
            references.append(_legacy_reference(
                path,
                repository_root,
                _line_number(content, match.start()),
                match.group(0),
                name,
                "rexx_include",
                "INCLUDES",
                target,
                candidates,
                qualifier=library,
                target_kind="include",
            ))
        uncommented = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
        internal_names = {
            match.group(1).casefold() for match in REXX_PROCEDURE_PATTERN.finditer(uncommented)
        }
        for line_number, line in enumerate(uncommented.splitlines(), start=1):
            for match in REXX_CALL_PATTERN.finditer(line):
                name = match.group(1) or match.group(2) or ""
                if name.casefold() in {"on", "off"}:
                    continue
                if name.casefold() in internal_names:
                    references.append(_legacy_reference(
                        path, repository_root, line_number, line, name,
                        "rexx_internal_call", "CALLS", path, [path],
                        target_kind="procedure",
                    ))
                    continue
                target, candidates = _resolve_legacy_name(
                    name, rexx_procedures or {}, file_index,
                    set(LEGACY_LANGUAGE_EXTENSIONS["rexx"]),
                )
                references.append(_legacy_reference(
                    path, repository_root, line_number, line, name,
                    "rexx_external_call", "CALLS", target, candidates,
                    target_kind="routine",
                ))
            address_match = REXX_ADDRESS_PATTERN.search(line)
            if address_match:
                command = address_match.group(1)
                exec_match = REXX_EXTERNAL_EXEC_PATTERN.search(command)
                if exec_match:
                    name = exec_match.group(1) or exec_match.group(2) or ""
                    target, candidates = _resolve_named_file(
                        name, file_index, set(LEGACY_LANGUAGE_EXTENSIONS["rexx"])
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, line, name,
                        "rexx_address_exec", "EXECUTES", target, candidates,
                        target_kind="script",
                    ))
            else:
                for match in REXX_EXTERNAL_EXEC_PATTERN.finditer(line):
                    name = match.group(1) or match.group(2) or ""
                    if name.upper() in {"EXEC", "EX"}:
                        continue
                    target, candidates = _resolve_named_file(
                        name, file_index, set(LEGACY_LANGUAGE_EXTENSIONS["rexx"])
                    )
                    references.append(_legacy_reference(
                        path, repository_root, line_number, line, name,
                        "rexx_exec", "EXECUTES", target, candidates,
                        target_kind="script",
                    ))
    return references


def _symbol_line(content: str, name: str, pattern: re.Pattern) -> Optional[int]:
    for line_number, line in enumerate(content.splitlines(), start=1):
        match = pattern.match(line)
        if match and match.group(1).casefold() == name.casefold():
            return line_number
    return None


def _line_at(content: str, line_number: int) -> str:
    lines = content.splitlines()
    return lines[line_number - 1] if 0 < line_number <= len(lines) else ""


def _source_local_libraries(
    repository_root: Path,
    source_file: Path,
    config_paths: List[Path],
    parsed_configs: Dict[Tuple[Path, str], Dict[str, Set[Path]]],
    warnings: List[str],
) -> Dict[str, Set[Path]]:
    language, _ = _dependency_parser(source_file)
    if language not in {"cobol", "pl1", "hlasm", "rexx"}:
        return {}
    return _configured_local_libraries(
        repository_root, source_file, language, config_paths, parsed_configs, warnings
    )


def _file_node_id(relative_path: str) -> str:
    return f"file:{quote(relative_path, safe='/._-')}"


def _merge_resolved_reference_edges(
    shared_graph: Dict[str, Any],
    references: List[Dict[str, Any]],
    selected_files: List[Path],
    scope_root: Path,
    repository_root: Path,
) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    nodes = shared_graph.setdefault("nodes", [])
    edges = shared_graph.setdefault("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError("Shared graph requires node and edge arrays")

    selected_node_ids: Dict[str, str] = {}
    existing_nodes = {node.get("id"): node for node in nodes if isinstance(node, dict)}
    existing_file_nodes_by_path = {
        node.get("file_path"): node
        for node in nodes
        if isinstance(node, dict) and node.get("type") == "file" and node.get("file_path")
    }
    for path in selected_files:
        relative = path.relative_to(repository_root).as_posix()
        graph_relative = (
            path.relative_to(scope_root).as_posix() if scope_root.is_dir() else path.name
        )
        matching = existing_file_nodes_by_path.get(graph_relative)
        selected_node_ids[relative] = matching.get("id") if matching else _file_node_id(relative)

    def node_id_for(relative_path: str) -> str:
        node_id = selected_node_ids.get(relative_path, _file_node_id(relative_path))
        if node_id in existing_nodes:
            return node_id
        is_external = relative_path not in selected_node_ids
        node = {
            "id": node_id,
            "type": "file",
            "name": Path(relative_path).name,
            "file_path": relative_path,
            "qualified_name": None,
            "line_number": None,
            "sources": ["LegacyDependencyResolver"],
            "properties": {
                "LegacyDependencyResolver": {
                    "kind": "file",
                    "path": relative_path,
                    "external": is_external,
                }
            },
            "source_facts": [],
            "original_ids": {"LegacyDependencyResolver": [relative_path]},
            "normalization": {
                "source": "Integration",
                "schema_version": str(shared_graph.get("schema_version", "1.0")),
            },
        }
        nodes.append(node)
        existing_nodes[node_id] = node
        existing_file_nodes_by_path[relative_path] = node
        return node_id

    seen_edges: Set[Tuple[str, str, str]] = set()
    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for reference in references:
        identity = (
            reference["source_file"],
            reference["target_file"],
            reference["type"],
        )
        grouped.setdefault(identity, []).append(reference)

    existing_edges = {
        edge.get("id"): edge for edge in edges if isinstance(edge, dict)
    }
    result: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for identity, records in grouped.items():
        source_file, target_file, relation = identity
        if target_file is None:
            continue
        source_id = node_id_for(source_file)
        target_id = node_id_for(target_file)
        edge_key = (source_id, target_id, relation)
        if edge_key in seen_edges:
            edge = existing_edges.get(f"edge:{source_id}-[{relation}]->{target_id}")
            if edge:
                properties = edge.setdefault("properties", {})
                resolver_properties = properties.setdefault("LegacyDependencyResolver", {})
                resolver_properties.setdefault("references", []).extend([
                    {
                        "reference_type": record["reference_type"],
                        "symbol": record["symbol"],
                        "line": record["source_line"],
                        "evidence": record["evidence"],
                    }
                    for record in records
                ])
                edge.setdefault("source_facts", []).extend([
                    {
                        "property": "reference",
                        "value": record["reference_type"],
                        "source": "LegacyDependencyResolver",
                        "evidence": f"{source_file}:{record['source_line']} {record['evidence']}",
                        "confidence": "syntax",
                    }
                    for record in records
                ])
            continue
        seen_edges.add(edge_key)
        edge_id = f"edge:{source_id}-[{relation}]->{target_id}"
        edge = existing_edges.get(edge_id)
        references_data = [
            {
                "reference_type": record["reference_type"],
                "symbol": record["symbol"],
                "line": record["source_line"],
                "evidence": record["evidence"],
            }
            for record in records
        ]
        facts = [
            {
                "property": "reference",
                "value": record["reference_type"],
                "source": "LegacyDependencyResolver",
                "evidence": f"{source_file}:{record['source_line']} {record['evidence']}",
                "confidence": "syntax",
            }
            for record in records
        ]
        if edge is None:
            edge = {
                "id": edge_id,
                "source": source_id,
                "target": target_id,
                "type": relation,
                "sources": ["LegacyDependencyResolver"],
                "properties": {
                    "LegacyDependencyResolver": {"references": references_data}
                },
                "source_facts": facts,
                "original_ids": {"LegacyDependencyResolver": [edge_id]},
                "normalization": {
                    "source": "Integration",
                    "schema_version": str(shared_graph.get("schema_version", "1.0")),
                },
            }
            edges.append(edge)
            existing_edges[edge_id] = edge
        else:
            sources = edge.setdefault("sources", [])
            if "LegacyDependencyResolver" not in sources:
                sources.append("LegacyDependencyResolver")
            properties = edge.setdefault("properties", {})
            resolver_properties = properties.setdefault(
                "LegacyDependencyResolver", {}
            )
            resolver_properties.setdefault("references", []).extend(references_data)
            edge.setdefault("source_facts", []).extend(facts)
        result[identity] = edge
    return result


def _cross_references(
    repository_root: Path,
    selected_files: List[Path],
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Build repository-wide dependency indexes and return selected-scope references."""
    analysis_cache = AnalysisCache(repository_root)
    total_started = time.monotonic()
    index_started = time.monotonic()
    repository_files: List[Path] = []
    truncated = False
    for index, path in enumerate(_source_files(repository_root)):
        if index % 64 == 0:
            raise_if_cancelled(cancel_event)
        if index >= MAX_REFERENCE_FILES:
            truncated = True
            break
        repository_files.append(path)
    lookup_index = _build_repository_lookup_index(repository_root, repository_files)
    file_index = lookup_index.by_normalized_path
    index_duration = time.monotonic() - index_started
    resolve_started = time.monotonic()
    has_legacy_files = any(
        path.suffix.casefold() in LEGACY_ALL_EXTENSIONS for path in repository_files
    )
    if has_legacy_files:
        zapp_configs = [
            path for path in repository_root.rglob("zapp.y*ml")
            if not any(
                part.casefold() in IGNORED_DIRECTORIES
                for part in path.relative_to(repository_root).parts
            )
        ] + [
            path for path in repository_root.rglob("zapp.json")
            if not any(
                part.casefold() in IGNORED_DIRECTORIES
                for part in path.relative_to(repository_root).parts
            )
        ]
    else:
        zapp_configs = []
    parsed_zapp_configs: Dict[Tuple[Path, str], Dict[str, Set[Path]]] = {}
    library_config_warnings: List[str] = []

    def _norm_abs(p: Path) -> str:
        return os.path.normcase(os.path.abspath(p)).casefold()

    selected_set = {_norm_abs(path) for path in selected_files}
    has_selected_import_files = any(
        path.suffix.casefold() in SOURCE_IMPORT_EXTENSIONS for path in selected_files
    )
    has_selected_legacy_files = any(
        path.suffix.casefold() in LEGACY_ALL_EXTENSIONS for path in selected_files
    )
    external_outgoing: List[Dict[str, Any]] = []
    internal: List[Dict[str, Any]] = []
    incoming: List[Dict[str, Any]] = []
    incoming_candidates: List[Dict[str, Any]] = []
    resolved_edges: List[Dict[str, Any]] = []
    declarations: Set[str] = set()
    declaration_files: Dict[str, Set[str]] = {}
    evidence: List[Dict[str, Any]] = []
    contents: Dict[Path, str] = {}
    skipped_files: List[Dict[str, str]] = []
    programs: Dict[str, List[Path]] = {}
    procedures: Dict[str, List[Path]] = {}
    paragraphs: Dict[str, List[Path]] = {}
    pli_procedures: Dict[str, List[Path]] = {}
    hlasm_macros: Dict[str, List[Path]] = {}
    rexx_procedures: Dict[str, List[Path]] = {}
    sql_objects: Dict[str, List[Dict[str, Any]]] = {}

    for path in repository_files:
        raise_if_cancelled(cancel_event)
        suffix_lower = path.suffix.casefold()
        is_selected = _norm_abs(path) in selected_set
        if not is_selected:
            # Skip reading non-selected Java/Python/JS files when selected scope has no import-targetable files
            if suffix_lower in SOURCE_IMPORT_EXTENSIONS and not has_selected_import_files:
                continue
            if suffix_lower in LEGACY_ALL_EXTENSIONS and not has_selected_legacy_files:
                continue
        content = _read_text(path)
        if content is None:
            try:
                reason = "file exceeds the configured read limit" if path.stat().st_size > MAX_REFERENCE_FILE_BYTES else "file could not be read as UTF-8"
            except OSError:
                reason = "file could not be accessed"
            skipped_files.append({
                "path": path.relative_to(repository_root).as_posix(),
                "reason": reason,
            })
            continue
        contents[path] = content
        if path.suffix.casefold() == ".java":
            pkg_match = JAVA_PACKAGE_PATTERN.search(content)
            if pkg_match:
                pkg_key = f"{pkg_match.group(1).replace('.', '/').casefold()}/{path.stem.casefold()}"
                bucket = lookup_index.by_import_suffix.setdefault(pkg_key, [])
                if path not in bucket:
                    bucket.append(path)
                lookup_index.package_dirs.add(pkg_match.group(1).replace(".", "/").casefold())
        if path.suffix.casefold() in SQL_EXTENSIONS:
            for item in index_sql_definitions(path, content, repository_root):
                sql_objects.setdefault(item["name"].casefold(), []).append(item)
                short_name = item["name"].rsplit(".", 1)[-1].casefold()
                if short_name != item["name"].casefold():
                    sql_objects.setdefault(short_name, []).append(item)
        if path.suffix.casefold() in COBOL_EXTENSIONS:
            in_procedure_division = False
            for _, line in _cobol_code_lines(content):
                match = COBOL_PROGRAM_PATTERN.match(line)
                if match:
                    programs.setdefault(match.group(1).casefold(), []).append(path)
                if re.search(r"\bPROCEDURE\s+DIVISION\b", line, re.IGNORECASE):
                    in_procedure_division = True
                    continue
                if not in_procedure_division:
                    continue
                indent = len(line) - len(line.lstrip())
                paragraph_match = COBOL_PARAGRAPH_PATTERN.match(line)
                if paragraph_match and indent <= 7:
                    name = paragraph_match.group(1).casefold()
                    if name not in {"goback", "stop", "exit", "continue", "else"}:
                        paragraphs.setdefault(name, []).append(path)
        if path.suffix.casefold() in JCL_EXTENSIONS:
            for match in JCL_PROC_PATTERN.finditer(content):
                procedures.setdefault(match.group("name").casefold(), []).append(path)
        if path.suffix.casefold() in LEGACY_LANGUAGE_EXTENSIONS["pl1"]:
            uncommented = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
            for match in PL1_PROCEDURE_PATTERN.finditer(uncommented):
                pli_procedures.setdefault(match.group(1).casefold(), []).append(path)
            for match in PL1_EXTERNAL_ENTRY_PATTERN.finditer(uncommented):
                pli_procedures.setdefault(match.group(1).casefold(), []).append(path)
        if path.suffix.casefold() in LEGACY_LANGUAGE_EXTENSIONS["hlasm"]:
            for match in HLASM_MACRO_DEFINITION_PATTERN.finditer(content):
                hlasm_macros.setdefault(match.group(1).casefold(), []).append(path)
        if path.suffix.casefold() in LEGACY_LANGUAGE_EXTENSIONS["rexx"]:
            uncommented = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
            for match in REXX_PROCEDURE_PATTERN.finditer(uncommented):
                rexx_procedures.setdefault(match.group(1).casefold(), []).append(path)
            rexx_procedures.setdefault(path.stem.casefold(), []).append(path)

    local_libraries_by_file = (
        {
            path: _source_local_libraries(
                repository_root, path, zapp_configs,
                parsed_zapp_configs, library_config_warnings,
            )
            for path in contents
            if path.suffix.casefold() in LEGACY_ALL_EXTENSIONS
        }
        if has_legacy_files
        else {}
    )
    legacy_by_file = (
        {
            path: _legacy_references(
                path,
                content,
                repository_root,
                file_index,
                programs,
                procedures,
                paragraphs,
                local_libraries_by_file.get(path, {}),
                pli_procedures,
                hlasm_macros,
                rexx_procedures,
                local_libraries_by_file.get(path, {}),
            )
            for path, content in contents.items()
            if path.suffix.casefold() in LEGACY_ALL_EXTENSIONS
        }
        if has_legacy_files
        else {}
    )

    imports_by_file: Dict[Path, List[Dict[str, Any]]] = {}
    import_reverse_index: Dict[str, List[Dict[str, Any]]] = {}
    declarations_by_file: Dict[Path, List[str]] = {}
    incoming_import_scan_count = 0
    total_imports_processed = 0
    for path, content in contents.items():
        raise_if_cancelled(cancel_event)
        if path.suffix.casefold() not in SOURCE_IMPORT_EXTENSIONS:
            continue
        if _norm_abs(path) in selected_set:
            source_syntax, _ = analysis_cache.get_or_compute(
                "source_import_scan_v1",
                path,
                content,
                {},
                lambda: {
                    "imports": _imports(content),
                    "declarations": DECLARATION_PATTERN.findall(content),
                },
            )
        else:
            incoming_import_scan_count += 1
            source_syntax = {
                "imports": _imports(content),
                "declarations": [],
            }
        if (
            not isinstance(source_syntax, dict)
            or not isinstance(source_syntax.get("imports"), list)
            or not isinstance(source_syntax.get("declarations"), list)
        ):
            LOGGER.warning("Discarding malformed source syntax cache: %s", path)
            source_syntax = {
                "imports": _imports(content),
                "declarations": DECLARATION_PATTERN.findall(content),
            }
            analysis_cache.set(
                "source_import_scan_v1", path, content, {}, source_syntax
            )
        extracted_imports = source_syntax["imports"]
        declarations_by_file[path] = source_syntax["declarations"]
        if not extracted_imports:
            imports_by_file[path] = []
            continue
        references: List[Dict[str, Any]] = []
        source_lines: Optional[List[str]] = None
        source_relative = path.relative_to(repository_root).as_posix()
        is_selected_path = _norm_abs(path) in selected_set
        for imported, line_number in extracted_imports:
            total_imports_processed += 1
            target, import_status = _resolve_import_detailed(
                imported, file_index, path, lookup_index=lookup_index
            )
            target_relative = target.relative_to(repository_root).as_posix() if target else None
            # Only slice source line text if this import belongs to selected scope or targets a selected file
            if is_selected_path or (target and _norm_abs(target) in selected_set):
                if source_lines is None:
                    source_lines = content.splitlines()
                statement = (
                    source_lines[line_number - 1].strip()[:500]
                    if 0 < line_number <= len(source_lines) else imported
                )
            else:
                statement = imported
            resolution_status = (
                "resolved" if target
                else "external_library" if import_status == "external_library"
                else "unresolved"
            )
            reference = {
                "source_file": source_relative,
                "source_line": line_number,
                "symbol": imported,
                "target_symbol": imported,
                "reference_type": "import",
                "type": "IMPORTS",
                "target_file": target_relative,
                "target_candidates": [],
                "target_line": None,
                "resolution_status": resolution_status,
                "confidence": 0.95 if target else (0.7 if resolution_status == "external_library" else 0.4),
                "extraction_method": "static_import_syntax",
                "provenance": "RepositoryImportResolver",
                "evidence": statement,
                "original_statement": statement,
            }
            references.append(reference)
            if target_relative:
                import_reverse_index.setdefault(target_relative.casefold(), []).append(reference)
        imports_by_file[path] = references

    file_extractions: Dict[str, Dict[str, Any]] = {}
    source_facts_by_file: Dict[str, List[Dict[str, Any]]] = {}
    antlr_results: Dict[str, Dict[str, Any]] = {}
    for language, preferred_parser in (("cobol", "ProLeapANTLR"), ("jcl", "MAPAJCLANTLR")):
        parser_name, _, _ = resolve_language_parser(language)
        if parser_name != preferred_parser:
            continue
        parser_files = [
            path for path in selected_files
            if classify_file_language(path, contents.get(path))[0] == language
        ]
        if parser_files:
            copybook_directories = {
                path: {
                    directory
                    for library_paths in local_libraries_by_file.get(path, {}).values()
                    for directory in library_paths
                }
                for path in parser_files
            }
            include_directories: Dict[str, Set[Path]] = {}
            for path in parser_files:
                for library, directories in local_libraries_by_file.get(path, {}).items():
                    include_directories.setdefault(library, set()).update(directories)
            dependency_directories = {
                path.parent.resolve()
                for path in parser_files
            } | {
                directory.resolve()
                for directories in copybook_directories.values()
                for directory in directories
            }
            dependency_directories.update(
                directory.resolve()
                for directories in include_directories.values()
                for directory in directories
            )
            dependency_fingerprints = sorted(
                (
                    path.relative_to(repository_root).as_posix(),
                    AnalysisCache.fingerprint_text(content),
                )
                for path, content in contents.items()
                if path.parent.resolve() in dependency_directories
            )
            jar_path = proleap_jar_path() if language == "cobol" else mapa_jcl_jar_path()
            jar_signature: Dict[str, Any] = {"path": str(jar_path) if jar_path else None}
            if jar_path:
                try:
                    jar_stat = jar_path.stat()
                    jar_signature.update({
                        "modified_ns": jar_stat.st_mtime_ns,
                        "size": jar_stat.st_size,
                    })
                except OSError as error:
                    jar_signature["stat_error"] = str(error)
            parser_context = {
                "parser": preferred_parser,
                "java": shutil.which("java"),
                "jar": jar_signature,
                "timeout_seconds": PARSER_TIMEOUT_SECONDS,
                "dependency_files": dependency_fingerprints,
            }
            uncached_parser_files: List[Path] = []
            for path in parser_files:
                content = contents.get(path, "")
                cached_result = analysis_cache.get(
                    f"{preferred_parser.casefold()}_v1",
                    path,
                    content,
                    parser_context,
                )
                if isinstance(cached_result, dict):
                    try:
                        parser_result = ParserExecutionResult(**cached_result)
                    except TypeError as error:
                        LOGGER.warning(
                            "Ignoring invalid cached parser result: parser=%s path=%s error=%s",
                            preferred_parser,
                            path,
                            error,
                        )
                        uncached_parser_files.append(path)
                    else:
                        antlr_results[str(path.resolve())] = parser_result.to_dict()
                else:
                    uncached_parser_files.append(path)
            if uncached_parser_files:
                fresh_results = run_legacy_antlr(
                    language,
                    uncached_parser_files,
                    copybook_directories=copybook_directories,
                    include_directories=include_directories,
                    cancel_event=cancel_event,
                )
                for key, parser_result in fresh_results.items():
                    antlr_results[key] = parser_result.to_dict()
                    if parser_result.status not in {"unsupported", "skipped"}:
                        result_path = Path(key)
                        result_content = contents.get(result_path, "")
                        analysis_cache.set(
                            f"{preferred_parser.casefold()}_v1",
                            result_path,
                            result_content,
                            parser_context,
                            parser_result.to_dict(),
                        )

    sql_index_context = [
        (
            key,
            sorted(
                (
                    item["name"],
                    item["kind"],
                    item["file"],
                    item["line"],
                )
                for item in objects
            ),
        )
        for key, objects in sorted(sql_objects.items())
    ]
    config_index_context = sorted(
        path.relative_to(repository_root).as_posix()
        for path in file_index.values()
    )
    extraction_paths = list(dict.fromkeys(
        path for path in selected_files
        if path in contents
        and (
            resolve_language_parser(classify_file_language(path, contents[path])[0])[0]
            in {"SQLParser", "ConfigAndDocExtractor", "LegacyDependencyResolver",
                "ProLeapANTLR", "MAPAJCLANTLR"}
        )
    ))

    def _extract_selected_file(
        path: Path,
    ) -> Tuple[Path, FileExtractionResult, float, bool]:
        raise_if_cancelled(cancel_event)
        content = contents[path]
        language, _ = classify_file_language(path, content)
        parser_name, _, _ = resolve_language_parser(language)
        if parser_name == "SQLParser":
            namespace = "sql_extractor_v1"
            context = {
                "sql_index": sql_index_context,
                "sqlglot_version": _package_version("sqlglot"),
            }
            compute = lambda: extract_sql_file(
                path, content, repository_root, sql_objects=sql_objects
            )
        elif parser_name == "ConfigAndDocExtractor" and language in CONFIG_DOC_LANGUAGES:
            namespace = "config_doc_extractor_v1"
            context = {
                "file_index": config_index_context,
                "pyyaml_version": _package_version("PyYAML"),
            }
            compute = lambda: extract_config_or_doc_file(
                path, content, language, repository_root, file_index
            )
        elif parser_name in {
            "LegacyDependencyResolver", "ProLeapANTLR", "MAPAJCLANTLR"
        } and language in {"cobol", "jcl"}:
            namespace = "legacy_extractor_v1"
            antlr_result = antlr_results.get(str(path.resolve()))
            context = {
                "sql_index": sql_index_context,
                "antlr_result": antlr_result,
            }
            compute = lambda: extract_legacy_file(
                path,
                content,
                language,
                repository_root,
                sql_objects=sql_objects,
                antlr_result=antlr_result,
            )
        else:
            return path, FileExtractionResult(
                file_path=path.relative_to(repository_root).as_posix(),
                language=language,
                parser=parser_name,
                status="skipped",
                error="No deterministic per-file extractor is registered for this route.",
            ), 0.0, False

        started = time.perf_counter()
        try:
            extraction, cache_hit = _cached_file_extraction(
                analysis_cache,
                namespace,
                path,
                content,
                context,
                compute,
            )
        except AnalysisCancelled:
            raise
        except Exception as error:
            LOGGER.exception(
                "Per-file extraction failed: path=%s language=%s parser=%s",
                path,
                language,
                parser_name,
            )
            extraction = FileExtractionResult(
                file_path=path.relative_to(repository_root).as_posix(),
                language=language,
                parser=parser_name,
                status="parse_error",
                error=str(error) or type(error).__name__,
                unsupported_statement_count=1,
            )
            cache_hit = False
        return path, extraction, time.perf_counter() - started, cache_hit

    parser_workers = _configured_parser_workers(len(extraction_paths))
    parse_started = time.perf_counter()
    if parser_workers > 1:
        with ThreadPoolExecutor(
            max_workers=parser_workers,
            thread_name_prefix="cua-file-parser",
        ) as executor:
            parsed_selected = list(executor.map(_extract_selected_file, extraction_paths))
    else:
        parsed_selected = [
            _extract_selected_file(path) for path in extraction_paths
        ]
    parser_elapsed = time.perf_counter() - parse_started
    parsed_extractions = {
        path: extraction for path, extraction, _, _ in parsed_selected
    }
    parser_cache_hits = sum(cache_hit for _, _, _, cache_hit in parsed_selected)
    parser_execution_time = sum(
        elapsed for _, _, elapsed, cache_hit in parsed_selected if not cache_hit
    )

    def _classify_and_record_reference(reference: Dict[str, Any]) -> None:
        target_file = reference.get("target_file")
        target_path = repository_root / target_file if target_file else None
        if target_path and _norm_abs(target_path) in selected_set:
            reference["boundary"] = "internal"
            internal.append(reference)
            resolved_edges.append(reference)
        elif target_path:
            reference["boundary"] = "outgoing"
            external_outgoing.append(reference)
            resolved_edges.append(reference)
        else:
            reference["boundary"] = (
                "external_resource"
                if reference.get("resolution_status") in {"external_resource", "external_library"}
                else "unresolved"
            )
            external_outgoing.append(reference)
        evidence.append(reference)

    for path in selected_files:
        raise_if_cancelled(cancel_event)
        content = contents.get(path)
        if content is None:
            content = _read_text(path)
            if content is None:
                continue
        relative = path.relative_to(repository_root).as_posix()
        lang, _ = classify_file_language(path, content)
        parser_name, parser_route, _ = resolve_language_parser(lang)
        for name in declarations_by_file.get(path, []):
            declarations.add(name)
            declaration_files.setdefault(name, set()).add(relative)
            source_facts_by_file.setdefault(relative, []).append({
                "property": "declaration",
                "value": name,
                "source": "RepositoryDeclarationScanner",
                "evidence": f"{relative}: {name}",
                "file_path": relative,
                "line_number": None,
                "confidence": "syntax",
            })

        if parser_name == "SQLParser":
            extraction = parsed_extractions[path]
            file_extractions[relative] = {
                "language": extraction.language,
                "parser": extraction.parser,
                "status": extraction.status,
                "error": extraction.error,
                "unsupported_statement_count": extraction.unsupported_statement_count,
                "definitions": extraction.definitions,
                "parser_route": parser_route,
            }
            if extraction.source_facts:
                source_facts_by_file.setdefault(relative, []).extend(extraction.source_facts)
            for ref in extraction.references:
                _classify_and_record_reference(dict(ref))
            continue

        if parser_name == "ConfigAndDocExtractor" and lang in CONFIG_DOC_LANGUAGES:
            extraction = parsed_extractions[path]
            file_extractions[relative] = {
                "language": extraction.language,
                "parser": extraction.parser,
                "status": extraction.status,
                "error": extraction.error,
                "unsupported_statement_count": extraction.unsupported_statement_count,
                "definitions": extraction.definitions,
                "parser_route": parser_route,
            }
            if extraction.source_facts:
                source_facts_by_file.setdefault(relative, []).extend(extraction.source_facts)
            for ref in extraction.references:
                _classify_and_record_reference(dict(ref))
            continue

        if parser_name in {"LegacyDependencyResolver", "ProLeapANTLR", "MAPAJCLANTLR"} and lang in {"cobol", "jcl"}:
            extraction = parsed_extractions[path]
            file_extractions[relative] = {
                "language": extraction.language,
                "parser": extraction.parser,
                "status": extraction.status,
                "error": extraction.error,
                "unsupported_statement_count": extraction.unsupported_statement_count,
                "definitions": extraction.definitions,
                "parser_route": parser_route,
            }
            if extraction.source_facts:
                source_facts_by_file.setdefault(relative, []).extend(extraction.source_facts)
            for ref in extraction.references:
                _classify_and_record_reference(dict(ref))

        for reference in imports_by_file.get(path, []):
            item = dict(reference)
            _classify_and_record_reference(item)

        for reference in legacy_by_file.get(path, []):
            _classify_and_record_reference(reference)

    # Check incoming SQL references from non-selected SQL files in the repository
    if sql_objects:
        for path, content in contents.items():
            raise_if_cancelled(cancel_event)
            if path.suffix.casefold() not in SQL_EXTENSIONS or _norm_abs(path) in selected_set:
                continue
            extraction, _ = _cached_file_extraction(
                analysis_cache,
                "sql_extractor_v1",
                path,
                content,
                {
                    "sql_index": sql_index_context,
                    "sqlglot_version": _package_version("sqlglot"),
                },
                lambda: extract_sql_file(
                    path, content, repository_root, sql_objects=sql_objects
                ),
            )
            for ref in extraction.references:
                target_file = ref.get("target_file")
                if target_file and _norm_abs(repository_root / target_file) in selected_set:
                    item = dict(ref)
                    item["boundary"] = "incoming"
                    incoming.append(item)
                    resolved_edges.append(item)

    for selected_path in selected_files:
        raise_if_cancelled(cancel_event)
        selected_relative = selected_path.relative_to(repository_root).as_posix()
        for reference in import_reverse_index.get(selected_relative.casefold(), []):
            if _norm_abs(repository_root / reference["source_file"]) in selected_set:
                continue
            item = dict(reference)
            item["boundary"] = "incoming"
            incoming.append(item)
            resolved_edges.append(item)

    if declarations:
        alternatives = "|".join(re.escape(name) for name in sorted(declarations, key=len, reverse=True)[:150])
        token_pattern = re.compile(rf"\b({alternatives})\b") if alternatives else None
        if token_pattern:
            candidate_limit_reached = False
            for path in repository_files:
                raise_if_cancelled(cancel_event)
                if _norm_abs(path) in selected_set:
                    continue
                content = contents.get(path)
                if content is None:
                    continue
                for line_number, line in enumerate(content.splitlines(), start=1):
                    for match in token_pattern.finditer(line):
                        target_candidates = sorted(declaration_files[match.group(1)])
                        incoming_candidates.append({
                            "source_file": path.relative_to(repository_root).as_posix(),
                            "source_line": line_number,
                            "symbol": match.group(1),
                            "target_symbol": match.group(1),
                            "reference_type": "textual_symbol_reference",
                            "target_file": target_candidates[0] if len(target_candidates) == 1 else None,
                            "target_candidates": target_candidates,
                            "resolution_status": "candidate",
                            "boundary": "incoming",
                            "evidence": line.strip()[:500],
                            "original_statement": line.strip()[:500],
                            "confidence": 0.2,
                            "extraction_method": "textual_candidate",
                            "provenance": "RepositoryTextSearch",
                        })
                        if len(incoming_candidates) >= MAX_INCOMING_REFERENCES:
                            candidate_limit_reached = True
                            break
                    if candidate_limit_reached:
                        break
                if candidate_limit_reached:
                    break

    for path, references in legacy_by_file.items():
        if _norm_abs(path) in selected_set:
            continue
        for reference in references:
            target_file = reference["target_file"]
            if target_file and _norm_abs(repository_root / target_file) in selected_set:
                reference = dict(reference)
                reference["boundary"] = "incoming"
                incoming.append(reference)
                resolved_edges.append(reference)
                continue
            selected_candidates = [
                candidate for candidate in reference["target_candidates"]
                if _norm_abs(repository_root / candidate) in selected_set
            ]
            if selected_candidates:
                reference = dict(reference)
                reference["boundary"] = "incoming"
                reference["selected_target_candidates"] = selected_candidates
                incoming.append(reference)

    incoming_truncated = len(incoming) > MAX_INCOMING_REFERENCES
    candidate_truncated = len(incoming_candidates) >= MAX_INCOMING_REFERENCES
    incoming = incoming[:MAX_INCOMING_REFERENCES]
    incoming_candidates = incoming_candidates[:MAX_INCOMING_REFERENCES]
    selected_outgoing = external_outgoing
    selected_references = selected_outgoing + internal
    unsupported_files = [
        path for path in selected_files
        if _dependency_parser(path)[1].startswith("no extractor registered")
        or _dependency_parser(path)[1] == "unsupported"
    ]
    unsupported_stmt_total = sum(
        item.get("unsupported_statement_count", 0) for item in file_extractions.values()
    )
    resolve_duration = time.monotonic() - resolve_started
    total_duration = time.monotonic() - total_started
    cache_metrics = analysis_cache.stats()
    analysis_cache.close()
    resolved_count = sum(
        item.get("resolution_status") == "resolved" for item in selected_references
    )
    external_library_count = sum(
        item.get("resolution_status") in {"external_library", "external_resource"}
        for item in selected_references
    )
    unresolved_count = sum(
        item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
        for item in selected_references
    )
    LOGGER.info(
        "Cross-reference resolution completed: selected_files=%d indexed_files=%d "
        "imports_processed=%d resolved=%d external_outgoing=%d external_libs=%d "
        "unresolved=%d index_time=%.4fs resolve_time=%.4fs total_time=%.4fs",
        len(selected_files),
        len(repository_files),
        total_imports_processed,
        resolved_count,
        len(external_outgoing),
        external_library_count,
        unresolved_count,
        index_duration,
        resolve_duration,
        total_duration,
    )
    return {
        "internal": internal,
        "outgoing": external_outgoing,
        "incoming": incoming,
        "incoming_candidates": incoming_candidates,
        "resolved_edges": resolved_edges,
        "indexed_source_file_count": len(repository_files),
        "files_scanned": len(contents),
        "files_skipped": skipped_files,
        "imports_processed": total_imports_processed,
        "dependency_statements_extracted": len(selected_references),
        "repository_dependency_statements_extracted": sum(
            len(items) for items in legacy_by_file.values()
        ) + sum(len(items) for items in imports_by_file.values()),
        "resolved_dependency_count": resolved_count,
        "external_library_count": external_library_count,
        "unresolved_reference_count": unresolved_count,
        "ambiguous_reference_count": sum(
            item.get("resolution_status") == "ambiguous" for item in selected_references
        ),
        "unsupported_statement_count": unsupported_stmt_total if not unsupported_files else None,
        "unsupported_file_count": len(unsupported_files),
        "unsupported_files": [
            path.relative_to(repository_root).as_posix() for path in unsupported_files
        ],
        "file_extractions": file_extractions,
        "source_facts": source_facts_by_file,
        "incoming_search_scope": "all indexed repository source files",
        "incoming_search_truncated": incoming_truncated,
        "incoming_candidates_truncated": candidate_truncated,
        "file_index_truncated": truncated,
        "performance": {
            "index_construction_seconds": round(index_duration, 4),
            "reference_resolution_seconds": round(resolve_duration, 4),
            "total_seconds": round(total_duration, 4),
            "import_cache_entries": len(lookup_index.import_cache),
            "parser_file_count": len(parsed_selected),
            "parser_cache_hits": parser_cache_hits,
            "parser_files_reanalyzed": len(parsed_selected) - parser_cache_hits,
            "parser_workers": parser_workers,
            "parser_wall_seconds": round(parser_elapsed, 4),
            "parser_execution_seconds": round(parser_execution_time, 4),
            "parser_files_per_second": round(
                (len(parsed_selected) - parser_cache_hits) / parser_execution_time, 2
            ) if parser_execution_time else 0.0,
            "incoming_import_files_scanned": incoming_import_scan_count,
            "cache": cache_metrics,
        },
        "limitations": [
            "Textual symbol matches are candidates only and are kept separate from confirmed incoming references.",
            "Legacy dependency relationships are syntax-derived and are not compiler-confirmed.",
            "JCL data set names and external/standard library imports are reported as external resources and are not mapped to local files.",
        ] + sorted(set(library_config_warnings)),
    }, evidence


def _legacy_file_status(
    source_path: Path,
    repository_root: Path,
    extraction: Dict[str, Any],
) -> Dict[str, Any]:
    relative_path = source_path.relative_to(repository_root).as_posix()
    language = extraction.get("language") or classify_file_language(source_path)[0]
    if extraction:
        status = extraction.get("status", "empty")
        error = extraction.get("error")
    elif language in {"pl1", "hlasm", "rexx"}:
        status = "partial"
        error = (
            "Only relationship-pattern extraction is available for this legacy language; "
            "structured source facts are not implemented."
        )
    else:
        status = "unsupported"
        error = "No structured analyzer is registered for this legacy language."
    return {
        "language": language,
        "parser": extraction.get("parser") or _dependency_parser(source_path)[1],
        "status": status,
        "error": error,
        "unsupported_statement_count": extraction.get("unsupported_statement_count", 0),
    }


def integrate_legacy_repository_analysis(
    shared_graph: Dict[str, Any],
    repository_root: Path,
) -> Optional[Dict[str, Any]]:
    """Merge indexed legacy relationships and source facts into a full-repository graph."""
    root = repository_root.resolve()
    source_files = sorted(_source_files(root), key=lambda path: str(path).casefold())
    legacy_files = [
        path for path in source_files if path.suffix.casefold() in LEGACY_ALL_EXTENSIONS
    ]
    if not legacy_files:
        return None

    dependency_data, _ = _cross_references(root, source_files)
    relevant_extensions = LEGACY_ALL_EXTENSIONS | SQL_EXTENSIONS
    resolved_references = [
        reference
        for reference in dependency_data["resolved_edges"]
        if Path(reference["source_file"]).suffix.casefold() in relevant_extensions
    ]
    merged_edges = _merge_resolved_reference_edges(
        shared_graph, resolved_references, source_files, root, root
    )

    nodes_by_path = {
        node.get("file_path"): node
        for node in shared_graph.get("nodes", [])
        if isinstance(node, dict) and node.get("type") == "file" and node.get("file_path")
    }
    legacy_source_facts: List[Dict[str, Any]] = []
    for relative_path, facts in dependency_data.get("source_facts", {}).items():
        if Path(relative_path).suffix.casefold() not in relevant_extensions:
            continue
        node = nodes_by_path.get(relative_path)
        if node is None:
            node_id = _file_node_id(relative_path)
            node = {
                "id": node_id,
                "type": "file",
                "name": Path(relative_path).name,
                "file_path": relative_path,
                "qualified_name": None,
                "line_number": None,
                "sources": ["LegacyDependencyResolver"],
                "properties": {
                    "LegacyDependencyResolver": {
                        "kind": "file",
                        "path": relative_path,
                        "external": False,
                    }
                },
                "source_facts": [],
                "original_ids": {"LegacyDependencyResolver": [relative_path]},
                "normalization": {
                    "source": "Integration",
                    "schema_version": str(shared_graph.get("schema_version", "1.0")),
                },
            }
            shared_graph.setdefault("nodes", []).append(node)
            nodes_by_path[relative_path] = node
        node_facts = node.setdefault("source_facts", [])
        seen_facts = {
            (fact.get("property"), fact.get("value"), fact.get("line_number"), fact.get("source"))
            for fact in node_facts if isinstance(fact, dict)
        }
        for fact in facts:
            keyed_fact = {
                **fact,
                "file_path": relative_path,
            }
            fact_key = (
                keyed_fact.get("property"),
                keyed_fact.get("value"),
                keyed_fact.get("line_number"),
                keyed_fact.get("source"),
            )
            if fact_key not in seen_facts:
                seen_facts.add(fact_key)
                node_facts.append(keyed_fact)
            if Path(relative_path).suffix.casefold() in LEGACY_ALL_EXTENSIONS:
                legacy_source_facts.append(keyed_fact)

    relationships = [
        reference
        for reference in dependency_data["internal"] + dependency_data["outgoing"]
        if Path(reference["source_file"]).suffix.casefold() in relevant_extensions
    ]
    legacy_relationships = [
        reference
        for reference in relationships
        if Path(reference["source_file"]).suffix.casefold() in LEGACY_ALL_EXTENSIONS
    ]
    file_statuses = {}
    for path in legacy_files:
        relative_path = path.relative_to(root).as_posix()
        extraction = dependency_data.get("file_extractions", {}).get(relative_path, {})
        file_statuses[relative_path] = _legacy_file_status(path, root, extraction)

    legacy_relative_paths = set(file_statuses)
    legacy_node_ids = {
        node.get("id")
        for path, node in nodes_by_path.items()
        if path in legacy_relative_paths
    }
    legacy_graph_edges = [
        edge for edge in merged_edges.values()
        if edge.get("source") in legacy_node_ids
    ]
    control_flow_edges = [
        edge for edge in legacy_graph_edges
        if str(edge.get("type", "")).casefold()
        in {"performs", "go_to", "conditional_flow"}
    ]
    data_lineage_edges = [
        edge for edge in legacy_graph_edges
        if str(edge.get("type", "")).casefold() in {"reads", "writes", "updates"}
    ]
    summary = {
        "status": (
            "partial"
            if any(item["status"] in {"parse_error", "unsupported", "partial"} for item in file_statuses.values())
            else "success"
        ),
        "legacy_file_count": len(legacy_files),
        "analyzed_file_count": sum(
            item["status"] in {"success", "partial", "empty"}
            for item in file_statuses.values()
        ),
        "resolved_relationship_count": sum(
            item.get("resolution_status") == "resolved" for item in legacy_relationships
        ),
        "relationship_count": len(legacy_relationships),
        "source_fact_count": len(legacy_source_facts),
        "call_edge_count": sum(
            str(edge.get("type", "")).casefold()
            in {"calls", "call", "cics_link", "xctl"}
            for edge in legacy_graph_edges
        ),
        "control_flow_edge_count": len(control_flow_edges),
        "data_lineage_edge_count": len(data_lineage_edges),
        "unresolved_reference_count": sum(
            item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
            for item in legacy_relationships
        ),
        "ambiguous_reference_count": sum(
            item.get("resolution_status") == "ambiguous"
            for item in legacy_relationships
        ),
        "files": file_statuses,
    }
    if not legacy_relationships:
        summary["empty_reason"] = (
            "Legacy files were analyzed, but no supported relationships were found."
        )
    elif summary["status"] == "partial":
        summary["analysis_note"] = (
            "Some legacy files have partial or unsupported analysis; inspect per-file statuses."
        )
    return {
        "summary": summary,
        "relationships": relationships,
        "legacy_relationships": legacy_relationships,
        "source_facts": legacy_source_facts,
        "dependency_data": dependency_data,
        "merged_edges": merged_edges,
    }


def _dependency_parser(path: Path) -> Tuple[str, str]:
    language, _ = classify_file_language(path)
    if language == "text":
        return "documentation", "not applicable"
    _, parser_label, _ = resolve_language_parser(language)
    return language or "unknown", parser_label


def _dependency_diagnostics(
    repository_root: Path,
    selected_files: List[Path],
    dependency_data: Dict[str, Any],
    tool_status: Dict[str, Any],
) -> Dict[str, Any]:
    lsp_statuses = {
        name: status
        for name, status in tool_status.items()
        if name.startswith("LSP:")
    }
    files = []
    for path in selected_files:
        relative = path.relative_to(repository_root).as_posix()
        language, parser = _dependency_parser(path)
        statements = [
            item for item in dependency_data["outgoing"] + dependency_data["internal"]
            if item.get("source_file") == relative
        ]
        incoming = [
            item for item in dependency_data["incoming"]
            if item.get("target_file") == relative
            or relative in item.get("selected_target_candidates", [])
        ]
        candidates = [
            item for item in dependency_data["incoming_candidates"]
            if relative in item.get("target_candidates", [])
        ]
        matching_lsp = {
            name: status
            for name, status in lsp_statuses.items()
            if name.split(":", 2)[1] == language
        }
        skipped = next(
            (item for item in dependency_data["files_skipped"] if item["path"] == relative),
            None,
        )
        extraction = dependency_data.get("file_extractions", {}).get(relative)
        if skipped:
            parser_status = "skipped"
            parser_error = skipped["reason"]
            unsupported_stmt_count = 0
        elif extraction:
            parser_status = extraction.get("status", "success")
            parser_error = extraction.get("error")
            unsupported_stmt_count = extraction.get("unsupported_statement_count", 0)
            if extraction.get("parser"):
                parser = extraction["parser"]
        elif language == "documentation":
            parser_status = "skipped"
            parser_error = None
            unsupported_stmt_count = 0
        elif parser == "unsupported" or parser.startswith("no extractor registered"):
            parser_status = "unsupported"
            parser_error = None
            unsupported_stmt_count = 0
        else:
            parser_status = "success" if statements or incoming else "empty"
            parser_error = None
            unsupported_stmt_count = 0
        no_dependency_reason = None
        if parser_status in {"success", "empty", "complete"} and not statements and not incoming:
            no_dependency_reason = "Parsing completed successfully; no supported dependency statements or incoming references were found."
        files.append({
            "file": relative,
            "language": language,
            "parser": parser,
            "parser_route": extraction.get("parser_route", parser) if extraction else parser,
            "parser_status": parser_status,
            "parser_error": parser_error,
            "unsupported_statement_count": unsupported_stmt_count,
            "dependency_statements_extracted": len(statements),
            "statements": statements,
            "resolved_count": sum(
                item.get("resolution_status") == "resolved" for item in statements
            ),
            "unresolved_count": sum(
                item.get("resolution_status") in {"unresolved", "dynamic"}
                for item in statements
            ),
            "ambiguous_count": sum(
                item.get("resolution_status") == "ambiguous" for item in statements
            ),
            "resolved_targets": sorted({
                item["target_file"] for item in statements if item.get("target_file")
            }),
            "incoming": incoming,
            "incoming_textual_candidates": candidates,
            "incoming_search": {
                "scope": dependency_data["incoming_search_scope"],
                "files_scanned": dependency_data["files_scanned"],
                "truncated": dependency_data["incoming_search_truncated"],
            },
            "lsp": {
                "enabled": bool(matching_lsp),
                "servers": matching_lsp,
            },
            "no_dependency_reason": no_dependency_reason,
        })
    return {
        "indexed_source_file_count": dependency_data["indexed_source_file_count"],
        "files_scanned": dependency_data["files_scanned"],
        "files_skipped": dependency_data["files_skipped"],
        "incoming_search_scope": dependency_data["incoming_search_scope"],
        "incoming_search_truncated": dependency_data["incoming_search_truncated"],
        "file_index_truncated": dependency_data["file_index_truncated"],
        "lsp_reference_count": sum(
            status.get("request_counts", {}).get("references", {}).get("results", 0)
            for status in lsp_statuses.values()
        ),
        "parser_relationship_count": len(dependency_data["resolved_edges"]),
        "files": files,
        "limitations": dependency_data["limitations"],
    }


def _write_json(path: Path, payload: Any) -> None:
    write_json_atomic(path, payload)


def _configured_parser_workers(task_count: int) -> int:
    if task_count <= 1:
        return task_count
    requested = os.environ.get("CUA_ANALYSIS_MAX_WORKERS")
    if requested is None:
        requested_workers = 1
    else:
        try:
            requested_workers = int(requested)
        except ValueError as error:
            raise ValueError("CUA_ANALYSIS_MAX_WORKERS must be an integer from 1 to 8.") from error
        if not 1 <= requested_workers <= 8:
            raise ValueError("CUA_ANALYSIS_MAX_WORKERS must be between 1 and 8.")
    return min(task_count, requested_workers)


def _package_version(name: str) -> Optional[str]:
    try:
        return package_version(name)
    except PackageNotFoundError:
        return None


def _cached_file_extraction(
    cache: AnalysisCache,
    namespace: str,
    path: Path,
    content: str,
    context: Any,
    compute: Callable[[], FileExtractionResult],
) -> Tuple[FileExtractionResult, bool]:
    payload, cache_hit = cache.get_or_compute(
        namespace,
        path,
        content,
        context,
        lambda: asdict(compute()),
    )
    if not isinstance(payload, dict):
        LOGGER.warning(
            "Discarding malformed parser cache payload: namespace=%s path=%s",
            namespace,
            path,
        )
        extraction = compute()
        cache.set(namespace, path, content, context, asdict(extraction))
        return extraction, False
    try:
        return FileExtractionResult(**payload), cache_hit
    except (TypeError, ValueError) as error:
        LOGGER.warning(
            "Discarding incompatible parser cache payload: namespace=%s path=%s error=%s",
            namespace,
            path,
            error,
        )
        extraction = compute()
        cache.set(namespace, path, content, context, asdict(extraction))
        return extraction, False


def _validate_scoped_artifacts(output_dir: Path, has_legacy: bool) -> List[str]:
    expected_shapes: Dict[str, Dict[str, type]] = {
        "shared_graph.json": {"nodes": list, "edges": list},
        "graph.json": {"nodes": list, "edges": list},
        "dependency_graph.json": {
            "internal": list,
            "outgoing_external": list,
            "incoming_external": list,
            "incoming_candidates": list,
            "unresolved": list,
        },
        "call_graph.json": {"edges": list},
        "symbols.json": {"symbols": list},
        "external_dependencies.json": {
            "internal": list,
            "outgoing": list,
            "incoming": list,
            "incoming_candidates": list,
            "resolved_edges": list,
        },
        "internal_dependencies.json": {"edges": list},
        "language_analysis.json": {"languages": dict},
        "evidence.json": {
            "imports": list,
            "source_facts": list,
            "graph_edges": list,
        },
        "merge_report.json": {"tool_status": dict},
        "analysis_manifest.json": {"artifacts": dict},
    }
    if has_legacy:
        expected_shapes.update({
            "legacy_analysis.json": {
                "summary": dict,
                "files": dict,
                "relationships": list,
                "graph_edges": list,
            },
            "source_facts.json": {"source_facts": list},
            "external_references.json": {"references": list},
            "unresolved_references.json": {"references": list},
            "control_flow_graph.json": {"edges": list},
            "data_lineage_graph.json": {"edges": list},
        })

    errors = []
    for filename, shape in expected_shapes.items():
        path = output_dir / filename
        if not path.is_file():
            errors.append(f"{filename} was not generated.")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            errors.append(f"{filename} is not valid JSON: {error}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{filename} must contain a JSON object.")
            continue
        for key, expected_type in shape.items():
            if not isinstance(data.get(key), expected_type):
                errors.append(
                    f"{filename}.{key} must be a {expected_type.__name__}."
                )
    return errors


def run_scoped_analysis(
    repository_root: Path,
    scope: Path,
    output_dir: Path,
    routing_policy: str = "selective",
    cgc_timeout: int = 7200,
    lsp_enabled: bool = True,
    lsp_servers: Optional[Dict[str, str]] = None,
    lsp_timeout: float = 30.0,
    progress: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Analyze only a user-confirmed directory/file and create module-specific outputs."""
    started = time.monotonic()
    started_at = datetime.now(timezone.utc).isoformat()
    raise_if_cancelled(cancel_event)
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

    raise_if_cancelled(cancel_event)
    scope_source_files = _selected_source_files(scope)
    selected_files = list(scope_source_files)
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
    raise_if_cancelled(cancel_event)
    _report_progress(progress, "language_detection", "running")
    languages = detect_repository_languages(analysis_root)
    raise_if_cancelled(cancel_event)
    _report_progress(progress, "language_detection", "completed",
                     languages={key: item.file_count for key, item in languages.languages.items()})
    _report_progress(progress, "capability_routing", "running")
    precomputed_plan = create_routing_plan(
        repository_root=analysis_root,
        detection_report=languages,
        policy=routing_policy,
        lsp_enabled=lsp_enabled,
        lsp_servers=lsp_servers,
    )
    raise_if_cancelled(cancel_event)
    language_routes = {}
    for language in languages.languages:
        analyzer, parser_route, support_level = resolve_language_parser(language)
        language_routes[language] = {
            "primary_analyzer": analyzer,
            "route": parser_route,
            "support_level": support_level,
        }
    _report_progress(
        progress,
        "capability_routing",
        "completed",
        selected_analyzers=precomputed_plan.selected_analyzers,
        reasons=precomputed_plan.reasons,
        language_routes=language_routes,
    )
    _report_progress(
        progress,
        "analyzer_fallback",
        "not_applicable",
        reason="No compatible analyzer fallback has been selected.",
    )
    report_path = output_dir / "merge_report.json"
    fallback_records: List[Dict[str, Any]] = []
    effective_required_analyzers = {
        name for name in precomputed_plan.selected_analyzers if name != "LSP"
    }
    fallback_quality_partial = False

    analyzer_lock = threading.Lock()
    analyzer_states: Dict[str, Dict[str, Any]] = {}
    stage_finalized = False

    def _stage_status_from_summary(summary_status: str) -> str:
        if summary_status == "success":
            return "completed"
        if summary_status == "partial_success":
            return "partial_success"
        if summary_status in {"skipped", "unavailable"}:
            return "not_applicable"
        if summary_status == "failed":
            return summary_status
        return "failed"

    def _on_analyzer_start(tool: str, fallback: bool = False) -> None:
        with analyzer_lock:
            if stage_finalized and not fallback:
                return
            analyzer_states[tool] = {"status": "running", "success": None}
            _report_progress(
                progress,
                "analyzer_execution",
                "running",
                tool=tool,
                analyzers=dict(analyzer_states),
                **({"fallback": True} if fallback else {}),
            )

    def _on_analyzer_finish(tool: str, success: bool, fallback: bool = False) -> None:
        with analyzer_lock:
            if stage_finalized and not fallback:
                return
            analyzer_states[tool] = {
                "status": "completed" if success else "failed",
                "success": bool(success),
            }
            still_running = any(
                item.get("status") == "running" for item in analyzer_states.values()
            )
            if still_running:
                _report_progress(
                    progress,
                    "analyzer_execution",
                    "running",
                    tool=tool,
                    analyzers=dict(analyzer_states),
                    **({"fallback": True} if fallback else {}),
                )
            else:
                # Aggregate interim status without letting an optional analyzer overwrite primary success
                interim_tool_status = {
                    name: {"success": bool(info.get("success"))}
                    for name, info in analyzer_states.items()
                }
                summary = aggregate_analyzer_execution_status(interim_tool_status)
                _report_progress(
                    progress,
                    "analyzer_execution",
                    _stage_status_from_summary(summary["status"]),
                    analyzers=dict(analyzer_states),
                    **({"fallback": True} if fallback else {}),
                )

    def _on_analyzer_complete(summary: Dict[str, Any], fallback: bool = False) -> None:
        nonlocal stage_finalized
        with analyzer_lock:
            stage_finalized = True
            for name, info in summary.get("analyzers", {}).items():
                analyzer_states[name] = dict(info)
            _report_progress(
                progress,
                "analyzer_execution",
                _stage_status_from_summary(summary.get("status", "failed")),
                analyzers=dict(analyzer_states),
                **({"fallback": True} if fallback else {}),
            )

    try:
        raise_if_cancelled(cancel_event)
        analyze_repository(
            repository=analysis_root,
            output_dir=output_dir,
            routing_policy=routing_policy,
            routing_plan=precomputed_plan,
            lsp_enabled=lsp_enabled,
            lsp_servers=lsp_servers,
            lsp_timeout=lsp_timeout,
            cgc_timeout=cgc_timeout,
            legacy_integration_enabled=False,
            lsp_workspace_root=repository_root,
            lsp_selected_files=scope_source_files,
            execution_callbacks={
                "on_start": lambda tool: _on_analyzer_start(tool),
                "on_finish": lambda tool, success: _on_analyzer_finish(tool, success),
                "on_complete": lambda summary: _on_analyzer_complete(summary),
            },
            cancel_event=cancel_event,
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
        if initial_status:
            summary = aggregate_analyzer_execution_status(
                initial_status, initial_plan.get("selected_analyzers")
            )
            _on_analyzer_complete(summary)
        failed_primary = next((
            name for name in ("CodeGraphContext", "Graphify")
            if name in precomputed_plan.selected_analyzers
            and isinstance(initial_status.get(name), dict)
            and initial_status[name].get("success") is False
            and not initial_status[name].get("unavailable")
        ), None)
        if failed_primary:
            fallback_name = (
                "Graphify" if failed_primary == "CodeGraphContext"
                else "CodeGraphContext"
            )
            language_scope = precomputed_plan.scopes.get(
                failed_primary, {}
            ).get("languages", [])
            registry = CapabilityRegistry()
            support_levels = {
                language: registry.supports_language(fallback_name, language)
                for language in language_scope
            }
            fallback_is_compatible = (
                bool(language_scope)
                and fallback_name in precomputed_plan.available_analyzers
                and all(level != "unsupported" for level in support_levels.values())
            )
            if fallback_is_compatible:
                _report_progress(
                    progress,
                    "analyzer_fallback",
                    "running",
                    primary_analyzer=failed_primary,
                    fallback_analyzer=fallback_name,
                    reason=initial_status[failed_primary].get("error")
                    or initial_status[failed_primary].get("reason"),
                )
                optional_analyzers = (
                    ["LSP"] if "LSP" in precomputed_plan.selected_analyzers else []
                )
                fallback_selected = [fallback_name, *optional_analyzers]
                fallback_scope = {
                    fallback_name: {
                        "languages": language_scope,
                        "scope": "whole_repository",
                    },
                }
                for optional_name in optional_analyzers:
                    fallback_scope[optional_name] = precomputed_plan.scopes.get(
                        optional_name, {"languages": list(languages.languages), "scope": "file_level"}
                    )
                fallback_skipped = {
                    name: reason
                    for name, reason in precomputed_plan.skipped_analyzers.items()
                    if name != fallback_name
                }
                fallback_skipped[failed_primary] = (
                    f"Failed; recovery routed to {fallback_name}."
                )
                fallback_plan = replace(
                    precomputed_plan,
                    selected_analyzers=fallback_selected,
                    reasons={
                        fallback_name: (
                            f"Compatible fallback for failed {failed_primary} analysis."
                        ),
                        **(
                            {"LSP": precomputed_plan.reasons.get("LSP", "")}
                            if optional_analyzers else {}
                        ),
                    },
                    scopes=fallback_scope,
                    skipped_analyzers=fallback_skipped,
                    expected_outputs=(
                        ["graphify-out/graph.json"]
                        if fallback_name == "Graphify"
                        else ["codegraphcontext_graph.json"]
                    ),
                )
                fallback_error = None
                try:
                    raise_if_cancelled(cancel_event)
                    analyze_repository(
                        repository=analysis_root,
                        output_dir=output_dir,
                        routing_policy=precomputed_plan.policy,
                        routing_plan=fallback_plan,
                        lsp_enabled=bool(optional_analyzers),
                        lsp_servers=lsp_servers,
                        lsp_timeout=lsp_timeout,
                        cgc_timeout=cgc_timeout,
                        legacy_integration_enabled=False,
                        lsp_workspace_root=repository_root,
                        lsp_selected_files=scope_source_files,
                        execution_callbacks={
                            "on_start": lambda tool: _on_analyzer_start(tool, fallback=True),
                            "on_finish": lambda tool, success: _on_analyzer_finish(
                                tool, success, fallback=True
                            ),
                            "on_complete": lambda summary: _on_analyzer_complete(
                                summary, fallback=True
                            ),
                        },
                        cancel_event=cancel_event,
                    )
                except AnalysisCancelled:
                    raise
                except Exception as error:
                    fallback_error = _format_error(error)
                    LOGGER.exception(
                        "Compatible analyzer fallback failed: primary=%s fallback=%s",
                        failed_primary,
                        fallback_name,
                    )

                retry_report = {}
                retry_manifest = {}
                if fallback_error is None:
                    try:
                        retry_report = json.loads(report_path.read_text(encoding="utf-8"))
                        retry_manifest_path = output_dir / "analysis_manifest.json"
                        retry_manifest = json.loads(
                            retry_manifest_path.read_text(encoding="utf-8")
                        )
                    except (OSError, json.JSONDecodeError) as error:
                        fallback_error = f"Fallback artifacts could not be read: {error}"
                retry_status = retry_report.get("tool_status", {})
                fallback_status = retry_status.get(fallback_name, {})
                fallback_succeeded = (
                    fallback_error is None
                    and isinstance(fallback_status, dict)
                    and fallback_status.get("success") is True
                    and fallback_status.get("normalization_success") is not False
                )
                fallback_record = {
                    "primary_analyzer": failed_primary,
                    "fallback_analyzer": fallback_name,
                    "primary_error": initial_status[failed_primary].get("error")
                    or initial_status[failed_primary].get("reason"),
                    "status": "success" if fallback_succeeded else "failed",
                    "error": fallback_error or fallback_status.get("error"),
                    "language_support": support_levels,
                }
                fallback_records.append(fallback_record)
                if fallback_succeeded:
                    effective_required_analyzers.discard(failed_primary)
                    effective_required_analyzers.add(fallback_name)
                    fallback_quality_partial = any(
                        level not in {"verified"} for level in support_levels.values()
                    )
                if fallback_error is None:
                    retry_status[failed_primary] = initial_status[failed_primary]
                    retry_report["tool_status"] = retry_status
                    retry_report.setdefault("fallbacks", []).append(fallback_record)
                    retry_report.setdefault("warnings", []).append(
                        f"{failed_primary} failed; compatible fallback {fallback_name} "
                        f"{'completed' if fallback_succeeded else 'did not complete'}."
                    )
                    save_merge_report(report_path, retry_report)
                    retry_manifest["tool_status"] = retry_status
                    retry_manifest["routing_plan"] = initial_manifest.get(
                        "routing_plan", retry_manifest.get("routing_plan", {})
                    )
                    retry_manifest.setdefault("fallbacks", []).append(fallback_record)
                    retry_manifest["effective_analyzers"] = fallback_selected
                    write_json_atomic(retry_manifest_path, retry_manifest)
                    retry_summary = aggregate_analyzer_execution_status(
                        retry_status, fallback_selected
                    )
                    _on_analyzer_complete(retry_summary, fallback=True)
                _report_progress(
                    progress,
                    "analyzer_fallback",
                    "completed" if fallback_succeeded else "failed",
                    primary_analyzer=failed_primary,
                    fallback_analyzer=fallback_name,
                    success=fallback_succeeded,
                    error=fallback_record["error"],
                    language_support=support_levels,
                )
            else:
                fallback_record = {
                    "primary_analyzer": failed_primary,
                    "fallback_analyzer": fallback_name,
                    "status": "unsupported",
                    "error": (
                        f"{fallback_name} is unavailable or does not support all languages "
                        f"covered by {failed_primary}."
                    ),
                    "language_support": support_levels,
                }
                fallback_records.append(fallback_record)
                _report_progress(
                    progress,
                    "analyzer_fallback",
                    "unsupported",
                    primary_analyzer=failed_primary,
                    fallback_analyzer=fallback_name,
                    error=fallback_record["error"],
                    language_support=support_levels,
                )
    finally:
        if staging:
            staging.cleanup()

    legacy_parser_files = [
        path for path in scope_source_files
        if classify_file_language(path)[0] in {"cobol", "jcl"}
    ]
    if legacy_parser_files:
        _report_progress(
            progress,
            "analyzer_fallback",
            "running",
            reason="Checking grammar-parser results and the registered legacy syntax fallback.",
            files_processed=0,
            files_failed=0,
        )
    _report_progress(progress, "cross_boundary_references", "running")
    raise_if_cancelled(cancel_event)
    dependency_data, evidence = _cross_references(
        repository_root, scope_source_files, cancel_event=cancel_event
    )
    if legacy_parser_files:
        parser_fallbacks = []
        for path in legacy_parser_files:
            relative = path.relative_to(repository_root).as_posix()
            extraction = dependency_data.get("file_extractions", {}).get(relative, {})
            parser_route = str(extraction.get("parser_route", ""))
            if (
                "fallback" in parser_route.casefold()
                or extraction.get("parser") == "LegacySyntaxExtractor"
                or extraction.get("status") in {"partial", "parse_error"}
            ):
                parser_fallbacks.append({
                    "file": relative,
                    "parser": extraction.get("parser"),
                    "status": extraction.get("status"),
                    "route": parser_route,
                })
        fallback_failures = sum(
            item.get("status") in {"parse_error", "unsupported"}
            for item in parser_fallbacks
        )
        _report_progress(
            progress,
            "analyzer_fallback",
            "completed" if parser_fallbacks else "not_applicable",
            fallback_analyzer=(
                ", ".join(sorted({
                    str(item["parser"]) for item in parser_fallbacks if item.get("parser")
                }))
                if parser_fallbacks else None
            ),
            files_processed=len(parser_fallbacks),
            files_failed=fallback_failures,
            files=parser_fallbacks,
            reason=(
                "Legacy parser fallback results were collected."
                if parser_fallbacks else
                "The primary legacy parser completed without requiring a fallback."
            ),
        )
    _report_progress(progress, "cross_boundary_references", "completed",
                     outgoing=len(dependency_data["outgoing"]),
                     incoming=len(dependency_data["incoming"]))
    _report_progress(progress, "artifact_generation", "running")
    raise_if_cancelled(cancel_event)
    try:
        shared_graph = json.loads((output_dir / "shared_graph.json").read_text(encoding="utf-8"))
        merge_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Analysis did not produce valid graph artifacts: {error}") from error

    nodes = shared_graph.get("nodes", [])
    edges = shared_graph.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise RuntimeError("Shared graph requires node and edge arrays")
    scope_prefix = relative_scope.as_posix().rstrip("/")
    if scope.is_file():
        scope_prefix = relative_scope.parent.as_posix()
    initial_node_by_id = {
        node.get("id"): node for node in nodes if isinstance(node, dict)
    }
    internal_edges = []
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source = initial_node_by_id.get(edge.get("source"), {})
        target = initial_node_by_id.get(edge.get("target"), {})
        if source.get("file_path") and target.get("file_path"):
            internal_edges.append(edge)

    resolved_edge_map = _merge_resolved_reference_edges(
        shared_graph,
        dependency_data["resolved_edges"],
        scope_source_files,
        scope,
        repository_root,
    )
    # Attach extracted source_facts (SQL objects, business rules, declarations, config keys) to file nodes
    nodes_by_rel_path: Dict[str, Dict[str, Any]] = {}
    for node in shared_graph.get("nodes", []):
        if isinstance(node, dict) and node.get("type") == "file" and node.get("file_path"):
            nodes_by_rel_path[str(node["file_path"])] = node
    for rel_path, fact_list in dependency_data.get("source_facts", {}).items():
        if not fact_list:
            continue
        scope_rel = (
            Path(rel_path).relative_to(relative_scope).as_posix()
            if scope.is_dir() and rel_path.startswith(relative_scope.as_posix().rstrip("/") + "/")
            else Path(rel_path).name if scope.is_file() else rel_path
        )
        target_node = nodes_by_rel_path.get(rel_path) or nodes_by_rel_path.get(scope_rel)
        if target_node is None:
            node_id = _file_node_id(rel_path)
            target_node = {
                "id": node_id,
                "type": "file",
                "name": Path(rel_path).name,
                "file_path": rel_path,
                "qualified_name": None,
                "line_number": None,
                "sources": sorted({fact.get("source", "LanguageExtractor") for fact in fact_list}),
                "properties": {"LanguageExtractor": {"kind": "file", "path": rel_path, "external": False}},
                "source_facts": [],
                "original_ids": {"LanguageExtractor": [rel_path]},
                "normalization": {
                    "source": "Integration",
                    "schema_version": str(shared_graph.get("schema_version", "1.0")),
                },
            }
            shared_graph.setdefault("nodes", []).append(target_node)
            nodes_by_rel_path[rel_path] = target_node
        existing_facts = target_node.setdefault("source_facts", [])
        seen_fact_keys = {
            (f.get("property"), f.get("value"), f.get("line_number"), f.get("source"))
            for f in existing_facts if isinstance(f, dict)
        }
        for fact in fact_list:
            fkey = (fact.get("property"), fact.get("value"), fact.get("line_number"), fact.get("source"))
            if fkey not in seen_fact_keys:
                seen_fact_keys.add(fkey)
                existing_facts.append(fact)
            src = fact.get("source")
            if src and src not in target_node.setdefault("sources", []):
                target_node["sources"].append(src)
    internal_edge_ids = {edge.get("id") for edge in internal_edges}
    for reference in dependency_data["internal"]:
        identity = (
            reference["source_file"],
            reference["target_file"],
            reference["type"],
        )
        edge = resolved_edge_map.get(identity)
        if edge and edge.get("id") not in internal_edge_ids:
            internal_edges.append(edge)
            internal_edge_ids.add(edge.get("id"))

    nodes = shared_graph["nodes"]
    edges = shared_graph["edges"]
    metadata = shared_graph.setdefault("metadata", {})
    if not isinstance(metadata, dict):
        raise RuntimeError("Shared graph metadata must be an object")
    resolution_summary = {
        "resolved_relationships": len(resolved_edge_map),
        "internal_relationships": len(dependency_data["internal"]),
        "outgoing_references": len(dependency_data["outgoing"]),
        "incoming_references": len(dependency_data["incoming"]),
        "incoming_textual_candidates": len(dependency_data["incoming_candidates"]),
        "dependency_statements_extracted": dependency_data["dependency_statements_extracted"],
        "resolved_dependencies": dependency_data["resolved_dependency_count"],
        "ambiguous_references": dependency_data["ambiguous_reference_count"],
        "unresolved_references": sum(
            item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
            for item in dependency_data["outgoing"]
        ),
        "repository_files_scanned": dependency_data["files_scanned"],
        "unsupported_file_count": dependency_data["unsupported_file_count"],
    }
    metadata["dependency_resolution"] = resolution_summary
    merge_report["dependency_resolution"] = resolution_summary
    _write_json(report_path, merge_report)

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
    call_edges = []
    for edge in edges:
        if str(edge.get("type", "")).casefold() in {"calls", "call", "cics_link", "xctl"}:
            call_edges.append(edge)

    selected_paths = scope_source_files
    legacy_paths = [
        path for path in selected_paths
        if path.suffix.casefold() in LEGACY_ALL_EXTENSIONS
    ]
    legacy_relative_paths = {
        path.relative_to(repository_root).as_posix() for path in legacy_paths
    }
    legacy_relationships = [
        reference
        for reference in dependency_data["internal"] + dependency_data["outgoing"]
        if reference.get("source_file") in legacy_relative_paths
    ]
    legacy_relationships.extend(
        reference
        for reference in dependency_data["incoming"]
        if reference.get("target_file") in legacy_relative_paths
    )
    legacy_source_facts = [
        {"file_path": relative_path, **fact}
        for relative_path, facts in dependency_data.get("source_facts", {}).items()
        if relative_path in legacy_relative_paths
        for fact in facts
    ]
    legacy_file_statuses = {}
    for relative_path in sorted(legacy_relative_paths):
        source_path = repository_root / relative_path
        extraction = dependency_data.get("file_extractions", {}).get(relative_path, {})
        legacy_file_statuses[relative_path] = _legacy_file_status(
            source_path, repository_root, extraction
        )
    legacy_graph_edges = [
        edge for edge in edges
        if "LegacyDependencyResolver" in edge.get("sources", [])
    ]
    control_flow_edges = [
        edge for edge in legacy_graph_edges
        if str(edge.get("type", "")).casefold() in {"performs", "go_to", "conditional_flow"}
    ]
    data_lineage_edges = [
        edge for edge in legacy_graph_edges
        if str(edge.get("type", "")).casefold() in {"reads", "writes", "updates"}
    ]
    legacy_parse_failures = [
        path for path, item in legacy_file_statuses.items()
        if item["status"] in {"parse_error", "unsupported", "partial"}
    ]
    legacy_summary = {
        "status": "partial" if legacy_parse_failures else "success",
        "analyzed_file_count": len(legacy_paths),
        "relationship_count": len(legacy_relationships),
        "incoming_reference_count": sum(
            item.get("boundary") == "incoming" for item in legacy_relationships
        ),
        "outgoing_reference_count": sum(
            item.get("boundary") != "incoming" for item in legacy_relationships
        ),
        "resolved_relationship_count": sum(
            item.get("resolution_status") == "resolved" for item in legacy_relationships
        ),
        "unresolved_reference_count": sum(
            item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
            for item in legacy_relationships
        ),
        "ambiguous_reference_count": sum(
            item.get("resolution_status") == "ambiguous" for item in legacy_relationships
        ),
        "source_fact_count": len(legacy_source_facts),
        "call_edge_count": sum(
            str(edge.get("type", "")).casefold() in {"calls", "call", "cics_link", "xctl"}
            for edge in legacy_graph_edges
        ),
        "control_flow_edge_count": len(control_flow_edges),
        "data_lineage_edge_count": len(data_lineage_edges),
        "files": legacy_file_statuses,
    }
    if not legacy_relationships:
        legacy_summary["empty_reason"] = (
            "Legacy files were analyzed, but no supported relationships were found."
        )
        if legacy_parse_failures:
            legacy_summary["empty_reason"] += (
                " Some files have partial or unsupported analysis; inspect per-file statuses."
            )
    elif legacy_parse_failures:
        legacy_summary["analysis_note"] = (
            "Some legacy files have partial or unsupported analysis; inspect per-file statuses."
        )

    manifest = json.loads((output_dir / "analysis_manifest.json").read_text(encoding="utf-8"))
    tool_status = merge_report.setdefault("tool_status", {})
    sql_extractions = [
        item for item in dependency_data.get("file_extractions", {}).values()
        if item.get("language") == "sql"
    ]
    if sql_extractions:
        sql_ok = any(item.get("status") in {"success", "partial", "empty"} for item in sql_extractions)
        sql_partial = any(
            item.get("status") in {"partial", "parse_error", "unsupported"}
            for item in sql_extractions
        )
        tool_status["SQLParser"] = {
            "success": sql_ok,
            "state": "failed" if not sql_ok else "partial" if sql_partial else "success",
            "partial": sql_partial,
            "file_count": len(sql_extractions),
        }
    config_extractions = [
        item for item in dependency_data.get("file_extractions", {}).values()
        if item.get("language") in CONFIG_DOC_LANGUAGES
    ]
    if config_extractions:
        cfg_ok = any(item.get("status") in {"success", "partial", "empty"} for item in config_extractions)
        cfg_partial = any(
            item.get("status") in {"partial", "parse_error", "unsupported"}
            for item in config_extractions
        )
        tool_status["ConfigAndDocExtractor"] = {
            "success": cfg_ok,
            "state": "failed" if not cfg_ok else "partial" if cfg_partial else "success",
            "partial": cfg_partial,
            "file_count": len(config_extractions),
        }
    legacy_has_results = False
    legacy_execution_partial = False
    if legacy_paths:
        legacy_has_results = any(
            item["status"] not in {"parse_error", "unsupported"}
            for item in legacy_file_statuses.values()
        )
        legacy_execution_partial = any(
            item["status"] in {"parse_error", "unsupported"}
            or (
                item["status"] == "partial"
                and not str(item.get("error") or "").startswith(
                    "Only relationship-pattern extraction is available"
                )
            )
            for item in legacy_file_statuses.values()
        )
        tool_status["LegacyDependencyResolver"] = {
            "success": legacy_has_results,
            "state": (
                "failed" if not legacy_has_results
                else "partial" if legacy_execution_partial
                else "success"
            ),
            "coverage_state": legacy_summary["status"],
            "partial": legacy_execution_partial,
            "file_count": len(legacy_paths),
            "relationship_count": len(legacy_relationships),
            "source_fact_count": len(legacy_source_facts),
            "error": (
                "No legacy file could be analyzed."
                if not legacy_has_results else None
            ),
        }
        metadata["legacy_analysis"] = legacy_summary
        merge_report["legacy_analysis"] = legacy_summary
    required_tools = set(effective_required_analyzers)
    if legacy_paths:
        required_tools.add("LegacyDependencyResolver")
    if sql_extractions:
        required_tools.add("SQLParser")
    if config_extractions:
        required_tools.add("ConfigAndDocExtractor")
    failed_tools = {
        name: (
            tool_status.get(name, {}).get("error")
            or tool_status.get(name, {}).get("reason")
            or "Required analyzer did not produce a status."
        )
        for name in sorted(required_tools)
        if not isinstance(tool_status.get(name), dict)
        or tool_status[name].get("success") is not True
    }
    successful_tools = [
        name for name, analyzer_status in tool_status.items()
        if isinstance(analyzer_status, dict)
        and analyzer_status.get("success") is True
        and not analyzer_status.get("skipped")
    ]
    required_partial = any(
        isinstance(tool_status.get(name), dict)
        and (
            tool_status[name].get("partial")
            or tool_status[name].get("state") == "partial"
        )
        for name in required_tools
    )
    if failed_tools:
        status = "partial" if any(
            isinstance(tool_status.get(name), dict)
            and tool_status[name].get("success") is True
            for name in required_tools
        ) else "failed"
    elif required_partial or fallback_quality_partial:
        status = "partial"
    else:
        status = "success" if required_tools else "failed"
    merge_report["tool_status"] = tool_status
    if fallback_records:
        merge_report["fallbacks"] = fallback_records
    analyzer_progress = {
        name: {
            "status": (
                "not_applicable" if analyzer_status.get("skipped")
                else "unsupported" if analyzer_status.get("unavailable")
                else "failed" if analyzer_status.get("success") is not True
                else "partial_success" if (
                    analyzer_status.get("partial")
                    or analyzer_status.get("state") == "partial"
                )
                else "completed"
            ),
            "success": analyzer_status.get("success"),
            **({
                "unsupported_capabilities": analyzer_status["unsupported_capabilities"]
            } if analyzer_status.get("unsupported_capabilities") else {}),
            **({
                "feature_errors": analyzer_status["feature_errors"]
            } if analyzer_status.get("feature_errors") else {}),
            **({
                "reason": analyzer_status.get("reason") or analyzer_status.get("error")
            } if analyzer_status.get("reason") or analyzer_status.get("error") else {}),
        }
        for name, analyzer_status in tool_status.items()
        if isinstance(analyzer_status, dict)
    }
    analyzer_execution_summary = {
        "status": (
            "success" if status == "success"
            else "partial_success" if status == "partial"
            else "failed"
        ),
        "analyzers": analyzer_progress,
        "required_analyzers": sorted(required_tools),
        "fallbacks": fallback_records,
    }
    merge_report["analyzer_execution"] = analyzer_execution_summary
    metadata["tool_status"] = tool_status
    metadata["analyzer_execution"] = analyzer_execution_summary
    metadata["analysis_status"] = status
    failed_file_count = sum(
        item.get("status") in {"parse_error", "unsupported"}
        for item in legacy_file_statuses.values()
    )
    failed_file_count += sum(
        item.get("status") in {"parse_error", "unsupported"}
        for item in dependency_data.get("file_extractions", {}).values()
    )
    _report_progress(
        progress,
        "analyzer_execution",
        "failed" if status == "failed"
        else "partial_success" if status == "partial"
        else "completed",
        analyzers=analyzer_progress,
        primary_analyzer=", ".join(sorted(
            required_tools
            | {
                route["primary_analyzer"]
                for route in language_routes.values()
            }
        )),
        fallback_analyzer=", ".join(
            sorted({item["fallback_analyzer"] for item in fallback_records})
        ) or None,
        files_processed=len(scope_source_files),
        files_failed=failed_file_count,
        symbols_extracted=len(symbol_records),
        relationships_extracted=len(edges),
        resolved_references=dependency_data["resolved_dependency_count"],
        unresolved_references=dependency_data["unresolved_reference_count"],
        execution_time_seconds=round(time.monotonic() - started, 3),
    )
    manifest.update({
        "repository": str(repository_root),
        "repository_name": repository_root.name,
        "selected_module": scope.name,
        "selected_path": relative_scope.as_posix(),
        "scope": {
            "path": relative_scope.as_posix(),
            "type": "file" if scope.is_file() else "directory",
            "source_files": len(scope_source_files),
            "analyzed_file_count": len(scope_source_files),
            "skipped_file_count": len(dependency_data["files_skipped"]),
            "not_deep_analyzed_file_count": max(
                0, dependency_data["indexed_source_file_count"] - len(scope_source_files)
            ),
            "selection_restricted": True,
            "external_dependency_search": (
                "all indexed source files, language-specific imports and legacy dependencies"
            ),
        },
        "analysis_started_at": started_at,
        "analysis_duration_seconds": round(time.monotonic() - started, 3),
        "analysis_status": status,
        "tool_status": tool_status,
        "analyzer_execution": analyzer_execution_summary,
        "selected_tools": successful_tools,
        "effective_analyzers": sorted(required_tools),
        "language_routes": language_routes,
        "fallbacks": fallback_records,
        "tool_errors": failed_tools,
        "detected_languages": languages.to_dict(),
        "cross_boundary_reference_search": {
            "indexed_source_file_count": dependency_data["indexed_source_file_count"],
            "files_scanned": dependency_data["files_scanned"],
            "files_skipped": dependency_data["files_skipped"],
            "incoming_search_scope": dependency_data["incoming_search_scope"],
            "incoming_search_truncated": dependency_data["incoming_search_truncated"],
            "incoming_candidates_truncated": dependency_data["incoming_candidates_truncated"],
            "file_index_truncated": dependency_data["file_index_truncated"],
        },
        "dependency_resolution": resolution_summary,
        "performance": {
            "cross_reference_extraction": dependency_data["performance"],
        },
    })
    manifest["artifacts"] = {
        **manifest.get("artifacts", {}),
        "graph": str(output_dir / "graph.json"),
        "dependency_graph": str(output_dir / "dependency_graph.json"),
        "call_graph": str(output_dir / "call_graph.json"),
        "symbols": str(output_dir / "symbols.json"),
        "external_dependencies": str(output_dir / "external_dependencies.json"),
        "dependency_diagnostics": str(output_dir / "dependency_diagnostics.json"),
        "internal_dependencies": str(output_dir / "internal_dependencies.json"),
        "language_analysis": str(output_dir / "language_analysis.json"),
        "evidence": str(output_dir / "evidence.json"),
        "report": str(output_dir / "CGC_REPORT.md"),
    }
    if legacy_paths:
        manifest["artifacts"].update({
            "legacy_analysis": str(output_dir / "legacy_analysis.json"),
            "source_facts": str(output_dir / "source_facts.json"),
            "external_references": str(output_dir / "external_references.json"),
            "unresolved_references": str(output_dir / "unresolved_references.json"),
            "control_flow_graph": str(output_dir / "control_flow_graph.json"),
            "data_lineage_graph": str(output_dir / "data_lineage_graph.json"),
        })

    _write_json(output_dir / "shared_graph.json", shared_graph)
    _write_json(output_dir / "graph.json", shared_graph)
    _write_json(output_dir / "dependency_graph.json", {
        "internal": internal_edges,
        "outgoing_external": dependency_data["outgoing"],
        "incoming_external": dependency_data["incoming"],
        "incoming_candidates": dependency_data["incoming_candidates"],
        "unresolved": [
            item for item in dependency_data["outgoing"]
            if item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
        ],
        "limitations": dependency_data["limitations"],
    })
    _write_json(output_dir / "call_graph.json", {"edges": call_edges})
    if legacy_paths:
        legacy_outgoing = [
            item for item in dependency_data["outgoing"]
            if item.get("source_file") in legacy_relative_paths
        ]
        legacy_incoming = [
            item for item in dependency_data["incoming"]
            if item.get("target_file") in legacy_relative_paths
        ]
        unresolved_legacy = [
            item for item in legacy_relationships
            if item.get("resolution_status") in {"unresolved", "ambiguous", "dynamic"}
        ]
        _write_json(output_dir / "legacy_analysis.json", {
            "summary": legacy_summary,
            "files": legacy_file_statuses,
            "relationships": legacy_relationships,
            "graph_edges": legacy_graph_edges,
        })
        _write_json(output_dir / "source_facts.json", {
            "source_facts": legacy_source_facts,
        })
        _write_json(output_dir / "external_references.json", {
            "references": legacy_outgoing + legacy_incoming,
        })
        _write_json(output_dir / "unresolved_references.json", {
            "references": unresolved_legacy,
        })
        _write_json(output_dir / "control_flow_graph.json", {
            "edges": control_flow_edges,
            "empty_reason": (
                None if control_flow_edges else
                "No supported PERFORM, GO TO, or conditional-flow relationships were found."
            ),
        })
        _write_json(output_dir / "data_lineage_graph.json", {
            "edges": data_lineage_edges,
            "empty_reason": (
                None if data_lineage_edges else
                "No direction-specific READS, WRITES, or UPDATES relationships were resolved."
            ),
        })
    _write_json(output_dir / "symbols.json", {"symbols": symbol_records})
    _write_json(output_dir / "external_dependencies.json", dependency_data)
    _write_json(
        output_dir / "dependency_diagnostics.json",
        _dependency_diagnostics(
            repository_root,
            scope_source_files,
            dependency_data,
            tool_status,
        ),
    )
    _write_json(output_dir / "internal_dependencies.json", {"edges": internal_edges})
    _write_json(output_dir / "language_analysis.json", {
        "scope": relative_scope.as_posix(),
        "languages": languages.to_dict(),
    })
    all_source_facts: List[Dict[str, Any]] = []
    for fact_list in dependency_data.get("source_facts", {}).values():
        all_source_facts.extend(fact_list)
    for edge in edges:
        for ef in edge.get("source_facts", []):
            all_source_facts.append(ef)
    _write_json(output_dir / "evidence.json", {
        "imports": evidence,
        "source_facts": all_source_facts,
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
    shared_visualization = output_dir / "shared_graph.html"
    shared_visualization.write_text(
        render_shared_graph_visualization(shared_graph), encoding="utf-8"
    )
    manifest["artifacts"]["shared_graph_visualization"] = str(shared_visualization)
    _write_json(report_path, merge_report)

    classes = [item for item in symbol_records if item.get("type") == "class"]
    functions = [item for item in symbol_records if item.get("type") in {"function", "method"}]
    report_lines = [
        f"# Analysis report: {scope.name}",
        "",
        f"- Repository: `{repository_root.name}`",
        f"- Selected path: `{relative_scope.as_posix()}`",
        f"- Analysis status: **{status}**",
        f"- Analyzed source files: {len(scope_source_files)}",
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
        f"- Incoming confirmed references: {len(dependency_data['incoming'])}",
        f"- Incoming textual candidates (unconfirmed): {len(dependency_data['incoming_candidates'])}",
        f"- Dependency statements extracted: {dependency_data['dependency_statements_extracted']}",
        f"- Resolved dependencies: {dependency_data['resolved_dependency_count']}",
        f"- Unresolved or dynamic references: {dependency_data['unresolved_reference_count']}",
        f"- Ambiguous references: {dependency_data['ambiguous_reference_count']}",
        f"- Dependency files scanned: {dependency_data['files_scanned']}",
    ]
    if legacy_paths:
        report_lines.extend([
            "",
            "## Legacy analysis",
            "",
            f"- Legacy files analyzed: {legacy_summary['analyzed_file_count']}",
            f"- Relationships extracted: {legacy_summary['relationship_count']}",
            f"- Resolved relationships: {legacy_summary['resolved_relationship_count']}",
            f"- Unresolved references: {legacy_summary['unresolved_reference_count']}",
            f"- Source facts: {legacy_summary['source_fact_count']}",
        ])
        if legacy_summary.get("empty_reason"):
            report_lines.append(f"- Note: {legacy_summary['empty_reason']}")
    report_lines.extend(["", "## Main classes", ""])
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
    _report_progress(progress, "final_validation", "running")
    validation_errors = _validate_scoped_artifacts(output_dir, bool(legacy_paths))
    if validation_errors:
        previous_status = status
        validation_error = "Generated artifacts failed validation: " + "; ".join(
            validation_errors
        )
        status = "failed"
        manifest["analysis_status"] = status
        manifest["artifact_validation"] = {
            "status": "failed",
            "errors": validation_errors,
        }
        merge_report["analysis_status"] = status
        merge_report["artifact_validation"] = manifest["artifact_validation"]
        report_file = output_dir / "CGC_REPORT.md"
        report_text = report_file.read_text(encoding="utf-8")
        report_text = report_text.replace(
            f"- Analysis status: **{previous_status}**",
            "- Analysis status: **failed**",
        )
        report_text += f"\n## Artifact validation\n\n- Failed: {validation_error}\n"
        report_file.write_text(report_text, encoding="utf-8")
        _write_json(report_path, merge_report)
        _write_json(output_dir / "analysis_manifest.json", manifest)
        _report_progress(
            progress,
            "artifact_generation",
            "failed",
            error=validation_error,
        )
        _report_progress(
            progress,
            "final_validation",
            "failed",
            errors=validation_errors,
        )
        return {
            "status": "failed",
            "error": validation_error,
            "output_dir": str(output_dir),
            "manifest": manifest,
            "merge_report": merge_report,
            "artifacts": manifest["artifacts"],
            "analysis_duration_seconds": round(time.monotonic() - started, 3),
            "graph": shared_graph,
        }
    manifest["artifact_validation"] = {"status": "success"}
    manifest["analysis_duration_seconds"] = round(time.monotonic() - started, 3)
    merge_report["artifact_validation"] = manifest["artifact_validation"]
    metadata["artifact_validation"] = manifest["artifact_validation"]
    (output_dir / "CGC_REPORT.md").write_text(
        (output_dir / "CGC_REPORT.md").read_text(encoding="utf-8")
        + "\n## Artifact validation\n\n- Status: success\n",
        encoding="utf-8",
    )
    _write_json(report_path, merge_report)
    _write_json(output_dir / "analysis_manifest.json", manifest)
    _report_progress(
        progress,
        "final_validation",
        "completed",
        artifact_validation="success",
    )
    return {
        "status": status,
        "output_dir": str(output_dir),
        "manifest": manifest,
        "merge_report": merge_report,
        "artifacts": manifest["artifacts"],
        "analysis_duration_seconds": manifest["analysis_duration_seconds"],
        "graph": shared_graph,
    }

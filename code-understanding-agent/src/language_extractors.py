"""Dedicated deterministic relationship and source-fact extractors for SQL, Config, and Docs."""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml

VALID_PARSE_STATUSES = frozenset({
    "success",
    "partial",
    "unsupported",
    "parse_error",
    "skipped",
    "empty",
})

SQL_KEYWORDS = frozenset({
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS",
    "ON", "AND", "OR", "NOT", "IN", "IS", "NULL", "AS", "INTO", "VALUES", "SET",
    "UPDATE", "DELETE", "INSERT", "CREATE", "ALTER", "DROP", "TABLE", "VIEW",
    "INDEX", "TRIGGER", "PROCEDURE", "FUNCTION", "IF", "EXISTS", "OR", "REPLACE",
    "TEMPORARY", "TEMP", "BEGIN", "END", "RETURN", "RETURNS", "DECLARE", "CALL",
    "EXEC", "EXECUTE", "GROUP", "BY", "ORDER", "HAVING", "LIMIT", "OFFSET",
    "UNION", "ALL", "DISTINCT", "CASE", "WHEN", "THEN", "ELSE", "DUAL",
})

_SQL_CREATE_PATTERN = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMPORARY\s+|TEMP\s+)?"
    r"(?P<kind>TABLE|MATERIALIZED\s+VIEW|VIEW|PROCEDURE|FUNCTION|TRIGGER|INDEX)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>[`\"\[\]\w.]+)",
    re.IGNORECASE,
)
_SQL_TABLE_REF_PATTERN = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|ALTER\s+TABLE|REFERENCES|ON)\s+"
    r"(?P<name>[`\"\[\]\w.]+)",
    re.IGNORECASE,
)
_SQL_CALL_PATTERN = re.compile(
    r"\b(?:CALL|EXEC|EXECUTE)\s+(?P<name>[`\"\[\]\w.]+)\s*(?:\(|;|$|\s)",
    re.IGNORECASE,
)
_SQL_CHECK_RULE_PATTERN = re.compile(
    r"\bCHECK\s*\((?P<rule>[^;)]+)\)",
    re.IGNORECASE,
)
_SQL_FK_PATTERN = re.compile(
    r"\bFOREIGN\s+KEY\s*\([^)]+\)\s*REFERENCES\s+(?P<target>[`\"\[\]\w.]+)",
    re.IGNORECASE,
)
_MD_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_MD_HEADING_PATTERN = re.compile(r"^(#{1,4})\s+(.+?)\s*$", re.MULTILINE)


@dataclass
class FileExtractionResult:
    file_path: str
    language: str
    parser: str
    status: str
    error: Optional[str] = None
    unsupported_statement_count: int = 0
    definitions: List[Dict[str, Any]] = field(default_factory=list)
    references: List[Dict[str, Any]] = field(default_factory=list)
    source_facts: List[Dict[str, Any]] = field(default_factory=list)


def _clean_sql_identifier(raw: str) -> str:
    cleaned = raw.strip().strip("`\"[]").rstrip(",;(")
    return cleaned


def _strip_sql_comments_preserve_lines(content: str) -> str:
    # Replace block comments with equivalent newlines so line numbers stay exact
    def _block_repl(match: re.Match) -> str:
        return "\n" * match.group(0).count("\n")

    without_block = re.sub(r"/\*.*?\*/", _block_repl, content, flags=re.DOTALL)
    lines = []
    for line in without_block.splitlines():
        # Strip single-line -- comments outside single quotes (simple deterministic split)
        in_quote = False
        cut = len(line)
        for idx, ch in enumerate(line):
            if ch == "'":
                in_quote = not in_quote
            elif not in_quote and ch == "-" and idx + 1 < len(line) and line[idx + 1] == "-":
                cut = idx
                break
        lines.append(line[:cut])
    return "\n".join(lines)


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _make_fact(
    prop: str,
    value: Any,
    source: str,
    evidence: str,
    file_path: str,
    line_number: Optional[int],
    confidence: str = "syntax",
) -> Dict[str, Any]:
    return {
        "property": prop,
        "value": str(value),
        "source": source,
        "evidence": evidence[:500],
        "file_path": file_path,
        "line_number": line_number,
        "confidence": confidence,
    }


def _make_reference(
    source_file: str,
    source_line: int,
    symbol: str,
    reference_type: str,
    relation: str,
    target_file: Optional[str],
    target_candidates: List[str],
    target_kind: str,
    resolution_status: str,
    provenance: str,
    evidence: str,
    extraction_method: str = "syntax_parser",
    confidence: float = 0.9,
) -> Dict[str, Any]:
    return {
        "source_file": source_file,
        "source_line": source_line,
        "symbol": symbol,
        "target_symbol": symbol,
        "reference_type": reference_type,
        "type": relation,
        "target_file": target_file,
        "target_candidates": sorted(set(target_candidates)),
        "target_kind": target_kind,
        "target_line": None,
        "resolution_status": resolution_status,
        "confidence": confidence,
        "extraction_method": extraction_method,
        "provenance": provenance,
        "evidence": evidence.strip()[:500],
        "original_statement": evidence.strip()[:500],
    }


def index_sql_definitions(
    path: Path,
    content: str,
    repository_root: Path,
) -> List[Dict[str, Any]]:
    """Fast single-pass SQL DDL definition scanner for repository-wide object resolution."""
    cleaned = _strip_sql_comments_preserve_lines(content)
    rel = path.relative_to(repository_root).as_posix()
    defs: List[Dict[str, Any]] = []
    for match in _SQL_CREATE_PATTERN.finditer(cleaned):
        kind = " ".join(match.group("kind").lower().split())
        name = _clean_sql_identifier(match.group("name"))
        if not name or name.upper() in SQL_KEYWORDS:
            continue
        defs.append({
            "name": name,
            "kind": kind,
            "file": rel,
            "path": path,
            "line": _line_number(cleaned, match.start()),
        })
    return defs


def _check_sql_syntax_errors(cleaned: str) -> Optional[str]:
    """Detect obvious malformed SQL syntax (unbalanced quotes/parentheses or invalid tokens)."""
    depth = 0
    in_single = False
    for ch in cleaned:
        if ch == "'":
            in_single = not in_single
        elif not in_single:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return "Unmatched closing parenthesis ')' in SQL"
    if in_single:
        return "Unterminated string literal in SQL"
    if depth != 0:
        return "Unbalanced parentheses in SQL"
    return None


def extract_sql_file(
    path: Path,
    content: str,
    repository_root: Path,
    sql_objects: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> FileExtractionResult:
    """Extract SQL definitions, table/view dependencies, stored procedure calls, and business rules."""
    rel = path.relative_to(repository_root).as_posix()
    cleaned = _strip_sql_comments_preserve_lines(content)
    if not cleaned.strip():
        return FileExtractionResult(
            file_path=rel,
            language="sql",
            parser="SQLParser",
            status="empty",
        )

    provenance = "SQLParser"
    extraction_method = "sql_syntax_parser"
    syntax_error = _check_sql_syntax_errors(cleaned)
    unsupported_count = 0

    # Optional sqlglot validation/AST enhancement when installed
    try:
        import sqlglot  # type: ignore
        try:
            sqlglot.parse(cleaned)
            provenance = "SQLGlotParser"
            extraction_method = "sqlglot_ast"
        except Exception as err:
            syntax_error = syntax_error or str(err)
            unsupported_count += 1
    except ImportError:
        pass

    definitions: List[Dict[str, Any]] = []
    references: List[Dict[str, Any]] = []
    facts: List[Dict[str, Any]] = []
    defined_in_file: Set[str] = set()
    lines = content.splitlines()

    def _line_text(line_no: int) -> str:
        return lines[line_no - 1].strip() if 0 < line_no <= len(lines) else ""

    for match in _SQL_CREATE_PATTERN.finditer(cleaned):
        kind = " ".join(match.group("kind").lower().split())
        name = _clean_sql_identifier(match.group("name"))
        if not name or name.upper() in SQL_KEYWORDS:
            continue
        line_no = _line_number(cleaned, match.start())
        defined_in_file.add(name.casefold())
        definitions.append({"name": name, "kind": kind, "line": line_no, "file": rel})
        facts.append(_make_fact(
            f"sql_{kind.replace(' ', '_')}_definition",
            name,
            provenance,
            _line_text(line_no) or match.group(0),
            rel,
            line_no,
        ))

    def _resolve_sql_target(symbol_name: str) -> Tuple[Optional[str], List[str], str, str]:
        key = symbol_name.casefold()
        short_key = symbol_name.rsplit(".", 1)[-1].casefold()
        entries = (sql_objects or {}).get(key) or (sql_objects or {}).get(short_key) or []
        candidate_files = sorted({entry["file"] for entry in entries})
        target_kind = entries[0]["kind"] if entries else "table"
        if len(candidate_files) == 1:
            return candidate_files[0], candidate_files, target_kind, "resolved"
        if len(candidate_files) > 1:
            return None, candidate_files, target_kind, "ambiguous"
        if key.startswith(("information_schema.", "pg_catalog.", "sys.", "mysql.")):
            return None, [], target_kind, "external_resource"
        return None, [], target_kind, "unresolved"

    # Extract view body dependencies & table references
    seen_refs: Set[Tuple[int, str, str]] = set()
    for match in _SQL_TABLE_REF_PATTERN.finditer(cleaned):
        name = _clean_sql_identifier(match.group("name"))
        if not name or name.upper() in SQL_KEYWORDS or name.isdigit() or name.startswith("("):
            continue
        line_no = _line_number(cleaned, match.start())
        # Avoid counting the CREATE TABLE <name> itself as a self-reference
        line_txt = _line_text(line_no)
        if re.match(r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?TABLE\b", line_txt, re.IGNORECASE) and name.casefold() in defined_in_file:
            continue
        target_file, candidates, target_kind, res_status = _resolve_sql_target(name)
        relation = "DEPENDS_ON_VIEW" if "view" in target_kind else "REFERENCES_TABLE"
        ref_key = (line_no, name.casefold(), relation)
        if ref_key in seen_refs:
            continue
        seen_refs.add(ref_key)
        references.append(_make_reference(
            rel, line_no, name,
            "sql_view_dependency" if relation == "DEPENDS_ON_VIEW" else "sql_table_reference",
            relation, target_file, candidates, target_kind, res_status,
            provenance, line_txt or match.group(0), extraction_method,
            confidence=0.92 if res_status == "resolved" else 0.5,
        ))
        facts.append(_make_fact(
            "sql_table_reference",
            name,
            provenance,
            line_txt or match.group(0),
            rel,
            line_no,
        ))

    # Extract stored procedure / function CALL / EXEC statements -> Call Graph edges
    for match in _SQL_CALL_PATTERN.finditer(cleaned):
        name = _clean_sql_identifier(match.group("name"))
        if not name or name.upper() in SQL_KEYWORDS:
            continue
        line_no = _line_number(cleaned, match.start())
        target_file, candidates, _, res_status = _resolve_sql_target(name)
        line_txt = _line_text(line_no)
        ref_key = (line_no, name.casefold(), "CALLS")
        if ref_key in seen_refs:
            continue
        seen_refs.add(ref_key)
        references.append(_make_reference(
            rel, line_no, name, "sql_procedure_call", "CALLS",
            target_file, candidates, "procedure", res_status,
            provenance, line_txt or match.group(0), extraction_method,
            confidence=0.92 if res_status == "resolved" else 0.5,
        ))
        facts.append(_make_fact(
            "sql_procedure_call",
            name,
            provenance,
            line_txt or match.group(0),
            rel,
            line_no,
        ))

    # Extract business rules (CHECK constraints, FOREIGN KEY constraints)
    for match in _SQL_CHECK_RULE_PATTERN.finditer(cleaned):
        line_no = _line_number(cleaned, match.start())
        facts.append(_make_fact(
            "business_rule",
            match.group("rule").strip(),
            provenance,
            _line_text(line_no) or match.group(0),
            rel,
            line_no,
        ))
    for match in _SQL_FK_PATTERN.finditer(cleaned):
        line_no = _line_number(cleaned, match.start())
        facts.append(_make_fact(
            "foreign_key_constraint",
            _clean_sql_identifier(match.group("target")),
            provenance,
            _line_text(line_no) or match.group(0),
            rel,
            line_no,
        ))

    status = "parse_error" if syntax_error and not (definitions or references or facts) else (
        "partial" if syntax_error else ("success" if (definitions or references or facts) else "empty")
    )
    return FileExtractionResult(
        file_path=rel,
        language="sql",
        parser=provenance,
        status=status,
        error=syntax_error,
        unsupported_statement_count=unsupported_count,
        definitions=definitions,
        references=references,
        source_facts=facts,
    )


def _resolve_relative_repo_file(
    raw_ref: str,
    source_path: Path,
    repository_root: Path,
    file_index: Dict[str, Path],
) -> Optional[str]:
    clean = raw_ref.strip().strip("\"'").split("#", 1)[0].split("?", 1)[0].replace("\\", "/")
    if not clean or "://" in clean or clean.startswith("#"):
        return None
    candidate = (source_path.parent / clean)
    try:
        rel_candidate = candidate.resolve().relative_to(repository_root.resolve()).as_posix().casefold()
        if rel_candidate in file_index:
            return file_index[rel_candidate].relative_to(repository_root).as_posix()
    except (OSError, ValueError):
        pass
    norm = clean.lstrip("./").casefold()
    if norm in file_index:
        return file_index[norm].relative_to(repository_root).as_posix()
    return None


def extract_config_or_doc_file(
    path: Path,
    content: str,
    language: str,
    repository_root: Path,
    file_index: Dict[str, Path],
) -> FileExtractionResult:
    """Extract structured facts and dependencies from YAML, JSON, XML, and Markdown files."""
    rel = path.relative_to(repository_root).as_posix()
    if not content.strip():
        return FileExtractionResult(
            file_path=rel,
            language=language,
            parser="ConfigAndDocExtractor",
            status="empty",
        )

    references: List[Dict[str, Any]] = []
    facts: List[Dict[str, Any]] = []
    provenance = f"{language.upper()}Extractor"

    if language == "yaml":
        try:
            loaded = yaml.safe_load(content)
        except yaml.YAMLError as err:
            return FileExtractionResult(
                file_path=rel,
                language=language,
                parser=provenance,
                status="parse_error",
                error=str(err),
            )
        if isinstance(loaded, dict):
            for key in list(loaded.keys())[:30]:
                facts.append(_make_fact("config_key", key, provenance, f"{key}: ...", rel, 1))
        for line_no, line in enumerate(content.splitlines(), start=1):
            for match in re.finditer(r"(?:file|path|include|script|sqlFile|resource)\s*:\s*['\"]?([^'\"\s#]+)", line, re.IGNORECASE):
                ref_val = match.group(1)
                target_rel = _resolve_relative_repo_file(ref_val, path, repository_root, file_index)
                references.append(_make_reference(
                    rel, line_no, ref_val, "yaml_file_reference", "CONFIG_DEPENDS_ON",
                    target_rel, [target_rel] if target_rel else [], "file",
                    "resolved" if target_rel else "external_resource",
                    provenance, line, "yaml_ast",
                ))
        return FileExtractionResult(
            file_path=rel,
            language=language,
            parser=provenance,
            status="success" if (references or facts) else "empty",
            references=references,
            source_facts=facts,
        )

    if language == "json":
        try:
            loaded = json.loads(content)
        except json.JSONDecodeError as err:
            return FileExtractionResult(
                file_path=rel,
                language=language,
                parser=provenance,
                status="parse_error",
                error=str(err),
            )
        if isinstance(loaded, dict):
            for key in list(loaded.keys())[:30]:
                facts.append(_make_fact("config_key", key, provenance, f'"{key}": ...', rel, 1))
            for dep_key in ("dependencies", "devDependencies", "peerDependencies"):
                deps = loaded.get(dep_key)
                if isinstance(deps, dict):
                    for pkg_name, ver in deps.items():
                        references.append(_make_reference(
                            rel, 1, pkg_name, "json_package_dependency", "CONFIG_DEPENDS_ON",
                            None, [], "package", "external_resource",
                            provenance, f'"{pkg_name}": "{ver}"', "json_ast",
                        ))
        return FileExtractionResult(
            file_path=rel,
            language=language,
            parser=provenance,
            status="success" if (references or facts) else "empty",
            references=references,
            source_facts=facts,
        )

    if language == "xml":
        try:
            root_el = ET.fromstring(content)
        except ET.ParseError as err:
            return FileExtractionResult(
                file_path=rel,
                language=language,
                parser=provenance,
                status="parse_error",
                error=str(err),
            )
        facts.append(_make_fact("xml_root_element", root_el.tag, provenance, f"<{root_el.tag}>", rel, 1))
        for elem in root_el.iter():
            tag_local = elem.tag.rsplit("}", 1)[-1].casefold()
            for attr in ("file", "path", "resource", "schemaLocation", "href", "src"):
                val = elem.attrib.get(attr)
                if val:
                    target_rel = _resolve_relative_repo_file(val, path, repository_root, file_index)
                    references.append(_make_reference(
                        rel, 1, val, "xml_resource_reference", "INCLUDES",
                        target_rel, [target_rel] if target_rel else [], "file",
                        "resolved" if target_rel else "external_resource",
                        provenance, f"<{tag_local} {attr}=\"{val}\">", "xml_ast",
                    ))
            if tag_local == "dependency":
                gid = next((c.text.strip() for c in elem if c.tag.rsplit("}", 1)[-1] == "groupId" and c.text), "")
                aid = next((c.text.strip() for c in elem if c.tag.rsplit("}", 1)[-1] == "artifactId" and c.text), "")
                if aid:
                    coord = f"{gid}:{aid}" if gid else aid
                    references.append(_make_reference(
                        rel, 1, coord, "xml_maven_dependency", "CONFIG_DEPENDS_ON",
                        None, [], "package", "external_resource",
                        provenance, f"<dependency>{coord}</dependency>", "xml_ast",
                    ))
        return FileExtractionResult(
            file_path=rel,
            language=language,
            parser=provenance,
            status="success" if (references or facts) else "empty",
            references=references,
            source_facts=facts,
        )

    if language == "markdown":
        for match in _MD_HEADING_PATTERN.finditer(content):
            line_no = _line_number(content, match.start())
            facts.append(_make_fact(
                "document_section", match.group(2).strip(), provenance,
                match.group(0), rel, line_no,
            ))
        for match in _MD_LINK_PATTERN.finditer(content):
            line_no = _line_number(content, match.start())
            target_raw = match.group(2).strip()
            if target_raw.startswith("#"):
                continue
            target_rel = _resolve_relative_repo_file(target_raw, path, repository_root, file_index)
            res_status = (
                "resolved" if target_rel
                else "external_resource" if "://" in target_raw
                else "unresolved"
            )
            references.append(_make_reference(
                rel, line_no, target_raw, "markdown_link", "LINKS_TO",
                target_rel, [target_rel] if target_rel else [], "file",
                res_status, provenance, match.group(0), "markdown_syntax",
            ))
        return FileExtractionResult(
            file_path=rel,
            language=language,
            parser=provenance,
            status="success" if (references or facts) else "empty",
            references=references,
            source_facts=facts,
        )

    return FileExtractionResult(
        file_path=rel,
        language=language,
        parser="unsupported",
        status="unsupported",
    )

"""Syntax-derived facts and embedded-language extraction for legacy sources."""

import re
from bisect import bisect_right
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .language_extractors import (
    FileExtractionResult,
    _make_fact,
    _make_reference,
    extract_sql_file,
)

_COBOL_PROGRAM = re.compile(
    r"^\s*(?:\d{6}\s*)?PROGRAM-ID\.\s*(?:IS\s+)?['\"]?([A-Z0-9][A-Z0-9_-]*)",
    re.IGNORECASE | re.MULTILINE,
)
_COBOL_DIVISION = re.compile(
    r"^\s*(?:\d{6}\s*)?([A-Z][A-Z0-9-]*)\s+DIVISION\b",
    re.IGNORECASE | re.MULTILINE,
)
_COBOL_SECTION = re.compile(
    r"^\s*(?:\d{6}\s*)?([A-Z0-9][A-Z0-9_-]*)\s+SECTION\s*\.",
    re.IGNORECASE | re.MULTILINE,
)
_COBOL_DATA_ITEM = re.compile(
    r"^\s*(?:\d{6}\s*)?(?:0[1-9]|[1-4][0-9]|66|77|88)\s+"
    r"([A-Z0-9][A-Z0-9_-]*)\b",
    re.IGNORECASE | re.MULTILINE,
)
_COBOL_EXEC_BLOCK = re.compile(
    r"\bEXEC\s+(?P<language>SQL|CICS)\b(?P<body>.*?)\bEND-EXEC\b",
    re.IGNORECASE | re.DOTALL,
)
_COBOL_EXEC_OPEN = re.compile(r"\bEXEC\s+(?:SQL|CICS)\b", re.IGNORECASE)
_COBOL_PROCEDURE_DIVISION = re.compile(r"\bPROCEDURE\s+DIVISION\b", re.IGNORECASE)
_COBOL_PARAGRAPH = re.compile(
    r"^\s*(?:\d{6}\s*)?([A-Z0-9][A-Z0-9_-]*)\s*\.\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CICS_COMMAND = re.compile(r"^\s*([A-Z][A-Z0-9-]*)\b", re.IGNORECASE)
_CICS_RESOURCE = re.compile(
    r"\b(FILE|PROGRAM|TRANSID|MAP|MAPSET|QUEUE|CONTAINER|CHANNEL)\s*"
    r"(?:\(\s*(['\"]?)([A-Z0-9@#$._-]+)\2\s*\)|\s*=\s*(['\"]?)([A-Z0-9@#$._-]+)\4)",
    re.IGNORECASE,
)
_JCL_STATEMENT = re.compile(
    r"^//(?P<name>[A-Z0-9#$@_.-]*)\s+(?P<operation>JOB|EXEC|PROC|DD|INCLUDE)\b"
    r"(?P<parameters>.*)$",
    re.IGNORECASE,
)
_JCL_DATASET = re.compile(r"\b(?:DSN|DSNAME)\s*=\s*(['\"]?)([^,'\"\s]+)\1", re.IGNORECASE)
_JCL_PGM = re.compile(r"\bPGM\s*=\s*(['\"]?)([^,'\"\s]+)\1", re.IGNORECASE)
_COBOL_NON_PARAGRAPH_WORDS = frozenset({
    "CONTINUE", "ELSE", "END-ACCEPT", "END-ADD", "END-CALL", "END-COMPUTE",
    "END-DELETE", "END-DISPLAY", "END-DIVIDE", "END-EVALUATE", "END-EXEC",
    "END-IF", "END-MULTIPLY", "END-PERFORM", "END-READ", "END-RETURN",
    "END-REWRITE", "END-SEARCH", "END-START", "END-STRING", "END-SUBTRACT",
    "END-UNSTRING", "END-WRITE", "EXIT", "GOBACK", "STOP",
})


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _cobol_lines(content: str) -> List[str]:
    result = []
    for line in content.splitlines():
        if len(line) > 6 and line[6] in {"*", "/"}:
            result.append("")
            continue
        quote: Optional[str] = None
        end = len(line)
        index = 0
        while index < len(line):
            char = line[index]
            if quote:
                if char == quote:
                    if index + 1 < len(line) and line[index + 1] == quote:
                        index += 2
                        continue
                    quote = None
            elif char in {"'", '"'}:
                quote = char
            elif line.startswith("*>", index):
                end = index
                break
            index += 1
        result.append(line[:end])
    return result


def _mask_cobol_literals(content: str) -> str:
    chars = list(content)
    quote: Optional[str] = None
    index = 0
    while index < len(content):
        char = content[index]
        if quote:
            if char == quote:
                if index + 1 < len(content) and content[index + 1] == quote:
                    chars[index] = chars[index + 1] = " "
                    index += 2
                    continue
                quote = None
            if char != "\n":
                chars[index] = " "
        elif char in {"'", '"'}:
            quote = char
            chars[index] = " "
        index += 1
    return "".join(chars)


def _embedded_sql(
    path: Path,
    content: str,
    repository_root: Path,
    sql_objects: Optional[Dict[str, List[Dict[str, Any]]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], int, List[str]]:
    references: List[Dict[str, Any]] = []
    facts: List[Dict[str, Any]] = []
    unsupported = 0
    errors: List[str] = []
    scan_content = _mask_cobol_literals(content)
    matches = list(_COBOL_EXEC_BLOCK.finditer(scan_content))
    for match in matches:
        language = match.group("language").upper()
        body = content[match.start("body"):match.end("body")]
        if language == "SQL":
            start_line = _line_number(content, match.start("body"))
            padded_body = "\n" * (start_line - 1) + body
            extraction = extract_sql_file(path, padded_body, repository_root, sql_objects)
            references.extend(extraction.references)
            facts.extend(extraction.source_facts)
            unsupported += extraction.unsupported_statement_count
            if extraction.error:
                errors.append(f"Embedded SQL at line {start_line}: {extraction.error}")
            continue

        command_match = _CICS_COMMAND.search(body)
        if not command_match:
            unsupported += 1
            errors.append(f"Could not identify EXEC CICS command at line {_line_number(content, match.start())}")
            continue
        line_number = _line_number(content, match.start())
        command = command_match.group(1).upper()
        evidence = match.group(0).strip()
        facts.append(_make_fact(
            "cics_command", command, "CICSCommandExtractor",
            evidence, path.relative_to(repository_root).as_posix(), line_number,
        ))
        for resource_match in _CICS_RESOURCE.finditer(body):
            resource_type = resource_match.group(1).casefold()
            resource_name = resource_match.group(3) or resource_match.group(5)
            references.append(_make_reference(
                path.relative_to(repository_root).as_posix(),
                line_number,
                resource_name,
                f"cics_{resource_type}_reference",
                "USES_CICS_RESOURCE",
                None,
                [],
                f"cics_{resource_type}",
                "external_resource",
                "CICSCommandExtractor",
                evidence,
                extraction_method="cics_command_syntax",
                confidence=0.8,
            ))
            facts.append(_make_fact(
                "cics_resource",
                f"{resource_type}:{resource_name}",
                "CICSCommandExtractor",
                evidence,
                path.relative_to(repository_root).as_posix(),
                line_number,
            ))
    unmatched = len(_COBOL_EXEC_OPEN.findall(scan_content)) - len(matches)
    if unmatched > 0:
        unsupported += unmatched
        errors.append("Unterminated EXEC SQL/CICS block")
    return references, facts, unsupported, errors


def _extract_cobol_facts(
    path: Path,
    content: str,
    code: str,
    repository_root: Path,
) -> List[Dict[str, Any]]:
    relative = path.relative_to(repository_root).as_posix()
    facts: List[Dict[str, Any]] = []
    source_lines = content.splitlines()
    line_starts = [0]
    line_starts.extend(index + 1 for index, character in enumerate(code) if character == "\n")

    def line_for(offset: int) -> int:
        return bisect_right(line_starts, offset)

    def add_matches(pattern: re.Pattern, prop: str, group: int = 1) -> None:
        for match in pattern.finditer(code):
            line_number = line_for(match.start())
            source_line = (
                source_lines[line_number - 1]
                if line_number <= len(source_lines) else match.group(0)
            )
            facts.append(_make_fact(
                prop, match.group(group), "LegacySyntaxExtractor",
                source_line, relative, line_number,
            ))

    add_matches(_COBOL_PROGRAM, "cobol_program_id")
    add_matches(_COBOL_DIVISION, "cobol_division")
    add_matches(_COBOL_DATA_ITEM, "cobol_data_item")
    procedure_match = _COBOL_PROCEDURE_DIVISION.search(code)
    if procedure_match:
        procedure_start = procedure_match.end()
        procedure_body = code[procedure_start:]
        for match in _COBOL_SECTION.finditer(procedure_body):
            offset = procedure_start + match.start()
            line_number = line_for(offset)
            facts.append(_make_fact(
                "cobol_section", match.group(1), "LegacySyntaxExtractor",
                source_lines[line_number - 1], relative, line_number,
            ))
        for match in _COBOL_PARAGRAPH.finditer(procedure_body):
            name = match.group(1)
            offset = procedure_start + match.start()
            line_number = line_for(offset)
            source_line = source_lines[line_number - 1]
            if (
                name.upper() in _COBOL_NON_PARAGRAPH_WORDS
                or len(source_line) - len(source_line.lstrip()) > 7
            ):
                continue
            facts.append(_make_fact(
                "cobol_paragraph", name, "LegacySyntaxExtractor",
                source_line, relative, line_number,
            ))
    return facts


def _extract_jcl_facts(path: Path, content: str, repository_root: Path) -> List[Dict[str, Any]]:
    relative = path.relative_to(repository_root).as_posix()
    facts: List[Dict[str, Any]] = []
    for line_number, line in enumerate(content.splitlines(), start=1):
        match = _JCL_STATEMENT.match(line)
        if not match:
            continue
        operation = match.group("operation").upper()
        name = match.group("name")
        parameters = match.group("parameters")
        if operation == "JOB":
            facts.append(_make_fact("jcl_job", name, "LegacySyntaxExtractor", line, relative, line_number))
        elif operation == "EXEC":
            facts.append(_make_fact("jcl_step", name, "LegacySyntaxExtractor", line, relative, line_number))
            program = _JCL_PGM.search(parameters)
            if program:
                facts.append(_make_fact(
                    "jcl_program_execution", program.group(2), "LegacySyntaxExtractor",
                    line, relative, line_number,
                ))
        elif operation in {"PROC", "DD", "INCLUDE"}:
            facts.append(_make_fact(
                f"jcl_{operation.casefold()}", name or operation, "LegacySyntaxExtractor",
                line, relative, line_number,
            ))
        for dataset in _JCL_DATASET.finditer(parameters):
            facts.append(_make_fact(
                "jcl_dataset", dataset.group(2), "LegacySyntaxExtractor",
                line, relative, line_number,
            ))
    return facts


def extract_legacy_file(
    path: Path,
    content: str,
    language: str,
    repository_root: Path,
    sql_objects: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    antlr_result: Optional[Dict[str, Any]] = None,
) -> FileExtractionResult:
    """Extract legacy-language facts and embedded SQL/CICS references without claiming full parsing."""
    relative = path.relative_to(repository_root).as_posix()
    if not content.strip():
        return FileExtractionResult(
            file_path=relative,
            language=language,
            parser="LegacySyntaxExtractor",
            status="empty",
        )

    facts = (
        _extract_cobol_facts(
            path, content, "\n".join(_cobol_lines(content)), repository_root
        )
        if language == "cobol"
        else _extract_jcl_facts(path, content, repository_root)
        if language == "jcl"
        else []
    )
    references: List[Dict[str, Any]] = []
    errors: List[str] = []
    unsupported = 0
    if language == "cobol":
        code = "\n".join(_cobol_lines(content))
        references, embedded_facts, unsupported, errors = _embedded_sql(
            path, code, repository_root, sql_objects,
        )
        facts.extend(embedded_facts)

    parser = "LegacySyntaxExtractor"
    if antlr_result and antlr_result.get("status") in {"success", "partial", "parse_error"}:
        parser = str(antlr_result.get("parser", "ProLeapANTLR"))
        antlr_facts = antlr_result.get("facts", [])
        if isinstance(antlr_facts, list):
            fact_properties = {
                "program_id": "cobol_program_id",
                "data_item": "cobol_data_item",
                "call_statement": "cobol_call_statement",
                "perform_statement": "cobol_perform_statement",
            }
            source_lines = content.splitlines()
            for item in antlr_facts:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("kind", "antlr_context"))
                value = item.get("value")
                line_number = item.get("line")
                if value is None or not isinstance(line_number, int) or line_number < 1:
                    continue
                evidence = (
                    source_lines[line_number - 1]
                    if line_number <= len(source_lines) else str(value)
                )
                facts.append(_make_fact(
                    fact_properties.get(kind, f"antlr_{kind}"),
                    value,
                    parser,
                    evidence,
                    relative,
                    line_number,
                ))
        if antlr_result.get("error"):
            errors.append(str(antlr_result["error"]))
        if antlr_result.get("status") == "partial" and not antlr_result.get("error"):
            errors.append(f"{parser} reported partial parsing.")
        unsupported += int(antlr_result.get("unsupported_statement_count", 0) or 0)
    elif antlr_result and antlr_result.get("status") == "unsupported":
        errors.append(str(antlr_result.get("error") or f"{antlr_result.get('parser', 'ANTLR')} is unavailable."))
        unsupported += 1

    has_language_construct = bool(facts or references)
    if language == "cobol" and not has_language_construct:
        has_language_construct = bool(
            _COBOL_PROGRAM.search(content)
            or _COBOL_DIVISION.search(content)
            or _COBOL_DATA_ITEM.search(content)
        )
    if language == "jcl" and not has_language_construct:
        has_language_construct = bool(_JCL_STATEMENT.search(content))

    unsupported_source = bool(content.strip()) and not has_language_construct
    if unsupported_source:
        unsupported += 1
    status = (
        "partial" if errors and (facts or references)
        else "parse_error" if errors
        else "success" if has_language_construct
        else "unsupported" if unsupported_source
        else "empty"
    )
    return FileExtractionResult(
        file_path=relative,
        language=language,
        parser=parser,
        status=status,
        error="; ".join(errors) if errors else None,
        unsupported_statement_count=unsupported,
        references=references,
        source_facts=facts,
    )

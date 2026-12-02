"""Optional batch adapters for the ProLeap COBOL and MAPA JCL ANTLR parsers."""

import csv
import json
import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .analysis_runtime import (
    AnalysisCancelled,
    raise_if_cancelled,
    run_cancellable_process as _run_cancellable_process,
)

PARSER_TIMEOUT_SECONDS = 60
PROLEAP_JAR_NAME = "proleap-antlr-runner-1.0.0.jar"


@dataclass
class ParserExecutionResult:
    parser: str
    status: str
    error: Optional[str] = None
    facts: List[Dict[str, Any]] = field(default_factory=list)
    source_format: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "parser": self.parser,
            "status": self.status,
            "error": self.error,
            "facts": self.facts,
            "source_format": self.source_format,
        }


def _configured_jar(environment_name: str, default_path: Optional[Path] = None) -> Optional[Path]:
    configured = os.environ.get(environment_name)
    if configured:
        path = Path(configured).expanduser()
        return path.resolve() if path.is_file() else None
    if default_path and default_path.is_file():
        return default_path.resolve()
    return None


def proleap_jar_path() -> Optional[Path]:
    default = Path(__file__).resolve().parents[1] / "legacy-antlr" / "target" / PROLEAP_JAR_NAME
    return _configured_jar("PROLEAP_ANALYZER_JAR", default)


def mapa_jcl_jar_path() -> Optional[Path]:
    return _configured_jar("MAPA_JCL_PARSER_JAR")


def _unavailable(parser: str, paths: Iterable[Path], message: str) -> Dict[str, ParserExecutionResult]:
    return {
        str(path.resolve()): ParserExecutionResult(parser, "unsupported", message)
        for path in paths
    }


def run_proleap_cobol(
    paths: List[Path],
    copybook_directories: Optional[Mapping[Path, Iterable[Path]]] = None,
    timeout: int = PARSER_TIMEOUT_SECONDS,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, ParserExecutionResult]:
    """Run one ProLeap process for a batch of COBOL programs and isolate per-file results."""
    raise_if_cancelled(cancel_event)
    jar = proleap_jar_path()
    java = shutil.which("java")
    if not jar:
        return _unavailable(
            "ProLeapANTLR",
            paths,
            "ProLeap runner JAR is unavailable; build legacy-antlr or set PROLEAP_ANALYZER_JAR.",
        )
    if not java:
        return _unavailable("ProLeapANTLR", paths, "Java runtime was not found on PATH.")

    program_paths = [path for path in paths if path.suffix.casefold() not in {".cpy", ".copy", ".copybook", ".cobcopy"}]
    results = {
        str(path.resolve()): ParserExecutionResult(
            "ProLeapANTLR", "skipped",
            "Copybooks are parsed through their including COBOL program.",
        )
        for path in paths if path not in program_paths
    }
    if not program_paths:
        return results

    arguments = [java, "-jar", str(jar)]
    for path in program_paths:
        arguments.extend(["--file", str(path.resolve())])
        directories = (copybook_directories or {}).get(path, ())
        for directory in sorted(
            {Path(item).resolve() for item in directories},
            key=lambda item: str(item).casefold(),
        ):
            arguments.extend(["--copybook-dir", str(directory)])

    try:
        completed = _run_cancellable_process(
            arguments,
            timeout,
            cancel_event,
        )
    except subprocess.TimeoutExpired:
        return {
            str(path.resolve()): ParserExecutionResult(
                "ProLeapANTLR", "parse_error",
                f"ANTLR batch exceeded the {timeout}-second timeout.",
            )
            for path in program_paths
        }
    except OSError as error:
        return {
            str(path.resolve()): ParserExecutionResult(
                "ProLeapANTLR", "parse_error", str(error),
            )
            for path in program_paths
        }

    try:
        records = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        detail = completed.stderr.strip() or f"Invalid ProLeap JSON output: {error}"
        return {
            str(path.resolve()): ParserExecutionResult(
                "ProLeapANTLR", "parse_error", detail,
            )
            for path in program_paths
        }

    if not isinstance(records, list):
        detail = "ProLeap runner output must be a JSON array."
        return {
            str(path.resolve()): ParserExecutionResult("ProLeapANTLR", "parse_error", detail)
            for path in program_paths
        }
    for record in records:
        if not isinstance(record, dict) or not record.get("file"):
            continue
        key = str(Path(record["file"]).resolve())
        status = record.get("status", "parse_error")
        results[key] = ParserExecutionResult(
            "ProLeapANTLR",
            status if status in {"success", "partial", "parse_error", "unsupported", "skipped", "empty"} else "parse_error",
            record.get("error"),
            record.get("facts", []) if isinstance(record.get("facts"), list) else [],
            record.get("source_format"),
        )
    for path in program_paths:
        key = str(path.resolve())
        if key not in results:
            detail = completed.stderr.strip() or (
                f"ProLeap runner exited with status {completed.returncode} without a result for this file."
            )
            results[key] = ParserExecutionResult("ProLeapANTLR", "parse_error", detail)
    return results


def run_mapa_jcl(
    paths: List[Path],
    include_directories: Optional[Mapping[str, Iterable[Path]]] = None,
    timeout: int = PARSER_TIMEOUT_SECONDS,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, ParserExecutionResult]:
    """Run the optional MAPA JCL ANTLR parser once for selected files."""
    raise_if_cancelled(cancel_event)
    jar = mapa_jcl_jar_path()
    java = shutil.which("java")
    if not jar:
        return _unavailable(
            "MAPAJCLANTLR",
            paths,
            "MAPA JCL parser JAR is unavailable; set MAPA_JCL_PARSER_JAR.",
        )
    if not java:
        return _unavailable("MAPAJCLANTLR", paths, "Java runtime was not found on PATH.")
    if not paths:
        return {}

    try:
        with tempfile.TemporaryDirectory(prefix="cua-mapa-jcl-") as temp_dir:
            work = Path(temp_dir)
            file_list = work / "files.txt"
            csv_output = work / "jcl.csv"
            file_list.write_text(
                "\n".join(str(path.resolve()) for path in paths),
                encoding="utf-8",
            )
            arguments = [
                java, "-jar", str(jar),
                "-fileList", str(file_list),
                "-outcsv", str(csv_output),
            ]
            include_records: Set[Tuple[str, str]] = set()
            for library, directories in (include_directories or {}).items():
                for directory in directories:
                    include_records.add((library, str(Path(directory).resolve())))
            if include_records:
                include_list = work / "includes.csv"
                with include_list.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    for record in sorted(include_records, key=lambda row: (row[0].casefold(), row[1].casefold())):
                        writer.writerow(record)
                arguments.extend(["-includeList", str(include_list)])
            completed = _run_cancellable_process(
                arguments,
                timeout,
                cancel_event,
                cwd=str(work),
            )
            if completed.returncode != 0:
                message = completed.stderr.strip() or completed.stdout.strip() or (
                    f"MAPA JCL parser exited with status {completed.returncode}."
                )
                return {
                    str(path.resolve()): ParserExecutionResult("MAPAJCLANTLR", "parse_error", message)
                    for path in paths
                }
            if not csv_output.is_file():
                message = "MAPA JCL parser completed without producing its CSV output."
                return {
                    str(path.resolve()): ParserExecutionResult("MAPAJCLANTLR", "parse_error", message)
                    for path in paths
                }
            emitted_files = set()
            with csv_output.open(encoding="utf-8", newline="") as stream:
                for row in csv.reader(stream):
                    if len(row) > 1 and row[0] == "FILE":
                        emitted_files.add(os.path.normcase(os.path.abspath(row[1])).casefold())
            results = {}
            for path in paths:
                key = str(path.resolve())
                emitted = os.path.normcase(os.path.abspath(path)).casefold() in emitted_files
                results[key] = ParserExecutionResult(
                    "MAPAJCLANTLR",
                    "success" if emitted else "parse_error",
                    None if emitted else "MAPA did not emit a parsed job/procedure record for this file.",
                )
            return results
    except subprocess.TimeoutExpired:
        return {
            str(path.resolve()): ParserExecutionResult(
                "MAPAJCLANTLR", "parse_error",
                f"ANTLR batch exceeded the {timeout}-second timeout.",
            )
            for path in paths
        }
    except OSError as error:
        return {
            str(path.resolve()): ParserExecutionResult("MAPAJCLANTLR", "parse_error", str(error))
            for path in paths
        }


def run_legacy_antlr(
    language: str,
    paths: List[Path],
    copybook_directories: Optional[Mapping[Path, Iterable[Path]]] = None,
    include_directories: Optional[Mapping[str, Iterable[Path]]] = None,
    timeout: int = PARSER_TIMEOUT_SECONDS,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, ParserExecutionResult]:
    if language.casefold() == "cobol":
        return run_proleap_cobol(paths, copybook_directories, timeout, cancel_event)
    if language.casefold() == "jcl":
        return run_mapa_jcl(paths, include_directories, timeout, cancel_event)
    return _unavailable(
        "LegacyANTLR",
        paths,
        f"No ANTLR runtime adapter is configured for {language}.",
    )

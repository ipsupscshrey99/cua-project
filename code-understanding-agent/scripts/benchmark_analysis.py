"""Benchmark deterministic dependency extraction with cold, parallel and warm caches."""

import argparse
import json
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any, Dict, List, Tuple


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.selective_analysis import _cross_references, _selected_source_files


def _result_signature(data: Dict[str, Any]) -> str:
    relationships = [
        {
            "source_file": item.get("source_file"),
            "source_line": item.get("source_line"),
            "symbol": item.get("symbol"),
            "type": item.get("type"),
            "target_file": item.get("target_file"),
            "resolution_status": item.get("resolution_status"),
        }
        for boundary in ("internal", "outgoing", "incoming", "incoming_candidates")
        for item in data.get(boundary, [])
    ]
    relationships.sort(key=lambda item: json.dumps(item, sort_keys=True))
    facts = data.get("source_facts", {})
    return json.dumps(
        {"relationships": relationships, "source_facts": facts},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )


def _measure(
    repository: Path,
    selected_files: List[Path],
    workers: int,
    cache_dir: Path,
) -> Tuple[Dict[str, Any], str]:
    previous_workers = os.environ.get("CUA_ANALYSIS_MAX_WORKERS")
    previous_cache = os.environ.get("CUA_ANALYSIS_CACHE_DIR")
    os.environ["CUA_ANALYSIS_MAX_WORKERS"] = str(workers)
    os.environ["CUA_ANALYSIS_CACHE_DIR"] = str(cache_dir)
    try:
        tracemalloc.start()
        started = time.perf_counter()
        data, _ = _cross_references(repository, selected_files)
        elapsed = time.perf_counter() - started
        _, peak_memory = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        if previous_workers is None:
            os.environ.pop("CUA_ANALYSIS_MAX_WORKERS", None)
        else:
            os.environ["CUA_ANALYSIS_MAX_WORKERS"] = previous_workers
        if previous_cache is None:
            os.environ.pop("CUA_ANALYSIS_CACHE_DIR", None)
        else:
            os.environ["CUA_ANALYSIS_CACHE_DIR"] = previous_cache

    return {
        "workers": workers,
        "elapsed_seconds": round(elapsed, 4),
        "selected_files_per_second": round(
            len(selected_files) / elapsed, 2
        ) if elapsed else 0.0,
        "indexed_files": data["indexed_source_file_count"],
        "files_scanned": data["files_scanned"],
        "relationships": len(data["resolved_edges"]) + len(data["outgoing"]),
        "source_facts": sum(len(items) for items in data["source_facts"].values()),
        "parser_files_reanalyzed": data["performance"]["parser_files_reanalyzed"],
        "parser_cache_hits": data["performance"]["parser_cache_hits"],
        "parser_wall_seconds": data["performance"]["parser_wall_seconds"],
        "parser_files_per_second": data["performance"]["parser_files_per_second"],
        "cache_hit_rate": data["performance"]["cache"]["hit_rate"],
        "peak_python_memory_bytes": peak_memory,
    }, _result_signature(data)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark dependency extraction without invoking Graphify or CGC."
    )
    parser.add_argument("repository", type=Path)
    parser.add_argument("--scope", type=Path, default=Path("."))
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.workers <= 8:
        parser.error("--workers must be between 1 and 8.")

    repository = args.repository.expanduser().resolve(strict=True)
    scope = args.scope if args.scope.is_absolute() else repository / args.scope
    scope = scope.expanduser().resolve(strict=True)
    try:
        scope.relative_to(repository)
    except ValueError:
        parser.error("--scope must be inside the repository.")
    if scope.is_file():
        selected_files = [scope]
    else:
        selected_files = _selected_source_files(scope)
    if not selected_files:
        parser.error("The selected scope contains no supported source files.")

    with tempfile.TemporaryDirectory(prefix="cua-analysis-benchmark-") as temp_dir:
        temp_root = Path(temp_dir)
        serial, baseline_signature = _measure(
            repository, selected_files, 1, temp_root / "serial-cache"
        )
        parallel, parallel_signature = _measure(
            repository, selected_files, args.workers, temp_root / "parallel-cache"
        )
        warm, warm_signature = _measure(
            repository, selected_files, 1, temp_root / "serial-cache"
        )

    if baseline_signature != parallel_signature or baseline_signature != warm_signature:
        raise RuntimeError(
            "Benchmark runs produced different relationship or source-fact results."
        )

    print(json.dumps({
        "benchmark": "native scoped dependency/extraction pipeline",
        "external_analyzers_invoked": False,
        "accuracy_matches_serial_cold_baseline": True,
        "selected_file_count": len(selected_files),
        "runs": {
            "serial_cold": serial,
            "bounded_parallel_cold": parallel,
            "serial_warm_cache": warm,
        },
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

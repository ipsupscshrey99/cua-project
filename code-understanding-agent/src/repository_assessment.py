"""Repository assessment utilities.

The assessment gathers lightweight metrics (file count, total size, language distribution)
and decides which analysis mode to recommend based on configurable thresholds.
"""
import os
from pathlib import Path
from typing import Dict, Tuple

from .language_detector import detect_repository_languages
from .config import DEFAULT_THRESHOLDS

def _walk_repo(root: Path) -> Tuple[int, int, Dict[str, int]]:
    """Walk the repository and return (file_count, total_bytes, language_counts)."""
    file_count = 0
    total_bytes = 0
    language_counts: Dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        # Skip ignored directories defined in language_detector
        dirnames[:] = [d for d in dirnames if d not in {
            ".git", ".venv", "venv", "env", "ENV", "node_modules",
            "__pycache__", "graphify-out", "artifacts", "build", "dist",
            "target", "bin", "obj", ".idea", ".vscode", ".pytest_cache",
            ".coverage", "htmlcov"
        }]
        for fn in filenames:
            path = Path(dirpath) / fn
            suffix = path.suffix.lower()
            # Use the language detector's mapping of extensions to languages
            # (detect_repository_languages expects a Path list, we will call it later)
            file_count += 1
            try:
                total_bytes += path.stat().st_size
            except OSError:
                pass
    return file_count, total_bytes, language_counts

def assess_repository(root: Path) -> Dict[str, any]:
    """Return a dict with assessment metrics and a recommended mode.

    Example return value::
        {
            "file_count": 342,
            "size_mb": 12.4,
            "language_distribution": {"python": 120, "cobol": 30, ...},
            "estimated_complexity": 1.8,
            "recommended_mode": "selective"
        }
    """
    file_count, total_bytes, _ = _walk_repo(root)
    size_mb = total_bytes / (1024 * 1024)
    # Detect languages using the existing detector (it scans the whole repo).
    language_distribution = detect_repository_languages(root)
    # Compute a simple complexity factor: heavier languages increase weight.
    heavy_langs = {"cobol", "jcl", "pli", "hlasm", "rexx", "rpg", "natural", "easytrieve"}
    complexity = 1.0 + 0.3 * sum(count for lang, count in language_distribution.items() if lang in heavy_langs) / max(file_count, 1)

    # Determine recommendation based on thresholds.
    thresh = DEFAULT_THRESHOLDS
    if file_count <= thresh["max_files_full"] and size_mb <= thresh["size_mb_full"]:
        mode = "full"
    elif file_count <= thresh["max_files_selective"] or size_mb <= thresh["size_mb_selective"]:
        mode = "selective"
    else:
        mode = "selective"
    # Apply complexity factor – if it pushes estimated workload above a heuristic, recommend selective.
    if complexity * file_count > thresh["max_files_full"] * thresh["complexity_factor"]:
        mode = "selective"
    return {
        "file_count": file_count,
        "size_mb": round(size_mb, 2),
        "language_distribution": language_distribution,
        "estimated_complexity": round(complexity, 2),
        "recommended_mode": mode,
    }

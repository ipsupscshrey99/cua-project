"""Controller that glues together repository assessment, mode selection, and analysis execution.

The entry point is `run_analysis(root_path, mode_override=None)`. If `mode_override` is
`"full"` or `"selective"` it forces that mode; otherwise the repository is assessed
and a recommendation is made.

The function returns a dict with the recommendation, the chosen mode, and the
paths of the generated artifacts.
"""

import os
from pathlib import Path
from typing import Dict, List, Optional

from .repository_assessment import assess_repository
from .selective_analysis import run_selective_analysis, generate_full_analysis
from .config import DEFAULT_THRESHOLDS

def _choose_mode(assessment: Dict[str, any], mode_override: Optional[str] = None) -> str:
    """Return "full" or "selective" based on the assessment and an optional override.

    The logic mirrors the thresholds defined in ``config.DEFAULT_THRESHOLDS``.
    """
    if mode_override in {"full", "selective"}:
        return mode_override
    recommended = assessment.get("recommended_mode", "selective")
    return recommended

def run_analysis(root_path: Path, mode_override: Optional[str] = None) -> Dict[str, any]:
    """High‑level driver for the Code Understanding Agent.

    * Performs a lightweight repository assessment.
    * Chooses the analysis mode (full or selective).
    * Executes the appropriate analysis pipeline.
    * Returns a summary dict, e.g.::

        {
            "assessment": {...},
            "chosen_mode": "full",
            "artifacts": ["artifacts/.../shared_graph.json", ...]
        }
    """
    if not root_path.is_dir():
        raise ValueError(f"Repository root must be a directory: {root_path}")

    # 1️⃣  Repository assessment
    assessment = assess_repository(root_path)

    # 2️⃣  Pick mode
    chosen_mode = _choose_mode(assessment, mode_override)

    # 3️⃣  Run the selected analysis
    if chosen_mode == "full":
        # Full analysis runs the complete pipeline on the whole repo.
        artifacts = generate_full_analysis(root_path)
    else:
        # Selective analysis runs a lightweight index + deep analysis of a user‑provided
        # scope.  For demo purposes we simply analyse the repository root (the UI will
        # later supply a concrete folder/file).
        artifacts = run_selective_analysis(root_path, scope=root_path)

    return {
        "assessment": assessment,
        "chosen_mode": chosen_mode,
        "artifacts": artifacts,
    }

# Convenience CLI entry point (used by ``python -m src.analysis_controller``)
if __name__ == "__main__":
    import argparse, json, sys
    parser = argparse.ArgumentParser(description="Run Code Understanding analysis with automatic mode recommendation.")
    parser.add_argument("repo", type=Path, help="Path to the repository root.")
    parser.add_argument("--mode", choices=["full", "selective"], help="Force a specific mode, bypassing auto‑recommendation.")
    args = parser.parse_args()
    try:
        result = run_analysis(args.repo, mode_override=args.mode)
        json.dump(result, sys.stdout, indent=2, default=str)
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        sys.exit(1)

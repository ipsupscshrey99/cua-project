"""Run the installed Graphify CLI and validate its generated artifacts."""

import json
import importlib.util
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from .analysis_runtime import run_cancellable_process


GRAPHIFY_TIMEOUT_SECONDS = 1800


def _graphify_command() -> list[str]:
    # The generated graphify.exe launcher can silently exit with status 1 in
    # some Windows virtual environments (including Python 3.14). Running the
    # installed package through this environment's interpreter avoids a stale
    # launcher and guarantees Graphify uses the same dependencies as the agent.
    if importlib.util.find_spec("graphify") is not None:
        return [sys.executable, "-m", "graphify"]

    scripts = Path(sys.executable).resolve().parent
    for name in ("graphify.exe", "graphify"):
        candidate = scripts / name
        if candidate.is_file():
            return [str(candidate)]
    command = shutil.which("graphify")
    if command:
        return [command]
    raise RuntimeError(
        "Graphify CLI is unavailable. Install the 'graphifyy' package in the active Python environment."
    )


def run_graphify_analysis(
    repository: Path,
    output_dir: Path,
    force: bool = False,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Run a code-only Graphify analysis into output_dir/graphify-out."""
    repository = repository.resolve()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    command = [*_graphify_command(), "extract", str(repository), "--out", str(output_dir), "--code-only"]
    if force:
        command.append("--force")

    environment = os.environ.copy()
    environment["GRAPHIFY_NO_AUTO_REFRESH"] = "1"
    try:
        result = run_cancellable_process(
            command,
            timeout=GRAPHIFY_TIMEOUT_SECONDS,
            cancel_event=cancel_event,
            cwd=str(repository.parent),
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(
            f"Graphify analysis exceeded {GRAPHIFY_TIMEOUT_SECONDS} seconds"
        ) from error
    except OSError as error:
        raise RuntimeError(f"Could not start Graphify: {error}") from error

    graphify_dir = output_dir / "graphify-out"
    graph_path = graphify_dir / "graph.json"
    analysis_path = graphify_dir / ".graphify_analysis.json"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"Graphify exited with status {result.returncode}: {detail[-3000:] or 'no details'}"
        )
    if not graph_path.is_file():
        raise RuntimeError(f"Graphify completed without writing {graph_path}")

    try:
        graph_data = json.loads(graph_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Graphify produced invalid graph.json at {graph_path}: {error}") from error
    if not isinstance(graph_data, dict) or not isinstance(graph_data.get("nodes"), list):
        raise RuntimeError(f"Graphify graph.json has an invalid or missing nodes array: {graph_path}")
    if not isinstance(graph_data.get("links"), list):
        raise RuntimeError(f"Graphify graph.json has an invalid or missing links array: {graph_path}")

    analysis_data: Optional[Dict[str, Any]] = None
    if analysis_path.is_file():
        try:
            loaded_analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(
                f"Graphify produced invalid analysis data at {analysis_path}: {error}"
            ) from error
        if not isinstance(loaded_analysis, dict):
            raise RuntimeError(f"Graphify analysis sidecar must be a JSON object: {analysis_path}")
        analysis_data = loaded_analysis

    return {
        "graph_path": graph_path,
        "analysis_path": analysis_path if analysis_data is not None else None,
        "graph": graph_data,
        "analysis": analysis_data or {},
        "stdout": result.stdout,
        "stderr": result.stderr,
    }

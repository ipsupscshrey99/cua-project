"""Opt-in integration test for the installed CGC and Graphify toolchain."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

from src.codegraph_client import analyze_repository


APP_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_REPOSITORY = APP_ROOT.parent / "sample-python-repository"
TOOLCHAIN_AVAILABLE = all(
    importlib.util.find_spec(name) is not None
    for name in ("mcp", "codegraphcontext", "graphify")
)
RUN_INTEGRATION = os.environ.get("RUN_REAL_TOOLCHAIN_TESTS") == "1"


@unittest.skipUnless(
    TOOLCHAIN_AVAILABLE and RUN_INTEGRATION,
    "Set RUN_REAL_TOOLCHAIN_TESTS=1 with CGC and Graphify installed to run this integration test",
)
class TestRealToolchain(unittest.TestCase):
    def test_sample_repository_produces_hybrid_graph(self):
        if not SAMPLE_REPOSITORY.is_dir():
            self.skipTest(f"Sample repository is not available: {SAMPLE_REPOSITORY}")
        with tempfile.TemporaryDirectory(prefix="hybrid-toolchain-test-") as output:
            output_dir = Path(output)
            analyze_repository(SAMPLE_REPOSITORY, output_dir)
            report = json.loads((output_dir / "merge_report.json").read_text(encoding="utf-8"))
            graph = json.loads((output_dir / "shared_graph.json").read_text(encoding="utf-8"))

        self.assertTrue(report["tool_status"]["CodeGraphContext"]["success"])
        self.assertTrue(report["tool_status"]["Graphify"]["success"])
        self.assertTrue(report["tool_status"]["CodeGraphContext"]["normalization_success"])
        self.assertTrue(report["tool_status"]["Graphify"]["normalization_success"])
        self.assertGreater(report["stage_durations_seconds"]["codegraphcontext"], 0)
        self.assertGreater(report["stage_durations_seconds"]["cgc_normalization"], 0)
        self.assertGreater(report["stage_durations_seconds"]["graphify"], 0)
        self.assertGreater(report["stage_durations_seconds"]["graphify_normalization"], 0)
        self.assertGreater(report["shared_counts"]["unique_nodes"], 0)
        self.assertGreater(report["shared_counts"]["unique_edges"], 0)
        self.assertEqual(set(graph["metadata"]["analysis"]), {"Graphify"})
        self.assertTrue(any("CodeGraphContext" in node.get("sources", []) for node in graph["nodes"]))
        self.assertTrue(any("Graphify" in node.get("sources", []) for node in graph["nodes"]))


if __name__ == "__main__":
    unittest.main()

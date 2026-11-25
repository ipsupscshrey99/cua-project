import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.repository_discovery import (
    ScopeResolutionError,
    discover_repository,
    resolve_scope,
)
from src.selective_analysis import run_scoped_analysis


class TestRepositoryDiscovery(unittest.TestCase):
    def test_discovers_modules_without_starting_analysis(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            module = root / "fineract-loan"
            (module / "src" / "main" / "java").mkdir(parents=True)
            (module / "build.gradle").write_text("", encoding="utf-8")
            (module / "src" / "main" / "java" / "Loan.java").write_text(
                "class Loan {}\n", encoding="utf-8"
            )
            (root / "fineract-accounting").mkdir()

            discovery = discover_repository(root)

            self.assertFalse(discovery.to_dict()["analysis_started"])
            self.assertEqual(discovery.languages["java"], 1)
            self.assertIn("fineract-loan", {module["path"] for module in discovery.modules})

    def test_resolves_exact_scope_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "module-a").mkdir()
            (root / "module-b").mkdir()
            self.assertEqual(resolve_scope(root, "module-a"), (root / "module-a").resolve())
            with self.assertRaises(ScopeResolutionError):
                resolve_scope(root, "..")

    def test_reports_ambiguous_folder_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "one" / "service").mkdir(parents=True)
            (root / "two" / "service").mkdir(parents=True)
            with self.assertRaises(ScopeResolutionError) as error:
                resolve_scope(root, "service")
            self.assertEqual(len(error.exception.candidates), 2)


class TestSelectiveAnalysis(unittest.TestCase):
    def test_only_confirmed_module_is_passed_to_analyzer_and_scoped_artifacts_are_written(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repository"
            module = root / "module-a"
            sibling = root / "module-b"
            module.mkdir(parents=True)
            sibling.mkdir()
            (module / "Loan.java").write_text(
                "package sample;\npublic class Loan {}\n", encoding="utf-8"
            )
            (sibling / "Caller.java").write_text(
                "import sample.Loan;\nclass Caller { Loan loan; }\n", encoding="utf-8"
            )
            output = Path(temp_dir) / "artifacts"

            def fake_analyze_repository(**kwargs):
                analyzed_root = kwargs["repository"]
                self.assertEqual(analyzed_root.resolve(), module.resolve())
                out = kwargs["output_dir"]
                graph = {
                    "schema_version": "1.0",
                    "nodes": [{
                        "id": "class:Loan",
                        "name": "Loan",
                        "type": "class",
                        "file_path": "Loan.java",
                        "line_number": 2,
                        "sources": ["Graphify"],
                    }],
                    "edges": [],
                    "metadata": {"repository_root": str(analyzed_root)},
                }
                (out / "shared_graph.json").write_text(json.dumps(graph), encoding="utf-8")
                (out / "merge_report.json").write_text(json.dumps({
                    "tool_status": {"Graphify": {"success": True}},
                }), encoding="utf-8")
                (out / "analysis_manifest.json").write_text(
                    json.dumps({"artifacts": {}}), encoding="utf-8"
                )
                return []

            with patch("src.selective_analysis.analyze_repository", side_effect=fake_analyze_repository):
                result = run_scoped_analysis(root, module, output)

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["manifest"]["selected_path"], "module-a")
            self.assertTrue(result["manifest"]["scope"]["selection_restricted"])
            self.assertTrue((output / "dependency_graph.json").is_file())
            self.assertTrue((output / "CGC_REPORT.md").is_file())
            deps = json.loads((output / "external_dependencies.json").read_text(encoding="utf-8"))
            self.assertEqual(deps["incoming"][0]["symbol"], "Loan")
            self.assertEqual(deps["incoming"][0]["source_file"], "module-b/Caller.java")
            self.assertEqual(deps["incoming"][0]["target_file"], "module-a/Loan.java")

    def test_rejects_scope_outside_repository(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            root.mkdir()
            outside = Path(temp_dir) / "outside"
            outside.mkdir()
            with self.assertRaises(ValueError):
                run_scoped_analysis(root, outside, Path(temp_dir) / "out")


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

from src.code_retrieval import retrieve_evidence


class TestCodeRetrieval(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "repository"
        self.scope = self.root / "src"
        self.output = Path(self.temporary.name) / "artifacts"
        self.scope.mkdir(parents=True)
        (self.root / "other").mkdir()
        self.source = self.scope / "service.py"
        self.source.write_text(
            "\n".join([
                "class LoanService:",
                "    def submit(self, loan):",
                "        return self.validate(loan)",
                "    def validate(self, loan):",
                "        return loan.is_valid()",
            ]) + "\n",
            encoding="utf-8",
        )
        (self.root / "other" / "controller.py").write_text(
            "from src.service import LoanService\nservice = LoanService()\n",
            encoding="utf-8",
        )
        (self.root / "README.md").write_text(
            "# Banking project\nThe service module validates loan requests.\n",
            encoding="utf-8",
        )
        self.output.mkdir()
        self._write("graph.json", {
            "nodes": [
                {
                    "id": "class:LoanService",
                    "name": "LoanService",
                    "type": "class",
                    "file_path": "src/service.py",
                    "line_number": 1,
                },
                {
                    "id": "function:submit",
                    "name": "submit",
                    "qualified_name": "LoanService.submit",
                    "type": "function",
                    "file_path": "src/service.py",
                    "line_number": 2,
                },
                {
                    "id": "function:validate",
                    "name": "validate",
                    "qualified_name": "LoanService.validate",
                    "type": "function",
                    "file_path": "src/service.py",
                    "line_number": 4,
                },
            ],
            "edges": [{
                "id": "call:submit:validate",
                "type": "CALLS",
                "source": "function:submit",
                "target": "function:validate",
                "sources": ["Graphify"],
            }],
        })
        self._write("symbols.json", {"symbols": []})
        self._write("call_graph.json", {"edges": [{
            "type": "CALLS",
            "source": "function:submit",
            "target": "function:validate",
        }]})
        self._write("dependency_graph.json", {
            "internal": [],
            "outgoing_external": [],
            "incoming_external": [],
            "unresolved": [],
        })
        self._write("external_dependencies.json", {
            "outgoing": [],
            "incoming": [{
                "source_file": "other/controller.py",
                "source_line": 2,
                "symbol": "LoanService",
                "target_file": "src/service.py",
                "reference_type": "textual_symbol_reference",
                "boundary": "incoming",
                "evidence": "service = LoanService()",
            }],
        })
        self._write("internal_dependencies.json", {"edges": []})
        self._write("evidence.json", {"imports": [], "graph_edges": []})
        self._write("language_analysis.json", {"languages": {"Python": 1}})
        self._write("analysis_manifest.json", {"selected_path": "src"})
        (self.output / "CGC_REPORT.md").write_text(
            "The selected graph reports the LoanService call flow.",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _write(self, name, payload):
        (self.output / name).write_text(json.dumps(payload), encoding="utf-8")

    def test_follow_up_retrieves_symbols_calls_external_references_and_code_lines(self):
        evidence = retrieve_evidence(
            "Which functions does it call?",
            self.root,
            self.scope,
            self.output,
            history=[
                {"role": "user", "content": "Explain LoanService.submit."},
                {
                    "role": "assistant",
                    "content": "LoanService.submit validates a loan and calls LoanService.validate.",
                },
            ],
        )

        symbols = {item["name"] for item in evidence["matching_symbols"]}
        self.assertIn("submit", symbols)
        self.assertIn("validate", symbols)
        self.assertTrue(any(
            item["source_name"] == "submit"
            and item["target_name"] == "validate"
            for item in evidence["graph_relationships"]
        ))
        self.assertTrue(any(
            item.get("source_file") == "other/controller.py"
            for item in evidence["external_references"]
        ))
        source = next(item for item in evidence["source_excerpts"] if item["path"] == "src/service.py")
        self.assertIn("2:     def submit", source["content"])
        self.assertIn("4:     def validate", source["content"])
        self.assertTrue(evidence["has_evidence"])

    def test_architecture_questions_retrieve_repository_documentation(self):
        evidence = retrieve_evidence(
            "Explain the project architecture",
            self.root,
            self.scope,
            self.output,
        )
        self.assertTrue(any(item["path"] == "README.md" for item in evidence["documentation"]))
        self.assertTrue(evidence["matching_symbols"])

    def test_unknown_question_reports_empty_evidence_without_guessing(self):
        evidence = retrieve_evidence(
            "What is made of quuxobble?",
            self.root,
            self.scope,
            self.output,
        )
        self.assertFalse(evidence["has_evidence"])
        self.assertEqual(evidence["matching_symbols"], [])
        self.assertEqual(evidence["source_excerpts"], [])


if __name__ == "__main__":
    unittest.main()

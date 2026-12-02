import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.capability_registry import CapabilityRegistry, resolve_language_parser
from src.antlr_engine import run_proleap_cobol
from src.analysis_runtime import AnalysisCancelled, run_cancellable_process
from src.language_extractors import extract_config_or_doc_file, extract_sql_file
from src.legacy_extractors import extract_legacy_file
from src.language_support import classify_file_language
from src.selective_analysis import _cross_references, _dependency_parser, run_scoped_analysis


class TestMultiLanguagePipeline(unittest.TestCase):
    def test_centralized_language_classification_and_unknown_vs_unsupported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cases = {
                "schema.sql": "sql",
                "app.py": "python",
                "Main.java": "java",
                "index.js": "javascript",
                "types.ts": "typescript",
                "PAYROLL.cbl": "cobol",
                "CUSTOMER.cpy": "cobol",
                "RUNJOB.jcl": "jcl",
                "README.md": "markdown",
                "config.yaml": "yaml",
                "data.json": "json",
                "changelog.xml": "xml",
                "Dockerfile": "dockerfile",
                "Makefile": "makefile",
            }
            for filename, expected in cases.items():
                path = root / filename
                path.write_text("", encoding="utf-8")
                lang, _ = classify_file_language(path)
                self.assertEqual(lang, expected, f"Failed for {filename}")

            # Content-based detection fallback for SQL without .sql extension
            sql_no_ext = root / "migration_script"
            sql_no_ext.write_text("CREATE TABLE accounts (id INT PRIMARY KEY);\n", encoding="utf-8")
            lang, method = classify_file_language(sql_no_ext)
            self.assertEqual(lang, "sql")
            self.assertEqual(method, "content_heuristic")

            # Distinguish unknown language vs unsupported parser for recognized language
            unknown_file = root / "blob.xyz123"
            unknown_file.write_text("random binary-like text", encoding="utf-8")
            self.assertEqual(_dependency_parser(unknown_file), ("unknown", "unsupported"))

            dockerfile = root / "Dockerfile"
            lang, parser = _dependency_parser(dockerfile)
            self.assertEqual(lang, "dockerfile")
            self.assertIn("no extractor registered", parser)

    def test_sql_regression_not_unknown_and_capability_registry_routing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            sql_path = Path(temp_dir) / "001_tenants.sql"
            sql_path.write_text("SELECT * FROM tenants;\n", encoding="utf-8")

            lang, parser = _dependency_parser(sql_path)
            self.assertEqual(lang, "sql")
            self.assertNotEqual(parser, "unsupported")

            analyzer, label, support = resolve_language_parser("sql")
            self.assertEqual(analyzer, "SQLParser")
            self.assertEqual(support, "verified")
            self.assertTrue(label)

    def test_missing_optional_sqlglot_falls_back_cleanly(self):
        with patch("importlib.util.find_spec", side_effect=lambda name: None if name == "sqlglot" else object()):
            registry = CapabilityRegistry()
            avail = registry.check_availability("SQLParser")
            self.assertTrue(avail.is_available)
            self.assertFalse(avail.details["sqlglot_installed"])
            self.assertEqual(avail.details["fallback"], "SQLRegexExtractor")

    def test_missing_antlr_runtime_is_explicit_and_uses_registered_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cobol_path = Path(temp_dir) / "MAIN.cbl"
            cobol_path.write_text("       PROGRAM-ID. MAIN.\n", encoding="utf-8")
            with patch.dict(
                os.environ,
                {"PROLEAP_ANALYZER_JAR": str(Path(temp_dir) / "missing.jar")},
            ):
                execution = run_proleap_cobol([cobol_path])
                self.assertEqual(execution[str(cobol_path.resolve())].status, "unsupported")
                self.assertIn("JAR is unavailable", execution[str(cobol_path.resolve())].error)

                with patch("src.capability_registry.shutil.which", return_value=None):
                    registry = CapabilityRegistry()
                    availability = registry.check_availability("ProLeapANTLR")
                    self.assertFalse(availability.is_available)
                    analyzer, label, support = registry.get_parser_for_language("cobol")
                    self.assertEqual(analyzer, "LegacyDependencyResolver")
                    self.assertIn("fallback", label)
                    self.assertEqual(support, "partial")

    def test_proleap_adapter_passes_file_and_copybook_arguments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            program = root / "MAIN.cbl"
            program.write_text("       PROGRAM-ID. MAIN.\n", encoding="utf-8")
            copybooks = root / "copybooks"
            copybooks.mkdir()
            jar = root / "proleap.jar"
            output = json.dumps([{
                "file": str(program.resolve()),
                "status": "success",
                "facts": [],
                "source_format": "fixed",
            }])
            completed = subprocess.CompletedProcess([], 0, output, "")

            with patch("src.antlr_engine.proleap_jar_path", return_value=jar), \
                    patch("src.antlr_engine.shutil.which", return_value="java"), \
                    patch("src.antlr_engine._run_cancellable_process", return_value=completed) as run:
                results = run_proleap_cobol(
                    [program],
                    copybook_directories={program: [copybooks]},
                )

            self.assertEqual(results[str(program.resolve())].status, "success")
            arguments = run.call_args.args[0]
            self.assertEqual(
                arguments,
                [
                    "java", "-jar", str(jar),
                    "--file", str(program.resolve()),
                    "--copybook-dir", str(copybooks.resolve()),
                ],
            )

    def test_external_analyzer_process_is_terminated_on_cancellation(self):
        cancel_event = threading.Event()
        timer = threading.Timer(0.1, cancel_event.set)
        timer.daemon = True
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(AnalysisCancelled):
                run_cancellable_process(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    timeout=10,
                    cancel_event=cancel_event,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 5)

    def test_sql_end_to_end_relationships_call_graph_evidence_and_error_handling(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            db = root / "db"
            db.mkdir(parents=True)

            (db / "01_schema.sql").write_text(
                "CREATE TABLE customers (\n"
                "    id INT PRIMARY KEY,\n"
                "    balance DECIMAL(10,2) CHECK (balance >= 0)\n"
                ");\n"
                "CREATE TABLE orders (\n"
                "    id INT PRIMARY KEY,\n"
                "    customer_id INT,\n"
                "    FOREIGN KEY (customer_id) REFERENCES customers(id)\n"
                ");\n"
                "CREATE VIEW active_orders AS SELECT o.id FROM orders o JOIN customers c ON o.customer_id = c.id;\n"
                "CREATE PROCEDURE settle_orders() BEGIN SELECT * FROM orders; END;\n",
                encoding="utf-8",
            )
            (db / "02_run.sql").write_text(
                "SELECT * FROM active_orders;\n"
                "CALL settle_orders();\n",
                encoding="utf-8",
            )
            (db / "03_broken.sql").write_text(
                "SELECT * FROM customers WHERE (id = 1;\n",
                encoding="utf-8",
            )
            (db / "04_empty.sql").write_text(
                "-- comment only file\n",
                encoding="utf-8",
            )

            out = Path(temp_dir) / "artifacts"

            def fake_analyze(**kwargs):
                o = kwargs["output_dir"]
                (o / "shared_graph.json").write_text(
                    json.dumps({"schema_version": "1.0", "nodes": [], "edges": [], "metadata": {}}),
                    encoding="utf-8",
                )
                (o / "merge_report.json").write_text(
                    json.dumps({"tool_status": {"CodeGraphContext": {"success": True}}}),
                    encoding="utf-8",
                )
                (o / "analysis_manifest.json").write_text(json.dumps({"artifacts": {}}), encoding="utf-8")
                return []

            with patch("src.selective_analysis.analyze_repository", side_effect=fake_analyze):
                result = run_scoped_analysis(root, db, out)

            self.assertEqual(result["status"], "partial")

            shared_graph = json.loads((out / "shared_graph.json").read_text(encoding="utf-8"))
            call_graph = json.loads((out / "call_graph.json").read_text(encoding="utf-8"))
            dep_graph = json.loads((out / "dependency_graph.json").read_text(encoding="utf-8"))
            evidence = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
            diagnostics = json.loads((out / "dependency_diagnostics.json").read_text(encoding="utf-8"))

            # Verify Call Graph has SQL procedure call edge (02_run.sql -> 01_schema.sql)
            self.assertTrue(any(
                edge["source"] == "file:db/02_run.sql"
                and edge["target"] == "file:db/01_schema.sql"
                and edge["type"] == "CALLS"
                for edge in call_graph["edges"]
            ))

            # Verify Dependency Graph has view/table relationships
            self.assertTrue(any(
                edge["type"] in {"DEPENDS_ON_VIEW", "REFERENCES_TABLE"}
                for edge in dep_graph["internal"]
            ))

            # Verify source_facts is populated in evidence.json and on shared_graph nodes
            self.assertGreater(len(evidence["source_facts"]), 0)
            self.assertTrue(any(
                fact["property"] == "business_rule" and "balance >= 0" in fact["value"]
                for fact in evidence["source_facts"]
            ))
            schema_node = next(
                n for n in shared_graph["nodes"] if n.get("file_path") == "db/01_schema.sql"
            )
            self.assertGreater(len(schema_node["source_facts"]), 0)

            # Verify explicit statuses in diagnostics (success, parse_error, empty)
            diag_by_file = {item["file"]: item for item in diagnostics["files"]}
            self.assertEqual(diag_by_file["db/01_schema.sql"]["parser_status"], "success")
            self.assertEqual(diag_by_file["db/03_broken.sql"]["parser_status"], "partial")
            self.assertIsNotNone(diag_by_file["db/03_broken.sql"]["parser_error"])
            self.assertEqual(diag_by_file["db/04_empty.sql"]["parser_status"], "empty")

    def test_config_and_doc_extractors_handle_valid_and_malformed_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sql_file = root / "init.sql"
            sql_file.write_text("CREATE TABLE t (id INT);\n", encoding="utf-8")
            file_index = {"init.sql": sql_file}

            yaml_file = root / "changelog.yaml"
            yaml_file.write_text("databaseChangeLog:\n  - include:\n      file: init.sql\n", encoding="utf-8")
            yaml_res = extract_config_or_doc_file(yaml_file, yaml_file.read_text(), "yaml", root, file_index)
            self.assertEqual(yaml_res.status, "success")
            self.assertEqual(yaml_res.references[0]["target_file"], "init.sql")

            xml_file = root / "pom.xml"
            xml_file.write_text(
                "<project><dependencies><dependency><groupId>org.test</groupId><artifactId>demo</artifactId></dependency></dependencies></project>",
                encoding="utf-8",
            )
            xml_res = extract_config_or_doc_file(xml_file, xml_file.read_text(), "xml", root, file_index)
            self.assertEqual(xml_res.status, "success")
            self.assertEqual(xml_res.references[0]["symbol"], "org.test:demo")

            bad_json = root / "broken.json"
            bad_json.write_text("{ invalid json", encoding="utf-8")
            bad_res = extract_config_or_doc_file(bad_json, bad_json.read_text(), "json", root, file_index)
            self.assertEqual(bad_res.status, "parse_error")
            self.assertIsNotNone(bad_res.error)

    def test_legacy_extraction_emits_line_provenance_and_embedded_relationships(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cobol = root / "PAYROLL.cbl"
            content = (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. PAYROLL.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       01 CUSTOMER-ID PIC 9(5).\n"
                "       PROCEDURE DIVISION.\n"
                "           EXEC SQL\n"
                "             SELECT ID FROM CUSTOMERS\n"
                "           END-EXEC.\n"
                "           EXEC CICS READ FILE('CUSTFILE') END-EXEC.\n"
                "           DISPLAY \"EXEC CICS READ FILE('STRING-LITERAL') END-EXEC\".\n"
                "      *> EXEC CICS DELETE FILE('COMMENTED') END-EXEC.\n"
            )
            cobol.write_text(content, encoding="utf-8")
            schema = root / "schema.sql"
            schema.write_text("CREATE TABLE CUSTOMERS (ID INT);\n", encoding="utf-8")

            result = extract_legacy_file(
                cobol,
                content,
                "cobol",
                root,
                sql_objects={
                    "customers": [{
                        "name": "CUSTOMERS",
                        "kind": "table",
                        "file": "schema.sql",
                        "path": schema,
                        "line": 1,
                    }]
                },
            )

            self.assertEqual(result.status, "success")
            facts = {
                (fact["property"], fact["value"], fact["line_number"])
                for fact in result.source_facts
            }
            self.assertIn(("cobol_program_id", "PAYROLL", 2), facts)
            self.assertIn(("cobol_data_item", "CUSTOMER-ID", 5), facts)
            self.assertIn(("sql_table_reference", "CUSTOMERS", 8), facts)
            self.assertIn(("cics_command", "READ", 10), facts)
            self.assertNotIn(
                "COMMENTED",
                {fact["value"] for fact in result.source_facts},
            )
            self.assertNotIn(
                "STRING-LITERAL",
                {reference["symbol"] for reference in result.references},
            )

            sql_ref = next(ref for ref in result.references if ref["type"] == "REFERENCES_TABLE")
            cics_ref = next(ref for ref in result.references if ref["type"] == "USES_CICS_RESOURCE")
            self.assertEqual(sql_ref["target_file"], "schema.sql")
            self.assertEqual(sql_ref["source_line"], 8)
            self.assertEqual(cics_ref["resolution_status"], "external_resource")
            self.assertEqual(cics_ref["source_line"], 10)

    def test_legacy_parser_reports_malformed_embedded_blocks_and_unsupported_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cobol = root / "BROKEN.cbl"
            malformed = "       PROGRAM-ID. BROKEN.\n           EXEC SQL SELECT * FROM T\n"
            cobol.write_text(malformed, encoding="utf-8")

            result = extract_legacy_file(cobol, malformed, "cobol", root)
            self.assertEqual(result.status, "partial")
            self.assertIn("Unterminated EXEC SQL/CICS block", result.error)
            self.assertGreater(result.unsupported_statement_count, 0)

            unsupported = root / "UNKNOWN.cbl"
            unsupported.write_text("not a recognized COBOL construct\n", encoding="utf-8")
            unsupported_result = extract_legacy_file(
                unsupported, unsupported.read_text(encoding="utf-8"), "cobol", root
            )
            self.assertEqual(unsupported_result.status, "unsupported")

    def test_scoped_analysis_writes_legacy_facts_and_embedded_sql_dependencies(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            scope = root / "legacy"
            scope.mkdir(parents=True)
            (scope / "MAIN.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. MAIN.\n"
                "       PROCEDURE DIVISION.\n"
                "           EXEC SQL\n"
                "             SELECT ID FROM CUSTOMERS\n"
                "           END-EXEC.\n"
                "           EXEC CICS READ FILE('CUSTFILE') END-EXEC.\n",
                encoding="utf-8",
            )
            (scope / "schema.sql").write_text(
                "CREATE TABLE CUSTOMERS (ID INT);\n", encoding="utf-8"
            )
            output = Path(temp_dir) / "artifacts"

            def fake_analyze(**kwargs):
                out = kwargs["output_dir"]
                (out / "shared_graph.json").write_text(
                    json.dumps({"schema_version": "1.0", "nodes": [], "edges": [], "metadata": {}}),
                    encoding="utf-8",
                )
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": {"CodeGraphContext": {"success": True}}}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({"artifacts": {}}), encoding="utf-8"
                )
                return []

            with patch(
                "src.selective_analysis.analyze_repository", side_effect=fake_analyze
            ) as analyze:
                result = run_scoped_analysis(root, scope, output, lsp_enabled=False)

            self.assertEqual(result["status"], "success")
            self.assertFalse(analyze.call_args.kwargs["legacy_integration_enabled"])
            dependencies = json.loads(
                (output / "external_dependencies.json").read_text(encoding="utf-8")
            )
            graph = json.loads((output / "dependency_graph.json").read_text(encoding="utf-8"))
            call_graph = json.loads((output / "call_graph.json").read_text(encoding="utf-8"))
            evidence = json.loads((output / "evidence.json").read_text(encoding="utf-8"))
            shared_graph = json.loads((output / "shared_graph.json").read_text(encoding="utf-8"))
            legacy = json.loads((output / "legacy_analysis.json").read_text(encoding="utf-8"))
            source_facts = json.loads((output / "source_facts.json").read_text(encoding="utf-8"))
            control_flow = json.loads((output / "control_flow_graph.json").read_text(encoding="utf-8"))

            self.assertTrue(any(
                ref["type"] == "REFERENCES_TABLE"
                and ref["target_file"] == "legacy/schema.sql"
                and ref["source_line"] == 5
                for ref in dependencies["internal"]
            ))
            self.assertTrue(any(
                ref["type"] == "USES_CICS_RESOURCE"
                and ref["resolution_status"] == "external_resource"
                for ref in dependencies["outgoing"]
            ))
            self.assertTrue(any(
                edge["type"] == "REFERENCES_TABLE" for edge in graph["internal"]
            ))
            self.assertFalse(any(edge["type"] == "CALLS" for edge in call_graph["edges"]))
            self.assertEqual(legacy["summary"]["analyzed_file_count"], 1)
            self.assertNotIn("empty_reason", legacy["summary"])
            self.assertTrue(any(
                fact["file_path"] == "legacy/MAIN.cbl"
                and fact["property"] == "cobol_program_id"
                and fact["line_number"] == 2
                for fact in source_facts["source_facts"]
            ))
            self.assertEqual(control_flow["edges"], [])
            self.assertIn("No supported PERFORM", control_flow["empty_reason"])
            self.assertTrue(any(
                fact["property"] == "cics_command"
                and fact["value"] == "READ"
                and fact["line_number"] == 7
                for fact in evidence["source_facts"]
            ))
            main_node = next(
                node for node in shared_graph["nodes"]
                if node.get("file_path") == "legacy/MAIN.cbl"
            )
            self.assertTrue(any(
                fact["property"] == "cobol_program_id"
                for fact in main_node["source_facts"]
            ))

    def test_scoped_copybook_reports_incoming_copy_relationship(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            copybook_dir = root / "COPYLIB-MVS"
            copybook_dir.mkdir(parents=True)
            (copybook_dir / "REPTTOTL.cpy").write_text(
                "       01 REPORT-TOTALS.\n"
                "          05 NUM-TRAN-RECS PIC S9(9) COMP-3 VALUE +0.\n",
                encoding="utf-8",
            )
            cobol_dir = root / "COBOL"
            cobol_dir.mkdir()
            (cobol_dir / "SAM1LIB.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. SAM1LIB.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       COPY REPTTOTL.\n",
                encoding="utf-8",
            )
            output = Path(temp_dir) / "artifacts"

            def fake_analyze(**kwargs):
                out = kwargs["output_dir"]
                (out / "shared_graph.json").write_text(
                    json.dumps({
                        "schema_version": "1.0", "nodes": [], "edges": [], "metadata": {},
                    }),
                    encoding="utf-8",
                )
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": {"CodeGraphContext": {"success": True}}}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({"artifacts": {}}), encoding="utf-8"
                )
                return []

            with patch(
                "src.selective_analysis.analyze_repository", side_effect=fake_analyze
            ):
                run_scoped_analysis(
                    root, copybook_dir, output, lsp_enabled=False
                )

            legacy = json.loads(
                (output / "legacy_analysis.json").read_text(encoding="utf-8")
            )
            graph = json.loads(
                (output / "shared_graph.json").read_text(encoding="utf-8")
            )
            external_references = json.loads(
                (output / "external_references.json").read_text(encoding="utf-8")
            )

            self.assertNotIn("empty_reason", legacy["summary"])
            self.assertEqual(legacy["summary"]["relationship_count"], 1)
            self.assertEqual(legacy["summary"]["resolved_relationship_count"], 1)
            self.assertEqual(legacy["summary"]["incoming_reference_count"], 1)
            self.assertTrue(any(
                relation["source_file"] == "COBOL/SAM1LIB.cbl"
                and relation["target_file"] == "COPYLIB-MVS/REPTTOTL.cpy"
                and relation["type"] == "INCLUDES"
                and relation["source_line"] == 5
                for relation in legacy["relationships"]
            ))
            self.assertTrue(any(
                edge["type"] == "INCLUDES"
                and "LegacyDependencyResolver" in edge["sources"]
                for edge in graph["edges"]
            ))
            self.assertTrue(any(
                reference.get("boundary") == "incoming"
                and reference["target_file"] == "COPYLIB-MVS/REPTTOTL.cpy"
                for reference in external_references["references"]
            ))


if __name__ == "__main__":
    unittest.main()

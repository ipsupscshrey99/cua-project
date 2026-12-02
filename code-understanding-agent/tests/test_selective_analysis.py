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
from src.selective_analysis import (
    _cross_references,
    _validate_scoped_artifacts,
    run_scoped_analysis,
)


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
    def test_scoped_artifact_validation_reports_missing_and_malformed_shapes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            (output / "shared_graph.json").write_text(
                json.dumps({"nodes": {}, "edges": []}),
                encoding="utf-8",
            )

            errors = _validate_scoped_artifacts(output, has_legacy=False)

            self.assertIn("shared_graph.json.nodes must be a list.", errors)
            self.assertIn("graph.json was not generated.", errors)
            self.assertIn("analysis_manifest.json was not generated.", errors)

    def test_only_confirmed_module_is_passed_to_analyzer_and_scoped_artifacts_are_written(self):
        from src.routing_engine import RoutingPlan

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
            routing_plan = RoutingPlan(
                repository=str(module),
                policy="selective",
                detected_languages={"java": {"file_count": 1}},
                required_capabilities=["graph_generation", "symbol_extraction"],
                available_analyzers={
                    "Graphify": {"name": "Graphify", "is_available": True},
                    "LSP": {"name": "LSP", "is_available": True},
                },
                selected_analyzers=["Graphify", "LSP"],
                reasons={"Graphify": "Test primary analyzer.", "LSP": "Optional LSP."},
                scopes={
                    "Graphify": {"languages": ["java"], "scope": "whole_repository"},
                    "LSP": {"languages": ["java"], "scope": "file_level"},
                },
                skipped_analyzers={
                    "CodeGraphContext": "Not selected by this deterministic test."
                },
                unavailable_analyzers={},
                unsupported_capabilities=[],
                expected_outputs=["graphify-out/graph.json"],
                limitations=[],
            )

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
                routing_plan = kwargs["routing_plan"]
                tool_status = {
                    name: {"success": True, "state": "success"}
                    for name in routing_plan.selected_analyzers
                }
                tool_status.update({
                    name: {
                        "success": True,
                        "skipped": True,
                        "state": "skipped",
                        "reason": reason,
                    }
                    for name, reason in routing_plan.skipped_analyzers.items()
                })
                (out / "merge_report.json").write_text(json.dumps({
                    "tool_status": tool_status,
                }), encoding="utf-8")
                (out / "analysis_manifest.json").write_text(
                    json.dumps({
                        "artifacts": {},
                        "routing_plan": routing_plan.to_dict(),
                    }),
                    encoding="utf-8",
                )
                return []

            with patch(
                "src.selective_analysis.create_routing_plan",
                return_value=routing_plan,
            ), patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ) as analyze:
                result = run_scoped_analysis(root, module, output)

            self.assertEqual(
                result["status"],
                "success",
                {
                    "effective_analyzers": result["manifest"].get("effective_analyzers"),
                    "tool_errors": result["manifest"].get("tool_errors"),
                    "tool_status": result["merge_report"].get("tool_status"),
                    "artifact_validation": result["manifest"].get("artifact_validation"),
                },
            )
            self.assertTrue(analyze.call_args.kwargs["lsp_enabled"])
            self.assertEqual(analyze.call_args.kwargs["lsp_workspace_root"], root.resolve())
            self.assertEqual(
                [p.resolve() for p in analyze.call_args.kwargs["lsp_selected_files"]],
                [(module / "Loan.java").resolve()],
            )
            self.assertEqual(result["manifest"]["selected_path"], "module-a")
            self.assertTrue(result["manifest"]["scope"]["selection_restricted"])
            self.assertTrue((output / "dependency_graph.json").is_file())
            self.assertTrue((output / "dependency_diagnostics.json").is_file())
            self.assertTrue((output / "CGC_REPORT.md").is_file())
            deps = json.loads((output / "external_dependencies.json").read_text(encoding="utf-8"))
            self.assertEqual(deps["incoming"][0]["symbol"], "sample.Loan")
            self.assertEqual(deps["incoming"][0]["source_file"], "module-b/Caller.java")
            self.assertEqual(deps["incoming"][0]["target_file"], "module-a/Loan.java")
            diagnostics = json.loads(
                (output / "dependency_diagnostics.json").read_text(encoding="utf-8")
            )
            self.assertEqual(diagnostics["files"][0]["incoming"][0]["source_file"], "module-b/Caller.java")

    def test_resolves_cobol_and_jcl_dependencies_across_scopes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "legacy-repository"
            application = root / "application"
            dependencies = root / "dependencies"
            callers = root / "callers"
            application.mkdir(parents=True)
            dependencies.mkdir()
            callers.mkdir()
            (application / "MAIN.cbl").write_text(
                "       PROGRAM-ID. MAIN.\n"
                "       COPY LOCAL.\n"
                "       COPY CUSTOMER.\n"
                "       CALL \"HELPER\".\n"
                "       PROCEDURE DIVISION.\n"
                "       PERFORM LOCAL-ROUTINE.\n"
                "       LOCAL-ROUTINE.\n"
                "           CONTINUE.\n",
                encoding="utf-8",
            )
            (application / "LOCAL.cpy").write_text(
                "       01 LOCAL-RECORD PIC X.\n", encoding="utf-8"
            )
            (application / "BUILD.jcl").write_text(
                "//DAILYBUILD JOB (ACCT),'DAILY BUILD',CLASS=A\n"
                "//STEP01 EXEC\n"
                "//             PGM=HELPER,PARM='x'\n"
                "//STEP02 EXEC PROC=BACKUP\n"
                "//STEP03 INCLUDE MEMBER=CATALOG\n"
                "//STEP04 EXEC PGM=MAIN\n"
                "//STEP05 EXEC PGM=NOT-IN-REPOSITORY\n"
                "//INPUT DD DSN=PAYROLL.INPUT\n",
                encoding="utf-8",
            )
            (dependencies / "CUSTOMER.cpy").write_text(
                "       01 CUSTOMER-RECORD PIC X.\n", encoding="utf-8"
            )
            (dependencies / "HELPER.cbl").write_text(
                "       PROGRAM-ID. HELPER.\n", encoding="utf-8"
            )
            (dependencies / "BACKUP.proc").write_text(
                "//BACKUP PROC\n", encoding="utf-8"
            )
            (dependencies / "CATALOG.jcl").write_text(
                "//INPUT DD DSN=EXAMPLE.INPUT\n", encoding="utf-8"
            )
            (callers / "CALLER.jcl").write_text(
                "//STEP01 EXEC PGM=MAIN\n", encoding="utf-8"
            )
            output = Path(temp_dir) / "artifacts"

            def fake_analyze_repository(**kwargs):
                out = kwargs["output_dir"]
                (out / "shared_graph.json").write_text(
                    json.dumps({
                        "schema_version": "1.0",
                        "nodes": [],
                        "edges": [],
                        "metadata": {},
                    }),
                    encoding="utf-8",
                )
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": {"Graphify": {"success": True}}}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({"artifacts": {}}), encoding="utf-8"
                )

            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                result = run_scoped_analysis(root, application, output)

            dependencies_data = json.loads(
                (output / "external_dependencies.json").read_text(encoding="utf-8")
            )
            dependency_graph = json.loads(
                (output / "dependency_graph.json").read_text(encoding="utf-8")
            )
            shared_graph = json.loads(
                (output / "shared_graph.json").read_text(encoding="utf-8")
            )
            evidence = json.loads(
                (output / "evidence.json").read_text(encoding="utf-8")
            )
            diagnostics = json.loads(
                (output / "dependency_diagnostics.json").read_text(encoding="utf-8")
            )
            report = (output / "CGC_REPORT.md").read_text(encoding="utf-8")

            self.assertEqual(len(dependencies_data["internal"]), 3)
            self.assertEqual(len(dependencies_data["outgoing"]), 7)
            self.assertEqual(len(dependencies_data["incoming"]), 1)
            self.assertEqual(len(dependency_graph["internal"]), 3)
            self.assertEqual(len(dependency_graph["incoming_external"]), 1)
            self.assertEqual(
                [item["symbol"] for item in dependency_graph["unresolved"]],
                ["NOT-IN-REPOSITORY"],
            )
            self.assertEqual(len(shared_graph["edges"]), 9)
            self.assertTrue(any(
                fact["property"] == "cobol_program_id"
                and fact["value"] == "MAIN"
                and fact["file_path"] == "application/MAIN.cbl"
                and fact["line_number"] == 1
                for fact in evidence["source_facts"]
            ))
            self.assertTrue(any(
                fact["property"] == "jcl_job"
                and fact["value"] == "DAILYBUILD"
                and fact["file_path"] == "application/BUILD.jcl"
                and fact["line_number"] == 1
                for fact in evidence["source_facts"]
            ))
            status_by_file = {item["file"]: item["parser_status"] for item in diagnostics["files"]}
            self.assertEqual(status_by_file["application/MAIN.cbl"], "success")
            self.assertEqual(status_by_file["application/BUILD.jcl"], "success")
            self.assertIn("- Relationships: 9", report)
            self.assertIn("- Calls: 1", report)
            self.assertIn("- Internal dependencies: 3", report)
            self.assertIn("- Outgoing external references: 7", report)
            self.assertIn("- Incoming confirmed references: 1", report)
            self.assertIn("- Incoming textual candidates (unconfirmed): 0", report)
            self.assertEqual(
                next(
                    item for item in dependencies_data["outgoing"]
                    if item["reference_type"] == "jcl_dataset"
                )["resolution_status"],
                "external_resource",
            )
            self.assertEqual(result["status"], "success")

            copybook_output = Path(temp_dir) / "copybook-artifacts"
            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                run_scoped_analysis(
                    root, dependencies / "CUSTOMER.cpy", copybook_output
                )
            reverse_dependencies = json.loads(
                (copybook_output / "external_dependencies.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(len(reverse_dependencies["incoming"]), 1)
            self.assertEqual(
                reverse_dependencies["incoming"][0]["source_file"],
                "application/MAIN.cbl",
            )
            self.assertEqual(
                reverse_dependencies["incoming"][0]["target_file"],
                "dependencies/CUSTOMER.cpy",
            )

    def test_marks_duplicate_legacy_targets_ambiguous(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "legacy-repository"
            application = root / "application"
            (root / "one").mkdir(parents=True)
            (root / "two").mkdir()
            application.mkdir()
            (application / "MAIN.cbl").write_text(
                "       COPY SHARED.\n", encoding="utf-8"
            )
            (root / "one" / "SHARED.cpy").write_text(
                "       01 SHARED-ONE PIC X.\n", encoding="utf-8"
            )
            (root / "two" / "SHARED.cpy").write_text(
                "       01 SHARED-TWO PIC X.\n", encoding="utf-8"
            )
            output = Path(temp_dir) / "artifacts"

            def fake_analyze_repository(**kwargs):
                out = kwargs["output_dir"]
                (out / "shared_graph.json").write_text(
                    json.dumps({
                        "schema_version": "1.0",
                        "nodes": [],
                        "edges": [],
                        "metadata": {},
                    }),
                    encoding="utf-8",
                )
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": {"Graphify": {"success": True}}}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({"artifacts": {}}), encoding="utf-8"
                )

            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                run_scoped_analysis(root, application, output)

            dependencies = json.loads(
                (output / "external_dependencies.json").read_text(encoding="utf-8")
            )
            self.assertEqual(dependencies["outgoing"][0]["resolution_status"], "ambiguous")
            self.assertEqual(
                dependencies["outgoing"][0]["target_candidates"],
                ["one/SHARED.cpy", "two/SHARED.cpy"],
            )
            copybook_output = Path(temp_dir) / "copybook-artifacts"
            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                run_scoped_analysis(root, root / "one" / "SHARED.cpy", copybook_output)
            reverse_dependencies = json.loads(
                (copybook_output / "external_dependencies.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(len(reverse_dependencies["incoming"]), 1)
            self.assertEqual(
                reverse_dependencies["incoming"][0]["resolution_status"], "ambiguous"
            )
            self.assertEqual(
                reverse_dependencies["incoming"][0]["selected_target_candidates"],
                ["one/SHARED.cpy"],
            )
            (root / "zapp.yaml").write_text(
                "propertyGroups:\n"
                "  - name: cobol-copybooks\n"
                "    language: cobol\n"
                "    libraries:\n"
                "      - name: syslib\n"
                "        type: local\n"
                "        locations:\n"
                "          - one\n",
                encoding="utf-8",
            )
            configured_output = Path(temp_dir) / "configured-artifacts"
            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                run_scoped_analysis(root, application, configured_output)
            configured_dependencies = json.loads(
                (configured_output / "external_dependencies.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                configured_dependencies["outgoing"][0]["target_file"],
                "one/SHARED.cpy",
            )
            self.assertEqual(
                configured_dependencies["outgoing"][0]["resolution_status"], "resolved"
            )

    def test_legacy_only_routing_skips_unverified_graphify(self):
        from src.language_detector import detect_repository_languages
        from src.routing_engine import create_routing_plan

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "legacy"
            root.mkdir()
            (root / "PROGRAM.cbl").write_text(
                "       PROGRAM-ID. PROGRAM.\n", encoding="utf-8"
            )

            plan = create_routing_plan(
                root,
                detect_repository_languages(root),
                lsp_enabled=False,
            )

            self.assertNotIn("Graphify", plan.selected_analyzers)
            self.assertNotIn("CodeGraphContext", plan.selected_analyzers)
            self.assertIn("Graphify", plan.skipped_analyzers)

    def test_scoped_rexx_analysis_completes_despite_unselected_parser_unavailability(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repository"
            rexx_dir = root / "REXX"
            include_dir = root / "REXXINC"
            library_dir = root / "REXXLIB"
            rexx_dir.mkdir(parents=True)
            include_dir.mkdir()
            library_dir.mkdir()
            (rexx_dir / "FIB.rexx").write_text(
                "/*%INCLUDE FIBFORM */\n", encoding="utf-8"
            )
            selected = include_dir / "FIBFORM.rexx"
            selected.write_text(
                "format_fib:\n"
                "    return 'formatted'\n"
                "/*%INCLUDE REXXLIB(HELLO) */\n",
                encoding="utf-8",
            )
            (library_dir / "HELLO.rexx").write_text("say 'hello'\n", encoding="utf-8")
            (root / "zapp.yaml").write_text(
                "propertyGroups:\n"
                "  - language: rexx\n"
                "    libraries:\n"
                "      - name: syslib\n"
                "        type: local\n"
                "        locations:\n"
                "          - REXXINC\n"
                "      - name: REXXLIB\n"
                "        type: local\n"
                "        locations:\n"
                "          - REXXLIB\n",
                encoding="utf-8",
            )
            output = Path(temp_dir) / "artifacts"
            progress = []

            def fake_analyze_repository(**kwargs):
                out = kwargs["output_dir"]
                (out / "shared_graph.json").write_text(
                    json.dumps({
                        "schema_version": "1.0", "nodes": [], "edges": [], "metadata": {},
                    }),
                    encoding="utf-8",
                )
                tool_status = {
                    "Graphify": {
                        "success": True,
                        "skipped": True,
                        "state": "skipped",
                        "reason": "No verified legacy capability.",
                    },
                    "CodeGraphContext": {
                        "success": True,
                        "skipped": True,
                        "state": "skipped",
                        "reason": "No registered legacy capability.",
                    },
                    "ProLeapANTLR": {
                        "success": False,
                        "unavailable": True,
                        "state": "unavailable",
                        "reason": "COBOL parser is not installed.",
                    },
                    "MAPAJCLANTLR": {
                        "success": False,
                        "unavailable": True,
                        "state": "unavailable",
                        "reason": "JCL parser is not installed.",
                    },
                }
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": tool_status}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({
                        "artifacts": {},
                        "routing_plan": {"selected_analyzers": []},
                    }),
                    encoding="utf-8",
                )
                return []

            with patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                result = run_scoped_analysis(
                    root,
                    include_dir,
                    output,
                    lsp_enabled=False,
                    progress=lambda stage, state, details: progress.append(
                        (stage, state, details)
                    ),
                )

            self.assertEqual(result["status"], "success")
            self.assertEqual(
                result["manifest"]["artifact_validation"]["status"], "success"
            )
            dependencies = json.loads(
                (output / "external_dependencies.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(dependencies["incoming"]), 1)
            self.assertEqual(len(dependencies["outgoing"]), 1)
            latest = {}
            for stage, state, _ in progress:
                latest[stage] = state
            self.assertEqual(latest["analyzer_execution"], "completed")
            self.assertEqual(latest["analyzer_fallback"], "not_applicable")
            self.assertEqual(latest["final_validation"], "completed")
            self.assertTrue(all(
                state not in {"pending", "running", "recovering"}
                for state in latest.values()
            ))

    def test_graphify_failure_runs_compatible_cgc_fallback(self):
        from src.routing_engine import RoutingPlan

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repository"
            module = root / "python-module"
            module.mkdir(parents=True)
            (module / "main.py").write_text("print('hello')\n", encoding="utf-8")
            output = Path(temp_dir) / "artifacts"
            plan = RoutingPlan(
                repository=str(module),
                policy="selective",
                detected_languages={"python": {"file_count": 1}},
                required_capabilities=["graph_generation", "symbol_extraction"],
                available_analyzers={
                    "Graphify": {"name": "Graphify", "is_available": True},
                    "CodeGraphContext": {
                        "name": "CodeGraphContext",
                        "is_available": True,
                    },
                },
                selected_analyzers=["Graphify"],
                reasons={"Graphify": "Primary Python analyzer."},
                scopes={
                    "Graphify": {"languages": ["python"], "scope": "whole_repository"}
                },
                skipped_analyzers={
                    "CodeGraphContext": "Graphify selected by routing."
                },
                unavailable_analyzers={},
                unsupported_capabilities=[],
                expected_outputs=["graphify-out/graph.json"],
                limitations=[],
            )
            calls = []

            def fake_analyze_repository(**kwargs):
                out = kwargs["output_dir"]
                selected_analyzers = kwargs["routing_plan"].selected_analyzers
                calls.append(list(selected_analyzers))
                (out / "shared_graph.json").write_text(
                    json.dumps({
                        "schema_version": "1.0", "nodes": [], "edges": [], "metadata": {},
                    }),
                    encoding="utf-8",
                )
                if "CodeGraphContext" in selected_analyzers:
                    tool_status = {
                        "Graphify": {
                            "success": True, "skipped": True, "state": "skipped",
                        },
                        "CodeGraphContext": {
                            "success": True, "state": "success",
                            "normalization_success": True,
                        },
                    }
                else:
                    tool_status = {
                        "Graphify": {
                            "success": False, "state": "failed",
                            "error": "Graphify rejected the source format.",
                        },
                        "CodeGraphContext": {
                            "success": True, "skipped": True, "state": "skipped",
                        },
                    }
                (out / "merge_report.json").write_text(
                    json.dumps({"tool_status": tool_status}),
                    encoding="utf-8",
                )
                (out / "analysis_manifest.json").write_text(
                    json.dumps({
                        "artifacts": {},
                        "routing_plan": kwargs["routing_plan"].to_dict(),
                    }),
                    encoding="utf-8",
                )
                return []

            progress = []
            with patch(
                "src.selective_analysis.create_routing_plan",
                return_value=plan,
            ), patch(
                "src.selective_analysis.analyze_repository",
                side_effect=fake_analyze_repository,
            ):
                result = run_scoped_analysis(
                    root,
                    module,
                    output,
                    lsp_enabled=False,
                    progress=lambda stage, state, details: progress.append(
                        (stage, state, details)
                    ),
                )

            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], ["Graphify"])
            self.assertEqual(calls[1], ["CodeGraphContext"])
            self.assertEqual(result["status"], "success")
            self.assertEqual(
                result["manifest"]["fallbacks"][0]["fallback_analyzer"],
                "CodeGraphContext",
            )
            fallback_events = [
                state for stage, state, _ in progress if stage == "analyzer_fallback"
            ]
            self.assertEqual(fallback_events[-1], "completed")

    def test_extracts_cobol_jcl_pli_hlasm_and_rexx_dependencies_repository_wide(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "legacy"
            payroll = root / "PROGRAMS" / "PAYROLL.cbl"
            payroll.parent.mkdir(parents=True)
            (root / "COPYBOOKS").mkdir()
            (root / "JOBS").mkdir()
            (root / "PROCS").mkdir()
            (root / "PLI").mkdir()
            (root / "INCLUDES").mkdir()
            (root / "ASM").mkdir()
            (root / "MACROS").mkdir()
            (root / "REXX").mkdir()

            payroll.write_text(
                "       PROGRAM-ID. PAYROLL.\n"
                "       COPY EMPLOYEE.\n"
                "       COPY TAX REPLACING ==A== BY ==B==.\n"
                "       CALL 'TAX-CALC'.\n"
                "       CALL WS-PROGRAM.\n"
                "       PROCEDURE DIVISION.\n"
                "       PERFORM LOCAL-ROUTINE.\n"
                "       LOCAL-ROUTINE.\n"
                "           CONTINUE.\n",
                encoding="utf-8",
            )
            (root / "COPYBOOKS" / "EMPLOYEE.cpy").write_text("       01 EMPLOYEE-NAME PIC X.\n", encoding="utf-8")
            (root / "COPYBOOKS" / "TAX.cpy").write_text("       01 TAX-RATE PIC 9.\n", encoding="utf-8")
            (root / "PROGRAMS" / "TAX-CALC.cbl").write_text("       PROGRAM-ID. TAX-CALC.\n", encoding="utf-8")
            (root / "JOBS" / "PAYROLL.jcl").write_text(
                "//PAYJOB JOB\n//STEP01 EXEC PGM=PAYROLL\n//STEP02 EXEC PROC=DAILY\n",
                encoding="utf-8",
            )
            (root / "PROCS" / "DAILY.proc").write_text("//DAILY PROC\n", encoding="utf-8")

            pli_file = root / "PLI" / "MAIN.pli"
            pli_file.write_text(
                "%INCLUDE CUSTOMER;\nDCL PSAM2 EXTERNAL ENTRY;\nCALL PSAM2();\n",
                encoding="utf-8",
            )
            (root / "PLI" / "PSAM2.pli").write_text("PSAM2: PROC;\nEND PSAM2;\n", encoding="utf-8")
            (root / "INCLUDES" / "CUSTOMER.inc").write_text("DCL CUSTOMER_NAME CHAR(20);\n", encoding="utf-8")

            hlasm_file = root / "ASM" / "MAIN.asm"
            hlasm_file.write_text("         COPY COPYMAC\n         MYMACRO R1\n", encoding="utf-8")
            (root / "MACROS" / "COPYMAC.mac").write_text(
                "COPYMAC MACRO\n         MEND\nMYMACRO MACRO\n         MEND\n",
                encoding="utf-8",
            )

            rexx_file = root / "REXX" / "MAIN.rexx"
            rexx_file.write_text(
                "CALL LOCALPROC\nADDRESS TSO 'EXEC RSAM1'\nLOCALPROC:\nRETURN\n",
                encoding="utf-8",
            )
            (root / "REXX" / "RSAM1.rexx").write_text("SAY 'external'\n", encoding="utf-8")

            payroll_data, _ = _cross_references(root, [payroll])
            self.assertEqual(
                {item["symbol"] for item in payroll_data["outgoing"] if item["resolution_status"] == "resolved"},
                {"EMPLOYEE", "TAX", "TAX-CALC"},
            )
            dynamic_call = next(
                item for item in payroll_data["outgoing"]
                if item["reference_type"] == "cobol_call_dynamic"
            )
            self.assertEqual(dynamic_call["resolution_status"], "dynamic")
            jcl_incoming = next(
                item for item in payroll_data["incoming"]
                if item["reference_type"] == "jcl_exec_pgm"
            )
            self.assertEqual(jcl_incoming["source_file"], "JOBS/PAYROLL.jcl")
            self.assertEqual(jcl_incoming["evidence"], "EXEC PGM=PAYROLL")
            self.assertIsNotNone(jcl_incoming["source_line"])

            jcl_data, _ = _cross_references(root, [root / "JOBS" / "PAYROLL.jcl"])
            self.assertTrue(any(item["reference_type"] == "jcl_exec_proc" for item in jcl_data["outgoing"]))
            pli_data, _ = _cross_references(root, [pli_file])
            self.assertTrue(any(item["reference_type"] == "pl1_include" for item in pli_data["outgoing"]))
            self.assertTrue(any(item["reference_type"] == "pl1_call" for item in pli_data["outgoing"]))
            hlasm_data, _ = _cross_references(root, [hlasm_file])
            self.assertTrue(any(item["reference_type"] == "hlasm_copy" for item in hlasm_data["outgoing"]))
            self.assertTrue(any(item["reference_type"] == "hlasm_macro_call" for item in hlasm_data["outgoing"]))
            rexx_data, _ = _cross_references(root, [rexx_file])
            self.assertTrue(any(item["reference_type"] == "rexx_address_exec" for item in rexx_data["outgoing"]))
            self.assertTrue(any(item["reference_type"] == "rexx_internal_call" for item in rexx_data["internal"]))

    def test_scoped_rexx_include_directives_resolve_incoming_and_library_references(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repository"
            rexx_dir = root / "REXX"
            include_dir = root / "REXXINC"
            library_dir = root / "REXXLIB"
            rexx_dir.mkdir(parents=True)
            include_dir.mkdir()
            library_dir.mkdir()
            caller = rexx_dir / "FIB.rexx"
            caller.write_text(
                "/*%INCLUDE FIBFORM */\n"
                "say format_fib(1, 1)\n",
                encoding="utf-8",
            )
            selected = include_dir / "FIBFORM.rexx"
            selected.write_text(
                "format_fib:\n"
                "    return 'formatted'\n"
                "/*%INCLUDE REXXLIB(HELLO) */\n",
                encoding="utf-8",
            )
            (library_dir / "HELLO.rexx").write_text(
                "say 'hello'\n", encoding="utf-8"
            )
            (root / "zapp.yaml").write_text(
                "propertyGroups:\n"
                "  - language: rexx\n"
                "    libraries:\n"
                "      - name: syslib\n"
                "        type: local\n"
                "        locations:\n"
                "          - REXXINC\n"
                "      - name: REXXLIB\n"
                "        type: local\n"
                "        locations:\n"
                "          - REXXLIB\n",
                encoding="utf-8",
            )

            data, _ = _cross_references(root, [selected])

            self.assertTrue(any(
                item["reference_type"] == "rexx_include"
                and item["source_file"] == "REXX/FIB.rexx"
                and item["target_file"] == "REXXINC/FIBFORM.rexx"
                and item["boundary"] == "incoming"
                for item in data["incoming"]
            ))
            self.assertTrue(any(
                item["reference_type"] == "rexx_include"
                and item["source_file"] == "REXXINC/FIBFORM.rexx"
                and item["target_file"] == "REXXLIB/HELLO.rexx"
                and item["boundary"] == "outgoing"
                for item in data["outgoing"]
            ))

    def test_genuine_zero_dependencies_are_reported_without_false_confirmations(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            source = root / "src" / "empty.py"
            source.parent.mkdir(parents=True)
            source.write_text("value = 1\n", encoding="utf-8")

            data, _ = _cross_references(root, [source])

            self.assertEqual(data["outgoing"], [])
            self.assertEqual(data["incoming"], [])
            self.assertEqual(data["incoming_candidates"], [])
            self.assertEqual(data["indexed_source_file_count"], 1)

    def test_rejects_scope_outside_repository(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            root.mkdir()
            outside = Path(temp_dir) / "outside"
            outside.mkdir()
            with self.assertRaises(ValueError):
                run_scoped_analysis(root, outside, Path(temp_dir) / "out")


    def test_multi_subrepo_cross_references_and_external_nodes(self):
        """Verify cross-subrepo reference resolution across three subrepos and external node properties."""
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = Path(temp_dir) / "multi_repo"
            subrepo_a = repo_root / "subrepo_a"
            subrepo_b = repo_root / "subrepo_b"
            subrepo_c = repo_root / "subrepo_c"
            subrepo_a.mkdir(parents=True)
            subrepo_b.mkdir(parents=True)
            subrepo_c.mkdir(parents=True)

            # subrepo_a has a COBOL program that CALLs a program in subrepo_b, COPYs a copybook in subrepo_c,
            # and CALLs an unresolved program
            (subrepo_a / "PROG_A.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. PROGA.\n"
                "       PROCEDURE DIVISION.\n"
                "           COPY COPYC.\n"
                "           CALL 'PROGB'.\n"
                "           CALL 'UNRESOLVED_PGM'.\n"
                "           STOP RUN.\n",
                encoding="utf-8",
            )
            # subrepo_b contains PROGB
            (subrepo_b / "PROG_B.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. PROGB.\n"
                "       PROCEDURE DIVISION.\n"
                "           STOP RUN.\n",
                encoding="utf-8",
            )
            # subrepo_c contains COPYC.cpy
            (subrepo_c / "COPYC.cpy").write_text(
                "       01 WS-DATA PIC X(10).\n",
                encoding="utf-8",
            )

            # Analyze only subrepo_a
            output = Path(temp_dir) / "output"
            def fake_analyze(**kwargs):
                out = kwargs["output_dir"]
                graph = {
                    "schema_version": "1.0",
                    "nodes": [{
                        "id": "file:subrepo_a/PROG_A.cbl",
                        "name": "PROG_A.cbl",
                        "type": "file",
                        "file_path": "PROG_A.cbl",
                        "sources": ["CodeGraphContext"],
                    }],
                    "edges": [],
                    "metadata": {},
                }
                (out / "shared_graph.json").write_text(json.dumps(graph), encoding="utf-8")
                (out / "merge_report.json").write_text(json.dumps({
                    "tool_status": {"CodeGraphContext": {"success": True}},
                }), encoding="utf-8")
                (out / "analysis_manifest.json").write_text(json.dumps({"artifacts": {}}), encoding="utf-8")
                return []

            with patch("src.selective_analysis.analyze_repository", side_effect=fake_analyze):
                result = run_scoped_analysis(repo_root, subrepo_a, output)

            self.assertEqual(result["status"], "success")

            # Check shared_graph.json
            shared_graph = json.loads((output / "shared_graph.json").read_text(encoding="utf-8"))
            nodes_by_id = {node["id"]: node for node in shared_graph["nodes"]}

            # Internal node: PROG_A.cbl should not be external
            self.assertIn("file:subrepo_a/PROG_A.cbl", nodes_by_id)

            # External nodes: PROG_B.cbl and COPYC.cpy should be present and flagged as external
            self.assertIn("file:subrepo_b/PROG_B.cbl", nodes_by_id)
            self.assertIn("file:subrepo_c/COPYC.cpy", nodes_by_id)

            node_b = nodes_by_id["file:subrepo_b/PROG_B.cbl"]
            self.assertTrue(node_b["properties"]["LegacyDependencyResolver"]["external"])

            node_c = nodes_by_id["file:subrepo_c/COPYC.cpy"]
            self.assertTrue(node_c["properties"]["LegacyDependencyResolver"]["external"])

            # Check call graph and dependency graph
            call_graph = json.loads((output / "call_graph.json").read_text(encoding="utf-8"))
            self.assertTrue(any(
                edge["source"] == "file:subrepo_a/PROG_A.cbl"
                and edge["target"] == "file:subrepo_b/PROG_B.cbl"
                for edge in call_graph["edges"]
            ))

            dep_graph = json.loads((output / "dependency_graph.json").read_text(encoding="utf-8"))
            self.assertTrue(any(
                item["symbol"] == "COPYC" and item["target_file"] == "subrepo_c/COPYC.cpy"
                for item in dep_graph["outgoing_external"]
            ))

            # Unresolved reference reported separately
            unresolved = dep_graph["unresolved"]
            self.assertTrue(any(
                item["symbol"] == "UNRESOLVED_PGM" and item["resolution_status"] == "unresolved"
                for item in unresolved
            ))


    def test_sql_markdown_scoped_analysis_skips_unrelated_lsp_servers(self):
        """Test A: SQL/Markdown scoped subrepo skips Java/Python/JS LSP servers and keeps CGC success."""
        from src.lsp_analyzer import run_lsp_analysis
        from src.codegraph_client import aggregate_analyzer_execution_status

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "parent_repo"
            (root / "java-service" / "src").mkdir(parents=True)
            (root / "java-service" / "src" / "App.java").write_text("class App {}\n", encoding="utf-8")
            (root / "py-service").mkdir(parents=True)
            (root / "py-service" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (root / "js-service").mkdir(parents=True)
            (root / "js-service" / "index.js").write_text("const a = 1;\n", encoding="utf-8")

            db_dir = root / "db-module"
            db_dir.mkdir(parents=True)
            sql_file = db_dir / "001_init.sql"
            md_file = db_dir / "README.md"
            sql_file.write_text("CREATE TABLE users (id INT);\n", encoding="utf-8")
            md_file.write_text("# DB Module\n", encoding="utf-8")

            with patch("src.lsp_analyzer._analyze_language") as mock_analyze_lang:
                lsp_result = run_lsp_analysis(
                    root,
                    selected_files=[sql_file, md_file],
                )
            mock_analyze_lang.assert_not_called()
            self.assertEqual(lsp_result["status"], "skipped")
            self.assertEqual(lsp_result["reason"], "No configured LSP servers for selected file languages")
            self.assertEqual(lsp_result["selected_file_count"], 2)
            self.assertEqual(lsp_result["detected_selected_languages"], {"markdown": 1, "sql": 1})

            summary = aggregate_analyzer_execution_status(
                {
                    "CodeGraphContext": {"success": True, "state": "success"},
                    "LSP": {
                        "success": True,
                        "skipped": True,
                        "state": "skipped",
                        "reason": lsp_result["reason"],
                    },
                },
                selected_analyzers=["CodeGraphContext", "LSP"],
            )
            self.assertEqual(summary["status"], "success")
            self.assertEqual(summary["analyzers"]["CodeGraphContext"]["status"], "success")
            self.assertEqual(summary["analyzers"]["LSP"]["status"], "skipped")

    def test_genuine_lsp_failure_reports_partial_success_when_primary_succeeds(self):
        """Test B: Missing language server reports genuine LSP failure and partial_success overall."""
        from src.lsp_analyzer import run_lsp_analysis
        from src.codegraph_client import aggregate_analyzer_execution_status

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            py_dir = root / "py-mod"
            py_dir.mkdir(parents=True)
            py_file = py_dir / "main.py"
            py_file.write_text("def hello():\n    return 1\n", encoding="utf-8")

            lsp_result = run_lsp_analysis(
                root,
                server_overrides={"python": "nonexistent-lsp-executable-xyz"},
                selected_files=[py_file],
            )
            self.assertEqual(lsp_result["status"], "completed")
            py_status = lsp_result["tool_status"]["LSP:python:pyright"]
            self.assertFalse(py_status["success"])
            self.assertIn("error", py_status)

            summary = aggregate_analyzer_execution_status(
                {
                    "CodeGraphContext": {"success": True, "state": "success"},
                    "LSP": {"success": False, "state": "failed"},
                },
                selected_analyzers=["CodeGraphContext", "LSP"],
            )
            self.assertEqual(summary["status"], "partial_success")
            self.assertEqual(summary["analyzers"]["CodeGraphContext"]["status"], "success")
            self.assertEqual(summary["analyzers"]["LSP"]["status"], "failed")

    def test_java_cross_subrepo_resolution(self):
        """Test C: Cross-subrepo Java imports resolve to external modules."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            (root / "module-a" / "src").mkdir(parents=True)
            (root / "module-b" / "src").mkdir(parents=True)
            (root / "module-c" / "src").mkdir(parents=True)

            main_java = root / "module-a" / "src" / "Main.java"
            main_java.write_text(
                "package com.app.a;\n"
                "import com.app.b.Helper;\n"
                "import com.app.c.Utility;\n"
                "public class Main {\n"
                "    void run() { Helper.assist(); Utility.format(); }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "module-b" / "src" / "Helper.java").write_text(
                "package com.app.b;\npublic class Helper { public static void assist() {} }\n",
                encoding="utf-8",
            )
            (root / "module-c" / "src" / "Utility.java").write_text(
                "package com.app.c;\npublic class Utility { public static void format() {} }\n",
                encoding="utf-8",
            )

            data, _ = _cross_references(root, [main_java])
            outgoing_targets = {
                item["symbol"]: (item["target_file"], item["boundary"], item["resolution_status"])
                for item in data["outgoing"]
            }
            self.assertEqual(
                outgoing_targets["com.app.b.Helper"],
                ("module-b/src/Helper.java", "outgoing", "resolved"),
            )
            self.assertEqual(
                outgoing_targets["com.app.c.Utility"],
                ("module-c/src/Utility.java", "outgoing", "resolved"),
            )

    def test_external_stdlib_and_third_party_imports_not_marked_unresolved(self):
        """Test D: Standard-library and third-party imports are classified as external_library, not unresolved."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "repo"
            (root / "mod-a").mkdir(parents=True)
            (root / "mod-b").mkdir(parents=True)
            # Even if a local file named List.java exists, java.util.List must NOT falsely match it
            (root / "mod-b" / "List.java").write_text("class List {}\n", encoding="utf-8")

            service = root / "mod-a" / "Service.java"
            service.write_text(
                "import java.util.List;\n"
                "import org.springframework.stereotype.Service;\n"
                "import com.missing.UnknownLocal;\n"
                "public class Service {}\n",
                encoding="utf-8",
            )

            data, _ = _cross_references(root, [service])
            by_symbol = {item["symbol"]: item for item in data["outgoing"]}

            self.assertEqual(by_symbol["java.util.List"]["resolution_status"], "external_library")
            self.assertIsNone(by_symbol["java.util.List"]["target_file"])
            self.assertEqual(by_symbol["java.util.List"]["boundary"], "external_resource")

            self.assertEqual(
                by_symbol["org.springframework.stereotype.Service"]["resolution_status"],
                "external_library",
            )
            self.assertEqual(by_symbol["com.missing.UnknownLocal"]["resolution_status"], "unresolved")
            self.assertEqual(data["unresolved_reference_count"], 1)

    def test_large_repository_cross_references_performance(self):
        """Test E: 9,000+ file repository resolves cross-references quickly in O(N + M*K) without timeouts."""
        import time
        import tracemalloc

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "large_repo"
            # Create 9,050 lightweight Java files across 10 subrepos
            for sub_idx in range(10):
                sub_dir = root / f"subrepo_{sub_idx}" / "src" / "main" / "java" / "org" / "example" / f"pkg{sub_idx}"
                sub_dir.mkdir(parents=True)
                for file_idx in range(905):
                    (sub_dir / f"Class_{sub_idx}_{file_idx}.java").write_text(
                        f"package org.example.pkg{sub_idx};\n"
                        "import java.util.List;\n"
                        "import java.util.Map;\n"
                        "import org.springframework.stereotype.Service;\n"
                        f"public class Class_{sub_idx}_{file_idx} {{}}\n",
                        encoding="utf-8",
                    )

            selected = root / "subrepo_0" / "src" / "main" / "java" / "org" / "example" / "pkg0" / "Class_0_0.java"
            selected.write_text(
                "package org.example.pkg0;\n"
                "import java.util.List;\n"
                "import org.example.pkg5.Class_5_42;\n"
                "public class Class_0_0 {}\n",
                encoding="utf-8",
            )

            started = time.monotonic()
            data, _ = _cross_references(root, [selected])
            elapsed = time.monotonic() - started

            self.assertGreaterEqual(data["indexed_source_file_count"], 9000)
            self.assertLess(elapsed, 15.0)
            self.assertIn("performance", data)
            self.assertTrue(any(
                item["symbol"] == "org.example.pkg5.Class_5_42"
                and item["target_file"] == "subrepo_5/src/main/java/org/example/pkg5/Class_5_42.java"
                and item["resolution_status"] == "resolved"
                for item in data["outgoing"]
            ))


if __name__ == "__main__":
    unittest.main()

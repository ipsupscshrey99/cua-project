import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import main
from main import GitHubRepository, clone_github_repository, parse_args, parse_github_url
from src.codegraph_client import _mermaid_diagram, analyze_repository
from src.language_detector import detect_repository_languages
from src.routing_engine import RoutingPlan, create_routing_plan
from src.visualizer import (
    build_visualization_data,
    render_diagram_visualization,
    render_shared_graph_visualization,
)


class TestAnalyzeRepository(unittest.TestCase):
    def test_lsp_is_enabled_by_default_and_can_be_disabled(self):
        self.assertTrue(parse_args(["repository", "--scope", "."]).lsp)
        self.assertFalse(parse_args(["repository", "--scope", ".", "--no-lsp"]).lsp)

    def test_default_routing_runs_lsp_to_report_unavailable_legacy_provider(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir)
            (repository / "program.rpgle").write_text("", encoding="utf-8")
            detection = detect_repository_languages(repository, force_fallback=True)

            plan = create_routing_plan(repository, detection)

        self.assertIn("LSP", plan.selected_analyzers)
        self.assertIn("LSP", plan.unavailable_analyzers)
        self.assertNotIn("CodeGraphContext", plan.selected_analyzers)

    def test_full_repository_merge_integrates_legacy_edges_and_source_facts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "sample-repo"
            root.mkdir()
            (root / "MAIN.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. MAIN.\n"
                "       PROCEDURE DIVISION.\n"
                "           CALL 'SUB'.\n"
                "           COPY COMMON.\n",
                encoding="utf-8",
            )
            (root / "SUB.cbl").write_text(
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. SUB.\n",
                encoding="utf-8",
            )
            (root / "COMMON.cpy").write_text(
                "       01 COMMON-RECORD PIC X.\n",
                encoding="utf-8",
            )
            output = Path(temp_dir) / "artifacts"
            detection = detect_repository_languages(root, force_fallback=True)
            plan = RoutingPlan(
                repository=str(root),
                policy="selective",
                detected_languages=detection.to_dict(),
                required_capabilities=[],
                available_analyzers={},
                selected_analyzers=[],
                reasons={},
                scopes={},
                skipped_analyzers={},
                unavailable_analyzers={},
                unsupported_capabilities=[],
                expected_outputs=[],
                limitations=[],
            )

            generated = analyze_repository(
                root, output, routing_plan=plan, lsp_enabled=False
            )

            graph = __import__("json").loads(
                (output / "shared_graph.json").read_text(encoding="utf-8")
            )
            manifest = __import__("json").loads(
                (output / "analysis_manifest.json").read_text(encoding="utf-8")
            )
            legacy = __import__("json").loads(
                (output / "legacy_analysis.json").read_text(encoding="utf-8")
            )
            facts = __import__("json").loads(
                (output / "source_facts.json").read_text(encoding="utf-8")
            )

            edge_types = {edge["type"] for edge in graph["edges"]}
            self.assertIn("CALLS", edge_types)
            self.assertIn("INCLUDES", edge_types)
            nodes_by_id = {node["id"]: node for node in graph["nodes"]}
            call_edge = next(edge for edge in graph["edges"] if edge["type"] == "CALLS")
            self.assertEqual(call_edge["sources"], ["LegacyDependencyResolver"])
            self.assertEqual(nodes_by_id[call_edge["source"]]["file_path"], "MAIN.cbl")
            self.assertEqual(nodes_by_id[call_edge["target"]]["file_path"], "SUB.cbl")
            self.assertEqual(
                call_edge["properties"]["LegacyDependencyResolver"]["references"][0]["line"],
                4,
            )
            include_edge = next(
                edge for edge in graph["edges"] if edge["type"] == "INCLUDES"
            )
            self.assertEqual(nodes_by_id[include_edge["target"]]["file_path"], "COMMON.cpy")
            self.assertTrue(any(
                fact["property"] == "cobol_program_id"
                and fact["file_path"] == "MAIN.cbl"
                for fact in facts["source_facts"]
            ))
            self.assertEqual(legacy["summary"]["status"], "success")
            self.assertEqual(legacy["summary"]["call_edge_count"], 1)
            self.assertEqual(legacy["summary"]["resolved_relationship_count"], 2)
            self.assertEqual(
                legacy["summary"]["source_fact_count"], len(facts["source_facts"])
            )
            self.assertTrue(manifest["tool_status"]["LegacyDependencyResolver"]["success"])
            self.assertTrue(Path(manifest["artifacts"]["legacy_analysis"]).is_file())
            self.assertIn((output / "legacy_analysis.json").resolve(), generated)

    def test_writes_graph_artifacts_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repository = root / "sample-repo"
            repository.mkdir()
            output_dir = root / "artifacts"

            async def write_cgc_output(*args, **kwargs):
                native_graph = args[1] / "codegraphcontext_graph.json"
                native_graph.write_text(
                    '{"nodes":[],"edges":[],"total_node_count":0,"total_edge_count":0}',
                    encoding="utf-8",
                )
                return [native_graph]

            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock
            ) as run_mcp, patch(
                "src.codegraph_client.run_graphify_analysis",
                return_value={
                    "graph_path": output_dir / "graphify-out" / "graph.json",
                    "analysis_path": None,
                    "graph": {"nodes": [], "links": []},
                    "analysis": {},
                },
            ):
                run_mcp.side_effect = write_cgc_output
                artifacts = analyze_repository(
                    repository=repository,
                    output_dir=output_dir,
                    database="ladybugdb",
                    routing_policy="hybrid",
                )

            self.assertIn(output_dir.resolve() / "shared_graph.json", artifacts)
            self.assertIn(output_dir.resolve() / "shared_graph.html", artifacts)
            self.assertIn(output_dir.resolve() / "index.html", artifacts)
            self.assertIn(output_dir.resolve() / "merge_report.json", artifacts)
            report = __import__("json").loads(
                (output_dir / "merge_report.json").read_text(encoding="utf-8")
            )
            self.assertTrue(report["tool_status"]["CodeGraphContext"]["success"])
            self.assertTrue(report["tool_status"]["Graphify"]["success"])
            run_mcp.assert_awaited_once_with(
                repository.resolve(),
                output_dir.resolve(),
                "ladybugdb",
                2000,
                None,
                None,
                job_timeout_seconds=7200,
            )

    def test_optional_lsp_results_merge_into_shared_graph(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repository = root / "sample-repo"
            repository.mkdir()
            output_dir = root / "artifacts"
            source = "LSP:python:pyright"

            async def write_cgc_output(*args, **kwargs):
                native_graph = args[1] / "codegraphcontext_graph.json"
                native_graph.write_text(
                    '{"nodes":[],"edges":[],"total_node_count":0,"total_edge_count":0}',
                    encoding="utf-8",
                )
                return [native_graph]

            graphify = {
                "nodes": [{
                    "id": "graphify-greet", "label": "greet", "_callable": True,
                    "source_file": "src/app.py", "source_location": "L1",
                }],
                "links": [],
            }
            lsp_result = {
                "analyses": {source: {
                    "nodes": [{
                        "id": "lsp-greet", "kind": "function", "name": "greet",
                        "file_path": "src/app.py", "line_number": 1,
                        "properties": {
                            "name": "greet", "kind": "function", "path": "src/app.py",
                            "line_number": 1, "qualified_name": "greet",
                        },
                    }],
                    "edges": [], "analysis": {"language": "python", "server": "pyright"},
                }},
                "tool_status": {source: {
                    "success": True, "server": "pyright", "file_count": 1,
                    "partial": True, "unsupported_capabilities": ["call_hierarchy"],
                }},
                "detected_languages": {"python": {"file_count": 1, "project_markers": []}},
                "unsupported_languages": [],
            }

            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock,
                side_effect=write_cgc_output,
            ), patch(
                "src.codegraph_client.run_graphify_analysis",
                return_value={"graph_path": output_dir / "graphify-out" / "graph.json",
                             "analysis_path": None, "graph": graphify, "analysis": {}},
            ), patch("src.codegraph_client.run_lsp_analysis", return_value=lsp_result):
                analyze_repository(repository, output_dir, lsp_enabled=True, routing_policy="hybrid")

            graph = __import__("json").loads(
                (output_dir / "shared_graph.json").read_text(encoding="utf-8")
            )
            report = __import__("json").loads(
                (output_dir / "merge_report.json").read_text(encoding="utf-8")
            )
            greet = next(node for node in graph["nodes"] if node["name"] == "greet")
            self.assertEqual(greet["sources"], ["Graphify", source])
            self.assertEqual(report["lsp"]["source_status"][source]["normalization_success"], True)
            self.assertIn(source, graph["metadata"]["analysis_sources"])
            self.assertTrue(any("partial" in warning and source in warning for warning in report["warnings"]))

    def test_lsp_integration_failure_keeps_existing_analyzers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repository = root / "sample-repo"
            repository.mkdir()
            output_dir = root / "artifacts"

            async def write_cgc_output(*args, **kwargs):
                native_graph = args[1] / "codegraphcontext_graph.json"
                native_graph.write_text(
                    '{"nodes":[],"edges":[],"total_node_count":0,"total_edge_count":0}',
                    encoding="utf-8",
                )
                return [native_graph]

            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock,
                side_effect=write_cgc_output,
            ), patch(
                "src.codegraph_client.run_graphify_analysis",
                return_value={"graph_path": output_dir / "graphify-out" / "graph.json",
                             "analysis_path": None, "graph": {"nodes": [], "links": []}, "analysis": {}},
            ), patch(
                "src.codegraph_client.run_lsp_analysis", side_effect=RuntimeError("server unavailable")
            ):
                analyze_repository(repository, output_dir, lsp_enabled=True, routing_policy="hybrid")

            graph = __import__("json").loads(
                (output_dir / "shared_graph.json").read_text(encoding="utf-8")
            )
            report = __import__("json").loads(
                (output_dir / "merge_report.json").read_text(encoding="utf-8")
            )
            self.assertTrue(report["tool_status"]["CodeGraphContext"]["success"])
            self.assertTrue(report["tool_status"]["Graphify"]["success"])
            self.assertFalse(report["tool_status"]["LSP:integration"]["success"])
            self.assertTrue(report["shared_graph_saved"])
            self.assertEqual(
                graph["metadata"]["analysis_sources"], ["CodeGraphContext", "Graphify"]
            )

    def test_preserves_graphify_results_when_codegraph_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repository = root / "sample-repo"
            repository.mkdir()
            output_dir = root / "artifacts"
            graphify = {
                "graph_path": output_dir / "graphify-out" / "graph.json",
                "analysis_path": None,
                "graph": {"nodes": [], "links": []},
                "analysis": {},
            }
            with patch(
                "src.codegraph_client._analyze_with_mcp",
                new_callable=AsyncMock,
                side_effect=RuntimeError("CGC unavailable"),
            ), patch("src.codegraph_client.run_graphify_analysis", return_value=graphify):
                artifacts = analyze_repository(repository, output_dir, routing_policy="hybrid")

            report = __import__("json").loads(
                (output_dir / "merge_report.json").read_text(encoding="utf-8")
            )
            self.assertFalse(report["tool_status"]["CodeGraphContext"]["success"])
            self.assertTrue(report["tool_status"]["Graphify"]["success"])
            self.assertTrue(report["shared_graph_saved"])
            self.assertIn(output_dir.resolve() / "shared_graph.json", artifacts)

    def test_preserves_codegraph_results_when_graphify_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repository = root / "sample-repo"
            repository.mkdir()
            output_dir = root / "artifacts"

            async def write_cgc_output(*args, **kwargs):
                (args[1] / "codegraphcontext_graph.json").write_text(
                    '{"nodes":[],"edges":[],"total_node_count":0,"total_edge_count":0}',
                    encoding="utf-8",
                )
                return []

            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock,
                side_effect=write_cgc_output,
            ), patch(
                "src.codegraph_client.run_graphify_analysis",
                side_effect=RuntimeError("Graphify unavailable"),
            ):
                artifacts = analyze_repository(repository, output_dir, routing_policy="hybrid")

            import json
            report = json.loads((output_dir / "merge_report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["tool_status"]["CodeGraphContext"]["success"])
            self.assertFalse(report["tool_status"]["Graphify"]["success"])
            self.assertIsNone(report["source_counts"]["Graphify"]["raw_nodes"])
            self.assertTrue(report["shared_graph_saved"])
            self.assertIn(output_dir.resolve() / "shared_graph.json", artifacts)

    def test_rejects_missing_repository_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock
            ) as run_mcp:
                with self.assertRaisesRegex(ValueError, "Repository folder does not exist"):
                    analyze_repository(Path(temp_dir) / "missing", Path(temp_dir) / "artifacts")
            run_mcp.assert_not_awaited()

    def test_rejects_nonpositive_edge_limit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir)
            with patch(
                "src.codegraph_client._analyze_with_mcp", new_callable=AsyncMock
            ) as run_mcp:
                with self.assertRaisesRegex(ValueError, "greater than zero"):
                    analyze_repository(repository, repository / "artifacts", max_edges=0)
            run_mcp.assert_not_awaited()

    def test_mermaid_diagram_includes_relationship_and_file_labels(self):
        edges = [
            {
                "source_name": "main",
                "source_path": "src/main.py",
                "relation": "CALLS",
                "target_name": "run_demo",
                "target_path": "src/main.py",
            }
        ]

        diagram = _mermaid_diagram(edges, file_level=True)

        self.assertIn('n0["src/main.py"] -->|CALLS| n0["src/main.py"]', diagram)


class TestMain(unittest.TestCase):
    @staticmethod
    def write_success_report(output_dir):
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "merge_report.json").write_text(
            '{"tool_status":{"CodeGraphContext":{"success":true},"Graphify":{"success":true}},"shared_graph_saved":true}',
            encoding="utf-8",
        )

    def test_parse_github_repository_and_branch_url(self):
        source = parse_github_url("https://github.com/acme/service/tree/feature%2Fgraph")

        self.assertEqual(source.clone_url, "https://github.com/acme/service.git")
        self.assertEqual(source.name, "service")
        self.assertEqual(source.branch, "feature/graph")

    def test_branch_argument_overrides_url_branch(self):
        source = parse_github_url(
            "https://github.com/acme/service/tree/main", branch_override="release"
        )

        self.assertEqual(source.branch, "release")

    def test_rejects_non_github_urls_and_embedded_credentials(self):
        for url in (
            "https://gitlab.com/acme/service",
            "https://user:token@github.com/acme/service",
            "https://github.com/acme",
            "https://github.com/acme/%2e%2e",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                parse_github_url(url)

    def test_clone_uses_shallow_git_clone_and_selected_branch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "service"

            def complete_clone(command, **_kwargs):
                destination.mkdir()
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("main.shutil.which", return_value="git"), patch(
                "main.subprocess.run", side_effect=complete_clone
            ) as run_git:
                cloned = clone_github_repository(
                    GitHubRepository("https://github.com/acme/service.git", "service", "main"),
                    Path(temp_dir),
                )

            self.assertEqual(cloned, destination)
            command = run_git.call_args.args[0]
            self.assertIn("--depth", command)
            self.assertIn("--branch", command)
            self.assertIn("main", command)
            self.assertEqual(command[-2], "https://github.com/acme/service.git")

    def test_github_url_is_cloned_before_lightweight_discovery(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            clone_root = Path(temp_dir) / "clone-root"
            repository = clone_root / "service"
            repository.mkdir(parents=True)
            (repository / "Main.java").write_text("class Main {}", encoding="utf-8")

            with patch("main.clone_github_repository", return_value=repository) as clone, patch(
                "main.run_scoped_analysis"
            ) as analyze:
                result = main.main([
                    "https://github.com/acme/service/tree/main"
                ])

            self.assertEqual(result, 0)
            clone.assert_called_once()
            analyze.assert_not_called()

    def test_local_repository_without_scope_only_discovers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir) / "local-repo"
            repository.mkdir()
            (repository / "main.py").write_text("print('hello')", encoding="utf-8")
            with patch("main.run_scoped_analysis") as analyze:
                result = main.main([str(repository)])

            self.assertEqual(result, 0)
            analyze.assert_not_called()

    def test_lsp_options_are_forwarded_to_analysis(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir) / "local-repo"
            scope = repository / "src"
            scope.mkdir(parents=True)
            (scope / "main.py").write_text("print('hello')", encoding="utf-8")
            output_dir = Path(temp_dir) / "artifacts"
            result_data = {
                "status": "success",
                "manifest": {"selected_tools": [], "tool_errors": {}},
            }
            with patch("main.run_scoped_analysis", return_value=result_data) as run_analysis:
                result = main.main([
                    str(repository), "--scope", "src", "--output-dir", str(output_dir), "--lsp",
                    "--lsp-server", "python=pyright-langserver", "--lsp-timeout", "12",
                ])

        self.assertEqual(result, 0)
        self.assertTrue(run_analysis.call_args.kwargs["lsp_enabled"])
        self.assertEqual(run_analysis.call_args.kwargs["lsp_servers"], {"python": "pyright-langserver"})
        self.assertEqual(run_analysis.call_args.kwargs["lsp_timeout"], 12.0)
        self.assertEqual(run_analysis.call_args.kwargs["scope"], scope.resolve())

    def test_visualize_opens_local_artifact_index(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir) / "local-repo"
            scope = repository / "src"
            scope.mkdir(parents=True)
            (scope / "main.py").write_text("print('hello')", encoding="utf-8")
            output_dir = Path(temp_dir) / "artifacts"
            output_dir.mkdir()
            (output_dir / "index.html").write_text("<html></html>", encoding="utf-8")
            result_data = {
                "status": "success",
                "manifest": {"selected_tools": [], "tool_errors": {}},
            }
            with patch("main.run_scoped_analysis", return_value=result_data), patch(
                "main.webbrowser.open", return_value=True
            ) as open_browser:
                result = main.main([
                    str(repository), "--scope", "src", "--output-dir", str(output_dir), "--visualize"
                ])

            self.assertEqual(result, 0)
            open_browser.assert_called_once_with((output_dir / "index.html").resolve().as_uri(), new=2)

    def test_partial_analysis_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = Path(temp_dir) / "local-repo"
            scope = repository / "src"
            scope.mkdir(parents=True)
            (scope / "main.py").write_text("print('hello')", encoding="utf-8")
            output_dir = Path(temp_dir) / "artifacts"
            result_data = {
                "status": "partial",
                "manifest": {
                    "selected_tools": ["CodeGraphContext"],
                    "tool_errors": {"Graphify": "missing"},
                },
            }
            with patch("main.run_scoped_analysis", return_value=result_data):
                result = main.main([
                    str(repository), "--scope", "src", "--output-dir", str(output_dir)
                ])
        self.assertEqual(result, 1)


class TestVisualization(unittest.TestCase):
    def test_shared_graph_visualization_uses_merged_provenance(self):
        page = render_shared_graph_visualization({
            "schema_version": "1.0",
            "nodes": [{
                "id": "function:src/main.py:run@1", "type": "function", "name": "run",
                "file_path": "src/main.py", "line_number": 1,
                "sources": ["CodeGraphContext", "Graphify"],
                "entry_point_status": "inferred_true",
                "properties": {"CodeGraphContext": {"name": "run", "api_key": "do-not-export"}},
                "source_facts": [{
                    "property": "entry_point", "value": True, "source": "Integration",
                    "evidence": "src/main.py:4 calls run() under __main__ guard",
                    "confidence": "inferred",
                }],
            }],
            "edges": [],
        })

        self.assertIn("CodeGraphContext, Graphify", page)
        self.assertIn("inferred_true", page)
        self.assertIn("src/main.py", page)
        self.assertIn("[REDACTED]", page)
        self.assertIn("__main__ guard", page)
        self.assertNotIn("do-not-export", page)
        self.assertIn("No relationship edges were generated", page)

    def test_node_labels_keep_full_type_names(self):
        data = build_visualization_data(
            [
                {
                    "source_labels": "Function",
                    "source_properties": {"name": "run", "path": "src/main.py"},
                    "target_labels": "Class",
                    "target_properties": {"name": "Runner", "path": "src/main.py"},
                    "relation": "CALLS",
                }
            ]
        )

        self.assertEqual([node["kind"] for node in data["nodes"]], ["Function", "Class"])

    def test_graph_page_shows_safe_node_and_relationship_details(self):
        edges = [
            {
                "source_labels": ["Function"],
                "source_properties": {
                    "name": "save_user",
                    "path": "src/repository.py",
                    "line_number": 24,
                    "return_type": "User",
                    "api_key": "do-not-export",
                },
                "source_name": "save_user",
                "source_path": "src/repository.py",
                "relation": "CALLS",
                "relationship_properties": {"confidence_label": "HIGH"},
                "target_labels": ["Function"],
                "target_properties": {
                    "name": "write_record",
                    "path": "src/database.py",
                    "line_number": 81,
                },
                "target_name": "write_record",
                "target_path": "src/database.py",
            }
        ]

        data = build_visualization_data(edges)
        html_page = render_diagram_visualization(
            edges, "Call Graph", "sample-repo", total_edges=1
        )

        self.assertEqual(len(data["nodes"]), 2)
        self.assertEqual(data["nodes"][0]["properties"]["api_key"], "[REDACTED]")
        self.assertEqual(data["edges"][0]["properties"]["confidence_label"], "HIGH")
        self.assertIn("--bg:#0b1115", html_page)
        self.assertIn("detail-properties", html_page)
        self.assertIn("save_user", html_page)
        self.assertIn("return_type", html_page)
        self.assertNotIn("do-not-export", html_page)

if __name__ == "__main__":
    unittest.main()

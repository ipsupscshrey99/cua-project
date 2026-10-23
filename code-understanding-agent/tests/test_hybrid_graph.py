import json
import tempfile
import unittest
from pathlib import Path

from src.shared_graph import (
    merge_normalized_graphs,
    normalize_codegraphcontext,
    normalize_graphify,
    save_shared_graph,
)
from src.entry_points import detect_python_entry_points
from src.graph_loader import GraphLoader
from src.query_engine import QueryEngine


class TestHybridGraph(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repository = Path(self.temp_dir.name) / "repo"
        self.repository.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_detects_function_called_from_python_main_guard(self):
        source = self.repository / "src" / "main.py"
        source.parent.mkdir()
        source.write_text(
            "def run_demo():\n    pass\n\n"
            "if __name__ == \"__main__\":\n    run_demo()\n",
            encoding="utf-8",
        )

        findings = detect_python_entry_points(self.repository)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["file_path"], "src/main.py")
        self.assertEqual(findings[0]["name"], "run_demo")
        self.assertEqual(findings[0]["line_number"], 1)
        self.assertEqual(findings[0]["confidence"], "inferred")

    def graphify_data(self):
        return {
            "directed": False,
            "nodes": [
                {
                    "id": "src_main_main",
                    "label": "main",
                    "_callable": True,
                    "_origin": "ast",
                    "source_file": "src/main.py",
                    "source_location": "L1",
                    "community": 0,
                    "complexity": 2,
                },
                {
                    "id": "src_main_helper",
                    "label": "helper",
                    "_callable": True,
                    "_origin": "ast",
                    "source_file": "src/main.py",
                    "source_location": "L8",
                },
                {
                    "id": "src_other_main",
                    "label": "main",
                    "_callable": True,
                    "_origin": "ast",
                    "source_file": "src/other.py",
                    "source_location": "L1",
                },
            ],
            "links": [
                {
                    "source": "src_main_main",
                    "target": "src_main_helper",
                    "relation": "calls",
                    "_origin": "ast",
                    "confidence": "EXTRACTED",
                }
            ],
        }

    def codegraph_data(self):
        return {
            "nodes": [
                {
                    "id": "cgc-main",
                    "labels": ["Function"],
                    "properties": {
                        "name": "main",
                        "path": str(self.repository / "src" / "main.py"),
                        "line_number": 1,
                        "is_entry_point": True,
                        "complexity": 3,
                    },
                },
                {
                    "id": "cgc-helper",
                    "labels": ["Function"],
                    "properties": {
                        "name": "helper",
                        "path": str(self.repository / "src" / "main.py"),
                        "line_number": 8,
                    },
                },
            ],
            "edges": [
                {
                    "source": "cgc-main",
                    "target": "cgc-helper",
                    "relation": "CALLS",
                    "properties": {"confidence_label": "HIGH"},
                }
            ],
        }

    def test_normalizes_graphify_native_nodes_links_and_analysis(self):
        analysis = {"communities": {"0": ["src_main_main"]}, "gods": []}
        normalized = normalize_graphify(self.graphify_data(), self.repository, analysis)

        self.assertEqual(len(normalized["nodes"]), 3)
        self.assertEqual(normalized["nodes"][0]["sources"], ["Graphify"])
        self.assertEqual(normalized["edges"][0]["type"], "CALLS")
        self.assertEqual(normalized["analysis"], analysis)

    def test_merge_deduplicates_nodes_edges_and_keeps_provenance(self):
        graphify = normalize_graphify(self.graphify_data(), self.repository)
        cgc = normalize_codegraphcontext(self.codegraph_data(), self.repository)
        graph, report = merge_normalized_graphs(
            {"Graphify": graphify, "CodeGraphContext": cgc},
            self.repository,
            {"Graphify": {"success": True}, "CodeGraphContext": {"success": True}},
            {},
        )

        main_node = next(node for node in graph["nodes"] if node["name"] == "main" and node["file_path"] == "src/main.py")
        self.assertEqual(main_node["sources"], ["CodeGraphContext", "Graphify"])
        self.assertEqual(main_node["entry_point_status"], "reported_true")
        self.assertEqual(main_node["properties"]["Graphify"]["community"], 0)
        self.assertEqual(main_node["properties"]["CodeGraphContext"]["is_entry_point"], True)
        self.assertEqual(len(graph["edges"]), 1)
        self.assertEqual(graph["edges"][0]["sources"], ["CodeGraphContext", "Graphify"])
        self.assertEqual(report["merged_duplicates"], {"nodes": 2, "edges": 1})

    def test_same_named_functions_in_different_files_do_not_merge(self):
        normalized = normalize_graphify(self.graphify_data(), self.repository)
        same_name = [node for node in normalized["nodes"] if node["name"] == "main"]

        self.assertEqual(len(same_name), 2)
        self.assertNotEqual(same_name[0]["id"], same_name[1]["id"])

    def test_same_named_parameters_in_different_functions_do_not_merge(self):
        normalized = normalize_codegraphcontext({
            "nodes": [
                {"id": "param-a", "labels": ["Parameter"], "properties": {
                    "name": "self", "path": str(self.repository / "src" / "service.py"),
                    "function_line_number": 4,
                }},
                {"id": "param-b", "labels": ["Parameter"], "properties": {
                    "name": "self", "path": str(self.repository / "src" / "service.py"),
                    "function_line_number": 20,
                }},
            ],
            "edges": [],
        }, self.repository)

        self.assertEqual([node["type"] for node in normalized["nodes"]], ["parameter", "parameter"])
        self.assertNotEqual(normalized["nodes"][0]["id"], normalized["nodes"][1]["id"])

    def test_unlocated_same_named_functions_keep_native_identity(self):
        normalized = normalize_codegraphcontext({
            "nodes": [
                {"id": "function-a", "labels": ["Function"], "properties": {
                    "name": "build", "path": str(self.repository / "src" / "module.py"),
                }},
                {"id": "function-b", "labels": ["Function"], "properties": {
                    "name": "build", "path": str(self.repository / "src" / "module.py"),
                }},
            ],
            "edges": [],
        }, self.repository)

        self.assertNotEqual(normalized["nodes"][0]["id"], normalized["nodes"][1]["id"])

    def test_entry_point_absence_stays_unknown(self):
        normalized = normalize_graphify(self.graphify_data(), self.repository)
        graph, _ = merge_normalized_graphs(
            {"Graphify": normalized}, self.repository, {"Graphify": {"success": True}}, {}
        )

        main_node = next(node for node in graph["nodes"] if node["name"] == "main")
        self.assertEqual(main_node["entry_point_status"], "unknown")
        self.assertFalse(any(fact["property"] == "entry_point" for fact in main_node["source_facts"]))
        self.assertEqual(main_node["source_facts"][0]["source"], "Integration")

    def test_inferred_entry_point_is_queryable_with_evidence(self):
        graphify = normalize_graphify(self.graphify_data(), self.repository)
        graph, report = merge_normalized_graphs(
            {"Graphify": graphify}, self.repository, {"Graphify": {"success": True}}, {},
            inferred_entry_points=[{
                "file_path": "src/main.py", "name": "main", "line_number": 1,
                "evidence": "src/main.py:20 calls main() under __main__ guard",
                "confidence": "inferred",
            }],
        )
        graph_path = self.repository / "shared_graph.json"
        save_shared_graph(graph_path, graph)
        engine = QueryEngine(GraphLoader(str(graph_path)).load())

        main_node = next(node for node in graph["nodes"] if node["name"] == "main")
        self.assertEqual(main_node["entry_point_status"], "inferred_true")
        self.assertEqual(engine.get_entry_points()[0]["id"], main_node["id"])
        self.assertEqual(report["entry_point_findings"][0]["confidence"], "inferred")
        self.assertEqual(report["unresolved_entry_point_count"], 0)

    def test_conflicted_entry_point_is_not_returned_as_confirmed(self):
        graph_path = self.repository / "shared_graph.json"
        graph_path.write_text(json.dumps({
            "schema_version": "1.0",
            "metadata": {"repository_root": str(self.repository), "analysis": {}, "tool_status": {}},
            "nodes": [{
                "id": "function:src/main.py:main@1", "type": "function", "name": "main",
                "file_path": "src/main.py", "entry_point_status": "conflict",
                "source_facts": [{"property": "entry_point", "value": True}],
            }],
            "edges": [],
        }), encoding="utf-8")
        engine = QueryEngine(GraphLoader(str(graph_path)).load())

        self.assertEqual(engine.get_entry_points(), [])

    def test_reports_conflicting_properties_without_overwriting(self):
        graph, report = merge_normalized_graphs(
            {
                "Graphify": normalize_graphify(self.graphify_data(), self.repository),
                "CodeGraphContext": normalize_codegraphcontext(self.codegraph_data(), self.repository),
            },
            self.repository,
            {"Graphify": {"success": True}, "CodeGraphContext": {"success": True}},
            {},
        )

        main_node = next(node for node in graph["nodes"] if node["name"] == "main" and node["file_path"] == "src/main.py")
        complexity_conflicts = [item for item in report["conflicting_facts"] if item["record_id"] == main_node["id"] and item["property"] == "complexity"]
        self.assertEqual(len(complexity_conflicts), 1)
        self.assertEqual(complexity_conflicts[0]["values"], {"Graphify": 2, "CodeGraphContext": 3})

    def test_distinct_relationship_types_are_not_merged(self):
        graphify = normalize_graphify(self.graphify_data(), self.repository)
        cgc_data = self.codegraph_data()
        cgc_data["edges"][0]["relation"] = "IMPORTS"
        cgc = normalize_codegraphcontext(cgc_data, self.repository)
        graph, _ = merge_normalized_graphs(
            {"Graphify": graphify, "CodeGraphContext": cgc},
            self.repository,
            {"Graphify": {"success": True}, "CodeGraphContext": {"success": True}},
            {},
        )

        self.assertEqual({edge["type"] for edge in graph["edges"]}, {"CALLS", "IMPORTS"})

    def test_duplicate_same_source_edges_preserve_distinct_observations(self):
        graphify_data = self.graphify_data()
        graphify_data["links"][0]["context"] = "first call site"
        duplicate = dict(graphify_data["links"][0])
        duplicate["context"] = "second call site"
        graphify_data["links"].append(duplicate)
        graph, report = merge_normalized_graphs(
            {"Graphify": normalize_graphify(graphify_data, self.repository)},
            self.repository,
            {"Graphify": {"success": True}},
            {},
        )

        self.assertEqual(len(graph["edges"]), 1)
        edge = graph["edges"][0]
        context_fact_values = {
            fact["value"] for fact in edge["source_facts"] if fact["property"] == "context"
        }
        self.assertEqual(context_fact_values, {"first call site", "second call site"})
        conflict = next(item for item in report["conflicting_facts"] if item["property"] == "context")
        self.assertEqual(conflict["values"]["Graphify"], ["first call site", "second call site"])

    def test_conflicting_entry_point_facts_keep_both_sources(self):
        graphify_data = {"nodes": [
            {"id": "main", "label": "main", "_callable": True,
             "source_file": "src/main.py", "source_location": "L1", "entry_point": False}
        ], "links": []}
        cgc_data = {"nodes": [
            {"id": "main-cgc", "labels": ["Function"], "properties": {
                "name": "main", "path": str(self.repository / "src" / "main.py"),
                "line_number": 1, "is_entry_point": True,
            }}
        ], "edges": []}
        graph, report = merge_normalized_graphs(
            {
                "Graphify": normalize_graphify(graphify_data, self.repository),
                "CodeGraphContext": normalize_codegraphcontext(cgc_data, self.repository),
            },
            self.repository,
            {"Graphify": {"success": True}, "CodeGraphContext": {"success": True}},
            {},
        )

        self.assertEqual(graph["nodes"][0]["entry_point_status"], "conflict")
        self.assertEqual({fact["source"] for fact in report["entry_point_findings"]}, {"Graphify", "CodeGraphContext"})

    def test_incomplete_graphify_records_are_reported(self):
        normalized = normalize_graphify(
            {"nodes": [{"label": "missing id"}], "links": [{"source": "lost", "target": "lost", "relation": "calls"}]},
            self.repository,
        )

        self.assertEqual(len(normalized["invalid_records"]), 1)
        self.assertEqual(len(normalized["unmatched_records"]), 1)

    def test_atomic_shared_graph_persistence(self):
        graph, _ = merge_normalized_graphs({}, self.repository, {}, {})
        target = self.repository / "shared_graph.json"
        save_shared_graph(target, graph)

        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), graph)
        self.assertEqual(list(self.repository.glob("*.tmp")), [])

    def test_query_engine_uses_shared_graph_for_calls_entry_points_and_provenance(self):
        nodes = [
            {
                "id": "function:src/main.py:main@1", "type": "function", "name": "main",
                "file_path": "src/main.py", "sources": ["CodeGraphContext"],
                "entry_point_status": "reported_true",
                "source_facts": [{"property": "entry_point", "value": True, "source": "CodeGraphContext"}],
                "properties": {"CodeGraphContext": {"is_entry_point": True}},
            },
            {
                "id": "function:src/service.py:run@4", "type": "function", "name": "run",
                "file_path": "src/service.py", "sources": ["Graphify"],
                "entry_point_status": "unknown", "source_facts": [],
                "properties": {"Graphify": {"community": 2}},
            },
        ]
        edge = {
            "id": "edge:main-calls-run", "source": nodes[0]["id"], "target": nodes[1]["id"],
            "type": "CALLS", "sources": ["CodeGraphContext"],
            "properties": {"CodeGraphContext": {"confidence_label": "HIGH"}}, "source_facts": [],
        }
        graph_path = self.repository / "shared_graph.json"
        graph_path.write_text(json.dumps({
            "schema_version": "1.0",
            "metadata": {"repository_root": str(self.repository), "analysis": {}, "tool_status": {}},
            "nodes": nodes, "edges": [edge],
        }), encoding="utf-8")
        engine = QueryEngine(GraphLoader(str(graph_path)).load())

        self.assertEqual(engine.search_symbol("run")[0]["id"], nodes[1]["id"])
        self.assertEqual(engine.get_callers(nodes[1]["id"])[0]["source"], nodes[0]["id"])
        self.assertEqual(engine.get_callees(nodes[0]["id"])[0]["target"], nodes[1]["id"])
        self.assertEqual([item["name"] for item in engine.get_entry_points()], ["main"])
        self.assertEqual(engine.get_change_impact(nodes[1]["id"])["impacted"][0]["name"], "main")
        self.assertEqual(engine.get_provenance(edge["id"])["sources"], ["CodeGraphContext"])
        self.assertEqual(engine.get_project_summary()["contributing_sources"], ["CodeGraphContext", "Graphify"])


if __name__ == "__main__":
    unittest.main()
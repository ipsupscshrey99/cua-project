"""
test_query_engine.py
====================
Unit tests for the QueryEngine.

RUN WITH:
    python -m pytest tests/test_query_engine.py -v
    OR
    python -m unittest tests.test_query_engine -v
"""

import unittest
import sys
import pathlib
import os

# Add project root to path
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from src.graph_loader import GraphLoader
from src.query_engine import QueryEngine


class TestQueryEngine(unittest.TestCase):
    """Tests that verify the query engine works against the real graph.json."""

    @classmethod
    def setUpClass(cls):
        """Load the graph once for all tests."""
        project_root = pathlib.Path(__file__).parent.parent.parent
        graphify_out = project_root / "sample-python-repository" / "graphify-out"
        graphify_out = pathlib.Path(os.environ.get("GRAPHIFY_OUT_DIR", str(graphify_out)))

        if not (graphify_out / "graph.json").exists():
            raise unittest.SkipTest(
                f"graph.json not found at {graphify_out}. "
                f"Run Graphify first."
            )

        cls.loader = GraphLoader(str(graphify_out)).load()
        cls.engine = QueryEngine(cls.loader)

    # ── Search tests ──
    def test_search_symbol_finds_user(self):
        results = self.engine.search_symbol("User")
        self.assertTrue(len(results) > 0, "Should find at least one 'User' symbol")
        labels = [r["label"] for r in results]
        self.assertIn("User", labels)

    def test_search_symbol_finds_calculator(self):
        results = self.engine.search_symbol("Calculator")
        self.assertTrue(len(results) > 0)

    def test_search_symbol_case_insensitive(self):
        results = self.engine.search_symbol("user")
        self.assertTrue(len(results) > 0)

    def test_search_symbol_limit(self):
        results = self.engine.search_symbol("", limit=5)
        self.assertTrue(len(results) <= 5)

    # ── Node info tests ──
    def test_get_node_info_existing(self):
        info = self.engine.get_node_info("src_models_user_user")
        self.assertIsNotNone(info)
        self.assertEqual(info["label"], "User")
        self.assertIn("degree", info)
        self.assertIn("neighbors", info)

    def test_get_node_info_nonexistent(self):
        info = self.engine.get_node_info("does_not_exist_xyz")
        self.assertIsNone(info)

    # ── Dependencies tests ──
    def test_get_dependencies_both(self):
        deps = self.engine.get_dependencies("src_models_user_user", "both")
        self.assertIn("outgoing", deps)
        self.assertIn("incoming", deps)

    def test_get_dependencies_outgoing_only(self):
        deps = self.engine.get_dependencies("src_models_user_user", "outgoing")
        self.assertIn("outgoing", deps)
        self.assertNotIn("incoming", deps)

    # ── Community tests ──
    def test_get_community_nodes(self):
        nodes = self.engine.get_community_nodes(0)
        self.assertIsInstance(nodes, list)

    # ── God nodes tests ──
    def test_get_god_nodes(self):
        gods = self.engine.get_god_nodes()
        self.assertIsInstance(gods, list)
        if gods:
            self.assertIn("label", gods[0])
            self.assertIn("degree", gods[0])

    # ── File symbols tests ──
    def test_get_file_symbols(self):
        symbols = self.engine.get_file_symbols("src/models/user.py")
        self.assertTrue(len(symbols) > 0, "Should find symbols in user.py")

    # ── Source code tests ──
    def test_read_source_code(self):
        result = self.engine.read_source_code("src/models/user.py", 1, 10)
        self.assertIn("content", result)
        self.assertIn("class", result["content"].lower())

    def test_read_source_code_missing_file(self):
        result = self.engine.read_source_code("nonexistent.py", 1, 10)
        self.assertIn("error", result)

    # ── Call chain tests ──
    def test_get_call_chain(self):
        chain = self.engine.get_call_chain("src_models_user_user", max_depth=2)
        self.assertIn("id", chain)
        self.assertIn("children", chain)

    # ── Project summary tests ──
    def test_get_project_summary(self):
        summary = self.engine.get_project_summary()
        self.assertIn("total_nodes", summary)
        self.assertIn("total_edges", summary)
        self.assertTrue(summary["total_nodes"] > 0)
        self.assertTrue(summary["total_edges"] > 0)


if __name__ == "__main__":
    unittest.main()

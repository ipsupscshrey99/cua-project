import json
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class TestSharedGraphMCP(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_client_queries_only_the_shared_graph(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "sample-repository"
            root.mkdir()
            graph_path = Path(temporary) / "shared_graph.json"
            main_id = "function:src/main.py:run_demo@1"
            graph_path.write_text(json.dumps({
                "schema_version": "1.0",
                "metadata": {
                    "repository_root": str(root),
                    "repository_name": root.name,
                    "analysis": {},
                    "tool_status": {},
                },
                "nodes": [{
                    "id": main_id,
                    "type": "function",
                    "name": "run_demo",
                    "file_path": "src/main.py",
                    "line_number": 1,
                    "sources": ["CodeGraphContext", "Graphify"],
                    "properties": {"CodeGraphContext": {"name": "run_demo"}},
                    "source_facts": [{
                        "property": "entry_point",
                        "value": True,
                        "source": "Integration",
                        "evidence": "src/main.py:4 calls run_demo() under __main__ guard",
                        "confidence": "inferred",
                    }],
                    "entry_point_status": "inferred_true",
                }],
                "edges": [],
            }), encoding="utf-8")

            project_root = Path(__file__).resolve().parents[1]
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-m", "src.shared_graph_mcp", "--graph", str(graph_path)],
                cwd=str(project_root),
            )
            async with stdio_client(parameters) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools = {tool.name for tool in (await session.list_tools()).tools}
                    self.assertTrue({
                        "search_symbol", "get_project_summary", "get_entry_points", "get_provenance"
                    }.issubset(tools))

                    search = await session.call_tool("search_symbol", {"query": "run_demo"})
                    summary = await session.call_tool("get_project_summary", {})
                    entries = await session.call_tool("get_entry_points", {})
                    provenance = await session.call_tool("get_provenance", {"record_id": main_id})
                    traversal = await session.call_tool(
                        "read_source_code", {"file_path": "../../outside.txt"}
                    )

            self.assertFalse(search.isError)
            self.assertFalse(summary.isError)
            self.assertFalse(entries.isError)
            self.assertFalse(provenance.isError)
            self.assertFalse(traversal.isError)
            self.assertIn("run_demo", json.dumps(search.structuredContent or search.content[0].text))
            self.assertIn("inferred_true", json.dumps(entries.structuredContent or entries.content[0].text))
            self.assertIn("CodeGraphContext", json.dumps(provenance.structuredContent or provenance.content[0].text))
            self.assertIn("inside the analyzed repository", json.dumps(
                traversal.structuredContent or traversal.content[0].text
            ))
            self.assertIn('"total_nodes": 1', json.dumps(
                summary.structuredContent or summary.content[0].text
            ))


if __name__ == "__main__":
    unittest.main()
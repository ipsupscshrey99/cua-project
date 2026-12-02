import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.lsp_analyzer import (
    LspClient,
    LspError,
    SERVER_REGISTRY,
    ServerConfig,
    _symbol_query_position,
    detect_languages,
    run_lsp_analysis,
)
from src.shared_graph import (
    merge_normalized_graphs,
    normalize_codegraphcontext,
    normalize_graphify,
    normalize_lsp,
)


FAKE_SERVER = r'''
import json
import sys

def receive():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        name, value = line.decode("ascii").split(":", 1)
        headers[name.lower()] = value.strip()
    return json.loads(sys.stdin.buffer.read(int(headers["content-length"])))

def send(message):
    body = json.dumps(message, separators=(",", ":")).encode()
    sys.stdout.buffer.write(b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    sys.stdout.buffer.flush()

while True:
    message = receive()
    if message is None:
        break
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"capabilities": {
            "documentSymbolProvider": True, "definitionProvider": True, "referencesProvider": True
        }}})
    elif method == "textDocument/didOpen":
        uri = message["params"]["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {
            "uri": uri, "diagnostics": [{"message": "example", "severity": 2,
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}}]
        }})
    elif method == "textDocument/documentSymbol":
        send({"jsonrpc": "2.0", "id": request_id, "result": [{
            "name": "greet", "kind": 12,
            "range": {"start": {"line": 0, "character": 0}, "end": {"line": 2, "character": 0}},
            "selectionRange": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 9}}
        }]})
    elif method == "textDocument/definition":
        uri = message["params"]["textDocument"]["uri"]
        location = {"uri": uri, "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 9}}}
        send({"jsonrpc": "2.0", "id": request_id, "result": location})
    elif method == "textDocument/references":
        send({"jsonrpc": "2.0", "id": request_id, "result": []})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": request_id, "result": None})
    elif method == "exit":
        break
'''


class TestLanguageDetection(unittest.TestCase):
    def test_detects_languages_by_extensions_and_project_markers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "node_modules" / "nested").mkdir(parents=True)
            (root / "src" / "app.py").write_text("pass\n", encoding="utf-8")
            (root / "src" / "index.ts").write_text("export {};\n", encoding="utf-8")
            (root / "node_modules" / "nested" / "ignored.js").write_text("", encoding="utf-8")
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            (root / "package.json").write_text("{}\n", encoding="utf-8")

            detected = detect_languages(root)

        self.assertEqual(set(detected), {"python", "typescript"})
        self.assertEqual(detected["python"]["file_count"], 1)
        self.assertEqual(detected["python"]["project_markers"], ["pyproject.toml"])
        self.assertEqual(detected["typescript"]["project_markers"], ["package.json"])

    def test_lsp_scanner_detects_legacy_languages_and_reports_missing_providers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for filename in ("app.pli", "macro.hlasm", "script.rexx", "program.rpgle"):
                (root / filename).write_text("", encoding="utf-8")

            detected = detect_languages(root)
            with patch("src.lsp_analyzer._ibm_zopeneditor_config", return_value=None):
                result = run_lsp_analysis(root)

        self.assertEqual(set(detected), {"pl1", "hlasm", "rexx", "rpg"})
        self.assertEqual(
            {item["language"] for item in result["unsupported_languages"]},
            {"pl1", "hlasm", "rexx", "rpg"},
        )


class TestCobolQueryPositions(unittest.TestCase):
    def test_positions_references_on_identifiers_in_fixed_and_free_format(self):
        fixed_position, fixed_source = _symbol_query_position(
            "cobol",
            {"name": "05 CUST-ID", "start": {"line": 0, "character": 0}},
            "       05 CUST-ID PIC X(10).\n",
        )
        free_position, free_source = _symbol_query_position(
            "cobol",
            {"name": "PROGRAM: MAIN", "start": {"line": 0, "character": 0}},
            "PROGRAM-ID. MAIN.\n",
        )

        self.assertEqual(fixed_position, {"line": 0, "character": 10})
        self.assertEqual(fixed_source, "cobol_identifier")
        self.assertEqual(free_position, {"line": 0, "character": 12})
        self.assertEqual(free_source, "cobol_identifier")


class TestLspClient(unittest.TestCase):
    def test_reads_content_length_frames_and_rejects_bad_headers(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 7}).encode()
        stream = io.BytesIO(b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload)
        from src.lsp_analyzer import _read_frame
        self.assertEqual(_read_frame(stream), {"jsonrpc": "2.0", "id": 7})
        with self.assertRaisesRegex(LspError, "Content-Length"):
            _read_frame(io.BytesIO(b"X-Header: bad\r\n\r\n{}"))

    def test_initializes_and_collects_symbols_definitions_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "app.py"
            source.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
            client = LspClient((sys.executable, "-u", "-c", FAKE_SERVER), root, timeout=3)
            try:
                capabilities = client.start()
                uri = client.notify_document(source, "python", source.read_text(encoding="utf-8"))
                symbols = client.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})["result"]
                definition = client.request("textDocument/definition", {
                    "textDocument": {"uri": uri}, "position": {"line": 0, "character": 4},
                })["result"]
                client.collect_pending_diagnostics(0.5)

                self.assertTrue(capabilities["documentSymbolProvider"])
                self.assertEqual(symbols[0]["name"], "greet")
                self.assertEqual(definition["uri"], uri)
                self.assertEqual(client.diagnostics[uri][0]["message"], "example")
            finally:
                client.close()


class TestLspNormalization(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        (self.root / "src").mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_merges_duplicate_call_with_provenance_and_keeps_references_distinct(self):
        lsp_source = "LSP:python:pyright"
        lsp = normalize_lsp({
            "nodes": [
                {"id": "lsp-main", "kind": "function", "name": "main", "file_path": "src/main.py",
                 "line_number": 1, "properties": {"name": "main", "kind": "function", "path": "src/main.py",
                 "line_number": 1, "qualified_name": "main"}},
                {"id": "lsp-helper", "kind": "function", "name": "helper", "file_path": "src/main.py",
                 "line_number": 8, "properties": {"name": "helper", "kind": "function", "path": "src/main.py",
                 "line_number": 8, "qualified_name": "helper"}},
            ],
            "edges": [
                {"id": "lsp-call", "source": "lsp-main", "target": "lsp-helper", "type": "CALLS",
                 "properties": {"provider": "pyright", "evidence": "callHierarchy/outgoingCalls"}},
                {"id": "lsp-reference", "source": "lsp-main", "target": "lsp-helper", "type": "REFERENCES",
                 "properties": {"provider": "pyright"}},
            ],
            "analysis": {"language": "python"},
        }, self.root, lsp_source)
        graphify = normalize_graphify({
            "nodes": [
                {"id": "main", "label": "main", "_callable": True, "source_file": "src/main.py",
                 "source_location": "L1", "qualified_name": "main"},
                {"id": "helper", "label": "helper", "_callable": True, "source_file": "src/main.py",
                 "source_location": "L8", "qualified_name": "helper"},
            ],
            "links": [{"id": "graphify-call", "source": "main", "target": "helper", "relation": "CALLS"}],
        }, self.root)
        cgc = normalize_codegraphcontext({
            "nodes": [
                {"id": "cgc-main", "labels": ["Function"], "properties": {
                    "name": "main", "path": "src/main.py", "line_number": 1, "qualified_name": "main"}},
                {"id": "cgc-helper", "labels": ["Function"], "properties": {
                    "name": "helper", "path": "src/main.py", "line_number": 8, "qualified_name": "helper"}},
            ],
            "edges": [{"source": "cgc-main", "target": "cgc-helper", "relation": "CALLS"}],
        }, self.root)

        graph, report = merge_normalized_graphs(
            {"CodeGraphContext": cgc, "Graphify": graphify, lsp_source: lsp}, self.root,
            {"CodeGraphContext": {"success": True}, "Graphify": {"success": True}, lsp_source: {"success": True}}, {},
        )

        main_node = next(node for node in graph["nodes"] if node["name"] == "main")
        self.assertEqual(main_node["sources"], ["CodeGraphContext", "Graphify", lsp_source])
        self.assertEqual(report["merged_duplicates"]["edges"], 2)
        calls = [edge for edge in graph["edges"] if edge["type"] == "CALLS"]
        references = [edge for edge in graph["edges"] if edge["type"] == "REFERENCES"]
        self.assertEqual(calls[0]["sources"], ["CodeGraphContext", "Graphify", lsp_source])
        self.assertEqual(references[0]["sources"], [lsp_source])

    def test_rejects_edges_with_unresolved_endpoints(self):
        normalized = normalize_lsp({
            "nodes": [{"id": "known", "kind": "function", "name": "known",
                       "file_path": "src/main.py", "line_number": 1}],
            "edges": [{"source": "known", "target": "missing", "type": "CALLS"}],
        }, self.root, "LSP:python:pyright")

        self.assertEqual(normalized["edges"], [])
        self.assertEqual(normalized["unmatched_records"], ["LSP:python:pyright edge 0 references a missing node"])

    def test_missing_server_is_reported_without_raising(self):
        (self.root / "src" / "app.py").write_text("pass\n", encoding="utf-8")

        result = run_lsp_analysis(self.root, {"python": "missing-language-server-for-test"}, timeout=0.2)

        status = result["tool_status"]["LSP:python:pyright"]
        self.assertFalse(status["success"])
        self.assertIn("unavailable", status["error"])

    def test_unsupported_capability_marks_analysis_partial(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
            config = ServerConfig("mock-lsp", (sys.executable, "-u", "-c", FAKE_SERVER))
            with patch.dict(SERVER_REGISTRY, {"python": config}):
                result = run_lsp_analysis(root, timeout=3)

        status = result["tool_status"]["LSP:python:mock-lsp"]
        self.assertTrue(status["success"])
        self.assertTrue(status["partial"])
        self.assertIn("call_hierarchy", status["unsupported_capabilities"])
        self.assertFalse(status["capabilities"]["call_hierarchy"])
        self.assertFalse(any(edge["type"] == "CALLS" for edge in result["analyses"]["LSP:python:mock-lsp"]["edges"]))

    def test_server_override_can_register_provider_for_detected_language(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "program.rpgle").write_text("DCL-S value INT(10);\n", encoding="utf-8")
            data = {"nodes": [], "edges": [], "analysis": {"language": "rpg"}}
            status = {"success": True, "capabilities": {}}
            with patch("src.lsp_analyzer._analyze_language", return_value=(data, status)) as analyze:
                result = run_lsp_analysis(root, {"rpg": "custom-rpg-lsp"})

        self.assertEqual(result["unsupported_languages"], [])
        self.assertTrue(result["tool_status"]["LSP:rpg:custom-rpg"]["success"])
        self.assertEqual(analyze.call_args.args[2].command, ("custom-rpg-lsp",))


RUN_REAL_LSP = os.environ.get("RUN_LSP_INTEGRATION_TESTS") == "1"
HAS_PYRIGHT = importlib.util.find_spec("pyright") is not None or shutil.which("pyright-langserver") is not None


@unittest.skipUnless(HAS_PYRIGHT and RUN_REAL_LSP, "Set RUN_LSP_INTEGRATION_TESTS=1 with Pyright installed")
class TestRealPyrightIntegration(unittest.TestCase):
    def test_real_pyright_analyzes_python_repository(self):
        repository = Path(__file__).resolve().parents[2] / "sample-python-repository"

        result = run_lsp_analysis(repository, timeout=60)

        status = result["tool_status"]["LSP:python:pyright"]
        self.assertTrue(status["success"], status)
        self.assertGreater(status["file_count"], 0)
        self.assertGreater(status["node_count"], 0)
        self.assertTrue(status["capabilities"]["document_symbols"])
        self.assertTrue(status["capabilities"]["references"])
        self.assertGreater(
            sum(edge["type"] == "CALLS" for edge in result["analyses"]["LSP:python:pyright"]["edges"]),
            0,
        )


if __name__ == "__main__":
    unittest.main()
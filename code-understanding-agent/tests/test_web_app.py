import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from src import web_app
from src.llm_provider import LLMConfig


class TestWebApp(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.repository = self.root / "repository"
        module = self.repository / "module-a"
        module.mkdir(parents=True)
        (module / "main.py").write_text("print('hello')\n", encoding="utf-8")
        self.session_root = self.root / "sessions"
        self.artifact_root = self.root / "artifacts"
        self.sessions_patcher = patch.object(web_app, "SESSION_ROOT", self.session_root)
        self.artifacts_patcher = patch.object(web_app, "ARTIFACT_ROOT", self.artifact_root)
        self.sessions_patcher.start()
        self.artifacts_patcher.start()
        web_app.SESSIONS.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.CodeUnderstandingHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        web_app.SESSIONS.clear()
        self.artifacts_patcher.stop()
        self.sessions_patcher.stop()
        self.temp_dir.cleanup()

    def request(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_analysis_requires_confirmation_and_serves_scoped_artifact(self):
        def fake_analysis(repository_root, scope, output_dir, progress=None, **_kwargs):
            output_dir.mkdir(parents=True, exist_ok=True)
            graph_path = output_dir / "shared_graph.json"
            graph_path.write_text('{"nodes":[],"edges":[]}', encoding="utf-8")
            (output_dir / "shared_graph.html").write_text(
                "<!doctype html><title>Scoped graph</title>", encoding="utf-8"
            )
            return {
                "status": "success",
                "output_dir": str(output_dir),
                "merge_report": {"warnings": []},
                "manifest": {"analysis_status": "success"},
                "artifacts": {"shared_graph.json": str(graph_path)},
            }

        with patch("src.web_app.run_scoped_analysis", side_effect=fake_analysis) as analyze:
            with urllib.request.urlopen(self.base_url + "/", timeout=3) as response:
                page = response.read().decode("utf-8")
            self.assertIn("Code Understanding Assistant", page)
            self.assertIn('id="graphVisualization"', page)
            self.assertIn('sandbox="allow-scripts"', page)

            status, session = self.request("POST", "/api/sessions", {})
            self.assertEqual(status, 201)
            session_id = session["id"]
            status, _ = self.request(
                "POST", f"/api/sessions/{session_id}/discover",
                {"repository": str(self.repository)},
            )
            self.assertEqual(status, 200)
            status, selected = self.request(
                "POST", f"/api/sessions/{session_id}/select",
                {"selection": "module-a"},
            )
            self.assertEqual(status, 200)
            self.assertTrue(selected["scope_confirmation"]["analysis_will_start_after_confirmation"])

            status, cleared = self.request(
                "POST", f"/api/sessions/{session_id}/clear-selection", {}
            )
            self.assertEqual(status, 200)
            self.assertIsNone(cleared["selected_path"])
            status, selected = self.request(
                "POST", f"/api/sessions/{session_id}/select",
                {"selection": "module-a"},
            )
            self.assertEqual(status, 200)

            status, error = self.request(
                "POST", f"/api/sessions/{session_id}/analyze", {"confirmed": False}
            )
            self.assertEqual(status, 400)
            self.assertIn("Confirm", error["error"])
            analyze.assert_not_called()

            status, _ = self.request(
                "POST", f"/api/sessions/{session_id}/analyze", {"confirmed": True}
            )
            self.assertEqual(status, 202)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                status, current = self.request("GET", f"/api/sessions/{session_id}")
                if current["status"] == "success":
                    break
                time.sleep(0.02)
            self.assertEqual(current["status"], "success")
            analyze.assert_called_once()
            self.assertEqual(
                analyze.call_args.kwargs["scope"], (self.repository / "module-a").resolve()
            )

            status, artifact_list = self.request(
                "GET", f"/api/sessions/{session_id}/artifacts"
            )
            self.assertEqual(status, 200)
            self.assertIn("shared_graph.json", artifact_list["artifacts"])
            self.assertIn("shared_graph.html", artifact_list["artifacts"])
            status, body = self.request(
                "GET", f"/api/sessions/{session_id}/artifacts/shared_graph.json"
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["nodes"], [])
            with urllib.request.urlopen(
                self.base_url + f"/api/sessions/{session_id}/artifacts/shared_graph.html",
                timeout=3,
            ) as response:
                self.assertEqual(response.headers.get_content_type(), "text/html")
                self.assertIn("Scoped graph", response.read().decode("utf-8"))

            with patch(
                "src.web_app.load_llm_config",
                return_value=LLMConfig("", "", "", None),
            ):
                status, error = self.request(
                    "POST", f"/api/sessions/{session_id}/ask", {"question": "What is this?"}
                )
            self.assertEqual(status, 400)
            self.assertIn("LLM is not configured", error["error"])


if __name__ == "__main__":
    unittest.main()

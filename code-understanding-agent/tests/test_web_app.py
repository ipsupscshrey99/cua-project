import json
import os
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
from src.analysis_runtime import AnalysisCancelled
from src.llm_provider import LLMConfig


class TestWebApp(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.repository = self.root / "repository"
        module = self.repository / "module-a"
        module.mkdir(parents=True)
        (module / "main.py").write_text("print('hello')\n", encoding="utf-8")
        another_module = self.repository / "module-b"
        another_module.mkdir()
        (another_module / "main.py").write_text("print('another')\n", encoding="utf-8")
        self.session_root = self.root / "sessions"
        self.artifact_root = self.root / "artifacts"
        self.sessions_patcher = patch.object(web_app, "SESSION_ROOT", self.session_root)
        self.artifacts_patcher = patch.object(web_app, "ARTIFACT_ROOT", self.artifact_root)
        self.sessions_patcher.start()
        self.artifacts_patcher.start()
        with web_app.LOCK:
            web_app.SESSIONS.clear()
            web_app.SESSION_LOCKS.clear()
            web_app.ANALYSIS_CANCELLATIONS.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.CodeUnderstandingHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        with web_app.LOCK:
            web_app.SESSIONS.clear()
            web_app.SESSION_LOCKS.clear()
            web_app.ANALYSIS_CANCELLATIONS.clear()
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

    def test_session_create_update_and_restart_recovery(self):
        session = web_app._new_session()
        session_id = session["id"]
        session_path = web_app._session_file(session_id)
        self.assertTrue(session_path.is_file())

        web_app._persist_update(session, status="partial", history=[
            {"role": "user", "content": "Persist this update."},
        ])
        saved = json.loads(session_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(saved["history"][0]["content"], "Persist this update.")
        self.assertFalse(list(self.session_root.glob(f".{session_id}.*.tmp")))

        web_app.SESSIONS.clear()
        web_app._load_sessions()
        self.assertEqual(web_app.SESSIONS[session_id]["status"], "partial")
        self.assertEqual(
            web_app.SESSIONS[session_id]["history"][0]["content"],
            "Persist this update.",
        )

    def test_simultaneous_requests_to_one_session_leave_valid_json(self):
        status, session = self.request("POST", "/api/sessions", {})
        self.assertEqual(status, 201)
        session_id = session["id"]
        worker_count = 8
        start = threading.Barrier(worker_count)
        results = []
        errors = []
        result_lock = threading.Lock()

        def clear_selection():
            try:
                start.wait(timeout=3)
                response = self.request(
                    "POST", f"/api/sessions/{session_id}/clear-selection", {}
                )
                with result_lock:
                    results.append(response)
            except Exception as error:
                with result_lock:
                    errors.append(error)

        workers = [threading.Thread(target=clear_selection) for _ in range(worker_count)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)

        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual([status for status, _ in results], [200] * worker_count)
        persisted = json.loads(
            web_app._session_file(session_id).read_text(encoding="utf-8")
        )
        self.assertEqual(persisted["status"], "discovered")
        self.assertFalse(list(self.session_root.glob(f".{session_id}.*.tmp")))

    def test_different_sessions_can_be_replaced_concurrently(self):
        sessions = [web_app._new_session(), web_app._new_session()]
        original_replace = os.replace
        both_replacing = threading.Barrier(2)
        errors = []

        def synchronized_replace(source, destination):
            both_replacing.wait(timeout=3)
            return original_replace(source, destination)

        def update(session, value):
            try:
                web_app._persist_update(session, status=value)
            except Exception as error:
                errors.append(error)

        with patch("src.web_app.os.replace", side_effect=synchronized_replace):
            workers = [
                threading.Thread(target=update, args=(sessions[0], "success")),
                threading.Thread(target=update, args=(sessions[1], "partial")),
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=5)

        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        for session in sessions:
            persisted = json.loads(
                web_app._session_file(session["id"]).read_text(encoding="utf-8")
            )
            self.assertEqual(persisted["status"], session["status"])

    def test_failed_replace_preserves_session_and_retries_recover(self):
        session = web_app._new_session()
        session_id = session["id"]
        session_path = web_app._session_file(session_id)
        original_contents = session_path.read_bytes()

        with patch(
            "src.web_app.os.replace", side_effect=PermissionError(5, "file is locked")
        ) as replace, patch("src.web_app.time.sleep"), self.assertLogs(
            "src.web_app", level="ERROR"
        ) as logged:
            with self.assertRaises(PermissionError):
                web_app._persist_update(session, status="failed")

        self.assertEqual(replace.call_count, web_app.SESSION_REPLACE_ATTEMPTS)
        self.assertEqual(session["status"], "new")
        self.assertEqual(session_path.read_bytes(), original_contents)
        self.assertFalse(list(self.session_root.glob(f".{session_id}.*.tmp")))
        self.assertIn(session_id, logged.output[-1])
        self.assertIn("replace_session_file", logged.output[-1])

        original_replace = os.replace
        attempts = 0

        def transient_then_succeed(source, destination):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise PermissionError(32, "sharing violation")
            return original_replace(source, destination)

        with patch("src.web_app.os.replace", side_effect=transient_then_succeed), patch(
            "src.web_app.time.sleep"
        ):
            web_app._persist_update(session, status="partial")

        self.assertEqual(attempts, 3)
        self.assertEqual(
            json.loads(session_path.read_text(encoding="utf-8"))["status"],
            "partial",
        )
        self.assertFalse(list(self.session_root.glob(f".{session_id}.*.tmp")))

    def test_analysis_requires_confirmation_and_serves_scoped_artifact(self):
        def fake_analysis(repository_root, scope, output_dir, progress=None, **_kwargs):
            output_dir.mkdir(parents=True, exist_ok=True)
            if progress:
                for stage in (
                    "scope_validation",
                    "language_detection",
                    "capability_routing",
                    "analyzer_execution",
                    "cross_boundary_references",
                    "artifact_generation",
                    "final_validation",
                ):
                    progress(stage, "completed", {})
                progress("analyzer_fallback", "not_applicable", {})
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
            self.assertIn('id="assistantNav"', page)
            self.assertIn('id="graphVisualization"', page)
            self.assertIn('id="scopeNavigation"', page)
            self.assertIn('id="cancelAnalysis"', page)
            self.assertIn('id="suggestions"', page)
            self.assertIn('id="evidencePanel"', page)
            self.assertIn("Choose another file or folder", page)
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
            self.assertEqual(analyze.call_count, 1)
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

            status, cleared = self.request(
                "POST", f"/api/sessions/{session_id}/clear-selection", {}
            )
            self.assertEqual(status, 200)
            self.assertIsNone(cleared["selected_path"])
            self.assertEqual(cleared["status"], "discovered")
            status, selected = self.request(
                "POST", f"/api/sessions/{session_id}/select",
                {"selection": "module-b"},
            )
            self.assertEqual(status, 200)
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
            self.assertEqual(analyze.call_count, 2)
            self.assertEqual(
                [call.kwargs["scope"] for call in analyze.call_args_list],
                [
                    (self.repository / "module-a").resolve(),
                    (self.repository / "module-b").resolve(),
                ],
            )

            evidence = {
                "has_evidence": True,
                "matching_symbols": [{
                    "name": "another",
                    "type": "function",
                    "file_path": "module-b/main.py",
                    "line_number": 1,
                }],
                "graph_relationships": [],
                "external_references": [],
                "source_excerpts": [],
                "documentation": [],
                "retrieved_artifacts": ["graph.json"],
                "limitations": [],
            }
            configured_llm = LLMConfig(
                "openai", "test-model", "https://example.test/v1", "test-secret"
            )
            with patch("src.web_app.load_llm_config", return_value=configured_llm), patch(
                "src.web_app.retrieve_evidence", return_value=evidence
            ) as retrieve, patch(
                "src.web_app.complete_chat",
                side_effect=["The function is named another.", "It prints another."],
            ) as complete:
                status, first = self.request(
                    "POST", f"/api/sessions/{session_id}/ask",
                    {"question": "Explain the function."},
                )
                self.assertEqual(status, 200)
                self.assertEqual(first["evidence"], evidence)
                status, second = self.request(
                    "POST", f"/api/sessions/{session_id}/ask",
                    {"question": "What does it print?"},
                )
                self.assertEqual(status, 200)
                self.assertEqual(second["answer"], "It prints another.")
                self.assertEqual(len(retrieve.call_args_list[1].args[4]), 2)
                self.assertEqual(
                    complete.call_args_list[1].args[3][-1]["content"],
                    "The function is named another.",
                )

            status, messages = self.request(
                "GET", f"/api/sessions/{session_id}/messages"
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(messages["messages"]), 4)
            self.assertEqual(messages["messages"][1]["evidence"], evidence)

            with patch(
                "src.web_app.load_llm_config",
                return_value=LLMConfig("", "", "", None),
            ):
                status, error = self.request(
                    "POST", f"/api/sessions/{session_id}/ask", {"question": "What is this?"}
                )
            self.assertEqual(status, 400)
            self.assertIn("LLM is not configured", error["error"])
            status, deleted = self.request("DELETE", f"/api/sessions/{session_id}")
            self.assertEqual(status, 200)
            self.assertTrue(deleted["deleted"])
            status, error = self.request("GET", f"/api/sessions/{session_id}")
            self.assertEqual(status, 404)


    def test_analysis_worker_marks_interrupted_stages_failed(self):
        session = web_app._new_session()
        with patch(
            "src.web_app.run_scoped_analysis",
            side_effect=RuntimeError("simulated analysis interruption"),
        ):
            web_app._analysis_worker(
                session["id"],
                self.repository,
                self.repository / "module-a",
                self.artifact_root / session["id"],
            )

        updated = web_app._get_session(session["id"])
        self.assertEqual(updated["status"], "failed")
        self.assertEqual(updated["error"], "simulated analysis interruption")
        self.assertTrue(all(
            stage["status"] == "failed"
            for stage in updated["stages"].values()
        ))

    def test_running_analysis_can_be_cancelled_through_api(self):
        started = threading.Event()

        def wait_until_cancelled(**kwargs):
            started.set()
            cancel_event = kwargs["cancel_event"]
            if not cancel_event.wait(timeout=3):
                raise AssertionError("The API did not signal analysis cancellation.")
            raise AnalysisCancelled("Analysis was cancelled by the user.")

        with patch("src.web_app.run_scoped_analysis", side_effect=wait_until_cancelled):
            _, session = self.request("POST", "/api/sessions", {})
            session_id = session["id"]
            self.request(
                "POST",
                f"/api/sessions/{session_id}/discover",
                {"repository": str(self.repository)},
            )
            self.request(
                "POST",
                f"/api/sessions/{session_id}/select",
                {"selection": "module-a"},
            )
            status, _ = self.request(
                "POST",
                f"/api/sessions/{session_id}/analyze",
                {"confirmed": True},
            )
            self.assertEqual(status, 202)
            self.assertTrue(started.wait(timeout=3))

            status, cancelling = self.request(
                "POST", f"/api/sessions/{session_id}/cancel", {}
            )
            self.assertEqual(status, 202)
            self.assertEqual(cancelling["status"], "cancelling")

            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                _, current = self.request("GET", f"/api/sessions/{session_id}")
                if current["status"] == "cancelled":
                    break
                time.sleep(0.02)

        self.assertEqual(current["status"], "cancelled")
        self.assertTrue(all(
            stage["status"] == "cancelled"
            for stage in current["stages"].values()
        ))
        self.assertNotIn(session_id, web_app.ANALYSIS_CANCELLATIONS)


if __name__ == "__main__":
    unittest.main()

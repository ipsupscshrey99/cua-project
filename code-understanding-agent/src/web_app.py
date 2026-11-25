"""Local browser app and session API for selective code understanding."""

import json
import mimetypes
import os
import re
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .code_retrieval import format_evidence_context, retrieve_evidence
from .llm_provider import complete_chat, llm_setup_instructions, load_llm_config
from .language_detector import LANGUAGE_EXTENSIONS, detect_repository_languages
from .repository_discovery import ScopeResolutionError, discover_repository, resolve_scope
from .selective_analysis import run_scoped_analysis


APP_ROOT = Path(__file__).resolve().parents[1]
SESSION_ROOT = APP_ROOT / "data" / "sessions"
ARTIFACT_ROOT = APP_ROOT / "artifacts"
STAGES = (
    "scope_validation",
    "language_detection",
    "capability_routing",
    "analyzer_execution",
    "analyzer_fallback",
    "cross_boundary_references",
    "artifact_generation",
)
ARTIFACT_NAMES = {
    "analysis_manifest.json", "graph.json", "dependency_graph.json",
    "call_graph.json", "symbols.json", "external_dependencies.json",
    "internal_dependencies.json", "language_analysis.json", "evidence.json",
    "CGC_REPORT.md", "shared_graph.json", "merge_report.json",
    "shared_graph.html", "index.html",
}
SESSIONS: Dict[str, Dict[str, Any]] = {}
LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _session_file(session_id: str) -> Path:
    try:
        normalized = str(uuid.UUID(session_id))
    except ValueError as error:
        raise ValueError("Invalid session identifier.") from error
    return SESSION_ROOT / f"{normalized}.json"


def _save_session(session: Dict[str, Any]) -> None:
    SESSION_ROOT.mkdir(parents=True, exist_ok=True)
    target = _session_file(session["id"])
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def _load_sessions() -> None:
    SESSION_ROOT.mkdir(parents=True, exist_ok=True)
    for path in SESSION_ROOT.glob("*.json"):
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(session, dict) and str(uuid.UUID(session.get("id", ""))) == path.stem:
                SESSIONS[path.stem] = session
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            continue


def _new_session() -> Dict[str, Any]:
    session = {
        "id": str(uuid.uuid4()),
        "created_at": _now(),
        "updated_at": _now(),
        "repository": None,
        "discovery": None,
        "selected_path": None,
        "selected_languages": None,
        "status": "new",
        "stages": {stage: {"status": "pending"} for stage in STAGES},
        "output_dir": None,
        "artifacts": {},
        "error": None,
        "warnings": [],
        "history": [],
        "analysis_started_at": None,
        "analysis_duration_seconds": None,
    }
    with LOCK:
        SESSIONS[session["id"]] = session
        _save_session(session)
    return session


def _get_session(session_id: str) -> Dict[str, Any]:
    normalized = str(uuid.UUID(session_id))
    with LOCK:
        session = SESSIONS.get(normalized)
    if session is None:
        raise KeyError("Analysis session was not found.")
    return session


def _public_session(session: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: value for key, value in session.items()
        if key not in {"output_dir", "analysis_manifest"}
    }


def _safe_artifact_dir(repository: Path, session_id: str, selected_path: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", repository.name).strip(".-") or "repository"
    scope_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", selected_path).strip(".-") or "root"
    base = (ARTIFACT_ROOT / name / "sessions" / str(uuid.UUID(session_id)) / scope_slug).resolve()
    base.relative_to(ARTIFACT_ROOT.resolve())
    return base


def _persist_update(session: Dict[str, Any], **updates: Any) -> None:
    with LOCK:
        session.update(updates)
        session["updated_at"] = _now()
        _save_session(session)


def _set_stage(session: Dict[str, Any], name: str, state: str, **details: Any) -> None:
    with LOCK:
        session.setdefault("stages", {})[name] = {
            "status": state,
            "updated_at": _now(),
            **details,
        }
        session["updated_at"] = _now()
        _save_session(session)


def _discover(repository_input: str) -> Path:
    value = repository_input.strip()
    if not value:
        raise ValueError("Enter a local repository path or GitHub URL.")
    if value.startswith(("https://", "http://")):
        from main import clone_github_repository, parse_github_url

        source = parse_github_url(value)
        repositories = APP_ROOT / "repositories"
        owner = source.clone_url.split("/")[-2]
        repository_root = repositories / owner
        repository_root.mkdir(parents=True, exist_ok=True)
        destination = repository_root / source.name
        if destination.exists():
            if not (destination / ".git").exists():
                raise ValueError(f"Destination already exists and is not a Git checkout: {destination}")
            return destination.resolve(strict=True)
        return clone_github_repository(source, repository_root).resolve(strict=True)
    root = Path(value).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Repository path is not a directory: {root}")
    return root


def _analysis_worker(session_id: str, repository: Path, scope: Path,
                     output_dir: Path) -> None:
    session = _get_session(session_id)
    started = time.monotonic()
    _persist_update(
        session,
        status="running",
        error=None,
        analysis_started_at=_now(),
        stages={stage: {"status": "pending"} for stage in STAGES},
    )

    def report(stage: str, state: str, details: Dict[str, Any]) -> None:
        _set_stage(session, stage, state, **details)

    try:
        result = run_scoped_analysis(
            repository_root=repository,
            scope=scope,
            output_dir=output_dir,
            progress=report,
        )
        status = result["status"]
        warnings = result["merge_report"].get("warnings", [])
        artifacts = {
            name: str(output_dir / name)
            for name in ARTIFACT_NAMES
            if (output_dir / name).is_file()
        }
        _persist_update(
            session,
            status=status,
            output_dir=str(output_dir),
            artifacts=artifacts,
            warnings=warnings,
            error=None if status != "failed" else "No analysis tool completed successfully.",
            analysis_duration_seconds=round(time.monotonic() - started, 3),
            analysis_manifest=result["manifest"],
        )
    except Exception as error:
        _persist_update(
            session,
            status="failed",
            error=str(error),
            analysis_duration_seconds=round(time.monotonic() - started, 3),
        )


class CodeUnderstandingHandler(BaseHTTPRequestHandler):
    server_version = "CodeUnderstandingAssistant/1.0"

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid request body size.") from error
        if length < 0 or length > 1_000_000:
            raise ValueError("Request body must be smaller than 1 MB.")
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Request body must be valid JSON.") from error
        if not isinstance(value, dict):
            raise ValueError("Request body must be a JSON object.")
        return value

    def _route_error(self, error: Exception) -> None:
        if isinstance(error, KeyError):
            self._send_json(404, {"error": str(error).strip("'")})
        elif isinstance(error, (ValueError, ScopeResolutionError)):
            self._send_json(400, {
                "error": str(error),
                "candidates": getattr(error, "candidates", []),
            })
        else:
            self._send_json(500, {"error": str(error) or "The request failed."})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path == "/":
                html_path = APP_ROOT / "web" / "index.html"
                body = html_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/config":
                config = load_llm_config(APP_ROOT)
                status = config.public_status()
                self._send_json(200, {
                    "llm": status,
                    "setup_instructions": llm_setup_instructions(),
                })
                return
            if path == "/api/sessions":
                with LOCK:
                    sessions = sorted(SESSIONS.values(), key=lambda item: item["updated_at"], reverse=True)
                self._send_json(200, {"sessions": [_public_session(item) for item in sessions]})
                return
            parts = [part for part in path.split("/") if part]
            if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                self._send_json(200, _public_session(_get_session(parts[2])))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "artifacts":
                session = _get_session(parts[2])
                self._send_json(200, {"artifacts": session.get("artifacts", {})})
                return
            if len(parts) == 5 and parts[:2] == ["api", "sessions"] and parts[3] == "artifacts":
                session = _get_session(parts[2])
                name = parts[4]
                if name not in ARTIFACT_NAMES or not session.get("output_dir"):
                    raise ValueError("Artifact is not available.")
                artifact_path = (Path(session["output_dir"]) / name).resolve()
                artifact_path.relative_to(Path(session["output_dir"]).resolve())
                if not artifact_path.is_file():
                    raise ValueError("Artifact has not been generated.")
                content_type = mimetypes.guess_type(name)[0] or "text/plain"
                body = artifact_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", f"{content_type}; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            self._send_json(404, {"error": "Not found."})
        except Exception as error:
            self._route_error(error)

    def do_POST(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            body = self._read_json()
            if path == "/api/sessions":
                session = _new_session()
                self._send_json(201, _public_session(session))
                return
            parts = [part for part in path.split("/") if part]
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "discover":
                session = _get_session(parts[2])
                if session.get("status") in {"queued", "running"}:
                    raise ValueError("Wait for the current analysis to finish before changing repositories.")
                repository = _discover(str(body.get("repository", "")))
                discovery = discover_repository(repository).to_dict()
                _persist_update(
                    session,
                    repository=str(repository),
                    discovery=discovery,
                    selected_path=None,
                    selected_languages=None,
                    status="discovered",
                    output_dir=None,
                    artifacts={},
                    error=None,
                    stages={stage: {"status": "pending"} for stage in STAGES},
                )
                self._send_json(200, _public_session(session))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "select":
                session = _get_session(parts[2])
                if session.get("status") in {"queued", "running"}:
                    raise ValueError("Wait for the current analysis to finish before changing scope.")
                repository = Path(session.get("repository") or "").resolve(strict=True)
                selection = str(body.get("selection", ""))
                scope = resolve_scope(repository, selection)
                if scope.is_file():
                    language = LANGUAGE_EXTENSIONS.get(scope.suffix.casefold())
                    language_report = {
                        "languages": {language: 1} if language else {},
                    }
                else:
                    language_report = discover_repository(scope).to_dict()
                relative = scope.relative_to(repository).as_posix()
                _persist_update(
                    session,
                    selected_path=relative,
                    selected_languages=language_report["languages"],
                    status="scope_selected",
                    output_dir=None,
                    artifacts={},
                    error=None,
                    stages={stage: {"status": "pending"} for stage in STAGES},
                )
                self._send_json(200, {
                    **_public_session(session),
                    "scope_confirmation": {
                        "selected_path": relative,
                        "type": "file" if scope.is_file() else "directory",
                        "languages": language_report["languages"],
                        "analysis_will_start_after_confirmation": True,
                    },
                })
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "clear-selection":
                session = _get_session(parts[2])
                if session.get("status") in {"queued", "running"}:
                    raise ValueError("Wait for the current analysis to finish before changing scope.")
                _persist_update(
                    session,
                    selected_path=None,
                    selected_languages=None,
                    status="discovered",
                    output_dir=None,
                    artifacts={},
                    error=None,
                    stages={stage: {"status": "pending"} for stage in STAGES},
                )
                self._send_json(200, _public_session(session))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "analyze":
                session = _get_session(parts[2])
                if body.get("confirmed") is not True:
                    raise ValueError("Confirm the selected scope before starting analysis.")
                if not session.get("repository") or not session.get("selected_path"):
                    raise ValueError("Discover a repository and select a scope before analysis.")
                repository = Path(session["repository"]).resolve(strict=True)
                scope = resolve_scope(repository, session["selected_path"])
                output_dir = _safe_artifact_dir(repository, session["id"], session["selected_path"])
                with LOCK:
                    if session.get("status") in {"queued", "running"}:
                        raise ValueError("Analysis is already running for this session.")
                    _persist_update(session, status="queued", error=None)
                worker = threading.Thread(
                    target=_analysis_worker,
                    args=(session["id"], repository, scope, output_dir),
                    name=f"analysis-{session['id'][:8]}",
                    daemon=True,
                )
                worker.start()
                self._send_json(202, _public_session(session))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "ask":
                session = _get_session(parts[2])
                if session.get("status") not in {"success", "partial"}:
                    raise ValueError("Complete a scoped analysis before asking repository questions.")
                question = str(body.get("question", "")).strip()
                if not question or len(question) > 4000:
                    raise ValueError("Enter a question up to 4,000 characters.")
                config = load_llm_config(APP_ROOT)
                if not config.public_status()["configured"]:
                    raise ValueError(
                        f"LLM is not configured. {llm_setup_instructions()}"
                    )
                repository = Path(session["repository"])
                scope = resolve_scope(repository, session["selected_path"])
                context = retrieve_evidence(
                    question, repository, scope, Path(session["output_dir"])
                )
                answer = complete_chat(
                    config,
                    (
                        "You are a code-understanding assistant. Use only the supplied repository "
                        "evidence. Cite exact file paths and line numbers when available. Clearly "
                        "separate verified facts from candidates or uncertainty. If evidence is "
                        "insufficient, say so. Never invent symbols, calls, dependencies, or execution."
                    ),
                    f"Question:\n{question}\n\nRetrieved repository evidence:\n{format_evidence_context(context)}",
                    session.get("history", []),
                )
                history = list(session.get("history", []))
                history.extend([
                    {"role": "user", "content": question, "created_at": _now()},
                    {"role": "assistant", "content": answer, "created_at": _now()},
                ])
                _persist_update(session, history=history)
                self._send_json(200, {"answer": answer, "evidence": context})
                return
            self._send_json(404, {"error": "Not found."})
        except Exception as error:
            self._route_error(error)


def start_server(host: str = "127.0.0.1", port: int = 8765,
                 open_browser: bool = True) -> None:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("The local UI server must bind to loopback only.")
    if port < 1 or port > 65535:
        raise ValueError("Port must be between 1 and 65535.")
    _load_sessions()
    server = ThreadingHTTPServer((host, port), CodeUnderstandingHandler)
    url = f"http://{host}:{port}"
    print(f"Code Understanding Assistant is available at {url}")
    config = load_llm_config(APP_ROOT)
    if not config.public_status()["configured"]:
        print(f"LLM not configured: {llm_setup_instructions()}")
    if open_browser:
        webbrowser.open(url, new=2)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Code Understanding Assistant.")
    finally:
        server.server_close()


def main() -> None:
    start_server()

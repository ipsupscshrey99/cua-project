"""Local browser app and session API for selective code understanding."""

import copy
import errno
import json
import logging
import mimetypes
import os
import re
import tempfile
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
from .analysis_runtime import AnalysisCancelled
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
    "final_validation",
)
MAX_HISTORY_MESSAGES = 20
CODE_ASSISTANT_SYSTEM_PROMPT = (
    "You are the Code Understanding Assistant, an expert software engineer. Answer repository "
    "questions only from the supplied retrieved evidence and conversation context. Prefer source "
    "code and structured graph facts. Cite exact repository-relative file paths and line numbers "
    "when available. Explain execution and dependency flows clearly, and distinguish verified facts "
    "from analyzer candidates or your own inference. Never invent files, symbols, calls, database "
    "facts, or execution results. If retrieval is empty or insufficient, say so plainly and ask a "
    "clarifying question when the request is ambiguous. Do not claim to execute code or reanalyze "
    "the repository unless the application actually did so."
)
ARTIFACT_NAMES = {
    "analysis_manifest.json", "graph.json", "dependency_graph.json",
    "call_graph.json", "symbols.json", "external_dependencies.json",
    "dependency_diagnostics.json",
    "internal_dependencies.json", "language_analysis.json", "evidence.json",
    "legacy_analysis.json", "source_facts.json", "external_references.json",
    "unresolved_references.json", "control_flow_graph.json", "data_lineage_graph.json",
    "CGC_REPORT.md", "shared_graph.json", "merge_report.json",
    "shared_graph.html", "index.html",
}
SESSIONS: Dict[str, Dict[str, Any]] = {}
LOCK = threading.RLock()
SESSION_LOCKS: Dict[str, Any] = {}
ANALYSIS_CANCELLATIONS: Dict[str, threading.Event] = {}
LOGGER = logging.getLogger(__name__)
SESSION_REPLACE_ATTEMPTS = 4
SESSION_REPLACE_RETRY_DELAY_SECONDS = 0.05
_MISSING = object()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _session_file(session_id: str) -> Path:
    try:
        normalized = str(uuid.UUID(session_id))
    except ValueError as error:
        raise ValueError("Invalid session identifier.") from error
    return SESSION_ROOT / f"{normalized}.json"


def _session_lock(session_id: str) -> Any:
    normalized = str(uuid.UUID(session_id))
    with LOCK:
        return SESSION_LOCKS.setdefault(normalized, threading.RLock())


def _replace_session_file(temporary: Path, target: Path, session_id: str) -> None:
    transient_errnos = {errno.EACCES, errno.EBUSY}
    if hasattr(errno, "ETXTBSY"):
        transient_errnos.add(errno.ETXTBSY)

    for attempt in range(1, SESSION_REPLACE_ATTEMPTS + 1):
        try:
            os.replace(temporary, target)
            return
        except OSError as error:
            transient = (
                isinstance(error, PermissionError)
                or getattr(error, "winerror", None) in {5, 32, 33}
                or error.errno in transient_errnos
            )
            if not transient or attempt == SESSION_REPLACE_ATTEMPTS:
                raise
            LOGGER.warning(
                "Transient session replace failure: session_id=%s operation=os.replace "
                "attempt=%s/%s error=%s",
                session_id,
                attempt,
                SESSION_REPLACE_ATTEMPTS,
                error,
                exc_info=True,
            )
            time.sleep(SESSION_REPLACE_RETRY_DELAY_SECONDS * attempt)


def _save_session(session: Dict[str, Any]) -> None:
    session_id = str(session["id"])
    target = _session_file(session_id)
    temporary_path: Optional[Path] = None
    operation = "create_session_directory"
    with _session_lock(session_id):
        try:
            SESSION_ROOT.mkdir(parents=True, exist_ok=True)
            operation = "create_temporary_file"
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=f".{target.stem}.",
                suffix=".tmp",
                dir=SESSION_ROOT,
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                operation = "serialize_session"
                json.dump(session, temporary_file, ensure_ascii=False, indent=2)
                operation = "flush_temporary_file"
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
                operation = "close_temporary_file"

            operation = "replace_session_file"
            _replace_session_file(temporary_path, target, session_id)
            temporary_path = None
        except (OSError, TypeError, ValueError, RecursionError):
            LOGGER.exception(
                "Session persistence failed: session_id=%s operation=%s",
                session_id,
                operation,
            )
            raise
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    LOGGER.exception(
                        "Session temporary-file cleanup failed: session_id=%s "
                        "operation=unlink_temporary_file path=%s",
                        session_id,
                        temporary_path,
                    )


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
        "suggested_questions": [],
        "analysis_started_at": None,
        "analysis_duration_seconds": None,
    }
    with _session_lock(session["id"]):
        _save_session(session)
        with LOCK:
            SESSIONS[session["id"]] = session
    return session


def _get_session(session_id: str) -> Dict[str, Any]:
    normalized = str(uuid.UUID(session_id))
    with LOCK:
        session = SESSIONS.get(normalized)
    if session is None:
        raise KeyError("Analysis session was not found.")
    return session


def _public_session(session: Dict[str, Any]) -> Dict[str, Any]:
    with _session_lock(session["id"]):
        snapshot = copy.deepcopy(session)
    return {
        key: value for key, value in snapshot.items()
        if key not in {"output_dir", "analysis_manifest"}
    }


def _safe_artifact_dir(repository: Path, session_id: str, selected_path: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", repository.name).strip(".-") or "repository"
    scope_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", selected_path).strip(".-") or "root"
    base = (ARTIFACT_ROOT / name / "sessions" / str(uuid.UUID(session_id)) / scope_slug).resolve()
    base.relative_to(ARTIFACT_ROOT.resolve())
    return base


def _suggested_questions(output_dir: Path, selected_path: str) -> List[str]:
    try:
        graph = json.loads((output_dir / "graph.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        graph = {}
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    symbols = [
        node for node in nodes
        if isinstance(node, dict)
        and node.get("name")
        and node.get("type") in {"function", "class", "method"}
    ]
    edges = graph.get("edges", []) if isinstance(graph, dict) else []
    if not isinstance(edges, list):
        edges = []
    questions = [f"Summarize the selected scope `{selected_path}`."]
    if symbols:
        questions.extend(
            f"Explain `{node['name']}` in `{node.get('file_path') or selected_path}`."
            for node in symbols[:4]
        )
    if any(
        isinstance(edge, dict) and str(edge.get("type", "")).casefold() in {"calls", "call"}
        for edge in edges
    ):
        questions.append(f"Explain the main call flow in `{selected_path}`.")
    return list(dict.fromkeys(questions))[:6]


def _persist_update(session: Dict[str, Any], **updates: Any) -> None:
    with _session_lock(session["id"]):
        previous_values = {
            key: session.get(key, _MISSING) for key in updates
        }
        previous_updated_at = session.get("updated_at", _MISSING)
        session.update(updates)
        session["updated_at"] = _now()
        try:
            _save_session(session)
        except (OSError, TypeError, ValueError, RecursionError):
            for key, value in previous_values.items():
                if value is _MISSING:
                    session.pop(key, None)
                else:
                    session[key] = value
            if previous_updated_at is _MISSING:
                session.pop("updated_at", None)
            else:
                session["updated_at"] = previous_updated_at
            raise


def _set_stage(session: Dict[str, Any], name: str, state: str, **details: Any) -> None:
    with _session_lock(session["id"]):
        had_stages = "stages" in session
        stages = session.setdefault("stages", {})
        previous_stage = stages.get(name, _MISSING)
        previous_updated_at = session.get("updated_at", _MISSING)
        stages[name] = {
            "status": state,
            "updated_at": _now(),
            **details,
        }
        session["updated_at"] = _now()
        try:
            _save_session(session)
        except (OSError, TypeError, ValueError, RecursionError):
            if previous_stage is _MISSING:
                stages.pop(name, None)
            else:
                stages[name] = previous_stage
            if not had_stages:
                session.pop("stages", None)
            if previous_updated_at is _MISSING:
                session.pop("updated_at", None)
            else:
                session["updated_at"] = previous_updated_at
            raise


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
                     output_dir: Path,
                     cancel_event: Optional[threading.Event] = None) -> None:
    cancel_event = cancel_event or threading.Event()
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
            cancel_event=cancel_event,
        )
        status = result["status"]
        warnings = result["merge_report"].get("warnings", [])
        incomplete_stages = [
            stage_name
            for stage_name in STAGES
            if session.get("stages", {}).get(stage_name, {}).get("status")
            in {"pending", "running", "recovering"}
        ]
        if incomplete_stages:
            for stage_name in incomplete_stages:
                _set_stage(
                    session,
                    stage_name,
                    "failed",
                    error="Analysis returned before this stage reached a terminal state.",
                )
            if status == "success":
                status = "failed"
            warnings = [
                *warnings,
                "Analysis stopped with non-terminal progress stages: "
                + ", ".join(incomplete_stages),
            ]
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
            suggested_questions=_suggested_questions(output_dir, session.get("selected_path", "")),
            warnings=warnings,
            error=(
                result.get("error")
                or ("No required analysis stage completed successfully." if status == "failed" else None)
            ),
            analysis_duration_seconds=round(time.monotonic() - started, 3),
            analysis_manifest=result["manifest"],
        )
    except AnalysisCancelled as error:
        for stage_name in STAGES:
            stage_status = session.get("stages", {}).get(stage_name, {}).get("status")
            if stage_status in {"pending", "running", "recovering"}:
                _set_stage(session, stage_name, "cancelled", error=str(error))
        _persist_update(
            session,
            status="cancelled",
            error=str(error),
            analysis_duration_seconds=round(time.monotonic() - started, 3),
        )
    except Exception as error:
        for stage_name in STAGES:
            stage_status = session.get("stages", {}).get(stage_name, {}).get("status")
            if stage_status in {"pending", "running", "recovering"}:
                _set_stage(
                    session,
                    stage_name,
                    "failed",
                    error=str(error),
                )
        _persist_update(
            session,
            status="failed",
            error=str(error),
            analysis_duration_seconds=round(time.monotonic() - started, 3),
        )
    finally:
        with LOCK:
            if ANALYSIS_CANCELLATIONS.get(session_id) is cancel_event:
                ANALYSIS_CANCELLATIONS.pop(session_id, None)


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
                    sessions = list(SESSIONS.values())
                public_sessions = [_public_session(item) for item in sessions]
                public_sessions.sort(
                    key=lambda item: item["updated_at"], reverse=True
                )
                self._send_json(200, {"sessions": public_sessions})
                return
            parts = [part for part in path.split("/") if part]
            if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                self._send_json(200, _public_session(_get_session(parts[2])))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "messages":
                session = _get_session(parts[2])
                with _session_lock(session["id"]):
                    messages = copy.deepcopy(session.get("history", []))
                self._send_json(200, {"messages": messages})
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "artifacts":
                session = _get_session(parts[2])
                with _session_lock(session["id"]):
                    artifacts = copy.deepcopy(session.get("artifacts", {}))
                self._send_json(200, {"artifacts": artifacts})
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
                if session.get("status") in {"queued", "running", "cancelling"}:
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
                    history=[],
                    suggested_questions=[],
                    error=None,
                    stages={stage: {"status": "pending"} for stage in STAGES},
                )
                self._send_json(200, _public_session(session))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "select":
                session = _get_session(parts[2])
                if session.get("status") in {"queued", "running", "cancelling"}:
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
                    suggested_questions=[],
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
                if session.get("status") in {"queued", "running", "cancelling"}:
                    raise ValueError("Wait for the current analysis to finish before changing scope.")
                _persist_update(
                    session,
                    selected_path=None,
                    selected_languages=None,
                    status="discovered",
                    output_dir=None,
                    artifacts={},
                    suggested_questions=[],
                    error=None,
                    stages={stage: {"status": "pending"} for stage in STAGES},
                )
                self._send_json(200, _public_session(session))
                return
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "cancel":
                session = _get_session(parts[2])
                with _session_lock(session["id"]):
                    if session.get("status") not in {"queued", "running", "cancelling"}:
                        raise ValueError("There is no active analysis to cancel.")
                    with LOCK:
                        cancel_event = ANALYSIS_CANCELLATIONS.get(session["id"])
                    if cancel_event is None:
                        raise ValueError("The active analysis worker is unavailable.")
                    cancel_event.set()
                    _persist_update(session, status="cancelling")
                self._send_json(202, _public_session(session))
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
                with _session_lock(session["id"]):
                    if session.get("status") in {"queued", "running", "cancelling"}:
                        raise ValueError("Analysis is already running for this session.")
                    cancel_event = threading.Event()
                    with LOCK:
                        ANALYSIS_CANCELLATIONS[session["id"]] = cancel_event
                    _persist_update(session, status="queued", error=None)
                worker = threading.Thread(
                    target=_analysis_worker,
                    args=(session["id"], repository, scope, output_dir, cancel_event),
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
                configuration_error = config.configuration_error()
                if configuration_error:
                    raise ValueError(configuration_error)
                with _session_lock(session["id"]):
                    history_snapshot = copy.deepcopy(session.get("history", []))
                repository = Path(session["repository"])
                scope = resolve_scope(repository, session["selected_path"])
                context = retrieve_evidence(
                    question,
                    repository,
                    scope,
                    Path(session["output_dir"]),
                    history_snapshot,
                )
                answer = complete_chat(
                    config,
                    CODE_ASSISTANT_SYSTEM_PROMPT,
                    f"Question:\n{question}\n\nRetrieved repository evidence:\n{format_evidence_context(context)}",
                    history_snapshot,
                )
                with _session_lock(session["id"]):
                    history = list(session.get("history", []))
                    history.extend([
                        {"role": "user", "content": question, "created_at": _now()},
                        {
                            "role": "assistant",
                            "content": answer,
                            "evidence": context,
                            "created_at": _now(),
                        },
                    ])
                    _persist_update(session, history=history[-MAX_HISTORY_MESSAGES:])
                self._send_json(200, {"answer": answer, "evidence": context})
                return
            self._send_json(404, {"error": "Not found."})
        except Exception as error:
            self._route_error(error)

    def do_DELETE(self) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            parts = [part for part in path.split("/") if part]
            if len(parts) != 3 or parts[:2] != ["api", "sessions"]:
                self._send_json(404, {"error": "Not found."})
                return
            session = _get_session(parts[2])
            with _session_lock(session["id"]):
                if session.get("status") in {"queued", "running", "cancelling"}:
                    raise ValueError("Wait for the current analysis before deleting this conversation.")
                session_path = _session_file(session["id"])
                try:
                    session_path.unlink()
                except FileNotFoundError:
                    pass
                with LOCK:
                    SESSIONS.pop(session["id"], None)
            self._send_json(200, {"deleted": True, "id": session["id"]})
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

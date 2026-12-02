"""Optional LSP-based source analysis for languages present in a repository."""

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .analysis_runtime import AnalysisCancelled, raise_if_cancelled
from urllib.parse import unquote, urlsplit

from .language_support import IBM_ZOPENEDITOR_LANGUAGES, LEGACY_LANGUAGE_EXTENSIONS


LOGGER = logging.getLogger(__name__)
IGNORED_DIRECTORIES = {
    ".git", ".venv", "venv", "env", "node_modules", "__pycache__",
    "graphify-out", "build", "dist", "target", "bin", "obj",
}
LANGUAGE_EXTENSIONS = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".java": "java",
    ".c": "c", ".h": "c",
    ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hxx": "cpp",
}
for _language, _extensions in LEGACY_LANGUAGE_EXTENSIONS.items():
    LANGUAGE_EXTENSIONS.update({extension: _language for extension in _extensions})
PROJECT_MARKERS = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"),
    "javascript": ("package.json", "jsconfig.json"),
    "typescript": ("package.json", "tsconfig.json"),
    "cobol": ("zapp.yaml", "zapp.yml", "zapp.json"),
    "jcl": ("zapp.yaml", "zapp.yml", "zapp.json"),
    "pl1": ("zapp.yaml", "zapp.yml", "zapp.json"),
    "hlasm": ("zapp.yaml", "zapp.yml", "zapp.json"),
    "rexx": ("zapp.yaml", "zapp.yml", "zapp.json"),
}


@dataclass(frozen=True)
class ServerConfig:
    name: str
    command: Tuple[str, ...]


LSP_DATA_DIRECTORY = "__code_understanding_lsp_data__"


SERVER_REGISTRY: Dict[str, ServerConfig] = {
    "python": ServerConfig("pyright", ("pyright-langserver", "--stdio")),
    "javascript": ServerConfig("typescript-language-server", ("typescript-language-server", "--stdio")),
    "typescript": ServerConfig("typescript-language-server", ("typescript-language-server", "--stdio")),
    "java": ServerConfig("jdtls", ("jdtls",)),
    "c": ServerConfig("clangd", ("clangd",)),
    "cpp": ServerConfig("clangd", ("clangd",)),
    "fortran": ServerConfig("fortls", ("fortls",)),
    # IBM Z Open Editor servers are discovered dynamically from the installed VS Code extension.
}


def _ibm_zopeneditor_config(language: str) -> Optional[ServerConfig]:
    """Build a direct Java launch command for IBM Z Open Editor's bundled LSP."""
    if language not in IBM_ZOPENEDITOR_LANGUAGES:
        return None
    java = shutil.which("java")
    if not java:
        java_home = os.environ.get("JAVA_HOME")
        if java_home:
            candidate = Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java")
            if candidate.is_file():
                java = str(candidate)
    if not java:
        bundled_java = Path(__file__).resolve().parents[1] / ".tools" / "java"
        candidates = list(bundled_java.glob("*/bin/java.exe" if os.name == "nt" else "*/bin/java"))
        if candidates:
            java = str(candidates[0])
    if not java:
        return None

    roots = []
    if os.environ.get("VSCODE_EXTENSIONS"):
        roots.append(Path(os.environ["VSCODE_EXTENSIONS"]))
    roots.append(Path(__file__).resolve().parents[1] / ".tools" / "vscode-extensions")
    home = Path.home()
    roots.extend([
        home / ".vscode" / "extensions",
        home / ".vscode-insiders" / "extensions",
        home / ".vscode-server" / "extensions",
    ])
    extension_dirs = []
    for root in roots:
        if root.is_dir():
            extension_dirs.extend(root.glob("ibm.zopeneditor-*"))
    extension_dirs.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for extension in extension_dirs:
        server_dir = extension / "language-server"
        plugins = server_dir / "plugins"
        launchers = sorted(plugins.glob("org.eclipse.equinox.launcher_*.jar"))
        configs = sorted(server_dir.glob(f"{language}_config_*"))
        if not launchers or not configs:
            continue
        platform = {"win32": "win", "darwin": "mac", "linux": "linux"}.get(sys.platform)
        config = next((item for item in configs if platform and item.name.endswith(platform)), configs[0])
        config_text = (config / "config.ini").read_text(encoding="utf-8", errors="replace")
        application = next((line.partition("=")[2].strip() for line in config_text.splitlines()
                            if line.startswith("eclipse.application=")), None)
        product = next((line.partition("=")[2].strip() for line in config_text.splitlines()
                        if line.startswith("eclipse.product=")), None)
        if not application or not product:
            continue
        command = (
            java,
            "-Dosgi.bundles.defaultStartLevel=4",
            f"-Declipse.application={application}",
            f"-Declipse.product={product}",
            "-Xmx1024m",
            "-jar", str(launchers[-1]),
            "-configuration", str(config),
            "-data", LSP_DATA_DIRECTORY,
        )
        return ServerConfig(f"ibm-zopeneditor-{language}", command)
    return None


class LspError(RuntimeError):
    """Raised for an LSP protocol or language-server failure."""


def register_language_server(language: str, config: ServerConfig) -> None:
    """Register or replace a language server for a normalized language key."""
    SERVER_REGISTRY[language.casefold()] = config


_NON_LSP_LANGUAGE_EXTENSIONS = {
    ".sql": "sql",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".xml": "xml",
    ".txt": "text",
    ".sh": "shell",
    ".bash": "shell",
    ".css": "css",
    ".html": "html",
    ".htm": "html",
}


def _normalize_selected_files(root: Path, selected_files: Iterable[Path]) -> List[Path]:
    """Normalize selected file paths consistently across relative/absolute inputs and separators."""
    normalized: List[Path] = []
    seen = set()
    for raw_path in selected_files:
        path_obj = Path(str(raw_path).replace("\\", os.sep).replace("/", os.sep))
        resolved = (root / path_obj).resolve() if not path_obj.is_absolute() else path_obj.resolve()
        key = str(resolved).casefold()
        if key not in seen:
            seen.add(key)
            normalized.append(resolved)
    return sorted(normalized)


def _summarize_selected_languages(selected_files: Iterable[Path]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for path in selected_files:
        if not path.is_file():
            continue
        suffix = path.suffix.casefold()
        lang = LANGUAGE_EXTENSIONS.get(suffix) or _NON_LSP_LANGUAGE_EXTENSIONS.get(suffix)
        if lang:
            counts[lang] = counts.get(lang, 0) + 1
    return dict(sorted(counts.items()))


def detect_languages(
    repository_root: Path,
    selected_files: Optional[List[Path]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Detect source languages from extensions and record project markers."""
    root = repository_root.resolve()
    files: Dict[str, List[Path]] = {}
    if selected_files is not None:
        candidates: Iterable[Path] = _normalize_selected_files(root, selected_files)
    else:
        candidates = root.rglob("*")

    for path in candidates:
        if not path.is_file():
            continue
        if selected_files is None:
            try:
                rel_parts = path.relative_to(root).parts
            except ValueError:
                continue
            if IGNORED_DIRECTORIES.intersection(rel_parts):
                continue
        language = LANGUAGE_EXTENSIONS.get(path.suffix.casefold())
        if language:
            files.setdefault(language, []).append(path)

    detected = {}
    for language, paths in sorted(files.items()):
        markers = [name for name in PROJECT_MARKERS.get(language, ()) if (root / name).is_file()]
        detected[language] = {
            "file_count": len(paths),
            "project_markers": markers,
            "files": sorted(paths),
        }
    return detected


def _read_frame(stream: Any) -> Optional[Dict[str, Any]]:
    headers: Dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            if not headers:
                return None
            raise LspError("Language server closed stdout inside an LSP header")
        if line in (b"\r\n", b"\n"):
            break
        if len(line) > 8192:
            raise LspError("Language server sent an oversized LSP header")
        try:
            name, value = line.decode("ascii").split(":", 1)
        except (UnicodeDecodeError, ValueError) as error:
            raise LspError("Language server sent a malformed LSP header") from error
        headers[name.strip().casefold()] = value.strip()

    try:
        content_length = int(headers["content-length"])
    except (KeyError, ValueError) as error:
        raise LspError("Language server response has no valid Content-Length") from error
    if content_length < 0 or content_length > 64 * 1024 * 1024:
        raise LspError(f"Language server sent invalid Content-Length: {content_length}")
    body = bytearray()
    while len(body) < content_length:
        chunk = stream.read(content_length - len(body))
        if not chunk:
            raise LspError("Language server closed stdout inside an LSP message")
        body.extend(chunk)
    try:
        message = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LspError(f"Language server sent invalid JSON: {error}") from error
    if not isinstance(message, dict):
        raise LspError("Language server response must be a JSON object")
    return message


class LspClient:
    """Small synchronous JSON-RPC/LSP client backed by a child process."""

    def __init__(
        self,
        command: Iterable[str],
        workspace_root: Path,
        timeout: float = 30.0,
        initialization_options: Optional[Mapping[str, Any]] = None,
    ):
        self.command = tuple(command)
        self.workspace_root = workspace_root.resolve()
        self.timeout = timeout
        self.initialization_options = dict(initialization_options or {})
        self.process: Optional[subprocess.Popen[bytes]] = None
        self.messages: queue.Queue[Any] = queue.Queue()
        self.diagnostics: Dict[str, List[Dict[str, Any]]] = {}
        self.stderr_lines: List[str] = []
        self.server_capabilities: Dict[str, Any] = {}
        self._reader: Optional[threading.Thread] = None
        self._stderr_reader: Optional[threading.Thread] = None
        self._next_id = 1
        self._initialized = False

    def start(self) -> Dict[str, Any]:
        executable = self.command[0]
        resolved = executable if Path(executable).is_file() else shutil.which(executable)
        if not resolved:
            scripts_dir = Path(sys.executable).resolve().parent
            for suffix in ("", ".exe", ".cmd", ".bat"):
                candidate = scripts_dir / f"{executable}{suffix}"
                if candidate.is_file():
                    resolved = str(candidate)
                    break
        if not resolved:
            raise LspError(f"Language server executable is unavailable: {executable}")
        command = (resolved, *self.command[1:])
        try:
            self.process = subprocess.Popen(
                command,
                cwd=str(self.workspace_root),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as error:
            raise LspError(f"Could not start language server {executable}: {error}") from error
        self._reader = threading.Thread(target=self._read_messages, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_reader.start()

        root_uri = self.workspace_root.as_uri()
        response = self.request("initialize", {
            "processId": os.getpid(),
            "clientInfo": {"name": "code-understanding-agent", "version": "1.0"},
            "rootUri": root_uri,
            "rootPath": str(self.workspace_root),
            "workspaceFolders": [{"uri": root_uri, "name": self.workspace_root.name}],
            "initializationOptions": self.initialization_options,
            "capabilities": {
                "workspace": {"workspaceFolders": True, "configuration": True},
                "textDocument": {
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "definition": {"linkSupport": True},
                    "references": {},
                    "publishDiagnostics": {"versionSupport": True},
                    "callHierarchy": {"dynamicRegistration": False},
                },
            },
        })
        result = response.get("result")
        if not isinstance(result, dict):
            raise LspError("Language server initialize response is missing its result")
        self.server_capabilities = result.get("capabilities") or {}
        if not isinstance(self.server_capabilities, dict):
            self.server_capabilities = {}
        self.notify("initialized", {})
        self._initialized = True
        return self.server_capabilities

    def _read_messages(self) -> None:
        assert self.process and self.process.stdout
        try:
            while True:
                message = _read_frame(self.process.stdout)
                if message is None:
                    self.messages.put(EOFError("Language server closed stdout"))
                    return
                self.messages.put(message)
        except BaseException as error:
            self.messages.put(error)

    def _read_stderr(self) -> None:
        assert self.process and self.process.stderr
        for line in self.process.stderr:
            self.stderr_lines.append(line.decode("utf-8", errors="replace").rstrip())
            if len(self.stderr_lines) > 100:
                del self.stderr_lines[:25]

    def _send(self, message: Mapping[str, Any]) -> None:
        if not self.process or not self.process.stdin:
            raise LspError("Language server process is not running")
        body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        frame = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        try:
            self.process.stdin.write(frame)
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise LspError(f"Could not write to language server: {error}") from error

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _handle_incoming(self, message: Mapping[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params") or {}
        if method == "textDocument/publishDiagnostics" and isinstance(params, dict):
            uri = params.get("uri")
            diagnostics = params.get("diagnostics", [])
            if isinstance(uri, str) and isinstance(diagnostics, list):
                self.diagnostics[uri] = [item for item in diagnostics if isinstance(item, dict)]
        elif method and "id" in message:
            request_id = message["id"]
            if method == "workspace/configuration":
                result: Any = [None] * len(params.get("items", []))
            elif method == "workspace/workspaceFolders":
                result = [{"uri": self.workspace_root.as_uri(), "name": self.workspace_root.name}]
            else:
                result = None
            self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def request(self, method: str, params: Mapping[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        request_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + request_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"LSP request {method} timed out after {request_timeout:g} seconds")
            try:
                message = self.messages.get(timeout=remaining)
            except queue.Empty as error:
                raise TimeoutError(f"LSP request {method} timed out after {request_timeout:g} seconds") from error
            if isinstance(message, BaseException):
                details = "; ".join(self.stderr_lines[-5:])
                suffix = f"; {details}" if details else ""
                raise LspError(f"Language server stopped while handling {method}: {message}{suffix}")
            if message.get("id") == request_id and ("result" in message or "error" in message):
                if "error" in message:
                    raise LspError(f"LSP request {method} failed: {message['error']}")
                return message
            self._handle_incoming(message)

    def notify_document(self, path: Path, language: str, text: str) -> str:
        uri = path.resolve().as_uri()
        self.notify("textDocument/didOpen", {
            "textDocument": {"uri": uri, "languageId": language, "version": 1, "text": text},
        })
        return uri

    def collect_pending_diagnostics(self, wait_seconds: float = 1.0) -> None:
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            try:
                message = self.messages.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if isinstance(message, BaseException):
                raise LspError(f"Language server stopped: {message}")
            self._handle_incoming(message)

    def close(self) -> None:
        if not self.process:
            return
        process = self.process
        try:
            if self._initialized and process.poll() is None:
                self.request("shutdown", {}, timeout=min(self.timeout, 5.0))
                self.notify("exit", {})
        except (LspError, TimeoutError, OSError):
            pass
        if process.poll() is None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream:
                stream.close()
        self.process = None


SYMBOL_KINDS = {
    1: "file", 2: "module", 3: "namespace", 4: "package", 5: "class",
    6: "method", 7: "property", 8: "field", 9: "constructor", 10: "enum",
    11: "interface", 12: "function", 13: "variable", 14: "constant", 23: "struct",
}


def _path_from_uri(uri: str) -> Path:
    parsed = urlsplit(uri)
    path = unquote(parsed.path)
    if os.name == "nt" and len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


def _canonical_uri_key(uri: str) -> str:
    """Normalize equivalent file URI spellings returned by different servers."""
    return os.path.normcase(str(_path_from_uri(uri).resolve()))


def _symbol_range(symbol: Mapping[str, Any]) -> Tuple[Mapping[str, Any], Mapping[str, Any]]:
    selection = symbol.get("selectionRange") or symbol.get("range") or {}
    full = symbol.get("range") or selection
    return selection.get("start", {}), full.get("end", {})


_COBOL_NON_SYMBOL_WORDS = frozenset({
    "DATA", "DIVISION", "ENVIRONMENT", "FILLER", "FILE", "IDENTIFICATION",
    "INPUT-OUTPUT", "LINKAGE", "LOCAL-STORAGE", "PROCEDURE", "PROGRAM",
    "PROGRAM-ID", "SECTION", "WORKING-STORAGE",
})


def _symbol_query_position(
    language: str,
    symbol: Mapping[str, Any],
    document: str,
) -> Tuple[Dict[str, int], str]:
    start = symbol.get("start", {})
    line_number = start.get("line")
    character = start.get("character", 0)
    if not isinstance(line_number, int) or not isinstance(character, int):
        return {"line": 0, "character": 0}, "invalid_selection_range"
    fallback = {"line": line_number, "character": character}
    if language.casefold() != "cobol":
        return fallback, "selection_range"

    lines = document.splitlines()
    if line_number >= len(lines):
        return fallback, "selection_range_out_of_document"
    line = lines[line_number]
    tokens = re.findall(r"[A-Z0-9][A-Z0-9-]*", str(symbol.get("name", "")).upper())
    for token in reversed(tokens):
        if token in _COBOL_NON_SYMBOL_WORDS or token.isdigit():
            continue
        match = re.search(
            rf"(?<![A-Z0-9-]){re.escape(token)}(?![A-Z0-9-])",
            line,
            re.IGNORECASE,
        )
        if match:
            utf16_character = len(line[:match.start()].encode("utf-16-le")) // 2
            return {"line": line_number, "character": utf16_character}, "cobol_identifier"
    return fallback, "selection_range_fallback"


def _flatten_symbols(symbols: Any, parent_name: str = "") -> List[Dict[str, Any]]:
    flattened: List[Dict[str, Any]] = []
    if not isinstance(symbols, list):
        return flattened
    for symbol in symbols:
        if not isinstance(symbol, dict) or not isinstance(symbol.get("name"), str):
            continue
        name = symbol["name"]
        qualified_name = f"{parent_name}.{name}" if parent_name else name
        start, end = _symbol_range(symbol)
        flattened.append({
            "name": name,
            "qualified_name": qualified_name,
            "kind": SYMBOL_KINDS.get(symbol.get("kind"), "symbol"),
            "start": dict(start),
            "end": dict(end),
        })
        flattened.extend(_flatten_symbols(symbol.get("children"), qualified_name))
    return flattened


def _location_result(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, dict):
        value = [value]
    locations = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        uri = item.get("uri") or item.get("targetUri")
        location = item.get("range") or item.get("targetSelectionRange") or item.get("targetRange")
        if isinstance(uri, str) and isinstance(location, dict):
            locations.append({"uri": uri, "range": location})
    return locations


def _enclosing_symbol(symbols: List[Dict[str, Any]], line: int, character: int) -> Optional[str]:
    candidates = []
    for symbol in symbols:
        start, end = symbol["start"], symbol["end"]
        start_line, end_line = start.get("line"), end.get("line")
        if not isinstance(start_line, int) or not isinstance(end_line, int):
            continue
        point = (line, character)
        if (start_line, start.get("character", 0)) <= point <= (end_line, end.get("character", 0)):
            candidates.append((end_line - start_line, symbol["id"]))
    return min(candidates)[1] if candidates else None


def _symbol_for_hierarchy_item(
    item: Mapping[str, Any], symbols_by_uri: Mapping[str, List[Dict[str, Any]]]
) -> Optional[Dict[str, Any]]:
    uri = item.get("uri")
    selection_start = (item.get("selectionRange") or {}).get("start", {})
    line = selection_start.get("line")
    character = selection_start.get("character", 0)
    if not isinstance(uri, str) or not isinstance(line, int):
        return None
    candidates = [
        symbol for symbol in symbols_by_uri.get(_canonical_uri_key(uri), [])
        if symbol["start"].get("line") == line
        and symbol["start"].get("character", 0) == character
        and symbol["name"] == item.get("name")
    ]
    return candidates[0] if len(candidates) == 1 else None


def _analyze_language(
    root: Path,
    language: str,
    config: ServerConfig,
    timeout: float,
    selected_files: Optional[List[Path]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    raise_if_cancelled(cancel_event)
    detected = detect_languages(root).get(language, {})
    files = detected.get("files", [])
    if selected_files is not None:
        selected_paths = {path.resolve() for path in selected_files}
        files = [path for path in files if path.resolve() in selected_paths]
    initialization_options: Dict[str, Any] = {}
    if language == "cobol" and config.name.startswith("ibm-zopeneditor"):
        # IBM's COBOL server dereferences these options during initialize. VS Code supplies
        # them through its extension client, so direct LSP clients must send them explicitly.
        initialization_options = {
            "enableUnreachableCodeWarnings": True,
            "publishDiagnostics": True,
            "includeFileExtensions": [".cpy", ".copybook", ".copy", ".cobcopy"],
            "compilerOptions": "",
        }
    elif language == "hlasm" and config.name.startswith("ibm-zopeneditor"):
        initialization_options = {
            "publishDiagnostics": True,
            "enabledCommercialFeatures": False,
            "resolvingMacrosEnabled": False,
            "macrosPath": "",
            "macrosZosVersion": "3.2",
            "localMaclibs": [],
            "remoteMaclibs": [],
            "workspaceDirectories": [],
            "customMacrosWarningsEnabled": True,
            "reduceCustomMacroLoggingEnabled": False,
            "includeFileExtensions": list(LEGACY_LANGUAGE_EXTENSIONS["hlasm"]),
            "enableCodeFolding": True,
        }
    temporary_data = None
    command = config.command
    if LSP_DATA_DIRECTORY in command:
        temporary_data = tempfile.TemporaryDirectory(prefix=f"lsp-{language}-")
        command = tuple(
            temporary_data.name if argument == LSP_DATA_DIRECTORY else argument
            for argument in command
        )
    client = LspClient(command, root, timeout, initialization_options)
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    symbols_by_uri: Dict[str, List[Dict[str, Any]]] = {}
    capabilities: Dict[str, bool] = {}
    feature_errors: List[Dict[str, str]] = []
    empty_reference_count = 0
    reference_issue_count = 0
    reference_diagnostics: List[Dict[str, Any]] = []
    unreadable_files = []
    request_counts: Dict[str, Dict[str, int]] = {
        feature: {"attempted": 0, "successful": 0, "empty": 0, "results": 0, "errors": 0}
        for feature in (
            "document_symbols", "definitions", "implementations", "hover", "references",
            "call_hierarchy_prepare", "call_hierarchy_outgoing", "call_hierarchy_incoming",
            "diagnostics",
        )
    }

    def record_request(feature: str, result_count: int) -> None:
        counts = request_counts[feature]
        counts["attempted"] += 1
        counts["successful"] += 1
        counts["results"] += result_count
        if result_count == 0:
            counts["empty"] += 1

    def record_error(feature: str, error: Exception) -> None:
        request_counts[feature]["attempted"] += 1
        request_counts[feature]["errors"] += 1
        feature_errors.append({"feature": feature, "error": str(error)})

    try:
        server_capabilities = client.start()
        capabilities = {
            "document_symbols": bool(server_capabilities.get("documentSymbolProvider")),
            "definitions": bool(server_capabilities.get("definitionProvider")),
            "implementations": bool(server_capabilities.get("implementationProvider")),
            "hover": bool(server_capabilities.get("hoverProvider")),
            "references": bool(server_capabilities.get("referencesProvider")),
            "diagnostics": bool(server_capabilities.get("diagnosticProvider")),
            "call_hierarchy": bool(server_capabilities.get("callHierarchyProvider")),
        }
        documents: Dict[str, str] = {}
        raw_symbols: Dict[str, List[Dict[str, Any]]] = {}
        file_nodes: Dict[str, Dict[str, Any]] = {}
        node_ids = set()

        def ensure_file_node(relative: str) -> str:
            file_id = f"file:{relative}"
            if file_id not in node_ids:
                node = {
                    "id": file_id, "kind": "file", "name": Path(relative).name,
                    "file_path": relative,
                    "properties": {
                        "name": Path(relative).name, "path": relative, "kind": "file",
                        "language": language,
                    },
                }
                nodes.append(node)
                node_ids.add(file_id)
                file_nodes[relative] = node
            return file_id

        def hierarchy_symbol(item: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
            existing = _symbol_for_hierarchy_item(item, symbols_by_uri)
            if existing:
                return existing
            uri = item.get("uri")
            selection = item.get("selectionRange") or {}
            start = selection.get("start", {}) if isinstance(selection, dict) else {}
            line = start.get("line")
            character = start.get("character", 0)
            if not isinstance(uri, str) or not isinstance(line, int):
                return None
            source_path = _path_from_uri(uri)
            try:
                relative = source_path.resolve().relative_to(root).as_posix()
            except ValueError:
                return None
            name = str(item.get("name") or "unknown")
            kind = SYMBOL_KINDS.get(item.get("kind"), "symbol")
            symbol_id = f"{relative}:{line}:{character}:{name}"
            if symbol_id not in node_ids:
                ensure_file_node(relative)
                symbol = {
                    "id": symbol_id,
                    "name": name,
                    "qualified_name": name,
                    "kind": kind,
                    "start": dict(start),
                    "end": dict((item.get("range") or {}).get("end", start)),
                    "uri": uri,
                    "file_path": relative,
                    "properties": {
                        "name": name, "kind": kind, "path": relative,
                        "line_number": line + 1, "column": character,
                        "qualified_name": name, "language": language,
                    },
                }
                nodes.append({
                    "id": symbol_id, "kind": kind, "name": name, "file_path": relative,
                    "line_number": line + 1, "qualified_name": name,
                    "properties": symbol["properties"],
                })
                node_ids.add(symbol_id)
                symbols_by_uri.setdefault(_canonical_uri_key(uri), []).append(symbol)
            return next(
                (symbol for symbol in symbols_by_uri.get(_canonical_uri_key(uri), [])
                 if symbol["id"] == symbol_id),
                None,
            )

        for path in files:
            raise_if_cancelled(cancel_event)
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                unreadable_files.append(path.relative_to(root).as_posix())
                continue
            uri = client.notify_document(path, language, text)
            documents[uri] = text
            relative = path.relative_to(root).as_posix()
            ensure_file_node(relative)
            if not capabilities["document_symbols"]:
                raw_symbols[uri] = []
                continue
            try:
                response = client.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
            except (LspError, TimeoutError) as error:
                record_error("document_symbols", error)
                raw_symbols[uri] = []
                continue
            symbols = _flatten_symbols(response.get("result"))
            record_request("document_symbols", len(symbols))
            for symbol in symbols:
                start = symbol["start"]
                line = start.get("line")
                character = start.get("character", 0)
                if not isinstance(line, int):
                    continue
                symbol_id = f"{relative}:{line}:{character}:{symbol['qualified_name']}"
                symbol.update({"id": symbol_id, "uri": uri, "file_path": relative})
                symbol["properties"] = {
                    "name": symbol["name"], "kind": symbol["kind"], "path": relative,
                    "line_number": line + 1, "column": character,
                    "qualified_name": symbol["qualified_name"], "language": language,
                }
                nodes.append({
                    "id": symbol_id, "kind": symbol["kind"], "name": symbol["name"],
                    "file_path": relative, "line_number": line + 1,
                    "qualified_name": symbol["qualified_name"], "properties": symbol["properties"],
                })
                node_ids.add(symbol_id)
            raw_symbols[uri] = symbols
            symbols_by_uri[_canonical_uri_key(uri)] = symbols

        # Give the server time to publish diagnostics generated by didOpen and document requests.
        raise_if_cancelled(cancel_event)
        client.collect_pending_diagnostics(wait_seconds=min(timeout, 2.0))

        for uri in documents:
            if not capabilities["diagnostics"]:
                continue
            try:
                raise_if_cancelled(cancel_event)
                diagnostic_result = client.request(
                    "textDocument/diagnostic", {"textDocument": {"uri": uri}}
                ).get("result")
                if isinstance(diagnostic_result, dict):
                    diagnostics = diagnostic_result.get("items", [])
                    if isinstance(diagnostics, list):
                        client.diagnostics[uri] = [
                            item for item in diagnostics if isinstance(item, dict)
                        ]
                record_request("diagnostics", len(client.diagnostics.get(uri, [])))
            except (LspError, TimeoutError) as error:
                record_error("diagnostics", error)

        MAX_LSP_SYMBOLS_PER_FILE = 80
        ENRICHABLE_SYMBOL_KINDS = frozenset({
            "file", "module", "namespace", "package", "class", "method",
            "function", "constructor", "interface", "struct", "enum", "object",
        })
        language_deadline = time.monotonic() + max(timeout * 1.5, 45.0)
        consecutive_timeouts = 0
        budget_exhausted = False

        for uri, symbols in raw_symbols.items():
            raise_if_cancelled(cancel_event)
            if budget_exhausted:
                break
            document = {"uri": uri}
            enrich_candidates = [
                s for s in symbols
                if s.get("kind") in ENRICHABLE_SYMBOL_KINDS
            ] or symbols
            for symbol in enrich_candidates[:MAX_LSP_SYMBOLS_PER_FILE]:
                raise_if_cancelled(cancel_event)
                if time.monotonic() >= language_deadline or consecutive_timeouts >= 2:
                    budget_exhausted = True
                    feature_errors.setdefault("budget", []).append(
                        "Stopped per-symbol LSP enrichment after time budget or consecutive timeouts"
                    )
                    break
                start = symbol["start"]
                if not isinstance(start.get("line"), int):
                    continue
                position, position_source = _symbol_query_position(
                    language, symbol, documents[uri]
                )
                symbol["properties"]["query_position"] = position
                symbol["properties"]["query_position_source"] = position_source
                if capabilities["definitions"]:
                    try:
                        raise_if_cancelled(cancel_event)
                        result = client.request("textDocument/definition", {
                            "textDocument": document, "position": position,
                        }).get("result")
                        consecutive_timeouts = 0
                        definitions = _location_result(result)
                        symbol["properties"]["definitions"] = definitions
                        record_request("definitions", len(definitions))
                    except (LspError, TimeoutError) as error:
                        if isinstance(error, TimeoutError):
                            consecutive_timeouts += 1
                        record_error("definitions", error)
                if capabilities["implementations"]:
                    try:
                        raise_if_cancelled(cancel_event)
                        result = client.request("textDocument/implementation", {
                            "textDocument": document, "position": position,
                        }).get("result")
                        consecutive_timeouts = 0
                        implementations = _location_result(result)
                        symbol["properties"]["implementations"] = implementations
                        record_request("implementations", len(implementations))
                    except (LspError, TimeoutError) as error:
                        if isinstance(error, TimeoutError):
                            consecutive_timeouts += 1
                        record_error("implementations", error)
                if capabilities["hover"]:
                    try:
                        raise_if_cancelled(cancel_event)
                        hover = client.request("textDocument/hover", {
                            "textDocument": document, "position": position,
                        }).get("result")
                        consecutive_timeouts = 0
                        symbol["properties"]["hover"] = hover
                        record_request("hover", 1 if hover else 0)
                    except (LspError, TimeoutError) as error:
                        if isinstance(error, TimeoutError):
                            consecutive_timeouts += 1
                        record_error("hover", error)
                if capabilities["references"]:
                    reference_error: Optional[str] = None
                    try:
                        raise_if_cancelled(cancel_event)
                        result = client.request("textDocument/references", {
                            "textDocument": document, "position": position,
                            "context": {"includeDeclaration": False},
                        }).get("result")
                        consecutive_timeouts = 0
                        references = _location_result(result)
                        record_request("references", len(references))
                    except (LspError, TimeoutError) as error:
                        if isinstance(error, TimeoutError):
                            consecutive_timeouts += 1
                        record_error("references", error)
                        reference_error = str(error)
                        references = []
                    symbol["properties"]["references"] = references
                    symbol["properties"]["reference_status"] = (
                        "error" if reference_error else "success" if references else "empty"
                    )
                    if not references:
                        reference_issue_count += 1
                        if reference_error is None:
                            empty_reference_count += 1
                        if len(reference_diagnostics) < 100:
                            reference_diagnostics.append({
                                "file_path": symbol.get("file_path"),
                                "symbol": symbol.get("name"),
                                "line_number": position["line"] + 1,
                                "query_position": position,
                                "query_position_source": position_source,
                                "status": symbol["properties"]["reference_status"],
                                "reason": reference_error or (
                                    "The server returned no locations; this does not establish "
                                    "that no source dependency exists."
                                ),
                            })
                    for reference in references:
                        ref_uri = reference["uri"]
                        location_start = reference["range"].get("start", {})
                        ref_path = _path_from_uri(ref_uri)
                        try:
                            ref_relative = ref_path.resolve().relative_to(root).as_posix()
                        except ValueError:
                            continue
                        source_id = _enclosing_symbol(
                            symbols_by_uri.get(_canonical_uri_key(ref_uri), []),
                            location_start.get("line", -1), location_start.get("character", -1),
                        ) or f"file:{ref_relative}"
                        if source_id == symbol["id"]:
                            continue
                        ensure_file_node(ref_relative)
                        edges.append({
                            "id": f"reference:{source_id}:{symbol['id']}",
                            "source": source_id, "target": symbol["id"], "type": "REFERENCES",
                            "properties": {
                                "locations": [reference["range"]], "language": language,
                                "provider": config.name,
                            },
                        })

                if capabilities["call_hierarchy"]:
                    try:
                        raise_if_cancelled(cancel_event)
                        prepared = client.request("textDocument/prepareCallHierarchy", {
                            "textDocument": document, "position": position,
                        }).get("result")
                        prepared_items = prepared if isinstance(prepared, list) else []
                        record_request("call_hierarchy_prepare", len(prepared_items))
                    except (LspError, TimeoutError) as error:
                        record_error("call_hierarchy_prepare", error)
                        prepared_items = []
                    for item in prepared_items:
                        if not isinstance(item, dict):
                            continue
                        try:
                            raise_if_cancelled(cancel_event)
                            outgoing = client.request("callHierarchy/outgoingCalls", {"item": item}).get("result")
                            outgoing_calls = outgoing if isinstance(outgoing, list) else []
                            record_request("call_hierarchy_outgoing", len(outgoing_calls))
                        except (LspError, TimeoutError) as error:
                            record_error("call_hierarchy_outgoing", error)
                            outgoing_calls = []
                        for call in outgoing_calls:
                            target = call.get("to") if isinstance(call, dict) else None
                            if not isinstance(target, dict):
                                continue
                            source_symbol = hierarchy_symbol(item)
                            target_symbol = hierarchy_symbol(target)
                            if source_symbol and target_symbol:
                                edges.append({
                                    "id": f"call:{source_symbol['id']}:{target_symbol['id']}",
                                    "source": source_symbol["id"], "target": target_symbol["id"],
                                    "type": "CALLS", "properties": {
                                        "from_ranges": call.get("fromRanges", []),
                                        "language": language, "provider": config.name,
                                    },
                                })
                        try:
                            raise_if_cancelled(cancel_event)
                            incoming_calls = client.request(
                                "callHierarchy/incomingCalls", {"item": item}
                            ).get("result")
                            incoming_items = incoming_calls if isinstance(incoming_calls, list) else []
                            record_request("call_hierarchy_incoming", len(incoming_items))
                        except (LspError, TimeoutError) as error:
                            record_error("call_hierarchy_incoming", error)
                            incoming_items = []
                        for call in incoming_items:
                            caller = call.get("from") if isinstance(call, dict) else None
                            if not isinstance(caller, dict):
                                continue
                            caller_symbol = hierarchy_symbol(caller)
                            target_symbol = hierarchy_symbol(item)
                            if caller_symbol and target_symbol:
                                edges.append({
                                    "id": f"call:{caller_symbol['id']}:{target_symbol['id']}",
                                    "source": caller_symbol["id"], "target": target_symbol["id"],
                                    "type": "CALLS", "properties": {
                                        "from_ranges": call.get("fromRanges", []),
                                        "language": language, "provider": config.name,
                                    },
                                })

        raise_if_cancelled(cancel_event)
        client.collect_pending_diagnostics(wait_seconds=min(timeout, 1.0))
        diagnostic_count = 0
        for uri, diagnostics in client.diagnostics.items():
            path = _path_from_uri(uri)
            try:
                relative = path.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            ensure_file_node(relative)
            file_node = file_nodes[relative]
            file_node["properties"]["diagnostics"] = diagnostics
            diagnostic_count += len(diagnostics)

        analysis = {
            "language": language,
            "server": config.name,
            "features": capabilities,
            "feature_errors": feature_errors,
            "unreadable_files": unreadable_files,
            "diagnostic_count": diagnostic_count,
            "document_count": len(documents),
            "workspace_file_count": detected.get("file_count", 0),
            "request_counts": request_counts,
            "empty_reference_count": empty_reference_count,
            "reference_issue_count": reference_issue_count,
            "reference_diagnostics": reference_diagnostics,
            "reference_diagnostics_truncated": reference_issue_count > len(reference_diagnostics),
            "call_hierarchy_status": (
                "supported" if capabilities["call_hierarchy"] else "unsupported_by_server"
            ),
        }
        capabilities["diagnostics"] = capabilities["diagnostics"] or bool(client.diagnostics)
        unsupported_capabilities = [
            name for name, supported in capabilities.items() if not supported
        ]
        return {"nodes": nodes, "edges": edges, "invalid_records": [], "unmatched_records": [], "analysis": analysis}, {
            "success": True,
            "server": config.name,
            "file_count": len(documents),
            "workspace_file_count": detected.get("file_count", 0),
            "node_count": len(nodes),
            "edge_count": len(edges),
            "diagnostic_count": diagnostic_count,
            "capabilities": capabilities,
            "request_counts": request_counts,
            "symbol_count": sum(len(symbols) for symbols in raw_symbols.values()),
            "definition_count": request_counts["definitions"]["results"],
            "implementation_count": request_counts["implementations"]["results"],
            "reference_count": request_counts["references"]["results"],
            "empty_reference_count": empty_reference_count,
            "reference_issue_count": reference_issue_count,
            "reference_diagnostics": reference_diagnostics,
            "reference_diagnostics_truncated": reference_issue_count > len(reference_diagnostics),
            "call_hierarchy_status": (
                "supported" if capabilities["call_hierarchy"] else "unsupported_by_server"
            ),
            "incoming_call_count": request_counts["call_hierarchy_incoming"]["results"],
            "outgoing_call_count": request_counts["call_hierarchy_outgoing"]["results"],
            "feature_errors": feature_errors,
            "unreadable_files": unreadable_files,
            "unsupported_capabilities": unsupported_capabilities,
            "partial": bool(feature_errors or unreadable_files or unsupported_capabilities),
        }
    finally:
        try:
            client.close()
        finally:
            if temporary_data:
                temporary_data.cleanup()


def run_lsp_analysis(
    repository_root: Path,
    server_overrides: Optional[Mapping[str, str]] = None,
    timeout: float = 30.0,
    selected_files: Optional[List[Path]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Run configured language servers independently and return source graph inputs."""
    root = repository_root.resolve()
    normalized_selected = (
        _normalize_selected_files(root, selected_files)
        if selected_files is not None
        else None
    )
    detected = detect_languages(root, selected_files=normalized_selected)
    detected_selected_languages = (
        _summarize_selected_languages(normalized_selected)
        if normalized_selected is not None
        else {language: details["file_count"] for language, details in detected.items()}
    )
    LOGGER.info(
        "LSP language detection: selected_files=%s, detected_languages=%s",
        len(normalized_selected) if normalized_selected is not None else "all",
        detected_selected_languages,
    )

    analyses: Dict[str, Dict[str, Any]] = {}
    statuses: Dict[str, Dict[str, Any]] = {}
    unsupported = []
    overrides = {key.casefold(): value for key, value in (server_overrides or {}).items()}
    selected_servers: List[str] = []
    skipped_servers: List[str] = []

    if normalized_selected is not None and not detected:
        reason = "No configured LSP servers for selected file languages"
        LOGGER.info("LSP skipped: %s (selected_files=%d, languages=%s)",
                    reason, len(normalized_selected), detected_selected_languages)
        return {
            "status": "skipped",
            "reason": reason,
            "selected_file_count": len(normalized_selected),
            "detected_selected_languages": detected_selected_languages,
            "analyses": analyses,
            "tool_status": statuses,
            "detected_languages": {},
            "unsupported_languages": unsupported,
        }

    for language, details in detected.items():
        raise_if_cancelled(cancel_event)
        config = SERVER_REGISTRY.get(language) or _ibm_zopeneditor_config(language)
        if config is None:
            if language in overrides:
                config = ServerConfig(f"custom-{language}", (overrides[language],))
            else:
                skipped_servers.append(language)
                unsupported.append({"language": language, "file_count": details["file_count"], "reason": "No language server is registered"})
                continue
        elif language in overrides:
            config = ServerConfig(config.name, (overrides[language], *config.command[1:]))
        source = f"LSP:{language}:{config.name}"
        selected_servers.append(source)
        LOGGER.info("Starting LSP server %s for %d %s file(s)", source, details["file_count"], language)
        try:
            data, status = _analyze_language(
                root,
                language,
                config,
                timeout,
                normalized_selected,
                cancel_event,
            )
            analyses[source] = data
            statuses[source] = status
        except AnalysisCancelled:
            raise
        except (LspError, OSError, RuntimeError, TimeoutError, ValueError) as error:
            statuses[source] = {
                "success": False, "server": config.name, "file_count": details["file_count"],
                "error": str(error),
            }

    if normalized_selected is not None and not selected_servers and not statuses:
        reason = "No configured LSP servers for selected file languages"
        LOGGER.info("LSP skipped: %s (selected_files=%d, skipped=%s)",
                    reason, len(normalized_selected), skipped_servers)
        return {
            "status": "skipped",
            "reason": reason,
            "selected_file_count": len(normalized_selected),
            "detected_selected_languages": detected_selected_languages,
            "analyses": analyses,
            "tool_status": statuses,
            "detected_languages": {
                language: {"file_count": details["file_count"], "project_markers": details["project_markers"]}
                for language, details in detected.items()
            },
            "unsupported_languages": unsupported,
        }

    return {
        "status": "completed",
        "selected_file_count": len(normalized_selected) if normalized_selected is not None else sum(
            details["file_count"] for details in detected.values()
        ),
        "detected_selected_languages": detected_selected_languages,
        "analyses": analyses,
        "tool_status": statuses,
        "detected_languages": {
            language: {"file_count": details["file_count"], "project_markers": details["project_markers"]}
            for language, details in detected.items()
        },
        "unsupported_languages": unsupported,
    }

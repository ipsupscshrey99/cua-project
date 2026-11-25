"""Optional LSP-based source analysis for languages present in a repository."""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import unquote, urlsplit


IGNORED_DIRECTORIES = {
    ".git", ".venv", "venv", "env", "node_modules", "__pycache__",
    "graphify-out", "build", "dist", "target", "bin", "obj",
}
LANGUAGE_EXTENSIONS = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".cbl": "cobol", ".cob": "cobol", ".cobol": "cobol", ".cpy": "cobol",
    ".jcl": "jcl", ".cntl": "jcl", ".prc": "jcl", ".proc": "jcl", ".job": "jcl",
}
PROJECT_MARKERS = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"),
    "javascript": ("package.json", "jsconfig.json"),
    "typescript": ("package.json", "tsconfig.json"),
    "cobol": ("zapp.yaml", "zapp.yml", "zapp.json"),
    "jcl": ("zapp.yaml", "zapp.yml", "zapp.json"),
}


@dataclass(frozen=True)
class ServerConfig:
    name: str
    command: Tuple[str, ...]


SERVER_REGISTRY: Dict[str, ServerConfig] = {
    "python": ServerConfig("pyright", ("pyright-langserver", "--stdio")),
    "javascript": ServerConfig("typescript-language-server", ("typescript-language-server", "--stdio")),
    "typescript": ServerConfig("typescript-language-server", ("typescript-language-server", "--stdio")),
    # IBM Z Open Editor servers are discovered dynamically from the installed VS Code extension.
}


def _ibm_zopeneditor_config(language: str) -> Optional[ServerConfig]:
    """Build a direct Java launch command for IBM Z Open Editor's bundled LSP."""
    if language not in {"cobol", "jcl"}:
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
            "-data", str(Path(tempfile.mkdtemp(prefix=f"lsp-{language}-"))),
        )
        return ServerConfig(f"ibm-zopeneditor-{language}", command)
    return None


class LspError(RuntimeError):
    """Raised for an LSP protocol or language-server failure."""


def register_language_server(language: str, config: ServerConfig) -> None:
    """Register or replace a language server for a normalized language key."""
    SERVER_REGISTRY[language.casefold()] = config


def detect_languages(repository_root: Path) -> Dict[str, Dict[str, Any]]:
    """Detect source languages from extensions and record project markers."""
    root = repository_root.resolve()
    files: Dict[str, List[Path]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or IGNORED_DIRECTORIES.intersection(path.relative_to(root).parts):
            continue
        language = LANGUAGE_EXTENSIONS.get(path.suffix.casefold())
        if language:
            files.setdefault(language, []).append(path)

    detected = {}
    for language, paths in sorted(files.items()):
        markers = [name for name in PROJECT_MARKERS[language] if (root / name).is_file()]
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
    root: Path, language: str, config: ServerConfig, timeout: float
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    detected = detect_languages(root).get(language, {})
    files = detected.get("files", [])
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
    client = LspClient(config.command, root, timeout, initialization_options)
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []
    symbols_by_uri: Dict[str, List[Dict[str, Any]]] = {}
    capabilities: Dict[str, bool] = {}
    feature_errors: List[Dict[str, str]] = []
    unreadable_files = []
    try:
        server_capabilities = client.start()
        capabilities = {
            "document_symbols": bool(server_capabilities.get("documentSymbolProvider")),
            "definitions": bool(server_capabilities.get("definitionProvider")),
            "references": bool(server_capabilities.get("referencesProvider")),
            "diagnostics": bool(server_capabilities.get("diagnosticProvider")),
            "call_hierarchy": bool(server_capabilities.get("callHierarchyProvider")),
        }
        documents: Dict[str, str] = {}
        raw_symbols: Dict[str, List[Dict[str, Any]]] = {}
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                unreadable_files.append(path.relative_to(root).as_posix())
                continue
            uri = client.notify_document(path, language, text)
            documents[uri] = text
            relative = path.relative_to(root).as_posix()
            file_id = f"file:{relative}"
            nodes.append({
                "id": file_id, "kind": "file", "name": path.name, "file_path": relative,
                "properties": {"name": path.name, "path": relative, "kind": "file", "language": language},
            })
            if not capabilities["document_symbols"]:
                raw_symbols[uri] = []
                continue
            try:
                response = client.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
            except (LspError, TimeoutError) as error:
                feature_errors.append({"feature": "document_symbols", "error": str(error)})
                capabilities["document_symbols"] = False
                raw_symbols[uri] = []
                continue
            symbols = _flatten_symbols(response.get("result"))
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
            raw_symbols[uri] = symbols
            symbols_by_uri[_canonical_uri_key(uri)] = symbols

        # Give the server time to publish diagnostics generated by didOpen and document requests.
        client.collect_pending_diagnostics(wait_seconds=min(timeout, 2.0))

        for uri, symbols in raw_symbols.items():
            document = {"uri": uri}
            for symbol in symbols:
                start = symbol["start"]
                if not isinstance(start.get("line"), int):
                    continue
                position = {"line": start["line"], "character": start.get("character", 0)}
                if capabilities["definitions"]:
                    try:
                        result = client.request("textDocument/definition", {
                            "textDocument": document, "position": position,
                        }).get("result")
                        symbol["properties"]["definitions"] = _location_result(result)
                    except (LspError, TimeoutError) as error:
                        feature_errors.append({"feature": "definitions", "error": str(error)})
                if capabilities["references"]:
                    try:
                        result = client.request("textDocument/references", {
                            "textDocument": document, "position": position,
                            "context": {"includeDeclaration": False},
                        }).get("result")
                        references = _location_result(result)
                    except (LspError, TimeoutError) as error:
                        feature_errors.append({"feature": "references", "error": str(error)})
                        references = []
                    symbol["properties"]["references"] = references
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
                        edges.append({
                            "id": f"reference:{source_id}:{symbol['id']}",
                            "source": source_id, "target": symbol["id"], "type": "REFERENCES",
                            "properties": {"locations": [reference["range"]], "language": language},
                        })

                if capabilities["call_hierarchy"]:
                    try:
                        prepared = client.request("textDocument/prepareCallHierarchy", {
                            "textDocument": document, "position": position,
                        }).get("result")
                    except (LspError, TimeoutError) as error:
                        feature_errors.append({"feature": "call_hierarchy", "error": str(error)})
                        prepared = None
                    for item in prepared if isinstance(prepared, list) else []:
                        if not isinstance(item, dict):
                            continue
                        try:
                            outgoing = client.request("callHierarchy/outgoingCalls", {"item": item}).get("result")
                        except (LspError, TimeoutError) as error:
                            feature_errors.append({"feature": "call_hierarchy", "error": str(error)})
                            outgoing = []
                        for call in outgoing if isinstance(outgoing, list) else []:
                            target = call.get("to") if isinstance(call, dict) else None
                            if not isinstance(target, dict):
                                continue
                            source_symbol = _symbol_for_hierarchy_item(item, symbols_by_uri)
                            target_symbol = _symbol_for_hierarchy_item(target, symbols_by_uri)
                            if source_symbol and target_symbol:
                                edges.append({
                                    "id": f"call:{source_symbol['id']}:{target_symbol['id']}",
                                    "source": source_symbol["id"], "target": target_symbol["id"],
                                    "type": "CALLS", "properties": {
                                        "from_ranges": call.get("fromRanges", []),
                                        "language": language, "provider": config.name,
                                    },
                                })

        client.collect_pending_diagnostics(wait_seconds=min(timeout, 1.0))
        diagnostic_count = 0
        node_by_path = {node["file_path"]: node for node in nodes if node["kind"] == "file"}
        for uri, diagnostics in client.diagnostics.items():
            path = _path_from_uri(uri)
            try:
                relative = path.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            file_node = node_by_path.get(relative)
            if file_node is None:
                continue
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
        }
        capabilities["diagnostics"] = capabilities["diagnostics"] or bool(client.diagnostics)
        unsupported_capabilities = [
            name for name, supported in capabilities.items() if not supported
        ]
        return {"nodes": nodes, "edges": edges, "invalid_records": [], "unmatched_records": [], "analysis": analysis}, {
            "success": True,
            "server": config.name,
            "file_count": len(documents),
            "node_count": len(nodes),
            "edge_count": len(edges),
            "diagnostic_count": diagnostic_count,
            "capabilities": capabilities,
            "feature_errors": feature_errors,
            "unreadable_files": unreadable_files,
            "unsupported_capabilities": unsupported_capabilities,
            "partial": bool(feature_errors or unreadable_files or unsupported_capabilities),
        }
    finally:
        client.close()


def run_lsp_analysis(
    repository_root: Path,
    server_overrides: Optional[Mapping[str, str]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """Run configured language servers independently and return source graph inputs."""
    root = repository_root.resolve()
    detected = detect_languages(root)
    analyses: Dict[str, Dict[str, Any]] = {}
    statuses: Dict[str, Dict[str, Any]] = {}
    unsupported = []
    overrides = {key.casefold(): value for key, value in (server_overrides or {}).items()}

    for language, details in detected.items():
        config = SERVER_REGISTRY.get(language) or _ibm_zopeneditor_config(language)
        if config is None:
            unsupported.append({"language": language, "file_count": details["file_count"], "reason": "No language server is registered"})
            continue
        if language in overrides:
            config = ServerConfig(config.name, (overrides[language], *config.command[1:]))
        source = f"LSP:{language}:{config.name}"
        try:
            data, status = _analyze_language(root, language, config, timeout)
            analyses[source] = data
            statuses[source] = status
        except (LspError, OSError, RuntimeError, TimeoutError, ValueError) as error:
            statuses[source] = {
                "success": False, "server": config.name, "file_count": details["file_count"],
                "error": str(error),
            }

    return {
        "analyses": analyses,
        "tool_status": statuses,
        "detected_languages": {
            language: {"file_count": details["file_count"], "project_markers": details["project_markers"]}
            for language, details in detected.items()
        },
        "unsupported_languages": unsupported,
    }

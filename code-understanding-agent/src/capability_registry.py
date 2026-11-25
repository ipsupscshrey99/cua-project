"""Centralized capability registry for Graphify, CodeGraphContext (CGC), and LSP analyzers."""

import importlib.util
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set


@dataclass
class AnalyzerCapability:
    name: str
    supported_languages: Dict[str, str]  # language -> "verified" | "partial" | "experimental" | "unsupported"
    supported_operations: Dict[str, bool]
    scope: str  # "whole_repository" | "file_level" | "both"
    required_executables: List[str]
    required_packages: List[str]
    known_limitations: List[str]
    expected_output_format: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "supported_languages": self.supported_languages,
            "supported_operations": self.supported_operations,
            "scope": self.scope,
            "required_executables": self.required_executables,
            "required_packages": self.required_packages,
            "known_limitations": self.known_limitations,
            "expected_output_format": self.expected_output_format,
        }


@dataclass
class AnalyzerAvailability:
    name: str
    is_available: bool
    reason: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "is_available": self.is_available,
            "reason": self.reason,
            "details": self.details,
        }


DEFAULT_CAPABILITIES: Dict[str, AnalyzerCapability] = {
    "Graphify": AnalyzerCapability(
        name="Graphify",
        supported_languages={
            "python": "verified",
            "javascript": "verified",
            "typescript": "verified",
            "c": "experimental",
            "cpp": "experimental",
            "go": "experimental",
            "rust": "experimental",
            "java": "experimental",
            "cobol": "experimental",
            "jcl": "experimental",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": False,
            "references": False,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": False,
            "call_hierarchy": False,
            "entry_point_detection": True,
            "graph_generation": True,
            "community_detection": True,
        },
        scope="whole_repository",
        required_executables=["graphify"],
        required_packages=["graphifyy"],
        known_limitations=[
            "Whole-repository only; does not support file-level or sub-path targeting",
            "Does not provide diagnostics, jump-to-definition, or symbol reference tracking",
            "Java, COBOL, and JCL support is experimental and should be validated on each repository",
        ],
        expected_output_format="graphify-out/graph.json (nodes and links) and optional .graphify_analysis.json",
    ),
    "CodeGraphContext": AnalyzerCapability(
        name="CodeGraphContext",
        supported_languages={
            "python": "verified",
            "javascript": "verified",
            "typescript": "verified",
            "java": "verified",
            "c": "partial",
            "cpp": "partial",
            "go": "partial",
            "rust": "partial",
            "cobol": "unsupported",
            "jcl": "unsupported",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": False,
            "call_hierarchy": True,
            "entry_point_detection": True,
            "graph_generation": True,
            "community_detection": False,
        },
        scope="whole_repository",
        required_executables=[],
        required_packages=["codegraphcontext", "mcp"],
        known_limitations=[
            "Requires running MCP server process and LadybugDB/Neo4j database backend",
            "Whole-repository analysis is memory and resource intensive",
            "No verified support for COBOL or JCL",
        ],
        expected_output_format="codegraphcontext_graph.json, knowledge_graph.mmd, call_graph.mmd",
    ),
    "LSP": AnalyzerCapability(
        name="LSP",
        supported_languages={
            "python": "verified",
            "javascript": "verified",
            "typescript": "verified",
            "java": "verified",
            "c": "verified",
            "cpp": "verified",
            "cobol": "unsupported",
            "jcl": "unsupported",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": False,
            "diagnostics": True,
            "call_hierarchy": True,
            "entry_point_detection": False,
            "graph_generation": False,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=["pyright-langserver", "typescript-language-server", "clangd", "jdtls"],
        required_packages=[],
        known_limitations=[
            "Requires language server executable installed on the host system for each target language",
            "Does not construct whole-repository community clustering or high-level architecture graph",
            "COBOL/JCL LSP requires IBM Z Open Editor extension assets and a compatible Java runtime",
        ],
        expected_output_format="Language-specific symbol and call/reference edges merged into shared graph",
    ),
}

DEFAULT_LSP_SERVERS: Dict[str, str] = {
    "python": "pyright-langserver",
    "javascript": "typescript-language-server",
    "typescript": "typescript-language-server",
    "java": "jdtls",
    "c": "clangd",
    "cpp": "clangd",
    "cobol": "ibm-zopeneditor-cobol",
    "jcl": "ibm-zopeneditor-jcl",
}


class CapabilityRegistry:
    """Registry managing analyzer capabilities and runtime availability verification."""

    def __init__(self, custom_capabilities: Optional[Dict[str, AnalyzerCapability]] = None):
        self._capabilities: Dict[str, AnalyzerCapability] = dict(custom_capabilities or DEFAULT_CAPABILITIES)
        self._lsp_servers: Dict[str, str] = dict(DEFAULT_LSP_SERVERS)

    def register_lsp_server(self, language: str, executable: str) -> None:
        self._lsp_servers[language.casefold()] = executable

    def get_capabilities(self, analyzer_name: str) -> Optional[AnalyzerCapability]:
        return self._capabilities.get(analyzer_name)

    def supports_language(self, analyzer_name: str, language: str) -> str:
        cap = self.get_capabilities(analyzer_name)
        if not cap:
            return "unsupported"
        return cap.supported_languages.get(language.casefold(), "unsupported")

    def supports_operation(self, analyzer_name: str, operation: str) -> bool:
        cap = self.get_capabilities(analyzer_name)
        if not cap:
            return False
        return bool(cap.supported_operations.get(operation, False))

    def get_verified_languages(self, analyzer_name: str) -> List[str]:
        cap = self.get_capabilities(analyzer_name)
        if not cap:
            return []
        return [
            lang for lang, level in cap.supported_languages.items()
            if level == "verified"
        ]

    def _resolve_executable(self, name: str) -> Optional[str]:
        if name.startswith("ibm-zopeneditor-"):
            from .lsp_analyzer import _ibm_zopeneditor_config
            config = _ibm_zopeneditor_config(name.rsplit("-", 1)[-1])
            return config.command[0] if config else None
        if Path(name).is_file():
            return name
        found = shutil.which(name)
        if found:
            return found
        scripts_dir = Path(sys.executable).resolve().parent
        for suffix in ("", ".exe", ".cmd", ".bat"):
            candidate = scripts_dir / f"{name}{suffix}"
            if candidate.is_file():
                return str(candidate)
        return None

    def check_availability(
        self,
        analyzer_name: str,
        detected_languages: Optional[Mapping[str, Any]] = None,
        lsp_servers_override: Optional[Mapping[str, str]] = None,
    ) -> AnalyzerAvailability:
        """Verify whether an analyzer can actually run in the current environment."""
        if analyzer_name == "Graphify":
            scripts = Path(sys.executable).resolve().parent
            resolved = None
            for name in ("graphify.exe", "graphify"):
                candidate = scripts / name
                if candidate.is_file():
                    resolved = str(candidate)
                    break
            if not resolved:
                resolved = shutil.which("graphify")

            if resolved:
                return AnalyzerAvailability(
                    name="Graphify",
                    is_available=True,
                    reason=f"Graphify CLI is available at {resolved}",
                    details={"executable": resolved},
                )
            return AnalyzerAvailability(
                name="Graphify",
                is_available=False,
                reason="Graphify CLI is unavailable. 'graphifyy' package is not installed or not in PATH.",
            )

        if analyzer_name == "CodeGraphContext":
            missing_packages = [
                pkg for pkg in ("codegraphcontext", "mcp")
                if importlib.util.find_spec(pkg) is None
            ]
            if missing_packages:
                return AnalyzerAvailability(
                    name="CodeGraphContext",
                    is_available=False,
                    reason=f"CodeGraphContext is unavailable; missing packages: {', '.join(missing_packages)}",
                )
            return AnalyzerAvailability(
                name="CodeGraphContext",
                is_available=True,
                reason="CodeGraphContext package and MCP client dependencies are installed and available.",
            )

        if analyzer_name == "LSP":
            server_map = dict(self._lsp_servers)
            if lsp_servers_override:
                server_map.update({k.casefold(): v for k, v in lsp_servers_override.items()})

            available_servers: Dict[str, str] = {}
            missing_servers: Dict[str, str] = {}
            target_langs = list(detected_languages.keys()) if detected_languages else list(server_map.keys())

            for lang in target_langs:
                norm_lang = lang.casefold()
                executable = server_map.get(norm_lang)
                if not executable:
                    missing_servers[norm_lang] = "No language server registered"
                    continue
                resolved = self._resolve_executable(executable)
                if resolved:
                    available_servers[norm_lang] = resolved
                else:
                    missing_servers[norm_lang] = f"Executable '{executable}' not found"

            is_avail = bool(available_servers)
            reason = (
                f"LSP available for: {', '.join(available_servers.keys())}"
                if is_avail
                else f"No language servers available for target languages: {', '.join(missing_servers.keys())}"
            )
            return AnalyzerAvailability(
                name="LSP",
                is_available=is_avail,
                reason=reason,
                details={
                    "available_servers": available_servers,
                    "missing_servers": missing_servers,
                },
            )

        return AnalyzerAvailability(
            name=analyzer_name,
            is_available=False,
            reason=f"Unknown analyzer: {analyzer_name}",
        )

    def check_all_availabilities(
        self,
        detected_languages: Optional[Mapping[str, Any]] = None,
        lsp_servers_override: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, AnalyzerAvailability]:
        return {
            name: self.check_availability(name, detected_languages, lsp_servers_override)
            for name in self._capabilities
        }

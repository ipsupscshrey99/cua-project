"""Centralized capability registry for Graphify, CodeGraphContext (CGC), and LSP analyzers."""

import importlib.util
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .language_support import IBM_ZOPENEDITOR_LANGUAGES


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
    supported_relationship_types: List[str] = field(default_factory=list)
    fallback_analyzers: List[str] = field(default_factory=list)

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
            "supported_relationship_types": self.supported_relationship_types,
            "fallback_analyzers": self.fallback_analyzers,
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
            "pl1": "unsupported",
            "hlasm": "unsupported",
            "rexx": "unsupported",
            "rpg": "unsupported",
            "natural": "unsupported",
            "easytrieve": "unsupported",
            "fortran": "unsupported",
            "vb6": "unsupported",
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
            "pl1": "unsupported",
            "hlasm": "unsupported",
            "rexx": "unsupported",
            "rpg": "unsupported",
            "natural": "unsupported",
            "easytrieve": "unsupported",
            "fortran": "unsupported",
            "vb6": "unsupported",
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
            "cobol": "experimental",
            "jcl": "experimental",
            "pl1": "experimental",
            "hlasm": "experimental",
            "rexx": "experimental",
            "rpg": "unsupported",
            "natural": "unsupported",
            "easytrieve": "unsupported",
            "fortran": "partial",
            "vb6": "unsupported",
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
        required_executables=["pyright-langserver", "typescript-language-server", "clangd", "jdtls", "fortls"],
        required_packages=[],
        known_limitations=[
            "Requires language server executable installed on the host system for each target language",
            "Does not construct whole-repository community clustering or high-level architecture graph",
            "IBM z/OS language servers require IBM Z Open Editor extension assets and Java 21 or later",
        ],
        expected_output_format="Language-specific symbol and call/reference edges merged into shared graph",
        supported_relationship_types=["CALLS", "REFERENCES"],
        fallback_analyzers=["CodeGraphContext", "Graphify"],
    ),
    "SQLParser": AnalyzerCapability(
        name="SQLParser",
        supported_languages={
            "sql": "verified",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": True,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": True,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=[],
        required_packages=["sqlglot"],
        known_limitations=[
            "Uses sqlglot when installed; otherwise falls back to deterministic built-in SQL DDL/DML/CALL syntax extractor",
        ],
        expected_output_format="Normalized SQL table, view, procedure, call, and source_fact records",
        supported_relationship_types=["REFERENCES_TABLE", "DEPENDS_ON_VIEW", "CALLS", "DEFINES_OBJECT"],
        fallback_analyzers=["SQLRegexExtractor"],
    ),
    "ProLeapANTLR": AnalyzerCapability(
        name="ProLeapANTLR",
        supported_languages={"cobol": "partial"},
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": True,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": False,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=["java"],
        required_packages=["ProLeap COBOL parser 4.0.0"],
        known_limitations=[
            "Requires the optional Java runner built from legacy-antlr/pom.xml.",
            "Embedded SQL and CICS blocks are extracted as text by ProLeap, not semantically parsed there.",
        ],
        expected_output_format="ANTLR-derived COBOL program, data, CALL, and PERFORM source facts",
        supported_relationship_types=["CALLS", "PERFORMS", "INCLUDES"],
        fallback_analyzers=["LegacyDependencyResolver"],
    ),
    "MAPAJCLANTLR": AnalyzerCapability(
        name="MAPAJCLANTLR",
        supported_languages={"jcl": "partial"},
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": True,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": False,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=["java"],
        required_packages=["MAPA JCLParser.jar"],
        known_limitations=[
            "Requires MAPA's JCLParser.jar configured with MAPA_JCL_PARSER_JAR.",
            "The MAPA project describes the JCL analyzer as work in progress, not a validator.",
        ],
        expected_output_format="MAPA parser diagnostics and normalized JCL source facts",
        supported_relationship_types=["EXECUTES", "USES_PROC", "INCLUDES", "USES_DATASET"],
        fallback_analyzers=["LegacyDependencyResolver"],
    ),
    "LegacyDependencyResolver": AnalyzerCapability(
        name="LegacyDependencyResolver",
        supported_languages={
            "cobol": "partial",
            "jcl": "partial",
            "pl1": "partial",
            "hlasm": "partial",
            "rexx": "partial",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": True,
            "references": True,
            "call_relationships": True,
            "dependency_analysis": True,
            "diagnostics": True,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": True,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=[],
        required_packages=[],
        known_limitations=[
            "Syntax-derived extraction; not a full grammar or compiler-confirmed",
        ],
        expected_output_format="Normalized legacy cross-reference edges and source_facts",
        supported_relationship_types=[
            "INCLUDES", "CALLS", "PERFORMS", "EXECUTES", "USES_PROC",
            "USES_DATASET", "USES_CICS_RESOURCE", "REFERENCES_TABLE",
            "DEPENDS_ON_VIEW",
        ],
        fallback_analyzers=[],
    ),
    "RepositoryImportResolver": AnalyzerCapability(
        name="RepositoryImportResolver",
        supported_languages={
            "python": "verified",
            "java": "verified",
            "javascript": "verified",
            "typescript": "verified",
        },
        supported_operations={
            "symbol_extraction": False,
            "definitions": False,
            "references": True,
            "call_relationships": False,
            "dependency_analysis": True,
            "diagnostics": False,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": False,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=[],
        required_packages=[],
        known_limitations=["Extracts static imports only; does not parse function calls."],
        expected_output_format="Normalized static import references",
        supported_relationship_types=["IMPORTS"],
        fallback_analyzers=[],
    ),
    "ConfigAndDocExtractor": AnalyzerCapability(
        name="ConfigAndDocExtractor",
        supported_languages={
            "yaml": "verified",
            "json": "verified",
            "xml": "verified",
            "markdown": "verified",
            "text": "partial",
        },
        supported_operations={
            "symbol_extraction": True,
            "definitions": False,
            "references": True,
            "call_relationships": False,
            "dependency_analysis": True,
            "diagnostics": True,
            "call_hierarchy": False,
            "entry_point_detection": False,
            "graph_generation": True,
            "community_detection": False,
        },
        scope="file_level",
        required_executables=[],
        required_packages=["yaml"],
        known_limitations=[
            "Extracts structural configuration dependencies, file links, and key facts",
        ],
        expected_output_format="Normalized configuration/document dependency edges and source_facts",
        supported_relationship_types=["CONFIG_DEPENDS_ON", "REFERENCES_FILE", "LINKS_TO", "INCLUDES"],
        fallback_analyzers=[],
    ),
}

DEFAULT_LANGUAGE_ANALYZERS: Dict[str, str] = {
    "python": "RepositoryImportResolver",
    "java": "RepositoryImportResolver",
    "javascript": "RepositoryImportResolver",
    "typescript": "RepositoryImportResolver",
    "sql": "SQLParser",
    "cobol": "ProLeapANTLR",
    "jcl": "MAPAJCLANTLR",
    "pl1": "LegacyDependencyResolver",
    "hlasm": "LegacyDependencyResolver",
    "rexx": "LegacyDependencyResolver",
    "yaml": "ConfigAndDocExtractor",
    "json": "ConfigAndDocExtractor",
    "xml": "ConfigAndDocExtractor",
    "markdown": "ConfigAndDocExtractor",
    "text": "ConfigAndDocExtractor",
}


DEFAULT_LSP_SERVERS: Dict[str, str] = {
    "python": "pyright-langserver",
    "javascript": "typescript-language-server",
    "typescript": "typescript-language-server",
    "java": "jdtls",
    "c": "clangd",
    "cpp": "clangd",
    "fortran": "fortls",
    **{language: f"ibm-zopeneditor-{language}" for language in IBM_ZOPENEDITOR_LANGUAGES},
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

        if analyzer_name == "SQLParser":
            has_sqlglot = importlib.util.find_spec("sqlglot") is not None
            return AnalyzerAvailability(
                name="SQLParser",
                is_available=True,
                reason=(
                    "SQLGlot AST parser and built-in SQL extractor are available."
                    if has_sqlglot
                    else "Built-in deterministic SQL DDL/DML/CALL extractor active (optional 'sqlglot' package not installed)."
                ),
                details={"sqlglot_installed": has_sqlglot, "fallback": "SQLRegexExtractor"},
            )

        if analyzer_name in {"ProLeapANTLR", "MAPAJCLANTLR"}:
            from .antlr_engine import mapa_jcl_jar_path, proleap_jar_path

            jar = proleap_jar_path() if analyzer_name == "ProLeapANTLR" else mapa_jcl_jar_path()
            java = shutil.which("java")
            if not java:
                reason = "Java runtime was not found on PATH."
            elif not jar:
                env_name = (
                    "PROLEAP_ANALYZER_JAR"
                    if analyzer_name == "ProLeapANTLR" else "MAPA_JCL_PARSER_JAR"
                )
                reason = f"Parser JAR is unavailable; configure {env_name} or build its optional parser."
            else:
                return AnalyzerAvailability(
                    name=analyzer_name,
                    is_available=True,
                    reason=f"{analyzer_name} and Java runtime are available.",
                    details={"executable": java, "jar": str(jar)},
                )
            return AnalyzerAvailability(
                name=analyzer_name,
                is_available=False,
                reason=reason,
                details={"java_available": bool(java), "jar": str(jar) if jar else None},
            )

        if analyzer_name == "LegacyDependencyResolver":
            return AnalyzerAvailability(
                name="LegacyDependencyResolver",
                is_available=True,
                reason="Built-in syntax resolvers available for COBOL, JCL, PL/I, HLASM, and REXX.",
            )

        if analyzer_name == "ConfigAndDocExtractor":
            has_yaml = importlib.util.find_spec("yaml") is not None
            return AnalyzerAvailability(
                name="ConfigAndDocExtractor",
                is_available=True,
                reason="Built-in extractors available for YAML, JSON, XML, and Markdown.",
                details={"pyyaml_installed": has_yaml},
            )

        if analyzer_name == "RepositoryImportResolver":
            return AnalyzerAvailability(
                name=analyzer_name,
                is_available=True,
                reason="Built-in static import resolver is available.",
            )

        return AnalyzerAvailability(
            name=analyzer_name,
            is_available=False,
            reason=f"Unknown analyzer: {analyzer_name}",
        )

    def get_parser_for_language(self, language: Optional[str]) -> Tuple[str, str, str]:
        """Return (analyzer_name, parser_label, support_level) for a classified language."""
        if not language or language == "unknown":
            return "unknown", "unsupported", "unknown"
        lang = language.casefold()
        analyzer_name = DEFAULT_LANGUAGE_ANALYZERS.get(lang)
        if analyzer_name is None:
            return "unsupported", f"no extractor registered for {lang}", "unsupported"
        preferred = self.get_capabilities(analyzer_name)
        if preferred is None:
            return "unsupported", f"no capability registered for {lang}", "unsupported"
        candidates = [analyzer_name] + preferred.fallback_analyzers
        preferred_unavailable = None
        for candidate_name in candidates:
            capability = self.get_capabilities(candidate_name)
            support_level = self.supports_language(candidate_name, lang)
            if capability is None or support_level == "unsupported":
                continue
            availability = self.check_availability(candidate_name)
            if not availability.is_available:
                if candidate_name == analyzer_name:
                    preferred_unavailable = availability.reason
                continue
            if lang == "text":
                return candidate_name, "not applicable", "skipped"
            if candidate_name == "SQLParser":
                label = (
                    "SQLGlot AST parser"
                    if availability.details.get("sqlglot_installed")
                    else "SQL syntax extractor"
                )
            elif candidate_name in {"LegacyDependencyResolver", "ProLeapANTLR", "MAPAJCLANTLR"}:
                label = (
                    "ProLeap/ANTLR4 parser" if candidate_name == "ProLeapANTLR"
                    else "MAPA JCL/ANTLR parser" if candidate_name == "MAPAJCLANTLR"
                    else f"{lang.upper()} syntax extractor"
                )
            elif candidate_name == "RepositoryImportResolver":
                label = "static import resolver"
            else:
                label = f"{lang.upper()} structured extractor"
            if candidate_name != analyzer_name and preferred_unavailable:
                label = f"{label} fallback ({preferred_unavailable})"
            return candidate_name, label, support_level
        reason = preferred_unavailable or f"No available parser capability is registered for {lang}."
        return analyzer_name, f"parser unavailable: {reason}", "unsupported"

    def check_all_availabilities(
        self,
        detected_languages: Optional[Mapping[str, Any]] = None,
        lsp_servers_override: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, AnalyzerAvailability]:
        return {
            name: self.check_availability(name, detected_languages, lsp_servers_override)
            for name in self._capabilities
        }


def resolve_language_parser(language: Optional[str]) -> Tuple[str, str, str]:
    """Centralized helper returning (analyzer_name, parser_label, support_level)."""
    return CapabilityRegistry().get_parser_for_language(language)

"""Dedicated Analyzer Routing Engine for selective and policy-based analyzer dispatch."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set

from .capability_registry import CapabilityRegistry
from .language_detector import DetectionReport
from .language_support import LEGACY_LANGUAGE_EXTENSIONS


class RoutingPolicy:
    SELECTIVE = "selective"
    HYBRID = "hybrid"
    LSP_PREFERRED = "lsp_preferred"
    GRAPHIFY_ONLY = "graphify_only"

    ALL_POLICIES = {SELECTIVE, HYBRID, LSP_PREFERRED, GRAPHIFY_ONLY}


DEFAULT_REQUIRED_CAPABILITIES = [
    "graph_generation",
    "call_relationships",
    "symbol_extraction",
]


@dataclass
class RoutingPlan:
    repository: str
    policy: str
    detected_languages: Dict[str, Any]
    required_capabilities: List[str]
    available_analyzers: Dict[str, Any]
    selected_analyzers: List[str]
    reasons: Dict[str, str]
    scopes: Dict[str, Dict[str, Any]]
    skipped_analyzers: Dict[str, str]
    unavailable_analyzers: Dict[str, str]
    unsupported_capabilities: List[Dict[str, Any]]
    expected_outputs: List[str]
    limitations: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repository": self.repository,
            "policy": self.policy,
            "detected_languages": self.detected_languages,
            "required_capabilities": self.required_capabilities,
            "available_analyzers": self.available_analyzers,
            "selected_analyzers": self.selected_analyzers,
            "reasons": self.reasons,
            "scopes": self.scopes,
            "skipped_analyzers": self.skipped_analyzers,
            "unavailable_analyzers": self.unavailable_analyzers,
            "unsupported_capabilities": self.unsupported_capabilities,
            "expected_outputs": self.expected_outputs,
            "limitations": self.limitations,
        }


def create_routing_plan(
    repository_root: Path,
    detection_report: DetectionReport,
    registry: Optional[CapabilityRegistry] = None,
    policy: str = RoutingPolicy.SELECTIVE,
    required_capabilities: Optional[List[str]] = None,
    lsp_enabled: bool = True,
    lsp_servers: Optional[Mapping[str, str]] = None,
    database: str = "ladybugdb",
) -> RoutingPlan:
    """Generate a structured routing plan determining which analyzers to invoke."""
    reg = registry or CapabilityRegistry()
    norm_policy = policy.casefold().strip() if policy else RoutingPolicy.SELECTIVE
    if norm_policy not in RoutingPolicy.ALL_POLICIES:
        norm_policy = RoutingPolicy.SELECTIVE

    req_caps = list(required_capabilities or DEFAULT_REQUIRED_CAPABILITIES)
    if lsp_enabled and "diagnostics" not in req_caps:
        req_caps.append("diagnostics")

    detected_langs = dict(detection_report.languages)
    availabilities = reg.check_all_availabilities(detected_langs, lsp_servers)

    available_map = {
        name: avail.to_dict()
        for name, avail in availabilities.items()
        if avail.is_available
    }
    unavailable_map = {
        name: avail.reason
        for name, avail in availabilities.items()
        if not avail.is_available
    }

    selected_analyzers: List[str] = []
    reasons: Dict[str, str] = {}
    scopes: Dict[str, Dict[str, Any]] = {}
    skipped_analyzers: Dict[str, str] = {}
    unsupported_capabilities: List[Dict[str, Any]] = []
    expected_outputs: List[str] = []
    limitations: List[str] = []

    # Flag legacy languages
    legacy_langs = [lang for lang in detected_langs if lang in LEGACY_LANGUAGE_EXTENSIONS]
    lsp_languages = set(availabilities["LSP"].details.get("available_servers", {}))
    for lang in legacy_langs:
        info = detected_langs[lang]
        lsp_supported = lang in lsp_languages
        if lang == "cobol":
            unsupported_capabilities.append({
                "language": "cobol",
                "file_count": info.file_count,
                "unsupported": ["graph_generation", "symbol_extraction"] + ([] if lsp_supported else ["lsp"]),
                "reason": "IBM Z Open Editor LSP is available." if lsp_supported else "Install IBM Z Open Editor and Java 21 to enable COBOL LSP.",
            })
            limitations.append(
                f"COBOL detected ({info.file_count} files): graph-generation analyzers do not model COBOL."
            )
        elif lang == "jcl":
            unsupported_capabilities.append({
                "language": "jcl",
                "file_count": info.file_count,
                "unsupported": ["graph_generation", "job_semantics", "symbol_extraction"] + ([] if lsp_supported else ["lsp"]),
                "reason": "IBM Z Open Editor LSP is available." if lsp_supported else "Install IBM Z Open Editor and Java 21 to enable JCL LSP.",
            })
            limitations.append(
                f"JCL detected ({info.file_count} files): job execution semantics are not modeled in the shared graph."
            )
        else:
            unsupported_capabilities.append({
                "language": lang,
                "file_count": info.file_count,
                "unsupported": ["graph_generation"] + ([] if lsp_supported else ["lsp"]),
                "reason": (
                    "A language server is available; whole-repository graph semantics are not registered."
                    if lsp_supported else
                    "No language server is registered for this language."
                ),
            })
            if not lsp_supported:
                limitations.append(
                    f"{lang} detected ({info.file_count} files): no language server is configured."
                )

    active_langs = [lang for lang in detected_langs if lang not in LEGACY_LANGUAGE_EXTENSIONS]

    if norm_policy == RoutingPolicy.GRAPHIFY_ONLY:
        if availabilities["Graphify"].is_available:
            selected_analyzers.append("Graphify")
            reasons["Graphify"] = (
                "Explicit Graphify-only recovery route selected to generate artifacts "
                "without CodeGraphContext indexing."
            )
            scopes["Graphify"] = {"languages": active_langs, "scope": "whole_repository"}
            expected_outputs.append("graphify-out/graph.json")
            if any(reg.supports_language("Graphify", language) == "experimental" for language in active_langs):
                limitations.append(
                    "Graphify is running on experimental language support; inspect graph coverage before relying on it."
                )
        else:
            skipped_analyzers["Graphify"] = availabilities["Graphify"].reason
        skipped_analyzers["CodeGraphContext"] = (
            "Skipped by the explicit Graphify-only policy."
        )
        skipped_analyzers["LSP"] = "Skipped by the explicit Graphify-only policy."
        return RoutingPlan(
            repository=str(repository_root),
            policy=norm_policy,
            detected_languages=detection_report.to_dict(),
            required_capabilities=req_caps,
            available_analyzers=available_map,
            selected_analyzers=selected_analyzers,
            reasons=reasons,
            scopes=scopes,
            skipped_analyzers=skipped_analyzers,
            unavailable_analyzers=unavailable_map,
            unsupported_capabilities=unsupported_capabilities,
            expected_outputs=expected_outputs,
            limitations=limitations,
        )

    if not active_langs and not legacy_langs:
        if norm_policy == RoutingPolicy.HYBRID:
            if availabilities["Graphify"].is_available:
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = "Hybrid policy explicitly requests combined multi-perspective analysis."
                scopes["Graphify"] = {"languages": [], "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
            if availabilities["CodeGraphContext"].is_available:
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = "Hybrid policy explicitly requests combined multi-perspective analysis."
                scopes["CodeGraphContext"] = {"languages": [], "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
            if lsp_enabled and availabilities["LSP"].is_available:
                selected_analyzers.append("LSP")
                reasons["LSP"] = "LSP enabled for symbol definitions and diagnostics."
                scopes["LSP"] = {"languages": [], "scope": "file_level"}

            return RoutingPlan(
                repository=str(repository_root),
                policy=norm_policy,
                detected_languages=detection_report.to_dict(),
                required_capabilities=req_caps,
                available_analyzers=available_map,
                selected_analyzers=selected_analyzers,
                reasons=reasons,
                scopes=scopes,
                skipped_analyzers={},
                unavailable_analyzers=unavailable_map,
                unsupported_capabilities=[],
                expected_outputs=expected_outputs,
                limitations=["No source files detected; executing available analyzers under hybrid policy."],
            )

        limitations.append("No recognized source code files found in repository.")
        return RoutingPlan(
            repository=str(repository_root),
            policy=norm_policy,
            detected_languages=detection_report.to_dict(),
            required_capabilities=req_caps,
            available_analyzers=available_map,
            selected_analyzers=[],
            reasons={},
            scopes={},
            skipped_analyzers={
                name: "No source code languages detected"
                for name in ("Graphify", "CodeGraphContext", "LSP")
            },
            unavailable_analyzers=unavailable_map,
            unsupported_capabilities=unsupported_capabilities,
            expected_outputs=[],
            limitations=limitations,
        )

    # -------------------------------------------------------------
    # Policy: HYBRID
    # -------------------------------------------------------------
    if norm_policy == RoutingPolicy.HYBRID:
        # Run combined analyzers if available
        if availabilities["Graphify"].is_available and any(
            reg.supports_language("Graphify", l) in ("verified", "experimental") for l in active_langs
        ):
            selected_analyzers.append("Graphify")
            reasons["Graphify"] = "Hybrid policy explicitly requests combined multi-perspective analysis."
            scopes["Graphify"] = {"languages": active_langs, "scope": "whole_repository"}
            expected_outputs.append("graphify-out/graph.json")
        elif not availabilities["Graphify"].is_available:
            skipped_analyzers["Graphify"] = availabilities["Graphify"].reason

        if availabilities["CodeGraphContext"].is_available and any(
            reg.supports_language("CodeGraphContext", l) in ("verified", "partial") for l in active_langs
        ):
            selected_analyzers.append("CodeGraphContext")
            reasons["CodeGraphContext"] = "Hybrid policy explicitly requests combined multi-perspective analysis."
            scopes["CodeGraphContext"] = {"languages": active_langs, "scope": "whole_repository"}
            expected_outputs.append("codegraphcontext_graph.json")
        elif not availabilities["CodeGraphContext"].is_available:
            skipped_analyzers["CodeGraphContext"] = availabilities["CodeGraphContext"].reason

        if (lsp_enabled or "diagnostics" in req_caps) and availabilities["LSP"].is_available:
            selected_analyzers.append("LSP")
            reasons["LSP"] = "LSP enabled for symbol definitions, references, and diagnostics."
            scopes["LSP"] = {"languages": list(detected_langs), "scope": "file_level"}
        else:
            skipped_analyzers["LSP"] = (
                availabilities["LSP"].reason if not availabilities["LSP"].is_available
                else "LSP analysis not enabled or not required"
            )

    # -------------------------------------------------------------
    # Policy: LSP_PREFERRED
    # -------------------------------------------------------------
    elif norm_policy == RoutingPolicy.LSP_PREFERRED:
        if availabilities["LSP"].is_available:
            selected_analyzers.append("LSP")
            reasons["LSP"] = "Preferred policy: utilizing verified LSP capabilities for symbol and reference resolution."
            scopes["LSP"] = {"languages": list(detected_langs), "scope": "file_level"}
        else:
            skipped_analyzers["LSP"] = availabilities["LSP"].reason

        # LSP does not do whole-repository graph generation; select Graphify or CGC to cover missing graph_generation
        if "graph_generation" in req_caps:
            if availabilities["Graphify"].is_available and any(
                reg.supports_language("Graphify", l) == "verified" for l in active_langs
            ):
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = "Selected to provide whole-repository graph generation not supported by LSP."
                scopes["Graphify"] = {"languages": active_langs, "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
                skipped_analyzers["CodeGraphContext"] = "Graphify selected for whole-repo graph; CodeGraphContext not required."
            elif availabilities["CodeGraphContext"].is_available:
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = "Selected to provide whole-repository graph generation not supported by LSP."
                scopes["CodeGraphContext"] = {"languages": active_langs, "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
                if "Graphify" not in skipped_analyzers:
                    skipped_analyzers["Graphify"] = "CodeGraphContext selected for graph generation."

    # -------------------------------------------------------------
    # Policy: SELECTIVE (Default)
    # -------------------------------------------------------------
    else:  # SELECTIVE
        # Determine language requirements
        has_java = "java" in active_langs
        has_python_or_js_ts = any(l in active_langs for l in ("python", "javascript", "typescript"))

        # Legacy-only repositories should use only analyzers registered for those languages.
        if legacy_langs and not active_langs:
            graphify_languages = [
                language for language in legacy_langs
                if reg.supports_language("Graphify", language) == "verified"
            ]
            cgc_languages = [
                language for language in legacy_langs
                if reg.supports_language("CodeGraphContext", language) in ("verified", "partial")
            ]
            if availabilities["Graphify"].is_available and graphify_languages:
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = "Selected for legacy languages with experimental Graphify support."
                scopes["Graphify"] = {"languages": graphify_languages, "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
            elif availabilities["CodeGraphContext"].is_available and cgc_languages:
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = "Selected for legacy languages supported by CodeGraphContext."
                scopes["CodeGraphContext"] = {"languages": cgc_languages, "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
            else:
                skipped_analyzers["Graphify"] = (
                    "No detected legacy language has verified whole-repository Graphify support; "
                    "use its registered language-specific analyzer."
                )
                skipped_analyzers["CodeGraphContext"] = (
                    "No detected legacy language has registered CodeGraphContext support."
                )

        # Case 1: Pure Java repository
        elif has_java and not has_python_or_js_ts:
            if availabilities["CodeGraphContext"].is_available:
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = "CodeGraphContext provides verified whole-repository analysis for Java."
                scopes["CodeGraphContext"] = {"languages": ["java"], "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
            elif (
                availabilities["Graphify"].is_available
                and reg.supports_language("Graphify", "java") != "unsupported"
            ):
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = (
                    "CodeGraphContext is unavailable; Graphify provides a compatible "
                    "experimental Java fallback."
                )
                scopes["Graphify"] = {"languages": ["java"], "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
                limitations.append(
                    "Graphify Java support is experimental; validate symbol and relationship coverage."
                )
            else:
                unavailable_map["CodeGraphContext"] = availabilities["CodeGraphContext"].reason

            if "Graphify" not in selected_analyzers:
                skipped_analyzers["Graphify"] = (
                    "Graphify has no verified support for Java and is unavailable as a fallback."
                )
            skipped_analyzers["LSP"] = "Not required by the selected routing policy."

        # Case 2: Mixed Python/JS/TS + Java repository
        elif has_java and has_python_or_js_ts:
            # CodeGraphContext supports both Java and Python/JS/TS
            if availabilities["CodeGraphContext"].is_available:
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = (
                    "Covers both Java and other repository languages in a single verified run, "
                    "avoiding duplicate whole-repository analysis."
                )
                scopes["CodeGraphContext"] = {"languages": active_langs, "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
                skipped_analyzers["Graphify"] = (
                    "Not required by the selective policy; CodeGraphContext covers the full multi-language scope."
                )
            elif availabilities["Graphify"].is_available:
                # Graphify for Python/JS/TS, but Java is unanalyzable
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = "Graphify satisfies Python/JavaScript/TypeScript analysis."
                scopes["Graphify"] = {"languages": [l for l in active_langs if l != "java"], "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
                unsupported_capabilities.append({
                    "language": "java",
                    "reason": "CodeGraphContext is unavailable and Graphify does not support Java.",
                })
            skipped_analyzers["LSP"] = "No additional required capability requested."

        # Case 3: Python, JavaScript, TypeScript, or other standard languages
        else:
            if availabilities["Graphify"].is_available and any(
                reg.supports_language("Graphify", l) == "verified" for l in active_langs
            ):
                selected_analyzers.append("Graphify")
                reasons["Graphify"] = (
                    "Minimum suitable analyzer satisfying graph generation, call relationships, "
                    "and symbol extraction for detected languages under selective policy."
                )
                scopes["Graphify"] = {"languages": active_langs, "scope": "whole_repository"}
                expected_outputs.append("graphify-out/graph.json")
                skipped_analyzers["CodeGraphContext"] = (
                    "Not required by the selected routing policy; Graphify already satisfies the required capabilities."
                )
            elif availabilities["CodeGraphContext"].is_available and any(
                reg.supports_language("CodeGraphContext", l) in ("verified", "partial")
                for l in active_langs
            ):
                selected_analyzers.append("CodeGraphContext")
                reasons["CodeGraphContext"] = (
                    "Graphify is unavailable; CodeGraphContext satisfies the required capabilities."
                )
                scopes["CodeGraphContext"] = {"languages": active_langs, "scope": "whole_repository"}
                expected_outputs.append("codegraphcontext_graph.json")
                skipped_analyzers["Graphify"] = availabilities["Graphify"].reason
            else:
                skipped_analyzers["Graphify"] = availabilities["Graphify"].reason
                skipped_analyzers["CodeGraphContext"] = (
                    "Detected languages are handled by dedicated extractors; CodeGraphContext not required."
                    if availabilities["CodeGraphContext"].is_available
                    else availabilities["CodeGraphContext"].reason
                )

            # Check if LSP is specifically required for diagnostics or explicitly requested
            if (lsp_enabled or "diagnostics" in req_caps) and availabilities["LSP"].is_available:
                selected_analyzers.append("LSP")
                reasons["LSP"] = "Provides additional required capability: diagnostics and language server verification."
                scopes["LSP"] = {"languages": list(detected_langs), "scope": "file_level"}
            else:
                skipped_analyzers["LSP"] = (
                    availabilities["LSP"].reason if (lsp_enabled or "diagnostics" in req_caps)
                    else "No additional required capability requested."
                )

    # Clean up skipped map so selected analyzers are not in skipped
    if lsp_enabled and detected_langs and norm_policy != RoutingPolicy.GRAPHIFY_ONLY:
        if "LSP" not in selected_analyzers:
            selected_analyzers.append("LSP")
        reasons["LSP"] = (
            "LSP was enabled for this analysis; installed servers will run and missing "
            "or unsupported language servers will be reported."
        )
        scopes["LSP"] = {"languages": list(detected_langs), "scope": "file_level"}

    for sel in selected_analyzers:
        skipped_analyzers.pop(sel, None)

    return RoutingPlan(
        repository=str(repository_root),
        policy=norm_policy,
        detected_languages=detection_report.to_dict(),
        required_capabilities=req_caps,
        available_analyzers=available_map,
        selected_analyzers=selected_analyzers,
        reasons=reasons,
        scopes=scopes,
        skipped_analyzers=skipped_analyzers,
        unavailable_analyzers=unavailable_map,
        unsupported_capabilities=unsupported_capabilities,
        expected_outputs=expected_outputs,
        limitations=limitations,
    )

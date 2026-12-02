"""Analyze local or GitHub repositories with the CodeGraphContext MCP tools."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from src.codegraph_client import analyze_repository
from src.language_detector import detect_repository_languages
from src.capability_registry import CapabilityRegistry
from src.routing_engine import RoutingPolicy, create_routing_plan
from src.repository_discovery import discover_repository, resolve_scope
from src.selective_analysis import run_scoped_analysis


@dataclass(frozen=True)
class GitHubRepository:
    clone_url: str
    name: str
    branch: Optional[str]


def _parse_lsp_server(value: str) -> tuple[str, str]:
    language, separator, executable = value.partition("=")
    if not separator or not language.strip() or not executable.strip():
        raise argparse.ArgumentTypeError("Expected LANGUAGE=EXECUTABLE")
    return language.strip().casefold(), executable.strip()


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Timeout must be a positive number") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("Timeout must be a positive number")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Timeout must be a positive whole number of seconds") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("Timeout must be a positive whole number of seconds")
    return parsed


def parse_github_url(value: str, branch_override: Optional[str] = None) -> GitHubRepository:
    """Parse a GitHub repository URL, including optional /tree/<branch> links."""
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "github.com",
        "www.github.com",
    }:
        raise ValueError("Expected an HTTPS GitHub repository URL")
    if parsed.username or parsed.password or parsed.port not in (None, 443, 80):
        raise ValueError("GitHub URLs must not include credentials or a custom port")

    segments = [unquote(part) for part in parsed.path.strip("/").split("/") if part]
    if len(segments) < 2:
        raise ValueError("GitHub URL must include an owner and repository name")

    owner, repository = segments[:2]
    if repository.endswith(".git"):
        repository = repository[:-4]
    if (
        not re.fullmatch(r"[A-Za-z0-9_.-]+", owner)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", repository)
        or owner in {".", ".."}
        or repository in {".", ".."}
    ):
        raise ValueError("GitHub URL contains an invalid owner or repository name")

    branch = branch_override
    if branch is None:
        if len(segments) >= 4 and segments[2] == "tree":
            branch = "/".join(segments[3:])
        else:
            branch = parse_qs(parsed.query).get("ref", [None])[0]
    if branch is not None and (not branch.strip() or branch.startswith("-")):
        raise ValueError("Branch name is invalid")

    return GitHubRepository(
        clone_url=f"https://github.com/{owner}/{repository}.git",
        name=repository,
        branch=branch,
    )


def clone_github_repository(source: GitHubRepository, destination_root: Path) -> Path:
    """Shallow-clone a GitHub repository with the installed Git executable."""
    git = shutil.which("git")
    if not git:
        raise RuntimeError("Git is required to analyze a GitHub URL; install Git and retry")

    destination = destination_root / source.name
    # Configure this in the clone before checkout. On Windows, Git otherwise
    # rejects long Java/Gradle source paths even when the repository fetch succeeds.
    command = [git, "clone", "-c", "core.longpaths=true", "--depth", "1", "--quiet"]
    if source.branch:
        command.extend(("--branch", source.branch))
    command.extend((source.clone_url, str(destination)))

    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Git clone timed out after 10 minutes") from error

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"Git clone failed: {detail[-2000:] or 'unknown Git error'}")
    if not destination.is_dir():
        raise RuntimeError("Git clone completed without creating the repository folder")
    return destination


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Index a repository and generate code-understanding artifacts."
    )
    parser.add_argument(
        "repository",
        nargs="?",
        help="Path to a local repository folder or an HTTPS GitHub repository URL",
    )
    parser.add_argument(
        "--scope",
        help="Repository-relative folder or source file to analyze; without it, only lightweight discovery runs",
    )
    parser.add_argument(
        "--branch", help="Branch to clone (also inferred from GitHub /tree/<branch> URLs)"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Artifact directory (defaults to ./artifacts/<repository-name>)",
    )
    parser.add_argument(
        "--database",
        default=os.environ.get("CGC_RUNTIME_DB_TYPE", "ladybugdb"),
        help="CodeGraphContext database backend (default: configured backend or ladybugdb)",
    )
    parser.add_argument(
        "--max-edges", type=int, default=2000, help="Maximum graph edges to export"
    )
    parser.add_argument(
        "--visualize",
        action="store_true",
        help="Open the generated artifact index in your default browser",
    )
    lsp_group = parser.add_mutually_exclusive_group()
    lsp_group.add_argument(
        "--lsp",
        action="store_true",
        dest="lsp",
        help="Enable language-server analysis (enabled by default)",
    )
    lsp_group.add_argument(
        "--no-lsp",
        action="store_false",
        dest="lsp",
        help="Disable language-server analysis",
    )
    parser.set_defaults(lsp=True)
    parser.add_argument(
        "--lsp-server",
        action="append",
        type=_parse_lsp_server,
        metavar="LANGUAGE=EXECUTABLE",
        help="Override a registered language server executable; may be repeated",
    )
    parser.add_argument(
        "--lsp-timeout",
        type=_positive_float,
        default=30.0,
        help="Timeout in seconds for individual LSP requests (default: 30)",
    )
    parser.add_argument(
        "--cgc-timeout",
        type=_positive_int,
        default=7200,
        help="Maximum seconds to wait for CodeGraphContext indexing (default: 7200)",
    )
    parser.add_argument(
        "--show-languages",
        action="store_true",
        help="Detect and display languages present in the repository",
    )
    parser.add_argument(
        "--show-routing",
        action="store_true",
        help="Display the analyzer capability assessment and planned routing decision",
    )
    parser.add_argument(
        "--routing-policy",
        choices=["selective", "hybrid", "lsp_preferred", "graphify_only"],
        default="selective",
        help="Analyzer routing policy: selective (default), hybrid, or lsp_preferred",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate routing preview and manifest without executing expensive repository analyzers",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="Start the local browser-based selective analysis application",
    )
    parser.add_argument("--host", default="127.0.0.1", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8765, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.web:
        from src.web_app import start_server

        try:
            start_server(args.host, args.port)
        except (OSError, ValueError) as error:
            print(f"Could not start the browser application: {error}", file=sys.stderr)
            return 1
        return 0
    if not args.repository:
        print("Provide a repository path/URL, or use --web to start the browser application.", file=sys.stderr)
        return 2
    source = args.repository
    local_repository = Path(source).expanduser()
    github_source = None
    source_url = None
    source_branch = None

    if not local_repository.exists():
        try:
            github_source = parse_github_url(source, args.branch)
        except ValueError as error:
            print(f"Invalid repository input: {error}", file=sys.stderr)
            return 2
        source_url = source
        source_branch = github_source.branch
    elif args.branch:
        print("--branch can only be used with a GitHub URL", file=sys.stderr)
        return 2

    repository_name = github_source.name if github_source else local_repository.resolve().name
    default_output_dir = Path(__file__).resolve().parent / "artifacts" / repository_name
    # Handle GitHub repository cloning if required
    clone_context = tempfile.TemporaryDirectory(prefix="code-understanding-clone-") if github_source else None
    try:
        if github_source:
            repository = clone_github_repository(github_source, Path(clone_context.name))
        else:
            repository = local_repository.resolve()

        print(f"Repository: {repository_name}\n")

        if not args.scope:
            discovery = discover_repository(repository)
            print("[1] Lightweight repository discovery (analysis not started)")
            print(f"    Files inventoried: {discovery.files_seen}")
            print(f"    Detected languages: {', '.join(f'{name} ({count})' for name, count in discovery.languages.items()) or 'None'}")
            print("    Candidate modules:")
            for module in discovery.modules[:60]:
                markers = f" [{', '.join(module['markers'])}]" if module["markers"] else ""
                print(f"      {module['path']}{markers}")
            if discovery.truncated:
                print("    Discovery stopped at the configured file-count limit.")
            print("\nNo analyzer was run. Select a module with --scope PATH or start the UI with --web.")
            return 0

        scope = resolve_scope(repository, args.scope)
        print(f"Selected scope: {scope.relative_to(repository).as_posix()}")
        print("\n[1] Detecting languages inside the selected scope...")
        detection = detect_repository_languages(scope)
        if detection.languages:
            for lang_name, info in sorted(detection.languages.items()):
                print(f"    {lang_name.capitalize()}: detected ({info.file_count} files)")
        else:
            print("    None detected")
        if detection.unknown_files:
            print(f"    Unknown/Unclassified: {len(detection.unknown_files)} files")

        if args.show_languages and not args.show_routing and not args.dry_run:
            return 0

        # Step 2: Capability Assessment
        print("\n[2] Checking analyzer capabilities...")
        registry = CapabilityRegistry()
        availabilities = registry.check_all_availabilities(
            detection.languages, dict(args.lsp_server or [])
        )
        for name in ("Graphify", "CodeGraphContext", "LSP"):
            avail = availabilities.get(name)
            if avail and avail.is_available:
                print(f"    {name}: available")
            else:
                reason = avail.reason if avail else "unknown"
                print(f"    {name}: unavailable ({reason})")

        # Step 3: Routing Decision
        print("\n[3] Routing decision...")
        plan = create_routing_plan(
            repository_root=scope,
            detection_report=detection,
            registry=registry,
            policy=args.routing_policy,
            lsp_enabled=args.lsp,
            lsp_servers=dict(args.lsp_server or []),
            database=args.database,
        )

        if plan.selected_analyzers:
            for tool in plan.selected_analyzers:
                print(f"    Selected: {tool}")
                print(f"    Reason: {plan.reasons.get(tool, 'Selected by routing policy')}\n")
        else:
            print("    Selected: None (no analyzer available or suitable for detected languages)\n")

        for tool, reason in sorted(plan.skipped_analyzers.items()):
            print(f"    Skipped: {tool}")
            print(f"    Reason: {reason}\n")

        for lim in plan.limitations:
            print(f"    Limitation: {lim}")

        if args.dry_run or args.show_routing:
            if args.dry_run:
                analyze_repository(
                    repository=scope,
                    output_dir=args.output_dir or default_output_dir,
                    database=args.database,
                    max_edges=args.max_edges,
                    source_url=source_url,
                    source_branch=source_branch,
                    lsp_enabled=args.lsp,
                    lsp_servers=dict(args.lsp_server or []),
                    lsp_timeout=args.lsp_timeout,
                    cgc_timeout=args.cgc_timeout,
                    routing_policy=args.routing_policy,
                    dry_run=True,
                    routing_plan=plan,
                )
                print(f"\nRouting preview generated: {(args.output_dir or default_output_dir) / 'analysis_manifest.json'}")
            return 0

        # Step 4: Executing Selected Analyzers
        print("\n[4] Executing selected analyzers...")
        scope_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", scope.relative_to(repository).as_posix()).strip(".-") or "root"
        output_dir = args.output_dir or (default_output_dir / scope_slug)
        result = run_scoped_analysis(
            repository_root=repository,
            scope=scope,
            output_dir=output_dir,
            routing_policy=args.routing_policy,
            lsp_enabled=args.lsp,
            lsp_servers=dict(args.lsp_server or []),
            lsp_timeout=args.lsp_timeout,
            cgc_timeout=args.cgc_timeout,
            progress=lambda stage, state, details: (
                print(f"    {stage}: {state}" + (f" ({details.get('tool')})" if details.get("tool") else ""))
            ),
        )

    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"Code understanding failed: {error}", file=sys.stderr)
        return 1
    finally:
        if clone_context:
            clone_context.cleanup()

    # Step 5: Verify the scoped artifact set.
    print("\n[5] Generating shared graph...")
    successful = result["manifest"].get("selected_tools", [])
    failures = result["manifest"].get("tool_errors", {})
    print("\nFinal summary:")
    print(f"    Selected analyzers: {', '.join(plan.selected_analyzers) or 'None'}")
    print(f"    Successfully executed: {', '.join(successful) or 'None'}")
    print(f"    Failed: {', '.join(failures) or 'None'}")
    print(f"    Skipped: {', '.join(plan.skipped_analyzers.keys()) or 'None'}")
    print(f"    Output: {output_dir.resolve()}\n")

    if failures:
        print("Analysis completed with tool errors; inspect merge_report.json and CGC_REPORT.md.", file=sys.stderr)
    if result["status"] in {"failed", "partial"}:
        return 1

    if args.visualize:
        index_path = output_dir.resolve() / "index.html"
        if not index_path.is_file():
            print(f"Visualization index was not generated: {index_path}", file=sys.stderr)
            return 1
        print(f"Opening visualizations from: {index_path}")
        webbrowser.open(index_path.as_uri(), new=2)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

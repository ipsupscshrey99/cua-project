"""Analyze local or GitHub repositories with the CodeGraphContext MCP tools."""

import argparse
import json
import os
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
    if not owner or not repository or repository in {".", ".."}:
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
    command = [git, "clone", "--depth", "1", "--quiet"]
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
        help="Path to a local repository folder or an HTTPS GitHub repository URL",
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
    parser.add_argument(
        "--lsp",
        action="store_true",
        help="Enable optional language-server analysis before shared-graph merging",
    )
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
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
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
    output_dir = args.output_dir or Path(__file__).resolve().parent / "artifacts" / repository_name

    try:
        if github_source:
            with tempfile.TemporaryDirectory(prefix="code-understanding-clone-") as clone_root:
                repository = clone_github_repository(github_source, Path(clone_root))
                artifacts = analyze_repository(
                    repository=repository,
                    output_dir=output_dir,
                    database=args.database,
                    max_edges=args.max_edges,
                    source_url=source_url,
                    source_branch=source_branch,
                    lsp_enabled=args.lsp,
                    lsp_servers=dict(args.lsp_server or []),
                    lsp_timeout=args.lsp_timeout,
                )
        else:
            repository = local_repository.resolve()
            artifacts = analyze_repository(
                repository=repository,
                output_dir=output_dir,
                database=args.database,
                max_edges=args.max_edges,
                lsp_enabled=args.lsp,
                lsp_servers=dict(args.lsp_server or []),
                lsp_timeout=args.lsp_timeout,
            )
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"Code understanding failed: {error}", file=sys.stderr)
        return 1

    print("Generated artifacts:")
    for artifact in artifacts:
        print(f"  {artifact}")
    report_path = output_dir.resolve() / "merge_report.json"
    if not report_path.is_file():
        print(f"Integration report was not generated: {report_path}", file=sys.stderr)
        return 1
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"Could not read integration report: {error}", file=sys.stderr)
        return 1
    statuses = report.get("tool_status", {})
    for tool_name in ("CodeGraphContext", "Graphify"):
        status = statuses.get(tool_name, {})
        if status.get("success"):
            state = "succeeded"
            if status.get("normalization_success") is False:
                state = "ran, but normalization FAILED"
        else:
            state = "FAILED"
        detail = f": {status['error']}" if status.get("error") else ""
        if status.get("normalization_error"):
            detail = f": {status['normalization_error']}"
        print(f"{tool_name}: {state}{detail}")
    for source_name, status in statuses.items():
        if not source_name.startswith("LSP:"):
            continue
        state = "succeeded" if status.get("success") else "FAILED"
        if status.get("partial") or status.get("normalization_success") is False:
            state = "partial"
        detail = f": {status['error']}" if status.get("error") else ""
        print(f"{source_name}: {state}{detail}")
    lsp_report = report.get("lsp", {})
    for unsupported in lsp_report.get("unsupported_languages", []):
        print(f"LSP {unsupported['language']}: unsupported ({unsupported['reason']})")
    if report.get("shared_graph_saved"):
        print(f"Shared graph: {output_dir.resolve() / 'shared_graph.json'}")
    else:
        print("Shared graph was not saved.", file=sys.stderr)
        return 1
    if not all(
        statuses.get(name, {}).get("success")
        and statuses.get(name, {}).get("normalization_success") is not False
        for name in ("CodeGraphContext", "Graphify")
    ):
        print("Analysis is partial; inspect merge_report.json for stage errors.", file=sys.stderr)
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
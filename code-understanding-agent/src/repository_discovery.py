"""Lightweight repository discovery and safe analysis-scope resolution."""

import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .language_detector import (
    BINARY_EXTENSIONS,
    IGNORED_DIRECTORIES,
    LANGUAGE_EXTENSIONS,
    detect_repository_languages,
)


SOURCE_SUFFIXES = {suffix for suffix, language in LANGUAGE_EXTENSIONS.items()
                   if language not in {"json", "yaml", "markdown", "html", "css"}}
PROJECT_MARKERS = {
    "build.gradle", "build.gradle.kts", "pom.xml", "package.json",
    "pyproject.toml", "Cargo.toml", "go.mod", "Makefile",
}
MAX_DISCOVERY_FILES = 100_000
MAX_MODULES = 300


class ScopeResolutionError(ValueError):
    """Raised when a requested scope is missing or ambiguous."""

    def __init__(self, message: str, candidates: Optional[List[Dict[str, str]]] = None):
        super().__init__(message)
        self.candidates = candidates or []


@dataclass(frozen=True)
class RepositoryDiscovery:
    root: Path
    files_seen: int
    directories: List[str]
    modules: List[Dict[str, Any]]
    languages: Dict[str, int]
    truncated: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repository": self.root.name,
            "repository_path": str(self.root),
            "files_seen": self.files_seen,
            "directories": self.directories,
            "modules": self.modules,
            "languages": self.languages,
            "truncated": self.truncated,
            "analysis_started": False,
        }


def _is_ignored(path: Path) -> bool:
    return any(part.casefold() in IGNORED_DIRECTORIES for part in path.parts)


def discover_repository(repository: Path) -> RepositoryDiscovery:
    """Inventory paths and file extensions without opening source files or running analyzers."""
    root = repository.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Repository path is not a directory: {root}")
    if not os.access(str(root), os.R_OK):
        raise ValueError(f"Repository path is not readable: {root}")

    files_seen = 0
    truncated = False
    language_counts: Dict[str, int] = {}
    module_candidates: Dict[str, Dict[str, Any]] = {}
    directories: Set[str] = set()

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name for name in dirnames
            if name.casefold() not in IGNORED_DIRECTORIES
            and not (current / name).is_symlink()
        )
        try:
            relative_dir = current.relative_to(root)
        except ValueError:
            dirnames[:] = []
            continue
        if relative_dir.parts:
            relative_name = relative_dir.as_posix()
            directories.add(relative_name)
            depth = len(relative_dir.parts)
            markers = set(filenames) & PROJECT_MARKERS
            has_src = "src" in dirnames
            has_code = any(Path(name).suffix.casefold() in SOURCE_SUFFIXES for name in filenames)
            if depth <= 3 and (markers or has_src or has_code):
                module_candidates[relative_name] = {
                    "path": relative_name,
                    "name": current.name,
                    "markers": sorted(markers),
                    "source_files_in_directory": sum(
                        Path(name).suffix.casefold() in SOURCE_SUFFIXES for name in filenames
                    ),
                }

        for filename in filenames:
            file_path = current / filename
            if file_path.suffix.casefold() in BINARY_EXTENSIONS:
                continue
            files_seen += 1
            if files_seen > MAX_DISCOVERY_FILES:
                truncated = True
                break
            language = LANGUAGE_EXTENSIONS.get(file_path.suffix.casefold())
            if language:
                language_counts[language] = language_counts.get(language, 0) + 1
        if truncated:
            break

    modules = sorted(
        module_candidates.values(),
        key=lambda item: (item["path"].count("/"), item["path"].casefold()),
    )[:MAX_MODULES]
    return RepositoryDiscovery(
        root=root,
        files_seen=min(files_seen, MAX_DISCOVERY_FILES),
        directories=sorted(directories, key=str.casefold)[:MAX_MODULES],
        modules=modules,
        languages=dict(sorted(language_counts.items())),
        truncated=truncated,
    )


def resolve_scope(repository: Path, selection: str) -> Path:
    """Resolve an exact repository-relative directory or file; reject traversal and ambiguity."""
    root = repository.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Repository path is not a directory: {root}")
    value = selection.strip().replace("\\", "/")
    if not value:
        raise ScopeResolutionError("Choose a folder or file inside the repository.")
    requested = Path(value)
    if requested.is_absolute() or re.match(r"^[A-Za-z]:", value):
        raise ScopeResolutionError("Select a repository-relative path, not an absolute path.")

    direct = (root / requested).resolve()
    try:
        direct.relative_to(root)
    except ValueError as error:
        raise ScopeResolutionError("The selected path is outside the repository.") from error
    if direct.exists() and not _is_ignored(direct.relative_to(root)):
        if direct.is_dir() or (direct.is_file() and direct.suffix.casefold() in SOURCE_SUFFIXES):
            return direct

    matches: List[Path] = []
    folded = value.casefold().strip("/")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name for name in dirnames
            if name.casefold() not in IGNORED_DIRECTORIES
            and not (current / name).is_symlink()
        ]
        relative = current.relative_to(root).as_posix()
        if relative != "." and relative.casefold() == folded:
            matches.append(current)
        elif current.name.casefold() == folded and relative != ".":
            matches.append(current)
        for filename in filenames:
            candidate = current / filename
            if candidate.name.casefold() == folded and candidate.suffix.casefold() in SOURCE_SUFFIXES:
                matches.append(candidate)

    unique = list(dict.fromkeys(matches))
    if len(unique) == 1:
        return unique[0].resolve()
    if len(unique) > 1:
        raise ScopeResolutionError(
            f"'{selection}' matches more than one location. Choose an exact path.",
            [{"path": item.relative_to(root).as_posix(), "name": item.name} for item in unique[:20]],
        )

    directory_names = [path for path in root.iterdir() if path.is_dir() and not _is_ignored(path)]
    suggestions = difflib.get_close_matches(
        value.casefold(), [path.name for path in directory_names], n=5, cutoff=0.35
    )
    raise ScopeResolutionError(
        f"No folder or source file named '{selection}' was found in {root.name}.",
        [{"path": name, "name": name} for name in suggestions],
    )


def detect_scope_languages(scope: Path) -> Dict[str, Any]:
    """Detect supported source languages only within the selected scope."""
    report = detect_repository_languages(scope)
    return report.to_dict()

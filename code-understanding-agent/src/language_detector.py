"""Intelligent language detection for repositories with Linguist and fallback heuristics."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


IGNORED_DIRECTORIES: Set[str] = {
    ".git", ".venv", "venv", "env", "ENV", "node_modules", "__pycache__",
    "graphify-out", "artifacts", "build", "dist", "target", "bin", "obj",
    ".idea", ".vscode", ".pytest_cache", ".coverage", "htmlcov",
}

BINARY_EXTENSIONS: Set[str] = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".class", ".pyc", ".pyo",
    ".zip", ".tar", ".gz", ".7z", ".rar", ".iso", ".png", ".jpg", ".jpeg",
    ".gif", ".ico", ".svg", ".pdf", ".pptx", ".docx", ".xlsx", ".db",
    ".sqlite", ".sqlite3", ".ladybug", ".log", ".lock", ".woff", ".woff2",
    ".ttf", ".eot", ".mp3", ".mp4", ".avi", ".mov",
}

VENDORED_PATTERNS: List[re.Pattern] = [
    re.compile(r".*\.min\.(js|css)$", re.IGNORECASE),
    re.compile(r"package-lock\.json$", re.IGNORECASE),
    re.compile(r"yarn\.lock$", re.IGNORECASE),
    re.compile(r"pnpm-lock\.yaml$", re.IGNORECASE),
    re.compile(r"Pipfile\.lock$", re.IGNORECASE),
    re.compile(r"poetry\.lock$", re.IGNORECASE),
]

LANGUAGE_EXTENSIONS: Dict[str, str] = {
    # Python
    ".py": "python", ".pyi": "python", ".pyw": "python",
    # JavaScript & TypeScript
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    # Java
    ".java": "java",
    # C & C++
    ".c": "c", ".h": "c",
    ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hxx": "cpp",
    # Legacy Languages
    ".cbl": "cobol", ".cob": "cobol", ".cpy": "cobol", ".cobol": "cobol",
    ".jcl": "jcl", ".cntl": "jcl", ".prc": "jcl", ".proc": "jcl", ".job": "jcl",
    # Other Common Languages
    ".go": "go",
    ".rs": "rust",
    ".cs": "csharp", ".csx": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
    ".sql": "sql",
    ".html": "html", ".htm": "html",
    ".css": "css", ".scss": "css", ".sass": "css", ".less": "css",
    ".json": "json",
    ".yaml": "yaml", ".yml": "yaml",
    ".md": "markdown", ".markdown": "markdown",
}

PROJECT_MARKERS: Dict[str, Tuple[str, ...]] = {
    "python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile"),
    "javascript": ("package.json", "jsconfig.json"),
    "typescript": ("tsconfig.json",),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "c": ("CMakeLists.txt", "Makefile"),
    "cpp": ("CMakeLists.txt", "Makefile"),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
    "csharp": ("*.csproj", "*.sln"),
    "ruby": ("Gemfile",),
    "php": ("composer.json",),
}

COBOL_HEURISTIC_KEYWORDS = [
    re.compile(r"IDENTIFICATION\s+DIVISION", re.IGNORECASE),
    re.compile(r"PROGRAM-ID\.", re.IGNORECASE),
    re.compile(r"ENVIRONMENT\s+DIVISION", re.IGNORECASE),
    re.compile(r"DATA\s+DIVISION", re.IGNORECASE),
    re.compile(r"PROCEDURE\s+DIVISION", re.IGNORECASE),
]

JCL_HEURISTIC_KEYWORDS = [
    re.compile(r"^//[A-Z0-9#@$]+\s+JOB\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^//[A-Z0-9#@$]+\s+EXEC\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^//[A-Z0-9#@$]+\s+DD\b", re.IGNORECASE | re.MULTILINE),
]


@dataclass
class LanguageInfo:
    name: str
    file_count: int
    detection_method: str
    files: List[str]
    confidence: float
    supporting_evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "file_count": self.file_count,
            "detection_method": self.detection_method,
            "files": self.files,
            "confidence": round(self.confidence, 2),
            "supporting_evidence": self.supporting_evidence,
        }


@dataclass
class DetectionReport:
    languages: Dict[str, LanguageInfo]
    primary_language: Optional[str]
    unknown_files: List[str]
    ignored_files_count: int
    total_files: int
    detection_method: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "primary_language": self.primary_language,
            "detection_method": self.detection_method,
            "total_files": self.total_files,
            "ignored_files_count": self.ignored_files_count,
            "languages": {name: info.to_dict() for name, info in self.languages.items()},
            "unknown_files": self.unknown_files,
        }


def _is_vendored_or_generated(relative_path: Path) -> bool:
    path_str = relative_path.as_posix()
    return any(pattern.search(path_str) for pattern in VENDORED_PATTERNS)


def _check_legacy_heuristics(file_path: Path) -> Optional[Tuple[str, str]]:
    """Inspect text content for COBOL or JCL markers if file extension is generic."""
    try:
        # Read up to first 4KB safely
        content = file_path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return None

    if any(pat.search(content) for pat in JCL_HEURISTIC_KEYWORDS):
        return "jcl", "IBM JCL job statement syntax (// JOB/EXEC/DD)"

    if any(pat.search(content) for pat in COBOL_HEURISTIC_KEYWORDS):
        return "cobol", "COBOL division header keywords (IDENTIFICATION/DATA/PROCEDURE DIVISION)"

    return None


def _detect_with_linguist(repository_root: Path) -> Optional[DetectionReport]:
    """Execute GitHub Linguist CLI if available."""
    linguist_cmd = shutil.which("github-linguist") or shutil.which("linguist")
    if not linguist_cmd:
        return None

    root = repository_root.resolve()
    try:
        result = subprocess.run(
            [linguist_cmd, "--json"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0 or not result.stdout.strip():
        return None

    try:
        data = json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    languages: Dict[str, LanguageInfo] = {}
    total_files = 0
    for lang_name, details in data.items():
        norm_name = lang_name.lower().strip()
        files: List[str] = []
        if isinstance(details, list):
            files = [str(f).replace("\\", "/") for f in details]
        elif isinstance(details, dict):
            raw_files = details.get("files", [])
            files = [str(f).replace("\\", "/") for f in raw_files]
        file_count = len(files) if files else int(details.get("size", 1) if isinstance(details, dict) else 1)
        total_files += file_count
        languages[norm_name] = LanguageInfo(
            name=norm_name,
            file_count=file_count,
            detection_method="github-linguist",
            files=files,
            confidence=0.98,
            supporting_evidence={"linguist_entry": lang_name},
        )

    primary = max(languages.items(), key=lambda item: item[1].file_count)[0] if languages else None
    return DetectionReport(
        languages=languages,
        primary_language=primary,
        unknown_files=[],
        ignored_files_count=0,
        total_files=total_files,
        detection_method="github-linguist",
    )


def _detect_with_fallback(repository_root: Path) -> DetectionReport:
    """Accurate extension, filename, and heuristic fallback detection."""
    root = repository_root.resolve()
    detected_files: Dict[str, List[str]] = {}
    unknown_files: List[str] = []
    ignored_count = 0
    total_scanned = 0

    if not root.is_dir():
        return DetectionReport(
            languages={},
            primary_language=None,
            unknown_files=[],
            ignored_files_count=0,
            total_files=0,
            detection_method="extension_fallback",
        )

    for dirpath, dirnames, filenames in os.walk(root):
        # Exclude ignored directories in-place
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRECTORIES]

        for filename in filenames:
            file_path = Path(dirpath) / filename
            try:
                rel_path = file_path.relative_to(root)
            except ValueError:
                continue

            # Check if any parent component is ignored
            if any(part in IGNORED_DIRECTORIES for part in rel_path.parts):
                ignored_count += 1
                continue

            suffix = file_path.suffix.casefold()
            if suffix in BINARY_EXTENSIONS or _is_vendored_or_generated(rel_path):
                ignored_count += 1
                continue

            total_scanned += 1
            rel_posix = rel_path.as_posix()

            # Check direct extension mapping
            language = LANGUAGE_EXTENSIONS.get(suffix)
            if language:
                detected_files.setdefault(language, []).append(rel_posix)
                continue

            # Check heuristics for legacy or ambiguous files
            heuristic_match = _check_legacy_heuristics(file_path)
            if heuristic_match:
                lang, _ = heuristic_match
                detected_files.setdefault(lang, []).append(rel_posix)
                continue

            # Unclassified / unknown
            unknown_files.append(rel_posix)

    # Check project markers across the root
    languages: Dict[str, LanguageInfo] = {}
    for language, paths in detected_files.items():
        markers = [
            m for m in PROJECT_MARKERS.get(language, ())
            if (root / m).is_file()
        ]
        # Calculate confidence
        confidence = 0.85
        if markers:
            confidence = 0.95
        elif len(paths) == 1 and language not in {"cobol", "jcl"}:
            confidence = 0.70
        elif language in {"cobol", "jcl"}:
            confidence = 0.90

        languages[language] = LanguageInfo(
            name=language,
            file_count=len(paths),
            detection_method="extension_fallback",
            files=sorted(paths),
            confidence=confidence,
            supporting_evidence={
                "project_markers": markers,
                "file_count": len(paths),
            },
        )

    primary = max(languages.items(), key=lambda item: item[1].file_count)[0] if languages else None

    return DetectionReport(
        languages=languages,
        primary_language=primary,
        unknown_files=sorted(unknown_files),
        ignored_files_count=ignored_count,
        total_files=total_scanned,
        detection_method="extension_fallback",
    )


def detect_repository_languages(
    repository_root: Path, force_fallback: bool = False
) -> DetectionReport:
    """Detect all programming languages in a repository using Linguist with heuristic fallback."""
    root = repository_root.resolve()
    if not force_fallback:
        linguist_report = _detect_with_linguist(root)
        if linguist_report is not None and linguist_report.languages:
            return linguist_report

    return _detect_with_fallback(root)

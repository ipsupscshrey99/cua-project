"""Centralized language extension, special filename, and heuristic classification metadata."""

import re
from pathlib import Path
from typing import Dict, Optional, Tuple

LEGACY_LANGUAGE_EXTENSIONS = {
    "cobol": (".cbl", ".cob", ".cpy", ".cobol", ".copy", ".copybook", ".cobcopy"),
    "jcl": (".jcl", ".cntl", ".prc", ".proc", ".job"),
    "pl1": (".pli", ".pl1", ".pc", ".pci", ".plinc", ".pcx", ".inc", ".include"),
    "hlasm": (
        ".s", ".assemble", ".asm", ".hla", ".hlasm", ".copyasm", ".macasm",
        ".bms", ".mac", ".dbd", ".mfs", ".pcb",
    ),
    "rexx": (".rexx", ".rex"),
    "rpg": (".rpg", ".rpgle", ".sqlrpgle", ".rpgleinc"),
    "natural": (".nsp", ".nsc", ".nsl", ".nsn", ".nsg", ".nsd", ".nsm", ".nat"),
    "easytrieve": (".ezt", ".ez"),
    "fortran": (".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08"),
    "vb6": (".bas", ".cls", ".frm", ".ctl", ".pag", ".vbp"),
}

IBM_ZOPENEDITOR_LANGUAGES = frozenset({"cobol", "jcl", "pl1", "hlasm", "rexx"})

CORE_LANGUAGE_EXTENSIONS: Dict[str, str] = {
    # Python
    ".py": "python", ".pyi": "python", ".pyw": "python",
    # JavaScript & TypeScript
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    # Java & JVM
    ".java": "java",
    ".kt": "kotlin", ".kts": "kotlin",
    ".groovy": "groovy", ".gradle": "groovy",
    ".scala": "scala",
    # C & C++
    ".c": "c", ".h": "c",
    ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hxx": "cpp",
    # Other Common Languages
    ".go": "go",
    ".rs": "rust",
    ".cs": "csharp", ".csx": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
    # SQL
    ".sql": "sql", ".ddl": "sql", ".dml": "sql", ".psql": "sql", ".tsql": "sql", ".plsql": "sql",
    # Markup, Data & Config
    ".html": "html", ".htm": "html",
    ".css": "css", ".scss": "css", ".sass": "css", ".less": "css",
    ".json": "json", ".jsonc": "json", ".geojson": "json",
    ".yaml": "yaml", ".yml": "yaml",
    ".xml": "xml", ".xsd": "xml", ".xsl": "xml", ".xslt": "xml", ".pom": "xml", ".wsdl": "xml", ".fxml": "xml",
    ".toml": "toml",
    ".md": "markdown", ".markdown": "markdown",
}
for _language, _extensions in LEGACY_LANGUAGE_EXTENSIONS.items():
    CORE_LANGUAGE_EXTENSIONS.update({extension: _language for extension in _extensions})

SPECIAL_FILENAMES: Dict[str, str] = {
    "dockerfile": "dockerfile",
    "makefile": "makefile",
    "gnumakefile": "makefile",
    "jenkinsfile": "groovy",
    "cmakelists.txt": "cmake",
    "gemfile": "ruby",
    "rakefile": "ruby",
    "podfile": "ruby",
    "vagrantfile": "ruby",
    "build.gradle": "groovy",
    "settings.gradle": "groovy",
    "build.gradle.kts": "kotlin",
    "settings.gradle.kts": "kotlin",
}

_CONTENT_PATTERNS = (
    ("cobol", (
        re.compile(r"IDENTIFICATION\s+DIVISION", re.IGNORECASE),
        re.compile(r"PROGRAM-ID\.", re.IGNORECASE),
        re.compile(r"PROCEDURE\s+DIVISION", re.IGNORECASE),
    )),
    ("jcl", (
        re.compile(r"^//[A-Z0-9#@$]+\s+JOB\b", re.IGNORECASE | re.MULTILINE),
        re.compile(r"^//[A-Z0-9#@$]+\s+EXEC\b", re.IGNORECASE | re.MULTILINE),
        re.compile(r"^//[A-Z0-9#@$]+\s+DD\b", re.IGNORECASE | re.MULTILINE),
    )),
    ("sql", (
        re.compile(r"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|PROCEDURE|FUNCTION|TRIGGER|INDEX)|SELECT\s+.+\s+FROM\b|INSERT\s+INTO\b|UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b|ALTER\s+TABLE\b)", re.IGNORECASE | re.MULTILINE),
    )),
    ("xml", (
        re.compile(r"^\s*<\?xml\b", re.IGNORECASE),
        re.compile(r"^\s*<[A-Za-z_][\w:.-]*(?:\s+[^>]*)?>.*</[A-Za-z_][\w:.-]*>", re.DOTALL),
    )),
    ("python", (
        re.compile(r"^\s*def\s+[A-Za-z_]\w*\s*\(.*\)\s*:", re.MULTILINE),
        re.compile(r"^\s*from\s+[\w.]+\s+import\s+", re.MULTILINE),
    )),
    ("java", (
        re.compile(r"^\s*package\s+[\w.]+\s*;\s*$", re.MULTILINE),
        re.compile(r"^\s*public\s+(?:class|interface|enum|record)\s+\w+", re.MULTILINE),
    )),
    ("shell", (
        re.compile(r"^#!\s*/(?:usr/)?bin/(?:env\s+)?(?:ba|z|sh|ksh)\b", re.MULTILINE),
    )),
)


def classify_file_language(path: Path, content: Optional[str] = None) -> Tuple[Optional[str], str]:
    """Deterministically classify a file's language via special filename, extension, or content heuristics."""
    filename = path.name.casefold()
    if filename in SPECIAL_FILENAMES:
        return SPECIAL_FILENAMES[filename], "special_filename"

    suffix = path.suffix.casefold()
    if suffix in CORE_LANGUAGE_EXTENSIONS:
        return CORE_LANGUAGE_EXTENSIONS[suffix], "extension"

    if content is None:
        try:
            if path.is_file() and path.stat().st_size <= 65536:
                content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            content = None

    if content:
        stripped = content.lstrip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            return "json", "content_heuristic"
        for language, patterns in _CONTENT_PATTERNS:
            if any(pattern.search(content) for pattern in patterns):
                return language, "content_heuristic"

    return None, "unknown"

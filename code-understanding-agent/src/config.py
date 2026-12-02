"""Configuration defaults for the Code Understanding Agent.

This module centralises configurable thresholds and paths so that they can be
adjusted without touching the core analysis code.  The values are used by the
repository assessment step to decide whether to run a full‑repo analysis or a
selective analysis.
"""

# ---------------------------------------------------------------------------
# Repository assessment thresholds (these can be overridden via a user‑provided
# ``config.yaml`` in the repository root – see ``src/repository_assessment.py``).
# ---------------------------------------------------------------------------
DEFAULT_THRESHOLDS = {
    "max_files_full": 100,          # up to this many source files -> Full mode
    "max_files_selective": 500,     # up to this many source files -> recommend Selective
    "size_mb_full": 10,             # repository size (MiB) to still allow Full mode
    "size_mb_selective": 50,        # size to recommend Selective mode
    "complexity_factor": 1.5,       # multiplier for languages with high parsing cost
}

# ---------------------------------------------------------------------------
# LSP server configuration – map language identifiers to LSP command & name.
# ---------------------------------------------------------------------------
LSP_SERVERS = {
    "python": {
        "command": ["pylsp"],
        "name": "Python LSP"
    },
    "java": {
        "command": ["java-language-server"],
        "name": "Java LSP"
    },
    "cobol": {
        "command": ["cobol-lsp"],
        "name": "COBOL LSP"
    },
    "jcl": {
        "command": ["jcl-lsp"],
        "name": "JCL LSP"
    },
    # Add other language servers as needed.
}

# ---------------------------------------------------------------------------
# UI constants – kept here so that the front‑end can import them if needed.
# ---------------------------------------------------------------------------
UI = {
    "mode_full_label": "Full Repository Analysis",
    "mode_selective_label": "Selective Analysis",
    "recommended_badge": "Recommended",
}

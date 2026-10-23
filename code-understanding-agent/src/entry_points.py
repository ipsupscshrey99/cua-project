"""Static detection of Python module entry points."""

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Tuple


_IGNORED_DIRECTORIES = {
    ".git", ".venv", "venv", "env", "graphify-out", "node_modules", "__pycache__",
    "artifacts", "build", "dist",
}


def _is_main_guard(expression: ast.expr) -> bool:
    for node in ast.walk(expression):
        if not isinstance(node, ast.Compare):
            continue
        comparisons = [(node.left, operator, value) for operator, value in zip(node.ops, node.comparators)]
        comparisons.extend((value, operator, node.left) for operator, value in zip(node.ops, node.comparators))
        if any(
            isinstance(left, ast.Name)
            and left.id == "__name__"
            and isinstance(right, ast.Constant)
            and right.value == "__main__"
            and isinstance(operator, (ast.Eq, ast.Is))
            for left, operator, right in comparisons
        ):
            return True
    return False


def _called_local_functions(
    node: ast.AST, functions: Dict[str, ast.FunctionDef]
) -> Iterator[ast.FunctionDef]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in functions:
            yield functions[node.func.id]
            return
        for argument in node.args:
            yield from _called_local_functions(argument, functions)
        for keyword in node.keywords:
            yield from _called_local_functions(keyword.value, functions)
        return
    for child in ast.iter_child_nodes(node):
        yield from _called_local_functions(child, functions)


def detect_python_entry_points(repository_root: Path) -> List[Dict[str, object]]:
    """Find uniquely-resolved functions called inside module-level __main__ guards."""
    root = repository_root.resolve()
    findings: Dict[Tuple[str, str, int], Dict[str, object]] = {}
    for source_path in root.rglob("*.py"):
        if _IGNORED_DIRECTORIES.intersection(source_path.relative_to(root).parts):
            continue
        try:
            module = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        except (OSError, SyntaxError, UnicodeError):
            continue

        definitions: Dict[str, List[ast.FunctionDef]] = {}
        for statement in module.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                definitions.setdefault(statement.name, []).append(statement)
        functions = {
            name: matches[0]
            for name, matches in definitions.items()
            if len(matches) == 1
        }

        for statement in module.body:
            if not isinstance(statement, ast.If) or not _is_main_guard(statement.test):
                continue
            for function in _called_local_functions(statement, functions):
                relative_path = source_path.relative_to(root).as_posix()
                identity = (relative_path, function.name, function.lineno)
                findings[identity] = {
                    "file_path": relative_path,
                    "name": function.name,
                    "line_number": function.lineno,
                    "guard_line": statement.lineno,
                    "evidence": f"{relative_path}:{statement.lineno} calls {function.name}() under __main__ guard",
                    "confidence": "inferred",
                }

    return [findings[key] for key in sorted(findings)]
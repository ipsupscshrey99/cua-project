"""
cli.py
======
Interactive command-line interface for querying the code graph.

PURPOSE:
--------
A quick way to test the query engine without starting the HTTP server.
Run it, then type queries interactively.

HOW TO RUN:
-----------
    python -m src.cli
"""

import json
import sys
import pathlib
import os

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))

from src.graph_loader import GraphLoader
from src.query_engine import QueryEngine


def print_json(data):
    """Pretty-print a dict as JSON."""
    print(json.dumps(data, indent=2, default=str))


def main():
    # The shared graph is canonical; GRAPHIFY_OUT_DIR is an explicit legacy override.
    app_root = pathlib.Path(__file__).resolve().parent.parent
    shared_graph = app_root / "artifacts" / "sample-python-repository" / "shared_graph.json"

    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        arg_target = sys.argv[1]
        target_path = pathlib.Path(arg_target)
        if target_path.is_file():
            graph_path = target_path
        elif (app_root / "artifacts" / arg_target / "shared_graph.json").is_file():
            graph_path = app_root / "artifacts" / arg_target / "shared_graph.json"
        elif target_path.is_dir() and (target_path / "shared_graph.json").is_file():
            graph_path = target_path / "shared_graph.json"
        else:
            graph_path = target_path
    else:
        graph_path = pathlib.Path(os.environ.get("GRAPHIFY_OUT_DIR", os.environ.get("SHARED_GRAPH_PATH", str(shared_graph))))

    if not graph_path.is_file():
        print(f"Error: Graph file not found: {graph_path}", file=sys.stderr)
        artifacts_dir = app_root / "artifacts"
        if artifacts_dir.is_dir():
            available = [
                p.name for p in artifacts_dir.iterdir()
                if p.is_dir() and (p / "shared_graph.json").is_file()
            ]
            if available:
                print(f"Available repositories in artifacts/: {', '.join(available)}", file=sys.stderr)
                print(f"Usage: python -m src.cli <repository_name_or_graph_path>", file=sys.stderr)
        return 1

    print(f"\nLoading graph from: {graph_path}\n")
    loader = GraphLoader(str(graph_path)).load()
    engine = QueryEngine(loader)

    print("\n" + "=" * 60)
    print("  Code Understanding Agent - Interactive CLI")
    print("=" * 60)
    print("  Commands:")
    print("    search <query>           - Search for symbols")
    print("    node <node_id>           - Get node details")
    print("    deps <node_id>           - Get dependencies")
    print("    community <id>           - List community nodes")
    print("    gods                     - Show god nodes")
    print("    files <file_path>        - List symbols in a file")
    print("    code <file_path> [start] [end]  - Read source code")
    print("    chain <node_id> [depth]  - Trace call chain")
    print("    callers <node_id>        - Find direct callers")
    print("    callees <node_id>        - Find direct callees")
    print("    entries                  - List reported entry points")
    print("    impact <node_id> [depth] - Trace reverse dependencies")
    print("    provenance <record_id>  - Inspect sources and facts")
    print("    summary                  - Project overview")
    print("    quit                     - Exit")
    print("=" * 60 + "\n")

    while True:
        try:
            raw = input(">>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break

        if not raw:
            continue

        parts = raw.split()
        cmd = parts[0].lower()
        args = parts[1:]

        try:
            if cmd == "quit" or cmd == "exit":
                print("Bye!")
                break
            elif cmd == "search":
                print_json(engine.search_symbol(" ".join(args)))
            elif cmd == "node":
                print_json(engine.get_node_info(args[0]))
            elif cmd == "deps":
                direction = args[1] if len(args) > 1 else "both"
                print_json(engine.get_dependencies(args[0], direction))
            elif cmd == "community":
                print_json(engine.get_community_nodes(int(args[0])))
            elif cmd == "gods":
                print_json(engine.get_god_nodes())
            elif cmd == "files":
                print_json(engine.get_file_symbols(args[0]))
            elif cmd == "code":
                file_path = args[0]
                start = int(args[1]) if len(args) > 1 else 1
                end = int(args[2]) if len(args) > 2 else 50
                result = engine.read_source_code(file_path, start, end)
                if "content" in result:
                    print(f"\n--- {file_path} (lines {start}-{end}) ---")
                    print(result["content"])
                    print(f"--- end ({result['total_lines']} total lines) ---\n")
                else:
                    print_json(result)
            elif cmd == "chain":
                depth = int(args[1]) if len(args) > 1 else 3
                print_json(engine.get_call_chain(args[0], depth))
            elif cmd == "callers":
                print_json(engine.get_callers(args[0]))
            elif cmd == "callees":
                print_json(engine.get_callees(args[0]))
            elif cmd == "entries":
                print_json(engine.get_entry_points())
            elif cmd == "impact":
                depth = int(args[1]) if len(args) > 1 else 3
                print_json(engine.get_change_impact(args[0], depth))
            elif cmd == "provenance":
                print_json(engine.get_provenance(args[0]))
            elif cmd == "summary":
                print_json(engine.get_project_summary())
            else:
                print(f"Unknown command: {cmd}")
        except IndexError:
            print("Missing argument. Type a command with its required parameters.")
        except Exception as e:
            print(f"Error: {e}")


if __name__ == "__main__":
    main()

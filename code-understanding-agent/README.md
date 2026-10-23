# Code Understanding Agent

A code understanding CLI that runs **CodeGraphContext (CGC)** as a child MCP server and **Graphify**
against the same local repository. It preserves both native outputs, normalizes and merges their
nodes and relationships into a versioned shared graph, and runs independently of VS Code's MCP
connection.

An optional LSP stage can add language-server document symbols, definitions, references,
diagnostics, and call-hierarchy relationships to the same shared graph. It is disabled by default;
CGC and Graphify remain the primary analyzers.

## Architecture

```
Code Repository
        │
  ┌──────┴──────┐
  ▼             ▼
CGC MCP stdio  Graphify CLI
  └──────┬──────┘
       ▼
 Normalization + merge
       ▼
 artifacts/<repo>/shared_graph.json
```

## Setup

```bash
# 1. Create virtual environment
python -m venv .venv

# 2. Activate it
# Windows:
.venv\Scripts\activate
# Linux/Mac:
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Verify CodeGraphContext
python -m codegraphcontext doctor
```

## Usage

Run the complete analysis pipeline from this directory:
```bash
python main.py ../sample-python-repository
```

For a GitHub repository, pass its HTTPS URL instead. A branch is inferred from a GitHub
`/tree/<branch>` URL, or can be supplied explicitly:

```bash
python main.py https://github.com/owner/repository
python main.py https://github.com/owner/repository/tree/main --visualize
python main.py https://github.com/owner/repository --branch release/next
```

Enable the optional Python LSP analysis after installing Pyright in the active environment:

```powershell
python -m pip install pyright
python main.py ../sample-python-repository --lsp
```

The LSP stage is disabled unless `--lsp` is supplied. Registered servers are selected by detected
source language; override a server executable with repeatable `--lsp-server LANGUAGE=EXECUTABLE`
options and set per-request timeout with `--lsp-timeout SECONDS`. For example:

```powershell
python main.py ../sample-python-repository --lsp `
  --lsp-server python=pyright-langserver --lsp-timeout 60
```

Python uses Pyright (`pyright-langserver --stdio`). JavaScript and TypeScript are registered for
`typescript-language-server --stdio`; install it with Node.js/npm using
`npm install --global typescript typescript-language-server`. The language server must be available
on `PATH` or in the active Python environment's scripts directory. A missing or failed server is
recorded in `merge_report.json`; it does not prevent CGC + Graphify output from being saved. The
implementation reports the capabilities actually advertised by each server and does not treat a
registered language as verified support until its server successfully runs.

Git performs a shallow clone into a temporary directory; the clone is removed after analysis.
Generated artifacts remain under `artifacts/<repository-name>/`. Git must be installed, and
private repositories require Git credentials already configured on the machine.

The pipeline runs both analyzers on the same repository. CGC uses its isolated temporary database;
Graphify runs in code-only, forced-fresh mode and does not need an LLM key. Outputs are written under
`artifacts/<repository-name>/`:

- `knowledge_graph.mmd`: file and module dependency graph
- `call_graph.mmd`: function-level call graph
- `knowledge_graph.html` and `call_graph.html`: interactive, self-contained graph views
- `shared_graph.html`: canonical interactive view rendered from the shared graph, with provenance
  shown for nodes and relationships
- `index.html`: artifact index with the shared graph view as its primary visualization
- `knowledge_graph.json`: graph nodes and edge data returned by CodeGraphContext
- `codegraphcontext_graph.json`: CGC node and relationship projections with native properties
- `CGC_REPORT.md`: CodeGraphContext analysis report
- `graphify-out/graph.json`, `.graphify_analysis.json`, and `manifest.json`: original Graphify outputs
- `shared_graph.json`: canonical graph using schema version `1.0`, merged nodes/edges, tool
  provenance, source-specific properties, entry-point status, tool status, and analysis metadata.
  When enabled, `LSP:<language>:<server>` findings use this same graph and provenance contract
- [`SHARED_GRAPH_SCHEMA.md`](SHARED_GRAPH_SCHEMA.md): normalized graph and provenance contract
- `merge_report.json`: raw/normalized/final counts, duplicate/unmatched/invalid/conflicting records,
  entry-point findings, stage durations, warnings, and shared-graph persistence status
- `analysis_manifest.json`: repository identity, tool execution statuses, timings, and artifact paths

Node identity uses normalized file path and type, plus qualified name when present and function line
when available. Relationship identity also includes normalized relationship type. Source-specific
properties and conflicting values are retained instead of overwritten. Explicit entry-point reports
from analyzers are retained as reported. Python functions called from module-level `__main__` guards
are also recorded as inferred, with file and line evidence; other entry-point conventions remain
`unknown`.

If either analyzer fails, the other analyzer still runs and its data is saved as a partial shared
graph. The command reports the failed stage and exits nonzero; inspect `merge_report.json` for
details. Graphify output is always forced fresh. Incremental indexing/caching is not implemented.

Run hermetic unit tests with:

```powershell
python -m unittest discover -s tests -v
```

Run the real sample-repository integration test separately (requires installed CGC and Graphify):

```powershell
$env:RUN_REAL_TOOLCHAIN_TESTS = "1"
python -m unittest tests.test_real_toolchain -v
Remove-Item Env:RUN_REAL_TOOLCHAIN_TESTS
```

The HTML graph pages use a dark interactive canvas. Search for symbols or files, select a node or
relationship to inspect the properties CodeGraph extracted, and use **Reset view** to fit the graph.
Sensitive property names and common token formats are redacted in the displayed/exported graph data.

Open the generated interactive graph views in your default browser after generating the artifacts:

```bash
python main.py ../sample-python-repository --visualize
```

The HTML visualizations are stored in the artifact folder and can also be opened directly from
File Explorer by opening `index.html` in a browser. No VS Code connection or local web server is
required. The default export cap is 2,000 edges; use `--max-edges` to change it, `--database` to
select a backend, or `--output-dir` to choose another artifact directory.

The command starts CodeGraphContext's MCP stdio server as a child process, calls its tools directly,
and uses an isolated temporary local database for each run. VS Code does not start or connect to
the MCP server.

### Setup

```bash
python -m venv .venv
```

Activate the environment, then install the dependencies:

```bash
pip install -r requirements.txt
```

On Windows PowerShell, the helper can check the local backend and its native runtime:

```powershell
.\scripts\codegraph.ps1 doctor
.\scripts\codegraph.ps1 install-native
.\scripts\codegraph.ps1 index
```

`install-native` downloads the official Windows x64 LadybugDB shared library
matching the installed Python `ladybug` package and saves it as
`lib/lbug_shared.dll`. Run it once before indexing.

CodeGraphContext stores its index in a graph database. On Windows, the local
LadybugDB/FalkorDB backends may require an additional native shared library.
If the doctor command reports a missing native library, configure a reachable
Neo4j or remote FalkorDB instance before running the complete hybrid analysis.
Graphify itself does not use CGC's database backend, but the combined CLI reports
the run as partial if either analyzer fails.

### Optional: Manually Run the CodeGraphContext MCP Server

The pipeline already launches its own MCP server process. To run a persistent server manually for
other MCP clients, use:

```bash
python -m codegraphcontext mcp start
```

The equivalent PowerShell command is:

```powershell
.\scripts\codegraph.ps1 mcp
```

### Query the Shared Graph

The HTTP JSON-RPC server and interactive CLI load the generated shared graph by default. Set
`SHARED_GRAPH_PATH` when querying another analysis:

```bash
export SHARED_GRAPH_PATH=artifacts/sample-python-repository/shared_graph.json
python -m src.server
python -m src.cli
```

On PowerShell, use `$env:SHARED_GRAPH_PATH = "artifacts/sample-python-repository/shared_graph.json"`.
`GRAPHIFY_OUT_DIR` remains available as an explicit legacy override for directly querying an
original Graphify graph. RPC/CLI queries include symbol search, dependencies, call chains,
callers/callees, reported and inferred entry points, reverse change impact, provenance, communities,
and summary metrics. If the shared graph has not been generated, run `main.py <repository>` first.
The `shared_graph.html` page and `/visualize` route both render the canonical shared graph.
CodeGraphContext-native views remain available separately for comparison.

Serve the existing shared graph over MCP stdio without starting VS Code or rerunning either analyzer:

```powershell
$env:SHARED_GRAPH_PATH = "artifacts\sample-python-repository\shared_graph.json"
.\.venv\Scripts\python.exe -m src.shared_graph_mcp
```

An MCP host launches this process and communicates over stdin/stdout. Test that connection
independently of an editor with the included MCP client test:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_shared_graph_mcp.py -v
```

The MCP server queries only the persisted shared graph. Run `main.py <repository>` separately when
you need to refresh it.

### Project Presentation

The 10-slide project overview is saved as `CodeGraph_Code_Understanding_Agent.pptx`.
After installing the requirements, regenerate it with:

```bash
python scripts/create_presentation.py
```

## Project Structure

```
code-understanding-agent/
├── README.md
├── SHARED_GRAPH_SCHEMA.md
├── main.py                 # CLI entry point and artifact web server
├── requirements.txt
├── mcp_config.json          # MCP server registration
├── scripts/
│   └── codegraph.ps1        # CodeGraph install-native/doctor/index/MCP commands
├── lib/
│   └── lbug_shared.dll      # Downloaded LadybugDB native runtime
├── src/
│   ├── __init__.py
│   ├── entry_points.py      # Static Python __main__ guard detection
│   ├── codegraph_client.py  # CGC MCP and hybrid analysis orchestration
│   ├── graphify_client.py   # Graphify CLI runner and output validation
│   ├── lsp_analyzer.py      # Optional language detection, LSP process and feature adapter
│   ├── shared_graph.py      # Versioned adapters, merge, provenance, atomic persistence
│   ├── graph_loader.py      # Shared graph loader with legacy Graphify support
│   ├── query_engine.py      # Shared graph query methods
│   ├── shared_graph_mcp.py   # Standalone MCP stdio server for shared-graph queries
│   ├── server.py            # HTTP JSON-RPC query server
│   └── visualizer.py        # Interactive graph visualization
└── tests/
  ├── test_main.py           # CLI and orchestration tests
  ├── test_hybrid_graph.py   # Adapters, merge, persistence, and shared queries
  ├── test_query_engine.py   # Legacy Graphify and query tests
  ├── test_shared_graph_mcp.py # Editor-independent MCP stdio client test
  └── test_real_toolchain.py # Opt-in actual CGC + Graphify integration
```

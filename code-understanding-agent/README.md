# Code Understanding Agent

A module-first code-understanding assistant. Repository discovery is lightweight; analyzers do not
run until a user explicitly selects and confirms a directory or source file. Scoped analysis
reuses the available CGC, Graphify, and optional LSP tooling, then produces module-specific graph,
dependency, report, and evidence artifacts.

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

From the project root (`code-understanding-project`), start the browser application with:

```powershell
.\.venv\Scripts\python.exe .\code-understanding-agent\main.py --web
```

Alternatively, change to this directory (`code-understanding-agent`) and run:

```powershell
python main.py --web
```

Open the displayed loopback URL if the browser does not open automatically. In the UI, create or
select a session, enter a local repository path or GitHub HTTPS URL, select a discovered module,
review the language/scope confirmation, and explicitly confirm before analysis begins. Repository
and session state is stored in `repositories/`, `data/sessions/`, and `artifacts/` under this
project. After analysis, use **Open interactive graph** to explore the selected scope's generated
graph in the browser. The web server binds only to localhost.

The CLI also supports discovery-only and confirmed-scope workflows:

```bash
python main.py ../sample-python-repository
python main.py ../sample-python-repository --scope src/module-a
python main.py https://github.com/owner/repository --scope src/module-a
```

Without `--scope`, the command only inventories the repository and prints candidate modules; it
does not run analyzers. For GitHub URLs, a branch is inferred from a `/tree/<branch>` URL, or can
be supplied explicitly:

```bash
python main.py https://github.com/owner/repository
python main.py https://github.com/owner/repository/tree/main --scope src/module-a --visualize
python main.py https://github.com/owner/repository --branch release/next --scope src/module-a
```

For follow-up questions in the browser app, configure an OpenAI-compatible provider. Copy
`.env.example` to `.env` and set `LLM_PROVIDER`, `LLM_MODEL`, and `LLM_API_KEY`. For a local
Ollama instance, set `LLM_PROVIDER=ollama`, the model name, and its OpenAI-compatible base URL;
an API key is not required. The app does not send source code to an LLM until a user asks a
question; retrieved evidence is bounded to the selected scope and its generated graph/references.
If the provider is not configured, Q&A reports that explicitly and analysis/artifact generation
remain available.

CodeGraphContext can take longer on large repositories. Indexing has a 2-hour default limit;
adjust it with `--cgc-timeout SECONDS`, for example `--cgc-timeout 10800` for three hours.
The limit allows a long-running index job to finish; it does not speed up indexing.
On Windows, the launcher also applies a LadybugDB 0.19 compatibility workaround that prepares
multi-row numeric batches afresh to avoid cached integer-width mismatches in large call graphs.

Enable the optional Python LSP analysis after installing Pyright in the active environment:

```powershell
python -m pip install pyright
python main.py ../sample-python-repository --scope . --lsp
```

The LSP stage is disabled unless `--lsp` is supplied. Registered servers are selected by detected
source language; override a server executable with repeatable `--lsp-server LANGUAGE=EXECUTABLE`
options and set per-request timeout with `--lsp-timeout SECONDS`. For example:

```powershell
python main.py ../sample-python-repository --scope . --lsp `
  --lsp-server python=pyright-langserver --lsp-timeout 60
```

Python uses Pyright (`pyright-langserver --stdio`). JavaScript and TypeScript are registered for
`typescript-language-server --stdio`; install it with Node.js/npm using
`npm install --global typescript typescript-language-server`. The language server must be available
on `PATH` or in the active Python environment's scripts directory. A missing or failed server is
recorded in `merge_report.json`; it does not prevent CGC + Graphify output from being saved. The
implementation reports the capabilities actually advertised by each server and does not treat a
registered language as verified support until its server successfully runs.

COBOL and JCL use the IBM Z Open Editor language servers. Run the repository setup script to
download Java 21 and install the extension into the ignored, repo-local `.tools` folder. The setup
requires internet access and the VS Code `code` CLI on `PATH`:

```powershell
.\scripts\setup-legacy-lsp.ps1
python main.py <legacy-repository> --scope . --lsp --lsp-timeout 60
```

The analyzer locates the repo-local extension and launches its bundled server directly. COBOL
files (`.cbl`, `.cob`, `.cobol`, `.cpy`) and JCL files (`.jcl`, `.cntl`, `.prc`, `.proc`, `.job`) are
then included when `--lsp` is enabled. If the server assets or Java runtime are missing, the LSP
status records the failure and the primary CGC + Graphify analysis still completes. IBM's servers
support z/OS dialects; include-file/copybook resolution may need ZAPP configuration and local
copybooks. See [IBM Z Open Editor setup](https://ibm.github.io/zopeneditor-about/Docs/getting_started.html).

CLI Git runs perform a shallow clone into a temporary directory; the clone is removed after
analysis. The browser app clones GitHub repositories persistently under `repositories/` so
sessions can be resumed. Generated scoped artifacts remain under
`artifacts/<repository-name>/sessions/<session-id>/<scope>/`; Git must be installed, and private
repositories require Git credentials already configured on the machine.

Scoped runs include an `analysis_manifest.json`, `merge_report.json`, `CGC_REPORT.md`,
`external_dependencies.json` (including explicitly labeled incoming textual candidates),
`internal_dependencies.json`, language analysis, a scoped dependency graph, and any native/shared
graphs successfully produced by available analyzers. Failed/partial tools are recorded in the
manifest and report rather than represented as successful analysis.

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
python main.py ../sample-python-repository --scope . --visualize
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

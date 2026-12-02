# Code Understanding Agent

A module-first code-understanding assistant. Repository discovery is lightweight; analyzers do not
run until a user explicitly selects and confirms a directory or source file. Scoped analysis
reuses the available CGC, Graphify, and optional LSP tooling, then produces module-specific graph,
dependency, report, and evidence artifacts.

A code understanding CLI that runs **CodeGraphContext (CGC)** as a child MCP server and **Graphify**
against the same local repository. It preserves both native outputs, normalizes and merges their
nodes and relationships into a versioned shared graph, and runs independently of VS Code's MCP
connection.

The LSP stage runs by default during confirmed-scope analysis and adds available language-server
symbols, definitions, references, diagnostics, and call relationships to the shared graph. Use
`--no-lsp` to disable it; CGC and Graphify remain responsible for repository-level graph analysis.

## Architecture

```
Code Repository
        │
  ┌───────────────┼────────────────┐
  ▼               ▼                ▼
CGC MCP stdio  Graphify CLI   LSP servers
  └───────────────┼────────────────┘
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
graph in the browser. To analyze a different file or folder in the same repository, choose
**Choose another file or folder**, select the next scope, and confirm the analysis again. The web
server binds only to localhost.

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

For repository-aware conversations, edit `.env` (or copy `.env.example` if it is missing) and
configure `LLM_PROVIDER`, `LLM_MODEL`, and (for hosted providers) `LLM_API_KEY`. OpenAI, custom OpenAI-compatible endpoints,
Gemini's OpenAI-compatible endpoint, and local Ollama are supported. Set `LLM_BASE_URL` when using
a custom endpoint. `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, and `LLM_TIMEOUT` control generation limits.
The app never returns API keys to the browser. It retrieves bounded graph, dependency, source-code,
and documentation evidence before sending a question to the model; analysis is not rerun per
message. If no provider is configured, chat reports the specific setup problem while repository
analysis and artifact generation remain available.

The browser UI uses the existing analysis-session APIs for conversations: `GET/POST /api/sessions`,
`POST /api/sessions/{id}/ask`, `GET /api/sessions/{id}/messages`, and `DELETE /api/sessions/{id}`.
Conversation history is retained with its repository session and capped before being sent back to
the model. Active analysis can be stopped with `POST /api/sessions/{id}/cancel` or the UI's
Cancel analysis button. Cancellation is cooperative for Python extraction and LSP work, and
terminates active Graphify, ProLeap, or MAPA subprocesses; an in-flight LSP request can take up to
its configured timeout to return.

CodeGraphContext can take longer on large repositories. Indexing has a 2-hour default limit;
adjust it with `--cgc-timeout SECONDS`, for example `--cgc-timeout 10800` for three hours.
The limit allows a long-running index job to finish; it does not speed up indexing.
On Windows, the launcher also applies a LadybugDB 0.19 compatibility workaround that prepares
multi-row numeric batches afresh to avoid cached integer-width mismatches in large call graphs.

LSP analysis runs by default during confirmed-scope analysis when source files are detected.
Disable it with `--no-lsp`. Servers are selected by detected language; override an existing
server, or provide a stdio server for a detected language without a built-in provider, with
repeatable `--lsp-server LANGUAGE=EXECUTABLE` options. New server executables must accept LSP over
stdio and use the detected language ID. Set the per-request timeout with `--lsp-timeout`.

```powershell
python -m pip install pyright fortls
python main.py ../sample-python-repository --scope .
```

Python uses Pyright (`pyright-langserver --stdio`). JavaScript and TypeScript use
`typescript-language-server --stdio`; install it with Node.js/npm using
`npm install --global typescript typescript-language-server`. C/C++ use `clangd`, Java uses `jdtls`,
and Fortran can use `fortls` when those executables are installed. A missing or failed server is
reported in `merge_report.json`; it does not prevent other analyzers from producing artifacts.
RPG, Natural, and Easytrieve can use a locally installed compatible server through an override:
`python main.py <repository> --scope . --lsp-server rpg=<stdio-server>`. Unsupported providers are
reported rather than silently treated as analyzed.

```powershell
python main.py ../sample-python-repository --scope . --no-lsp
```

COBOL, JCL, PL/I, HLASM, and REXX use the IBM Z Open Editor language servers. Run the repository
setup script to
download Java 21 and install the extension into the ignored, repo-local `.tools` folder. The setup
requires internet access and the VS Code `code` CLI on `PATH`:

```powershell
.\scripts\setup-legacy-lsp.ps1
python main.py <legacy-repository> --scope . --lsp-timeout 60
```

The analyzer locates the repo-local extension and launches its bundled servers directly. PL/I,
HLASM, and REXX files are now included alongside COBOL and JCL. The same setup requirements apply:
Java 21 or later, the IBM extension, and—where needed—ZAPP configuration and local copybooks or
include files. RPG, Natural, Easytrieve, and VB6 files are detected and reported, but need a
separately installed compatible server (or parser) to produce language-specific analysis. IDMS is
typically embedded in COBOL and may need dialect/project configuration. See
[IBM Z Open Editor setup](https://ibm.github.io/zopeneditor-about/Docs/getting_started.html).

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
The progress UI marks optional or unselected analyzer work as not applicable, reports compatible
fallback attempts, and validates generated JSON artifacts before completing a run. Analyzer
availability for unrelated languages does not make the selected scope fail; required analyzer
failures and incomplete extraction remain visible in the final status.

Dependency discovery searches source files across the repository even when detailed analysis is
limited to one folder or file. The scoped resolver recognizes COBOL `COPY`, `CALL`, and paragraph
`PERFORM`, plus JCL `EXEC PGM`, `EXEC PROC`, `INCLUDE MEMBER`, and `DD DSN` references. Local
copybook and include library paths in a relevant `zapp.yaml`/`zapp.json` are used when available.
REXX compiler directives of the form `/*%INCLUDE member */` and
`/*%INCLUDE library(member) */` are resolved against indexed REXX files and configured local
libraries.
Unique in-repository matches are persisted with source-line evidence; duplicate names are marked
ambiguous, and missing targets remain unresolved. JCL data set names are listed as external
resources, not resolved to local files. These matches are syntax-based, not compiler-confirmed;
generic incoming type-name matches remain candidates, and remote libraries or other legacy
dependency forms may remain unresolved.

COBOL and JCL files also produce syntax-derived source facts, including COBOL program IDs,
data items, divisions, paragraphs, embedded SQL table references, embedded CICS commands/resources,
and JCL jobs, steps, program executions, and datasets. Embedded SQL goes through the SQL extractor;
CICS resources remain explicitly external unless resolved by a configured semantic index. Per-file
parser statuses and `parser_route` distinguish ANTLR execution, deterministic fallback, malformed
input, unsupported syntax, and empty files.
SQL extraction uses SQLGlot from `requirements.txt` when available, with the deterministic built-in
extractor retained as a fallback.

ANTLR adapters are optional. ProLeap COBOL parsing requires Java 17 and Maven; build its shaded
runner with `mvn -f legacy-antlr/pom.xml package`. The generated
`legacy-antlr/target/proleap-antlr-runner-1.0.0.jar` is discovered automatically, or set
`PROLEAP_ANALYZER_JAR` to its location. ProLeap uses the MIT-licensed ANTLR4 COBOL grammar and
preprocessor; it supports fixed and free/Tandem formats, `COPY`/`REPLACE`, and extracts embedded
SQL/CICS blocks as text rather than analyzing their semantics. If Java or the runner JAR is absent,
the registry explicitly routes to the partial syntax-based COBOL resolver.

MAPA's optional JCL adapter requires its separately built `JCLParser.jar` and Java; configure
`MAPA_JCL_PARSER_JAR` to enable it. MAPA is MIT-licensed and its JCL analyzer is documented as
work-in-progress rather than a validating parser. Without the JAR, deterministic JCL extraction
continues and the parser route records the fallback. `grammars-v4` has a COBOL-85 grammar (MIT
notice in that grammar) but no JCL grammar; its COBOL-85 dialect is not substituted for the
ProLeap COBOL implementation.

Scoped analysis sends only selected COBOL/JCL files to the optional ANTLR adapters, while indexing
repository files as needed to resolve references. Native selected-file extraction and parser outputs
use a persistent SQLite cache keyed by file content, analyzer version, and relevant dependency or
index context. Changed inputs invalidate their affected cache entries. Graphify, CodeGraphContext,
and LSP results are not skipped by this cache, and the repository symbol/file index is still rebuilt
for reference resolution. Parsing can use a bounded thread pool (1–8 workers) via
`CUA_ANALYSIS_MAX_WORKERS`; it defaults to one because parallelism is workload-dependent.

Run the scoped native-pipeline benchmark with
`python scripts/benchmark_analysis.py <repository> --scope <path> --workers 4`. It compares serial
cold-cache, bounded-parallel cold-cache, and serial warm-cache runs and rejects differences in
relationships or source facts. On the included 42-file z/OS sample, the measured runs produced the
same 284 relationships and 862 source facts: serial cold took 3.86 s (10.88 files/s), four-worker
cold took 3.02 s (13.92 files/s), and warm serial took 1.72 s (24.45 files/s). The warm run reused
23 parser results and reanalyzed 15 files because their effective parser context changed; peak
Python memory was about 1.6 MB. This benchmark excludes Graphify, CodeGraphContext, and LSP, so it
does not represent full end-to-end repository-analysis latency.
Full-repository runs also merge syntax-derived legacy relationships and source facts into the
canonical shared graph when legacy languages are detected. They emit `legacy_analysis.json`,
`source_facts.json`, `external_references.json`, `unresolved_references.json`,
`control_flow_graph.json`, and `data_lineage_graph.json`. COBOL/JCL have structured fallback
extraction; other legacy formats are reported as partial or unsupported when only limited
relationship-pattern extraction is available.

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
- `legacy_analysis.json`, `source_facts.json`, `external_references.json`, and
  `unresolved_references.json`: syntax-derived legacy relationships, provenance, and per-file
  analyzer statuses (when legacy files are detected)
- `control_flow_graph.json` and `data_lineage_graph.json`: supported legacy control-flow and
  direction-specific data relationships, with explicit reasons when empty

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

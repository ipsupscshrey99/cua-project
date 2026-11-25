# LSP Proof-of-Concept Results

## Scope

Pyright 1.1.414 was run through the project's LSP client against all 11 Python files in
`sample-python-repository`. The full CodeGraphContext + Graphify + LSP pipeline completed. The
pre-existing baseline was preserved; the LSP-enabled output is saved separately at
`artifacts/sample-python-repository-lsp/`.

## Verified Results

| Measure | Saved CGC + Graphify baseline | Saved graph with Pyright |
| --- | ---: | ---: |
| Unique nodes | 179 | 255 |
| Unique edges | 274 | 401 |
| Additional unique nodes | - | 76 |
| Additional unique edges | - | 127 |
| Normalized LSP nodes | - | 95 |
| LSP reference observations | - | 155 |
| LSP call-hierarchy observations | - | 18 |
| Definition queries with locations | - | 84 |
| Diagnostics received | - | 1 |
| Invalid or unmatched records | - | 0 |

The 95 normalized LSP nodes include file and symbol nodes. Nineteen matched existing canonical
nodes, leaving 76 new unique nodes. Pyright produced 173 normalized edge observations: 155
references and 18 calls. Forty-one repeated LSP edge observations were deduplicated, leaving 132
distinct LSP edge identities; five matched existing edges, so the graph gained 127 unique edges.
Merged nodes and edges retain LSP provenance. References remain `REFERENCES`; call-hierarchy
results produce `CALLS` edges.

All registered Pyright capabilities used here were available: document symbols, definitions,
references, diagnostics, and call hierarchy. The LSP stage took approximately 5.67 seconds. Both
CGC and Graphify also reported success; the merge report has no warnings, invalid records, or
unmatched records.

## Artifacts

- `artifacts/sample-python-repository-lsp/shared_graph.json`: persisted combined graph with LSP
  provenance.
- `artifacts/sample-python-repository-lsp/merge_report.json`: per-source counts, status, merge,
  and validation results.
- `artifacts/sample-python-repository-lsp/analysis_manifest.json`: pipeline status and artifact
  metadata.
- `artifacts/sample-python-repository-lsp/shared_graph.html`: interactive view of the combined
  graph.

## Language Coverage and Limitations

- Python with Pyright: real-server integration and the full combined pipeline were verified.
- JavaScript and TypeScript: `typescript-language-server` is registered but was not installed or
  tested. Node.js/npm and the server are still needed to verify those languages.
- COBOL and JCL: the analyzer now detects these file types and can launch IBM Z Open Editor's
  bundled servers. The setup script installs Java 21 and the extension under `.tools/`; execution
  against a real legacy repository has not yet been verified.
- Pyright reported one diagnostic. Its severity and whether it indicates a sample-code defect have
  not been investigated.
- LSP is optional and disabled by default. Pyright is installed separately from the project's
  standard requirements.

## Reproduction

From `code-understanding-agent`, install Pyright in the active environment and run the pipeline
into a separate output directory:

```powershell
python -m pip install pyright
.\.venv\Scripts\python.exe main.py ..\sample-python-repository --lsp --lsp-timeout 60 --output-dir artifacts\sample-python-repository-lsp
```

The real Pyright integration test is:

```powershell
$env:RUN_LSP_INTEGRATION_TESTS = "1"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_lsp_analyzer.py -v
Remove-Item Env:RUN_LSP_INTEGRATION_TESTS
```

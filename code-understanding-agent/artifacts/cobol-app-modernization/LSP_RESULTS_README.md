# COBOL/JCL LSP results

The parent repository graph was generated from the full `cobol-app-modernization` checkout at commit `e197b8c` using CodeGraphContext. The LSP result file is a focused run on the repository's included legacy sample files because analyzing every detected language in one LSP run did not complete in a reasonable time.

The focused fixture used:

- `samples/cobol/CUSTMGMT.cbl`
- `samples/cobol/CUST-REC.cpy`
- `samples/jcl/CUSTBAT.jcl`

## Results

| Language | Server | Files | Symbols/nodes | Diagnostics | Advertised capabilities |
| --- | --- | ---: | ---: | ---: | --- |
| COBOL | IBM Z Open Editor | 2 | 73 | 26 | Symbols, definitions, references, diagnostics |
| JCL | IBM Z Open Editor | 1 | 18 | 0 | Symbols, diagnostics |

Neither server advertised call hierarchy. JCL did not advertise definitions or references. The LSP adapter returned no graph edges in this run, so copybook or job relationships are not yet verified. The COBOL server did report 26 diagnostics; inspect their contents before treating them as defects in the sample.

`legacy_lsp_results.json` contains the LSP analysis output and per-server status. The standard `shared_graph.json` and HTML graph artifacts in this directory are from the full-repository CodeGraphContext run; the focused LSP data has not been merged into that graph.

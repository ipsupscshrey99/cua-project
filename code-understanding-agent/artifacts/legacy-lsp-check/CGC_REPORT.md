# CGC Report

_Generated: 2026-11-16 07:20 UTC_

_Scoped to repository: `C:/Users/ShreyasRaut/Desktop/code-understanding-project`_


## God Nodes — Highest Fan-In
_These nodes are called from many places. High fan-in increases risk: a change here affects every caller._

| Kind | Name | File | In-degree |
| --- | --- | --- | --- |
| Function | _called_local_functions | src/entry_points.py | 4 |
| Function | add | src/calculator.py | 3 |
| Function | format_currency | src/utils.py | 2 |
| Function | create_user | services/user_service.py | 2 |
| Function | divide | src/calculator.py | 2 |
| Function | multiply | src/calculator.py | 2 |
| Function | subtract | src/calculator.py | 2 |
| Function | save | repositories/user_repository.py | 2 |
| Class | Calculator | src/calculator.py | 2 |


## Most Complex Functions
_Cyclomatic complexity > 10 is a refactoring candidate._

| Function | File | Cyclomatic Complexity |
| --- | --- | --- |
| run_graphify_analysis | src/graphify_client.py | 16 |
| _is_main_guard | src/entry_points.py | 11 |
| detect_python_entry_points | src/entry_points.py | 11 |
| test_stdio_client_queries_only_the_shared_graph | tests/test_shared_graph_mcp.py | 9 |
| _called_local_functions | src/entry_points.py | 8 |
| test_optional_lsp_results_merge_into_shared_graph | tests/test_main.py | 6 |
| test_sample_repository_produces_hybrid_graph | tests/test_real_toolchain.py | 5 |
| _graphify_command | src/graphify_client.py | 4 |
| test_rejects_missing_repository_folder | tests/test_main.py | 4 |
| test_rejects_nonpositive_edge_limit | tests/test_main.py | 4 |
| test_local_repository_is_passed_to_codegraph | tests/test_main.py | 3 |
| test_lsp_options_are_forwarded_to_analysis | tests/test_main.py | 3 |
| test_github_url_is_cloned_before_mcp_analysis | tests/test_main.py | 3 |
| test_writes_graph_artifacts_and_manifest | tests/test_main.py | 3 |
| test_lsp_integration_failure_keeps_existing_analyzers | tests/test_main.py | 3 |


## Potential Dead Code
_Functions with zero callers (not guaranteed dead — may be entry points or called via reflection)._

| Function | File |
| --- | --- |
| detect_python_entry_points | src/entry_points.py |
| run_graphify_analysis | src/graphify_client.py |
| analyze | tests/test_main.py |
| analyze | tests/test_main.py |
| analyze | tests/test_main.py |
| complete_clone | tests/test_main.py |
| write_cgc_output | tests/test_main.py |
| write_cgc_output | tests/test_main.py |
| write_cgc_output | tests/test_main.py |
| write_cgc_output | tests/test_main.py |
| write_success_report | tests/test_main.py |
| to_dict | models/user.py |
| withdraw | models/user.py |
| delete | repositories/user_repository.py |


## Suggested Cypher Queries
_Copy these into `execute_cypher_query` to explore further._

### Callers of a specific function
```cypher
MATCH (caller)-[:CALLS|HEURISTIC_CALLS]->(fn:Function {name: 'yourFunctionName'})
RETURN caller.name, caller.path LIMIT 20
```

### Class hierarchy for a specific class
```cypher
MATCH path = (c:Class {name: 'YourClass'})-[:INHERITS*]->(parent)
RETURN [n IN nodes(path) | n.name] AS hierarchy
```

### Most-injected Spring beans
```cypher
MATCH ()-[:INJECTS]->(bean:Class)
RETURN bean.name, count(*) AS injection_count
ORDER BY injection_count DESC LIMIT 10
```

### All external library dependencies
```cypher
MATCH (m:MavenModule)-[:USES_LIBRARY]->(lib:ExternalLibrary)
RETURN m.artifact_id, lib.group_id, lib.artifact_id, lib.version
ORDER BY lib.artifact_id
```

### CALLS edges with low confidence (potential mis-resolutions)
```cypher
MATCH (a)-[c:CALLS|HEURISTIC_CALLS]->(b)
WHERE c.confidence_label = 'AMBIGUOUS'
RETURN a.name, b.name, c.resolution_tier, a.path LIMIT 20
```

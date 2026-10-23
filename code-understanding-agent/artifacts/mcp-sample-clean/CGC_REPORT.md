# CGC Report

_Generated: 2026-10-01 09:36 UTC_

_Scoped to repository: `C:/Users/ShreyasRaut/Documents/code-understanding-project/sample-python-repository`_


## God Nodes — Highest Fan-In
_These nodes are called from many places. High fan-in increases risk: a change here affects every caller._

| Kind | Name | File | In-degree |
| --- | --- | --- | --- |
| Function | add | src/calculator.py | 3 |
| Function | subtract | src/calculator.py | 2 |
| Function | create_user | services/user_service.py | 2 |
| Function | divide | src/calculator.py | 2 |
| Function | multiply | src/calculator.py | 2 |
| Function | save | repositories/user_repository.py | 2 |
| Function | format_currency | src/utils.py | 2 |
| Class | Calculator | src/calculator.py | 2 |


## Most Complex Functions
_Cyclomatic complexity > 10 is a refactoring candidate._

| Function | File | Cyclomatic Complexity |
| --- | --- | --- |
| run_demo | src/main.py | 3 |
| withdraw | models/user.py | 3 |
| divide | src/calculator.py | 2 |
| deposit | models/user.py | 2 |
| delete | repositories/user_repository.py | 2 |
| deposit_funds | services/user_service.py | 2 |
| validate_email | src/utils.py | 2 |
| test_divide_by_zero | tests/test_calculator.py | 2 |


## Potential Dead Code
_Functions with zero callers (not guaranteed dead — may be entry points or called via reflection)._

| Function | File |
| --- | --- |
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

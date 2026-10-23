# CGC Report

_Generated: 2026-10-06 07:11 UTC_

_Scoped to repository: `C:/Users/ShreyasRaut/AppData/Local/Temp/code-understanding-clone-ks8nqin3/itsdangerous`_


## God Nodes — Highest Fan-In
_These nodes are called from many places. High fan-in increases risk: a change here affects every caller._

| Kind | Name | File | In-degree |
| --- | --- | --- | --- |
| Function | want_bytes | itsdangerous/encoding.py | 4 |
| Function | __init__ | itsdangerous/exc.py | 4 |
| Function | base64_decode | itsdangerous/encoding.py | 3 |
| Function | base64_encode | itsdangerous/encoding.py | 2 |
| Function | sign | itsdangerous/signer.py | 2 |
| Class | BadPayload | itsdangerous/exc.py | 2 |


## Most Complex Functions
_Cyclomatic complexity > 10 is a refactoring candidate._

| Function | File | Cyclomatic Complexity |
| --- | --- | --- |
| __init__ | itsdangerous/signer.py | 6 |
| load_payload | itsdangerous/url_safe.py | 5 |
| verify_signature | itsdangerous/signer.py | 4 |
| unsign | itsdangerous/signer.py | 3 |
| _make_keys_list | itsdangerous/signer.py | 3 |
| derive_key | itsdangerous/signer.py | 3 |
| dump_payload | itsdangerous/url_safe.py | 3 |
| test_future_age | test_itsdangerous/test_timed.py | 3 |
| base64_decode | itsdangerous/encoding.py | 2 |
| want_bytes | itsdangerous/encoding.py | 2 |
| __init__ | itsdangerous/signer.py | 2 |
| validate | itsdangerous/signer.py | 2 |
| test_base64_bad | test_itsdangerous/test_encoding.py | 2 |
| test_abstract_algorithm | test_itsdangerous/test_signer.py | 2 |
| test_algorithm | test_itsdangerous/test_signer.py | 2 |


## Potential Dead Code
_Functions with zero callers (not guaranteed dead — may be entry points or called via reflection)._

| Function | File |
| --- | --- |
| _lazy_sha1 | itsdangerous/signer.py |
| _make_keys_list | itsdangerous/signer.py |
| derive_key | itsdangerous/signer.py |
| get_signature | itsdangerous/signer.py |
| get_signature | itsdangerous/signer.py |
| get_signature | itsdangerous/signer.py |
| get_signature | itsdangerous/signer.py |
| secret_key | itsdangerous/signer.py |
| unsign | itsdangerous/signer.py |
| validate | itsdangerous/signer.py |
| verify_signature | itsdangerous/signer.py |
| verify_signature | itsdangerous/signer.py |
| signer | test_itsdangerous/test_signer.py |
| signer_factory | test_itsdangerous/test_signer.py |
| freeze | test_itsdangerous/test_timed.py |
| serializer_factory | test_itsdangerous/test_timed.py |
| signer_factory | test_itsdangerous/test_timed.py |
| ts | test_itsdangerous/test_timed.py |
| serializer_factory | test_itsdangerous/test_url_safe.py |
| serializer_factory | test_itsdangerous/test_url_safe.py |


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

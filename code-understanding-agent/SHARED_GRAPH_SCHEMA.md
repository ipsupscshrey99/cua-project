# Shared Graph Schema 1.0

`shared_graph.json` is the canonical query artifact produced by the hybrid analyzer. The document is
JSON with these top-level fields:

| Field | Meaning |
| --- | --- |
| `schema_version` | Version of this normalized contract; currently `1.0`. |
| `metadata` | Absolute repository root/name, successful analysis source names, tool statuses, stage durations, and source-specific analysis sidecars. |
| `nodes` | Deterministically ordered normalized node records. |
| `edges` | Deterministically ordered normalized relationship records. |

## Nodes

A node has `id`, `type`, `name`, optional `file_path`, optional `qualified_name` and `line_number`,
`source_facts`, `sources`, `properties`, `original_ids`, and `normalization`. An
`entry_point_status` is one of `reported_true`, `inferred_true`, `reported_false`, `conflict`, or
`unknown`.

`id` is integration-generated. Paths are relative to `metadata.repository_root` when the tool
provides a path within that repository. File-like nodes use type plus path. Functions and classes
use type, path, name (or qualified name), and declaration line when available. Parameters use their
name and containing-function line. An unlocated symbol additionally uses its native ID. This avoids
merging same-named symbols from different files or declarations.

## Edges

An edge has `id`, canonical `source` and `target` node IDs, normalized relationship `type`,
`source_facts`, `sources`, `properties`, `original_ids`, and `normalization`. The identity includes
both endpoint IDs and relationship type; `CALLS` and `IMPORTS` between the same endpoints are never
collapsed together.

Known relationship aliases include `CALL` to `CALLS`, `IMPORT` to `IMPORTS`, `INHERIT` to
`INHERITS`, `CONTAIN` to `CONTAINS`, and `DEPEND` to `DEPENDS_ON`. Other source relationship names
are retained after uppercase separator normalization.

## Provenance

`sources` lists only producers, for example `CodeGraphContext`, `Graphify`, or
`LSP:python:pyright`. `properties` is keyed by producer and retains each producer's original fields
without flattening one source over another. `original_ids` maps producer names to native IDs.
`source_facts` contains property/value facts with producer, evidence, and confidence. Canonical IDs
and the derived `entry_point_status` are marked under `normalization.source = "Integration"` or as
an Integration source fact; they are not misattributed to an analyzer.

The optional LSP adapter normalizes document symbols through the same node identity rules and
stores language-server properties, source columns, definitions, references, and diagnostics under
the corresponding `LSP:<language>:<server>` producer. Reference observations use `REFERENCES`
edges, not `CALLS`. `CALLS` edges are added only from a server that advertises call hierarchy and
returns resolvable source/target declarations. LSP records with unresolved edge endpoints are
reported as unmatched, and matching canonical IDs merge producer provenance without changing the
schema version.

## Cross-Boundary References and External Nodes

When analyzing a scoped subrepo or module, references to files and symbols outside the selected
scope are resolved repository-wide without triggering deep Graphify/CGC/LSP runs on external directories.
Discovered external files appear in `nodes` with their relative repository path and have:
- `properties.LegacyDependencyResolver.external: true` (or `properties.external: true`)
- Visual differentiation in the interactive visualizer (distinct external color and `[External]` tag).
- Relationships (e.g. `CALLS`, `INCLUDES`, `IMPORTS`, `EXECUTES`) preserved in the call graph and dependency graph.
- Unresolved references flagged with `resolution_status = "unresolved"` or `"ambiguous"` and reported separately.

A missing `entry_point` fact is not false. Python functions called from a module-level
`if __name__ == "__main__"` guard are recorded as `inferred_true` when a unique function node matches
the file, name, and declaration line. The evidence points to the guard, and the fact is attributed to
`Integration` with `confidence: "inferred"`; it is not attributed to either graph tool. Explicit
true/false facts retain the producing source. Opposing values yield `conflict` and both facts remain
present. Other entry-point conventions are not inferred by this detector.

## Merge Report

`merge_report.json` records each tool's status and error, raw and normalized counts by source, final
unique counts, merged duplicate counts, invalid records, unmatched endpoints, conflicting facts,
reported and inferred entry-point facts, unresolved inferred entry points, unknown-status count,
stage timings, warnings, and whether the shared graph was saved. Raw counts are `null` when a failed
stage could not produce them; they are not reported as zero. Normalized zero counts mean that no
records from that source were normalized.

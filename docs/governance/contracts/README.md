# BAO-02/03 contracts (v1)

These public, versioned contracts contain identifiers and sanitized references only. Do not put customer information, secrets, private Drive URLs, or commercial source material in fixtures or Git. Private task/decision registers remain the source of truth until an owner-approved cutover.

## Records

`task.schema.json`, `deliverable.schema.json`, `handoff.schema.json`,
`evidence.schema.json`, and `approval.schema.json` define the wire formats.
All records carry a stable ID, schema version, revision, and UTC timestamp.
Review/approval is separate from authorship. An approval binds a task revision
and scope hash; a changed revision or scope invalidates it.

## Checks

Run offline using Python's standard library:

```sh
python scripts/bao_contracts.py
```

The test fixtures cover malformed records, deterministic deduplication,
duplicate IDs with identical content, divergent revisions, and competing
reviews. This is a local contract prototype, not a connected Drive importer,
authoritative task ledger, or accepted governance process. Import integration
must be read-only, authorized, source-permission respecting, and fail to a
review queue on conflicts; no last-write-wins.

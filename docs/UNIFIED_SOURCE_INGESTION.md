# Unified source ingestion — candidate runbook

Release status: **not qualified for production**. Do not switch the existing deployment to this branch until all gates pass.

## Configuration and permissions

Merge the new sections from config.ini.example into the existing local configuration. Keep explicit native_table/chunk_table names when migrating existing data. Without overrides, POSTGRES.folder derives native_pages_<folder> and doc_chunks_<folder>. A new dataset must not collide with a legacy chunk table.

PATHS.source_type selects exactly one source: nas, s3, postgres. Remote modes require the existing multilingual_v1 text contract, no legacy JSONL inventory, and an existing isolated S3.temp_dir. Use an IAM role or existing AWS profile; S3 direct discovery needs s3:ListBucket, both remote modes need s3:GetObject and (for versioned GET) s3:GetObjectVersion. KMS-encrypted objects may require kms:Decrypt. No source object writes or deletes. Limit permissions to approved buckets/prefixes.

POSTGRES_SOURCE:
- schema, table, path_column=file_path, filename_column=r_object_id
- path_mode=uri for exact s3://bucket/key, prefix to append the filename. No implicit guessing or URL decoding.
- row_id_column optional stable upstream ID; without it identical references share a provenance key but each input row receives a receipt.
- fetch_size controls server-side cursor buffering, not total rows.
- host, port, database, user, password optionally override destination connection. Use a SELECT-only database role. Never configure the upstream inventory as a destination relation.
- The destination chunk companion _source_refs preserves distinct inventory reference metadata without growing chunk JSON indefinitely.

## Launch

Use ./start.sh for ingestion. The existing --translate, --embed, --embed --once and --translate --embed commands remain separate; provider authorizations are unchanged. For nohup use:
    nohup ./start.sh > ingestion.log 2>&1 &
    tail -f ingestion.log

## Storage and recovery

Remote downloads are made only after capture admission and byte reservation, using conditional GET and SHA-256. Source filenames are private spool names, not document identities. They are released after verified native capture because deferred OCR reads retained page evidence and materialization reads PostgreSQL. Failed or partial downloads are also released after readers close. Restart reconciles known orphan spool directories with file locks. Unknown entries are not deleted.

Keep the spool, evidence and receipt roots disjoint. Never manually remove active spool directories, original sources or database OCR records. A disk pressure or source authentication error needs operator investigation. Re-run the same source after resolving faults. Use logs and the receipt JSONL to reconcile discovered/processed/invalid/unsupported/failed/successful/skipped records. A 403 can conceal a missing S3 key; the error classification deliberately does not claim that it exists.

## Release gates and known limitations

This is a candidate, not an SLA or qualification report. Remote GETs run in a shared, config-driven thread pool; each transfer reserves a native admission slot and its expected bytes. The same low-level S3 client is reused for paginated listing, HEAD and GET. Independently benchmark and qualify transfer concurrency. OCR retry scheduling and exact asset-set verification now have candidate fixes. Raster occurrence counts are soft thresholds and every fragment remains preserved. Newly managed failed derivatives are discarded after readers finish; unknown/previously retained evidence is not automatically adopted. Extreme-page byte-budget fallback, derivative crash recovery and authorized failed-evidence TTL support remain release blockers. Existing evidence retention authorization and source-level coverage checks are not bypassed. Do not purge unknown or unresolved evidence. Actual AWS IAM, production DB, provider quotas, 50 unique public regulatory PDF/DOCX documents, cross-mode output fidelity, crash recovery and measured stage throughput require qualification. No synthetic document corpus substitutes for the 50-document qualification.

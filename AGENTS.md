# Repository working instructions

## Start here — preserve session continuity

Read [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) first on the current qualification PR branch. It records the exact last observed code/CI revision, completed work, evidence, open blockers and ordered next actions. Then use [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/OPERATIONS.md](docs/OPERATIONS.md), [docs/PRODUCTION_QUALIFICATION.md](docs/PRODUCTION_QUALIFICATION.md) and [docs/GCP_QUOTAS.md](docs/GCP_QUOTAS.md) for the current contracts, commands and release gates.

- Confirm live PR/head/base/CI and inspect actual files and diffs before edits. Work on the existing qualification branch/PR specified in the status document; do not assume default branch or previous-chat context is current.
- Separate verified evidence from implemented-but-unqualified work, failed tests, blocked tests, pending and not-run work. Record exact command, revision, input SHA-256, result, run/job ID and scope as available. No invented test evidence, physical page counts, source files, throughput or deployment claims. Test success, synthetic stress and mocked providers are not independent real-document semantic validation.
- Keep the existing bounded ingestion stages and PostgreSQL retrieval contract. No new physical schema objects or field semantics, unapproved quotas, new provider/service, blind reprocessing, destructive cleanup or production rollout. Preserve source lineage, checkpoints and valid publications. Follow explicit operator approval for changes to live state.
- Prefer narrow, maintainable changes and existing mechanisms. Validate all required real-source fidelity and throughput gates; retain unresolved elements and report missing evidence instead of guessing. Never weaken a guard just to obtain a green test.
- At the end of each work session, update `docs/PROJECT_STATUS.md` and affected qualification/operations docs with verified changes, current code/CI revision, observed outcomes, blockers and the next executable action. Do not mark release qualified without evidence and approval.

These instructions apply to the qualification work described in the current status document; approved owner decisions supersede the recorded snapshot.

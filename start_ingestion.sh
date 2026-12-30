#!/usr/bin/env bash
# Compatibility entry point: use the same ingestion checks and local lock.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
exec bash start.sh --ingest "$@"

#!/usr/bin/env bash
# Streaming PDF/DOCX ingestion, translation backfill, or fast embeddings.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
MODE=ingest
INGEST=0; TRANSLATE=0; EMBED=0; ONCE=0; RETRY=0
for arg in "$@"; do
  case "$arg" in
    --ingest) INGEST=1 ;;
    --translate) TRANSLATE=1 ;;
    --embed) EMBED=1 ;;
    --once) ONCE=1 ;;
    --retry-failed) RETRY=1 ;;
    -h|--help) echo 'Usage: ./start.sh [--ingest | --translate [--retry-failed] | --embed [--once] | --translate --embed]'; exit 0 ;;
    *) echo 'Unknown argument; use --help' >&2; exit 2 ;;
  esac
done
if (( (INGEST && (TRANSLATE || EMBED)) || (ONCE && !EMBED) || (RETRY && (!TRANSLATE || EMBED)) )); then
  echo 'Unsupported combination; use --help' >&2; exit 2
fi
STAGES=()
if (( TRANSLATE )); then STAGES+=(--translate); MODE=translate; fi
if (( EMBED )); then
  STAGES+=(--embed)
  if (( TRANSLATE )); then MODE=translate-embed; else MODE=embed; fi
fi
if (( RETRY )); then STAGES+=(--retry-failed); fi
if (( EMBED && !TRANSLATE && !ONCE )); then STAGES+=(--watch "${EMBED_WATCH_SECONDS:-15}"); fi
export DISPOSAL_REF="${DISPOSAL_REF:-}"
if [[ -z "${PY:-}" ]]; then
  if [[ -x .venv/bin/python ]]; then PY="$PWD/.venv/bin/python"
  elif [[ -x venv/bin/python ]]; then PY="$PWD/venv/bin/python"
  else PY=python3; fi
fi
mkdir -p logs
# Combined mode takes the same local locks as the individual launchers.
if (( TRANSLATE )); then
  exec 8>logs/start_translate.lock
  flock -n 8 || { echo 'Translation launcher already running in this checkout.' >&2; exit 2; }
fi
if (( EMBED )); then
  exec 9>logs/start_embed.lock
  flock -n 9 || { echo 'Embedding launcher already running in this checkout.' >&2; exit 2; }
fi
if [[ "$MODE" == ingest ]]; then
  exec 9>logs/start_ingest.lock
  flock -n 9 || { echo 'Ingestion launcher already running in this checkout.' >&2; exit 2; }
fi
RUN_DIR=$(mktemp -d "logs/${MODE}-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")
echo "Log: $RUN_DIR/console.log"
trap 'rc=$?; printf "exit_code=%s\n" "$rc" > "$RUN_DIR/result.txt"; echo "Exit: $rc; results: $RUN_DIR"' EXIT
(
  if [[ "$MODE" != ingest ]]; then
    /usr/bin/time -p "$PY" -u production.py "${STAGES[@]}" --apply || exit $?
    exit 0
  fi
  "$PY" -u production.py init --apply || exit $?
  # run performs the post-init preflight itself, before processing.
  EXTRA_DISPOSAL=()
  if [[ -n "$DISPOSAL_REF" ]]; then EXTRA_DISPOSAL+=(--disposal-policy-reference "$DISPOSAL_REF"); fi
  /usr/bin/time -p "$PY" -u production.py run --apply --dispose-after-text "${EXTRA_DISPOSAL[@]}" || exit $?
) 2>&1 | tee "$RUN_DIR/console.log"

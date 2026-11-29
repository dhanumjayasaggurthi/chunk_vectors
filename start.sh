#!/usr/bin/env bash
# One entry point for a bounded PDF pilot, translation backfill, or fast embeddings.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
MODE=ingest
case "${1:-}" in
  ''|--ingest) ;;
  --translate) MODE=translate ;;
  --embed) MODE=embed ;;
  -h|--help) echo 'Usage: bash start.sh [--ingest | --translate [--retry-failed] | --embed [--once]]'; exit 0 ;;
  *) echo 'Unknown mode; use --help' >&2; exit 2 ;;
esac
if (( $# )); then shift; fi
EXTRA=()
case "$MODE:${1:-}" in
  translate:--retry-failed) EXTRA=(--retry-failed); shift ;;
  embed:--once) EXTRA=(--rescan-source); shift ;;
  embed:) EXTRA=(--watch 15) ;;
esac
(( $# == 0 )) || { echo 'Unsupported arguments; use --help' >&2; exit 2; }
export DISPOSAL_REF="${DISPOSAL_REF:-}"
export EXPECTED_PDFS="${EXPECTED_PDFS:-10}"
if [[ -z "${PY:-}" ]]; then
  if [[ -x .venv/bin/python ]]; then PY="$PWD/.venv/bin/python"
  elif [[ -x venv/bin/python ]]; then PY="$PWD/venv/bin/python"
  else PY=python3; fi
fi
mkdir -p logs
exec 9>"logs/start_${MODE}.lock"
flock -n 9 || { echo 'Another launcher for this mode is running in this checkout.' >&2; exit 2; }
RUN_DIR=$(mktemp -d "logs/${MODE}-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")
echo "Log: $RUN_DIR/console.log"
trap 'rc=$?; printf "exit_code=%s\n" "$rc" > "$RUN_DIR/result.txt"; echo "Exit: $rc; results: $RUN_DIR"' EXIT
(
  if [[ "$MODE" == translate ]]; then
    "$PY" - <<'PY' || exit $?
from production import resolve_configuration
from deferred_translation import require_initialized
from reuse_materialize import verify_output
from pathlib import Path
d = resolve_configuration()
if not d["enable_translation"] or not d["translation"]:
    raise ValueError("Translation requires enable_translation=true and authorized_translation=true")
if d["translation"].get("language_routing", "provider") != "provider":
    raise ValueError("Use provider routing for this pilot")
if not Path(d["gcp_key"]).is_file():
    raise ValueError("Configured GCP credential file not found")
require_initialized(d["retrieval"])
if not verify_output(d["retrieval"]).get("source_binding"):
    raise ValueError("Source-bound retrieval output required")
print("Translation staging and output verified.", flush=True)
PY
    /usr/bin/time -p "$PY" -u production.py translate --apply "${EXTRA[@]}" || exit $?
    exit 0
  fi
  if [[ "$MODE" == embed ]]; then
    "$PY" - <<'PY' || exit $?
from production import resolve_configuration
d = resolve_configuration()
if not d["enable_embeddings"] or not d["authorized_embedding"] or d["limits"]["overlap_embeddings"]:
    raise ValueError("Independent embeddings require enable_embeddings=true, authorized_embedding=true, overlap_embeddings=false")
if d["limits"]["embedding_max_chunks"] or not d["retrieval"]["embedding"]["reuse_existing"]:
    raise ValueError("Independent embedding launcher requires uncapped reuse-existing mode")
PY
    "$PY" -u production.py embed-preview || exit $?
    /usr/bin/time -p "$PY" -u production.py embed --apply "${EXTRA[@]}" || exit $?
    exit 0
  fi
  INLINE=$("$PY" -c 'import configparser; c=configparser.ConfigParser(); c.read("config.ini"); print(int(c["PIPELINE"].getboolean("enable_translation", fallback=True)))') || exit $?
  export INLINE
  "$PY" - <<'PY' || exit $?
import json, os, shutil
from pathlib import Path
from production import resolve_configuration, preflight
from evidence_lifecycle import validate_isolation
from retention_batch import iter_inventory, iter_source_files, _expired
from corpus_census import census_paths
from deferred_translation import names as pending_names
from profile_store import _safe_identifier
from db import get_conn

expected = int(os.environ["EXPECTED_PDFS"])
if not 1 <= expected <= 100:
    raise ValueError("EXPECTED_PDFS must be 1..100 for this bounded pilot")
d = resolve_configuration()
if d["enable_translation"] != (os.environ["INLINE"] == "1"):
    raise ValueError("Translation switch changed during startup")
if d["enable_embeddings"] or d["limits"]["overlap_embeddings"]:
    raise ValueError("Pilot requires enable_embeddings=false and overlap_embeddings=false")
if not d["authorized_ocr"] or not d["visual_llm"] or (d["enable_translation"] and not d["translation"]):
    raise ValueError("Required OCR, visual and enabled translation processing must be authorized")
if d["enable_translation"] and d["translation"].get("language_routing", "provider") != "provider":
    raise ValueError("Use qualified provider routing for this pilot")
if d["batch"]["max_documents"] < expected:
    raise ValueError("Batch max_documents is smaller than expected PDF count")
if d["enable_translation"]:
    validate_isolation(d, os.environ["DISPOSAL_REF"], fresh=True, text_only=True)
else:
    root = d["evidence"].resolve(strict=True)
    if root == root.parent or d["evidence"].is_symlink() or any(root.iterdir()):
        raise ValueError("Deferred pilot requires an empty dedicated evidence root")
    for key in ("source", "receipts", "inventory"):
        if d.get(key) is not None:
            other = d[key].resolve(strict=True)
            if root == other or root in other.parents or other in root.parents:
                raise ValueError("Evidence root must be disjoint from source and receipts")
    print("Deferred translation: evidence retained until English publication; cleanup is separate.", flush=True)
reserve = d["batch"].get("staging_min_free_gib", 0)
if not reserve or shutil.disk_usage(d["evidence"]).free <= reserve * 1024**3:
    raise ValueError("Configure a positive runtime staging reserve with available headroom")
if d["inventory"]:
    with d["inventory"].open("rb") as stream:
        rows = list(iter_inventory(stream, {**d["batch"], "max_documents": expected}))
else:
    rows = [{"path": str(p)} for p in iter_source_files(d["source"], expected + 1)]
paths = [Path(r["path"]) for r in rows]
source = d["source"].resolve(strict=True)
if (len(paths) != expected or len({p.resolve() for p in paths}) != expected
        or any(p.is_symlink() or not p.resolve().is_relative_to(source) or p.suffix.lower() != ".pdf" for p in paths)
        or any(_expired(r, d["batch"]) for r in rows)):
    raise ValueError("Expected exactly the configured number of distinct, nonexpired PDFs under the source root")
census = census_paths(paths, 1)
print(json.dumps({"pilot_census": census}, indent=2), flush=True)
if census["errors"] or census["pdf_documents"] != expected:
    raise ValueError("PDF census failed")
report = preflight(d, before_init=True)
print(json.dumps(report, indent=2), flush=True)
# Refuse populated destinations (including abandoned work or pending translation).
# The pilot is not a recovery command and never truncates or overwrites data.
relations = [_safe_identifier(s) + "." + _safe_identifier(t) for s, t in d["relations"]]
relations.extend(pending_names(d["retrieval"]).values())
conn = get_conn()
try:
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT set_config('statement_timeout',%s,true)", (str(d["limits"]["preflight_statement_timeout_ms"]),))
        for relation in relations:
            cur.execute("SELECT to_regclass(%s)", (relation,))
            if cur.fetchone()[0] is not None:
                cur.execute(f"SELECT EXISTS (SELECT 1 FROM {relation})")
                if cur.fetchone()[0]:
                    raise ValueError("Pilot destination already contains data; use fresh tables or scoped recovery")
finally:
    conn.rollback()
    conn.close()
print("Pilot checks passed; initialize/verify destination and start.", flush=True)
PY
  "$PY" -u production.py init --apply || exit $?
  # run performs the post-init preflight itself, before processing.
  if [[ "$INLINE" == 1 ]]; then
    /usr/bin/time -p "$PY" -u production.py run --apply --dispose-after-text \
      --disposal-policy-reference "$DISPOSAL_REF" || exit $?
  else
    /usr/bin/time -p "$PY" -u production.py run --apply || exit $?
  fi
) 2>&1 | tee "$RUN_DIR/console.log"

#!/usr/bin/env bash
# PDF ingestion, translation backfill, or fast embeddings.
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

d = resolve_configuration()
if d["enable_translation"] != (os.environ["INLINE"] == "1"):
    raise ValueError("Translation switch changed during startup")
if d["enable_embeddings"] or d["limits"]["overlap_embeddings"]:
    raise ValueError("Pilot requires enable_embeddings=false and overlap_embeddings=false")
if not d["authorized_ocr"] or not d["visual_llm"] or (d["enable_translation"] and not d["translation"]):
    raise ValueError("Required OCR, visual and enabled translation processing must be authorized")
if d["enable_translation"] and d["translation"].get("language_routing", "provider") != "provider":
    raise ValueError("Use qualified provider routing for this pilot")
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
# The assigned workload and active batch profile determine the document count.
max_docs = d["batch"]["max_documents"]
if d["inventory"]:
    with d["inventory"].open("rb") as stream:
        rows = list(iter_inventory(stream, d["batch"]))
else:
    rows = [{"path": str(p)} for p in iter_source_files(d["source"], max_docs + 1)]
paths = [Path(r["path"]) for r in rows]
source = d["source"].resolve(strict=True)
discovered = len(paths)
if not discovered:
    raise ValueError("No source documents found")
if discovered > max_docs:
    raise ValueError("Source count exceeds configured batch max_documents; increase the approved limit or split the shard")
if len({p.resolve() for p in paths}) != discovered:
    raise ValueError("Duplicate source paths found")
if any(p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(source)
       or p.suffix.lower() != ".pdf" for p in paths):
    raise ValueError("Source must contain valid PDFs under the configured source root")
if any(_expired(r, d["batch"]) for r in rows):
    raise ValueError("Expired inventory documents found")
print(f"Discovered {discovered} PDFs (batch limit: {max_docs})", flush=True)
# Serial metadata-only census: no worker spawning from the stdin entry point.
census = census_paths(paths, 1)
print(json.dumps({"pilot_census": census}, indent=2), flush=True)
if census["errors"] or census["pdf_documents"] != discovered:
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

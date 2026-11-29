#!/usr/bin/env bash
# Bounded, fresh PDF text-ingestion benchmark. Configuration stays in config.ini.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
: "${DISPOSAL_REF:?Set your authorized temporary-evidence disposal reference}"
export DISPOSAL_REF
export EXPECTED_PDFS="${EXPECTED_PDFS:-10}"
if [[ -z "${PY:-}" ]]; then
  if [[ -x .venv/bin/python ]]; then PY="$PWD/.venv/bin/python"
  elif [[ -x venv/bin/python ]]; then PY="$PWD/venv/bin/python"
  else PY=python3; fi
fi
mkdir -p logs
exec 9>logs/start_ingestion.lock
flock -n 9 || { echo 'Another start_ingestion.sh is running in this checkout.' >&2; exit 2; }
RUN_DIR=$(mktemp -d "logs/ingestion-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")
echo "Log: $RUN_DIR/console.log"
trap 'rc=$?; printf "exit_code=%s\n" "$rc" > "$RUN_DIR/result.txt"; echo "Exit: $rc; results: $RUN_DIR"' EXIT
(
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
if not d["enable_translation"] or d["enable_embeddings"] or d["limits"]["overlap_embeddings"]:
    raise ValueError("Pilot requires inline translation and independent embeddings: enable_translation=true, enable_embeddings=false, overlap_embeddings=false")
if not d["translation"] or not d["authorized_ocr"] or not d["visual_llm"]:
    raise ValueError("Required translation, OCR and visual processing must be authorized")
if d["translation"].get("language_routing", "provider") != "provider":
    raise ValueError("Use qualified provider routing for this pilot")
if d["batch"]["max_documents"] < expected:
    raise ValueError("Batch max_documents is smaller than expected PDF count")
validate_isolation(d, os.environ["DISPOSAL_REF"], fresh=True, text_only=True)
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
  /usr/bin/time -p "$PY" -u production.py run --apply --dispose-after-text \
    --disposal-policy-reference "$DISPOSAL_REF" || exit $?
) 2>&1 | tee "$RUN_DIR/console.log"

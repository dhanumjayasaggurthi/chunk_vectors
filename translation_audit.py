"""Read-only aggregate audit of the configured English retrieval destination.

Optional --write-proof creates a new hash-only file, not source text. Use only
with explicit authorization to reuse the prior provider outputs. No provider
calls, database writes, or changes to existing publications.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
import re

from translation_stage import LANGUAGE, translation_fingerprint


def audit_rows(rows, identity, *, router=None):
    # Optional local shadow evaluation against already published provider
    # responses. Keep a bounded hash-to-decision cache, never native strings.
    from collections import OrderedDict
    from time import monotonic
    started=monotonic()
    decisions=OrderedDict()
    routing=Counter()
    counts=Counter()
    languages=Counter()
    eligible=Counter()
    conflicts=set()
    eligible_chars={}
    for native, english, trans, kind in rows:
        counts["rows"]+=1
        trans=trans if isinstance(trans,dict) else {}
        language=trans.get("source_language")
        languages[language if isinstance(language,str) and LANGUAGE.fullmatch(language)
                  else "unknown"]+=1
        if kind=="visual_model":
            counts["model_rows"]+=1
            continue
        if not isinstance(native,str) or not native.strip():
            counts["missing_native"]+=1
            continue
        digest=hashlib.sha256(native.encode()).hexdigest()
        counts["native_or_ocr_characters"]+=len(native)
        if language=="en" and native!=english:
            counts["english_changed_native_rows"]+=1
        if language!="en":
            counts["non_english_native_rows"]+=1
            if native!=english:
                counts["non_english_changed_native_rows"]+=1
        if (router is not None and trans.get("provider")=="google-translate-v2"
                and trans.get("fingerprint")==identity
                and trans.get("source_text_sha256")==digest
                and trans.get("target_language")=="en"
                and not trans.get("route")):
            unchanged=language=="en" and native==english
            routing["reference_rows"]+=1
            routing["reference_characters"]+=len(native)
            routing["reference_unchanged_english_rows"]+=int(unchanged)
            if digest not in decisions:
                decisions[digest]=router.is_english(native)
                routing["detector_calls"]+=1
                if len(decisions)>32768:
                    decisions.popitem(last=False)
            else:
                decisions.move_to_end(digest)
            if decisions[digest]:
                routing["candidate_rows"]+=1
                routing["candidate_characters"]+=len(native)
                routing["provider_disagreements"]+=int(not unchanged)
                routing["provider_disagreement_characters"]+=len(native) if not unchanged else 0
                routing["non_english_label_candidates"]+=int(language!="en")
                routing["changed_text_candidates"]+=int(native!=english)
        if (trans.get("provider")=="google-translate-v2"
                and trans.get("fingerprint")==identity
                and trans.get("source_text_sha256")==digest
                and trans.get("target_language")=="en"
                and trans.get("status")=="ENGLISH_SOURCE"
                and language=="en" and native==english
                and not trans.get("route")):
            eligible[digest]+=1
            eligible_chars[digest]=len(native)
            counts["prior_unchanged_english_rows"]+=1
        else:
            conflicts.add(digest)
            counts["other_native_or_ocr_rows"]+=1
    hashes=sorted(set(eligible)-conflicts)
    counts["exact_english_reusable_rows"]=sum(eligible[h] for h in hashes)
    counts["exact_english_unique_inputs"]=len(hashes)
    counts["exact_english_reusable_characters"]=sum(eligible[h]*eligible_chars[h] for h in hashes)
    counts["conflicting_english_digests"]=len(set(eligible)&conflicts)
    report={"counts":dict(counts),"reported_source_languages":dict(languages)}
    if router is not None:
        report["local_routing_evaluation"]={**dict(routing),"router_fingerprint":router.fingerprint,
            "elapsed_seconds":round(monotonic()-started,3),
            "scope":"Prior provider-backed rows only; disagreements require semantic review, not automatic certification"}
    return report,hashes


def audit_destination(profile,source_table=None,source_profile_hash=None):
    """Explicit same-schema source override, never changes runtime destinations."""
    from reuse_materialize import identifiers
    from profile_store import _safe_identifier
    names=identifiers(profile)
    if (source_table is None)!=(source_profile_hash is None):
        raise ValueError("Supply both source table and source profile hash")
    if source_table is None:
        return names,profile["_fingerprint"]
    if len(source_table)>48 or not re.fullmatch(r"[0-9a-f]{64}",source_profile_hash):
        raise ValueError("Invalid audit source table or profile hash")
    names={**names,"table":names["schema"]+"."+_safe_identifier(source_table),
           "status":names["schema"]+"."+_safe_identifier(source_table+"_status")}
    return names,source_profile_hash


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-proof",help="New approved hash-only manifest path; never overwrite")
    parser.add_argument("--source-table",help="Existing retrieval table in configured retrieval schema")
    parser.add_argument("--source-profile-hash",help="Expected source table profile fingerprint")
    parser.add_argument("--evaluate-local-routing",action="store_true",
                        help="Read-only offline comparison against prior provider responses; no API calls")
    args=parser.parse_args()
    router=None
    if args.evaluate_local_routing:
        from language_routing import make_router
        router=make_router()
    from production import resolve_configuration
    from db import get_conn
    d=resolve_configuration()
    if not d["translation"]:
        raise ValueError("Translation configuration required for audit")
    identity=translation_fingerprint(provider="google-translate-v2",
            model=d["translation"]["model"],glossary_version="en-auto-source-v1")
    names,source_profile_hash=audit_destination(d["retrieval"],args.source_table,args.source_profile_hash)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute(f"""WITH actual AS (
                SELECT doc_id,count(*) AS n,
                  count(*) FILTER (WHERE profile_hash IS DISTINCT FROM %s) AS foreign_count
                FROM {names['table']} GROUP BY doc_id)
                SELECT count(*) FILTER (WHERE a.doc_id IS NULL OR s.doc_id IS NULL
                     OR a.n IS DISTINCT FROM s.chunk_count OR a.foreign_count<>0
                     OR s.profile_hash IS DISTINCT FROM %s),count(a.doc_id)
                FROM actual a FULL OUTER JOIN {names['status']} s USING(doc_id)""",
                (source_profile_hash,source_profile_hash))
            mismatch,documents=cur.fetchone()
        if mismatch or not documents:
            raise ValueError("Empty or mismatched publication; refusing proof audit")
        with conn.cursor(name="translation_audit_read") as cur:
            cur.itersize=256
            cur.execute(f"""SELECT native_text,chunk_text,
                    chunk_metadata->'translation',chunk_metadata->>'source_kind'
                    FROM {names['table']}""")
            report,hashes=audit_rows(cur,identity,router=router)
    finally:
        conn.rollback()
        conn.close()
    report.update(documents=documents,provider_fingerprint=identity,
                  source_table=names["table"],source_profile_hash=source_profile_hash,
                  scope="published rows only; not corpus coverage or independent language certification",
                  cloud_calls=False,database_writes=False)
    if args.write_proof:
        payload=json.dumps({"version":1,"provider_fingerprint":identity,
                            "sha256":hashes},sort_keys=True,separators=(",",":"))+"\n"
        if len(payload.encode())>16*1024*1024:
            raise ValueError("English proof exceeds byte limit")
        fd=os.open(args.write_proof,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            stream.write(payload)
        report["proof_written"]=True
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()

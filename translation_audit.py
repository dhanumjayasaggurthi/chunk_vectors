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

from translation_stage import LANGUAGE, translation_fingerprint


def audit_rows(rows, identity):
    counts=Counter()
    languages=Counter()
    eligible=Counter()
    conflicts=set()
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
        if (trans.get("provider")=="google-translate-v2"
                and trans.get("fingerprint")==identity
                and trans.get("source_text_sha256")==digest
                and trans.get("target_language")=="en"
                and trans.get("status")=="ENGLISH_SOURCE"
                and language=="en" and native==english
                and not trans.get("route")):
            eligible[digest]+=1
            counts["prior_unchanged_english_rows"]+=1
        else:
            conflicts.add(digest)
            counts["other_native_or_ocr_rows"]+=1
    hashes=sorted(set(eligible)-conflicts)
    counts["exact_english_reusable_rows"]=sum(eligible[h] for h in hashes)
    counts["exact_english_unique_inputs"]=len(hashes)
    counts["conflicting_english_digests"]=len(set(eligible)&conflicts)
    return {"counts":dict(counts),"reported_source_languages":dict(languages)},hashes


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-proof",help="New approved hash-only manifest path; never overwrite")
    args=parser.parse_args()
    from production import resolve_configuration
    from reuse_materialize import identifiers
    from db import get_conn
    d=resolve_configuration()
    if not d["translation"]:
        raise ValueError("Translation configuration required for audit")
    identity=translation_fingerprint(provider="google-translate-v2",
            model=d["translation"]["model"],glossary_version="en-auto-source-v1")
    names=identifiers(d["retrieval"])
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
                (d["retrieval"]["_fingerprint"],d["retrieval"]["_fingerprint"]))
            mismatch,documents=cur.fetchone()
        if mismatch:
            raise ValueError("Publication mismatch; refusing proof audit")
        with conn.cursor(name="translation_audit_read") as cur:
            cur.itersize=256
            cur.execute(f"""SELECT native_text,chunk_text,
                    chunk_metadata->'translation',chunk_metadata->>'source_kind'
                    FROM {names['table']}""")
            report,hashes=audit_rows(cur,identity)
    finally:
        conn.rollback()
        conn.close()
    report.update(documents=documents,provider_fingerprint=identity,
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

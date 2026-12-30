"""Additive metadata-only processing of source-bound published documents.

No DDL, provider calls, document downloads, rechunking or vector writes.
A separate profile namespace deliberately does not alter ingestion identity.
"""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from metadata_extractor import _convert, _pattern, _group

NS = "metadata_extensions"
KEY = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")


def load_rules(path):
    path = Path(path)
    if path.stat().st_size > 128 * 1024:
        raise ValueError("Metadata profile too large")
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("Duplicate profile key")
            out[key] = value
        return out
    p = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    if not isinstance(p, dict) or set(p)-{"name","version","document","chunk","max_values_per_field","max_metadata_bytes"}:
        raise ValueError("Invalid metadata extension profile")
    if type(p.get("version")) is not int or p["version"] != 1 or not KEY.fullmatch(p.get("name", "")):
        raise ValueError("Invalid metadata profile name/version")
    cap = p.get("max_values_per_field", 256)
    if type(cap) is not int or not 1 <= cap <= 10000:
        raise ValueError("Invalid max_values_per_field")
    p["max_values_per_field"] = cap
    byte_cap=p.setdefault("max_metadata_bytes",65536)
    if type(byte_cap) is not int or not 1024<=byte_cap<=1048576:
        raise ValueError("Invalid max_metadata_bytes")
    for level in ("document", "chunk"):
        rules = p.setdefault(level, {})
        if not isinstance(rules, dict) or len(rules)>100:
            raise ValueError("Invalid metadata rules")
        for name, rule in rules.items():
            if not KEY.fullmatch(name) or not isinstance(rule,dict) or set(rule)-{"method","pattern","label","group","groups","type","allowed_values","match_policy","first_pages","required","enabled"}:
                raise ValueError("Invalid metadata rule: "+name)
            if rule.get("method") not in ("regex","label") or rule.get("match_policy","all") not in ("all","unique","first"):
                raise ValueError("Invalid method/match_policy: "+name)
            for flag in ("required","enabled"):
                if flag in rule and type(rule[flag]) is not bool:
                    raise ValueError("Invalid flag: "+name)
            if "first_pages" in rule and (level!="document" or type(rule["first_pages"]) is not int or not 1<=rule["first_pages"]<=100000):
                raise ValueError("Invalid first_pages: "+name)
            arg = rule.get("pattern" if rule["method"]=="regex" else "label")
            if not isinstance(arg,str) or not 1<=len(arg)<=300:
                raise ValueError("Invalid pattern/label: "+name)
            compiled = _pattern(rule)
            if rule.get("type","string") not in ("string","enum","integer","number","date","boolean"):
                raise ValueError("Invalid type: "+name)
            if "allowed_values" in rule and (not isinstance(rule["allowed_values"],list) or len(rule["allowed_values"])>100):
                raise ValueError("Invalid allowed_values: "+name)
            if rule.get("type")=="enum" and not rule.get("allowed_values"):
                raise ValueError("Enum requires allowed_values: "+name)
            if "groups" in rule:
                groups=rule["groups"]
                if (rule["method"]!="regex" or "group" in rule or "type" in rule or "allowed_values" in rule
                        or not isinstance(groups,dict) or not groups or len(groups)>16
                        or any(not KEY.fullmatch(k) or type(v) is not int or not 1<=v<=compiled.groups for k,v in groups.items())):
                    raise ValueError("Invalid paired capture groups: "+name)
            elif "group" in rule and (rule["method"]!="regex" or type(rule["group"]) is not int or not 0<=rule["group"]<=compiled.groups):
                raise ValueError("Invalid group: "+name)
    if not any(r.get("enabled",True) for level in ("document","chunk") for r in p[level].values()):
        raise ValueError("No enabled metadata rules")
    digest=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    return p,digest


class Collector:
    """One source pass; retain one evidence occurrence per distinct match."""
    def __init__(self,rules,cap):
        self.rules={n:(r,_pattern(r)) for n,r in rules.items() if r.get("enabled",True)}
        self.found={n:{} for n in self.rules}
        self.cap=cap

    def add(self,text,locator):
        if not isinstance(text,str):
            raise ValueError("Invalid source text")
        for name,(rule,pattern) in self.rules.items():
            page=locator.get("page")
            if "first_pages" in rule and (page is None or page>rule["first_pages"]):
                continue
            found=self.found[name]
            policy=rule.get("match_policy","all")
            if policy=="first" and found:
                continue
            for match in pattern.finditer(text):
                if "groups" in rule:
                    raw={key:match.group(index) for key,index in rule["groups"].items()}
                    if any(not v or not v.strip() for v in raw.values()):
                        continue
                    value={k:v.strip() for k,v in raw.items()}
                    start,end=match.span()
                else:
                    group=_group(match,rule)
                    raw=match.group(group)
                    if not raw or not raw.strip():
                        continue
                    value=_convert(raw,rule)
                    start,end=match.span(group)
                # Unique preserves the full capture tuple (including paired fields).
                identity=match.groups() if policy=="unique" and match.re.groups else value
                key=json.dumps(identity,sort_keys=True,allow_nan=False)
                if key not in found:
                    if len(found)>=self.cap:
                        raise ValueError("Metadata distinct-value limit exceeded: "+name)
                    found[key]=(value,{**locator,"method":rule["method"],"text_start":start,"text_end":end,"value":value})
                if policy=="first":
                    break

    def result(self):
        values,evidence={},{}
        for name,(rule,_) in self.rules.items():
            pairs=list(self.found[name].values())
            policy=rule.get("match_policy","all")
            if not pairs or (policy=="unique" and len(pairs)!=1):
                if rule.get("required",False):
                    raise ValueError("Required metadata missing or ambiguous: "+name)
                continue
            values[name]=[v for v,e in pairs] if policy=="all" else pairs[0][0]
            evidence[name]=[e for v,e in pairs] if policy=="all" else pairs[0][1]
        return values,evidence


def chunk_locator(cid,fmt,page,end_page,meta,text):
    if text is None or meta.get("source_kind") in ("visual_model","table_summary"):
        return None
    if fmt=="docx":
        if page is not None or not meta.get("logical_spans"):
            raise ValueError("Missing DOCX logical evidence")
        return {"source_kind":"docx_native","chunk_id":cid,"page":None,"coordinate_space":"native_text","source_facts_verified":False}
    if meta.get("source_kind")=="ocr":
        prov=meta.get("source_provenance") or {}
        if page is None or page!=end_page or not prov.get("asset_id") or not prov.get("ocr_hash"):
            raise ValueError("Missing OCR provenance")
        return {"source_kind":"ocr","chunk_id":cid,"page":page,"coordinate_space":"native_text","asset_id":prov["asset_id"],"ocr_hash":prov["ocr_hash"],"confidence":prov.get("confidence"),"source_facts_verified":False}
    return {"source_kind":"native_chunk","chunk_id":cid,"page_start":page,"page_end":end_page,"coordinate_space":"native_text"}


def refresh_one(d,native,output,doc,p,digest,*,apply=False,force=False,show=False):
    from db import get_conn
    from profile_store import profile_document_lock
    q=d["retrieval"]
    with profile_document_lock(doc,q["_fingerprint"]) as acquired:
        if not acquired:
            return {"status":"BUSY"}
        conn=get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + (" READ ONLY" if not apply else ""))
                cur.execute("SELECT set_config('lock_timeout','5s',true)")
                marker_sql=f"SELECT source_hash,source_binding,chunk_count FROM {output['status']} WHERE doc_id=%s AND profile_hash=%s"
                params=(doc,q["_fingerprint"])
                cur.execute(marker_sql,params)
                marker=cur.fetchone()
                if not marker or not isinstance(marker[1],dict) or marker[2]<=0:
                    raise ValueError("Missing source-bound publication")
                source_hash,binding,expected=marker
                fmt=binding.get("format")
                if fmt=="pdf":
                    cur.execute(f"SELECT source_hash,extraction_hash,page_count,completed_at FROM {native['docs']} WHERE doc_id=%s"+(" FOR SHARE" if apply else ""),(doc,))
                    version=cur.fetchone()
                    if version!=(binding["source_sha256"],binding["extraction_hash"],binding["physical_pages"],datetime.fromisoformat(binding["native_completed_at"])):
                        raise ValueError("Native source version mismatch")
                elif fmt!="docx":
                    raise ValueError("Unsupported source binding")
                cur.execute(marker_sql+(" FOR UPDATE" if apply else ""),params)
                if cur.fetchone()!=marker:
                    raise ValueError("Publication changed during metadata refresh")
                cur.execute(f"SELECT metadata_evidence #> %s::text[] FROM {output['table']} WHERE doc_id=%s AND chunk_index=0",([NS,p["name"]],doc))
                prior=cur.fetchone()
                if not force and prior and isinstance(prior[0],dict) and prior[0].get("profile_sha256")==digest and prior[0].get("publication_source_hash")==source_hash:
                    return {"status":"SKIPPED"}
                collector=Collector(p["document"],p["max_values_per_field"])
                if fmt=="pdf":
                    cur.execute(f"SELECT page_number,chunk_text,source_hash,extraction_hash FROM {native['published']} WHERE doc_id=%s ORDER BY page_number",(doc,))
                    page=0
                    while batch:=cur.fetchmany(64):
                        for number,text,sha,extraction in batch:
                            page+=1
                            if (number,sha,extraction)!=(page,binding["source_sha256"],binding["extraction_hash"]):
                                raise ValueError("Native page coverage/version mismatch")
                            collector.add(text,{"page":page,"source_kind":"native","coordinate_space":"assembled_native_page_text"})
                    if page!=binding["physical_pages"]:
                        raise ValueError("Incomplete native pages")
                cur.execute(f"SELECT chunk_id,chunk_index,profile_hash,native_text,page_start,page_end,chunk_metadata,document_metadata->%s,metadata_evidence->%s FROM {output['table']} WHERE doc_id=%s ORDER BY chunk_index",(NS,NS,doc))
                local=[]
                count=0
                while batch:=cur.fetchmany(128):
                    for cid,index,profile,text,page,end_page,meta,dm,ev in batch:
                        if index!=count or profile!=q["_fingerprint"] or not isinstance(meta,dict) or any(v is not None and not isinstance(v,dict) for v in (dm,ev,meta.get(NS))):
                            raise ValueError("Chunk coverage or extension namespace mismatch")
                        count+=1
                        locator=chunk_locator(cid,fmt,page,end_page,meta,text)
                        if locator and (fmt=="docx" or locator["source_kind"]=="ocr"):
                            collector.add(text,locator)
                        if p["chunk"]:
                            one=Collector(p["chunk"],p["max_values_per_field"])
                            if locator:
                                one.add(text,locator)
                                values,evidence=one.result()
                            else:
                                values,evidence={},{}
                            payload={"values":values,"evidence":evidence}
                            if len(json.dumps(payload,ensure_ascii=False,allow_nan=False).encode())>p["max_metadata_bytes"]:
                                raise ValueError("Chunk metadata byte limit exceeded")
                            local.append({"cid":cid,"payload":payload})
                if count!=expected:
                    raise ValueError("Published chunk coverage mismatch")
                values,evidence=collector.result()
                proof={"profile_sha256":digest,"publication_source_hash":source_hash,"fields":evidence}
                if len(json.dumps([values,proof],ensure_ascii=False,allow_nan=False).encode())>p["max_metadata_bytes"]:
                    raise ValueError("Document metadata byte limit exceeded")
                if apply:
                    # One update per row. Only our namespace changes; existing text,
                    # vectors, scalar metadata, translation and checkpoint remain intact.
                    common=f"""document_metadata=jsonb_set(c.document_metadata,'{{metadata_extensions}}',coalesce(c.document_metadata->%s,'{{}}'::jsonb)||jsonb_build_object(%s,%s::jsonb)),
                        metadata_evidence=jsonb_set(c.metadata_evidence,'{{metadata_extensions}}',coalesce(c.metadata_evidence->%s,'{{}}'::jsonb)||jsonb_build_object(%s,%s::jsonb))"""
                    common_params=(NS,p["name"],json.dumps(values,allow_nan=False),NS,p["name"],json.dumps(proof,allow_nan=False))
                    if local:
                        changed=0
                        for offset in range(0,len(local),200):
                            cur.execute(f"""UPDATE {output['table']} c SET {common},
                                chunk_metadata=jsonb_set(c.chunk_metadata,'{{metadata_extensions}}',coalesce(c.chunk_metadata->%s,'{{}}'::jsonb)||jsonb_build_object(%s,v.payload))
                                FROM jsonb_to_recordset(%s::jsonb) AS v(cid text,payload jsonb)
                                WHERE c.chunk_id=v.cid AND c.doc_id=%s AND c.profile_hash=%s""",
                                (*common_params,NS,p["name"],json.dumps(local[offset:offset+200],allow_nan=False),doc,q["_fingerprint"]))
                            changed+=cur.rowcount
                    else:
                        cur.execute(f"""UPDATE {output['table']} c SET {common},
                            chunk_metadata=c.chunk_metadata #- %s::text[] WHERE c.doc_id=%s AND c.profile_hash=%s""",
                            (*common_params,[NS,p["name"]],doc,q["_fingerprint"]))
                        changed=cur.rowcount
                    if changed!=expected:
                        raise ValueError("Metadata write coverage mismatch")
                result={"status":"UPDATED" if apply else "PREVIEW","chunks":count,"fields":len(values)}
                if show:
                    result.update(values=values,evidence=evidence)
            if apply:
                conn.commit()
            return result
        finally:
            conn.rollback()
            conn.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",required=True)
    target=parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--doc-id")
    target.add_argument("--all-docs",action="store_true")
    parser.add_argument("--max-docs",type=int,default=100,help="0 = all eligible documents")
    parser.add_argument("--after-doc-id",default="")
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--force",action="store_true")
    parser.add_argument("--show-values",action="store_true")
    args=parser.parse_args()
    if args.max_docs<0 or (args.show_values and (not args.doc_id or args.apply)):
        parser.error("Invalid scope: show-values is single-document preview only")
    p,digest=load_rules(args.profile)
    from production import resolve_configuration
    from reuse_materialize import verify_output
    from page_stage import names
    from db import get_conn
    from psycopg2 import Error as DatabaseError
    d=resolve_configuration()
    if d["retrieval"]["output"]["text_contract"]!="multilingual_v1":
        parser.error("Metadata refresh requires multilingual_v1")
    output=verify_output(d["retrieval"])
    native=names(d["capture"])
    counts=Counter(); last=args.after_doc_id; selected=0
    while True:
        if args.doc_id:
            ids=[args.doc_id] if not selected else []
        else:
            limit=min(100,args.max_docs-selected) if args.max_docs else 100
            if limit<=0:
                break
            conn=get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(f"""SELECT s.doc_id FROM {output['status']} s WHERE s.profile_hash=%s AND s.doc_id>%s
                        AND (%s OR NOT EXISTS (SELECT 1 FROM {output['table']} c WHERE c.doc_id=s.doc_id AND c.chunk_index=0
                        AND c.metadata_evidence #>> %s::text[]=%s AND c.metadata_evidence #>> %s::text[]=s.source_hash))
                        ORDER BY s.doc_id LIMIT %s""",(d["retrieval"]["_fingerprint"],last,args.force,[NS,p["name"],"profile_sha256"],digest,[NS,p["name"],"publication_source_hash"],limit))
                    ids=[r[0] for r in cur.fetchall()]
            finally:
                conn.rollback();conn.close()
        if not ids:
            break
        for doc in ids:
            try:
                result=refresh_one(d,native,output,doc,p,digest,apply=args.apply,force=args.force or bool(args.doc_id and not args.apply),show=args.show_values)
            except (ValueError,KeyError,TypeError) as exc:
                result={"status":"FAILED","error":type(exc).__name__}
            except DatabaseError as exc:
                if exc.pgcode not in ("40001","40P01","55P03"):
                    raise
                result={"status":"BUSY","error":exc.pgcode}
            counts[result["status"]]+=1; selected+=1; last=doc
            print(json.dumps({"doc_id":doc,**result},ensure_ascii=False),flush=True)
    print(json.dumps({"outcomes":dict(counts),"selected":selected,"last_doc_id":last,"apply":args.apply}),flush=True)
    return int(bool(counts["FAILED"] or counts["BUSY"]))


if __name__=="__main__":
    raise SystemExit(main())

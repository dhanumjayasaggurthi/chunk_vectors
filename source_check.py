"""Read-only bounded source inventory diagnostic; no downloads or target writes."""
import argparse
import configparser
from collections import Counter
from contextlib import closing, nullcontext
from itertools import islice
import json
from source_intake import source_settings, iter_postgres, inspect_remote, SourceError


def check(settings, sample, head_count, client=None, *, rows=None):
    counts, head = Counter(), Counter()
    checked = 0
    context = closing(iter_postgres(settings)) if rows is None else nullcontext(iter(rows))
    with context as stream:
        for row in islice(stream, sample):
            counts[row.get("source_error") or row["format"]] += 1
            if client is None or row.get("source_error") or checked >= head_count:
                continue
            checked += 1
            try:
                inspect_remote(row,client)
                head["ACCESSIBLE"] += 1
            except SourceError as exc:
                head[exc.code] += 1
                if exc.systemic:
                    break
    return {"sampled":sum(counts.values()),"formats_and_errors":dict(counts),
            "head_checked":checked,"head_outcomes":dict(head)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample",type=int,default=1000)
    parser.add_argument("--head",type=int,default=3)
    args=parser.parse_args()
    if not 1<=args.sample<=100000 or not 0<=args.head<=min(100,args.sample):
        parser.error("sample must be 1..100000; head must be 0..min(100,sample)")
    cfg=configparser.ConfigParser()
    if not cfg.read("config.ini",encoding="utf-8"):
        parser.error("Run from the repository directory containing config.ini")
    settings=source_settings(cfg)
    if settings["type"]!="postgres":
        parser.error("Source check requires PATHS.source_type=postgres")
    if args.head:
        from s3_crawler import make_source_client
        with closing(make_source_client(settings)) as client:
            result=check(settings,args.sample,args.head,client)
    else:
        result=check(settings,args.sample,0)
    print(json.dumps(result,indent=2))
    valid=sum(result["formats_and_errors"].get(f,0) for f in ("pdf","docx"))
    return int(not valid or (args.head and (not result["head_checked"] or
        result["head_outcomes"].get("ACCESSIBLE",0)!=result["head_checked"])))


if __name__=="__main__":
    raise SystemExit(main())

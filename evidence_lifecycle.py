"""Opt-in isolated-run disposal; never deletes authoritative input.

Linux only. The entire batch must finish and all owners of every capture must
pass the source/version/vector mechanical audit before any deletion. External
quality, retention and exclusive deployment approval is a separate contract.
No deletion is inferred from a successful provider call or pixel comparison.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat

HEX=re.compile(r"[0-9a-f]{64}")
POLICY=re.compile(r"[A-Za-z0-9_.:/-]{1,160}")


@contextlib.contextmanager
def evidence_session(root,*,exclusive=False):
    """Cooperative root-wide lease, not held by individual hot-path workers.

    All production CLI readers take a shared lease; the isolated disposal
    coordinator holds exclusive ownership for the full invocation. Standalone
    scripts/older binaries are outside this contract and must not use the root.
    """
    if os.name!="posix":
        if exclusive:
            raise RuntimeError("Automatic disposal requires POSIX fd-safe removal")
        yield
        return
    import fcntl
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    fd=os.open(root,flags)
    try:
        try:
            fcntl.flock(fd,(fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Evidence root is owned by an incompatible coordinator") from None
        yield
    finally:
        os.close(fd)


def configured_reference(d):
    """Stable internal capture-policy audit identifier, not an approval ticket."""
    policy=d["capture"]["extraction"]["retained_evidence"]["policy_id"]
    return "configured-capture-"+hashlib.sha256(policy.encode()).hexdigest()[:24]


def validate_isolation(d,policy,*,fresh,text_only=False):
    if not isinstance(policy,str) or not POLICY.fullmatch(policy):
        raise ValueError("Explicit approved disposal policy reference required")
    if not shutil.rmtree.avoids_symlink_attacks or os.name!="posix":
        raise RuntimeError("Automatic disposal requires fd-safe removal")
    root=Path(d["evidence"]).resolve(strict=True)
    if root==root.parent or Path(d["evidence"]).is_symlink():
        raise ValueError("Invalid isolated evidence root")
    for key in ("source","receipts","inventory"):
        if d.get(key) is None:
            continue
        other=Path(d[key]).resolve(strict=True)
        if root==other or root in other.parents or other in root.parents:
            raise ValueError("Evidence root must be disjoint from source and receipt paths")
    if fresh and any(root.iterdir()):
        raise ValueError("Automatic disposal requires a fresh, empty evidence root")
    if not text_only and (not d["enable_embeddings"] or d["limits"]["embedding_max_chunks"]):
        raise ValueError("Automatic disposal requires uncapped authorized embeddings")
    return root


def _members(receipt):
    result={}
    docs=set()
    with Path(receipt).open("rb") as stream:
        for line in stream:
            if len(line)>65536 or not line.endswith(b"\n"):
                raise ValueError("Incomplete or oversized receipt record")
            row=json.loads(line)
            fmt,cid,doc,source=(row.get(k) for k in ("format","capture_id","doc_id","source_sha256"))
            if (fmt not in ("pdf","docx") or not isinstance(cid,str) or not HEX.fullmatch(cid)
                    or not isinstance(source,str) or not HEX.fullmatch(source)
                    or not isinstance(doc,str) or doc in docs
                    or not HEX.fullmatch(doc if fmt=="pdf" else doc.removeprefix("docx:"))
                    or (fmt=="docx" and not doc.startswith("docx:"))
                    or row.get("status")!="LOCAL_CAPTURE_VERIFIED"
                    or row.get("local_content_verified") is not True):
                raise ValueError("Disposal requires every unique receipt member verified")
            docs.add(doc)
            rel=Path(cid[:2],cid) if fmt=="pdf" else Path("docx",cid[:2],cid)
            owners=result.setdefault(rel,[])
            if owners and owners[0]["source_sha256"]!=source:
                raise ValueError("Conflicting shared-capture source identity")
            owners.append(row)
    if not docs:
        raise ValueError("Empty disposal receipt")
    return result


def _scan(root,groups,*,resume):
    """Reject unknown roots, symlinks, special files, hardlinks and mounts."""
    device=root.stat().st_dev
    prefixes={p for path in groups for p in path.parents if p!=Path(".")}
    seen=set()
    for base,dirs,files in os.walk(root,followlinks=False):
        folder=Path(base)
        rel=folder.relative_to(root)
        for name in dirs+files:
            path=folder/name
            item=path.relative_to(root)
            info=path.lstat()
            if info.st_dev!=device or stat.S_ISLNK(info.st_mode):
                raise ValueError("Disposal tree contains link or foreign filesystem")
            inside=any(parent in groups for parent in (item,*item.parents))
            if stat.S_ISDIR(info.st_mode):
                if not inside and item not in prefixes:
                    raise ValueError("Unknown evidence directory")
                if item in groups:
                    seen.add(item)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink!=1 or (not inside and item!=Path(".visual-enrichment.lock")):
                    raise ValueError("Unexpected or shared evidence file")
                if inside and path.suffix not in (".json",".png",".bin",".tmp"):
                    raise ValueError("Unexpected evidence file type")
            else:
                raise ValueError("Disposal tree contains special file")
    if not resume and seen!=set(groups):
        raise ValueError("Missing capture directory before disposal")
    return seen


def _sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def dispose_batch(d,receipt,job_key,policy,*,audit,resume=False):
    """Call only under exclusive evidence_session, after all workers drained.

    Durable immutable intent precedes deletion; a restart can re-audit and
    reconcile directories already absent. The journal contains only hashes,
    IDs/counts and approval reference; it never contains source text/images.
    """
    from visual_evidence import _write_once,digest_file
    root=validate_isolation(d,policy,fresh=False)
    receipt=Path(receipt).resolve(strict=True)
    if not receipt.is_relative_to(Path(d["receipts"]).resolve(strict=True)):
        raise ValueError("Receipt outside approved directory")
    groups=_members(receipt)
    # All owners checked before any destructive operation, including duplicates
    # with the same capture ID. No partial-success disposal in this first mode.
    for owners in groups.values():
        for row in owners:
            proof=audit(d,row,job_key)
            if proof.get("mechanical_proof_current") is not True:
                raise ValueError("Source completion proof incomplete; no disposal")
    seen=_scan(root,groups,resume=resume)
    identity=root.stat()
    payload={"version":1,"receipt_sha256":digest_file(receipt),
             "root_sha256":hashlib.sha256(os.fsencode(root)).hexdigest(),
             "root_device":identity.st_dev,"root_inode":identity.st_ino,
             "embedding_job_key":job_key,"policy_reference":policy,
             "captures":[{"path":p.as_posix(),"owners":sorted(r["doc_id"] for r in rows)}
                         for p,rows in sorted(groups.items())]}
    data=json.dumps(payload,sort_keys=True,separators=(",",":")).encode()
    intent=receipt.with_suffix(".disposal-intent.json")
    done=receipt.with_suffix(".disposal-done.json")
    if resume:
        if not intent.is_file() or intent.is_symlink() or intent.read_bytes()!=data:
            raise ValueError("No matching durable disposal intent")
    else:
        if intent.exists() or done.exists():
            raise ValueError("Existing disposal journal; use explicit recovery")
        _write_once(intent,data)
        _sync_dir(intent.parent)
    # Scope each fd-relative rmtree to one validated capture directory. No
    # source tree or entire staging root is ever passed to rmtree.
    for rel in sorted(seen):
        parent=root/rel.parent
        fd=os.open(parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            shutil.rmtree(rel.name,dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(fd)
    if _scan(root,groups,resume=True):
        raise RuntimeError("Disposal reconciliation found remaining captures")
    report={"intent_sha256":hashlib.sha256(data).hexdigest(),
            "documents":sum(map(len,groups.values())),"captures":len(groups),
            "temporary_capture_directories_removed":True,
            "semantic_quality_verified":False,"purge_safe":False,
            "durable_storage_verified":False}
    _write_once(done,json.dumps(report,sort_keys=True,separators=(",",":")).encode())
    _sync_dir(done.parent)
    return report


def dispose_text_groups(d,receipt,policy,*,audit):
    """Release independent capture groups after text publication, not vectors.

    Requires an exclusive isolated root and complete original capture receipt.
    An unresolved owner blocks its entire shared capture, not unrelated ones.
    Group-specific immutable journals permit recovery after interrupted unlink.
    Does not certify semantic correctness, source deletion or durable storage.
    """
    from visual_evidence import _write_once,digest_file
    root=validate_isolation(d,policy,fresh=False,text_only=True)
    receipt=Path(receipt).resolve(strict=True)
    if not receipt.is_relative_to(Path(d["receipts"]).resolve(strict=True)):
        raise ValueError("Receipt outside approved directory")
    if receipt.with_suffix(".disposal-intent.json").exists():
        raise ValueError("Existing vector-gated disposal intent; use its recovery command")
    groups=_members(receipt)
    seen=_scan(root,groups,resume=True)
    identity=root.stat()
    receipt_hash=digest_file(receipt)
    removed=retained=documents=0
    for rel,owners in sorted(groups.items()):
        cid=rel.name
        prefix=receipt.with_suffix(".text-disposal-"+owners[0]["format"]+"-"+cid)
        intent=Path(str(prefix)+".intent.json")
        done=Path(str(prefix)+".done.json")
        payload={"version":1,"gate":"text-only","receipt_sha256":receipt_hash,
                 "root_sha256":hashlib.sha256(os.fsencode(root)).hexdigest(),
                 "root_device":identity.st_dev,"root_inode":identity.st_ino,
                 "policy_reference":policy,"capture":rel.as_posix(),
                 "owners":sorted(row["doc_id"] for row in owners)}
        data=json.dumps(payload,sort_keys=True,separators=(",",":")).encode()
        result=json.dumps({"intent_sha256":hashlib.sha256(data).hexdigest(),
                           "removed":True},sort_keys=True,separators=(",",":")).encode()
        if intent.is_symlink() or done.is_symlink():
            raise ValueError("Invalid disposal journal link")
        existing=intent.exists()
        if existing and intent.read_bytes()!=data:
            raise ValueError("Text disposal intent mismatch")
        if done.exists():
            if not existing or done.read_bytes()!=result or rel in seen:
                raise ValueError("Text disposal receipt reconciliation failed")
            removed+=1
            documents+=len(owners)
            continue
        if rel not in seen and not existing:
            raise ValueError("Capture missing without durable disposal intent")
        if not all(audit(d,row).get("mechanical_proof_current") is True for row in owners):
            retained+=1
            continue
        if not existing:
            _write_once(intent,data)
            _sync_dir(intent.parent)
        if rel in seen:
            fd=os.open(root/rel.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                shutil.rmtree(rel.name,dir_fd=fd)
                os.fsync(fd)
            finally:
                os.close(fd)
        if (root/rel).exists() or (root/rel).is_symlink():
            raise RuntimeError("Capture remains after disposal")
        _write_once(done,result)
        _sync_dir(done.parent)
        removed+=1
        documents+=len(owners)
    remaining=_scan(root,groups,resume=True)
    if len(remaining)!=retained:
        raise RuntimeError("Text disposal remaining capture count mismatch")
    if not retained:
        # The whole scoped tree was reconciled; remove only known empty
        # directories and the internal visual lock so this root can be reused.
        prefixes={p for path in groups for p in path.parents if p!=Path(".")}
        for rel in sorted(prefixes,key=lambda p:len(p.parts),reverse=True):
            if (root/rel).exists():
                (root/rel).rmdir()
        lock=root/".visual-enrichment.lock"
        if lock.exists():
            lock.unlink()
        _sync_dir(root)
    return {"status":"COMPLETE" if not retained else "PARTIAL_TEXT_DISPOSAL",
            "removed_captures":removed,"retained_captures":retained,
            "documents_with_evidence_removed":documents,"embedding_gate":False,
            "semantic_quality_verified":False,"durable_storage_verified":False,"purge_safe":False}

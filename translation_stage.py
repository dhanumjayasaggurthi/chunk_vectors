"""Optional, resumable native/English translation materialization.

The translator is injected explicitly: no implicit paid API calls, no
silent source mutation, and no translation used as evidence without its
source segment. PostgreSQL claims use SKIP LOCKED and leases for multi-host
workers; results are idempotent under a stable semantic fingerprint.
"""
from __future__ import annotations

import concurrent.futures
from collections import deque
import contextlib
import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path

LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")


def translation_fingerprint(*, provider: str, model: str, glossary_version: str = "") -> str:
    if not provider or not model:
        raise ValueError("Translation provider and model are required")
    value = json.dumps(
        {"schema": 1, "provider": provider, "model": model,
         "glossary": glossary_version},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def compose_language_input(native: str, english: str | None, *,
                           language: str, mode: str = "english") -> str:
    """Select embedding text without mutating the original content."""
    if mode not in ("english", "native", "bilingual"):
        raise ValueError("Unsupported embedding language mode")
    if not isinstance(native, str) or not isinstance(language, str):
        raise ValueError("Native text and language are required")
    if language and not LANGUAGE.fullmatch(language):
        raise ValueError("Invalid source language code")
    if mode == "native" or language.casefold().startswith("en"):
        return native
    if not english or not english.strip():
        raise ValueError("English translation is required for this mode")
    if mode == "english":
        return english
    return f"[Original | {language or 'und'}]\n{native}\n\n[English | en]\n{english}"


def create_translation_table(conn, *, schema: str = "public"):
    """Explicit DDL step; does not modify existing production chunk tables."""
    from profile_store import _safe_identifier
    qualified = _safe_identifier(schema) + ".rich_translation"
    with conn.cursor() as cur:
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {qualified} (
                segment_id text NOT NULL,
                source_sha256 text NOT NULL,
                translation_hash text NOT NULL,
                source_language text NOT NULL,
                target_language text NOT NULL DEFAULT 'en',
                native_text text NOT NULL,
                translated_text text,
                state text NOT NULL DEFAULT 'pending'
                    CHECK (state IN ('pending','leased','complete','failed')),
                attempts integer NOT NULL DEFAULT 0,
                lease_owner text,
                lease_until timestamptz,
                next_retry_at timestamptz NOT NULL DEFAULT now(),
                last_error text,
                updated_at timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY(segment_id,source_sha256,translation_hash)
            )
        """)
        cur.execute(f"""CREATE INDEX IF NOT EXISTS rich_translation_claim_idx
            ON {qualified}(state,next_retry_at,lease_until)
            WHERE state IN ('pending','leased','failed')""")
    conn.commit()


def enqueue_segments(conn, segments, *, translation_hash: str, schema="public",
                     batch_size: int = 256):
    """Batched, idempotent generator ingestion with O(batch_size) memory.

    The source digest includes language to prevent stale reuse when language
    identification changes while the original source text stays identical.
    A failed validation or DB write rolls back this invocation entirely.
    """
    from profile_store import _safe_identifier
    from psycopg2.extras import execute_values
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Invalid translation enqueue batch size")
    if not isinstance(translation_hash,str) or not re.fullmatch(
            r"[0-9a-f]{64}",translation_hash):
        raise ValueError("Invalid translation semantic fingerprint")
    table = _safe_identifier(schema) + ".rich_translation"
    sql = f"""INSERT INTO {table}
        (segment_id,source_sha256,translation_hash,source_language,native_text)
        VALUES %s ON CONFLICT DO NOTHING"""
    inserted = 0
    batch = []
    try:
        with conn.cursor() as cur:
            for sid, native, language in segments:
                if (not isinstance(sid,str) or not 1 <= len(sid) <= 1024
                        or not isinstance(native,str) or not native.strip()
                        or len(native) > 32000):
                    raise ValueError("Invalid or oversized translation segment")
                if not isinstance(language,str) or not LANGUAGE.fullmatch(language):
                    raise ValueError("Invalid source language")
                source_hash=hashlib.sha256(
                    (language.casefold() + "\0" + native).encode("utf-8")
                ).hexdigest()
                batch.append((sid,source_hash,translation_hash,language,native))
                if len(batch)>=batch_size:
                    execute_values(cur,sql,batch,page_size=len(batch))
                    inserted+=cur.rowcount
                    batch.clear()
            if batch:
                execute_values(cur,sql,batch,page_size=len(batch))
                inserted+=cur.rowcount
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return inserted


def claim_batch(conn, *, owner: str, batch_size=16, lease_seconds=300,
                max_attempts=5, schema="public"):
    """Atomically lease rows across processes/hosts; expired leases are recoverable."""
    from profile_store import _safe_identifier
    if not owner or not 1 <= batch_size <= 128 or not 30 <= lease_seconds <= 3600:
        raise ValueError("Invalid translation lease settings")
    table = _safe_identifier(schema) + ".rich_translation"
    with conn.cursor() as cur:
        cur.execute(f"""
            WITH picked AS (
                SELECT segment_id,source_sha256,translation_hash
                FROM {table}
                WHERE attempts < %s AND next_retry_at <= now() AND
                      (state IN ('pending','failed') OR (state='leased' AND lease_until < now()))
                ORDER BY next_retry_at,updated_at,segment_id
                FOR UPDATE SKIP LOCKED LIMIT %s
            )
            UPDATE {table} AS t SET state='leased',lease_owner=%s,
                lease_until=now()+(%s * interval '1 second'),
                attempts=t.attempts+1,updated_at=now()
            FROM picked p
            WHERE t.segment_id=p.segment_id AND t.source_sha256=p.source_sha256
              AND t.translation_hash=p.translation_hash
            RETURNING t.segment_id,t.source_sha256,t.translation_hash,
                      t.source_language,t.native_text,t.attempts
        """, (max_attempts,batch_size,owner,lease_seconds))
        rows=cur.fetchall()
    conn.commit()
    return rows


def finish_segment(conn, row, *, owner: str, english: str | None,
                   error: str = "", schema="public"):
    """Fencing: an expired/stolen lease cannot overwrite a newer worker."""
    from profile_store import _safe_identifier
    table = _safe_identifier(schema) + ".rich_translation"
    sid, source_sha, fingerprint = row[:3]
    if english is not None and (not isinstance(english, str) or not english.strip()):
        raise ValueError("Translation result must be nonempty")
    if len(row)<6 or type(row[5]) is not int or row[5]<1:
        raise ValueError("Missing translation attempt count")
    retry_delay = 0 if english is not None else min(300,2**min(row[5],8))
    with conn.cursor() as cur:
        cur.execute(f"""
            UPDATE {table} SET state=%s,translated_text=%s,last_error=%s,
                lease_owner=NULL,lease_until=NULL,updated_at=now(),
                next_retry_at=now()+(%s * interval '1 second')
            WHERE segment_id=%s AND source_sha256=%s AND translation_hash=%s
              AND state='leased' AND lease_owner=%s AND lease_until > now()
        """, ("complete" if english is not None else "failed",
              english, str(error)[:1000] if error else None, retry_delay,
              sid,source_sha,fingerprint,owner))
        changed=cur.rowcount
    conn.commit()
    return bool(changed)




def extend_lease(conn, row, *, owner: str, lease_seconds=300, schema="public") -> bool:
    """Heartbeat a translation claim without ever reviving an expired lease."""
    from profile_store import _safe_identifier
    if not owner or type(lease_seconds) is not int or not 30<=lease_seconds<=3600:
        raise ValueError("Invalid translation heartbeat")
    table=_safe_identifier(schema)+".rich_translation"
    sid,source_sha,fingerprint=row[:3]
    with conn.cursor() as cur:
        cur.execute(f"""
            UPDATE {table} SET lease_until=now()+(%s * interval '1 second'),
                updated_at=now()
            WHERE segment_id=%s AND source_sha256=%s AND translation_hash=%s
              AND state='leased' AND lease_owner=%s AND lease_until>now()
        """,(lease_seconds,sid,source_sha,fingerprint,owner))
        changed=cur.rowcount
    conn.commit()
    return bool(changed)


def translate_claimed(rows, translator, *, workers=8):
    """Parallelize remote translation; do not hold DB locks during RPCs.

    translator(text, source_language, target_language='en') -> str
    Results include original row identities for independently fenced commits.
    """
    if not 1 <= workers <= 64:
        raise ValueError("Translation workers must be 1..64")
    def work(row):
        try:
            value=translator(row[4],row[3],target_language="en")
            if not isinstance(value,str) or not value.strip():
                raise ValueError("Empty translation")
            return row,value,None
        except Exception as exc:
            return row,None,f"{type(exc).__name__}: {exc}"[:1000]
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(work, rows))


def production_settings(value):
    """Small bounded local quota; allocate per host from the approved project quota."""
    expected={"model","rpm","max_chars","timeout_seconds","attempts"}
    if not isinstance(value,dict) or not expected<=set(value) or set(value)-expected-{"workers","english_proof","document_dedup","characters_per_minute","language_routing"} or value["model"] not in ("nmt","base"):
        raise ValueError("Invalid Google Translation configuration")
    for k,low,high in (("rpm",1,10000),("max_chars",100,30000),
                       ("timeout_seconds",5,600),("attempts",1,5)):
        if type(value[k]) is not int or not low<=value[k]<=high:
            raise ValueError("Invalid translation "+k)
    workers=value.get("workers",1)
    if type(workers) is not int or not 1<=workers<=16:
        raise ValueError("Invalid translation workers")
    if "english_proof" in value and (not isinstance(value["english_proof"],str)
            or not value["english_proof"].strip()):
        raise ValueError("Invalid English proof path")
    if type(value.get("document_dedup",False)) is not bool:
        raise ValueError("Invalid document translation deduplication switch")
    cpm=value.get("characters_per_minute",0)
    if type(cpm) is not int or not 0<=cpm<=1000000000:
        raise ValueError("Invalid translation characters_per_minute")
    routing=value.get("language_routing","provider")
    if routing not in ("provider","shadow","local"):
        raise ValueError("Invalid translation language_routing")
    return {**value,"workers":workers,"characters_per_minute":cpm,"language_routing":routing}


def load_english_proof(path,provider_identity):
    """Explicit exact-input reuse, not automatic language classification.

    The file contains only SHA-256 digests from previously unchanged English
    provider results. It must be produced from an approved, trusted output.
    Reject mismatched provider contracts or malformed/oversized manifests.
    """
    with Path(path).open("rb") as stream:
        raw=stream.read(16*1024*1024+1)
    if len(raw)>16*1024*1024:
        raise ValueError("English proof exceeds byte limit")
    proof=json.loads(raw)
    if (not isinstance(proof,dict) or set(proof)!={"version","provider_fingerprint","sha256"}
            or type(proof["version"]) is not int or proof["version"]!=1
            or proof["provider_fingerprint"]!=provider_identity
            or not isinstance(proof["sha256"],list)
            or not all(isinstance(x,str) and re.fullmatch(r"[0-9a-f]{64}",x)
                       for x in proof["sha256"])):
        raise ValueError("Invalid English proof or provider identity")
    hashes=frozenset(proof["sha256"])
    if len(hashes)!=len(proof["sha256"]):
        raise ValueError("Duplicate English proof digest")
    canonical=json.dumps({"version":1,"provider_fingerprint":provider_identity,
                          "sha256":sorted(hashes)},separators=(",",":"),sort_keys=True)
    return hashes,hashlib.sha256(canonical.encode()).hexdigest()


def _google_session(key_path):
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials=service_account.Credentials.from_service_account_file(
        key_path,scopes=["https://www.googleapis.com/auth/cloud-translation"])
    return AuthorizedSession(credentials)


# Basic v2 limits the request to 100 KB. Allow for the JSON envelope.
_MAX_REQUEST_BYTES = 95000


def _request_payload(values, model):
    return {"q":values,"target":"en","format":"text","model":model}


def _payload_bytes(values, model):
    return len(json.dumps(_request_payload(values,model),ensure_ascii=True,
                          allow_nan=False).encode("utf-8"))


class GoogleTranslation:
    """Auto-detect source language, preserve source, publish English separately.

    No extra tables. A successfully published document skips on the same
    source/enrichment/translation identity. A crash before publication can
    repeat calls. Model/target are semantic, rate and batch limits operational.
    """
    def __init__(self,key_path,config,*,session=None):
        self.cfg=production_settings(config)
        self.key_path=key_path
        self.session=session
        self._shared_submit=None
        if session is not None and self.cfg["workers"]!=1:
            raise ValueError("Injected translation session requires one worker")
        self.next_request=0.0
        self._rate_lock=threading.Lock()
        self._character_window=deque()
        self._window_characters=0
        self._character_limit=self.cfg["characters_per_minute"]
        self._batch_characters=min(self.cfg["max_chars"],self._character_limit or self.cfg["max_chars"])
        self._empty_payload_bytes=_payload_bytes([],self.cfg["model"])
        # Shared translator: provider concurrency is aggregate, not per doc.
        self._request_slots=threading.BoundedSemaphore(self.cfg["workers"])
        self.provider_identity=translation_fingerprint(provider="google-translate-v2",
                                  model=self.cfg["model"],glossary_version="en-auto-source-v1")
        self.identity=self.provider_identity
        self.english_hashes=frozenset()
        self.proof_identity=None
        if self.cfg.get("english_proof"):
            self.english_hashes,self.proof_identity=load_english_proof(
                self.cfg["english_proof"],self.provider_identity)
            # Separate publication identity prevents a replay from silently
            # changing the translation provenance of an existing document.
            self.identity=hashlib.sha256((self.provider_identity+"\\0english-proof-v1\\0"+
                                          self.proof_identity).encode()).hexdigest()
        self.router=None
        if self.cfg["language_routing"]!="provider":
            from language_routing import make_router
            self.router=make_router()
            # Shadow mode retains provider output; local mode can change the
            # retrieval text. Its semantic identity must not match prior runs.
            if self.cfg["language_routing"]=="local":
                self.identity=hashlib.sha256((self.identity+"|local-language|"+
                                               self.router.fingerprint).encode()).hexdigest()
        if self.cfg.get("document_dedup",False):
            # Opt-in semantic identity: previous per-batch translations may
            # differ between identical occurrences; never silently rewrite them.
            self.identity=hashlib.sha256((self.identity+"|document-exact-dedup-v1").encode()).hexdigest()

    def _batch(self,values,*,session=None):
        with self._request_slots:
            return self._batch_with_slot(values,session=session)

    def _batch_with_slot(self,values,*,session=None):
        if session is None:
            if self.session is None:
                self.session=_google_session(self.key_path)
            session=self.session
        chars=sum(map(len,values))
        if (not values or len(values)>64 or chars>self._batch_characters
                or _payload_bytes(values,self.cfg["model"])>_MAX_REQUEST_BYTES):
            raise ValueError("Translation request exceeds configured request budget")
        for attempt in range(self.cfg["attempts"]):
            self._reserve_request(chars)
            response=session.post("https://translation.googleapis.com/language/translate/v2",
                json=_request_payload(values,self.cfg["model"]),
                timeout=self.cfg["timeout_seconds"])
            if response.status_code in (429,500,502,503,504) and attempt+1<self.cfg["attempts"]:
                with self._rate_lock:
                    self.next_request=max(self.next_request,time.monotonic()+min(60,2**attempt))
                continue
            response.raise_for_status()
            items=response.json()["data"]["translations"]
            if not isinstance(items,list) or len(items)!=len(values):
                raise ValueError("Translation response count mismatch")
            result=[]
            for item in items:
                lang=item.get("detectedSourceLanguage")
                text=item.get("translatedText")
                if not isinstance(lang,str) or not LANGUAGE.fullmatch(lang) or not isinstance(text,str) or not text.strip():
                    raise ValueError("Invalid translation response")
                result.append((lang,text))
            return result
        raise RuntimeError("Translation attempts exhausted")

    def _reserve_request(self, chars):
        """Rolling character budget, shared by all workers of this coordinator."""
        if self._character_limit and chars>self._character_limit:
            raise ValueError("Translation request exceeds character quota")
        while True:
            with self._rate_lock:
                now=time.monotonic()
                while self._character_window and now-self._character_window[0][0]>=60:
                    self._window_characters-=self._character_window.popleft()[1]
                delay=max(0,self.next_request-now)
                if self._character_limit and self._window_characters+chars>self._character_limit:
                    delay=max(delay,60-(now-self._character_window[0][0]))
                if delay<=0:
                    self.next_request=now+60/self.cfg["rpm"]
                    if self._character_limit:
                        self._character_window.append((now,chars))
                        self._window_characters+=chars
                    return
            # Never sleep with the shared mutex held. An independent small
            # request may fit the remaining character quota, and a 429 must
            # be able to immediately update the common cooldown.
            time.sleep(min(delay,1.0))

    def _value_bytes(self,value):
        if len(value)>self._batch_characters:
            raise ValueError("Translation segment exceeds configured character budget")
        size=len(json.dumps(value,ensure_ascii=True).encode("utf-8"))
        if self._empty_payload_bytes+size>_MAX_REQUEST_BYTES:
            raise ValueError("Translation segment exceeds JSON request byte budget")
        return size

    @contextlib.contextmanager
    def shared_runtime(self):
        """One lazy HTTP worker pool for the entire bounded finish coordinator.

        Each network thread owns one authenticated session. No document holds
        a pool-wide lock while its requests execute. The existing aggregate
        quota and request slots remain unchanged. The caller must drain every
        document before leaving this context.
        """
        if self._shared_submit is not None:
            raise RuntimeError("Translation runtime already active")
        if self.session is not None:
            yield self
            return
        local=threading.local()
        sessions=[]
        registry=threading.Lock()
        def work(batch):
            if not hasattr(local,"session"):
                local.session=_google_session(self.key_path)
                with registry:
                    sessions.append(local.session)
            return self._batch(list(batch),session=local.session)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.cfg["workers"]) as pool:
                self._shared_submit=lambda batch:pool.submit(work,batch)
                try:
                    yield self
                finally:
                    self._shared_submit=None
        finally:
            for session in sessions:
                session.close()

    def _consume_batches(self,batches,submit):
        # Per-document queue bound; the owning finish coordinator bounds
        # concurrent materializers. Only this document's futures are drained.
        pending={}
        source=iter(batches)
        def refill():
            while len(pending)<self.cfg["workers"]:
                try:
                    batch=next(source)
                except StopIteration:
                    break
                pending[submit(batch)]=batch
        try:
            refill()
            while pending:
                done,_=concurrent.futures.wait(
                    pending,return_when=concurrent.futures.FIRST_COMPLETED)
                completed=[(pending.pop(future),future.result()) for future in done]
                for batch,response in completed:
                    yield batch,response
                refill()
        finally:
            for future in pending:
                future.cancel()
            if pending:
                concurrent.futures.wait(pending)

    def _translated_batches(self,batches):
        """Yield completed batches with their original row-index mapping.

        A worker owns its own HTTP session. Bound outstanding work to workers,
        refill after any completion and never change provider inputs or limits.
        apply_rows writes by original row index and publishes only on success.
        """
        if self._shared_submit is not None:
            yield from self._consume_batches(batches,self._shared_submit)
            return
        if self.cfg["workers"]==1:
            # A session belongs to this caller, unless explicitly injected.
            # The aggregate slot also serializes injected-session requests.
            with contextlib.ExitStack() as resources:
                session=self.session
                for batch in batches:
                    if session is None:
                        session=resources.enter_context(contextlib.closing(_google_session(self.key_path)))
                    yield batch,self._batch(list(batch),session=session)
            return
        local=threading.local()
        sessions=[]
        lock=threading.Lock()
        def work(batch):
            if not hasattr(local,"session"):
                local.session=_google_session(self.key_path)
                with lock:
                    sessions.append(local.session)
            return self._batch(list(batch),session=local.session)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.cfg["workers"]) as pool:
                yield from self._consume_batches(batches,lambda batch:pool.submit(work,batch))
        finally:
            for session in sessions:
                session.close()

    def _input_batches(self,rows,english_contract,*,excluded=frozenset()):
        """Exact text reuse with independent row identities and bounded RPCs."""
        if self.cfg.get("document_dedup",False):
            yield from self._document_batches(rows,english_contract,excluded)
            return
        batch={}
        chars=count=0
        size=self._empty_payload_bytes
        for i,row in enumerate(rows):
            if i in excluded:
                continue
            if not english_contract and json.loads(row[13]).get("source_kind")=="visual_model":
                continue
            value=row[6]
            value_bytes=self._value_bytes(value)
            added=0 if value in batch else len(value)
            added_bytes=0 if value in batch else value_bytes+(2 if batch else 0)
            if batch and (chars+added>self._batch_characters or count>=64
                          or size+added_bytes>_MAX_REQUEST_BYTES):
                yield batch
                batch={}
                chars=count=0
                size=self._empty_payload_bytes
                added=len(value)
                added_bytes=value_bytes
            batch.setdefault(value,[]).append(i)
            chars+=added
            size+=added_bytes
            count+=1
        if batch:
            yield batch

    def _document_batches(self,rows,english_contract,excluded):
        # Only identical inputs within this materialization. No normalization,
        # cross-document cache or additional persistent source content.
        unique={}
        for i,row in enumerate(rows):
            if i in excluded:
                continue
            if not english_contract and json.loads(row[13]).get("source_kind")=="visual_model":
                continue
            value=row[6]
            unique.setdefault(value,[]).append(i)
        batch={}
        chars=0
        size=self._empty_payload_bytes
        for value,indices in unique.items():
            value_bytes=self._value_bytes(value)
            added_bytes=value_bytes+(2 if batch else 0)
            if batch and (chars+len(value)>self._batch_characters or len(batch)>=64
                          or size+added_bytes>_MAX_REQUEST_BYTES):
                yield batch
                batch={}
                chars=0
                size=self._empty_payload_bytes
                added_bytes=value_bytes
            batch[value]=indices
            chars+=len(value)
            size+=added_bytes
        if batch:
            yield batch

    def apply_rows(self,rows,profile,sources):
        from types import SimpleNamespace
        from reuse_materialize import compose_embedding_text
        english_contract=profile.get("output",{}).get("text_contract") in ("english_v1","multilingual_v1")
        import tiktoken
        encoder=tiktoken.get_encoding(profile["chunking"].get("tokenizer","cl100k_base")) if english_contract else None
        result=list(rows)
        started=time.monotonic()
        batch_count=unique_inputs=characters=provider_occurrences=0
        bypassed=set()
        if (self.proof_identity is not None or self.router is not None) and not english_contract:
            raise ValueError("English proof/local routing requires english_v1")
        if self.english_hashes:
            for i,row in enumerate(rows):
                meta=json.loads(row[13])
                # Generated descriptions have no retained native source text
                # in the published contract. Do not infer their language.
                if meta.get("source_kind") in ("visual_model","table_summary"):
                    continue
                native=row[6]
                digest=hashlib.sha256(native.encode()).hexdigest()
                if digest not in self.english_hashes:
                    continue
                if not native.strip() or len(encoder.encode(native,disallowed_special=()))>profile["embedding"].get("input_max_tokens",6000):
                    raise ValueError("English proof input exceeds embedding token budget")
                meta["translation"]={"provider":"google-translate-v2",
                    "fingerprint":self.provider_identity,"source_language":"en",
                    "target_language":"en","source_text_sha256":digest,
                    "status":"ENGLISH_SOURCE","route":"EXACT_PRIOR_UNCHANGED_ENGLISH",
                    "proof_sha256":self.proof_identity}
                result[i]=row[:6]+(native,native)+row[8:13]+(
                    json.dumps(meta,ensure_ascii=False,sort_keys=True),)+row[14:]
                bypassed.add(i)
        exact_count=len(bypassed)
        local_candidates=set()
        local_chars=shadow_disagreements=0
        if self.router is not None:
            decisions={}
            for i,row in enumerate(rows):
                if i in bypassed:
                    continue
                native=row[6]
                meta=json.loads(row[13])
                # Keep model-generated descriptions on the existing path.
                # Their uncertainty is distinct from language classification.
                if meta.get("source_kind") in ("visual_model","table_summary"):
                    continue
                digest=hashlib.sha256(native.encode()).hexdigest()
                if digest not in decisions:
                    decisions[digest]=self.router.is_english(native)
                if not decisions[digest]:
                    continue
                local_candidates.add(i)
                local_chars+=len(native)
                if self.cfg["language_routing"]!="local":
                    continue
                if len(encoder.encode(native,disallowed_special=()))>profile["embedding"].get("input_max_tokens",6000):
                    raise ValueError("Locally routed English exceeds embedding token budget")
                meta["translation"]={"provider":"local-lingua",
                    "fingerprint":self.router.fingerprint,"source_language":"en",
                    "target_language":"en","source_text_sha256":digest,
                    "status":"ENGLISH_SOURCE","route":"LOCAL_ENGLISH_HEURISTIC",
                    "language_verification":"LOCAL_HEURISTIC_UNVERIFIED"}
                result[i]=row[:6]+(native,native)+row[8:13]+(
                    json.dumps(meta,ensure_ascii=False,sort_keys=True),)+row[14:]
                bypassed.add(i)
        # Translation results are applied on the coordinator thread and only
        # returned once all bounded batches have succeeded.
        for batch,responses in self._translated_batches(self._input_batches(rows,english_contract,excluded=bypassed)):
            batch_count+=1
            unique_inputs+=len(batch)
            provider_occurrences+=sum(map(len,batch.values()))
            characters+=sum(map(len,batch))
            if len(responses)!=len(batch):
                raise ValueError("Translation response count mismatch")
            occurrences=((i,language,english) for indices,(language,english) in zip(batch.values(),responses)
                         for i in indices)
            for i,language,english in occurrences:
                row=result[i]
                if i in local_candidates and (language!="en" or english!=row[6]):
                    shadow_disagreements+=1
                meta=json.loads(row[13])
                meta["translation"]={"provider":"google-translate-v2","fingerprint":self.provider_identity,
                                     "source_language":language,"target_language":"en",
                                     "source_text_sha256":hashlib.sha256(row[6].encode()).hexdigest(),
                                     "status":"ENGLISH_SOURCE" if language=="en" else "MACHINE_TRANSLATION_UNVERIFIED"}
                embedding=row[7]
                if english_contract:
                    # Use the target-language provider response even when the
                    # dominant source language is English (mixed-language text).
                    # No native filename, headers or metadata in English text.
                    if len(encoder.encode(english,disallowed_special=()))>profile["embedding"].get("input_max_tokens",6000):
                        raise ValueError("English translation exceeds configured embedding token budget")
                    model=meta.get("source_kind") in ("visual_model","table_summary")
                    if model:
                        meta["translation"]["status"]=("MODEL_ENGLISH_UNVERIFIED" if meta.get("source_kind")=="visual_model" else "DERIVED_ENGLISH_UNVERIFIED")
                        if profile.get("output",{}).get("text_contract")=="multilingual_v1":
                            meta["source_derived_text"]=row[6]
                        native=None
                    else:
                        native=row[6]
                        if language!="en" or english!=native:
                            meta["translation"]["status"]="MACHINE_TRANSLATION_UNVERIFIED"
                    meta.pop("text_status",None)
                    result[i]=row[:6]+(native,english,)+row[8:13]+(json.dumps(meta,ensure_ascii=False,sort_keys=True),)+row[14:]
                    continue
                if language!="en":
                    meta["translation"]["text"]=english
                    chunk=SimpleNamespace(chunk_text=english,section_title=row[10],file_name=row[5],
                           file_path=row[4],document_metadata=json.loads(row[12]),chunk_metadata=meta)
                    embedding=compose_embedding_text(chunk,profile["embedding"].get("input_fields",["chunk_text"]),
                          sources,max_tokens=profile["embedding"].get("input_max_tokens",6000),
                          tokenizer=profile["chunking"].get("tokenizer","cl100k_base"))
                result[i]=row[:7]+(embedding,)+row[8:13]+(json.dumps(meta,ensure_ascii=False,sort_keys=True),)+row[14:]
        logging.getLogger(__name__).info(
            "translation doc=%s rows=%d batches=%d unique_batch_inputs=%d characters=%d exact_english_reused=%d duplicate_occurrences_reused=%d local_candidates=%d local_candidate_characters=%d local_bypassed=%d shadow_disagreements=%d elapsed_seconds=%.3f",
            str(result[0][1])[:12] if result else "-",len(result),batch_count,
            unique_inputs,characters,exact_count,provider_occurrences-unique_inputs,
            len(local_candidates),local_chars,len(bypassed)-exact_count,shadow_disagreements,time.monotonic()-started)
        return result

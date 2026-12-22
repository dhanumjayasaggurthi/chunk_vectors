"""Deterministic translation lease, retry, idempotency and parallelism tests."""
from __future__ import annotations

import hashlib
import os
import threading
import unittest

from translation_stage import (
    claim_batch, compose_language_input, create_translation_table,
    enqueue_segments, extend_lease, finish_segment, translate_claimed,
    translation_fingerprint,
)

SEMANTIC=translation_fingerprint(provider="test",model="v2")


class TestTranslationUnit(unittest.TestCase):
    def test_parallel_translator_preserves_native_and_source_identity(self):
        rows=[
            (f"seg-{i}",hashlib.sha256(str(i).encode()).hexdigest(),
             SEMANTIC,"fr",f"Texte réglementaire {i}",1)
            for i in range(32)
        ]
        lock=threading.Lock()
        active=0
        peak=0
        def translator(native, source_language, *, target_language):
            nonlocal active,peak
            self.assertEqual(source_language,"fr")
            self.assertEqual(target_language,"en")
            with lock:
                active+=1
                peak=max(peak,active)
            threading.Event().wait(.01)
            with lock:
                active-=1
            return "English: "+native
        results=translate_claimed(rows,translator,workers=8)
        self.assertEqual(len(results),32)
        self.assertGreater(peak,1)
        self.assertTrue(all(result[1].startswith("English: ")
                            and result[2] is None for result in results))
        self.assertTrue(all(row[4].startswith("Texte") for row in rows))

    def test_google_translation_preserves_original_and_builds_english_embedding(self):
        import json
        from unittest.mock import Mock
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":10000,"max_chars":5000,"timeout_seconds":60,"attempts":1}
        session=Mock()
        response=session.post.return_value
        response.status_code=200
        response.json.return_value={"data":{"translations":[
            {"detectedSourceLanguage":"fr","translatedText":"Clinical report"},
            {"detectedSourceLanguage":"en","translatedText":"Native English"}]}}
        translator=GoogleTranslation("not-used",cfg,session=session)
        rows=[("id"+str(i),"doc","profile",i,"source","source.pdf",text,text,1,1,"","[]","{}",meta,"[]","{}")
              for i,(text,meta) in enumerate([("Rapport clinique","{}"),("Native English","{}"),
                  ("Unverified model","{\"source_kind\":\"visual_model\"}")])]
        profile={"chunking":{"tokenizer":"cl100k_base"},"embedding":{"input_fields":["chunk_text"]}}
        translated=translator.apply_rows(rows,profile,{})
        self.assertEqual([r[6] for r in translated],[r[6] for r in rows])
        self.assertEqual(translated[0][7],"Clinical report")
        self.assertEqual(json.loads(translated[0][13])["translation"]["text"],"Clinical report")
        self.assertEqual(translated[1][7],"Native English")
        self.assertEqual(translated[2],rows[2])
        self.assertEqual(session.post.call_args.kwargs["json"]["q"],["Rapport clinique","Native English"])

    def test_english_contract_separates_native_and_model_output(self):
        import json
        from unittest.mock import Mock
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":10000,"max_chars":5000,"timeout_seconds":60,"attempts":1}
        session=Mock()
        response=session.post.return_value
        response.status_code=200
        response.json.return_value={"data":{"translations":[
            {"detectedSourceLanguage":"fr","translatedText":"Clinical report"},
            {"detectedSourceLanguage":"en","translatedText":"English and German text"},
            {"detectedSourceLanguage":"fr","translatedText":"A visible pattern"}]}}
        rows=[("id"+str(i),"doc","profile",i,"source","fr.pdf",text,"French augmented metadata",1,1,"French heading","[]","{}",meta,"[]","{}")
              for i,(text,meta) in enumerate([("Rapport clinique","{}"),("English und deutscher Text","{}"),
                   ("Motif visible","{\"source_kind\":\"visual_model\"}")])]
        p={"output":{"text_contract":"english_v1"},"chunking":{"tokenizer":"cl100k_base"},
           "embedding":{"input_fields":["section_title","chunk_text"]}}
        out=GoogleTranslation("not-used",cfg,session=session).apply_rows(rows,p,{})
        self.assertEqual([r[6] for r in out],["Rapport clinique","English und deutscher Text",None])
        self.assertEqual([r[7] for r in out],["Clinical report","English and German text","A visible pattern"])
        self.assertNotIn("text",json.loads(out[0][13])["translation"])
        self.assertEqual(json.loads(out[2][13])["translation"]["status"],"MODEL_ENGLISH_UNVERIFIED")
        response.json.return_value={"data":{"translations":[]}}
        with self.assertRaisesRegex(ValueError,"count mismatch"):
            GoogleTranslation("not-used",cfg,session=session).apply_rows(rows,p,{})

    def test_audit_explicit_source_does_not_change_active_destination(self):
        from translation_audit import audit_destination, audit_rows
        from unittest.mock import patch
        names={"schema":'"multilingual"',"table":'"multilingual"."bench02"',
               "status":'"multilingual"."bench02_status"'}
        profile={"_fingerprint":"b"*64}
        with patch("reuse_materialize.identifiers",return_value=names):
            self.assertEqual(audit_destination(profile),(names,"b"*64))
            old,identity=audit_destination(profile,"bench01","a"*64)
            self.assertEqual(old["table"],'"multilingual"."bench01"')
            self.assertEqual(old["status"],'"multilingual"."bench01_status"')
            self.assertEqual(identity,"a"*64)
            self.assertEqual(names["table"],'"multilingual"."bench02"')
            for args in (("bench01",None),("bench01","invalid"),("bad;drop","a"*64)):
                with self.assertRaises(ValueError):
                    audit_destination(profile,*args)
        report,hashes=audit_rows([
            ("original","changed",{"source_language":"en"},None),
            (None,"model text",{"source_language":"en"},"visual_model"),
            ("original","changed",{"source_language":"sv"},"ocr")],"a"*64)
        self.assertEqual(report["counts"]["english_changed_native_rows"],1)
        self.assertEqual(report["counts"]["model_rows"],1)
        self.assertEqual(report["counts"]["non_english_changed_native_rows"],1)
        self.assertEqual(hashes,[])

    def test_offline_local_evaluation_keeps_provider_proof_independent(self):
        from unittest.mock import Mock
        from translation_audit import audit_rows
        native="English source"; mixed="English und Deutsch"
        def meta(text,lang,status="ENGLISH_SOURCE"):
            return {"provider":"google-translate-v2","fingerprint":SEMANTIC,
                    "source_text_sha256":hashlib.sha256(text.encode()).hexdigest(),
                    "target_language":"en","source_language":lang,"status":status}
        rows=[(native,native,meta(native,"en"),None),
              (native,native,meta(native,"en"),"ocr"),
              (mixed,"English and German",meta(mixed,"en","MACHINE_TRANSLATION_UNVERIFIED"),None),
              (native,native,{**meta(native,"en"),"route":"EXACT_PRIOR_UNCHANGED_ENGLISH"},None)]
        router=Mock(fingerprint="a"*64)
        router.is_english.return_value=True
        ordinary,hashes=audit_rows(rows,SEMANTIC)
        evaluated,other=audit_rows(rows,SEMANTIC,router=router)
        self.assertEqual(hashes,other)
        self.assertEqual(ordinary["counts"],evaluated["counts"])
        result=evaluated["local_routing_evaluation"]
        self.assertEqual(result["reference_rows"],3)
        self.assertEqual(result["candidate_rows"],3)
        self.assertEqual(result["provider_disagreements"],1)
        self.assertEqual(result["detector_calls"],2)
        self.assertEqual(router.is_english.call_count,2)

    def test_exact_english_proof_only_reuses_matching_native_and_ocr_text(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from translation_stage import GoogleTranslation
        from translation_audit import audit_rows
        cfg={"model":"nmt","rpm":10000,"max_chars":5000,"timeout_seconds":60,"attempts":1}
        identity=GoogleTranslation("unused",cfg).identity
        text="Verified English source"
        digest=hashlib.sha256(text.encode()).hexdigest()
        trans={"provider":"google-translate-v2","fingerprint":identity,
               "source_text_sha256":digest,"source_language":"en","target_language":"en",
               "status":"ENGLISH_SOURCE"}
        report,hashes=audit_rows([(text,text,trans,None),(text,text,trans,"ocr")],identity)
        self.assertEqual(hashes,[digest])
        self.assertEqual(report["counts"]["exact_english_reusable_rows"],2)
        _,conflict=audit_rows([(text,text,trans,None),(text,"Different",trans,None)],identity)
        self.assertEqual(conflict,[])
        session=Mock()
        response=session.post.return_value
        response.status_code=200
        response.json.return_value={"data":{"translations":[
            {"detectedSourceLanguage":"en","translatedText":"English and German"},
            {"detectedSourceLanguage":"en","translatedText":text}]}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"proof.json"
            proof={"version":1,"provider_fingerprint":identity,"sha256":hashes}
            path.write_text(json.dumps(proof),encoding="utf-8")
            translator=GoogleTranslation("unused",{**cfg,"english_proof":str(path)},session=session)
            self.assertNotEqual(translator.identity,identity)
            rows=[("id"+str(i),"doc","profile",i,"source","file.pdf",value,value,1,1,"","[]","{}",meta,"[]","{}")
                  for i,(value,meta) in enumerate([(text,"{}"),(text,'{"source_kind":"ocr"}'),
                        ("English und Deutsch","{}"),(text,'{"source_kind":"visual_model"}')])]
            p={"output":{"text_contract":"english_v1"},"chunking":{"tokenizer":"cl100k_base"},
               "embedding":{"input_fields":["chunk_text"]}}
            result=translator.apply_rows(rows,p,{})
            self.assertEqual(session.post.call_args.kwargs["json"]["q"],["English und Deutsch",text])
            self.assertEqual([r[7] for r in result],[text,text,"English and German",text])
            self.assertEqual([r[6] for r in result],[text,text,"English und Deutsch",None])
            self.assertEqual(json.loads(result[0][13])["translation"]["route"],"EXACT_PRIOR_UNCHANGED_ENGLISH")
            self.assertNotIn("route",json.loads(result[2][13])["translation"])
            self.assertEqual(json.loads(result[3][13])["translation"]["status"],"MODEL_ENGLISH_UNVERIFIED")
            proof["provider_fingerprint"]="0"*64
            path.write_text(json.dumps(proof),encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"provider identity"):
                GoogleTranslation("unused",{**cfg,"english_proof":str(path)},session=session)

    def test_local_and_shadow_routing_preserve_mixed_and_model_inputs(self):
        import json
        from unittest.mock import Mock,patch
        from translation_stage import GoogleTranslation
        native="A verified candidate English passage"
        mixed="English und deutscher Text"
        model="Generated observation"
        values=[native,mixed,native,model]
        rows=[("id"+str(i),"doc","profile",i,"source","file.pdf",x,x,1,1,"","[]","{}",
            '{"source_kind":"visual_model"}' if i==3 else "{}","[]","{}") for i,x in enumerate(values)]
        profile={"output":{"text_contract":"english_v1"},"chunking":{},
                 "embedding":{"input_fields":["chunk_text"]}}
        cfg={"model":"nmt","rpm":10000,"max_chars":5000,"timeout_seconds":60,"attempts":1}
        for mode in ("local","shadow"):
            session=Mock()
            def post(url,*,json,timeout):
                response=Mock(status_code=200)
                response.json.return_value={"data":{"translations":[
                    {"detectedSourceLanguage":"en","translatedText":"Changed English" if x==native
                     else "English and German" if x==mixed else x} for x in json["q"]]}}
                return response
            session.post.side_effect=post
            detector=Mock(fingerprint="a"*64)
            detector.is_english.side_effect=lambda x:x==native
            with patch("language_routing.make_router",return_value=detector):
                translator=GoogleTranslation("unused",{**cfg,"language_routing":mode},session=session)
                with self.assertLogs("translation_stage",level="INFO") as logs:
                    result=translator.apply_rows(rows,profile,{})
            self.assertEqual([r[6] for r in result],[native,mixed,native,None])
            self.assertEqual(result[1][7],"English and German")
            self.assertEqual(result[3][7],model)
            self.assertEqual(detector.is_english.call_count,2)
            if mode=="local":
                self.assertEqual(session.post.call_args.kwargs["json"]["q"],[mixed,model])
                self.assertEqual(result[0][7],native)
                self.assertEqual(result[2][7],native)
                self.assertEqual(json.loads(result[0][13])["translation"]["route"],"LOCAL_ENGLISH_HEURISTIC")
                self.assertNotEqual(translator.identity,translator.provider_identity)
                from translation_audit import audit_rows
                self.assertEqual(audit_rows([(native,native,json.loads(result[0][13])["translation"],None)],
                                            translator.provider_identity)[1],[])
            else:
                self.assertEqual(result[0][7],"Changed English")
                self.assertIn("shadow_disagreements=2",logs.output[-1])
                self.assertEqual(translator.identity,translator.provider_identity)

    def test_document_dedup_preserves_all_rows_and_exact_inputs(self):
        import json
        from unittest.mock import Mock
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":10000,"max_chars":100,"timeout_seconds":60,"attempts":1}
        session=Mock()
        seen=[]
        def post(url,*,json,timeout):
            values=json["q"]
            seen.extend(values)
            self.assertLessEqual(sum(map(len,values)),100)
            self.assertLessEqual(len(values),64)
            response=Mock(status_code=200)
            response.json.return_value={"data":{"translations":[
                {"detectedSourceLanguage":"en","translatedText":v} for v in values]}}
            return response
        session.post.side_effect=post
        translator=GoogleTranslation("unused",{**cfg,"document_dedup":True},session=session)
        self.assertNotEqual(translator.identity,GoogleTranslation("unused",cfg).identity)
        inputs=["A"*60,"B"*50,"A"*60,"A"*59+"b"]+["same"]*130
        rows=[("id"+str(i),"doc","profile",i,"source","file.pdf",value,value,1,1,"","[]","{}","{}","[]","{}")
              for i,value in enumerate(inputs)]
        profile={"output":{"text_contract":"english_v1"},"chunking":{"tokenizer":"cl100k_base"},
                 "embedding":{"input_fields":["chunk_text"]}}
        result=translator.apply_rows(rows,profile,{})
        self.assertEqual(seen,list(dict.fromkeys(inputs)))
        self.assertEqual([r[:13] for r in result],[r[:13] for r in rows])
        self.assertEqual([json.loads(r[13])["translation"]["source_text_sha256"] for r in result],
                         [hashlib.sha256(v.encode()).hexdigest() for v in inputs])
        self.assertEqual([r[3] for r in result],list(range(len(rows))))

    def test_translation_batches_deduplicate_exact_inputs_and_preserve_occurrences(self):
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":10000,"max_chars":100,"timeout_seconds":60,"attempts":1}
        translator=GoogleTranslation("not-used",cfg)
        def row(value,meta="{}"):
            return (None,)*6+(value,)+(None,)*6+(meta,)
        rows=[row("A"*60),row("A"*60),row("B"*50),row("A"*60),
              row("ignored",'{"source_kind":"visual_model"}')]
        batches=list(translator._input_batches(rows,False))
        self.assertEqual(batches,[{"A"*60:[0,1]},{"B"*50:[2]},{"A"*60:[3]}])
        repeated=list(translator._input_batches([row("same")]*130,True))
        self.assertEqual([len(x["same"]) for x in repeated],[64,64,2])
        with self.assertRaisesRegex(ValueError,"character budget"):
            list(translator._input_batches([row("X"*101)],True))

    def test_utf8_json_budget_and_exact_occurrence_mapping(self):
        from translation_stage import GoogleTranslation,_payload_bytes,_MAX_REQUEST_BYTES
        cfg={"model":"nmt","rpm":10000,"max_chars":30000,"timeout_seconds":60,"attempts":1}
        values=["漢"*10000,"😀"*5000,"漢"*10000,"A"*1000]
        rows=[(None,)*6+(v,)+(None,)*6+("{}",) for v in values]
        for dedup in (False,True):
            translator=GoogleTranslation("unused",{**cfg,"document_dedup":dedup})
            batches=list(translator._input_batches(rows,True))
            self.assertGreater(len(batches),1)
            recovered={}
            for batch in batches:
                self.assertLessEqual(_payload_bytes(list(batch),"nmt"),_MAX_REQUEST_BYTES)
                for value,indices in batch.items():
                    for index in indices:
                        recovered[index]=value
            self.assertEqual([recovered[i] for i in range(len(values))],values)
            with self.assertRaisesRegex(ValueError,"byte budget"):
                list(translator._input_batches([(None,)*6+("😀"*9000,)+(None,)*6+("{}",)],True))

    def test_quota_sleep_does_not_hold_mutex(self):
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":60,"max_chars":100,"timeout_seconds":60,
             "attempts":1,"characters_per_minute":100}
        clock=[100.0]
        tr=GoogleTranslation("unused",cfg)
        def sleep(delay):
            self.assertTrue(tr._rate_lock.acquire(blocking=False))
            tr._rate_lock.release()
            clock[0]+=delay
        with patch("translation_stage.time.monotonic",side_effect=lambda:clock[0]),patch("translation_stage.time.sleep",side_effect=sleep):
            tr._reserve_request(100)
            tr._reserve_request(100)
        self.assertEqual(clock[0],160.0)

    def test_rolling_character_quota(self):
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":60,"max_chars":100,"timeout_seconds":60,
             "attempts":2,"characters_per_minute":100}
        clock=[100.0]
        def sleep(delay):
            clock[0]+=delay
        tr=GoogleTranslation("unused",cfg)
        with patch("translation_stage.time.monotonic",side_effect=lambda:clock[0]),patch("translation_stage.time.sleep",side_effect=sleep):
            tr._reserve_request(60)
            tr._reserve_request(40)
            self.assertEqual(clock[0],101.0)
            tr._reserve_request(60)
            self.assertEqual(clock[0],160.0)
            self.assertEqual(tr._window_characters,100)
            tr._reserve_request(40)
            self.assertEqual(clock[0],161.0)

    def test_translation_parallel_requests_are_bounded_mapped_and_session_owned(self):
        import time
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        active=peak=0
        started=[]
        sessions=[]
        lock=threading.Lock()
        class Response:
            status_code=200
            def __init__(self,values): self.values=values
            def raise_for_status(self): pass
            def json(self):
                return {"data":{"translations":[{"detectedSourceLanguage":"fr",
                           "translatedText":"English "+v} for v in self.values]}}
        class Session:
            def __init__(self):
                self.owner=threading.get_ident()
                self.closed=False
                sessions.append(self)
            def post(self,url,*,json,timeout):
                nonlocal active,peak
                assert self.owner==threading.get_ident()
                with lock:
                    active+=1
                    peak=max(peak,active)
                    started.append(time.monotonic())
                try:
                    time.sleep(.06 if json["q"][0]=="0" else .04)
                    return Response(json["q"])
                finally:
                    with lock: active-=1
            def close(self): self.closed=True
        cfg={"model":"nmt","rpm":6000,"max_chars":100,"timeout_seconds":60,
             "attempts":1,"workers":3}
        translator=GoogleTranslation("not-used",cfg)
        batches=[{str(i):[i]} for i in range(8)]
        with patch("translation_stage._google_session",side_effect=lambda _:Session()):
            output=list(translator._translated_batches(iter(batches)))
        self.assertEqual(sorted((next(iter(b)),v[0][1]) for b,v in output),
                         [(str(i),"English "+str(i)) for i in range(8)])
        self.assertEqual({next(iter(b)):b for b,_ in output},
                         {next(iter(b)):b for b in batches})
        self.assertGreater(peak,1)
        self.assertLessEqual(peak,3)
        self.assertLessEqual(len(sessions),3)
        self.assertTrue(all(s.closed for s in sessions))
        self.assertGreaterEqual(started[-1]-started[0],.06)

    def test_shared_runtime_reuses_sessions_across_documents(self):
        import concurrent.futures
        import time
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":6000,"max_chars":100,"timeout_seconds":60,
             "attempts":1,"workers":3}
        translator=GoogleTranslation("not-used",cfg)
        sessions=[]
        lock=threading.Lock()
        active=peak=0
        class Session:
            def __init__(self):
                self.owner=threading.get_ident()
                self.closed=False
                with lock: sessions.append(self)
            def close(self): self.closed=True
        def batch(values,*,session=None):
            nonlocal active,peak
            assert session.owner==threading.get_ident()
            assert not session.closed
            with lock:
                active+=1
                peak=max(peak,active)
            try:
                time.sleep(.02)
                if values==["bad"]:
                    raise ValueError("One document failed")
                return [("fr","English "+v) for v in values]
            finally:
                with lock: active-=1
        inputs=[[{str(i):[i]} for i in range(start,start+8)] for start in (0,8,16)]
        with patch("translation_stage._google_session",side_effect=lambda _:Session()), \
             patch.object(translator,"_batch",side_effect=batch):
            with translator.shared_runtime():
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as docs:
                    futures=[docs.submit(lambda b:list(translator._translated_batches(b)),x)
                             for x in inputs]
                    bad=docs.submit(lambda:list(translator._translated_batches([{"bad":[0]}])))
                    outputs=[f.result(timeout=10) for f in futures]
                    with self.assertRaisesRegex(ValueError,"One document failed"):
                        bad.result(timeout=10)
                self.assertTrue(all(not s.closed for s in sessions))
                self.assertEqual(len(list(translator._translated_batches([{"later":[0]}]))),1)
        self.assertGreater(peak,1)
        self.assertLessEqual(peak,3)
        self.assertLessEqual(len(sessions),3)
        self.assertTrue(all(s.closed for s in sessions))
        for original,output in zip(inputs,outputs):
            self.assertEqual({next(iter(x)):x for x,_ in output},
                             {next(iter(x)):x for x in original})

    def test_multiple_documents_share_translation_request_limit(self):
        import concurrent.futures
        import time
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        cfg={"model":"nmt","rpm":6000,"max_chars":100,"timeout_seconds":60,
             "attempts":1,"workers":2}
        translator=GoogleTranslation("not-used",cfg)
        active=peak=0
        lock=threading.Lock()
        class Response:
            status_code=200
            def __init__(self,values): self.values=values
            def raise_for_status(self): pass
            def json(self):
                return {"data":{"translations":[{"detectedSourceLanguage":"fr",
                    "translatedText":"English "+v} for v in self.values]}}
        class Session:
            def __init__(self): self.owner=threading.get_ident()
            def post(self,url,*,json,timeout):
                nonlocal active,peak
                assert self.owner==threading.get_ident()
                with lock:
                    active+=1
                    peak=max(peak,active)
                try:
                    time.sleep(.05)
                    return Response(json["q"])
                finally:
                    with lock: active-=1
            def close(self): pass
        inputs=[[{str(i):[i]} for i in range(start,start+6)] for start in (0,6,12)]
        with patch("translation_stage._google_session",side_effect=lambda _:Session()):
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as docs:
                outputs=list(docs.map(lambda batches:list(translator._translated_batches(batches)),inputs))
        self.assertEqual([sorted((next(iter(b)),b) for b,_ in out) for out in outputs],
                         [sorted((next(iter(b)),b) for b in batches) for batches in inputs])
        self.assertGreater(peak,1)
        self.assertLessEqual(peak,2)

    def test_translation_refills_behind_slow_request_and_preserves_row_mapping(self):
        from threading import Event
        from unittest.mock import patch
        from translation_stage import GoogleTranslation
        started_third=Event()
        class Session:
            def close(self):
                pass
        def batch(values,*,session=None):
            if values==["first"]:
                if not started_third.wait(5):
                    raise AssertionError("Translation worker blocked by first request")
            elif values==["third"]:
                started_third.set()
            return [("fr","English "+value) for value in values]
        translator=GoogleTranslation("unused",{"model":"nmt","rpm":6000,
            "max_chars":100,"timeout_seconds":60,"attempts":1,"workers":2})
        inputs=[{"first":[0,3]},{"second":[1]},{"third":[2]}]
        with patch("translation_stage._google_session",side_effect=lambda _:Session()), \
             patch.object(translator,"_batch",side_effect=batch):
            output=list(translator._translated_batches(inputs))
        result={}
        for mapping,translations in output:
            for indices,(_,english) in zip(mapping.values(),translations):
                for index in indices:
                    result[index]=english
        self.assertEqual([result[i] for i in range(4)],
                         ["English first","English second","English third","English first"])

    def test_invalid_language_refuses_translation(self):
        with self.assertRaises(ValueError):
            compose_language_input("texte","english",language="bad code")


@unittest.skipUnless(
    os.getenv("INGESTION_REUSE_TEST_DB")=="1" and
    os.getenv("PGDATABASE")=="embedding_test",
    "Use explicitly authorized disposable PostgreSQL only",
)
class TestTranslationPostgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2
        cls.conn=psycopg2.connect(
            host=os.environ["PGHOST"],port=os.getenv("PGPORT","5432"),
            dbname=os.environ["PGDATABASE"],user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"])
        with cls.conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS intake_ci")
        cls.conn.commit()
        create_translation_table(cls.conn,schema="intake_ci")

    @classmethod
    def tearDownClass(cls):
        try:
            with cls.conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS intake_ci.rich_translation")
            cls.conn.commit()
        finally:
            cls.conn.close()

    def setUp(self):
        with self.conn.cursor() as cur:
            cur.execute("TRUNCATE intake_ci.rich_translation")
        self.conn.commit()

    def test_batch_enqueue_idempotency_and_language_version(self):
        segments=((f"seg-{i}",f"Texte français {i}","fr")
                  for i in range(300))
        self.assertEqual(enqueue_segments(
            self.conn,segments,translation_hash=SEMANTIC,
            schema="intake_ci",batch_size=64),300)
        self.assertEqual(enqueue_segments(
            self.conn,((f"seg-{i}",f"Texte français {i}","fr")
                        for i in range(300)),
            translation_hash=SEMANTIC,schema="intake_ci"),0)
        self.assertEqual(enqueue_segments(
            self.conn,[("seg-0","Texte français 0","en")],
            translation_hash=SEMANTIC,schema="intake_ci"),1)
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM intake_ci.rich_translation")
            self.assertEqual(cur.fetchone()[0],301)

        # A later malformed segment must roll back earlier buffered inserts.
        with self.assertRaises(ValueError):
            enqueue_segments(
                self.conn,[("new-valid","Bonjour","fr"),
                           ("new-invalid","","fr")],
                translation_hash=SEMANTIC,schema="intake_ci",
                batch_size=1)
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM intake_ci.rich_translation")
            self.assertEqual(cur.fetchone()[0],301)

    def test_parallel_claim_leases_and_stale_owners(self):
        enqueue_segments(
            self.conn,[(f"block-{i}",f"Texte {i}","fr")
                       for i in range(6)],
            translation_hash=SEMANTIC,schema="intake_ci")
        first=claim_batch(self.conn,owner="worker-A",batch_size=3,
                          schema="intake_ci")
        second=claim_batch(self.conn,owner="worker-B",batch_size=3,
                           schema="intake_ci")
        self.assertEqual(len(first),3)
        self.assertEqual(len(second),3)
        self.assertFalse({x[0] for x in first}&{x[0] for x in second})
        self.assertFalse(finish_segment(
            self.conn,first[0],owner="wrong",english="English",
            schema="intake_ci"))
        self.assertTrue(extend_lease(
            self.conn,first[0],owner="worker-A",schema="intake_ci"))
        self.assertTrue(finish_segment(
            self.conn,first[0],owner="worker-A",english="English",
            schema="intake_ci"))
        self.assertFalse(extend_lease(
            self.conn,first[0],owner="worker-A",schema="intake_ci"))
        with self.conn.cursor() as cur:
            cur.execute("""UPDATE intake_ci.rich_translation
                SET lease_until=now()-interval '1 second'
                WHERE segment_id=%s""",(first[1][0],))
        self.conn.commit()
        restored=claim_batch(
            self.conn,owner="worker-C",batch_size=1,schema="intake_ci")
        self.assertEqual(restored[0][0],first[1][0])
        self.assertFalse(finish_segment(
            self.conn,first[1],owner="worker-A",english="stale",
            schema="intake_ci"))

    def test_retry_backoff_is_durable_and_retryable(self):
        enqueue_segments(
            self.conn,[("retry-segment","Bonjour","fr")],
            translation_hash=SEMANTIC,schema="intake_ci")
        row=claim_batch(self.conn,owner="a",schema="intake_ci")[0]
        self.assertTrue(finish_segment(
            self.conn,row,owner="a",english=None,error="429",
            schema="intake_ci"))
        self.assertEqual(claim_batch(
            self.conn,owner="b",schema="intake_ci"),[])
        with self.conn.cursor() as cur:
            cur.execute("""UPDATE intake_ci.rich_translation
                SET next_retry_at=now()-interval '1 second'
                WHERE segment_id='retry-segment'""")
        self.conn.commit()
        retry=claim_batch(self.conn,owner="b",schema="intake_ci")
        self.assertEqual(len(retry),1)
        self.assertEqual(retry[0][5],2)
        self.assertTrue(finish_segment(
            self.conn,retry[0],owner="b",english="Hello",
            schema="intake_ci"))
        with self.conn.cursor() as cur:
            cur.execute("""SELECT translated_text,state,attempts
                FROM intake_ci.rich_translation WHERE segment_id='retry-segment'""")
            self.assertEqual(cur.fetchone(),("Hello","complete",2))


if __name__=="__main__":
    unittest.main()

"""No credentials, provider traffic or production data."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock

from visual_evidence import capture,_paths
from visual_enrichment import prepare_page,messages,validate_response,call_prepared


def configuration():
    return json.loads((Path(__file__).resolve().parents[1]/"profiles"/
                       "visual_enrichment_example.json").read_text(encoding="utf-8"))


class VisualEnrichmentTests(unittest.TestCase):
    def test_fast_png_pixels_dpi_replay_and_byte_limit(self):
        import fitz
        from visual_evidence import (_encode_page_png, _settings, read_region,
                                     capture_identity, _verify_page)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                page=doc.new_page(width=300,height=400)
                page.insert_text((40,60),"Dose 20 mg — source text")
                page.draw_rect((40,80,250,300),fill=(0.1,0.4,0.8))
                page.set_rotation(90)
                doc.save(source)
            base={"dpi":150,"capture_rasters":True,"capture_vectors":True,"capture_figures":True}
            fast={**base,"png_encoding":"rgb_filter0_zlib1"}
            legacy=capture(source,root/"retained",1,1,settings=base,policy_id="test",
                           authorized_page_derivatives=True)
            report=capture(source,root/"retained",1,1,settings=fast,policy_id="test",
                           authorized_page_derivatives=True)
            cid=report["capture_id"]
            self.assertNotEqual(cid,legacy["capture_id"])
            legacy_identity=capture_identity("0"*64,base,"test",fitz.VersionBind)
            self.assertEqual(legacy_identity,capture_identity("0"*64,
                             {**base,"png_encoding":"mupdf"},"test",fitz.VersionBind))
            self.assertNotIn("png_encoding",legacy_identity)
            with fitz.open(source) as doc:
                expected=doc[0].get_pixmap(dpi=150,colorspace=fitz.csRGB,
                                            alpha=False,annots=True)
            data,_=read_region(root/"retained",cid,1,settings=fast)
            actual=fitz.Pixmap(data)
            self.assertEqual((actual.width,actual.height,actual.xres,actual.yres),
                             (expected.width,expected.height,expected.xres,expected.yres))
            self.assertEqual(actual.samples,expected.samples)
            old,_=read_region(root/"retained",legacy["capture_id"],1,settings=base)
            self.assertEqual(fitz.Pixmap(old).samples,actual.samples)
            bbox=[40,80,250,300]
            old_crop,old_meta=read_region(root/"retained",legacy["capture_id"],1,bbox,settings=base)
            new_crop,new_meta=read_region(root/"retained",cid,1,bbox,settings=fast)
            old_pix,new_pix=fitz.Pixmap(old_crop),fitz.Pixmap(new_crop)
            self.assertEqual((new_pix.width,new_pix.height,new_pix.xres,new_pix.yres),
                             (old_pix.width,old_pix.height,old_pix.xres,old_pix.yres))
            self.assertEqual(new_pix.samples,old_pix.samples)
            self.assertEqual(new_meta["pixel_bbox"],old_meta["pixel_bbox"])
            self.assertEqual(new_meta["requested_bbox_pt"],old_meta["requested_bbox_pt"])
            replay=capture(source,root/"retained",1,1,settings=fast,policy_id="test",
                           authorized_page_derivatives=True)
            self.assertEqual(replay["skipped_verified_pages"],1)
            self.assertEqual(_encode_page_png(expected,_settings(
                {"png_encoding":"rgb_filter0_zlib1","max_png_bytes":1024})),
                expected.tobytes("png"))
            png,manifest=_paths(root/"retained",cid,1)
            manifest.unlink()
            # Orphan recovery is deterministic for the same encoder identity.
            capture(source,root/"retained",1,1,settings=fast,policy_id="test",
                    authorized_page_derivatives=True)
            self.assertEqual(png.read_bytes(),data)
            with patch("fitz.Pixmap", wraps=fitz.Pixmap) as decode:
                read_region(root/"retained",cid,1,settings=fast)
                self.assertEqual(decode.call_count,1)
            # Even a matching byte checksum cannot hide invalid image
            # geometry, channel count or DPI in a retained manifest.
            import hashlib
            original_manifest=manifest.read_bytes()
            wrong_dpi=fitz.Pixmap(data)
            wrong_dpi.set_dpi(151,151)
            wrong_gray=fitz.Pixmap(fitz.csGRAY,actual)
            wrong_gray.set_dpi(150,150)
            for bad in (wrong_dpi.tobytes("png"),wrong_gray.tobytes("png")):
                png.write_bytes(bad)
                record=json.loads(original_manifest)
                record.update(image_sha256=hashlib.sha256(bad).hexdigest(),
                              image_bytes=len(bad))
                manifest.write_text(json.dumps(record),encoding="utf-8")
                with self.assertRaisesRegex(ValueError,"geometry mismatch"):
                    _verify_page(root/"retained",cid,1)
            manifest.write_bytes(original_manifest)
            png.write_bytes(data)
            corrupted=bytearray(data)
            corrupted[-10]^=1
            png.write_bytes(corrupted)
            with self.assertRaisesRegex(ValueError,"checksum/size"):
                read_region(root/"retained",cid,1,settings=fast)
            with self.assertRaisesRegex(ValueError,"checksum/size"):
                _verify_page(root/"retained",cid,1)

    def test_retained_page_contract_and_mock_provider(self):
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                p=doc.new_page(width=300,height=400)
                p.draw_rect((40,60,200,150))
                p.insert_text((40,180),"Figure 1: Dose 20 mg")
                p=doc.new_page(width=300,height=400)
                p.draw_rect((40,60,200,150))
                doc.save(source)
            vs={"dpi":150,"capture_figures":True}
            cap=capture(source,root/"retained",1,2,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            cid=cap["capture_id"]
            source.unlink()
            cfg=configuration()
            pkt=prepare_page(root/"retained",cid,1,visual_settings=vs,config=cfg)
            candidate=pkt["context"]["candidates"][0]["id"]
            response={"observations":[{"target":candidate,"observation":"A plot is visible",
                       "caption_quote":"Dose 20 mg","uncertainty":"limited"}],
                      "limitations":["Axes require review"]}
            raw=json.dumps(response)
            result=validate_response(raw,pkt,cfg)
            self.assertTrue(result["requires_review"])
            self.assertFalse(result["source_facts_verified"])
            self.assertEqual(len(messages(pkt,cfg)[1]["content"]),2)
            empty=prepare_page(root/"retained",cid,2,visual_settings=vs,config=cfg)
            self.assertEqual(empty["context"]["candidates"],[])
            self.assertEqual(validate_response(json.dumps({"observations":[{
                "target":"page","observation":"A rectangle is visible","caption_quote":"",
                "uncertainty":"limited"}],"limitations":[]}),empty,cfg)["status"],
                "MODEL_OBSERVATIONS_UNVERIFIED")
            for changes in ({"target":"unknown"},{"caption_quote":"invented"},
                            {"observation":"Dose 30 mg"}):
                bad={**response,"observations":[{**response["observations"][0],**changes}]}
                with self.assertRaises(ValueError):
                    validate_response(json.dumps(bad),pkt,cfg)
            with self.assertRaises(ValueError):
                validate_response('{"observations":[],"observations":[],"limitations":[]}',pkt,cfg)
            with self.assertRaises(PermissionError):
                call_prepared(pkt,cfg,reserve=Mock())
            approved={**cfg,"authorized_provider":True}
            reserve=Mock()
            with patch("azure_client.call_visual_structured",return_value=(raw,{"total_tokens":12})) as api:
                self.assertEqual(call_prepared(pkt,approved,reserve=reserve)["usage"]["total_tokens"],12)
                reserve.assert_called_once()
                api.assert_called_once()
            tuned={**cfg,"timeout_seconds":60}
            self.assertEqual(prepare_page(root/"retained",cid,1,visual_settings=vs,config=tuned)["request_id"],
                             pkt["request_id"])
            changed={**cfg,"prompt":"Different task"}
            self.assertNotEqual(prepare_page(root/"retained",cid,1,visual_settings=vs,config=changed)["request_id"],
                                pkt["request_id"])
            png,_=_paths(root/"retained",cid,1)
            with png.open("ab") as stream:
                stream.write(b"corrupt")
            with self.assertRaisesRegex(ValueError,"checksum"):
                prepare_page(root/"retained",cid,1,visual_settings=vs,config=cfg)

    def test_opt_in_primary_schema_preserves_review_and_legacy_identity(self):
        import fitz
        from visual_enrichment import PRIMARY_MODE,primary_schema,VisualObservationContractError
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"form.pdf"
            with fitz.open() as doc:
                p=doc.new_page(width=300,height=400)
                p.insert_text((30,50),"Continuation sheet")
                p.insert_text((30,80),"Dose: 20 mg")
                p.insert_text((30,110),"Figure 1: Form layout")
                doc.save(source)
            vs={"dpi":150,"capture_figures":True}
            retained=root/"retained"
            cap=capture(source,retained,1,1,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            base={**configuration(),"authorized_provider":True}
            mode={**base,"primary_mode":PRIMARY_MODE}
            legacy=prepare_page(retained,cap["capture_id"],1,visual_settings=vs,config=base)
            pkt=prepare_page(retained,cap["capture_id"],1,visual_settings=vs,config=mode)
            self.assertNotEqual(legacy["request_id"],pkt["request_id"])
            self.assertNotEqual(legacy["identity"]["schema_sha256"],pkt["identity"]["schema_sha256"])
            schema=primary_schema(pkt["context"],mode)
            props=schema["properties"]["observations"]["items"]["properties"]
            self.assertEqual(props["target"]["enum"],["page",*[c["id"] for c in pkt["context"]["candidates"]]])
            self.assertEqual(props["caption_quote"]["enum"],[""])
            self.assertNotIn("enum",props["observation"])
            self.assertIn("regulatory forms",messages(pkt,mode)[0]["content"])
            good={"observations":[{"target":"page","observation":"A form groups dose information",
                    "caption_quote":"","uncertainty":"visible"}],"limitations":[]}
            with patch("azure_client.call_visual_structured",return_value=(json.dumps(good),{})) as api:
                result=call_prepared(pkt,mode,reserve=Mock())
                self.assertTrue(result["requires_review"])
                self.assertFalse(result["source_facts_verified"])
                self.assertEqual(api.call_args.args[1],schema)
            for bad in ({"observations":[],"limitations":["Unclear"]},
                        {**good,"observations":[{**good["observations"][0],"observation":"Dose 20 mg"}]},
                        {**good,"observations":[{**good["observations"][0],"caption_quote":"Dose"}]},
                        {**good,"observations":[{**good["observations"][0],"target":"unknown"}]}):
                with self.assertRaises(VisualObservationContractError):
                    validate_response(json.dumps(bad),pkt,mode)
            with self.assertRaises(ValueError):
                validate_response(json.dumps({"observations":[],"limitations":["The visual requires further source review"]}),
                                  pkt,mode,corrective=True)
            large={"candidates":[{"id":str(i)} for i in range(129)]}
            self.assertNotIn("enum",primary_schema(large,mode)["properties"]["observations"]["items"]["properties"]["target"])

    def test_single_page_probe_is_read_only_then_cached_and_bounded(self):
        import fitz
        import requests
        from visual_enrichment import probe_page
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                doc.new_page(width=100,height=100).draw_rect((10,10,80,80))
                doc.save(source)
            vs={"dpi":150}
            retained=root/"retained"
            cap=capture(source,retained,1,1,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            source.unlink()
            cfg={**configuration(),"authorized_provider":True}
            execution=json.loads((Path(__file__).resolve().parents[1]/"profiles"/
                "visual_enrichment_execution_example.json").read_text(encoding="utf-8"))
            execution.update(authorized_result_storage=True,rpm=60000,tpm=10000000)
            kw=dict(visual_settings=vs,config=cfg,execution=execution)
            raw=json.dumps({"observations":[{"target":"page","observation":"A rectangle is visible",
                        "caption_quote":"","uncertainty":"limited"}],"limitations":[]})
            response=requests.Response()
            response.status_code=429
            with patch("azure_client.call_visual_structured",side_effect=[requests.HTTPError(response=response),(raw,{})]) as api:
                preview=probe_page(retained,cap["capture_id"],1,**kw)
                self.assertEqual(preview["status"],"READY")
                self.assertEqual(preview["cloud_attempts"],0)
                api.assert_not_called()
                fail=probe_page(retained,cap["capture_id"],1,apply=True,**kw)
                self.assertEqual(fail["error_code"],"HTTP_429")
                self.assertEqual(api.call_count,1)
                good=probe_page(retained,cap["capture_id"],1,apply=True,**kw)
                self.assertEqual(good["status"],"COMPLETED_UNVERIFIED")
                self.assertEqual(api.call_count,2)
                replay=probe_page(retained,cap["capture_id"],1,apply=True,**kw)
                self.assertEqual(replay["status"],"SKIPPED_VERIFIED")
                self.assertEqual(api.call_count,2)
                self.assertFalse(replay["writes"])

    def test_bounded_run_reuse_retry_and_corrupt_cache(self):
        import fitz
        import requests
        from visual_enrichment import run_pages,prepare_page,_cache_path,_local_run_lock
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                for _ in range(2):
                    p=doc.new_page(width=100,height=100)
                    p.draw_rect((10,10,80,80))
                doc.save(source)
            vs={"dpi":150}
            retained=root/"retained"
            cap=capture(source,retained,1,2,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            cid=cap["capture_id"]
            source.unlink()
            cfg={**configuration(),"authorized_provider":True}
            exec_cfg=json.loads((Path(__file__).resolve().parents[1]/"profiles"/
                       "visual_enrichment_execution_example.json").read_text(encoding="utf-8"))
            exec_cfg.update(workers=2,read_workers=2,rpm=60000,tpm=10000000,
                            authorized_result_storage=True,max_pages=3)
            raw=json.dumps({"observations":[{"target":"page","observation":"A shape is visible",
                       "caption_quote":"","uncertainty":"limited"}],"limitations":[]})
            # The first request throttles, then succeeds. Duplicate page inputs
            # share a cache lock; there must be only two successful API calls.
            throttled=requests.Response()
            throttled.status_code=429
            throttled.headers["retry-after-ms"]="1"
            error=requests.HTTPError(response=throttled)
            pages=[(cid,1),(cid,1),(cid,2)]
            with patch("azure_client.call_visual_structured",
                       side_effect=[error,(raw,{}),(raw,{})]) as api:
                outcomes=list(run_pages(retained,pages,visual_settings=vs,config=cfg,execution=exec_cfg))
                self.assertEqual(sorted(x["status"] for x in outcomes),
                                 ["COMPLETED_UNVERIFIED","COMPLETED_UNVERIFIED","SKIPPED_VERIFIED"])
                self.assertEqual(api.call_count,3)
                replay=list(run_pages(retained,pages,visual_settings=vs,config=cfg,execution=exec_cfg))
                self.assertTrue(all(x["status"]=="SKIPPED_VERIFIED" for x in replay))
                self.assertEqual(api.call_count,3)
                # Standalone cap remains unchanged. Full document selection
                # reuses one reader/network pool for every selected page.
                limited={**exec_cfg,"max_pages":1}
                self.assertEqual(len(list(run_pages(retained,pages,visual_settings=vs,
                                      config=cfg,execution=limited))),1)
                import concurrent.futures
                real_pool=concurrent.futures.ProcessPoolExecutor
                with patch("visual_enrichment.concurrent.futures.ProcessPoolExecutor",
                           wraps=real_pool) as pool:
                    full=list(run_pages(retained,pages,visual_settings=vs,
                              config=cfg,execution=limited,document_pages=len(pages)))
                    self.assertEqual(len(full),3)
                    pool.assert_called_once()
                self.assertTrue(all(x["status"]=="SKIPPED_VERIFIED" for x in full))
                self.assertEqual(api.call_count,3)
                pkt=prepare_page(retained,cid,1,visual_settings=vs,config=cfg)
                path=_cache_path(retained,pkt)
                row=json.loads(path.read_text(encoding="utf-8"))
                row["result"]["result"]["observations"][0]["observation"]="fabricated"
                path.write_text(json.dumps(row),encoding="utf-8")
                bad=list(run_pages(retained,[(cid,1)],visual_settings=vs,config=cfg,execution=exec_cfg))
                self.assertEqual(bad[0]["status"],"FAILED")
                self.assertEqual(api.call_count,3)
            with _local_run_lock(retained):
                with self.assertRaises(RuntimeError):
                    list(run_pages(retained,[(cid,1)],visual_settings=vs,config=cfg,execution=exec_cfg))
            with self.assertRaises(PermissionError):
                list(run_pages(retained,[(cid,1)],visual_settings=vs,config=cfg,
                               execution={**exec_cfg,"authorized_result_storage":False}))

    def test_exact_request_locks_do_not_serialize_colliding_ids(self):
        from visual_enrichment import _RequestLocks
        import concurrent.futures
        import threading
        locks=_RequestLocks()
        entered=threading.Event()
        release=threading.Event()
        def first():
            with locks.hold("00000000"+"a"*56):
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test release missing")
        def second(key):
            with locks.hold(key):
                return True
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            initial=pool.submit(first)
            try:
                self.assertTrue(entered.wait(2))
                duplicate=pool.submit(second,"00000000"+"a"*56)
                independent=pool.submit(second,"00000000"+"b"*56)
                self.assertTrue(independent.result(timeout=2))
                self.assertFalse(duplicate.done())
            finally:
                release.set()
            initial.result(timeout=2)
            self.assertTrue(duplicate.result(timeout=2))
        self.assertEqual(locks._entries,{})

    def test_shared_visual_runtime_bounds_and_reuses_sessions(self):
        import concurrent.futures
        import threading
        import time
        from visual_enrichment import run_pages,visual_runtime
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                for _ in range(8):
                    doc.new_page(width=100,height=100).draw_rect((10,10,80,80))
                doc.save(source)
            vs={"dpi":150}
            retained=root/"retained"
            cap=capture(source,retained,1,8,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            cid=cap["capture_id"]
            cfg={**configuration(),"authorized_provider":True}
            exec_cfg=json.loads((Path(__file__).resolve().parents[1]/"profiles"/
                       "visual_enrichment_execution_example.json").read_text(encoding="utf-8"))
            exec_cfg.update(workers=3,read_workers=1,rpm=60000,tpm=10000000,
                            authorized_result_storage=True,max_pages=8)
            raw=json.dumps({"observations":[{"target":"page","observation":"A shape is visible",
                       "caption_quote":"","uncertainty":"limited"}],"limitations":[]})
            lock=threading.Lock()
            active=peak=0
            sessions={}
            class Session:
                def __init__(self):
                    self.owner=threading.get_ident()
                    self.closed=False
                def close(self): self.closed=True
            def provider(*args,**kwargs):
                nonlocal active,peak
                session=kwargs["session"]
                self.assertEqual(session.owner,threading.get_ident())
                with lock:
                    sessions[id(session)]=session
                    active+=1
                    peak=max(peak,active)
                try:
                    time.sleep(.04)
                    return raw,{}
                finally:
                    with lock: active-=1
            with (patch("requests.Session",side_effect=Session),
                  patch("azure_client.call_visual_structured",side_effect=provider) as api):
                with visual_runtime(retained,visual_settings=vs,config=cfg,execution=exec_cfg) as rt:
                    def consume(numbers):
                        return list(run_pages(retained,[(cid,n) for n in numbers],visual_settings=vs,
                            config=cfg,execution=exec_cfg,document_pages=len(numbers),runtime=rt))
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as docs:
                        first=docs.submit(consume,[1,2,3,4,5])
                        second=docs.submit(consume,[4,5,6,7,8])
                        results=first.result()+second.result()
                    self.assertEqual(len(results),10)
                    self.assertEqual(sum(x["status"]=="COMPLETED_UNVERIFIED" for x in results),8)
                    self.assertEqual(sum(x["status"]=="SKIPPED_VERIFIED" for x in results),2)
                    self.assertEqual(api.call_count,8)
                    self.assertLessEqual(peak,3)
                    self.assertLessEqual(len(sessions),3)
                    self.assertEqual(sum(x["runtime_metrics"].get("provider_calls",0) for x in results),8)
                    self.assertTrue(all("prepare_seconds" in x["runtime_metrics"] for x in results))
                self.assertTrue(all(s.closed for s in sessions.values()))

    def test_bounded_contract_correction_and_replay(self):
        import fitz
        import threading
        from visual_enrichment import (_execute_page,_cache_path,CORRECTION,
                                       RECOVERY_NOTE,VisualObservationContractError)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as doc:
                for _ in range(8):
                    p=doc.new_page(width=300,height=300)
                    p.draw_line((40,40),(150,150))
                    p.insert_text((30,180),"Figure 3: pH at 250 C and 350 C")
                doc.save(source)
            vs={"dpi":150,"capture_figures":True}
            retained=root/"retained"
            cap=capture(source,retained,1,8,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            cfg={**configuration(),"authorized_provider":True}
            quota=Mock()
            locks=[threading.Lock()]
            item={"target":"page","observation":"A rectangle is visible",
                  "caption_quote":"","uncertainty":"limited"}
            def raw(changes):
                return json.dumps({"observations":[{**item,**changes}],"limitations":[]})
            good=raw({})
            bads=[raw({"observation":"Dose 30 mg"}),
                  raw({"caption_quote":"invented"}),
                  raw({"target":"unknown"})]
            def packet(n):
                return prepare_page(retained,cap["capture_id"],n,
                                    visual_settings=vs,config=cfg)
            def execute(pkt,attempts=3,metrics=None):
                return _execute_page(retained,pkt,cfg,{"max_attempts":attempts},quota,locks,metrics=metrics)
            for n,bad in enumerate(bads,1):
                pkt=packet(n)
                quota.reset_mock()
                with patch("azure_client.call_visual_structured",
                           side_effect=[(bad,{}),(good,{})]) as api:
                    metrics={}
                    result=execute(pkt,metrics=metrics)
                    self.assertEqual(metrics["provider_calls"],2)
                    self.assertEqual(metrics["corrective_transitions"],1)
                    self.assertEqual(sum(v for k,v in metrics.items() if k.startswith("contract_rejection_")),1)
                    self.assertEqual(result["provider_attempts"],2)
                    self.assertTrue(result["verified_result"]["corrective_response"])
                    self.assertEqual(result["verified_result"]["recovery_note"],RECOVERY_NOTE)
                    self.assertFalse(result["verified_result"]["source_facts_verified"])
                    self.assertEqual(result["verified_result"]["result"],json.loads(good))
                    self.assertEqual(api.call_count,2)
                    self.assertEqual(quota.reserve.call_count,2)
                    first,second=(call.args[0] for call in api.call_args_list)
                    self.assertNotIn(CORRECTION,first[0]["content"])
                    self.assertIn(CORRECTION,second[0]["content"])
                    self.assertEqual(first[1],second[1])
                    self.assertNotIn("Dose 30 mg",second[0]["content"])
                    schema=api.call_args_list[1].args[1]
                    props=schema["properties"]["observations"]["items"]["properties"]
                    self.assertIn("A rectangle is visible",props["observation"]["enum"])
                    self.assertEqual(props["caption_quote"]["enum"],[""])
                    self.assertEqual(props["target"]["enum"],
                                     ["page",*[c["id"] for c in pkt["context"]["candidates"]]])
                    self.assertTrue(any("250 C" in c["caption"] for c in pkt["context"]["candidates"]))
                    self.assertEqual(execute(pkt)["provider_attempts"],0)
                    self.assertEqual(api.call_count,2)
            # Persistent semantic rejection: stop after correction, even if
            # additional network attempts were configured.
            for n,attempts,calls in ((4,3,2),(5,1,1)):
                pkt=packet(n)
                with patch("azure_client.call_visual_structured",return_value=(bads[0],{})) as api:
                    with self.assertRaises(VisualObservationContractError):
                        execute(pkt,attempts)
                    self.assertEqual(api.call_count,calls)
                    self.assertFalse(_cache_path(retained,pkt).exists())
            # Other malformed output is not eligible for semantic correction.
            pkt=packet(6)
            with patch("azure_client.call_visual_structured",return_value=("{}",{})) as api:
                with self.assertRaises(ValueError):
                    execute(pkt)
                self.assertEqual(api.call_count,1)
                self.assertFalse(_cache_path(retained,pkt).exists())
            for n,bad in ((7,raw({"observation":"Unsupported qualitative prose"})),
                          (8,json.dumps({"observations":[],"limitations":["The visual requires further source review"]}))):
                pkt=packet(n)
                with patch("azure_client.call_visual_structured",
                           side_effect=[(bads[0],{}),(bad,{})]) as api:
                    from visual_enrichment import safe_failure_code
                    with self.assertRaisesRegex(ValueError,"Constrained visual recovery contract rejected") as raised:
                        execute(pkt)
                    self.assertEqual(safe_failure_code(raised.exception),
                                     "VISUAL_RECOVERY_OBSERVATION_ENUM" if n==7
                                     else "VISUAL_RECOVERY_EMPTY_OBSERVATIONS")
                    self.assertEqual(api.call_count,2)
                    self.assertFalse(_cache_path(retained,pkt).exists())

    def test_targeted_recovery_keeps_primary_cache_identity_and_rejects_empty(self):
        import fitz
        from visual_enrichment import (targeted_recovery,execute_with_targeted_recovery,
            _RequestLocks,_cache_path,PRIMARY_MODE,VisualObservationContractError)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"source.pdf"
            with fitz.open() as pdf:
                for _ in range(2):
                    p=pdf.new_page(width=300,height=400)
                    p.draw_rect((40,80,240,150))
                    p.insert_text((45,100),"Medication history")
                pdf.save(source)
            retained=root/"evidence"
            vs={"dpi":150,"capture_figures":True}
            cap=capture(source,retained,1,2,settings=vs,policy_id="test",
                        authorized_page_derivatives=True)
            cfg={**configuration(),"authorized_provider":True,"primary_mode":PRIMARY_MODE}
            pkt=prepare_page(retained,cap["capture_id"],1,visual_settings=vs,config=cfg)
            alt,model=targeted_recovery(pkt,cfg)
            self.assertNotEqual(alt["request_id"],pkt["request_id"])
            self.assertEqual(alt["image"],pkt["image"])
            self.assertEqual(alt["context"],pkt["context"])
            item={"target":"page","observation":"A labeled medication history field is visible",
                  "caption_quote":"","uncertainty":"limited"}
            good=json.dumps({"observations":[item],"limitations":[]})
            bad=json.dumps({"observations":[{**item,"observation":"Field 3"}],"limitations":[]})
            empty=json.dumps({"observations":[],"limitations":["The visual requires further source review"]})
            def run(packet):
                return execute_with_targeted_recovery(retained,packet,cfg,{"max_attempts":3},
                                                       Mock(),_RequestLocks())
            with patch("azure_client.call_visual_structured",side_effect=[(bad,{}),(empty,{}),(good,{})]) as api:
                result=run(pkt)
                self.assertEqual(api.call_count,3)
                self.assertEqual(result["request_id"],alt["request_id"])
                self.assertFalse(_cache_path(retained,pkt).exists())
                self.assertTrue(_cache_path(retained,alt).exists())
                self.assertEqual(run(pkt)["status"],"SKIPPED_VERIFIED")
                self.assertEqual(api.call_count,3)
            pkt2=prepare_page(retained,cap["capture_id"],2,visual_settings=vs,config=cfg)
            alt2,_=targeted_recovery(pkt2,cfg)
            with patch("azure_client.call_visual_structured",side_effect=[(bad,{}),(empty,{}),(empty,{})]) as api:
                with self.assertRaises(VisualObservationContractError):
                    run(pkt2)
                self.assertEqual(api.call_count,3)
                self.assertFalse(_cache_path(retained,alt2).exists())

    def test_safe_failure_codes_do_not_expose_provider_content(self):
        import requests
        from visual_enrichment import safe_failure_code,VisualRecoveryContractError
        for reason in ("EMPTY_OBSERVATIONS","TARGET","CAPTION","OBSERVATION_ENUM","LIMITATION_ENUM"):
            self.assertEqual(safe_failure_code(VisualRecoveryContractError(reason)),
                             "VISUAL_RECOVERY_"+reason)
        self.assertEqual(safe_failure_code(VisualRecoveryContractError("private provider content")),
                         "VISUAL_CONSTRAINED_RECOVERY_REJECTED")
        response=requests.Response()
        response.status_code=401
        self.assertEqual(safe_failure_code(requests.HTTPError("private body",response=response)),"HTTP_401")
        self.assertEqual(safe_failure_code(ValueError("private text")),"ValueError")
        self.assertEqual(safe_failure_code(ValueError("Numeric observation prohibited; retain source quote separately")),
                         "VISUAL_NUMERIC_OBSERVATION")

    def test_retry_limits_and_quota_budget(self):
        import requests
        from visual_enrichment import LocalQuota,_retry_delay
        cfg={"rpm":60,"tpm":100,"estimated_input_tokens_per_page":80,
             "max_request_bytes":1024,"quota_wait_seconds":1,
             "retry_base_seconds":1,"max_retry_delay_seconds":10}
        quota=LocalQuota(cfg)
        with self.assertRaisesRegex(ValueError,"byte budget"):
            quota.reserve("x",1025,10)
        quota.reserve("x",1024,10)
        with self.assertRaises(TimeoutError):
            quota.reserve("y",1024,10)
        response=requests.Response()
        response.status_code=429
        response.headers["retry-after-ms"]="20000"
        self.assertIsNone(_retry_delay(requests.HTTPError(response=response),1,cfg))
        response.headers["retry-after-ms"]="250"
        self.assertEqual(_retry_delay(requests.HTTPError(response=response),1,cfg),.25)
        response.status_code=401
        self.assertIsNone(_retry_delay(requests.HTTPError(response=response),1,cfg))
        self.assertIsNone(_retry_delay(ValueError("invalid model output"),1,cfg))

    def test_adapter_payload_and_truncated_response(self):
        from azure_client import call_visual_structured
        from visual_enrichment import RESPONSE_SCHEMA
        c={"deployment":"d","model":"m","api_base":"https://example.invalid",
           "api_version":"test","api_key":"not-real"}
        response=Mock()
        response.json.return_value={"choices":[{"finish_reason":"stop",
                            "message":{"content":"{}"}}],"usage":{}}
        kw=dict(section="test",deployment="d",model="m",token_parameter="max_completion_tokens",
                max_output_tokens=100,temperature=None,timeout_seconds=20)
        with patch("azure_client._load",return_value=c),patch("azure_client.requests.post",return_value=response) as post:
            call_visual_structured([],RESPONSE_SCHEMA,**kw)
            body=post.call_args.kwargs["json"]
            self.assertEqual(body["max_completion_tokens"],100)
            self.assertNotIn("temperature",body)
            self.assertTrue(body["response_format"]["json_schema"]["strict"])
            response.json.return_value["choices"][0]["finish_reason"]="length"
            with self.assertRaisesRegex(ValueError,"token limit"):
                call_visual_structured([],RESPONSE_SCHEMA,**kw)
            for reason in ("content_filter", "stop"):
                response.json.return_value["choices"][0].update(
                    finish_reason=reason, message={"content":"{}", "refusal":"provider refusal"})
                with self.assertRaisesRegex(ValueError,"refused"):
                    call_visual_structured([],RESPONSE_SCHEMA,**kw)
            with self.assertRaisesRegex(ValueError,"differs"):
                call_visual_structured([],RESPONSE_SCHEMA,**{**kw,"model":"different"})


if __name__=="__main__":
    unittest.main()

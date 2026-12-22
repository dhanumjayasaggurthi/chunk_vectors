"""Deployment mapping tests; no real provider credentials or DDL in unit tests."""
import configparser
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from production import resolve_configuration,plan,_storage_and_inventory,preflight

REPO=Path(__file__).resolve().parents[1]

def fixture(root):
    import fitz
    from datetime import datetime,timezone,timedelta
    from visual_evidence import digest_file
    c=configparser.ConfigParser()
    c.read(REPO/"config.ini.example")
    # Preserve regression coverage of the historical English-only mode.
    c["PIPELINE"]["text_contract"]="english_v1"
    c["POSTGRES"].update(host="localhost",database="embedding_test",user="postgres",password="test",
                         schema="intake_ci",native_table="cv_deploy_pages",chunk_table="cv_deploy_chunks")
    dep=c["DEPLOYMENT"]
    for key in ("policy","batch_profile","docx_profile"):
        dep[key]=str(REPO/dep[key])
    dep.update(source_root=str(root/"source"),inventory=str(root/"inventory.jsonl"),
               receipt_dir=str(root/"receipts"),preflight_min_free_gib="1")
    # Fixed profile exercises Windows preflight path, no adaptive guard needed.
    dep["batch_profile"]=str(REPO/"profiles/retention_batch_example.json")
    c["RETENTION"].update(root=str(root/"evidence"),policy_id="ci-test",
                          renderer=str(fitz.VersionBind),authorized_page_derivatives="true",
                          authorized_receipt_storage="true",
                          visual_profile=str(REPO/"profiles/visual_evidence_native.example.json"))
    for key in ("source","receipts","evidence"):
        (root/key).mkdir()
    src=root/"source"/"doc.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((20,40),"Title: Test document")
        pdf.save(src)
    row={"path":str(src),"source_sha256":digest_file(src),
         "purge_at_utc":(datetime.now(timezone.utc)+timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    (root/"inventory.jsonl").write_text(json.dumps(row)+"\n",encoding="utf-8")
    path=root/"config.ini"
    with path.open("w") as f:c.write(f)
    return path,c

def save(path,c):
    with path.open("w") as f:c.write(f)

class EvidenceLifecycleTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").name=="posix" and __import__("shutil").rmtree.avoids_symlink_attacks,
                         "Requires POSIX fd-safe disposal")
    def test_text_disposal_independent_of_vectors_and_shared_failed_owner(self):
        from evidence_lifecycle import dispose_text_groups,evidence_session
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("evidence","source","receipts"):
                (root/name).mkdir()
            d={"evidence":root/"evidence","source":root/"source","receipts":root/"receipts",
               "enable_embeddings":False,"limits":{"embedding_max_chunks":0}}
            rows=[{"doc_id":str(i)*64,"format":"pdf","capture_id":cid*64,
                   "source_sha256":cid*64,"local_content_verified":True,
                   "status":"LOCAL_CAPTURE_VERIFIED"} for i,cid in ((1,"a"),(2,"b"),(3,"b"))]
            receipt=d["receipts"]/"run.jsonl"
            receipt.write_text("".join(json.dumps(r)+"\n" for r in rows))
            for cid in ("a","b"):
                folder=d["evidence"]/(cid*2)/(cid*64)
                folder.mkdir(parents=True)
                (folder/"page.png").write_bytes(b"temporary")
            with evidence_session(d["evidence"],exclusive=True):
                result=dispose_text_groups(d,receipt,"test-approved",
                    audit=lambda d,row:{"mechanical_proof_current":row["doc_id"]!="3"*64})
                self.assertEqual(result["removed_captures"],1)
                self.assertEqual(result["retained_captures"],1)
                self.assertFalse((d["evidence"]/"aa"/("a"*64)).exists())
                self.assertTrue((d["evidence"]/"bb"/("b"*64)/"page.png").exists())
                result=dispose_text_groups(d,receipt,"test-approved",
                    audit=lambda d,row:{"mechanical_proof_current":True})
                self.assertEqual(result["documents_with_evidence_removed"],3)
                self.assertEqual(result["retained_captures"],0)
                self.assertEqual(dispose_text_groups(d,receipt,"test-approved",
                    audit=lambda d,row:{"mechanical_proof_current":True}),result)

    @unittest.skipUnless(__import__("os").name=="posix" and __import__("shutil").rmtree.avoids_symlink_attacks,
                         "Requires POSIX fd-safe disposal")
    def test_shared_capture_disposal_recovery_and_reader_exclusion(self):
        from evidence_lifecycle import dispose_batch,evidence_session,validate_isolation
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("evidence","source","receipts"):
                (root/name).mkdir()
            d={"evidence":root/"evidence","source":root/"source","receipts":root/"receipts",
               "enable_embeddings":True,"limits":{"embedding_max_chunks":0}}
            source=d["source"]/"original.pdf"
            source.write_bytes(b"original")
            cid="a"*64
            rows=[{"doc_id":str(i)*64,"format":"pdf","capture_id":cid,
                   "source_sha256":"b"*64,"local_content_verified":True,
                   "status":"LOCAL_CAPTURE_VERIFIED"} for i in (1,2)]
            receipt=d["receipts"]/"run.jsonl"
            receipt.write_text("".join(json.dumps(r)+"\n" for r in rows))
            validate_isolation(d,"approved-test",fresh=True)
            folder=d["evidence"]/cid[:2]/cid
            folder.mkdir(parents=True)
            (folder/"000001.png").write_bytes(b"temporary")
            calls=[]
            def audit(d,row,job):
                calls.append(row["doc_id"])
                return {"mechanical_proof_current":True}
            with evidence_session(d["evidence"]):
                with self.assertRaisesRegex(RuntimeError,"incompatible"):
                    with evidence_session(d["evidence"],exclusive=True):
                        pass
            with evidence_session(d["evidence"],exclusive=True):
                with self.assertRaisesRegex(ValueError,"proof incomplete"):
                    dispose_batch(d,receipt,"c"*64,"approved-test",
                                  audit=lambda *a:{"mechanical_proof_current":False})
                self.assertTrue(folder.exists())
                (folder/"bad.png").symlink_to(source)
                with self.assertRaisesRegex(ValueError,"link"):
                    dispose_batch(d,receipt,"c"*64,"approved-test",audit=audit)
                (folder/"bad.png").unlink()
                import evidence_lifecycle
                original=evidence_lifecycle.shutil.rmtree
                def interrupted(*args,**kw):
                    original(*args,**kw)
                    raise OSError("simulated interruption after unlink")
                with patch("evidence_lifecycle.shutil.rmtree",side_effect=interrupted) as remove:
                    remove.avoids_symlink_attacks=True
                    with self.assertRaises(OSError):
                        dispose_batch(d,receipt,"c"*64,"approved-test",audit=audit)
                self.assertFalse(folder.exists())
                self.assertTrue(receipt.with_suffix(".disposal-intent.json").exists())
                result=dispose_batch(d,receipt,"c"*64,"approved-test",audit=audit,resume=True)
                self.assertEqual(result["documents"],2)
                self.assertEqual(result["captures"],1)
                self.assertFalse(result["purge_safe"])
                self.assertTrue(result["temporary_capture_directories_removed"])
                self.assertEqual(dispose_batch(d,receipt,"c"*64,"approved-test",audit=audit,resume=True),result)
            self.assertEqual(source.read_bytes(),b"original")
            self.assertEqual(set(calls),{r["doc_id"] for r in rows})


class DeploymentTests(unittest.TestCase):
    def test_native_only_configuration_requires_all_providers_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["PIPELINE"].update(text_contract="multilingual_v1",enable_translation="false",enable_embeddings="false")
            c["DEPLOYMENT"].update(native_only="true",authorized_ocr="false",authorized_visual_llm="false",authorized_translation="false",authorized_embedding="false",auto_tune="false")
            save(path,c)
            d=resolve_configuration(path,command="run")
            self.assertTrue(d["native_only"])
            self.assertFalse(d["authorized_ocr"])
            self.assertFalse(d["enable_translation"])
            self.assertFalse(d["enable_embeddings"])
            c["DEPLOYMENT"]["authorized_ocr"]="true"
            save(path,c)
            with self.assertRaisesRegex(ValueError,"native_only requires"):
                resolve_configuration(path,command="run")

    def test_uncapped_recursive_discovery_and_census(self):
        from retention_batch import iter_source_files,settings
        from corpus_census import run
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["DEPLOYMENT"]["inventory"]=""
            save(path,c)
            d=resolve_configuration(path)
            d["batch"]=settings({**d["batch"],"max_documents":1,"workers":1})
            self.assertNotIn("max_documents",d["batch"])
            folder=d["source"].joinpath(*["n"]*20)
            folder.mkdir(parents=True)
            for i in range(121):
                shutil.copyfile(d["source"]/"doc.pdf",folder/(str(i)+".PDF"))
            (folder/"study.DoCx").write_bytes(b"docx fixture")
            (folder/"ignored.txt").write_text("not eligible")
            self.assertEqual(len(list(iter_source_files(d["source"],1))),123)
            report=run(d)
            self.assertEqual((report["documents"],report["pdf_documents"],report["docx_documents"]),(123,122,1))
            usage=type("Usage",(),{"free":20*1024**3})()
            with patch("production.shutil.disk_usage",return_value=usage):
                report=_storage_and_inventory(d)
            self.assertIsNone(report["discovered_documents"])
            self.assertLessEqual(report["sampled_documents"],d["limits"]["preflight_sample_files"])

    @unittest.skipUnless(__import__("os").name=="posix" and __import__("shutil").rmtree.avoids_symlink_attacks,"POSIX evidence cleanup")
    def test_stream_ownership_retains_failed_and_unknown_capture(self):
        from streaming_ingestion import EvidenceOwners,identity
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            d=resolve_configuration(path)
            a=identity(d,{"path":str(d["source"]/"doc.pdf")})
            b={**a,"doc_id":"b"*64}
            owners=EvidenceOwners(d)
            owners.register(a)
            owners.register(b)
            target,_,_=owners.paths(a)
            target.mkdir(parents=True)
            (target/"page.png").write_bytes(b"test")
            self.assertEqual(owners.release(a),"RETAINED_SHARED_OR_UNMANAGED")
            self.assertTrue(target.exists())
            owners=EvidenceOwners(d)
            self.assertEqual(owners.release(b),"REMOVED")
            self.assertFalse(target.exists())
            target.mkdir(parents=True)
            (target/"page.png").write_bytes(b"older unmanaged evidence")
            owners.register(a)
            self.assertEqual(owners.release(a),"RETAINED_SHARED_OR_UNMANAGED")
            self.assertTrue(target.exists())


    def test_native_first_all_stage_switch_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["PIPELINE"].pop("text_contract")
            c["DEPLOYMENT"].update(authorized_translation="true",authorized_embedding="true")
            hashes=set()
            for translation in (False,True):
                for embedding in (False,True):
                    c["PIPELINE"].update(enable_translation=str(translation),enable_embeddings=str(embedding))
                    save(path,c)
                    d=resolve_configuration(path)
                    self.assertEqual(d["retrieval"]["output"]["text_contract"],"multilingual_v1")
                    self.assertEqual((d["enable_translation"],d["enable_embeddings"]),(translation,embedding))
                    hashes.add(d["retrieval"]["_fingerprint"])
            self.assertEqual(len(hashes),1)

    def test_strict_protocol_and_other_metadata_patterns(self):
        from metadata_extractor import _extract
        from processing_profile import load_profile
        for filename in ("deployment_policy.pilot.yml","deployment_policy.example.yml"):
            rules=load_profile(str(REPO/"profiles"/filename),[
                'extraction.schema="intake_ci"','extraction.table="metadata_pages"',
                'extracted_content.schema="intake_ci"','extracted_content.table="metadata_pages"',
                'output.schema="intake_ci"','output.table="metadata_chunks"'])["metadata"]
            r=rules["document"]["protocol_number"]
            for value in ("Protocol Number and title","Protocol Number: and","Protocol Number: NA",
                          "See protocol number: ABC-123", "Protocol Number: ABC-123 and title",
                          "Protocol Number: ABC-123\nProtocol Number: XYZ-456"):
                self.assertIsNone(_extract(value,r),value)
            for line,expected in (("Protocol Number: SCR-016","SCR-016"),
                                  ("Protocol No. 5309/0024","5309/0024"),
                                  ("Numéro de protocole : FR-002","FR-002"),
                                  ("Protokollnummer: DE-23","DE-23"),
                                  ("Protocol Number\nABC-2026-001","ABC-2026-001")):
                self.assertEqual(_extract(line,r),expected,line)
            for line,expected in (("NDA 123456","123456"),("Application: BLA No. 123456","123456")):
                self.assertEqual(_extract(line,rules["document"]["application_number"]),expected)
            self.assertIsNone(_extract("See NDA 123456 and other records",rules["document"]["application_number"]))
            self.assertEqual(_extract("Study ID: S-001",rules["chunk"]["study_identifier"]),"S-001")
            self.assertIsNone(_extract("Study ID: and",rules["chunk"]["study_identifier"]))
            self.assertEqual(_extract("Report Date: 2026-11-29",rules["document"]["report_date"]),"2026-11-29")
            self.assertEqual(_extract("Indication Code: gMG",rules["document"]["indication_code"]),"gMG")
            self.assertEqual(_extract("Title: Clinical study",rules["document"]["document_title"]),"Clinical study")

    def test_extractive_summary_is_searchable_not_native(self):
        from reuse_materialize import append_table_summaries,native_publication_rows
        summary={"table_id":"t","text":"Source table: 2 columns. Source row: [\"Dose\",\"10 mg\"].",
                 "limitations":"Representative source rows only.","status":"EXTRACTIVE_SAMPLES_ONLY",
                 "page_start":1,"page_end":2}
        raw=("id","doc","f"*64,0,"path","file","Dose | 10 mg","Dose | 10 mg",1,2,"","[]",
             "{}",json.dumps({"section_id":"s","table_summaries":[summary]}),'["table"]',"{}")
        profile={"chunking":{"max_tokens":800}}
        rows=append_table_summaries([raw],profile)
        self.assertEqual(len(rows),2)
        published=native_publication_rows(rows)
        self.assertEqual(published[0][6:8],("Dose | 10 mg","Dose | 10 mg"))
        self.assertIsNone(published[1][6])
        self.assertIn("[TABLE SUMMARY",published[1][7])
        self.assertIn("10 mg",published[1][7])
        self.assertEqual(json.loads(published[1][13])["source_kind"],"table_summary")

    def test_standalone_stage_overrides_only_corresponding_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["DEPLOYMENT"].update(authorized_translation="true",authorized_embedding="true",
                                    overlap_embeddings="false")
            for tr in (False,True):
                for em in (False,True):
                    c["PIPELINE"].update(enable_translation=str(tr),enable_embeddings=str(em))
                    save(path,c)
                    original=path.read_bytes()
                    for command,want in (("translate",(True,em)),("embed",(tr,True)),
                                         ("translate-embed",(True,True)),("embed-preview",(tr,em))):
                        with self.subTest(tr=tr,em=em,command=command):
                            d=resolve_configuration(path,command=command)
                            self.assertEqual((d["enable_translation"],d["enable_embeddings"]),want)
                            self.assertEqual(path.read_bytes(),original)
                    if em and not tr:
                        with self.assertRaisesRegex(ValueError,"Disable inline embeddings"):
                            resolve_configuration(path)
                    else:
                        d=resolve_configuration(path)
                        self.assertEqual((d["enable_translation"],d["enable_embeddings"]),(tr,em))
                        self.assertEqual(d["retrieval"]["_fingerprint"],
                            resolve_configuration(path,command="translate-embed")["retrieval"]["_fingerprint"])

    def test_standalone_overrides_never_override_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["PIPELINE"].update(enable_translation="false",enable_embeddings="false")
            c["DEPLOYMENT"].update(authorized_translation="false",authorized_embedding="false")
            save(path,c)
            for command in ("translate","embed","translate-embed"):
                with self.subTest(command=command),self.assertRaises(PermissionError):
                    resolve_configuration(path,command=command)
            c["DEPLOYMENT"]["authorized_translation"]="true"
            save(path,c)
            self.assertFalse(resolve_configuration(path,command="translate")["enable_embeddings"])
            with self.assertRaises(PermissionError):
                resolve_configuration(path,command="translate-embed")
            c["DEPLOYMENT"].update(authorized_translation="false",authorized_embedding="true")
            save(path,c)
            self.assertFalse(resolve_configuration(path,command="embed")["enable_translation"])

    def test_cli_stage_dispatch_order_failure_and_apply(self):
        from production import main
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["PIPELINE"].update(enable_translation="false",enable_embeddings="false")
            c["DEPLOYMENT"].update(authorized_translation="true",authorized_embedding="true",
                                    overlap_embeddings="false",embedding_max_chunks="0")
            key=Path(tmp)/"key.json"
            key.write_text("{}")
            c["GCP"]["gcp_key_path"]=str(key)
            save(path,c)
            original=path.read_bytes()
            events=[]
            def translation(*a,**kw):
                events.append("translate")
                return {"outcomes":{"SUCCESS":1}}
            def embedding(d,**kw):
                if kw.get("dry_run"):
                    events.append("preview")
                    return {"eligible":1}
                events.append("embed")
                return {"coverage":{"complete":True}}
            with (patch("production.resolve_configuration",side_effect=lambda **kw:resolve_configuration(path,**kw)),
                  patch("production._database"),
                  patch("translation_stage.GoogleTranslation"),
                  patch("deferred_translation.run",side_effect=translation) as translate,
                  patch("production.run_embeddings",side_effect=embedding) as embed):
                cases=[(["--translate","--apply"],["translate"]),
                       (["translate","--apply"],["translate"]),
                       (["--embed","--apply"],["preview","embed"]),
                       (["embed","--apply"],["embed"]),
                       (["--embed","--translate","--apply"],["preview","translate","embed"])]
                for argv,want in cases:
                    with self.subTest(argv=argv):
                        events.clear()
                        self.assertEqual(main(argv),0)
                        self.assertEqual(events,want)
                        self.assertEqual(path.read_bytes(),original)
                self.assertTrue(embed.call_args.kwargs["rescan_source"])
                events.clear()
                translate.side_effect=lambda *a,**kw:{"outcomes":{"FAILED":1}}
                self.assertEqual(main(["--translate","--embed","--apply"]),1)
                self.assertEqual(events,["preview"])
                events.clear()
                with self.assertRaises(SystemExit):
                    main(["--translate","--embed"])
                self.assertEqual(events,[])
                with self.assertRaises(SystemExit):
                    main(["run","--embed","--apply"])
                self.assertEqual(events,[])
                c["DEPLOYMENT"]["authorized_embedding"]="false"
                save(path,c)
                with self.assertRaises(PermissionError):
                    main(["--translate","--embed","--apply"])
                self.assertEqual(events,[])
                c["DEPLOYMENT"].update(authorized_embedding="true",authorized_translation="false")
                save(path,c)
                with self.assertRaises(PermissionError):
                    main(["--translate","--apply"])
                self.assertEqual(events,[])
                self.assertEqual(main(["--embed","--apply"]),0)
                self.assertEqual(events,["preview","embed"])

    def test_visual_identity_mismatch_rejected_before_capture_and_encoder_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path,c=fixture(root)
            model=root/"visual.json"
            model.write_bytes((REPO/"profiles/visual_enrichment_pilot.json").read_bytes())
            c["DEPLOYMENT"].update(authorized_visual_llm="true",
                visual_llm_profile=str(model),
                visual_llm_execution=str(REPO/"profiles/visual_enrichment_execution_pilot.json"))
            cfg=json.loads(model.read_text(encoding="utf-8"))
            c[cfg["section"]].update(model=cfg["model"],deployment="different-deployment")
            save(path,c)
            with self.assertRaisesRegex(ValueError,"MODEL_DEPLOYMENT_MISMATCH"):
                resolve_configuration(path)
            c[cfg["section"]]["deployment"]=cfg["deployment"]
            c[cfg["section"]]["model"]="different-model"
            save(path,c)
            with self.assertRaisesRegex(ValueError,"MODEL_DEPLOYMENT_MISMATCH"):
                resolve_configuration(path)
            c[cfg["section"]]["model"]=cfg["model"]
            save(path,c)
            self.assertEqual(plan(resolve_configuration(path))["png_encoding"],"mupdf")

    def test_finish_reports_visual_failure_and_stops_systemic_error(self):
        from production import finish_captured
        from unittest.mock import Mock
        d={"capture":{},"retrieval":{},"visual_llm":({},{}),"translation":{},
           "gcp_key":"unused","authorized_ocr":True,"limits":{"ocr_max_jobs":100},
           "evidence":"unused"}
        d["translation"]={"model":"nmt"}
        d["capture"]={"extraction":{"retained_evidence":{"visual_settings":{}}}}
        d["visual_llm"]=({},{"max_pages":100})
        records=[json.dumps({"doc_id":str(i)*64,"status":"LOCAL_CAPTURE_VERIFIED",
                     "format":"pdf","source_sha256":"a"*64,"capture_id":"b"*64}) for i in (1,2)]
        with (patch("visual_enrichment.LocalQuota"),patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.enqueue",return_value={"candidates":1,"inserted":0}) as enqueue,
              patch("deferred_ocr.retrieval_results",return_value=([],[7])),
              patch("deferred_ocr.run") as ocr_run,
              patch("visual_enrichment.run_pages",return_value=(x for x in [{"status":"FAILED","source_page":7,
                                                                  "error_code":"HTTP_401"}])),
              self.assertLogs("production",level="INFO") as captured):
            result=finish_captured(d,None,records=records)
        self.assertEqual(result,{"FAILED":1,"NOT_ADMITTED_SYSTEMIC":1})
        self.assertEqual(enqueue.call_count,1)
        ocr_run.assert_not_called()
        self.assertTrue(any("page=7 code=HTTP_401" in line for line in captured.output))

    def test_finish_reuses_visual_pool_and_requires_all_selected_pages(self):
        from production import finish_captured
        d={"capture":{"extraction":{"retained_evidence":{"visual_settings":{}}}},
           "retrieval":{},"visual_llm":({},{"max_pages":1}),"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,"limits":{"ocr_max_jobs":100},
           "evidence":"unused"}
        records=[json.dumps({"doc_id":"d"*64,"status":"LOCAL_CAPTURE_VERIFIED",
                     "format":"pdf","source_sha256":"a"*64,"capture_id":"b"*64})]
        def outcome(number):
            return {"status":"COMPLETED_UNVERIFIED","source_page":number,
                    "verified_result":{"request_id":str(number),
                        "result":{"observations":[],"limitations":["Requires review"]}}}
        with (patch("visual_enrichment.LocalQuota"),patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.enqueue",return_value={"candidates":3,"inserted":0}),
              patch("deferred_ocr.retrieval_results",return_value=([],[7,8,9])),
              patch("visual_enrichment.run_pages",side_effect=lambda *a,**kw:iter(outcome(n) for n in (7,8,9))) as visual,
              patch("reuse_materialize.run_one",return_value={"status":"SUCCESS"}) as publish):
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":1})
            visual.assert_called_once()
            self.assertEqual(visual.call_args.kwargs["document_pages"],3)
            self.assertEqual([part["page"] for part in publish.call_args.kwargs["enrichment"]],[7,8,9])
            visual.side_effect=lambda *a,**kw:(outcome(n) for n in (7,))
            self.assertEqual(finish_captured(d,None,records=records),{"FAILED":1})
            self.assertEqual(publish.call_count,1)

    def test_finish_parallel_stages_keep_one_coordinator_per_feature(self):
        import threading
        import time
        from collections import Counter
        from production import finish_captured
        d={"capture":{"extraction":{"retained_evidence":{"visual_settings":{}}}},
           "retrieval":{},"visual_llm":({},{}),"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,"limits":{"ocr_max_jobs":100,"finish_workers":3},
           "evidence":"unused"}
        # Include a duplicate document to test serialization of its full path.
        records=[json.dumps({"doc_id":str(i)*64,"status":"LOCAL_CAPTURE_VERIFIED",
                 "format":"pdf","source_sha256":"a"*64,"capture_id":str(i)*64}) for i in (1,2,3,1,4,5)]
        active=Counter(); peaks=Counter(); total_peak=0
        stages={}; live=set(); lock=threading.Lock()
        def step(doc,kind):
            nonlocal total_peak
            with lock:
                if kind=="ocr":
                    if doc in live:
                        raise AssertionError("Duplicate document admitted concurrently")
                    live.add(doc)
                    stages[doc]=[]
                stages[doc].append(kind)
                active[kind]+=1
                peaks[kind]=max(peaks[kind],active[kind])
                total_peak=max(total_peak,sum(active.values()))
            time.sleep(.04)
            with lock:
                active[kind]-=1
                if kind=="publish":
                    live.remove(doc)
        def enqueue(p,*,doc_id,**kw):
            step(doc_id,"ocr")
            return {"candidates":1,"inserted":0}
        def visual(root,pages,**kw):
            cid,number=next(iter(pages))
            step(cid,"visual")
            yield {"status":"COMPLETED_UNVERIFIED","source_page":number,
                   "verified_result":{"request_id":cid,"result":{"observations":[],"limitations":[]}}}
        def publish(doc,*args,**kw):
            step(doc,"publish")
            return {"status":"SUCCESS"}
        with (patch("visual_enrichment.LocalQuota") as quota,patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation") as translator,
              patch("deferred_ocr.enqueue",side_effect=enqueue),
              patch("deferred_ocr.retrieval_results",side_effect=lambda *a:([],[7])),
              patch("visual_enrichment.run_pages",side_effect=visual),
              patch("reuse_materialize.run_one",side_effect=publish)):
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":6})
            quota.assert_called_once()
            translator.assert_called_once()
        self.assertEqual(dict(peaks),{"ocr":1,"visual":1,"publish":1})
        self.assertGreater(total_peak,1)
        self.assertTrue(all(v==["ocr","visual","publish"] for v in stages.values()))
        self.assertFalse(live)

    def test_opt_in_materializers_overlap_with_one_translator(self):
        import threading
        from production import finish_captured
        d={"capture":{},"retrieval":{},"visual_llm":None,"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,
           "limits":{"ocr_max_jobs":100,"finish_workers":2,"materialize_workers":2,
                     "finish_materialize_workers":2},"evidence":"unused"}
        records=[json.dumps({"doc_id":str(i)*64,"status":"LOCAL_CAPTURE_VERIFIED",
                 "format":"pdf","source_sha256":"a"*64,"capture_id":str(i)*64}) for i in (1,2)]
        rendezvous=threading.Barrier(2,timeout=5)
        def publish(*args,**kwargs):
            rendezvous.wait()
            return {"status":"SUCCESS"}
        with (patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation") as translator,
              patch("deferred_ocr.enqueue",return_value={"candidates":0,"inserted":0}),
              patch("deferred_ocr.retrieval_results",return_value=([],[])),
              patch("reuse_materialize.run_one",side_effect=publish) as run):
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":2})
            translator.assert_called_once()
            self.assertEqual(run.call_count,2)
            self.assertTrue(all(call.kwargs["translator"] is translator.return_value
                                for call in run.call_args_list))
        # Conservative pool floor with two independent materializers.
        d.update(pool_enabled=True,pool_max_connections=12)
        with (patch("reuse_materialize.verify_output"),patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.settings",return_value={"workers":8})):
            with self.assertRaisesRegex(ValueError,"at least 13 pool connections"):
                finish_captured(d,None,records=records)

    def test_delayed_ocr_does_not_block_unrelated_document(self):
        from production import finish_captured
        first,second="a"*64,"b"*64
        d={"capture":{},"retrieval":{},"visual_llm":None,"enable_translation":False,
           "translation":None,"authorized_ocr":True,
           "limits":{"ocr_max_jobs":1,"finish_workers":1,"ocr_completion_wait_seconds":5},
           "evidence":"unused"}
        records=[json.dumps({"doc_id":doc,"format":"pdf","status":"LOCAL_CAPTURE_VERIFIED",
                             "source_sha256":"c"*64,"capture_id":doc}) for doc in (first,second)]
        attempts={}
        published=[]
        def retrieval(p,doc,*args):
            if doc==first and attempts.get(doc,0)<2:
                raise ValueError("OCR coverage incomplete; retry before enriched publication")
            return [],[]
        def run(p,*,max_jobs,doc_id):
            attempts[doc_id]=attempts.get(doc_id,0)+1
            return {"processed":0 if attempts[doc_id]==1 else 1,"statuses":{}}
        with (patch("reuse_materialize.verify_output",return_value={}),
              patch("deferred_ocr.enqueue",return_value={"candidates":1,"inserted":0}),
              patch("deferred_ocr.retrieval_results",side_effect=retrieval),
              patch("deferred_ocr.run",side_effect=run),
              patch("deferred_ocr.coverage_state",return_value={"statuses":{"RETRY_WAIT":1},
                    "errors":{},"terminal_code":None,"next_delay_seconds":.5}),
              patch("reuse_materialize.run_one",return_value={"status":"SUCCESS"})):
            self.assertEqual(finish_captured(d,None,records=records,published=published.append),
                             {"SUCCESS":2})
        self.assertEqual(published,[second,first])
        self.assertEqual(attempts[first],2)

    def test_opt_in_shared_ocr_runtime_is_lazy_single_owner(self):
        import contextlib
        import threading
        from production import finish_captured
        d={"capture":{},"retrieval":{},"visual_llm":None,"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,
           "limits":{"ocr_max_jobs":100,"finish_workers":2,"shared_ocr_runtime":True},
           "evidence":"unused"}
        docs=[str(i)*64 for i in (1,2)]
        records=[json.dumps({"doc_id":doc,"status":"LOCAL_CAPTURE_VERIFIED",
                  "format":"pdf","source_sha256":"a"*64,"capture_id":doc}) for doc in docs]
        lock=threading.Lock()
        seen=set()
        calls=[]
        closed=[]
        rendezvous=threading.Barrier(2,timeout=5)
        def retrieval(p,doc,*args):
            with lock:
                if doc not in seen:
                    seen.add(doc)
                    raise ValueError("OCR coverage incomplete; retry before enriched publication")
            return [],[]
        def run_document(*,doc_id,max_jobs):
            with lock:
                calls.append((doc_id,max_jobs))
            rendezvous.wait()
            return {"processed":1,"statuses":{"TEXT_READY":1}}
        @contextlib.contextmanager
        def owner(*args,**kwargs):
            try:
                yield run_document
            finally:
                closed.append(True)
        with (patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.enqueue",return_value={"candidates":1,"inserted":0}),
              patch("deferred_ocr.retrieval_results",side_effect=retrieval),
              patch("deferred_ocr.shared_ocr_runtime",side_effect=owner) as runtime,
              patch("deferred_ocr.run",side_effect=AssertionError("private runtime forbidden")),
              patch("reuse_materialize.run_one",return_value={"status":"SUCCESS"})):
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":2})
            runtime.assert_called_once()
            self.assertEqual(set(calls),{(doc,100) for doc in docs})
            self.assertEqual(closed,[True])
            # Already recognized replay must not create a quota or worker pool.
            runtime.reset_mock()
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":2})
            runtime.assert_not_called()

    def test_opt_in_shared_visual_runtime_is_single_owner(self):
        import contextlib
        import threading
        from production import finish_captured
        d={"capture":{"extraction":{"retained_evidence":{"visual_settings":{}}}},
           "retrieval":{},"visual_llm":({},{}),"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,
           "limits":{"ocr_max_jobs":100,"finish_workers":2,"shared_visual_runtime":True},
           "evidence":"unused"}
        records=[json.dumps({"doc_id":str(i)*64,"status":"LOCAL_CAPTURE_VERIFIED",
                 "format":"pdf","source_sha256":"a"*64,"capture_id":str(i)*64}) for i in (1,2)]
        token=object()
        rendezvous=threading.Barrier(2,timeout=5)
        @contextlib.contextmanager
        def owner(*args,**kwargs):
            yield token
        def visual(root,pages,**kw):
            self.assertIs(kw["runtime"],token)
            rendezvous.wait()
            cid,n=next(iter(pages))
            yield {"status":"COMPLETED_UNVERIFIED","source_page":n,
                   "verified_result":{"request_id":cid,"result":{"observations":[],"limitations":[]}}}
        with (patch("visual_enrichment.LocalQuota"),patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.enqueue",return_value={"candidates":1,"inserted":0}),
              patch("deferred_ocr.retrieval_results",return_value=([],[7])),
              patch("visual_enrichment.visual_runtime",side_effect=owner) as runtime,
              patch("visual_enrichment.run_pages",side_effect=visual),
              patch("reuse_materialize.run_one",return_value={"status":"SUCCESS"})):
            self.assertEqual(finish_captured(d,None,records=records),{"SUCCESS":2})
            runtime.assert_called_once()

    def test_parallel_finish_stops_new_visual_calls_on_systemic_error(self):
        import threading
        from production import finish_captured
        d={"capture":{"extraction":{"retained_evidence":{"visual_settings":{}}}},
           "retrieval":{},"visual_llm":({},{}),"translation":{"model":"nmt"},
           "gcp_key":"unused","authorized_ocr":True,"limits":{"ocr_max_jobs":100,"finish_workers":3},
           "evidence":"unused"}
        records=[json.dumps({"doc_id":str(i)*64,"status":"LOCAL_CAPTURE_VERIFIED",
                 "format":"pdf","source_sha256":"a"*64,"capture_id":str(i)*64}) for i in range(1,7)]
        second=threading.Event()
        def enqueue(p,*,doc_id,**kw):
            if doc_id=="2"*64: second.set()
            return {"candidates":1,"inserted":0}
        def visual(*args,**kw):
            self.assertTrue(second.wait(3))
            yield {"status":"FAILED","source_page":7,"error_code":"HTTP_401"}
        with (patch("visual_enrichment.LocalQuota"),patch("reuse_materialize.verify_output"),
              patch("translation_stage.GoogleTranslation"),
              patch("deferred_ocr.enqueue",side_effect=enqueue),
              patch("deferred_ocr.retrieval_results",side_effect=lambda *a:([],[7])),
              patch("visual_enrichment.run_pages",side_effect=visual) as model,
              patch("reuse_materialize.run_one") as publish):
            result=finish_captured(d,None,records=records)
            self.assertEqual(result.get("FAILED"),1)
            self.assertEqual(result.get("NOT_ADMITTED_SYSTEMIC"),5)
            self.assertEqual(sum(result.values()),len(records))
            model.assert_called_once()
            publish.assert_not_called()

    def test_finish_worker_configuration_and_reader_reservation(self):
        from production import _overlap_batch
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            d=resolve_configuration(path)
            self.assertEqual(d["limits"]["finish_workers"],1)
            c["DEPLOYMENT"]["finish_workers"]="3"
            c["DEPLOYMENT"]["shared_visual_runtime"]="true"
            c["DEPLOYMENT"]["finish_materialize_workers"]="2"
            save(path,c)
            parallel=resolve_configuration(path)
            self.assertEqual(parallel["limits"]["finish_workers"],3)
            self.assertTrue(parallel["limits"]["shared_visual_runtime"])
            self.assertEqual(parallel["limits"]["finish_materialize_workers"],2)
            self.assertEqual(parallel["retrieval"]["_fingerprint"],d["retrieval"]["_fingerprint"])
            self.assertEqual(parallel["capture"]["_fingerprint"],d["capture"]["_fingerprint"])
            parallel["visual_llm"]=({}, {"read_workers":1})
            cfg,readers=_overlap_batch(parallel)
            self.assertEqual(readers,2)
            self.assertEqual(cfg["workers"],parallel["batch"]["workers"]-2)
            c["DEPLOYMENT"]["finish_workers"]="9"
            save(path,c)
            with self.assertRaisesRegex(ValueError,"finish_workers"):
                resolve_configuration(path)

    def test_optional_enrichment_rejects_invented_source(self):
        from optional_enrichment import validate
        source=[{"chunk_id":"a","text":"A clinical study title\nDose 20 mg"}]
        good=json.dumps({"value":"A clinical study title","citations":[
            {"chunk_id":"a","quote":"A clinical study title"}]})
        self.assertEqual(validate(good,"document_title",source,10000)["status"],"REVIEW_REQUIRED")
        for bad in (
            {"value":"Other title","citations":[{"chunk_id":"a","quote":"A clinical study title"}]},
            {"value":"Other title","citations":[{"chunk_id":"a","quote":"Other title"}]},
            {"value":"Other title","citations":[]},
        ):
            with self.assertRaises(ValueError):
                validate(json.dumps(bad),"document_title",source,10000)
        with self.assertRaisesRegex(ValueError,"Numeric"):
            validate(json.dumps({"value":"Dose 99 mg","citations":[{"chunk_id":"a","quote":"Dose 20 mg"}]}),
                     "table_summary",source,10000)
        self.assertEqual(validate('{"value":"","citations":[]}',"document_title",source,10000)["status"],"NOT_FOUND_IN_SCOPE")

    def test_missing_or_invalid_embedding_dimensions_has_actionable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            del c["AZURE_OPENAI_EMBEDDING"]["dimensions"]
            save(path,c)
            with self.assertRaisesRegex(ValueError,r"Missing required configuration setting \[AZURE_OPENAI_EMBEDDING\] dimensions"):
                resolve_configuration(path)
            for value,message in (("","Missing required"),("auto","must be an integer"),("0","must be in")):
                c["AZURE_OPENAI_EMBEDDING"]["dimensions"]=value
                save(path,c)
                with self.assertRaisesRegex(ValueError,message):
                    resolve_configuration(path)


    def test_open_grid_opt_in_changes_only_capture_identity(self):
        from page_stage import extraction_fingerprint, settings
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            default=resolve_configuration(path)
            self.assertFalse(settings(default["capture"])["native_open_grid_body"])
            c["DEPLOYMENT"]["native_open_grid_body"]="true"
            save(path,c)
            enabled=resolve_configuration(path)
            self.assertTrue(settings(enabled["capture"])["native_open_grid_body"])
            self.assertNotEqual(extraction_fingerprint(default["capture"]),
                                extraction_fingerprint(enabled["capture"]))
            self.assertEqual(default["retrieval"]["_fingerprint"],enabled["retrieval"]["_fingerprint"])
            self.assertTrue(plan(enabled)["native_open_grid_body_requested"])

    def test_native_prepass_opt_in_changes_only_capture_identity(self):
        from page_stage import extraction_fingerprint, settings
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            default=resolve_configuration(path)
            self.assertFalse(settings(default["capture"])["native_table_prepass"])
            c["DEPLOYMENT"]["native_table_prepass"]="true"
            save(path,c)
            enabled=resolve_configuration(path)
            self.assertTrue(settings(enabled["capture"])["native_table_prepass"])
            self.assertNotEqual(extraction_fingerprint(default["capture"]),
                                extraction_fingerprint(enabled["capture"]))
            self.assertEqual(default["retrieval"]["_fingerprint"],enabled["retrieval"]["_fingerprint"])
            self.assertTrue(plan(enabled)["native_table_prepass_requested"])
            c["DEPLOYMENT"]["native_table_prepass"]="false"
            save(path,c)
            restored=resolve_configuration(path)
            self.assertEqual(extraction_fingerprint(default["capture"]),
                             extraction_fingerprint(restored["capture"]))
            self.assertEqual(default["capture"]["_fingerprint"],restored["capture"]["_fingerprint"])

    def test_one_table_mapping_and_host_independent_retrieval_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path,c=fixture(root)
            d=resolve_configuration(path)
            self.assertEqual(d["capture"]["extraction"]["table"],"cv_deploy_pages")
            self.assertEqual(d["retrieval"]["extracted_content"]["table"],"cv_deploy_pages")
            self.assertEqual(d["retrieval"]["output"]["table"],"cv_deploy_chunks")
            self.assertEqual(d["retrieval"]["existing_chunks"]["table"],"cv_deploy_chunks")
            self.assertEqual(d["capture"]["deferred_ocr"]["render_dpi"],300)
            self.assertEqual(d["capture"]["deferred_ocr"]["retained_evidence"]["root"],str(root/"evidence"))
            c["RETENTION"]["root"]=str(root/"other_mount")
            save(path,c)
            other=resolve_configuration(path)
            self.assertEqual(d["retrieval"]["_fingerprint"],other["retrieval"]["_fingerprint"])
            self.assertNotEqual(d["capture"]["_fingerprint"],other["capture"]["_fingerprint"])
            c["POSTGRES"]["chunk_table"]="cv_deploy_pages_docs"
            save(path,c)
            with self.assertRaisesRegex(ValueError,"collide"):
                resolve_configuration(path)

    def test_directory_mode_requires_no_inventory(self):
        from retention_batch import iter_source_files
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            c["DEPLOYMENT"]["inventory"]=""
            save(path,c)
            d=resolve_configuration(path)
            self.assertIsNone(d["inventory"])
            self.assertEqual(len(list(iter_source_files(d["source"],100))),1)
            usage=type("Usage",(),{"free":20*1024**3})()
            with patch("production.shutil.disk_usage",return_value=usage),patch("production._database",return_value={"ready":True}):
                report=preflight(d)
            self.assertEqual(report["storage"]["source_mode"],"directory")

    def test_enrichment_chunks_are_distinct_and_bounded(self):
        from reuse_materialize import append_enrichment_rows,quality_summary
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            q=resolve_configuration(path)["retrieval"]
            struct=SimpleNamespace(doc_id="d"*64,file_path="/example.pdf",file_name="example.pdf",page_count=2,pages=[])
            parts=[{"page":1,"kind":"ocr","text":"Detected label 20 mg. "*1000,
                    "provenance":{"asset_id":"test"}},
                   {"page":2,"kind":"visual_model","text":"[MODEL OBSERVATION — UNVERIFIED] Image shows a pattern.",
                    "provenance":{"request_id":"test"}}]
            rows=append_enrichment_rows(struct,q,[],parts)
            self.assertEqual(quality_summary(rows,q["chunking"])["structural_errors"],0)
            self.assertEqual("".join(row[6] for row in rows if row[8]==1),parts[0]["text"])
            self.assertEqual(json.loads(rows[-1][13])["source_text_status"],"MODEL_OBSERVATIONS_UNVERIFIED")

    def test_overlap_reads_flushed_receipts_before_capture_finishes(self):
        import threading
        from production import run_capture_and_finish
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path,c=fixture(root)
            d=resolve_configuration(path)
            d["inventory"]=None
            receipt=root/"overlap.jsonl"
            received=threading.Event()
            def capture(source,path,profile,**kw):
                self.assertTrue(kw["stream_receipts"])
                self.assertEqual(kw["config"]["workers"],d["batch"]["workers"]-1)
                with Path(path).open("w",encoding="utf-8") as f:
                    f.write('{"status":"LOCAL_CAPTURE_VERIFIED"}\n')
                    f.flush()
                    self.assertTrue(received.wait(5),"enrichment must consume before capture ends")
                    f.write('{"status":"FAILED"}\n')
                return {"all_local_capture_verified":False}
            def finish(d,path,*,records,admit):
                self.assertIsNone(admit)
                lines=iter(records)
                self.assertEqual(json.loads(next(lines))["status"],"LOCAL_CAPTURE_VERIFIED")
                received.set()
                self.assertEqual([json.loads(line)["status"] for line in lines],["FAILED"])
                return {"SUCCESS":1}
            with patch("retention_batch.run_root",side_effect=capture),patch("production.finish_captured",side_effect=finish):
                report=run_capture_and_finish(d,receipt,overlap=True,finish=True)
            self.assertEqual(report["retrieval"],{"SUCCESS":1})
            self.assertEqual(report["overlap"]["reserved_reader_processes"],1)

    def test_finish_completion_fails_closed(self):
        from production import _finish_complete
        self.assertTrue(_finish_complete({"SUCCESS":1,"SKIPPED":1},2))
        for counts in ({},{"SUCCESS":1},{"SUCCESS":1,"NOT_ADMITTED_SYSTEMIC":1},
                       {"SUCCESS":1,"FAILED":1},{"SUCCESS":1,"BUSY":1},
                       {"SUCCESS":1,"NOT_ADMITTED_RESOURCE":1}):
            self.assertFalse(_finish_complete(counts,2))
        self.assertFalse(_finish_complete({"NOT_ADMITTED_SYSTEMIC":1}))

    def test_partial_publication_backfill_does_not_certify_failed_sources(self):
        from production import finalize_run_embeddings
        cases=(
            (True,True,{"SUCCESS":6,"SKIPPED":6,"FAILED":1},13,True,1),
            (True,True,{"SUCCESS":1,"SKIPPED":1},2,True,0),
            (True,False,{"SUCCESS":1,"FAILED":1},2,False,1),
            (True,True,{"SUCCESS":1,"NOT_ADMITTED_SYSTEMIC":1},2,False,1),
            (True,True,{"FAILED":2},2,False,1),
            (True,True,{"SUCCESS":1},2,False,1),
            (False,True,{"SUCCESS":1,"FAILED":1},2,False,1),
            (False,True,{"SUCCESS":1},1,False,0),
        )
        for enabled,captured,counts,expected,called,code in cases:
            with self.subTest(counts=counts,enabled=enabled,captured=captured):
                d={"enable_embeddings":enabled}
                result={"all_local_capture_verified":captured,"retrieval":counts,
                        "outcomes":{"LOCAL_CAPTURE_VERIFIED":expected}}
                with patch("production.run_embeddings",return_value={"coverage":{"complete":True}}) as embed:
                    self.assertEqual(finalize_run_embeddings(d,result),code)
                    self.assertEqual(embed.called,called)
                    if called:
                        embed.assert_called_once_with(d,rescan_source=True)
                        self.assertEqual(result["embedding_after_partial_publication"],bool(code))
                    else:
                        self.assertNotIn("embedding",result)
        result={"all_local_capture_verified":True,"retrieval":{"SUCCESS":1},
                "outcomes":{"LOCAL_CAPTURE_VERIFIED":1}}
        with patch("production.run_embeddings",return_value={"coverage":{"complete":False}}):
            self.assertEqual(finalize_run_embeddings({"enable_embeddings":True},result),1)
            self.assertFalse(result["embedding_after_partial_publication"])

    def test_streaming_embeddings_start_before_intake_finishes_and_do_not_restart(self):
        import threading
        from production import run_with_streaming_embeddings,finalize_run_embeddings
        started=threading.Event()
        observed=threading.Event()
        d={"enable_embeddings":True,"overlap_enrichment":True}
        def embed(d,*,rescan_source,publication_feed):
            self.assertTrue(rescan_source)
            started.set()
            self.assertEqual(publication_feed.queue.get(timeout=3),"committed")
            self.assertFalse(publication_feed.closed.is_set())
            observed.set()
            self.assertTrue(publication_feed.closed.wait(3))
            self.assertTrue(publication_feed.final_scan)
            return {"coverage":{"complete":True}}
        def intake(d,receipt,*,overlap,finish,published):
            self.assertTrue(started.wait(3))
            published("committed")
            self.assertTrue(observed.wait(3))
            return {"retrieval":{"SUCCESS":1},"all_local_capture_verified":True,
                    "outcomes":{"LOCAL_CAPTURE_VERIFIED":1}}
        with patch("production.run_embeddings",side_effect=embed) as runner, \
             patch("production.run_capture_and_finish",side_effect=intake):
            result=run_with_streaming_embeddings(d,"unused")
            self.assertEqual(finalize_run_embeddings(d,result),0)
            runner.assert_called_once()

    def test_streaming_embeddings_cannot_certify_incomplete_intake_or_provider_error(self):
        from production import run_with_streaming_embeddings,finalize_run_embeddings
        d={"enable_embeddings":True,"overlap_enrichment":False}
        for complete in (False,True):
            with self.subTest(complete=complete):
                def embed(d,*,rescan_source,publication_feed):
                    self.assertTrue(publication_feed.closed.wait(3))
                    self.assertEqual(publication_feed.final_scan,complete)
                    if complete:
                        raise RuntimeError("mock provider error")
                    return {"coverage":{"complete":False}}
                report={"retrieval":{"SUCCESS":1},"all_local_capture_verified":complete,
                        "outcomes":{"LOCAL_CAPTURE_VERIFIED":1}}
                with patch("production.run_embeddings",side_effect=embed) as runner, \
                     patch("production.run_capture_and_finish",return_value=report):
                    result=run_with_streaming_embeddings(d,"unused")
                    self.assertEqual(finalize_run_embeddings(d,result),1)
                    self.assertFalse(result["embedding"]["coverage"]["complete"])
                    runner.assert_called_once()

    def test_embedding_switch_is_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            self.assertFalse(resolve_configuration(path)["enable_embeddings"])
            c["PIPELINE"]["enable_embeddings"]="true"
            save(path,c)
            with self.assertRaises(PermissionError):
                resolve_configuration(path)
            c["DEPLOYMENT"]["authorized_embedding"]="true"
            save(path,c)
            baseline=resolve_configuration(path)
            self.assertTrue(baseline["enable_embeddings"])
            c["DEPLOYMENT"]["embedding_max_chunks"]="0"
            c["DEPLOYMENT"]["overlap_embeddings"]="true"
            save(path,c)
            streaming=resolve_configuration(path)
            self.assertTrue(streaming["limits"]["overlap_embeddings"])
            self.assertEqual(streaming["retrieval"]["_fingerprint"],baseline["retrieval"]["_fingerprint"])
            c["DEPLOYMENT"]["embedding_max_chunks"]="10"
            save(path,c)
            with self.assertRaisesRegex(ValueError,"overlap_embeddings"):
                resolve_configuration(path)

    def test_preflight_read_only_storage_and_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            d=resolve_configuration(path)
            # Avoid dependence on CI disk free space while checking source and
            # inventory handling. No output file may be created.
            usage=type("Usage",(),{"free":20*1024**3})()
            with patch("production.shutil.disk_usage",return_value=usage),patch("production._database",return_value={"ready":True}):
                report=preflight(d)
            self.assertEqual(report["storage"]["sampled_readable_sources"],1)
            self.assertFalse(report["writes"])
            self.assertEqual(list(d["receipts"].iterdir()),[])
            self.assertEqual(list(d["evidence"].iterdir()),[])
            c["RETENTION"]["authorized_page_derivatives"]="false"
            save(path,c)
            with self.assertRaises(PermissionError):
                resolve_configuration(path)


@unittest.skipUnless(
    __import__("os").getenv("INGESTION_REUSE_TEST_DB")=="1"
    and __import__("os").getenv("PGDATABASE")=="embedding_test",
    "Only disposable PostgreSQL integration")
class DeploymentPostgresTests(unittest.TestCase):
    def test_streaming_nested_pdf_docx_failures_resume_and_increment(self):
        import shutil,uuid,zipfile
        from production import status
        from streaming_ingestion import run
        from evidence_lifecycle import evidence_session,configured_reference
        from page_stage import init
        from reuse_materialize import init_output,verify_output
        from deferred_ocr import init as init_ocr
        from profile_store import _safe_identifier
        from db import get_conn
        from docx_evidence import W
        from retention_batch import settings
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            suffix=uuid.uuid4().hex[:10]
            c["POSTGRES"].update(native_table="native_"+suffix,chunk_table="chunks_"+suffix)
            c["PIPELINE"].pop("text_contract")
            c["PIPELINE"].update(enable_translation="false",enable_embeddings="false")
            c["DEPLOYMENT"].update(inventory="",overlap_enrichment="true",
                                    authorized_translation="false",finish_workers="2")
            c["POSTGRES"]["pool_max_connections"]="16"
            c["RETENTION"]["authorized_docx_derivatives"]="true"
            save(path,c)
            d=resolve_configuration(path)
            d["batch"]=settings({**d["batch"],"workers":3,"max_documents":1})
            root=d["source"]
            folder=root/"studies"/"2026"/"reports"
            folder.mkdir(parents=True)
            shutil.copyfile(root/"doc.pdf",folder/"duplicate.PDF")
            with zipfile.ZipFile(folder/"study.DoCx","w",zipfile.ZIP_DEFLATED) as z:
                z.writestr("[Content_Types].xml","<Types/>")
                z.writestr("word/document.xml",f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Clinical logical text.</w:t></w:r></w:p></w:body></w:document>')
            (folder/"broken.pdf").write_bytes(b"invalid PDF")
            p,q=d["capture"],d["retrieval"]
            try:
                init(p,apply=True)
                init_output(q,apply=True)
                init_ocr(p,apply=True)
                output=verify_output(q)
                def execute(name):
                    with evidence_session(d["evidence"],exclusive=True):
                        return run(d,d["receipts"]/(name+".jsonl"),policy=configured_reference(d))
                first=execute("first")
                self.assertEqual((first["discovered"],first["processed"],first["successful"],first["failed"]),(4,4,3,1),first)
                self.assertEqual(first["by_format"]["docx"]["successful"],1)
                self.assertLessEqual(first["max_in_flight_observed"],first["in_flight_capacity"])
                self.assertEqual(first["disposal"]["outcomes"]["REMOVED"],3)
                self.assertEqual(status(d)["retrieval"]["documents"],3)
                self.assertEqual(list(d["evidence"].rglob("*.png")),[])
                self.assertEqual(list(d["evidence"].rglob("manifest.json")),[])
                def stored():
                    conn=get_conn()
                    try:
                        with conn.cursor() as cur:
                            cur.execute(f"""SELECT DISTINCT doc_id,document_metadata->>'source_relative_path',file_path
                                FROM {output['table']} ORDER BY doc_id""")
                            return cur.fetchall()
                    finally:
                        conn.close()
                before=stored()
                self.assertEqual({r[1] for r in before},{"doc.pdf","studies/2026/reports/duplicate.PDF","studies/2026/reports/study.DoCx"})
                self.assertTrue(all(Path(r[2]).is_file() for r in before))
                second=execute("second")
                self.assertEqual((second["successful"],second["skipped"],second["failed"]),(0,3,1),second)
                self.assertEqual(stored(),before)
                (folder/"broken.pdf").unlink()
                shutil.copyfile(root/"doc.pdf",folder/"new.pdf")
                with fitz.open() as pdf:
                    pdf.new_page().insert_text((20,40),"Title: Revised clinical document")
                    pdf.save(root/"doc.pdf")
                third=execute("third")
                self.assertEqual((third["discovered"],third["successful"],third["skipped"],third["failed"]),(4,2,2,0),third)
                self.assertEqual(status(d)["retrieval"]["documents"],4)
                self.assertTrue(third["all_documents_accounted"])
                fourth=execute("fourth")
                self.assertEqual((fourth["skipped"],fourth["failed"]),(4,0),fourth)
            finally:
                conn=get_conn()
                try:
                    with conn:
                        with conn.cursor() as cur:
                            for schema,table in reversed(d["relations"]):
                                cur.execute("DROP TABLE IF EXISTS "+_safe_identifier(schema)+"."+_safe_identifier(table))
                finally:
                    conn.close()


    def test_native_first_retrieval_translation_and_disposal(self):
        from production import finish_captured,source_completion_audit
        from page_stage import init
        from reuse_materialize import init_output,verify_output
        from deferred_ocr import init as init_ocr
        from published_translation import translate_one
        from retention_batch import run_batch
        from db import get_conn
        from profile_store import _safe_identifier
        from translation_stage import GoogleTranslation
        from unittest.mock import Mock
        import uuid
        import fitz
        from visual_evidence import digest_file
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            suffix=uuid.uuid4().hex[:10]
            c["POSTGRES"].update(native_table="native_"+suffix,chunk_table="chunks_"+suffix)
            c["PIPELINE"].pop("text_contract")
            c["PIPELINE"].update(enable_translation="false",enable_embeddings="false")
            c["AZURE_OPENAI_EMBEDDING"].update(dimensions="3",api_base="https://ci-"+suffix+".invalid",
                api_key="ci-only",api_version="ci-only",deployment="ci-only",model="ci-only")
            c["DEPLOYMENT"].update(overlap_embeddings="false",authorized_translation="false",authorized_embedding="true")
            save(path,c)
            d=resolve_configuration(path)
            p,q=d["capture"],d["retrieval"]
            source=d["source"]/"doc.pdf"
            with fitz.open() as pdf:
                page=pdf.new_page()
                page.insert_text((40,50),"Protocol Number: ABC-2026-001\nTitle: Clinical study\nNDA 123456\nReport Date: 2026-11-29\nIndication Code: gMG\nStudy ID: S-001\nLe traitement est efficace.")
                pdf.save(source)
            inventory=json.loads(d["inventory"].read_text())
            inventory["source_sha256"]=digest_file(source)
            d["inventory"].write_text(json.dumps(inventory)+"\n")
            output=None
            try:
                init(p,apply=True)
                init_output(q,apply=True)
                init_ocr(p,apply=True)
                output=verify_output(q)
                receipt=d["receipts"]/"native-first.jsonl"
                self.assertEqual(run_batch(d["inventory"],receipt,p,docx_config=d["docx"],config=d["batch"])["outcomes"],{"LOCAL_CAPTURE_VERIFIED":1})
                member=json.loads(receipt.read_text())
                doc=member["doc_id"]
                with patch("translation_stage._google_session") as forbidden:
                    self.assertEqual(finish_captured(d,receipt),{"SUCCESS":1})
                    forbidden.assert_not_called()
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"""SELECT chunk_id,native_text,chunk_text,english_text,protocol_number,application_number
                            FROM {output['table']} ORDER BY chunk_index""")
                        original=cur.fetchall()
                        self.assertTrue(original)
                        self.assertTrue(all(r[1]==r[2] and r[3] is None and r[4]=="ABC-2026-001" and r[5]=="123456" for r in original))
                    conn.rollback()
                finally:
                    conn.close()
                import fast_embedding_runtime as engine
                from types import SimpleNamespace
                from production import run_embeddings
                d["limits"].update(embedding_workers=2,embedding_max_chunks=0)
                with (patch.object(engine,"configparser",SimpleNamespace(ConfigParser=lambda:c)),
                      patch.object(c,"read",return_value=["config.ini"]),
                      patch.object(engine,"call",side_effect=lambda _cfg,_session,texts:[[1.,0.,0.] for _ in texts]) as embed):
                    first=run_embeddings(d,rescan_source=True)
                    self.assertTrue(first["coverage"]["complete"],first)
                    sent=[text for call in embed.call_args_list for text in call.args[2]]
                    self.assertEqual(sent,[row[2] for row in original])
                self.assertTrue(source_completion_audit(d,member,text_only=True)["mechanical_proof_current"])
                # Temporary image disposal must not depend on translation/vector state.
                if __import__("os").name=="posix":
                    from evidence_lifecycle import evidence_session,dispose_text_groups,configured_reference
                    with evidence_session(d["evidence"],exclusive=True):
                        report=dispose_text_groups(d,receipt,configured_reference(d),
                            audit=lambda d,row:source_completion_audit(d,row,text_only=True))
                    self.assertEqual(report["retained_captures"],0)
                    self.assertEqual(list(d["evidence"].iterdir()),[])
                bad=Mock()
                bad.apply_rows.side_effect=RuntimeError("Synthetic translation error")
                self.assertEqual(translate_one(q,output,doc,bad),"FAILED")
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"SELECT count(*) FROM {output['table']} WHERE chunk_vector IS NOT NULL AND english_text IS NULL")
                        self.assertEqual(cur.fetchone()[0],len(original))
                finally:
                    conn.close()
                cfg={"model":"nmt","rpm":10000,"max_chars":30000,"timeout_seconds":60,"attempts":1}
                session=Mock()
                def reply(*args,**kwargs):
                    response=Mock(status_code=200)
                    response.json.return_value={"data":{"translations":[
                        {"detectedSourceLanguage":"fr","translatedText":"Translated clinical document"}
                        for _ in kwargs["json"]["q"]]}}
                    return response
                session.post.side_effect=reply
                translator=GoogleTranslation("unused",cfg,session=session)
                self.assertEqual(translate_one(q,output,doc,translator),"SUCCESS")
                self.assertEqual(translate_one(q,output,doc,translator),"SKIPPED")
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"SELECT chunk_id,native_text,chunk_text,english_text,chunk_vector,protocol_number FROM {output['table']} ORDER BY chunk_index")
                        actual=cur.fetchall()
                        self.assertEqual([(r[0],r[1]) for r in actual],[(r[0],r[1]) for r in original])
                        self.assertTrue(all(r[2]==r[3]=="Translated clinical document" and r[4] is None and r[5]=="ABC-2026-001" for r in actual))
                finally:
                    conn.close()
                with (patch.object(engine,"configparser",SimpleNamespace(ConfigParser=lambda:c)),
                      patch.object(c,"read",return_value=["config.ini"]),
                      patch.object(engine,"call",side_effect=lambda _cfg,_session,texts:[[0.,1.,0.] for _ in texts]) as embed):
                    second=run_embeddings(d,rescan_source=True)
                    self.assertTrue(second["coverage"]["complete"],second)
                    sent=[text for call in embed.call_args_list for text in call.args[2]]
                    self.assertEqual(sent,["Translated clinical document"]*len(actual))
            finally:
                conn=get_conn()
                try:
                    with conn:
                        with conn.cursor() as cur:
                            for schema,table in reversed(d["relations"]):
                                cur.execute("DROP TABLE IF EXISTS "+_safe_identifier(schema)+"."+_safe_identifier(table))
                finally:
                    conn.close()

    def test_deferred_pdf_translation_preserves_native_and_promotes_atomically(self):
        from production import finish_captured,status
        from page_stage import init
        from reuse_materialize import init_output,verify_output
        from deferred_ocr import init as init_ocr
        import deferred_translation as pending
        from retention_batch import run_batch
        from db import get_conn
        from profile_store import _safe_identifier
        from translation_stage import GoogleTranslation
        from unittest.mock import Mock
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            path,c=fixture(Path(tmp))
            suffix=uuid.uuid4().hex[:10]
            c["POSTGRES"].update(native_table="native_"+suffix,chunk_table="chunks_"+suffix)
            c["PIPELINE"].update(enable_translation="false",enable_embeddings="false")
            c["DEPLOYMENT"].update(overlap_embeddings="false",authorized_translation="false")
            save(path,c)
            d=resolve_configuration(path)
            p,q=d["capture"],d["retrieval"]
            self.assertFalse(d["enable_translation"])
            n=pending.names(q)
            try:
                init(p,apply=True)
                init_output(q,apply=True)
                init_ocr(p,apply=True)
                pending.init(q)
                output=verify_output(q)
                receipt=d["receipts"]/"deferred.jsonl"
                self.assertEqual(run_batch(d["inventory"],receipt,p,docx_config=d["docx"],config=d["batch"])["outcomes"],{"LOCAL_CAPTURE_VERIFIED":1})
                member=json.loads(receipt.read_text())
                doc=member["doc_id"]
                with patch("translation_stage._google_session") as forbidden:
                    self.assertEqual(finish_captured(d,receipt),{"SUCCESS":1})
                    forbidden.assert_not_called()
                marker,rows=pending.read(q,doc)
                self.assertTrue(rows)
                self.assertIn("Title: Test document",rows[0][6])
                self.assertEqual(status(d)["retrieval"]["chunks"],0)
                self.assertEqual(status(d)["translation_pending"]["PENDING"]["documents"],1)
                cfg={"model":"nmt","rpm":10000,"max_chars":30000,"timeout_seconds":60,"attempts":1}
                bad=Mock(identity="a"*64)
                bad.apply_rows.side_effect=RuntimeError("Synthetic translation error")
                self.assertEqual(pending.translate_one(q,output,doc,bad),"FAILED")
                self.assertEqual(pending.read(q,doc)[0],marker)
                self.assertEqual(status(d)["retrieval"]["chunks"],0)
                session=Mock()
                def reply(*args,**kwargs):
                    response=Mock(status_code=200)
                    response.json.return_value={"data":{"translations":[
                        {"detectedSourceLanguage":"fr","translatedText":"Translated document"}
                        for _ in kwargs["json"]["q"]]}}
                    return response
                session.post.side_effect=reply
                translator=GoogleTranslation("unused",cfg,session=session)
                self.assertEqual(pending.translate_one(q,output,doc,translator),"SUCCESS")
                self.assertEqual(pending.read(q,doc),(None,[]))
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"SELECT native_text,chunk_text,chunk_vector FROM {output['table']} WHERE doc_id=%s ORDER BY chunk_index",(doc,))
                        actual=cur.fetchall()
                    self.assertEqual([r[0] for r in actual],[r[6] for r in rows])
                    self.assertTrue(all(r[1]=="Translated document" and r[2] is None for r in actual))
                finally:
                    conn.close()
            finally:
                conn=get_conn()
                try:
                    with conn:
                        with conn.cursor() as cur:
                            for name in ("rows","docs"):
                                cur.execute(f"DROP TABLE IF EXISTS {n[name]}")
                            for schema,table in reversed(d["relations"]):
                                cur.execute("DROP TABLE IF EXISTS "+_safe_identifier(schema)+"."+_safe_identifier(table))
                finally:
                    conn.close()

    def test_config_to_preflight_capture_replay_and_chunk_publication(self):
        from production import _database,status
        from page_stage import init
        from reuse_materialize import init_output,run_one,verify_output
        from retention_batch import run_batch
        from db import get_conn
        from profile_store import _safe_identifier
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path,c=fixture(root)
            # Exercise real production capture, evidence, replay and downstream
            # publication with the new opt-in on disposable destination tables.
            c["DEPLOYMENT"]["native_table_prepass"]="true"
            # Real pgvector, deliberately small synthetic vectors. The provider
            # network boundary is mocked, not the distributed runtime.
            import uuid
            c["AZURE_OPENAI_EMBEDDING"].update(dimensions="3",
                api_base="https://ci-"+uuid.uuid4().hex+".invalid",
                api_key="not-a-key",api_version="ci-only",deployment="ci-only",model="ci-only")
            save(path,c)
            d=resolve_configuration(path)
            p,q=d["capture"],d["retrieval"]
            conn=get_conn()
            try:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT current_database()")
                        self.assertEqual(cur.fetchone()[0],"embedding_test")
                        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
                        for schema,table in reversed(d["relations"]):
                            cur.execute("DROP TABLE IF EXISTS "+_safe_identifier(schema)+"."+_safe_identifier(table))
            finally:
                conn.close()
            try:
                before=_database(d,before_init=True)
                empty=status(d)
                self.assertIsNone(empty["native"])
                self.assertIsNone(empty["retrieval"])
                self.assertIsNone(empty["ocr"])
                self.assertFalse(empty["writes"])
                self.assertFalse(empty["cloud_calls"])
                self.assertFalse(before["native_tables_ready"])
                self.assertFalse(before["retrieval_tables_ready"])
                with self.assertRaisesRegex(ValueError,"absent"):
                    _database(d)
                init(p,apply=True)
                init_output(q,apply=True)
                ready=_database(d)
                self.assertTrue(ready["native_tables_ready"])
                self.assertTrue(ready["retrieval_tables_ready"])
                empty=status(d)
                self.assertEqual(empty["native"]["documents"],0)
                self.assertEqual(empty["retrieval"]["chunks"],0)
                self.assertIsNone(empty["ocr"])
                for i in range(2):
                    receipt=d["receipts"]/f"run-{i}.jsonl"
                    report=run_batch(d["inventory"],receipt,p,docx_config=d["docx"],config=d["batch"])
                    self.assertEqual(report["outcomes"],{"LOCAL_CAPTURE_VERIFIED":1},report)
                    record=json.loads(receipt.read_text())
                    self.assertEqual(record["native_status"],"SUCCESS" if i==0 else "SKIPPED")
                    self.assertEqual(record["rendered_pages"],1 if i==0 else 0)
                    if i==0:
                        from native_table_prepass import qualified_runtime
                        counts=record["native_table_prepass_counts"]
                        self.assertEqual(counts,{"NEGATIVE_PREPASS":1} if qualified_runtime()
                                         else {"UNSUPPORTED":1})
                # Directory mode requires neither deadline nor input inventory.
                from retention_batch import run_root
                extra=d["receipts"]/"directory-replay.jsonl"
                report=run_root(d["source"],extra,p,docx_config=d["docx"],config=d["batch"])
                self.assertEqual(report["outcomes"],{"LOCAL_CAPTURE_VERIFIED":1})
                record=json.loads(extra.read_text())
                self.assertEqual(record["native_status"],"SKIPPED")
                self.assertTrue(record["source_sha256"])
                import hashlib
                doc_id=hashlib.sha256(str((d["source"]/"doc.pdf").resolve()).encode()).hexdigest()
                n=verify_output(q)
                self.assertEqual(q["output"]["text_contract"],"english_v1")
                self.assertEqual(run_one(doc_id,q,n)["status"],"FAILED")
                # Actual root -> native DB -> retained OCR and model -> same
                # chunk table. Real PDF bytes, real DB, actual provider
                # adapters mocked only at network boundary.
                import io
                import fitz
                from PIL import Image
                from vision_ocr import OcrResult
                import deferred_ocr as ocr
                from production import finish_captured
                src=d["source"]/"scanned.pdf"
                image=io.BytesIO()
                Image.new("RGB",(240,180),"white").save(image,format="PNG")
                with fitz.open() as pdf:
                    page=pdf.new_page(width=240,height=180)
                    page.insert_image(page.rect,stream=image.getvalue())
                    pdf.save(src)
                receipt=d["receipts"]/"full-run.jsonl"
                cap=run_root(d["source"],receipt,p,docx_config=d["docx"],config=d["batch"])
                self.assertEqual(cap["outcomes"],{"LOCAL_CAPTURE_VERIFIED":2},cap)
                scanned=next(x for x in map(json.loads,receipt.read_text().splitlines()) if x["doc_id"]!=doc_id)
                self.assertEqual(scanned["format"],"pdf")
                src.unlink()
                ocr.init(p,apply=True)
                model=json.loads((REPO/"profiles/visual_enrichment_example.json").read_text())
                execution=json.loads((REPO/"profiles/visual_enrichment_execution_example.json").read_text())
                model["authorized_provider"]=True
                execution.update(authorized_result_storage=True,workers=2,read_workers=1,rpm=60000,tpm=10000000)
                d.update(authorized_ocr=True,visual_llm=(model,execution),
                         translation={"model":"nmt","rpm":10000,"max_chars":30000,"timeout_seconds":60,"attempts":1})
                raw=json.dumps({"observations":[{"target":"page","observation":"A visual field is visible",
                    "caption_quote":"","uncertainty":"limited"}],"limitations":[]})
                from unittest.mock import Mock
                session=Mock()
                session.post.return_value.status_code=200
                def translation_reply(*args,**kwargs):
                    response=Mock()
                    response.status_code=200
                    response.json.return_value={"data":{"translations":[
                        {"detectedSourceLanguage":"en" if "MODEL" in value else "fr",
                         "translatedText":value if "MODEL" in value else "Translated clinical document"}
                        for value in kwargs["json"]["q"]]}}
                    return response
                session.post.side_effect=translation_reply
                with (patch("translation_stage._google_session",return_value=session),
                      patch("ocr_quota.detect_project_id",return_value="ci-only"),
                      patch("ocr_quota.init_quota",return_value="ci-only"),
                      patch("ocr_quota.PostgresOcrLimiter"),
                      patch("vision_ocr.batch_document_text_detection",
                            side_effect=lambda images,**kw:[OcrResult("",0,0,"",True) for _ in images]) as vision,
                      patch("azure_client.call_visual_structured",return_value=(raw,{})) as llm):
                    first=finish_captured(d,receipt)
                    self.assertEqual(first,{"SUCCESS":2},first)
                    self.assertGreater(vision.call_count,0)
                    self.assertEqual(llm.call_count,1)
                    self.assertEqual(session.post.call_count,2)
                    counts=vision.call_count,llm.call_count,session.post.call_count
                    second=finish_captured(d,receipt)
                    self.assertEqual(second,{"SKIPPED":2},second)
                    self.assertEqual((vision.call_count,llm.call_count,session.post.call_count),counts)
                # A same-source-byte native republish with a different extraction
                # identity must not replace the existing retrieval transaction.
                from page_stage import names as stage_names
                from reuse_materialize import save_document
                cn=get_conn()
                try:
                    with cn.cursor() as cur:
                        cur.execute(f"""SELECT source_hash,extraction_hash,page_count,completed_at
                            FROM {stage_names(p)['docs']} WHERE doc_id=%s""",(doc_id,))
                        version=cur.fetchone()
                        cur.execute(f"""SELECT chunk_id,doc_id,profile_hash,chunk_index,
                            file_path,file_name,native_text,chunk_text,page_start,page_end,
                            section_title,headers::text,document_metadata::text,
                            chunk_metadata::text,content_types::text,metadata_evidence::text
                            FROM {n['table']} WHERE doc_id=%s ORDER BY chunk_index""",(doc_id,))
                        old_rows=cur.fetchall()
                        cur.execute(f"SELECT * FROM {n['status']} WHERE doc_id=%s",(doc_id,))
                        old_status=cur.fetchone()
                        cur.execute(f"SELECT source_binding FROM {n['status']} WHERE doc_id=%s",(doc_id,))
                        binding=cur.fetchone()[0]
                        self.assertEqual(binding["source_sha256"],version[0])
                        self.assertEqual(binding["extraction_hash"],version[1])
                        self.assertEqual(binding["physical_pages"],version[2])
                        self.assertEqual(binding["native_completed_at"],version[3].astimezone(__import__("datetime").timezone.utc).isoformat())
                        self.assertEqual(binding["format"],"pdf")
                        self.assertEqual(len(binding["capture_id"]),64)
                    cn.rollback()
                    self.assertTrue(old_rows)
                    other_hash="0"*64 if version[1]!="0"*64 else "1"*64
                    stale=(version[0],other_hash,version[2],version[3])
                    with self.assertRaisesRegex(ValueError,"Native publication version changed"):
                        save_document(doc_id,"f"*64,q,n,old_rows,expected_native_version=stale)
                    with cn.cursor() as cur:
                        cur.execute(f"SELECT * FROM {n['status']} WHERE doc_id=%s",(doc_id,))
                        self.assertEqual(cur.fetchone(),old_status)
                        cur.execute(f"SELECT chunk_id,chunk_text FROM {n['table']} WHERE doc_id=%s ORDER BY chunk_index",(doc_id,))
                        self.assertEqual(cur.fetchall(),[(r[0],r[7]) for r in old_rows])
                finally:
                    cn.rollback()
                    cn.close()
                report=status(d)
                self.assertEqual(report["native"]["documents"],2)
                self.assertEqual(report["native"]["pages"],2)
                self.assertEqual(report["retrieval"]["documents"],2)
                self.assertGreater(report["retrieval"]["chunks"],0)
                self.assertTrue(report["retrieval"]["profile_matches"])
                self.assertEqual(report["ocr"]["statuses"],{"VISUAL_PENDING":1})
                from optional_enrichment import run as enrich
                d["optional_enrichment"]={"enabled":True,"metadata":True,"table_summaries":False,
                     "first_pages":10,"max_context_bytes":16000,"max_requests":1}
                conn=get_conn()
                try:
                    with conn:
                        with conn.cursor() as cur:
                            cur.execute(f"UPDATE {n['table']} SET document_metadata=document_metadata-'document_title' WHERE doc_id=%s",(doc_id,))
                            cur.execute(f"SELECT chunk_id FROM {n['table']} WHERE doc_id=%s",(doc_id,))
                            cid=cur.fetchone()[0]
                finally:
                    conn.close()
                preview=enrich(d,doc_id)
                self.assertEqual(preview["outcomes"],{"ELIGIBLE":1})
                self.assertFalse(preview["writes"])
                candidate=json.dumps({"value":"Test document","citations":[{"chunk_id":cid,"quote":"Test document"}]})
                with patch("azure_client.call_visual_structured",return_value=(candidate,{})) as api:
                    self.assertEqual(enrich(d,doc_id,apply=True)["outcomes"],{"REVIEW_REQUIRED":1})
                    self.assertEqual(enrich(d,doc_id,apply=True)["outcomes"],{"SKIPPED":1})
                    self.assertEqual(api.call_count,1)
                other={**d,"retrieval":{**q,"_fingerprint":"0"*64}}
                self.assertFalse(status(other)["retrieval"]["profile_matches"])
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"""SELECT chunk_text,chunk_metadata->>'source_text_status',native_text
                            FROM {n['table']} WHERE doc_id=%s""",(scanned["doc_id"],))
                        result=cur.fetchall()
                        self.assertTrue(any("A visual field is visible" in x[0] and x[1]=="MODEL_OBSERVATIONS_UNVERIFIED" and x[2] is None for x in result))
                        cur.execute(f"SELECT native_text,chunk_text FROM {n['table']} WHERE doc_id=%s",(doc_id,))
                        native,english=cur.fetchone()
                        self.assertIn("Title: Test document",native)
                        self.assertEqual(english,"Translated clinical document")
                finally:
                    conn.close()
                # Actual distributed discovery, quota, claim, failure ledger,
                # persistence and replay on the very same English chunks.
                import copy
                import hashlib
                from types import SimpleNamespace
                import fast_embedding_runtime as engine
                from production import run_embeddings
                ep=copy.deepcopy(q)
                ep["embedding"]["enabled"]=True
                job=engine.identity(ep,c["AZURE_OPENAI_EMBEDDING"],None)
                deployment=c["AZURE_OPENAI_EMBEDDING"]["deployment"]
                quota=hashlib.sha256((c["AZURE_OPENAI_EMBEDDING"]["api_base"].lower()+":"+deployment.lower()).encode()).hexdigest()
                d["limits"].update(embedding_max_chunks=0,embedding_workers=2)
                def embedding_reply(_cfg,_session,texts):
                    if "Translated clinical document" in texts:
                        raise engine.ApiError("Synthetic invalid input",400)
                    return [[1.0,0.0,0.0] for _ in texts]
                try:
                    with (patch.object(engine,"configparser",SimpleNamespace(ConfigParser=lambda:c)),
                          patch.object(c,"read",return_value=["config.ini"]),
                          patch.object(engine,"call",side_effect=embedding_reply) as embed):
                        failed=run_embeddings(d,rescan_source=True)
                        self.assertFalse(failed["coverage"]["complete"],failed)
                        self.assertGreater(failed["coverage"]["missing_vectors"],0)
                        self.assertGreater(failed["states"].get("FAILED",0),0)
                        self.assertGreater(failed["coverage"]["embedded_chunks"],0)
                        self.assertGreater(embed.call_count,0)
                        embed.side_effect=lambda _cfg,_session,texts:[[1.0,0.0,0.0] for _ in texts]
                        recovered=run_embeddings(d,retry_failed=True,rescan_source=True)
                        self.assertTrue(recovered["coverage"]["complete"],recovered)
                        self.assertEqual(recovered["coverage"]["missing_vectors"],0)
                        self.assertEqual(recovered["coverage"]["chunks"],report["retrieval"]["chunks"])
                        calls=embed.call_count
                        replay=run_embeddings(d,rescan_source=True)
                        self.assertTrue(replay["coverage"]["complete"],replay)
                        self.assertEqual(embed.call_count,calls)
                        # Real DB ledger: a committed document is admitted while
                        # intake is open. Another eligible document is deliberately
                        # not notified and must be caught by the final sweep.
                        import concurrent.futures
                        import threading
                        feed=engine.PublicationFeed(capacity=1)
                        started=threading.Event()
                        def make_eligible(doc):
                            cn=get_conn()
                            try:
                                with cn:
                                    with cn.cursor() as cur:
                                        cur.execute(f"UPDATE {n['table']} SET chunk_vector=NULL WHERE doc_id=%s",(doc,))
                                        self.assertGreater(cur.rowcount,0)
                            finally:
                                cn.close()
                        def streaming_reply(_cfg,_session,texts):
                            started.set()
                            return [[1.0,0.0,0.0] for _ in texts]
                        embed.side_effect=streaming_reply
                        make_eligible(doc_id)
                        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                            future=pool.submit(run_embeddings,d,rescan_source=True,publication_feed=feed)
                            try:
                                feed.notify(doc_id)
                                self.assertTrue(started.wait(15),"No embedding while intake was open")
                                self.assertFalse(future.done())
                                make_eligible(scanned["doc_id"])
                            finally:
                                feed.finish(final_scan=True)
                            streamed=future.result(timeout=60)
                        self.assertTrue(streamed["coverage"]["complete"],streamed)
                        self.assertEqual(streamed["coverage"]["missing_vectors"],0)
                        self.assertTrue(streamed["publication_streaming"]["final_scan"])
                        self.assertEqual(streamed["publication_streaming"]["notified"],1)
                        self.assertEqual(streamed["coverage"]["publication_mismatch_documents"],0)
                        from production import embedding_completion,source_completion_audit
                        member=next(x for x in map(json.loads,receipt.read_text().splitlines()) if x["doc_id"]==doc_id)
                        proof=source_completion_audit(d,member,job)
                        self.assertTrue(proof["mechanical_proof_current"],proof)
                        self.assertFalse(proof["purge_safe"])
                        self.assertTrue(source_completion_audit(d,member,text_only=True)["mechanical_proof_current"])
                        wrong={**member,"source_sha256":"0"*64}
                        self.assertFalse(source_completion_audit(d,wrong,job)["mechanical_proof_current"])
                        cn=get_conn()
                        try:
                            with cn:
                                with cn.cursor() as cur:
                                    cur.execute(f"UPDATE {n['status']} SET chunk_count=chunk_count+1 WHERE doc_id=%s",
                                                (doc_id,))
                            mismatch=embedding_completion(d,streamed)
                            self.assertFalse(source_completion_audit(d,member,job)["mechanical_proof_current"])
                            self.assertFalse(source_completion_audit(d,member,text_only=True)["mechanical_proof_current"])
                            self.assertFalse(mismatch["complete"])
                            self.assertEqual(mismatch["missing_vectors"],0)
                            self.assertEqual(mismatch["publication_mismatch_documents"],1)
                        finally:
                            try:
                                with cn:
                                    with cn.cursor() as cur:
                                        cur.execute(f"UPDATE {n['status']} SET chunk_count=chunk_count-1 WHERE doc_id=%s",
                                                    (doc_id,))
                            finally:
                                cn.close()
                finally:
                    conn=get_conn()
                    try:
                        with conn:
                            with conn.cursor() as cur:
                                # Only this test's private job and quota.
                                cur.execute("SELECT to_regclass('embedding_runtime.runs')")
                                if cur.fetchone()[0]:
                                    for table in ("failure_events","tasks","runs"):
                                        cur.execute(f"DELETE FROM embedding_runtime.{table} WHERE job_key=%s",(job,))
                                    cur.execute("DELETE FROM embedding_runtime.quota WHERE deployment_key=%s",(quota,))
                    finally:
                        conn.close()
            finally:
                conn=get_conn()
                try:
                    with conn:
                        with conn.cursor() as cur:
                            for schema,table in reversed(d["relations"]):
                                cur.execute("DROP TABLE IF EXISTS "+_safe_identifier(schema)+"."+_safe_identifier(table))
                finally:
                    conn.close()


if __name__=="__main__":
    unittest.main()

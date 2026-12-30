"""Exact source reconciliation contract; no cloud or DB writes."""
from copy import deepcopy
import hashlib
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from ocr_reconciliation import MODE, DETECTOR, reconcile_outline_words
import deferred_ocr as ocr
from processing_profile import load_profile


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def source_ref(page=1):
    return {"version":1,"source":"original_pdf","source_page":page,
            "detector":DETECTOR,"candidate_index":0,
            "status":"PENDING_OCR_OR_VISUAL_ENRICHMENT",
            "structured_table_recovered":False}


def word(text,x,y,w=15,h=8):
    return {"kind":"word","text":text,"polygon":[[x,y],[x+w,y],[x+w,y+h],[x,y+h]],
            "confidence":.98}


def case():
    ref=source_ref()
    raw="Appendix 10\n\nAppendix 10\n2 mg ; ± 5\n\nFooter 1"
    regs=[word("Appendix",20,12,30),word("10",55,12,10),
          word("Appendix",20,60,30),word("10",55,60,10),
          word("2",20,75,3),word("mg",28,75,10),word(";",40,75,2),
          word("±",45,75,5),word("5",52,75,3),
          word("Footer",20,180,25),word("1",50,180,5)]
    es=[{"type":"vector_region","bbox":[0,0,200,200],"text":"",
         "reading_order":0,"unresolved_region":ref},
        {"type":"text","bbox":[18,10,70,23],"reading_order":1,"text":"Appendix 10"},
        {"type":"text","bbox":[18,178,70,191],"reading_order":2,"text":"Footer\n1"}]
    return raw,regs,dict(source_ref=ref,asset_bbox=[0,0,200,200],page=1,
                         width=200,height=200,rotation=0,elements=es,dpi=72)


class OutlineReconciliationTest(unittest.TestCase):
    def test_exact_geometry_preserves_same_words_elsewhere_and_raw_offsets(self):
        raw,regs,k=case()
        before=deepcopy((raw,regs,k))
        proj,meta=reconcile_outline_words(raw,regs,**k)
        self.assertEqual(proj,"Appendix 10\n2 mg ; ± 5")
        self.assertEqual(meta["raw_text_sha256"],sha(raw))
        self.assertEqual(meta["projection_text_sha256"],sha(proj))
        self.assertEqual(meta["raw_word_count"],len(regs))
        self.assertEqual(meta["retained_word_count"],7)
        self.assertEqual(len(meta["suppressed_native_blocks"]),2)
        for s in meta["retained_raw_spans"]:
            self.assertEqual(raw[s["raw_char_start"]:s["raw_char_end"]],
                             proj[s["projection_char_start"]:s["projection_char_end"]])
        self.assertEqual((raw,regs,k),before)
        self.assertFalse(meta["ocr_accuracy_verified"])
        self.assertFalse(meta["source_facts_verified"])
        self.assertFalse(meta["reading_order_verified"])

    def test_missing_entire_native_block_keeps_other_body(self):
        raw,regs,k=case()
        raw=raw[raw.index("\n")+2:]
        proj,meta=reconcile_outline_words(raw,regs[2:],**k)
        self.assertEqual(proj,"Appendix 10\n2 mg ; ± 5")
        self.assertEqual(len(meta["suppressed_native_blocks"]),1)

    def test_fail_closed_on_ambiguous_or_incomplete_word_evidence(self):
        for mode in ("overlap","native_mismatch","raw_mismatch","polygon",
                     "other_visual","table","widget","rotation","page",
                     "partial_crop","competing","missing_elements","word_detail",
                     "empty_body","evidence_record"):
            with self.subTest(mode=mode):
                raw,regs,k=case()
                if mode=="overlap": regs[0]=word("Appendix",0,12,40)
                if mode=="native_mismatch": k["elements"][1]["text"]="Appendix 11"
                if mode=="raw_mismatch": raw=raw.replace("2 mg","9 mg")
                if mode=="polygon": regs[0]["polygon"][1][0]=201
                if mode=="other_visual": k["elements"].append({"type":"image","visual_asset":{"x":1}})
                if mode=="table": k["elements"].append({"type":"table"})
                if mode=="widget": k["elements"][1]["semantic_role"]="form_widget"
                if mode=="rotation": k["rotation"]=90
                if mode=="page": k["page"]=2
                if mode=="partial_crop": k["asset_bbox"]=[0,0,199,200]
                if mode=="competing":
                    k["elements"].append({**k["elements"][1],"reading_order":3})
                if mode=="missing_elements": k["elements"]=None
                if mode=="word_detail": regs[0]["kind"]="block"
                if mode=="empty_body": raw="Appendix 10\nFooter 1"; regs=regs[:2]+regs[-2:]
                if mode=="evidence_record": k["source_ref"]=None
                with self.assertRaises(ValueError):
                    reconcile_outline_words(raw,regs,**k)

    def test_profile_is_opt_in_and_identity_changes(self):
        root=Path(__file__).resolve().parents[1]
        path=str(root/"profiles"/"regulatory_strict_prose.example.yml")
        base=load_profile(path)
        enabled=load_profile(path,[f"chunking.ocr_native_reconciliation={MODE}"])
        self.assertNotIn("ocr_native_reconciliation",base["chunking"])
        self.assertEqual(enabled["chunking"]["ocr_native_reconciliation"],MODE)
        self.assertNotEqual(base["_fingerprint"],enabled["_fingerprint"])
        with self.assertRaises(ValueError):
            load_profile(path,["chunking.ocr_native_reconciliation=unknown"])

    def test_retrieval_projects_outline_only_and_preserves_other_asset(self):
        raw,regs,k=case()
        cfg={**ocr._DEFAULTS,"render_dpi":72}
        profile={"chunking":{"ocr_native_reconciliation":MODE}}
        aid="a"*64
        row=(aid,1,"vector_region",k["asset_bbox"],"TEXT_READY",raw,.99,"en",None,
             k["source_ref"],regs,k["width"],k["height"],k["rotation"],k["elements"])
        redaction=("b"*64,2,"vector_region",[10,20,40,50],"VISUAL_PENDING","",0,"","NO_OCR_TEXT",
                   None,None,None,None,None,None)
        conn=MagicMock()
        cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[row,redaction]
        with patch("db.get_conn",return_value=conn),patch.object(
                ocr,"tables",return_value={"ocr":"s.ocr","docs":"s.docs","published":"s.pages"}),patch.object(
                ocr,"settings",return_value=cfg):
            parts,pages=ocr.retrieval_results(profile,"d","s",2,sha(aid+"b"*64))
            self.assertEqual(pages,[1,2])
            self.assertEqual(len(parts),1)
            self.assertEqual(parts[0]["text"],"Appendix 10\n2 mg ; ± 5")
            self.assertEqual(parts[0]["provenance"]["text_offset_reference"],"reconciled_ocr_projection")
            self.assertEqual(parts[0]["provenance"]["native_ocr_reconciliation"]["raw_text_sha256"],sha(raw))
            sql=cur.execute.call_args.args[0]
            self.assertIn("p.source_hash=j.source_hash",sql)
            self.assertIn("p.extraction_hash=j.extraction_hash",sql)
            self.assertIn("j.ocr_regions",sql)
            with self.assertRaisesRegex(ValueError,"identity mismatch"):
                ocr.retrieval_results(profile,"d","s",2,"wrong")
            bad=list(row);bad[4]="VISUAL_PENDING"
            cur.fetchall.return_value=[tuple(bad),redaction]
            with self.assertRaisesRegex(ValueError,"transcription incomplete"):
                ocr.retrieval_results(profile,"d","s",2)
            cur.fetchall.return_value=[row[:9],redaction[:9]]
            orig,pages=ocr.retrieval_results({"chunking":{}},"d","s",2)
            self.assertEqual(orig[0]["text"],raw)
            self.assertNotIn("native_ocr_reconciliation",orig[0]["provenance"])
            self.assertNotIn("j.ocr_regions",cur.execute.call_args.args[0])


if __name__=="__main__":
    unittest.main()

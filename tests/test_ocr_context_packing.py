"""OCR context candidate: no DB or cloud calls, no inferred table cells."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from processing_profile import load_profile
from reuse_materialize import _pack_ocr_page_regions, append_enrichment_rows
import visual_enrichment as visual


def part(text, i, bbox, page=1, kind="ocr", version="a"*64):
    return {"kind":kind,"page":page,"text":text,
            "provenance":{"asset_id":str(i),"ocr_hash":version,"bbox":bbox,
                          "source_facts_verified":False}}


class TestOcrContextPacking(unittest.TestCase):
    def test_preserves_numeric_multilingual_and_marks_with_offsets(self):
        parts=[part("剂量",1,[10,10,20,20]),part("−0.25",2,[22,10,40,20]),
               part("☑",3,[42,10,50,20]),part("否",4,[52,10,62,20])]
        packed=list(_pack_ocr_page_regions(parts[::-1],100,len))
        self.assertEqual(len(packed),1)
        self.assertEqual(packed[0]["text"],"剂量\n−0.25\n☑\n否")
        provenance=packed[0]["provenance"]
        self.assertFalse(provenance["logical_rows_verified"])
        self.assertFalse(provenance["source_facts_verified"])
        for original,span in zip(parts,provenance["ocr_components"]):
            self.assertEqual(span["provenance"],original["provenance"])
            self.assertEqual(packed[0]["text"][span["chunk_char_start"]:span["chunk_char_end"]],original["text"])
            self.assertEqual(span["char_end"],len(original["text"]))

    def test_no_cross_page_distant_missing_geometry_or_mixed_ocr_hash(self):
        parts=[part("1",1,[0,0,5,5]),part("2",2,[400,400,410,410]),
               part("3",3,[0,0,5,5],page=2),part("4",4,None,page=2),
               part("5",5,[6,0,10,5],page=2,version="b"*64),
               part("visual",6,None,page=2,kind="visual_model")]
        result=list(_pack_ocr_page_regions(parts,100,len))
        self.assertCountEqual(result,parts)

    def test_token_and_component_bounds_no_drop(self):
        parts=[part("x",i,[i,0,i+1,1]) for i in range(180)]
        result=list(_pack_ocr_page_regions(parts,17,len))
        self.assertTrue(all(len(p["text"])<=17 for p in result))
        self.assertEqual(sum(len(p["provenance"].get("ocr_components",[None])) for p in result),180)
        self.assertEqual(sum(p["text"].count("x") for p in result),180)
        wide=list(_pack_ocr_page_regions(parts,10000,len))
        self.assertTrue(all(len(p["provenance"].get("ocr_components",[None]))<=64 for p in wide))

    def test_profile_mode_changes_identity_without_changing_legacy(self):
        overrides=["chunking.strategy=toc_then_semantic","chunking.boundary_mode=semantic_v2"]
        old=load_profile(None,overrides)
        new=load_profile(None,overrides+["chunking.ocr_context_mode=page_regions_v1"])
        self.assertNotEqual(old["_fingerprint"],new["_fingerprint"])
        self.assertNotIn("ocr_context_mode",old["chunking"])
        with self.assertRaises(ValueError):
            load_profile(None,overrides+["chunking.ocr_context_mode=unknown"])

    def test_publication_keeps_singletons_and_composite_metadata(self):
        profile={"_fingerprint":"f"*64,"chunking":{"tokenizer":"cl100k_base",
                 "min_tokens":1,"max_tokens":64,"boundary_mode":"semantic_v2",
                 "ocr_context_mode":"page_regions_v1"},
                 "embedding":{"input_fields":["chunk_text"]},"metadata":{}}
        struct=SimpleNamespace(doc_id="d",file_name="source.pdf",file_path="s3://example/source.pdf",
                               page_count=2,source_metadata={})
        parts=[part("1",1,[0,0,5,5]),part("2",2,[6,0,10,5]),
               part("third",3,None,page=2)]
        with patch("metadata_extractor.attach_metadata",return_value={}):
            rows=append_enrichment_rows(struct,profile,[],parts)
        self.assertEqual([r[6] for r in rows],["1\n2","third"])
        meta=json.loads(rows[0][13])
        self.assertEqual(meta["ocr_context_mode"],"page_regions_v1")
        self.assertEqual(meta["char_offsets"],"composite_text")
        self.assertEqual(len(meta["source_provenance"]["ocr_components"]),2)
        self.assertEqual(json.loads(rows[1][13])["source_provenance"]["asset_id"],"3")
        self.assertEqual(meta["next_chunk_id"],rows[1][0])


class TestNumericVisualRecovery(unittest.TestCase):
    def test_numeric_rejection_gets_one_validated_retry(self):
        error=visual.VisualObservationContractError(
            "Numeric observation prohibited; retain source quote separately")
        prepared={"request_id":"original"}
        alt={"request_id":"alternative"}
        with patch.object(visual,"_cache_path") as cache, \
             patch.object(visual,"targeted_recovery",return_value=(alt,{})), \
             patch.object(visual,"_execute_page",side_effect=[error,{"status":"COMPLETED_UNVERIFIED"}]) as execute:
            cache.return_value.exists.return_value=False
            metrics={}
            result=visual.execute_with_targeted_recovery(None,prepared,{},{"max_attempts":3},None,None,metrics=metrics)
            self.assertEqual(result["status"],"COMPLETED_UNVERIFIED")
            self.assertEqual(execute.call_count,2)
            self.assertEqual(execute.call_args.args[3]["max_attempts"],1)
            self.assertEqual(metrics["targeted_recovery_transitions"],1)

    def test_second_numeric_rejection_is_not_accepted(self):
        error=visual.VisualObservationContractError(
            "Numeric observation prohibited; retain source quote separately")
        with patch.object(visual,"_cache_path") as cache, \
             patch.object(visual,"targeted_recovery",return_value=({},{})), \
             patch.object(visual,"_execute_page",side_effect=[error,error]) as execute:
            cache.return_value.exists.return_value=False
            with self.assertRaises(visual.VisualObservationContractError):
                visual.execute_with_targeted_recovery(None,{}, {},{"max_attempts":3},None,None)
            self.assertEqual(execute.call_count,2)


if __name__=="__main__":
    unittest.main()

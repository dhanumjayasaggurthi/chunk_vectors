"""Public visual fixture replay input validation; no network or cloud calls."""
from __future__ import annotations

import hashlib
import json
import time
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import fitz
import public_visual_evidence_benchmark as benchmark


class PublicVisualReplayTests(unittest.TestCase):
    def test_local_original_copy_is_bounded_and_checksum_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / "official.pdf"
            with fitz.open() as pdf:
                pdf.new_page().insert_text((30, 30), "Synthetic test input")
                pdf.save(original)
            data = original.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            destination = root / "copy.pdf"
            self.assertEqual(
                benchmark.copy_verified_public_pdf(original, destination, len(data), digest.upper()),
                digest)
            self.assertEqual(destination.read_bytes(), data)
            destination.unlink()
            self.assertEqual(original.read_bytes(), data)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                benchmark.copy_verified_public_pdf(original, root / "bad.pdf", len(data), "0"*64)
            with self.assertRaisesRegex(ValueError, "download limit"):
                benchmark.copy_verified_public_pdf(original, root / "oversize.pdf", len(data)-1, digest)
            with self.assertRaisesRegex(ValueError, "recorded SHA-256"):
                benchmark.copy_verified_public_pdf(original, root / "unverified.pdf", len(data), "")
            self.assertEqual(original.read_bytes(), data)

    def test_local_cli_requires_one_named_case_hash_and_separate_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps({"sources": [["case", "https://example.org/fixture.pdf", 1, 0]]}))
            original = root / "original.pdf"
            original.write_bytes(b"original")
            report = root / "report.json"
            args = ["bench", str(config), str(report)]
            local = ["--local-pdf", str(original)]
            checksum = ["--source-sha256", "a"*64]
            invalid_args = [args + local + checksum, args + ["case"] + local,
                            args + ["synthetic_long_document"] + local + checksum,
                            args + ["case"] + checksum,
                            ["bench", str(config), str(original), "case"] + local + checksum]
            for invalid in invalid_args:
                with self.subTest(args=invalid):
                    with patch("sys.argv", invalid), self.assertRaises(SystemExit) as exc:
                        benchmark.main()
                    self.assertEqual(exc.exception.code, 2)
            self.assertEqual(original.read_bytes(), b"original")
            with patch("sys.argv", args + ["case"] + local + checksum), \
                    patch.object(benchmark, "check", return_value={"source": "case"}) as check:
                benchmark.main()
            check.assert_called_once_with(
                ["case", "https://example.org/fixture.pdf", 1, 0], json.loads(config.read_text()),
                local_pdf=original, source_sha256="a"*64)
            self.assertTrue(json.loads(report.read_text())["passed"])
            self.assertEqual(original.read_bytes(), b"original")


class DecodeIntegrityTests(unittest.TestCase):
    @staticmethod
    def make_pdf(path, *, damaged):
        # Real malformed RunLengthDecode stream, not a mocked renderer error.
        with fitz.open() as pdf:
            page = pdf.new_page(width=100, height=100)
            page.insert_text((10, 15), "Synthetic text control")
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 2, 2), False)
            pix.clear_with(0)
            xref = page.insert_image(fitz.Rect(20, 20, 80, 80), pixmap=pix)
            page = pdf.new_page(width=100, height=100)
            page.insert_image(fitz.Rect(20, 20, 80, 80), xref=xref)
            stream = b"\x0b\xff\x00" if damaged else b"\x0b" + bytes([0, 0, 255] * 4) + b"\x80"
            pdf.update_stream(xref, stream, compress=False)
            pdf.xref_set_key(xref, "Filter", "/RunLengthDecode")
            pdf.save(path)

    def test_read_only_audit_detects_padded_image_on_each_reused_xref(self):
        from visual_evidence import audit_decode, digest_file
        with tempfile.TemporaryDirectory() as tmp:
            for damaged in (False, True):
                path = Path(tmp) / f"{damaged}.pdf"
                self.make_pdf(path, damaged=damaged)
                before = digest_file(path)
                result = audit_decode(path, dpi=150)
                self.assertEqual(result["decode_gate_passed"], not damaged)
                self.assertEqual(result["source_sha256"], before)
                self.assertEqual(digest_file(path), before)
                self.assertTrue(result["all_pages_audited"])
                self.assertEqual(result["rendered_pages"], 2)
                self.assertFalse(result["semantic_quality_verified"])
                if damaged:
                    self.assertEqual(result["issues"], [
                        {"page_number": n, "code": "SOURCE_PDF_DECODE_WARNING"}
                        for n in (1, 2)])
                else:
                    self.assertEqual(result["issues"], [])
                    self.assertFalse(audit_decode(path, first=2, last=2, dpi=150)["all_pages_audited"])

    def test_guard_never_uses_legacy_evidence_and_replays_healthy_pages(self):
        from visual_evidence import (capture, capture_identity, digest_file,
                                     _capture_id, _paths, SourceDecodeIntegrityError)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = {"dpi": 150, "strict_decode_guard": True}
            damaged = root / "bad.pdf"
            self.make_pdf(damaged, damaged=True)
            kw = {"policy_id": "decode_test", "authorized_page_derivatives": True}
            legacy = capture(damaged, root / "evidence", 1, 2, settings={"dpi": 150}, **kw)
            cid = _capture_id(capture_identity(digest_file(damaged), settings, kw["policy_id"], str(fitz.VersionBind)))
            self.assertNotEqual(legacy["capture_id"], cid)
            with self.assertRaises(SourceDecodeIntegrityError) as exc:
                capture(damaged, root / "evidence", 1, 2, settings=settings, **kw)
            self.assertEqual(exc.exception.page_number, 1)
            self.assertFalse(_paths(root / "evidence", cid, 1)[1].exists())
            healthy = root / "good.pdf"
            self.make_pdf(healthy, damaged=False)
            initial = capture(healthy, root / "evidence", 1, 2, settings=settings, **kw)
            replay = capture(healthy, root / "evidence", 1, 2, settings=settings, **kw)
            self.assertEqual(initial["rendered_pages"], 2)
            self.assertEqual(replay["rendered_pages"], 0)
            self.assertEqual(initial["capture_id"], replay["capture_id"])

    def test_failed_capture_receipt_retains_page_without_source_payload(self):
        from retention_batch import _capture_one_scoped
        from visual_evidence import SourceDecodeIntegrityError
        with patch("page_stage.stage_one", side_effect=SourceDecodeIntegrityError(4)):
            receipt = _capture_one_scoped({"path": "/synthetic/document.pdf"}, {}, {}, {}, {},
                                          datetime.now(timezone.utc), time.monotonic())
        self.assertEqual(receipt["status"], "FAILED")
        self.assertEqual(receipt["error_type"], "SOURCE_PDF_DECODE_WARNING")
        self.assertEqual(receipt["failed_page"], 4)
        self.assertNotIn("/synthetic/document.pdf", json.dumps(receipt))


if __name__ == "__main__":
    unittest.main()

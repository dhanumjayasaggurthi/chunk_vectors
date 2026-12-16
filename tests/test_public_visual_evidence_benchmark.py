"""Public visual fixture replay input validation; no network or cloud calls."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()

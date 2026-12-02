import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "hardware_acceptance", ROOT / "tools" / "hardware_acceptance.py"
)
ha = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ha)


class HardwareAcceptance(unittest.TestCase):
    def test_matrix_contains_five_required_sizes(self):
        self.assertEqual(
            ha.CASES,
            (
                ("64kb", 65536),
                ("96kb", 98304),
                ("256kb", 262144),
                ("512kb", 524288),
                ("1mb", 1048576),
            ),
        )

    def test_payload_is_deterministic_and_hashes_match(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "first.bin"
            second = Path(folder) / "second.bin"
            sha1, fnv1 = ha.write_payload(first, 98304)
            sha2, fnv2 = ha.write_payload(second, 98304)
            data = first.read_bytes()
            self.assertEqual(data, second.read_bytes())
            self.assertEqual(len(data), 98304)
            self.assertEqual(sha1, sha2)
            self.assertEqual(sha1, hashlib.sha256(data).hexdigest())
            self.assertEqual(fnv1, fnv2)

    def test_generated_app_requests_aot(self):
        manifest = ha.app_toml("aster.ha.64kb")
        self.assertIn("aot = true", manifest)
        self.assertNotIn("aot = false", manifest)

    def test_report_does_not_claim_unrun_hardware_as_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            metadata = {
                "suite": "Aster ASTR Hardware Acceptance",
                "created_utc": "2026-12-02T00:00:00+00:00",
                "hardware": ha.HARDWARE,
                "target": ha.TARGET,
                "definition": {
                    "resource_path": "/assets/payload.bin",
                    "read_chunk_bytes": 1024,
                    "checksum": "FNV-1a",
                },
                "cases": [{
                    "label": "64kb",
                    "payload_bytes": 65536,
                    "astr_bytes": 65600,
                    "build_status": "PASS",
                    "install_status": "NOT_RUN",
                    "start_status": "NOT_RUN",
                    "resource_readback_status": "NOT_RUN",
                }],
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("NOT YET ACCEPTED", report)
            self.assertIn("NOT_RUN", report)
            self.assertNotIn("Overall status:** PASS", report)


if __name__ == "__main__":
    unittest.main()

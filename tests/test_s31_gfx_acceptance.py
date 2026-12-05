import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "s31_gfx_acceptance", ROOT / "tools" / "s31_gfx_acceptance.py"
)
ha = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ha)


class S31GfxAcceptance(unittest.TestCase):
    def success_log(self):
        return "\n".join([
            "installed OK",
            "started aster.s31.gfx.acceptance",
            "I S31_GFX_ACCEPTANCE_BEGIN board=fakepod-s31 soc=esp32s31 width=460 height=460 flags=0 ptr_nonnull=1 pitch=920 format=2 cycles=1000",
            "I S31_GFX_ACCEPTANCE_PROGRESS cycles=100 commits=50 cancels=50",
            "I S31_GFX_ACCEPTANCE_DONE cycles=1000 commits=500 cancels=500 errors=0 elapsed_ms=22000",
        ])

    def test_device_log_requires_install_start_surface_and_all_frame_cycles(self):
        result = ha.parse_device_output(self.success_log())
        self.assertEqual(result["install_status"], "PASS")
        self.assertEqual(result["start_status"], "PASS")
        self.assertEqual(result["surface_status"], "PASS")
        self.assertEqual(result["frame_status"], "PASS")

    def test_device_log_rejects_wrong_surface_flags_and_pointer(self):
        output = self.success_log().replace("flags=0 ptr_nonnull=1", "flags=1 ptr_nonnull=0")
        result = ha.parse_device_output(output)
        self.assertEqual(result["surface_status"], "FAIL")

    def test_device_log_does_not_pass_incomplete_frame_run(self):
        output = self.success_log().replace("cycles=1000 commits=500 cancels=500 errors=0", "cycles=900 commits=450 cancels=450 errors=0")
        result = ha.parse_device_output(output)
        self.assertEqual(result["frame_status"], "FAIL")

    def test_report_never_marks_unrun_memory_or_visual_checks_as_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            metadata = {
                "created_utc": "2026-12-05T00:00:00+00:00",
                "build_status": "PASS",
                "package_sha256": "test",
                "device": {
                    "install_status": "PASS",
                    "start_status": "PASS",
                    "surface_status": "PASS",
                    "frame_status": "PASS",
                    "begin": {},
                    "done": {},
                },
                "memory": {"review": "PENDING"},
                "visual_result": "PENDING",
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("NOT YET ACCEPTED", report)
            self.assertIn("PENDING/FAIL", report)

    def test_report_requires_all_heap_snapshots_even_if_operator_selects_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            metadata = {
                "created_utc": "2026-12-05T00:00:00+00:00",
                "build_status": "PASS",
                "package_sha256": "test",
                "device": {
                    "deploy_status": "PASS",
                    "install_status": "PASS",
                    "start_status": "PASS",
                    "surface_status": "PASS",
                    "frame_status": "PASS",
                    "begin": {},
                    "done": {},
                },
                "memory": {
                    "psram_free_before": 12000000,
                    "psram_free_after": 11900000,
                    "review": "PASS",
                },
                "visual_result": "PASS",
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("NOT YET ACCEPTED", report)
            self.assertIn("| memory | PENDING/FAIL |", report)

    def test_report_includes_recorded_memory_deltas_but_requires_operator_verdict(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            metadata = {
                "created_utc": "2026-12-05T00:00:00+00:00",
                "build_status": "PASS",
                "package_sha256": "test",
                "device": {
                    "install_status": "PASS",
                    "start_status": "PASS",
                    "surface_status": "PASS",
                    "frame_status": "PASS",
                    "begin": {},
                    "done": {},
                },
                "memory": {
                    "psram_free_before": 12000000,
                    "psram_free_after": 11900000,
                    "psram_largest_before": 9000000,
                    "psram_largest_after": 8900000,
                    "review": "PENDING",
                },
                "visual_result": "PENDING",
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("-100000", report)
            self.assertIn("NOT YET ACCEPTED", report)


if __name__ == "__main__":
    unittest.main()

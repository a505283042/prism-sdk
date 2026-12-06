import importlib.util
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import deploy as deploy_tool
SPEC = importlib.util.spec_from_file_location(
    "s31_surface_acceptance", ROOT / "tools" / "s31_surface_acceptance.py"
)
ha = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ha)


class S31SurfaceAcceptance(unittest.TestCase):
    def success_log(self):
        return "\n".join([
            "installed OK",
            "started aster.s31.surface.acceptance",
            "I (10) aster_app: S31_SURFACE_ACCEPTANCE_BEGIN board=fakepod-s31 soc=esp32s31 width=460 height=460 cycles=40",
            "I (11) aster_app: S31_SURFACE_ACCEPTANCE_PROGRESS cycles=40 checks=700 failures=0",
            "I (12) aster_app: S31_SURFACE_ACCEPTANCE_DONE cycles=40 simple=10 cancelled=10 active_destroy=10 scale_fit=10 stale_checks=395 live_stale_calls=39 busy_checks=40 checks=700 passes=700 failures=0 elapsed_ms=1800",
            "I (13) aster_app: S31_SURFACE_ACCEPTANCE_STOP active_surface=0 cleanup_rc=0",
        ])

    def test_prepare_imports_prebuilt_aot_package_without_local_wamrc(self):
        import argparse
        import hashlib
        import json
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / ha.PACKAGE_NAME
            source.write_bytes(b"verified-ci-aot-package")
            run_dir = root / "run"
            args = argparse.Namespace(out=run_dir, package=source)
            self.assertEqual(ha.prepare(args), 0)
            copied = run_dir / "packages" / ha.PACKAGE_NAME
            self.assertEqual(copied.read_bytes(), source.read_bytes())
            metadata = json.loads((run_dir / "acceptance.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["package_source"], "prebuilt-aot-package")
            self.assertEqual(metadata["package_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())

    def test_prepare_rejects_wrong_prebuilt_package_name(self):
        import argparse
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "wrong.ast"
            source.write_bytes(b"not-the-s31-package")
            args = argparse.Namespace(out=root / "run", package=source)
            with self.assertRaises(RuntimeError):
                ha.prepare(args)

    def test_device_log_requires_all_lifecycle_cases_and_cleanup(self):
        result = ha.parse_device_output(self.success_log())
        self.assertEqual(result["install_status"], "PASS")
        self.assertEqual(result["start_status"], "PASS")
        self.assertEqual(result["surface_status"], "PASS")
        self.assertEqual(result["lifecycle_status"], "PASS")
        self.assertEqual(result["cleanup_status"], "PASS")

    def test_device_log_parses_concatenated_markers_and_numeric_log_suffix(self):
        output = (
            "installed OK\nstarted aster.s31.surface.acceptance\n"
            "I (10) aster_app: S31_SURFACE_ACCEPTANCE_BEGIN "
            "board=fakepod-s31 soc=esp32s31 width=460 height=460 cycles=40"
            "I (11) aster_app: S31_SURFACE_ACCEPTANCE_PROGRESS cycles=40 checks=700 failures=0"
            "I (12) aster_app: S31_SURFACE_ACCEPTANCE_DONE cycles=40 simple=10 "
            "cancelled=10 active_destroy=10 scale_fit=10 stale_checks=395 "
            "live_stale_calls=39 busy_checks=40 checks=700 passes=700 failures=0"
            "I (13) aster_app: S31_SURFACE_ACCEPTANCE_STOP active_surface=0 cleanup_rc=0"
        )
        result = ha.parse_device_output(output)
        self.assertEqual(result["begin"]["cycles"], "40")
        self.assertEqual(result["done"]["cycles"], "40")
        self.assertEqual(result["lifecycle_status"], "PASS")
        self.assertEqual(result["cleanup_status"], "PASS")

    def test_shell_command_waits_for_async_app_stop_marker(self):
        class FakeSerial:
            def __init__(self):
                self.chunks = [
                    b"aster app start aster.s31.surface.acceptance\r\n"
                    b"started aster.s31.surface.acceptance\r\naster:~$ ",
                    b"I (20) aster_app: S31_SURFACE_ACCEPTANCE_DONE cycles=40 "
                    b"failures=0I (21) aster_app: S31_SURFACE_ACCEPTANCE_STOP "
                    b"active_surface=0 cleanup_rc=0",
                ]
            def write(self, _data):
                pass
            def flush(self):
                pass
            def reset_input_buffer(self):
                pass
            def read(self, _size):
                return self.chunks.pop(0) if self.chunks else b""

        output = deploy_tool.shell_command(
            "COM3", "aster app start aster.s31.surface.acceptance",
            connection=FakeSerial(),
            wait_for=["S31_SURFACE_ACCEPTANCE_STOP"],
            wait_timeout=1,
        )
        self.assertIn("S31_SURFACE_ACCEPTANCE_DONE", output)
        self.assertIn("S31_SURFACE_ACCEPTANCE_STOP", output)

    def test_device_log_rejects_incomplete_cycle_count(self):
        output = self.success_log().replace("cycles=40 simple=10", "cycles=39 simple=10")
        result = ha.parse_device_output(output)
        self.assertEqual(result["lifecycle_status"], "FAIL")

    def test_device_log_rejects_missing_active_destroy_case(self):
        output = self.success_log().replace("active_destroy=10", "active_destroy=9")
        result = ha.parse_device_output(output)
        self.assertEqual(result["lifecycle_status"], "FAIL")

    def test_device_log_rejects_stale_handle_regression(self):
        output = self.success_log().replace("stale_checks=395", "stale_checks=390")
        result = ha.parse_device_output(output)
        self.assertEqual(result["lifecycle_status"], "FAIL")

    def test_device_log_rejects_cleanup_leak(self):
        output = self.success_log().replace("active_surface=0 cleanup_rc=0", "active_surface=1 cleanup_rc=-5")
        result = ha.parse_device_output(output)
        self.assertEqual(result["cleanup_status"], "FAIL")

    def test_memory_snapshot_parser_accepts_firmware_split_heap_lines(self):
        output = (
            "THEME HEAP internal_free=124103 internal_min=81352 "
            "internal_largest=39936 internal_alloc_blocks=348\n"
            "THEME HEAP psram_free=14662620 psram_min=12603160 "
            "psram_largest=14417920 psram_alloc_blocks=131\n"
        )
        snapshot = ha.parse_heap_snapshot(output)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["internal_free"], 124103)
        self.assertEqual(snapshot["internal_alloc_blocks"], 348)
        self.assertEqual(snapshot["psram_free"], 14662620)
        self.assertEqual(snapshot["psram_alloc_blocks"], 131)

    def test_device_log_accepts_compact_done_marker(self):
        output = self.success_log().replace(
            "checks=700 passes=700 failures=0 elapsed_ms=1800",
            "failures=0",
        )
        result = ha.parse_device_output(output)
        self.assertEqual(result["lifecycle_status"], "PASS")

    def test_memory_snapshot_parser(self):
        output = (
            "THEME HEAP internal_free=124103 internal_min=81352 internal_largest=39936 "
            "internal_alloc_blocks=348 psram_free=14662620 psram_min=12603160 "
            "psram_largest=14417920 psram_alloc_blocks=131"
        )
        heap = ha.parse_heap_snapshot(output)
        self.assertEqual(heap["internal_free"], 124103)
        self.assertEqual(heap["psram_free"], 14662620)
        self.assertEqual(heap["internal_alloc_blocks"], 348)
        self.assertEqual(heap["psram_alloc_blocks"], 131)

    def test_report_keeps_missing_memory_as_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            metadata = {
                "created_utc": "2026-12-06T00:00:00+00:00",
                "build_status": "PASS",
                "package_sha256": "test",
                "device": {
                    "deploy_status": "PASS",
                    "install_status": "PASS",
                    "start_status": "PASS",
                    "surface_status": "PASS",
                    "lifecycle_status": "PASS",
                    "cleanup_status": "PASS",
                },
                "memory": {"before": {}, "after": {}, "review": "PENDING"},
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("NOT YET ACCEPTED", report)
            self.assertIn("| memory_recovery | PENDING/FAIL |", report)

    def test_report_requires_all_heap_metrics_even_when_marked_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshot = {key: 100 for key in ha.MEMORY_FIELDS}
            metadata = {
                "created_utc": "2026-12-06T00:00:00+00:00",
                "build_status": "PASS",
                "package_sha256": "test",
                "device": {
                    "deploy_status": "PASS",
                    "install_status": "PASS",
                    "start_status": "PASS",
                    "surface_status": "PASS",
                    "lifecycle_status": "PASS",
                    "cleanup_status": "PASS",
                },
                "memory": {
                    "before": snapshot,
                    "after": {key: value - 1 for key, value in snapshot.items()},
                    "review": "PASS",
                },
            }
            ha.write_report(root, metadata)
            report = (root / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8")
            self.assertIn("-1", report)
            self.assertIn("Overall:** PASS", report)


if __name__ == "__main__":
    unittest.main()

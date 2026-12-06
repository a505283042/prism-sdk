#!/usr/bin/env python3
"""Prepare, deploy and report the FakePod S31 Surface lifecycle acceptance APP.

Examples:
  py -3.13 tools/s31_surface_acceptance.py prepare --out artifacts/s31-surface-acceptance/run-01
  py -3.13 tools/s31_surface_acceptance.py prepare --out artifacts/s31-surface-acceptance/run-01 --package path/to/aster.s31.surface.acceptance.ast
  py -3.13 tools/s31_surface_acceptance.py deploy --run-dir artifacts/s31-surface-acceptance/run-01 --port COM3 --console COM3
  py -3.13 tools/s31_surface_acceptance.py report --run-dir artifacts/s31-surface-acceptance/run-01 --memory-result PASS

The deploy step attempts to capture aster ui mem before and after the APP. A
missing asynchronous memory snapshot does not invalidate the functional run;
it remains visibly pending in the report and can be entered manually.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "aster.s31.surface.acceptance"
APP_DIR = ROOT / "apps" / "s31-surface-acceptance"
HARDWARE = "fakepod-s31"
TARGET = "riscv"
PACKAGE_NAME = APP_ID + ".ast"
EXPECTED = {
    "board": HARDWARE,
    "width": 460,
    "height": 460,
    "cycles": 40,
    "simple": 10,
    "cancelled": 10,
    "active_destroy": 10,
    "scale_fit": 10,
    "stale_checks": 395,
    "live_stale_calls": 39,
    "busy_checks": 40,
    "failures": 0,
}
MEMORY_FIELDS = (
    "internal_free",
    "internal_largest",
    "internal_alloc_blocks",
    "psram_free",
    "psram_largest",
    "psram_alloc_blocks",
)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def parse_kv(line: str) -> dict[str, str]:
    # Numeric values are matched before generic tokens. Some ESP-IDF log
    # backends concatenate adjacent log records without a newline, e.g.
    # "cycles=40I (123) ..."; capturing the numeric prefix avoids "40I".
    return dict(re.findall(
        r"([A-Za-z_][A-Za-z0-9_]*)=(-?\d+|[A-Za-z0-9_.-]+)", line
    ))


def parse_marker(output: str, marker: str) -> dict[str, str]:
    """Extract one marker payload even when serial log records are concatenated."""
    marker_names = "BEGIN|PROGRESS|DONE|STOP|FAIL|ASSERT_FAIL"
    pattern = re.compile(
        re.escape(marker) + r"\s*(.*?)(?=S31_SURFACE_ACCEPTANCE_(?:" +
        marker_names + r")\b|$)",
        re.S,
    )
    match = pattern.search(output)
    return parse_kv(match.group(1)) if match else {}


def parse_heap_snapshot(output: str) -> dict | None:
    # The firmware emits Internal RAM and PSRAM as two separate THEME HEAP
    # records. Accept that native format, as well as older combined records.
    internal_pattern = re.compile(
        r"THEME HEAP\s+internal_free=(\d+)\s+internal_min=(\d+)\s+"
        r"internal_largest=(\d+)\s+internal_alloc_blocks=(\d+)"
    )
    psram_pattern = re.compile(
        r"THEME HEAP\s+psram_free=(\d+)\s+psram_min=(\d+)\s+"
        r"psram_largest=(\d+)\s+psram_alloc_blocks=(\d+)"
    )
    internal = list(internal_pattern.finditer(output))
    psram = list(psram_pattern.finditer(output))
    keys = (
        "internal_free", "internal_min", "internal_largest",
        "internal_alloc_blocks", "psram_free", "psram_min",
        "psram_largest", "psram_alloc_blocks",
    )
    if internal and psram:
        values = (*internal[-1].groups(), *psram[-1].groups())
        return {key: int(value) for key, value in zip(keys, values)}

    # Backward compatibility: accept a legacy single-line record containing
    # both heap regions after one THEME HEAP prefix.
    combined_pattern = re.compile(
        r"THEME HEAP\s+"
        r"internal_free=(\d+)\s+internal_min=(\d+)\s+"
        r"internal_largest=(\d+)\s+internal_alloc_blocks=(\d+)\s+"
        r"psram_free=(\d+)\s+psram_min=(\d+)\s+"
        r"psram_largest=(\d+)\s+psram_alloc_blocks=(\d+)"
    )
    combined = list(combined_pattern.finditer(output))
    if not combined:
        return None
    return {
        key: int(value)
        for key, value in zip(keys, combined[-1].groups())
    }


def capture_memory(port: str) -> dict:
    """Capture the asynchronous UI-owner heap snapshot without resetting the board."""
    from aster_send import open_serial

    command = "aster ui mem"
    with open_serial(port, timeout=0.2, write_timeout=5) as connection:
        for attempt in range(3):
            connection.write(b"\x03\n")
            time.sleep(0.2)
            connection.reset_input_buffer()
            connection.write((command + "\n").encode())
            connection.flush()
            output = bytearray()
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                output.extend(connection.read(4096))
                reply = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", output.decode(errors="replace"))
                echo = reply.find(command)
                if echo >= 0 and "aster:~$" in reply[echo + len(command):]:
                    # The UI-owner snapshot is queued asynchronously and can
                    # arrive well after the shell prompt. Wait for the actual
                    # THEME HEAP record, not merely a quiet serial interval.
                    heap_deadline = time.monotonic() + 10.0
                    while time.monotonic() < heap_deadline:
                        text = output.decode(errors="replace")
                        if parse_heap_snapshot(text) is not None:
                            break
                        output.extend(connection.read(4096))
                    text = output.decode(errors="replace")
                    return {
                        "captured_utc": utc_now(),
                        "heap": parse_heap_snapshot(text),
                        "raw": text,
                    }
            time.sleep(0.5)
    raise RuntimeError("timed out waiting for aster ui mem shell response")


def parse_device_output(output: str) -> dict:
    # aster_logf records can be adjacent on the shared serial console. Parse
    # between marker tokens rather than assuming one marker per text line.
    begin = parse_marker(output, "S31_SURFACE_ACCEPTANCE_BEGIN")
    done = parse_marker(output, "S31_SURFACE_ACCEPTANCE_DONE")
    stop = parse_marker(output, "S31_SURFACE_ACCEPTANCE_STOP")
    install = bool(re.search(r"(?m)^\s*installed OK\s*$", output))
    start = bool(re.search(r"(?m)^\s*started\s+" + re.escape(APP_ID) + r"\s*$", output))
    failed = bool(re.search(
        r"S31_SURFACE_ACCEPTANCE_(?:FAIL|ASSERT_FAIL)\b", output
    ))

    begin_ok = all(str(begin.get(key, "")) == str(value) for key, value in {
        "board": EXPECTED["board"],
        "width": EXPECTED["width"],
        "height": EXPECTED["height"],
    }.items())
    done_ok = all(str(done.get(key, "")) == str(value) for key, value in {
        key: EXPECTED[key] for key in (
            "cycles", "simple", "cancelled", "active_destroy", "scale_fit",
            "stale_checks", "live_stale_calls", "busy_checks", "failures",
        )
    }.items())
    stop_ok = stop.get("active_surface") == "0" and stop.get("cleanup_rc") == "0"
    return {
        "install_status": "PASS" if install else "FAIL",
        "start_status": "PASS" if start else "FAIL",
        "surface_status": "PASS" if begin_ok and not failed else "FAIL",
        "lifecycle_status": "PASS" if done_ok and not failed else "FAIL",
        "cleanup_status": "PASS" if stop_ok and not failed else "FAIL",
        "begin": begin,
        "done": done,
        "stop": stop,
        "failure_marker_seen": failed,
    }


def write_report(run_dir: Path, metadata: dict) -> None:
    device = metadata.get("device", {})
    memory = metadata.get("memory", {})
    before = memory.get("before", {})
    after = memory.get("after", {})
    memory_complete = all(
        isinstance(before.get(key), int) and isinstance(after.get(key), int)
        for key in MEMORY_FIELDS
    )
    checks = {
        "AOT_package": metadata.get("build_status") == "PASS",
        "deploy": device.get("deploy_status") == "PASS",
        "install": device.get("install_status") == "PASS",
        "start": device.get("start_status") == "PASS",
        "surface_contract": device.get("surface_status") == "PASS",
        "40_lifecycle_cycles": device.get("lifecycle_status") == "PASS",
        "destroy_cleanup": device.get("cleanup_status") == "PASS",
        "memory_recovery": memory_complete and memory.get("review") == "PASS",
    }
    overall = "PASS" if all(checks.values()) else "NOT YET ACCEPTED"
    rows = "\n".join(
        f"| {name} | {'PASS' if passed else 'PENDING/FAIL'} |"
        for name, passed in checks.items()
    )
    memory_rows = []
    labels = {
        "internal_free": "Internal Free",
        "internal_largest": "Internal Largest",
        "internal_alloc_blocks": "Internal Blocks",
        "psram_free": "PSRAM Free",
        "psram_largest": "PSRAM Largest",
        "psram_alloc_blocks": "PSRAM Blocks",
    }
    for key in MEMORY_FIELDS:
        b = before.get(key)
        a = after.get(key)
        delta = a - b if isinstance(a, int) and isinstance(b, int) else None
        memory_rows.append(
            f"| {labels[key]} | {b if b is not None else 'NOT_CAPTURED'} | "
            f"{a if a is not None else 'NOT_CAPTURED'} | "
            f"{delta if delta is not None else '—'} |"
        )
    report = f"""# FakePod S31 Surface Lifecycle Acceptance Report

- **Overall:** {overall}
- **Created (UTC):** {metadata.get('created_utc', '—')}
- **Tested (UTC):** {metadata.get('tested_utc', 'NOT_RUN')}
- **Hardware:** {HARDWARE}
- **Target:** {TARGET}
- **APP:** {APP_ID}
- **Package SHA-256:** {metadata.get('package_sha256', '—')}
- **Package source:** {metadata.get('package_source', '—')}

## Acceptance checks

| Check | Result |
|---|---|
{rows}

## Device results

- Install: {device.get('install_status', 'NOT_RUN')}
- Start: {device.get('start_status', 'NOT_RUN')}
- Surface contract: {device.get('surface_status', 'NOT_RUN')}
- Lifecycle matrix: {device.get('lifecycle_status', 'NOT_RUN')}
- Cleanup: {device.get('cleanup_status', 'NOT_RUN')}
- BEGIN: {json.dumps(device.get('begin', {}), ensure_ascii=False)}
- DONE: {json.dumps(device.get('done', {}), ensure_ascii=False)}
- STOP: {json.dumps(device.get('stop', {}), ensure_ascii=False)}
- Failure marker: {device.get('failure_marker_seen', 'NOT_RUN')}

## Memory snapshots (bytes / allocation blocks)

| Metric | Before | After | Delta |
|---|---:|---:|---:|
{chr(10).join(memory_rows)}

- Memory review: {memory.get('review', 'PENDING')}
- Before snapshot note: {memory.get('before_error', '—')}
- After snapshot note: {memory.get('after_error', '—')}
- Snapshot source: aster ui mem (UI-owner snapshot)
- Missing snapshots remain NOT_CAPTURED; do not infer a pass from APP completion.

## Evidence files

- build.log: SDK build and AOT/package output.
- device.log: serial install/start and APP output.
- memory-before.log / memory-after.log: raw aster ui mem responses.
- acceptance.json: machine-readable package hash, device checks and heap snapshots.

## Interpretation

The APP verifies 40 sequential Surface create/destroy cycles, including normal
surfaces, cancelled transactions, destroy during an active transaction, and
SCALE_FIT buffer/flush/present paths. It checks five stale-handle operations
after every destroy and again against each replacement Surface. A passing
functional run does not replace the before/after heap review.
"""
    (run_dir / "ACCEPTANCE-REPORT.md").write_text(report, encoding="utf-8")


def prepare(args) -> int:
    run_dir = args.out.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    packages = run_dir / "packages"
    packages.mkdir(exist_ok=True)
    copied = packages / PACKAGE_NAME
    if args.package is not None:
        package = args.package.resolve()
        if not package.is_file():
            raise RuntimeError("Prebuilt AOT package missing: " + str(package))
        if package.name.lower() != PACKAGE_NAME.lower():
            raise RuntimeError(
                "Expected " + PACKAGE_NAME + ", received " + package.name
            )
        if package.stat().st_size == 0:
            raise RuntimeError("Prebuilt AOT package is empty")
        copied.write_bytes(package.read_bytes())
        build_output = (
            "Imported prebuilt RISC-V AOT package from " + str(package) + "\n"
            "Package bytes: " + str(copied.stat().st_size) + "\n"
            "Local wamrc build intentionally skipped.\n"
        )
        build_method = "prebuilt-aot-package"
    else:
        workspace = run_dir / "workspace"
        env = dict(os.environ)
        env["ASTER_WORKSPACE"] = str(workspace)
        command = [
            sys.executable, str(ROOT / "tools" / "build.py"),
            "--target", TARGET, "--hardware", HARDWARE, "--aot", str(APP_DIR),
        ]
        result = subprocess.run(
            command, cwd=ROOT, env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        build_output = result.stdout
        if result.returncode:
            (run_dir / "build.log").write_text(build_output, encoding="utf-8")
            raise RuntimeError("S31 Surface APP build failed; see build.log\n" + build_output[-4000:])
        if not re.search(r"(?m)^\s*aot:\s+[1-9][0-9]*\s+bytes\s*$", build_output):
            (run_dir / "build.log").write_text(build_output, encoding="utf-8")
            raise RuntimeError("Build did not produce a non-empty AOT image; see build.log")
        package = workspace / "dist" / TARGET / HARDWARE / PACKAGE_NAME
        if not package.is_file():
            (run_dir / "build.log").write_text(build_output, encoding="utf-8")
            raise RuntimeError("Expected package missing: " + str(package))
        copied.write_bytes(package.read_bytes())
        build_method = "local-wamrc-build"
    (run_dir / "build.log").write_text(build_output, encoding="utf-8")
    metadata = {
        "schema": 1,
        "suite": "FakePod S31 Surface Lifecycle Acceptance",
        "created_utc": utc_now(),
        "hardware": HARDWARE,
        "target": TARGET,
        "app_id": APP_ID,
        "package": str(Path("packages") / PACKAGE_NAME),
        "package_bytes": copied.stat().st_size,
        "package_sha256": hashlib.sha256(copied.read_bytes()).hexdigest(),
        "build_status": "PASS",
        "package_source": build_method,
        "device": {
            "deploy_status": "NOT_RUN",
            "install_status": "NOT_RUN",
            "start_status": "NOT_RUN",
            "surface_status": "NOT_RUN",
            "lifecycle_status": "NOT_RUN",
            "cleanup_status": "NOT_RUN",
        },
        "memory": {"before": {}, "after": {}, "review": "PENDING"},
    }
    save_json(run_dir / "acceptance.json", metadata)
    write_report(run_dir, metadata)
    print("Prepared and hashed " + str(copied))
    print("No physical installation or device test has been performed.")
    return 0


def deploy(args) -> int:
    run_dir = args.run_dir.resolve()
    metadata_path = run_dir / "acceptance.json"
    if not metadata_path.is_file():
        raise ValueError("Missing acceptance.json; run prepare first")
    metadata = load_json(metadata_path)
    package = run_dir / metadata["package"]
    if hashlib.sha256(package.read_bytes()).hexdigest() != metadata["package_sha256"]:
        raise ValueError("Package SHA-256 mismatch")

    memory = metadata.setdefault("memory", {"before": {}, "after": {}, "review": "PENDING"})
    for phase in ("before", "after"):
        try:
            snapshot = capture_memory(args.console)
            (run_dir / f"memory-{phase}.log").write_text(snapshot["raw"], encoding="utf-8")
            if snapshot.get("heap"):
                memory[phase] = snapshot["heap"]
                memory[phase + "_captured_utc"] = snapshot["captured_utc"]
            else:
                memory[phase + "_error"] = "THEME HEAP line not found in serial response"
        except Exception as error:
            memory[phase + "_error"] = str(error)
        if phase == "before":
            command = [
                sys.executable, str(ROOT / "tools" / "deploy.py"),
                str(package), "--target", TARGET,
                "--port", args.port, "--console", args.console, "--run",
                "--wait-for-marker", "S31_SURFACE_ACCEPTANCE_STOP",
                "--wait-timeout", "45",
            ]
            if args.pubkey:
                command += ["--pubkey", str(args.pubkey.resolve())]
            result = subprocess.run(
                command, cwd=ROOT, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            output = result.stdout
            (run_dir / "device.log").write_text(output, encoding="utf-8")
            metadata["tested_utc"] = utc_now()
            metadata["port"] = args.port
            metadata["console"] = args.console
            metadata["deploy_exit_code"] = result.returncode
            metadata["device"] = parse_device_output(output)
            metadata["device"]["deploy_status"] = "PASS" if result.returncode == 0 else "FAIL"
        else:
            break

    save_json(metadata_path, metadata)
    write_report(run_dir, metadata)
    print((run_dir / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8"))
    device = metadata.get("device", {})
    return 0 if all(device.get(key) == "PASS" for key in (
        "deploy_status", "install_status", "start_status",
        "surface_status", "lifecycle_status", "cleanup_status",
    )) else 2


def report(args) -> int:
    run_dir = args.run_dir.resolve()
    metadata_path = run_dir / "acceptance.json"
    if not metadata_path.is_file():
        raise ValueError("Missing acceptance.json")
    metadata = load_json(metadata_path)
    memory = metadata.setdefault("memory", {"before": {}, "after": {}, "review": "PENDING"})
    for phase in ("before", "after"):
        target = memory.setdefault(phase, {})
        for key in MEMORY_FIELDS:
            value = getattr(args, phase + "_" + key)
            if value is not None:
                target[key] = value
    if args.memory_result:
        memory["review"] = args.memory_result
    save_json(metadata_path, metadata)
    write_report(run_dir, metadata)
    print((run_dir / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8"))
    return 0


def add_memory_arguments(parser) -> None:
    for phase in ("before", "after"):
        for key in MEMORY_FIELDS:
            parser.add_argument("--" + phase.replace("_", "-") + "-" + key.replace("_", "-"),
                                dest=phase + "_" + key, type=int)
    parser.add_argument("--memory-result", choices=("PASS", "FAIL", "PENDING"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("prepare", help="build and hash the S31 RISC-V AOT APP")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--package", type=Path, help="import a prebuilt CI RISC-V AOT package and skip local wamrc")
    p.set_defaults(func=prepare)

    d = commands.add_parser("deploy", help="capture heap snapshots, install and run on a physical S31")
    d.add_argument("--run-dir", type=Path, required=True)
    d.add_argument("--port", required=True)
    d.add_argument("--console", required=True)
    d.add_argument("--pubkey", type=Path)
    d.set_defaults(func=deploy)

    r = commands.add_parser("report", help="record memory review or manually supplied heap snapshots")
    r.add_argument("--run-dir", type=Path, required=True)
    add_memory_arguments(r)
    r.set_defaults(func=report)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))

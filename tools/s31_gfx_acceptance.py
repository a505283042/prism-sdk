#!/usr/bin/env python3
"""Prepare, deploy and report the FakePod S31 GFX acceptance APP.

Examples:
  python tools/s31_gfx_acceptance.py prepare --out artifacts/s31-gfx-acceptance/run-01
  python tools/s31_gfx_acceptance.py deploy --run-dir artifacts/s31-gfx-acceptance/run-01 --port COM8 --console COM8
  python tools/s31_gfx_acceptance.py report --run-dir artifacts/s31-gfx-acceptance/run-01 \
      --psram-free-before 12000000 --psram-free-after 11900000 \
      --psram-largest-before 9000000 --psram-largest-after 8900000 \
      --internal-free-before 180000 --internal-free-after 178000 \
      --internal-largest-before 100000 --internal-largest-after 98000 \
      --memory-result PASS --visual-result PASS

prepare proves only host-side build/package creation. deploy captures actual serial
installation and APP output. Memory and visual results require operator evidence.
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

ROOT = Path(__file__).resolve().parents[1]
APP_ID = "aster.s31.gfx.acceptance"
APP_DIR = ROOT / "apps" / "s31-gfx-acceptance"
HARDWARE = "fakepod-s31"
TARGET = "riscv"
PACKAGE_NAME = APP_ID + ".ast"
EXPECTED = {
    "board": HARDWARE,
    "width": 460,
    "height": 460,
    "flags": 0,
    "ptr_nonnull": 1,
    "cycles": 1000,
    "commits": 500,
    "cancels": 500,
    "cancel_verified": 500,
    "errors": 0,
    "max_batch_commands": 256,
    "max_batch_arena": 131072,
    "firmware_copy_peak": 137216,
    "pixels": 211600,
    "guest_surface": 423200,
    "frame_staging": 423200,
    "app_ring": 6144,
    "app_arena": 131072,
    "firmware_command_copy": 6144,
    "firmware_arena_copy": 131072,
    "logical_payload_peak": 1120832,
}


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def parse_kv(line: str) -> dict[str, str]:
    # Serial/log-ring records may be concatenated without a newline. Numeric
    # values stop before a trailing log-level byte; text values stop before
    # the next acceptance marker or a trailing log-level byte.
    pattern = (
        r"([A-Za-z_][A-Za-z0-9_]*)="
        r"(-?\d+|[A-Za-z][A-Za-z0-9_.-]*?)"
        r"(?=\s|S31_GFX_ACCEPTANCE_[A-Z_]+|[DIWEF](?=\s)|$)"
    )
    return dict(re.findall(pattern, line))


def marker_fields(output: str, marker: str, required: tuple[str, ...] = ()) -> dict[str, str]:
    # deploy.py prints a timeout warning containing the names of missing
    # markers. Accept only occurrences followed by this record's own fields.
    for match in re.finditer(re.escape(marker) + r"\s+", output):
        tail = output[match.end():]
        next_marker = re.search(r"S31_GFX_ACCEPTANCE_[A-Z_]+", tail)
        payload = tail[:next_marker.start()] if next_marker else tail
        fields = parse_kv(payload)
        if all(key in fields for key in required):
            return fields
    return {}


def parse_device_output(output: str) -> dict:
    begin = marker_fields(output, "S31_GFX_ACCEPTANCE_BEGIN",
                          ("board", "width", "height", "flags", "ptr_nonnull"))
    done = marker_fields(output, "S31_GFX_ACCEPTANCE_DONE",
                         ("cycles", "commits", "cancels", "cancel_verified", "errors"))
    max_batch = marker_fields(output, "S31_GFX_ACCEPTANCE_MAX_BATCH",
                              ("commands", "arena", "firmware_copy_peak", "result"))
    budget = marker_fields(output, "S31_GFX_ACCEPTANCE_BUDGET",
                           ("pixels", "guest_surface", "frame_staging", "app_ring", "app_arena"))
    copy = marker_fields(output, "S31_GFX_ACCEPTANCE_COPY",
                         ("command_copy", "arena_copy", "copy_peak", "logical_peak", "result"))
    install = bool(re.search(r"(?m)^\s*installed OK\s*$", output))
    start = bool(re.search(r"(?m)^\s*started\s+" + re.escape(APP_ID) + r"\s*$", output))
    failure = marker_fields(output, "S31_GFX_ACCEPTANCE_FAIL", ("stage",))
    failed = bool(failure)
    start_error_match = re.search(r"(?m)^\s*start failed:\s*([^\r\n]+)", output)
    start_error = start_error_match.group(1).strip() if start_error_match else ""

    surface_ok = all(str(begin.get(key, "")) == str(value) for key, value in {
        "board": EXPECTED["board"],
        "width": EXPECTED["width"],
        "height": EXPECTED["height"],
        "flags": EXPECTED["flags"],
        "ptr_nonnull": EXPECTED["ptr_nonnull"],
    }.items())
    frame_ok = all(str(done.get(key, "")) == str(value) for key, value in {
        "cycles": EXPECTED["cycles"],
        "commits": EXPECTED["commits"],
        "cancels": EXPECTED["cancels"],
        "cancel_verified": EXPECTED["cancel_verified"],
        "errors": EXPECTED["errors"],
    }.items())
    max_batch_ok = all(str(max_batch.get(key, "")) == str(value) for key, value in {
        "commands": EXPECTED["max_batch_commands"],
        "arena": EXPECTED["max_batch_arena"],
        "firmware_copy_peak": EXPECTED["firmware_copy_peak"],
        "result": "PASS",
    }.items())
    budget_ok = all(str(budget.get(key, "")) == str(value) for key, value in {
        "pixels": EXPECTED["pixels"],
        "guest_surface": EXPECTED["guest_surface"],
        "frame_staging": EXPECTED["frame_staging"],
        "app_ring": EXPECTED["app_ring"],
        "app_arena": EXPECTED["app_arena"],
    }.items())
    copy_ok = all(str(copy.get(key, "")) == str(value) for key, value in {
        "command_copy": EXPECTED["firmware_command_copy"],
        "arena_copy": EXPECTED["firmware_arena_copy"],
        "copy_peak": EXPECTED["firmware_copy_peak"],
        "logical_peak": EXPECTED["logical_payload_peak"],
        "result": "PASS",
    }.items())
    return {
        "install_status": "PASS" if install else "FAIL",
        "start_status": "PASS" if start else "FAIL",
        "surface_status": "PASS" if surface_ok and not failed else "FAIL",
        "frame_status": "PASS" if frame_ok and not failed else "FAIL",
        "max_batch_status": "PASS" if max_batch_ok and not failed else "FAIL",
        "budget_status": "PASS" if budget_ok and not failed else "FAIL",
        "copy_status": "PASS" if copy_ok and not failed else "FAIL",
        "start_error": start_error,
        "failure": failure,
        "begin": begin,
        "done": done,
        "max_batch": max_batch,
        "budget": budget,
        "copy": copy,
        "failure_marker_seen": failed,
    }


def write_report(run_dir: Path, metadata: dict) -> None:
    device = metadata.get("device", {})
    memory = metadata.get("memory", {})
    memory_fields = [
        "psram_free_before", "psram_free_after",
        "psram_largest_before", "psram_largest_after",
        "internal_free_before", "internal_free_after",
        "internal_largest_before", "internal_largest_after",
    ]
    memory_complete = all(isinstance(memory.get(key), int) for key in memory_fields)
    checks = {
        "build": metadata.get("build_status") == "PASS",
        "deploy": device.get("deploy_status") == "PASS",
        "install": device.get("install_status") == "PASS",
        "start": device.get("start_status") == "PASS",
        "surface": device.get("surface_status") == "PASS",
        "frame": device.get("frame_status") == "PASS",
        "max_batch": device.get("max_batch_status") == "PASS",
        "budget": device.get("budget_status") == "PASS",
        "copy": device.get("copy_status") == "PASS",
        "memory": memory_complete and memory.get("review") == "PASS",
        "visual": metadata.get("visual_result") == "PASS",
    }
    overall = "PASS" if all(checks.values()) else "NOT YET ACCEPTED"
    rows = "\n".join(
        f"| {name} | {'PASS' if passed else 'PENDING/FAIL'} |"
        for name, passed in checks.items()
    )
    memory_rows = []
    for key in ("psram_free", "psram_largest", "internal_free", "internal_largest"):
        before = memory.get(key + "_before")
        after = memory.get(key + "_after")
        delta = after - before if isinstance(before, int) and isinstance(after, int) else None
        memory_rows.append(
            f"| {key} | {before if before is not None else 'NOT_RECORDED'} | "
            f"{after if after is not None else 'NOT_RECORDED'} | "
            f"{delta if delta is not None else '—'} |"
        )
    report = f"""# FakePod S31 GFX Acceptance Report

- **Overall:** {overall}
- **Created (UTC):** {metadata.get('created_utc', '—')}
- **Tested (UTC):** {metadata.get('tested_utc', 'NOT_RUN')}
- **Hardware:** {HARDWARE}
- **Target:** {TARGET}
- **APP:** {APP_ID}
- **Package SHA-256:** {metadata.get('package_sha256', '—')}

## Acceptance checks

| Check | Result |
|---|---|
{rows}

## Device output

- Install: {device.get('install_status', 'NOT_RUN')}
- Start: {device.get('start_status', 'NOT_RUN')}
- Start error: {device.get('start_error') or '—'}
- Surface: {device.get('surface_status', 'NOT_RUN')}
- Frame transactions: {device.get('frame_status', 'NOT_RUN')}
- Maximum GFX batch: {device.get('max_batch_status', 'NOT_RUN')}
- Memory budget contract: {device.get('budget_status', 'NOT_RUN')}
- Firmware copy budget: {device.get('copy_status', 'NOT_RUN')}
- Surface BEGIN fields: {json.dumps(device.get('begin', {}), ensure_ascii=False)}
- Frame DONE fields: {json.dumps(device.get('done', {}), ensure_ascii=False)}
- Maximum batch fields: {json.dumps(device.get('max_batch', {}), ensure_ascii=False)}
- Memory budget fields: {json.dumps(device.get('budget', {}), ensure_ascii=False)}
- Firmware copy fields: {json.dumps(device.get('copy', {}), ensure_ascii=False)}
- Failure marker: {device.get('failure_marker_seen', 'NOT_RUN')}

## Logical GFX payload budget

The budget fields above describe known payload sizes, not measured heap free-space deltas.
`logical_payload_peak` sums the Guest RGB565 surface, private Frame staging, APP command
ring and arena, and the simultaneous firmware command/arena copies. It excludes WAMR
reserved linear-memory capacity, allocator metadata/alignment, runtime stacks, DMA buffers,
the optional LCD capture snapshot, and unrelated UI/audio allocations.

## Memory snapshots (bytes)

| Metric | Before | After | Delta |
|---|---:|---:|---:|
{chr(10).join(memory_rows)}

- Memory review: {memory.get('review', 'PENDING')}
- Visual review: {metadata.get('visual_result', 'PENDING')}

## Evidence

- build.log: SDK build and AOT output.
- device.log: serial installation and APP execution output.
- acceptance.json: machine-readable package hashes, device checks and operator-entered memory/visual verdicts.
- Run aster ui mem before and after the APP. Compare current free bytes and largest blocks; historical *_min values are lifetime low-water marks and are not expected to recover.
- The report remains NOT YET ACCEPTED until the operator records both memory and visual review as PASS.
"""
    (run_dir / "ACCEPTANCE-REPORT.md").write_text(report, encoding="utf-8")


def prepare(args) -> int:
    run_dir = args.out.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    packages = run_dir / "packages"
    packages.mkdir(exist_ok=True)
    workspace = run_dir / "workspace"
    env = dict(os.environ)
    env["ASTER_WORKSPACE"] = str(workspace)
    command = [
        sys.executable, str(ROOT / "tools" / "build.py"),
        "--target", TARGET, "--hardware", HARDWARE, "--aot", str(APP_DIR),
    ]
    result = subprocess.run(command, cwd=ROOT, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (run_dir / "build.log").write_text(result.stdout, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("S31 GFX APP build failed; see build.log\n" + result.stdout[-4000:])
    if not re.search(r"(?m)^\s*aot:\s+[1-9][0-9]*\s+bytes\s*$", result.stdout):
        raise RuntimeError("Build did not produce a non-empty AOT image; see build.log")
    package = workspace / "dist" / TARGET / HARDWARE / PACKAGE_NAME
    if not package.is_file():
        raise RuntimeError("Expected package missing: " + str(package))
    copied = packages / PACKAGE_NAME
    copied.write_bytes(package.read_bytes())
    metadata = {
        "schema": 1,
        "suite": "FakePod S31 GFX Acceptance",
        "created_utc": utc_now(),
        "hardware": HARDWARE,
        "target": TARGET,
        "app_id": APP_ID,
        "package": str(Path("packages") / PACKAGE_NAME),
        "package_bytes": copied.stat().st_size,
        "package_sha256": hashlib.sha256(copied.read_bytes()).hexdigest(),
        "build_status": "PASS",
        "device": {
            "install_status": "NOT_RUN",
            "start_status": "NOT_RUN",
            "surface_status": "NOT_RUN",
            "frame_status": "NOT_RUN",
        },
        "memory": {"review": "PENDING"},
        "visual_result": "PENDING",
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
    command = [
        sys.executable, str(ROOT / "tools" / "deploy.py"),
        str(package), "--target", TARGET,
        "--port", args.port, "--console", args.console, "--run", "--clear-log",
        "--wait-for-marker", "S31_GFX_ACCEPTANCE_BEGIN",
        "--wait-for-marker", "S31_GFX_ACCEPTANCE_BUDGET",
        "--wait-for-marker", "S31_GFX_ACCEPTANCE_COPY",
        "--wait-for-marker", "S31_GFX_ACCEPTANCE_MAX_BATCH",
        "--wait-for-marker", "S31_GFX_ACCEPTANCE_DONE",
        "--wait-timeout", str(args.wait_timeout),
    ]
    if args.pubkey:
        command += ["--pubkey", str(args.pubkey.resolve())]
    result = subprocess.run(command, cwd=ROOT, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = result.stdout
    (run_dir / "device.log").write_text(output, encoding="utf-8")
    metadata["tested_utc"] = utc_now()
    metadata["port"] = args.port
    metadata["console"] = args.console
    metadata["deploy_exit_code"] = result.returncode
    metadata["device"] = parse_device_output(output)
    metadata["device"]["deploy_status"] = "PASS" if result.returncode == 0 else "FAIL"
    save_json(metadata_path, metadata)
    write_report(run_dir, metadata)
    print((run_dir / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8"))
    required_device_checks = (
        "install_status", "start_status", "surface_status",
        "frame_status", "max_batch_status", "budget_status", "copy_status",
    )
    return 0 if result.returncode == 0 and all(
        metadata["device"].get(key) == "PASS" for key in required_device_checks
    ) else 2


def report(args) -> int:
    run_dir = args.run_dir.resolve()
    metadata_path = run_dir / "acceptance.json"
    if not metadata_path.is_file():
        raise ValueError("Missing acceptance.json")
    metadata = load_json(metadata_path)
    memory = metadata.setdefault("memory", {})
    for name in ("psram_free", "psram_largest", "internal_free", "internal_largest"):
        before = getattr(args, name + "_before")
        after = getattr(args, name + "_after")
        if before is not None:
            memory[name + "_before"] = before
        if after is not None:
            memory[name + "_after"] = after
    if args.memory_result:
        memory["review"] = args.memory_result
    if args.visual_result:
        metadata["visual_result"] = args.visual_result
    save_json(metadata_path, metadata)
    write_report(run_dir, metadata)
    print((run_dir / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8"))
    return 0


def add_evidence_arguments(parser) -> None:
    for metric in ("psram-free", "psram-largest", "internal-free", "internal-largest"):
        key = metric.replace("-", "_")
        parser.add_argument("--" + metric + "-before", type=int)
        parser.add_argument("--" + metric + "-after", type=int)
    parser.add_argument("--memory-result", choices=("PASS", "FAIL", "PENDING"))
    parser.add_argument("--visual-result", choices=("PASS", "FAIL", "PENDING"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("prepare", help="build and hash the S31 RISC-V AOT APP")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=prepare)
    d = commands.add_parser("deploy", help="install and run the APP on a physical S31")
    d.add_argument("--run-dir", type=Path, required=True)
    d.add_argument("--port", required=True)
    d.add_argument("--console", required=True)
    d.add_argument("--pubkey", type=Path)
    d.add_argument("--wait-timeout", type=float, default=90.0,
                   help="seconds to wait for the APP's terminal acceptance marker")
    d.set_defaults(func=deploy)
    r = commands.add_parser("report", help="record heap snapshots and visual inspection")
    r.add_argument("--run-dir", type=Path, required=True)
    add_evidence_arguments(r)
    r.set_defaults(func=report)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))

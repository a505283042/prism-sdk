#!/usr/bin/env python3
"""Build, install, exercise and report the ASTR resource-size hardware matrix.

FAKE POD NANO PRO ESP32-S31:
  python tools/hardware_acceptance.py prepare --out artifacts/hardware-acceptance/run-01
  python tools/hardware_acceptance.py deploy --run-dir artifacts/hardware-acceptance/run-01 --port COM8 --console COM8
  python tools/hardware_acceptance.py report --run-dir artifacts/hardware-acceptance/run-01

The app reads /assets/payload.bin in 1 KiB chunks and reports byte count and
FNV-1a checksum. Device installation and app-side readback are recorded
separately; prepare never claims that a physical test has happened.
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
CASES = (
    ("64kb", 64 * 1024),
    ("96kb", 96 * 1024),
    ("256kb", 256 * 1024),
    ("512kb", 512 * 1024),
    ("1mb", 1024 * 1024),
)
HARDWARE = "fakepod-s31"
TARGET = "riscv"
ASSET_REL = "payload.bin"

APP_SOURCE = r'''#include <aster/aster.h>

static void log_text(const char *text)
{
    uint32_t n = 0;
    while (text[n]) ++n;
    aster_log(ASTER_LOG_INFO, text, n);
}

static void hex32(uint32_t value, char out[9])
{
    static const char digits[] = "0123456789abcdef";
    for (int i = 7; i >= 0; --i) {
        out[i] = digits[value & 15u];
        value >>= 4;
    }
    out[8] = 0;
}

static void decimal(uint32_t value, char out[11])
{
    char reverse[10];
    uint32_t n = 0;
    do {
        reverse[n++] = (char)('0' + value % 10u);
        value /= 10u;
    } while (value && n < sizeof(reverse));
    for (uint32_t i = 0; i < n; ++i) out[i] = reverse[n - i - 1];
    out[n] = 0;
}

int aster_app_init(void)
{
    static const char path[] = "/assets/payload.bin";
    aster_handle_t file = 0;
    int32_t rc = aster_fs_open(path, sizeof(path) - 1, ASTER_FS_O_RDONLY, &file);
    if (rc < 0) {
        log_text("HA_FAIL stage=open");
        return rc;
    }

    uint8_t buffer[1024];
    uint32_t total = 0;
    uint32_t hash = 2166136261u;
    for (;;) {
        int32_t got = aster_fs_read(file, buffer, sizeof(buffer));
        if (got < 0) {
            (void)aster_fs_close(file);
            log_text("HA_FAIL stage=read");
            return got;
        }
        if (got == 0) break;
        for (int32_t i = 0; i < got; ++i) {
            hash ^= buffer[i];
            hash *= 16777619u;
        }
        total += (uint32_t)got;
    }
    rc = aster_fs_close(file);
    if (rc < 0) {
        log_text("HA_FAIL stage=close");
        return rc;
    }

    char bytes[11];
    char digest[9];
    decimal(total, bytes);
    hex32(hash, digest);
    char result[64] = "HA_RESULT bytes=";
    uint32_t p = sizeof("HA_RESULT bytes=") - 1;
    for (uint32_t i = 0; bytes[i] && p < sizeof(result) - 1; ++i) result[p++] = bytes[i];
    const char middle[] = " fnv1a=";
    for (uint32_t i = 0; i < sizeof(middle) - 1; ++i) result[p++] = middle[i];
    for (uint32_t i = 0; i < 8; ++i) result[p++] = digest[i];
    result[p] = 0;
    log_text(result);
    log_text("\n");
    return ASTER_OK;
}

void aster_app_event(const aster_event_t *event)
{
    if (event->type == ASTER_EVENT_FRAME) aster_app_exit(0);
}
'''

def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()

def payload_byte(index: int) -> int:
    return (index * 31 + (index >> 8) * 17 + 0x5A) & 0xFF

def write_payload(path: Path, size: int) -> tuple[str, str]:
    digest = hashlib.sha256()
    fnv = 2166136261
    remaining = size
    offset = 0
    with path.open("wb") as stream:
        while remaining:
            count = min(8192, remaining)
            block = bytes(payload_byte(offset + i) for i in range(count))
            stream.write(block)
            digest.update(block)
            for value in block:
                fnv = ((fnv ^ value) * 16777619) & 0xFFFFFFFF
            offset += count
            remaining -= count
    return digest.hexdigest(), f"{fnv:08x}"

def app_toml(app_id: str) -> str:
    return f'''[app]
id = "{app_id}"
name = "ASTR Hardware Acceptance"
version = "1.0.0"
aot = true
optimize = "Os"
stack = 16384
initial_memory = 262144
max_memory = 524288
requires = []
permissions = ["fs"]
assets = ["{ASSET_REL}"]

[sdk]
target = "{TARGET}"
'''

def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))

def save_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

def prepare(args) -> int:
    run_dir = args.out.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    projects = run_dir / "projects"
    packages = run_dir / "packages"
    projects.mkdir(exist_ok=True)
    packages.mkdir(exist_ok=True)
    cases = []

    for label, size in CASES:
        app_id = f"aster.ha.{label}"
        project = projects / label
        asset = project / ASSET_REL
        asset.parent.mkdir(parents=True, exist_ok=True)
        (project / "app.toml").write_text(app_toml(app_id), encoding="utf-8")
        (project / "src").mkdir(exist_ok=True)
        (project / "src" / "main.c").write_text(APP_SOURCE, encoding="utf-8")
        sha256, fnv1a = write_payload(asset, size)

        env = dict(os.environ)
        env["ASTER_WORKSPACE"] = str(run_dir / "workspace")
        command = [
            sys.executable, str(ROOT / "tools" / "build.py"),
            "--target", TARGET, "--hardware", HARDWARE, "--aot", str(project),
        ]
        result = subprocess.run(command, cwd=ROOT, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        (run_dir / f"build-{label}.log").write_text(result.stdout, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"Build failed for {label}; see build-{label}.log\n{result.stdout[-4000:]}")
        if not re.search(r"(?m)^\s*aot:\s+[1-9][0-9]*\s+bytes\s*$", result.stdout):
            raise RuntimeError(
                f"Build for {label} did not produce a non-empty AOT image; "
                f"see build-{label}.log\n{result.stdout[-4000:]}"
            )

        package = run_dir / "workspace" / "dist" / TARGET / HARDWARE / f"{app_id}.ast"
        if not package.is_file():
            raise RuntimeError(f"Expected package was not produced: {package}")
        package_copy = packages / f"{label}.ast"
        package_copy.write_bytes(package.read_bytes())
        packed = package_copy.read_bytes()
        assets_off = int.from_bytes(packed[64:68], "little")
        assets_len = int.from_bytes(packed[68:72], "little")
        cases.append({
            "label": label,
            "app_id": app_id,
            "payload_bytes": size,
            "payload_sha256": sha256,
            "payload_fnv1a": fnv1a,
            "package": str(Path("packages") / f"{label}.ast"),
            "package_bytes": len(packed),
            "package_sha256": hashlib.sha256(packed).hexdigest(),
            "astr_bytes": assets_len,
            "astr_offset": assets_off,
            "build_status": "PASS",
            "install_status": "NOT_RUN",
            "start_status": "NOT_RUN",
            "resource_readback_status": "NOT_RUN",
            "psram_free_before": None,
            "psram_free_after": None,
            "device_log": "",
        })

    metadata = {
        "schema": 1,
        "suite": "Aster ASTR Hardware Acceptance",
        "created_utc": utc_now(),
        "hardware": HARDWARE,
        "target": TARGET,
        "transport": "serial",
        "definition": {
            "payload_sizes_bytes": [size for _, size in CASES],
            "read_chunk_bytes": 1024,
            "checksum": "FNV-1a 32-bit (app-side readback); SHA-256 (host package/payload)",
            "resource_path": "/assets/payload.bin",
        },
        "cases": cases,
    }
    save_json(run_dir / "acceptance.json", metadata)
    write_report(run_dir, metadata)
    print(f"Prepared {len(cases)} validated test packages in {packages}")
    print(f"Report: {run_dir / 'ACCEPTANCE-REPORT.md'}")
    print("No physical installation has been performed by the prepare command.")
    return 0

def deploy(args) -> int:
    run_dir = args.run_dir.resolve()
    metadata_path = run_dir / "acceptance.json"
    if not metadata_path.is_file():
        raise ValueError(f"Missing {metadata_path}; run prepare first")
    metadata = load_json(metadata_path)
    selected = [c for c in metadata["cases"] if not args.case or c["label"] == args.case]
    if not selected:
        raise ValueError("No matching case")
    for case in selected:
        package = run_dir / case["package"]
        if hashlib.sha256(package.read_bytes()).hexdigest() != case["package_sha256"]:
            raise ValueError(f"Package hash mismatch: {package}")
        command = [
            sys.executable, str(ROOT / "tools" / "deploy.py"),
            str(package), "--target", metadata["target"],
            "--port", args.port, "--console", args.console, "--run",
        ]
        if args.pubkey:
            command += ["--pubkey", str(args.pubkey.resolve())]
        result = subprocess.run(command, cwd=ROOT, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout
        log_path = run_dir / f"device-{case['label']}.log"
        log_path.write_text(output, encoding="utf-8")
        case["device_log"] = log_path.name
        case["tested_utc"] = utc_now()
        case["port"] = args.port
        case["console"] = args.console
        case["deploy_exit_code"] = result.returncode
        case["install_status"] = "PASS" if re.search(r"(?m)^\s*installed OK\s*$", output) else "FAIL"
        case["start_status"] = "PASS" if re.search(
            r"(?m)^\s*started\s+" + re.escape(case["app_id"]) + r"\s*$", output
        ) else "FAIL"
        match = re.search(r"HA_RESULT bytes=(\d+) fnv1a=([0-9a-fA-F]{8})", output)
        if match:
            actual_bytes, actual_fnv = int(match.group(1)), match.group(2).lower()
            case["actual_read_bytes"] = actual_bytes
            case["actual_fnv1a"] = actual_fnv
            case["resource_readback_status"] = (
                "PASS" if actual_bytes == case["payload_bytes"]
                and actual_fnv == case["payload_fnv1a"] else "FAIL"
            )
        else:
            case["resource_readback_status"] = "FAIL"
        case["psram_free_before"] = args.psram_free_before
        case["psram_free_after"] = args.psram_free_after
        case["deploy_status"] = "PASS" if result.returncode == 0 else "FAIL"
        save_json(metadata_path, metadata)
        print(f"{case['label']}: install={case['install_status']} "
              f"start={case['start_status']} readback={case['resource_readback_status']}")
        if result.returncode:
            print(output[-2500:])
    write_report(run_dir, metadata)
    failures = sum(
        case["install_status"] != "PASS"
        or case["start_status"] != "PASS"
        or case["resource_readback_status"] != "PASS"
        for case in metadata["cases"]
    )
    print(f"Hardware acceptance: {'PASS' if failures == 0 else 'INCOMPLETE/FAIL'} "
          f"({len(metadata['cases']) - failures}/{len(metadata['cases'])} cases passed)")
    return 0 if failures == 0 else 2

def write_report(run_dir: Path, metadata: dict) -> None:
    rows = []
    for case in metadata["cases"]:
        rows.append(
            f"| {case['label']} | {case['payload_bytes']:,} | {case.get('astr_bytes', '—'):,} "
            f"| {case.get('build_status', '—')} | {case.get('install_status', 'NOT_RUN')} "
            f"| {case.get('start_status', 'NOT_RUN')} | "
            f"{case.get('resource_readback_status', 'NOT_RUN')} |"
        )
    all_pass = bool(metadata["cases"]) and all(
        c.get("build_status") == "PASS"
        and c.get("install_status") == "PASS"
        and c.get("start_status") == "PASS"
        and c.get("resource_readback_status") == "PASS"
        for c in metadata["cases"]
    )
    status = "PASS" if all_pass else "NOT YET ACCEPTED"
    report = f"""# {metadata['suite']} — Acceptance Report

- **Overall status:** {status}
- **Run created (UTC):** {metadata['created_utc']}
- **Hardware:** {metadata['hardware']}
- **Compiler target:** {metadata['target']}
- **Resource path:** /assets/payload.bin
- **Read method:** streaming reads in 1,024-byte chunks
- **Checksums:** {metadata['definition']['checksum']}

## Test matrix

| Case | Payload bytes | ASTR bytes | Build | Install | Start | App readback |
|---|---:|---:|---|---|---|---|
{chr(10).join(rows)}

## Evidence and interpretation

- acceptance.json is the machine-readable source of truth for expected hashes, package hashes, device outcomes and optional PSRAM observations.
- packages/*.ast are the exact package binaries prepared for this run.
- build-*.log contains host-side build and SDK verifier output.
- device-*.log contains serial deployment/start output captured for each case.
- A case passes only when installation is acknowledged, APP start is acknowledged, and APP reads the complete payload with the expected FNV-1a checksum.
- prepare only proves package creation and offline verification. It does not prove installation or physical-device compatibility.
- PSRAM readings are operator-entered observations. They are not inferred from package size and do not replace firmware memory diagnostics.

## Operator checklist

1. Confirm the board is FAKE POD NANO PRO ESP32-S31 and firmware reports the expected Aster product/target/ABI.
2. Use the actual serial package-transfer port and console port.
3. Record comparable free-PSRAM readings before and after the suite in acceptance.json for each case, with units and measurement method in run notes.
4. Inspect every device-*.log for allocation failures, SD I/O errors, truncated reads, resets or watchdog events.
5. Re-run the report command after manual evidence updates.

## Run notes

- The suite validates ASTR packaging, serial transfer/install, app sandbox file access and streaming readback.
- It does not claim a full-file PSRAM allocation: the APP deliberately reads in bounded 1 KiB chunks. This tests large installed resources without requiring a 1 MiB contiguous allocation.
- A successful readback does not establish that every application workload fits in PSRAM; use firmware memory diagnostics for that separate question.
"""
    (run_dir / "ACCEPTANCE-REPORT.md").write_text(report, encoding="utf-8")

def report(args) -> int:
    run_dir = args.run_dir.resolve()
    metadata = load_json(run_dir / "acceptance.json")
    write_report(run_dir, metadata)
    print((run_dir / "ACCEPTANCE-REPORT.md").read_text(encoding="utf-8"))
    return 0

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("prepare", help="generate and offline-verify the five .ast packages")
    p.add_argument("--out", type=Path, required=True, help="persistent run directory")
    p.set_defaults(func=prepare)
    d = commands.add_parser("deploy", help="install, start and read back each package on hardware")
    d.add_argument("--run-dir", type=Path, required=True)
    d.add_argument("--port", required=True, help="serial package-transfer port")
    d.add_argument("--console", required=True, help="serial shell/console port")
    d.add_argument("--case", choices=[label for label, _ in CASES], help="run only one case")
    d.add_argument("--pubkey", type=Path)
    d.add_argument("--psram-free-before", type=int, help="optional free PSRAM snapshot in bytes")
    d.add_argument("--psram-free-after", type=int, help="optional free PSRAM snapshot in bytes")
    d.set_defaults(func=deploy)
    r = commands.add_parser("report", help="regenerate Markdown report from acceptance.json")
    r.add_argument("--run-dir", type=Path, required=True)
    r.set_defaults(func=report)
    args = parser.parse_args(argv)
    return args.func(args)

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))

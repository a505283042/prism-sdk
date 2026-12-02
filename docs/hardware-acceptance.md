# ASTR Hardware Acceptance

This suite exercises the resource-package path on a physical Aster device. It is separate from the SDK unit tests because only a connected device can establish installation and runtime filesystem behavior.

## Matrix

| Case | Payload size | Purpose |
|---|---:|---|
| 64kb | 65,536 bytes | Baseline at the historical threshold |
| 96kb | 98,304 bytes | Explicitly crosses 64 KiB |
| 256kb | 262,144 bytes | Original ASTR warning threshold |
| 512kb | 524,288 bytes | Large resource package |
| 1mb | 1,048,576 bytes | Maximum planned acceptance case |

The stated size is the uncompressed file payload. The ASTR blob is slightly larger because it also contains its header, file table, path string and alignment padding. The report records both values.

## What the suite verifies

1. Builds five separate APP packages for the FAKE POD NANO PRO ESP32-S31 hardware profile (RISC-V).
2. Uses a deterministic generated payload, with expected SHA-256 and FNV-1a checksums recorded before deployment.
3. Runs the SDK package verifier as part of the normal build.
4. Transfers and installs each package using the existing device deployment tool.
5. Starts the APP. During initialization it opens /assets/payload.bin, reads it in 1 KiB chunks, and logs the byte count and FNV-1a checksum.
6. Compares the device-side readback result with the host-generated expected result.
7. Saves package binaries, build logs, device logs, a machine-readable JSON record and a Markdown acceptance report.

The app deliberately uses bounded streaming reads. This verifies that a large installed resource can be read without allocating a single 1 MiB buffer. It does not prove that a 1 MiB contiguous PSRAM allocation is possible.

## Run on the SDK development machine

Use a new output directory for each acceptance run so earlier evidence is preserved.

\`\`\`powershell
cd D:\\ESP32\\prism-sdk
py -3.13 tools/hardware_acceptance.py prepare --out artifacts/hardware-acceptance/2026-12-02-run1
\`\`\`

This produces five packages under packages/, one build log per package, acceptance.json, and an initial report. Preparation does not contact a device.

Connect the ESP32-S31 board and use the actual serial ports:

\`\`\`powershell
py -3.13 tools/hardware_acceptance.py deploy --run-dir artifacts/hardware-acceptance/2026-12-02-run1 --port COM8 --console COM8
\`\`\`

If transfer and console use different ports, provide the correct value for each. The deployment step installs and starts each test APP in sequence. It records the serial output and returns exit code 2 if any installation, start or checksum readback is missing or incorrect.

Regenerate and display the report at any time:

\`\`\`powershell
py -3.13 tools/hardware_acceptance.py report --run-dir artifacts/hardware-acceptance/2026-12-02-run1
\`\`\`

## PSRAM evidence

PSRAM is not inferred from the asset size. Capture free-PSRAM values using the memory diagnostic available in the exact firmware build under test, before and after each case. Record the values in acceptance.json for the corresponding case:

- psram_free_before: free bytes immediately before installing that package.
- psram_free_after: free bytes after APP start/readback and return to the launcher.
- Add the diagnostic command, firmware commit and any interpretation to the report's run notes.

The deploy command accepts optional --psram-free-before and --psram-free-after values for a single common snapshot, but per-case values in the JSON record are preferred.

## Acceptance criteria

A test case is accepted only when all are true:

- Host build and offline package verification passed.
- Device transfer/install produced the exact installed OK acknowledgement.
- APP start produced the exact started <app-id> acknowledgement.
- APP log contains HA_RESULT with the expected payload byte count and FNV-1a checksum.
- Device logs contain no unexplained reset, watchdog, SD I/O or memory-allocation failure.

All five cases must pass for the suite status to become PASS. An absent device log, missing PSRAM observation or missing checksum is not silently treated as a pass.

## Evidence layout

\`\`\`text
<run-dir>/
  acceptance.json
  ACCEPTANCE-REPORT.md
  packages/
    64kb.ast
    96kb.ast
    256kb.ast
    512kb.ast
    1mb.ast
  build-*.log
  device-*.log
  projects/                 # generated app source and payload inputs
  workspace/                # isolated SDK build output
\`\`\`

Keep the entire run directory together as the acceptance evidence bundle. Record the firmware Git commit, SDK Git commit, board revision, SD card details and test operator alongside the run when archiving results.
## CI-generated package artifact

Every successful Standalone SDK workflow also runs the prepare stage for the FAKE POD NANO PRO ESP32-S31 profile and uploads an artifact named `astr-hardware-acceptance-packages`. It contains the five offline-verified `.ast` packages, `acceptance.json`, the initial report and build logs. Download it from the workflow run's Artifacts section. CI does not have the physical board, so the artifact's install/start/readback fields remain `NOT_RUN` until the serial deploy stage is executed on the device.

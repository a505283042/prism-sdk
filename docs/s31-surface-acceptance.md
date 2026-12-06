# FakePod S31 Surface Lifecycle Acceptance

This suite is separate from the existing `aster.s31.gfx.acceptance` APP. It
focuses on Surface allocation/release, stale-handle rejection and the PSRAM
resources owned by Graphics Frame and SCALE_FIT paths.

## Hardware and build profile

- Hardware profile: `fakepod-s31`
- CPU target: `riscv`
- Panel and APP space: 460 x 460
- APP: `aster.s31.surface.acceptance`
- Firmware: the existing S31 build; this test does not require a firmware change.

## Test matrix

The APP executes 40 sequential Surface lifecycles, ten per case:

| Case | Operations | Resource path under test |
|---|---|---|
| Ordinary | Create, acquire, present, destroy | WASM Surface allocation |
| Cancelled Frame | Create, begin, draw, cancel, destroy | Frame PSRAM cache released after cancel |
| Active Frame destroy | Create, begin, draw, destroy without END/CANCEL | Destroy aborts active transaction and releases Frame PSRAM cache |
| SCALE_FIT | Create 128x128, draw, flush, present, Frame publish, destroy | Full-panel scaled PSRAM buffer, flush scratch allocation and Frame cache |

Every successful destroy is followed by five stale-handle checks:
Acquire, Present, Flush, Destroy and GFX Exec must each return `ASTER_EBADF`.
The previous handle is tested again while the next Surface is live; its stale
Destroy must not affect the replacement Surface. A second simultaneous
Surface create must return `ASTER_EBUSY` and leave the output handle untouched.

## Run from PowerShell

Close any serial monitor currently holding the device COM port. From the SDK
checkout:

    cd D:\ESP32\prism-sdk
    .\tools\s31_surface_acceptance.ps1 -Port COM3 -Console COM3

The script creates a timestamped evidence directory under
`artifacts\s31-surface-acceptance\`, builds the RISC-V AOT package, captures
serial deployment output, attempts `aster ui mem` snapshots before and after,
and writes a machine-readable record plus Markdown report.

The script never flashes firmware. It only installs and runs the APP.

## Windows hosts without a local RISC-V wamrc

The Linux CI workflow also publishes the RISC-V AOT package as the
`s31-surface-acceptance-app` artifact. Download that artifact from the
successful GitHub Actions run and extract it. The package is
`packages/aster.s31.surface.acceptance.ast`.

Import the CI-built package and run the same device acceptance without a
local `wamrc`:

    .\\tools\\s31_surface_acceptance.ps1 -Port COM3 -Console COM3 -Package "C:\\path\\to\\packages\\aster.s31.surface.acceptance.ast"

Or use the Python stages directly:

    py -3.13 tools/s31_surface_acceptance.py prepare --out artifacts/s31-surface-acceptance/ci-package-run --package "C:\\path\\to\\aster.s31.surface.acceptance.ast"
    py -3.13 tools/s31_surface_acceptance.py deploy --run-dir artifacts/s31-surface-acceptance/ci-package-run --port COM3 --console COM3

The imported package name must be exactly `aster.s31.surface.acceptance.ast`.
The deploy stage validates the AOT package against the RISC-V target before
transferring it. The package SHA-256 is recorded in the evidence report.

## Manual stages

Build/package only:

    py -3.13 tools/s31_surface_acceptance.py prepare --out artifacts/s31-surface-acceptance/manual-run

Deploy to the physical S31:

    py -3.13 tools/s31_surface_acceptance.py deploy --run-dir artifacts/s31-surface-acceptance/manual-run --port COM3 --console COM3

Regenerate the report after reviewing memory evidence:

    py -3.13 tools/s31_surface_acceptance.py report --run-dir artifacts/s31-surface-acceptance/manual-run --memory-result PASS

If the asynchronous memory snapshot was not captured, supply the six metrics
for both phases using the `--before-*` and `--after-*` options listed by
`py -3.13 tools/s31_surface_acceptance.py report --help`. Enter values from
this run's own logs; never reuse readings from an earlier run.

## Acceptance criteria

The report requires all of the following:

1. SDK build and AOT package verification pass.
2. Device install and APP start are acknowledged.
3. Board identity and 460x460 Surface geometry match the S31 profile.
4. All 40 cycles complete: 10 ordinary, 10 cancelled, 10 active-frame destroy
   and 10 SCALE_FIT.
5. Exactly 395 stale-handle calls are rejected as expected, including 39
   checks made while a replacement Surface is live.
6. All 40 attempts to create a second live Surface return `ASTER_EBUSY`.
7. APP stop reports no remaining Surface and a successful cleanup result.
8. Before/after snapshots contain Internal Free, Internal Largest,
   Internal Blocks, PSRAM Free, PSRAM Largest and PSRAM Blocks, and the
   operator explicitly reviews the memory result.

A functional APP pass is not a memory pass. The final report remains
`NOT YET ACCEPTED` until the heap evidence is complete and reviewed.

# Verification and Test Notes

## Minimum Check

After any Python edit:

```powershell
uv run python -m py_compile main.py
```

This catches syntax/import issues but does not validate VISA communication or fit quality.

## Synthetic Fit Checks

Use `RingdownModelShowcase.ipynb` or adapt this pattern:

```powershell
@'
import numpy as np
from main import (
    DEFAULT_CHIRP_MHZ_PER_US,
    DEFAULT_FIT_MODEL,
    FADDEEVA_FIT_MODEL,
    FitInitialGuess,
    _faddeeva_reflected_ringdown_model,
    _scanned_ringdown_model,
    fit_ringdown_trace,
)

rng = np.random.default_rng(12)
time_s = np.linspace(-600e-9, 600e-9, 1600)

scan_u = (time_s - time_s[0]) / (time_s[-1] - time_s[0])
true_tau_s = 28e-9
dynamic_params = np.array([0.055, -0.01, 0.32, 0.485, 0.020, true_tau_s / (time_s[-1] - time_s[0]), 0.95])
dynamic_v = _scanned_ringdown_model(scan_u, dynamic_params) + rng.normal(0, 0.006, time_s.size)
dynamic_fit = fit_ringdown_trace(
    time_s,
    dynamic_v,
    FitInitialGuess(center_u=0.49, linewidth_u=0.02, tau_s=30e-9),
    DEFAULT_FIT_MODEL,
    DEFAULT_CHIRP_MHZ_PER_US,
)
print(dynamic_fit.tau_s / 1e-9, dynamic_fit.rms_error_v)

true_kappa_mhz = 40.0
faddeeva_v = _faddeeva_reflected_ringdown_model(
    time_s * 1e6,
    DEFAULT_CHIRP_MHZ_PER_US,
    true_kappa_mhz,
    -0.02,
    0.42,
    0.375,
    -0.08,
    0.35,
) + rng.normal(0, 0.004, time_s.size)
faddeeva_fit = fit_ringdown_trace(
    time_s,
    faddeeva_v,
    FitInitialGuess(center_u=0.49, linewidth_u=0.02, tau_s=25e-9),
    FADDEEVA_FIT_MODEL,
    DEFAULT_CHIRP_MHZ_PER_US,
)
print(faddeeva_fit.tau_s / 1e-9, faddeeva_fit.rms_error_v)
'@ | uv run python -
```

Expected rough results:

- Dynamic synthetic true tau 28 ns should fit near 28 ns.
- Faddeeva synthetic true tau 25 ns should fit near 25 ns.

Exact values can vary slightly if fit settings or random seed change.

## Notebook Check

Run all code cells in `RingdownModelShowcase.ipynb` with a noninteractive backend:

```powershell
$env:MPLBACKEND='Agg'
@'
import json
from pathlib import Path
nb_path = Path("RingdownModelShowcase.ipynb")
nb = json.loads(nb_path.read_text(encoding="utf-8"))
ns = {"__name__": "__notebook_check__"}
for idx, cell in enumerate(nb["cells"], start=1):
    if cell.get("cell_type") == "code":
        exec(compile("".join(cell.get("source", [])), f"{nb_path}#cell{idx}", "exec"), ns)
print("notebook code cells executed")
'@ | uv run python -
```

Matplotlib may warn that the Agg canvas is non-interactive. That is okay for this smoke check.

## Hardware Check

When a Rigol scope is connected:

1. Run `uv run pyvisa-info`.
2. Run `uv run rigol-ringdown`.
3. Click Scan.
4. Confirm the intended USB Rigol resource is selected.
5. Choose the same channel visible on the scope.
6. Start acquisition.
7. Confirm:
   - x-axis is centered around trigger.
   - y-axis matches scope channel scale/offset when Trace y-range is Auto.
   - source label in fit details matches requested channel.
   - changing channel/model/ranges while running applies by the next shot.

## Data Files

`rigol_trace.csv` and `SpectroscopyStabilityTests/*` are ignored by git. They are useful local lab data, but future agents should not assume they are present in another clone.

The active user tab referenced:

```text
SpectroscopyStabilityTests/Test1/2026-06-29_19-43-02_CHAN1.csv
```

Use these files for local exploratory checks only unless the user asks to add tracked fixtures.

## What Compile Tests Cannot Catch

- Wrong PyVISA backend.
- Wrong Rigol SCPI dialect.
- Waveform preamble interpretation mistakes.
- Incorrect physical fit assumptions.
- Bad chirp rate for Faddeeva fits.
- UI geometry regressions.

For UI regressions, run the app and inspect the top controls manually.


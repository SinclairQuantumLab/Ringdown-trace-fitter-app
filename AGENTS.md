# Agent Handover

This repository is a Windows/uv Python app for polling a Rigol oscilloscope, fitting a Fabry-Perot cavity ringdown trace, and showing live trace/fit/tau trend plots in a Tkinter + Matplotlib GUI.

Start here, then read the focused notes in `.agents/`:

- [Architecture](.agents/architecture.md)
- [Hardware and Acquisition](.agents/hardware-acquisition.md)
- [Fit Models](.agents/fit-models.md)
- [UI and Workflow](.agents/ui-and-workflow.md)
- [Verification and Test Notes](.agents/verification.md)
- [Backlog and Risks](.agents/backlog.md)

## Current State

- Main application: `main.py`
- GUI command: `uv run rigol-ringdown`
- Direct app command: `uv run python main.py`
- Package config: `pyproject.toml`
- User-facing docs: `README.md`
- Model/demo notebook: `RingdownModelShowcase.ipynb`
- Older capture notebook: `RigolScopeCapture.ipynb`
- Example trace CSV: `rigol_trace.csv`
- Additional ignored lab traces: `SpectroscopyStabilityTests/`

`rigol_ringdown_app.py` may still appear in the user's editor tabs, but the app was consolidated into `main.py`. Do not recreate or edit `rigol_ringdown_app.py` unless the user explicitly asks.

## Development Commands

Use uv. The user specifically clarified this earlier.

```powershell
uv run rigol-ringdown
uv run python main.py
uv run python -m py_compile main.py
uv run pyvisa-info
```

For notebook smoke checks:

```powershell
$env:MPLBACKEND='Agg'
@'
import json
from pathlib import Path
nb = json.loads(Path("RingdownModelShowcase.ipynb").read_text(encoding="utf-8"))
ns = {"__name__": "__notebook_check__"}
for i, cell in enumerate(nb["cells"], 1):
    if cell.get("cell_type") == "code":
        exec(compile("".join(cell["source"]), f"cell {i}", "exec"), ns)
'@ | uv run python -
```

## Important Conventions

- Keep using `apply_patch` for manual file edits.
- Prefer `rg` for searches.
- Keep the GUI compact and lab-tool-like. The user dislikes stretched groupboxes and drifting layout dimensions.
- Groupboxes should hug their controls; do not force them to fill the whole horizontal span.
- User-facing time units follow the scope timebase: `s`, `ms`, `us`, `ns`, or `ps`.
- Trace x-axis is time from trigger. Scope trigger offset is subtracted from the waveform preamble time axis.
- Trace plot should show 12 x-grid divisions and 8 y-grid divisions, matching the scope.
- Trace auto y-range follows the selected channel scale/offset. Fixed y-range is in volts.
- Trend auto y-range follows fitted tau history. Fixed trend y-range is in the current time unit.
- Most controls are meant to apply on the next acquisition shot while the app is running.

## Key Implementation Facts

- `scan_visa_resources()` lists all PyVISA resources and sorts USB Rigol scopes first.
- `capture_rigol_trace()` configures `:WAV:SOURCE`, verifies the source, reads `:WAV:PRE?`, fetches `:WAV:DATA?`, and converts bytes to seconds and volts.
- `poll_worker()` runs acquisition and fitting on a background thread, then sends results to the Tk thread via a queue.
- `RingdownApp._drain_outbox()` also refreshes `SharedSettings`, which is how control changes apply on the next shot.
- `FitResult` stores fitted curve, tau, linewidth, resonance time, amplitude, baseline, coupling value, fit RMS, and optimizer status.

## Fit Modes

The GUI has a `Model` dropdown in the Trace group.

- `Dynamic reflection`: default. Numerically evolves a complex cavity field through a linear scan and models reflected power as prompt/leakage interference. Usually faster and more forgiving.
- `Faddeeva reflection`: model copied from `D:/ringdown_gui.py`. Uses `scipy.special.wofz`; fixes chirp rate `alpha` from the UI, default `24000 MHz/us`, and fixes `eta_r = 0.375` in code. More physical for the other GUI's assumptions but slower and sensitive to chirp calibration.

See `.agents/fit-models.md` before changing fit math.

## Validation Baseline

At minimum after edits:

```powershell
uv run python -m py_compile main.py
```

If fit math changes, run synthetic recovery checks from `RingdownModelShowcase.ipynb` or adapt the snippets in `.agents/verification.md`.

If acquisition changes, test against a real Rigol scope when possible. A compile pass cannot catch SCPI command or preamble interpretation mistakes.

## Known Project Shape

This is not a polished package yet. Files are mostly root-level and the app lives in one module. That is intentional for now: keep changes scoped unless the user asks for a refactor.

The `.gitignore` ignores:

- `SpectroscopyStabilityTests/*`
- `rigol_trace.csv`
- Python build/cache outputs
- `.venv`

Do not delete or rewrite ignored lab data unless the user asks.

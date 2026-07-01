# Backlog and Risks

These are not instructions to change the app immediately. They are handoff notes for likely next work.

## Highest-Value Improvements

1. Add warm-start fitting.

   The Faddeeva model can be slower than the polling period. Cache the previous successful fit parameters and use them as the first candidate for the next shot. The older `D:/ringdown_gui.py` did this for reflected fits.

2. Add a raw trace export button.

   Exact model debugging needs raw time/voltage data, not screenshots. Add a save-current-trace action that writes CSV with metadata: resource, channel, backend, timestamp, scope scale/offset, time scale, fit model, fit parameters.

3. Add a tracked small fixture.

   Current lab CSV files are ignored. A tiny synthetic or anonymized fixture would make future fit changes easier to test.

4. Expose `eta_r` for Faddeeva reflection.

   It is currently fixed at `0.375`, matching the other GUI defaults. If geometry changes, fits may become misleading.

5. Calibrate or document `alpha`.

   Faddeeva tau depends strongly on chirp rate. Add a clear workflow for determining `alpha`, possibly from sideband calibration.

6. Add fit parameter diagnostics.

   The GUI currently shows tau, RMS, width, and coupling. It may be useful to show resonance time, model name, and optimizer status/message somewhere compact.

## Fit Model Risks

- Dynamic reflection is useful but phenomenological. Its `q` is not a direct physical coupling measurement.
- Faddeeva reflection is more physics-shaped but requires correct chirp rate and geometry assumptions.
- Detector/electronics ringing can masquerade as cavity ringing.
- The screenshot-like notebook trace is illustrative only. It is not raw digitized data from the user's screenshot.

## UI Risks

- Tkinter geometry can shift if labels get longer. Keep labels short and entries fixed width.
- Groupboxes should not fill horizontal space.
- Adding controls to the Trace group may make the top area too tall. If so, prefer compact rows over stretching.
- Always keep the big Start/Stop button visually obvious.

## Acquisition Risks

- Different Rigol models may report preamble fields or waveform source strings slightly differently.
- Native VISA vs `pyvisa-py` can behave differently with USB instruments.
- Current code uses normal waveform mode (`:WAV:MODE NORM`) and byte format. If users need deep memory, capture logic may need changes.
- Channel scale/offset y-range assumes Rigol DS-style offset sign. Verify before changing.

## Packaging Risks

- `pyproject.toml` currently has project name `Ringdown-trace-fitter` and requires Python `>=3.14`.
- If this needs to run on more machines, Python 3.14 may be too new. Check with the user before lowering the requirement.
- Keep `rigol-ringdown = "main:main"` unless changing the module layout intentionally.

## Possible Test Structure

If adding tests, consider:

- `tests/test_time_units.py`
- `tests/test_fit_dynamic_synthetic.py`
- `tests/test_fit_faddeeva_synthetic.py`
- `tests/test_waveform_conversion.py` with a fake scope object

Do not add hardware-dependent tests to default CI unless they are skipped without a connected scope.


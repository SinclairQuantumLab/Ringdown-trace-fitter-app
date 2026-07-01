# UI and Workflow Notes

## Current GUI

Run:

```powershell
uv run rigol-ringdown
```

The window title is `Rigol Fabry-Perot Ringdown`.

Top area:

- VISA resource label, combobox, and Scan button.
- Big start/stop toggle below the VISA label on the left.
- Compact groupboxes:
  - Acquisition
  - Trace
  - Trend

Plot area:

- Top-left wide panel: trace and fit.
- Top-right panel: big fitted ringdown time and fit details.
- Bottom wide panel: tau trend versus shot number.

## User Preferences Captured So Far

- Big start/stop toggle must make state obvious.
- Top controls must not change dimensions every acquisition period.
- Groupboxes should stay tight around their controls.
- Do not stretch groupboxes just to fill the row.
- Trace and trend controls should be visually grouped by graph.
- Trace group should include fitting controls.
- All time units should follow the scope timebase.
- Trace x-axis origin should be trigger.
- Trace and trend plots should have 12 x-grid and 8 y-grid divisions.
- Channel/model/control changes should apply on the next shot while running.

## Acquisition Group

Controls:

- `Poll period (s)`: spinbox, default `0.5`, increment `0.1`.
- `Timeout (ms)`: VISA timeout.
- `Channel`: CHAN1-CHAN4.
- `Backend`: Auto or @py.

These are parsed into `WorkerConfig`.

## Trace Group

Controls:

- `y range (V)`: Auto or Fixed.
- Fixed trace min/max in volts.
- `Model`: Dynamic reflection or Faddeeva reflection.
- `tau0`: initial tau in current scope time unit.
- `alpha`: chirp rate in MHz/us for Faddeeva reflection.
- `u0`: initial center as fraction of trace span.
- `w`: initial cavity half-width as fraction of trace span.

Trace Auto y-range follows scope channel scale/offset. Fixed y-range overrides the scope y-range.

Fit controls are parsed into `WorkerConfig`, except trace y-range which only affects plotting.

## Trend Group

Controls:

- `y range (<unit>)`: Auto or Fixed.
- Fixed trend min/max in current scope time unit.
- `max shots`: maximum retained trend points.

Trend Auto y-range scales to fitted tau history. Fixed trend y-range overrides autoscale.

`max shots` is UI-managed by `_trim_trend()` and does not go into `WorkerConfig`.

## Big Tau Readout

The top-right axis has:

- tau formatted as `.3g` through `format_time()`.
- details text:
  - source channel reported by scope
  - fit status
  - RMS voltage
  - width
  - `q` for Dynamic reflection or `eta` for Faddeeva reflection

## Live Control Updates

`RingdownApp._drain_outbox()` refreshes `SharedSettings` every 100 ms while acquisition is alive.

For a new live control:

1. Add a Tk variable in `__init__`.
2. Add a widget in `_build_ui()`.
3. Add parsing and validation.
4. Add fields to `WorkerConfig`.
5. Use the field inside `poll_worker()` or the fit function.

For a UI-only plotting control, do not add it to `WorkerConfig`; update axes on the Tk thread instead.

## Layout Pitfalls

- Avoid `sticky="ew"` or `sticky="nsew"` on top-level groupboxes unless intentionally stretching.
- Avoid weighted columns in the groupbox container unless stretching is desired.
- Use small `padx` pairs between label/entry controls.
- Keep entry widths explicit so text/plots do not cause layout jitter.
- Do not put visible help paragraphs in the app itself; keep explanations in README/notebooks.


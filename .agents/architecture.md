# Architecture Notes

## Runtime Stack

- Python application using Tkinter for the UI.
- Matplotlib embedded via `FigureCanvasTkAgg`.
- PyVISA for Rigol oscilloscope communication.
- NumPy/SciPy for waveform conversion and fitting.
- uv is the environment and command runner.

The app is intentionally in `main.py` as a single module. The user explicitly asked to make the app `main.py` after an earlier script-entry problem.

## Main Module Layout

Approximate sections in `main.py`:

- Imports and constants.
- Time-unit helpers: `TimeUnit`, `choose_time_unit()`, `format_time()`, `time_to_unit()`, `format_axis_tick()`.
- VISA scan helpers: `_resource_manager_for_backend()`, `scan_visa_resources()`.
- Dataclasses: `WorkerConfig`, `FitInitialGuess`, `VisaResourceInfo`, `FitResult`, `PollResult`.
- Thread-safe live settings: `SharedSettings`.
- Scope setup/acquisition: `configure_scope()`, `_verify_waveform_source()`, `_query_scope_y_range()`, `capture_rigol_trace()`.
- Fit models and fit wrappers.
- Background worker: `poll_worker()`.
- GUI class: `RingdownApp`.
- Entrypoint: `main()`.

## Data Flow

1. User selects VISA resource, backend, channel, period, fit model, fit guesses, and y-range options.
2. `RingdownApp._collect_worker_config()` parses controls into `WorkerConfig`.
3. `_start()` creates `SharedSettings`, starts `poll_worker()` in a daemon thread, and sets the big toggle button to running.
4. `poll_worker()` opens or reopens the instrument if resource/backend changed.
5. `capture_rigol_trace()` reads one waveform, returning:
   - `time_s`
   - `voltage_v`
   - actual scope waveform source
   - scope y-range from channel scale/offset
   - scope x-range from time scale
   - display time unit
6. Worker calls `fit_ringdown_trace()`.
7. Worker posts `("trace", PollResult(...))` to the GUI queue.
8. `RingdownApp._drain_outbox()` consumes the queue on the Tk thread and calls `_show_result()`.
9. `_show_result()` updates trace, fit curve, tau big number, fit details, and trend history.

## Threading Model

Tkinter work must stay on the main thread. The worker thread never touches Tk widgets directly. It communicates through `queue.Queue`.

`SharedSettings` wraps a `WorkerConfig` and a lock. The GUI refreshes it every `_drain_outbox()` tick while acquisition is running. That is why changing channel/model/period/etc. is expected to apply on the next shot, without requiring stop/start.

If you add controls that should affect live acquisition, they must be included in `WorkerConfig`, parsed in `_collect_worker_config()`, and read inside `poll_worker()`.

## Plot Layout

The Matplotlib figure is a 2x3 grid:

- Top row columns 1-2: trace and fit.
- Top row column 3: large tau number and fit details.
- Bottom row columns 1-3: tau trend.

The trace and trend axes are forced to have 12 x divisions and 8 y divisions by `_set_axis_divisions()`.

## UI Layout

The top control row uses:

- VISA resource label/combobox/Scan button across the top.
- Big start/stop toggle at left under the VISA label.
- Compact groupboxes to the right:
  - Acquisition
  - Trace
  - Trend

Do not stretch groupboxes to fill horizontal space. The user specifically requested tight groupboxes.

## Configuration Boundaries

`WorkerConfig` is for worker-visible acquisition and fit settings. UI-only state, such as fixed y-range controls, does not need to go into `WorkerConfig` because it only affects Matplotlib axes on the Tk thread.

## Avoid These Refactors Unless Asked

- Do not split `main.py` into a package just because it is large.
- Do not replace Tkinter with a web app.
- Do not remove Matplotlib unless the user asks to revisit plotting.
- Do not move to Plotly without a specific reason; Matplotlib is appropriate for the current native GUI.


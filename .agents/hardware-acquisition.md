# Hardware and Acquisition Notes

## Target Hardware

The app targets Rigol oscilloscopes over PyVISA. During development, the user clarified that the intended scope was USB-connected; scan behavior was then updated to show all VISA resources while sorting USB Rigol instruments first.

Use `uv run pyvisa-info` to inspect available VISA backends.

The backend dropdown supports:

- `Auto`: PyVISA chooses the installed native VISA library, for example NI-VISA.
- `@py`: forces the pure Python `pyvisa-py` backend.

## Resource Scanning

`scan_visa_resources(backend)`:

- Creates a `pyvisa.ResourceManager`.
- Calls `list_resources()`.
- Opens each resource briefly.
- Attempts `*IDN?`.
- Closes each instrument.
- Sorts USB Rigol resources first, then other USB resources, then everything else.

The combobox label includes the resource string and IDN when available. The selected display label maps back to the raw VISA resource via `self.resource_options`.

## Scope Configuration

`configure_scope(scope, channel, timeout_ms)` sets:

- timeout
- latin1 encoding
- write/read termination
- `:WAV:SOURCE {channel}`
- `:WAV:MODE NORM`
- `:WAV:FORM BYTE`

`capture_rigol_trace()` repeats the waveform source setup before each capture so a live channel change applies on the next shot.

## Channel Verification

The user previously saw traces from a wrong scope/channel. To guard against this:

- `_verify_waveform_source()` queries `:WAV:SOURCE?`.
- `_canonical_waveform_source()` normalizes `CHAN1`/`CHANNEL1`-style responses.
- If the actual source is not the requested channel, acquisition raises a clear error.

Do not remove this verification.

## Waveform Conversion

`capture_rigol_trace()` reads `:WAV:PRE?` and uses Rigol preamble fields:

- `points = preamble[2]`
- `xinc = preamble[4]`
- `xorig = preamble[5]`
- `xref = preamble[6]`
- `yinc = preamble[7]`
- `yorig = preamble[8]`
- `yref = preamble[9]`

The waveform is read with:

```python
raw = scope.query_binary_values(":WAV:DATA?", datatype="B", container=np.array)
```

Voltage conversion:

```python
voltage_v = (raw - yorig - yref) * yinc
```

Time conversion:

```python
time_s = (np.arange(len(raw)) - xref) * xinc + xorig - trigger_offset_s
```

The subtraction of `:TIM:MAIN:OFFS?` makes the trigger point the x-axis origin.

## X Range and Time Units

The plotted x-limits use scope time scale, not sampled endpoints:

```python
scope_x_range_s = (-time_scale_s * 6, time_scale_s * 6)
```

This gives exactly 12 divisions around trigger and avoids asymmetric tick labels from endpoint rounding.

`choose_time_unit(time_scale_s)` chooses the display unit for all times. The same unit is used for trace x-axis, tau big number, tau trend, linewidth display, and `tau0` input.

## Y Range

Scope auto trace y-range follows channel scale and offset:

```python
half_span_v = scale_v * 8 / 2
center_v = -offset_v
y_range = center_v - half_span_v, center_v + half_span_v
```

The negative sign on offset is intentional for the Rigol convention observed during development.

The UI also supports fixed trace y-range in volts.

## Acquisition Timing

`poll_worker()` attempts one capture+fit per period. It computes remaining sleep time from the capture start timestamp:

```python
remaining_s = capture_started + settings.get().period_s - time.monotonic()
```

If fitting is slower than the requested period, the next cycle starts immediately after the current one finishes.

The Faddeeva model can take over a second on synthetic traces, so a 0.5 s period may not be achievable with that model on all machines/traces.

## Common Hardware Failure Modes

- Wrong scope selected: use Scan, inspect IDN in the dropdown, USB Rigol should sort first.
- Wrong channel selected: source verification should raise a mismatch.
- Y values do not match scope: confirm selected resource/channel and verify Rigol preamble conversion.
- Huge or shifted x values: confirm trigger offset subtraction and scope timebase.
- No resources found: try backend `Auto` vs `@py`; run `uv run pyvisa-info`.
- Timeout: increase timeout or verify scope responsiveness with a simple `*IDN?`.


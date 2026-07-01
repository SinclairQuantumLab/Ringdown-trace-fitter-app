# Fit Model Notes

The app currently supports two reflected-cavity fit modes. Both return a `FitResult` with a fitted curve, reported tau in seconds, linewidth in seconds, resonance time, amplitude, baseline, coupling value, fit RMS, and optimizer status.

## Shared Fit Inputs

`FitInitialGuess` contains:

- `center_u`: resonance center as fraction of trace span, 0 to 1.
- `linewidth_u`: cavity half-width as fraction of trace span.
- `tau_s`: initial ringdown-time guess in seconds.

The GUI accepts `tau0` in the current scope time unit and converts to seconds.

## Dynamic Reflection

Selected by `DEFAULT_FIT_MODEL = "Dynamic reflection"`.

Implementation:

- `_dynamic_cavity_field()`
- `_reflected_cavity_feature()`
- `_scanned_ringdown_model()`
- `fit_scanned_ringdown()`

Model:

```text
u(t) = (t - t_start) / (t_stop - t_start)
x(u) = (u - u0) / w
dE/du = [1 - (1 - i*x)E] / (2*tau_u)
R(u) = |1 - q*E|^2 - 1
V_fit = b + m*(u - u0) + A*R(u)
tau = tau_u * trace_span
```

Fit parameters:

- baseline voltage
- baseline slope over scan span
- feature amplitude
- center_u
- linewidth_u
- tau_u
- coupling `q`

Fitting approach:

- Sort finite points by time.
- Normalize time to `scan_u` from 0 to 1.
- Downsample to `MAX_FIT_POINTS = 2500`.
- Estimate baseline from trace edges.
- Estimate center by max absolute deviation from edge baseline.
- Estimate half-width with `_estimate_half_width_u()`.
- Use several initial candidates around tau/width/coupling.
- Use `scipy.optimize.least_squares()` with bounds and `loss="soft_l1"`.

Strengths:

- Fast enough for live use in most cases.
- Handles reflected dip/overshoot/ringing better than an intensity-only Lorentzian.
- Does not require a calibrated frequency chirp rate.

Limitations:

- Phenomenological. It uses scan-coordinate width and tau, not a calibrated MHz linewidth.
- Coupling `q` is an effective interference parameter, not directly the same as `eta_tot`.

## Faddeeva Reflection

Selected by `FADDEEVA_FIT_MODEL = "Faddeeva reflection"`.

Implementation:

- `_faddeeva_reflected_ringdown_model()`
- `_estimate_faddeeva_linear_terms()`
- `fit_faddeeva_reflected_ringdown()`

This model was copied from `D:/ringdown_gui.py`, specifically its reflected chirped-laser cavity ringdown equation.

Model:

```text
tau_c = kappa * (t - t0)
xi = alpha / kappa^2
z = (1+i)/2 * sqrt(xi) * (-tau_c + i/(2*xi))
f = 0.5 * sqrt(pi/(2*xi)) * exp(i*pi/4) * wofz(z)
V_fit = a + b * |sqrt(eta_r) - 2*eta_tot*f|^2
tau_ringdown = 1 / kappa
```

Units in code:

- time input converted to microseconds.
- `alpha` is MHz/us.
- `kappa` is MHz.
- reported `tau_s = 1e-6 / kappa_mhz`.
- fixed `eta_r = 0.375`.
- default `alpha = 24000 MHz/us`.

Fit parameters:

- kappa_mhz
- center_us
- eta_tot
- offset_v
- scale_v

Fitting approach:

- Downsample to `FADDEEVA_MAX_FIT_POINTS = 900`.
- Pick center from trace minimum unless `center_u` is provided.
- Convert tau guess to kappa guess.
- Build bounded multistart candidates over kappa and eta.
- Solve with `least_squares(loss="soft_l1")`.

Strengths:

- More directly matches the other GUI's swept reflected-cavity model.
- Uses the Faddeeva closed form through `scipy.special.wofz`.

Limitations and risks:

- Slower than Dynamic reflection.
- Sensitive to the real chirp rate `alpha`. If alpha is wrong, tau can be wrong even if the curve shape looks plausible.
- `eta_r` is fixed in code, not exposed in the UI.
- Currently no warm-start cache. Repeated live fits may be slower than the polling period.
- If the reflected trace has electronics ringing, detector saturation, or multiple resonances, this model may fit a visually plausible but physically misleading tau.

## Notebook Showcase

`RingdownModelShowcase.ipynb` contains:

- a screenshot-like reconstructed trace because the chat image was not raw data.
- both model fits on that trace.
- overlay and residual plots.
- synthetic recovery checks for both models.
- a `TRACE_CSV = Path(...)` hook for fitting real scope CSV traces.

Use this notebook before changing fit math.

## Adding Another Fit Model

Recommended steps:

1. Implement a pure model function that maps arrays to voltage.
2. Implement a fit wrapper that returns `FitResult`.
3. Add a display name constant.
4. Update `fit_ringdown_trace()` dispatch.
5. Add any needed UI controls to `RingdownApp`.
6. Add synthetic recovery checks to `RingdownModelShowcase.ipynb`.
7. Update README and these agent docs.

Keep live performance in mind. A model that takes multiple seconds per shot should either warm-start or be clearly marked as slower.


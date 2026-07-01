# Ringdown trace fitter app

Run the Rigol Fabry-Perot ringdown GUI:

```powershell
uv run rigol-ringdown
```

The app polls a Rigol oscilloscope trace, fits a scanned Fabry-Perot ringdown model, and displays the trace, fitted curve, and fitted ringdown time constant.

Default polling period: `0.5 s`.

Use `Scan` next to the VISA resource dropdown to find connected instruments. The dropdown lists every VISA resource PyVISA reports, adds the `*IDN?` response when available, and sorts USB Rigol scopes first.

The `Poll period (s)` control sets how often the app captures a trace. Trace duration follows the oscilloscope timebase setting.

The trace graph is plotted relative to the trigger point. Time units follow the oscilloscope timebase, so labels switch between `s`, `ms`, `us`, `ns`, and `ps` as needed. Tau display, tau trend, fit width, and `tau0` use the same unit. The optional fit initial values are:

```text
tau0: initial ringdown time guess in the current scope time unit
u0:   initial resonance center as a fraction of the trace span, 0 to 1
w:    initial cavity half-width as a fraction of the trace span
alpha: chirp rate in MHz/us for the Faddeeva reflection model
```

Trace and trend y-ranges each have `Auto` and `Fixed` controls. Trace `Auto` follows the selected scope channel scale/offset; Trend `Auto` scales to the fitted tau history. Fixed trace range is in volts, and fixed trend range uses the current scope time unit.

The trace and trend plots use 12 x-divisions and 8 y-divisions. Trace y-range uses the scope's 8 vertical divisions:

$$
y_{\min}, y_{\max} =
-\mathrm{offset} \pm 4 \, \mathrm{scale}
$$

## VISA backend

`Auto` lets PyVISA choose the installed native VISA library, such as NI-VISA. `@py` forces the pure Python `pyvisa-py` backend.

## Fit Models

The `Model` control chooses between two reflected-cavity fits.

### Dynamic reflection

The trace is modeled as a reflected Fabry-Perot cavity signal during a linear cavity-length scan. The app fits the complex intracavity field, which can reproduce the dip, overshoot, and damped ringing seen in a reflected trace.

$$
u(t) = \frac{t - t_{\mathrm{start}}}{t_{\mathrm{stop}} - t_{\mathrm{start}}}
$$

$$
x(u) = \frac{u - u_0}{w}
$$

$$
\frac{dE}{du}
=
\frac{1 - \left[1 - i x(u)\right]E}{2\tau_u}
$$

$$
R(u) = \left|1 - qE(u)\right|^2 - 1
$$

$$
V_{\mathrm{fit}}(t) = b + m(u - u_0) + A R(u)
$$

$$
\tau = \tau_u \left(t_{\mathrm{stop}} - t_{\mathrm{start}}\right)
$$

`E` is the normalized intracavity field, `x` is detuning in linewidth units, `w` is the static cavity half-width in scan-coordinate units, `q` controls the prompt/reflected-field interference, and `tau` is the reported intensity ringdown time in the current display unit. In the slow-scan limit, `|E|^2` reduces to the usual Lorentzian Fabry-Perot resonance.

### Faddeeva reflection

The optional `Faddeeva reflection` model is the reflected chirped-laser cavity ringdown model from `D:/ringdown_gui.py`. It fixes the laser chirp rate `alpha` from the UI and fits `kappa`, `t0`, coupling, baseline, and scale:

$$
\tau_c = \kappa(t - t_0)
$$

$$
\xi = \frac{\alpha}{\kappa^2}
$$

$$
z = \frac{1+i}{2}\sqrt{\xi}
\left(-\tau_c + \frac{i}{2\xi}\right)
$$

$$
f(\tau_c,\xi) =
\frac{1}{2}\sqrt{\frac{\pi}{2\xi}} e^{i\pi/4} w(z)
$$

$$
V_{\mathrm{fit}}(t) =
a + b \left|\sqrt{\eta_r} - 2\eta_{\mathrm{tot}} f(\tau_c,\xi)\right|^2
$$

Here `w(z)` is the Faddeeva function, implemented with `scipy.special.wofz`. The app reports:

$$
\tau_{\mathrm{ringdown}} = \frac{1}{\kappa}
$$

with units converted back to the scope time unit. The default fixed values are `alpha = 24000 MHz/us` and `eta_r = 0.375`, matching the other GUI's defaults.

## References

The implemented fits are compact dynamic cavity models: the field follows the standard first-order Fabry-Perot cavity response while the detuning is swept linearly, and the plotted signal is reflected power from interference between prompt reflection and cavity leakage. The ringdown-time interpretation and exponential decay convention follow standard cavity ring-down spectroscopy references:

- A. O'Keefe and D. A. G. Deacon, "Cavity ring-down optical spectrometer for absorption measurements using pulsed laser sources," *Review of Scientific Instruments* **59**, 2544-2551 (1988). DOI: [10.1063/1.1139895](https://doi.org/10.1063/1.1139895).
- G. Berden, R. Peeters, and G. Meijer, "Cavity ring-down spectroscopy: Experimental schemes and applications," *International Reviews in Physical Chemistry* **19**, 565-607 (2000). DOI: [10.1080/014423500750040627](https://doi.org/10.1080/014423500750040627).
- E. D. Black, "An introduction to Pound-Drever-Hall laser frequency stabilization," *American Journal of Physics* **69**, 79-87 (2001). DOI: [10.1119/1.1286663](https://doi.org/10.1119/1.1286663). Useful background for Fabry-Perot cavity response and frequency-to-cavity detuning measurements.

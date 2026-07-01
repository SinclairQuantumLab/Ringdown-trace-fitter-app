from __future__ import annotations

import math
import queue
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any

import numpy as np
import pyvisa
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from scipy.optimize import least_squares
from scipy.special import wofz
import tkinter as tk
from tkinter import messagebox, ttk


DEFAULT_RESOURCE = ""
DEFAULT_CHANNEL = "CHAN1"
DEFAULT_PERIOD_S = 0.5
DEFAULT_TIMEOUT_MS = 10000
DEFAULT_MAX_TREND_SHOTS = 200
DEFAULT_FIT_MODEL = "Dynamic reflection"
FADDEEVA_FIT_MODEL = "Faddeeva reflection"
DEFAULT_CHIRP_MHZ_PER_US = 24000.0
DEFAULT_REFLECTION_ETA_R = 0.375
SCOPE_X_DIVISIONS = 12
RIGOL_VERTICAL_DIVISIONS = 8.0
SCOPE_Y_DIVISIONS = int(RIGOL_VERTICAL_DIVISIONS)
MAX_FIT_POINTS = 2500
FADDEEVA_MAX_FIT_POINTS = 900


@dataclass(frozen=True)
class TimeUnit:
    label: str
    seconds: float


DEFAULT_TIME_UNIT = TimeUnit(label="ns", seconds=1e-9)


def choose_time_unit(reference_s: float) -> TimeUnit:
    reference_s = abs(reference_s)
    if reference_s >= 1.0:
        return TimeUnit("s", 1.0)
    if reference_s >= 1e-3:
        return TimeUnit("ms", 1e-3)
    if reference_s >= 1e-6:
        return TimeUnit("us", 1e-6)
    if reference_s >= 1e-9:
        return TimeUnit("ns", 1e-9)
    return TimeUnit("ps", 1e-12)


def format_time(value_s: float, unit: TimeUnit) -> str:
    return f"{value_s / unit.seconds:.3g} {unit.label}"


def time_to_unit(value_s: np.ndarray | float, unit: TimeUnit) -> np.ndarray | float:
    return value_s / unit.seconds


def format_axis_tick(value: float, _position: int | None = None) -> str:
    if abs(value) < 1e-9:
        value = 0.0
    rounded = round(value)
    if abs(value - rounded) < 1e-6:
        return str(int(rounded))
    return f"{value:.6g}"


def _resource_manager_for_backend(backend: str) -> pyvisa.ResourceManager:
    if backend == "Auto":
        return pyvisa.ResourceManager()
    return pyvisa.ResourceManager(backend)


def scan_visa_resources(backend: str) -> list[VisaResourceInfo]:
    rm = _resource_manager_for_backend(backend)
    resources: list[VisaResourceInfo] = []
    try:
        for resource in rm.list_resources():
            idn = ""
            instrument = None
            try:
                instrument = rm.open_resource(resource)
                instrument.timeout = 1200
                instrument.encoding = "latin1"
                instrument.write_termination = "\n"
                instrument.read_termination = "\n"
                idn = instrument.query("*IDN?").strip()
            except Exception:
                pass
            finally:
                if instrument is not None:
                    try:
                        instrument.close()
                    except Exception:
                        pass
            resources.append(VisaResourceInfo(resource=resource, idn=idn))
    finally:
        rm.close()

    def sort_key(info: VisaResourceInfo) -> tuple[int, int, str]:
        text = f"{info.resource} {info.idn}".upper()
        is_rigol = "RIGOL" in text
        is_usb = info.resource.upper().startswith("USB")
        return (0 if is_usb and is_rigol else 1 if is_usb else 2, 0 if is_rigol else 1, info.resource)

    return sorted(resources, key=sort_key)


@dataclass(frozen=True)
class WorkerConfig:
    resource: str
    channel: str
    backend: str
    timeout_ms: int
    period_s: float
    fit_model: str
    chirp_mhz_per_us: float
    fit_initial: "FitInitialGuess"


@dataclass(frozen=True)
class FitInitialGuess:
    center_u: float | None
    linewidth_u: float | None
    tau_s: float | None


@dataclass(frozen=True)
class VisaResourceInfo:
    resource: str
    idn: str


@dataclass(frozen=True)
class FitResult:
    fitted_voltage_v: np.ndarray
    tau_s: float
    linewidth_s: float
    resonance_time_s: float
    amplitude_v: float
    baseline_v: float
    coupling: float
    coupling_label: str
    rms_error_v: float
    success: bool
    message: str


@dataclass(frozen=True)
class PollResult:
    iteration: int
    captured_at: float
    elapsed_s: float
    period_s: float
    source: str
    scope_y_range_v: tuple[float, float] | None
    scope_x_range_s: tuple[float, float] | None
    time_unit: TimeUnit
    time_s: np.ndarray
    voltage_v: np.ndarray
    fit: FitResult | None
    fit_error: str | None


class SharedSettings:
    def __init__(self, initial: WorkerConfig) -> None:
        self._settings = initial
        self._lock = threading.Lock()

    def get(self) -> WorkerConfig:
        with self._lock:
            return self._settings

    def set(self, value: WorkerConfig) -> None:
        with self._lock:
            self._settings = value


def configure_scope(
    scope: Any,
    channel: str,
    timeout_ms: int,
) -> None:
    scope.timeout = timeout_ms
    scope.encoding = "latin1"
    scope.write_termination = "\n"
    scope.read_termination = "\n"
    scope.write(f":WAV:SOURCE {channel}")
    scope.write(":WAV:MODE NORM")
    scope.write(":WAV:FORM BYTE")


def _canonical_waveform_source(source: str) -> str:
    cleaned = source.strip().strip('"').upper()
    if cleaned.startswith("CHANNEL"):
        return "CHAN" + cleaned.removeprefix("CHANNEL")
    if cleaned.startswith("CHAN"):
        return "CHAN" + cleaned.removeprefix("CHAN").removeprefix("NEL")
    return cleaned


def _read_waveform_source(scope: Any) -> str:
    return scope.query(":WAV:SOURCE?").strip().strip('"')


def _verify_waveform_source(scope: Any, channel: str) -> str:
    actual = _read_waveform_source(scope)
    if _canonical_waveform_source(actual) != _canonical_waveform_source(channel):
        raise RuntimeError(
            f"Rigol waveform source mismatch: requested {channel}, scope reports {actual}."
        )
    return actual


def _query_float(scope: Any, command: str, default: float = 0.0) -> float:
    try:
        return float(scope.query(command).strip())
    except Exception:
        return default


def _query_scope_y_range(scope: Any, channel: str) -> tuple[float, float] | None:
    try:
        scale_v = float(scope.query(f":{channel}:SCAL?").strip())
        offset_v = float(scope.query(f":{channel}:OFFS?").strip())
    except Exception:
        return None
    half_span_v = scale_v * RIGOL_VERTICAL_DIVISIONS / 2.0
    center_v = -offset_v
    return center_v - half_span_v, center_v + half_span_v


def capture_rigol_trace(
    scope: Any,
    channel: str,
) -> tuple[
    np.ndarray,
    np.ndarray,
    str,
    tuple[float, float] | None,
    tuple[float, float] | None,
    TimeUnit,
]:
    scope.write(f":WAV:SOURCE {channel}")
    source = _verify_waveform_source(scope, channel)
    scope_y_range_v = _query_scope_y_range(scope, channel)
    scope.write(":WAV:MODE NORM")
    scope.write(":WAV:FORM BYTE")

    preamble = scope.query(":WAV:PRE?").strip().split(",")
    if len(preamble) < 10:
        raise RuntimeError(f"Unexpected Rigol waveform preamble: {preamble!r}")

    points = int(float(preamble[2]))
    xinc = float(preamble[4])
    xorig = float(preamble[5])
    xref = float(preamble[6])
    yinc = float(preamble[7])
    yorig = float(preamble[8])
    yref = float(preamble[9])
    trigger_offset_s = _query_float(scope, ":TIM:MAIN:OFFS?", default=0.0)
    trace_span_s = max(abs(float(points) * xinc), np.finfo(float).eps)
    time_scale_s = _query_float(scope, ":TIM:MAIN:SCAL?", default=trace_span_s / SCOPE_X_DIVISIONS)
    scope_x_range_s = (
        -time_scale_s * SCOPE_X_DIVISIONS / 2.0,
        time_scale_s * SCOPE_X_DIVISIONS / 2.0,
    )
    time_unit = choose_time_unit(time_scale_s)

    scope.write(":WAV:STAR 1")
    scope.write(f":WAV:STOP {points}")

    raw = scope.query_binary_values(":WAV:DATA?", datatype="B", container=np.array)
    raw = raw.astype(np.float64, copy=False)

    time_s = (np.arange(len(raw), dtype=np.float64) - xref) * xinc + xorig - trigger_offset_s
    voltage_v = (raw - yorig - yref) * yinc
    return time_s, voltage_v, source, scope_y_range_v, scope_x_range_s, time_unit


def _dynamic_cavity_field(
    scan_u: np.ndarray,
    center_u: float,
    linewidth_u: float,
    tau_u: float,
) -> np.ndarray:
    linewidth_u = max(float(linewidth_u), np.finfo(float).eps)
    tau_u = max(float(tau_u), np.finfo(float).eps)

    detuning = (scan_u - center_u) / linewidth_u
    field = np.empty(scan_u.shape, dtype=np.complex128)
    field[0] = 1.0 / (1.0 - 1j * detuning[0])

    min_step = max(float(np.median(np.diff(scan_u))), np.finfo(float).eps)
    for idx in range(1, len(scan_u)):
        step = max(float(scan_u[idx] - scan_u[idx - 1]), min_step)
        midpoint_detuning = 0.5 * float(detuning[idx] + detuning[idx - 1])
        decay = 1.0 - 1j * midpoint_detuning
        steady_state = 1.0 / decay
        scaled_step = min(step / (2.0 * tau_u), 700.0)
        alpha = np.exp(-decay * scaled_step)
        field[idx] = steady_state + (field[idx - 1] - steady_state) * alpha

    return field


def _reflected_cavity_feature(
    scan_u: np.ndarray,
    center_u: float,
    linewidth_u: float,
    tau_u: float,
    coupling: float,
) -> np.ndarray:
    field = _dynamic_cavity_field(scan_u, center_u, linewidth_u, tau_u)
    reflected_power = np.square(np.abs(1.0 - coupling * field))
    feature = reflected_power - 1.0

    peak = float(np.max(np.abs(feature)))
    if peak > 0.0:
        feature = feature / peak
    return feature


def _scanned_ringdown_model(scan_u: np.ndarray, params: np.ndarray) -> np.ndarray:
    baseline_v, slope_v_per_span, amplitude_v, center_u, linewidth_u, tau_u, coupling = params
    detuning_u = scan_u - center_u

    feature = _reflected_cavity_feature(scan_u, center_u, linewidth_u, tau_u, coupling)

    return baseline_v + slope_v_per_span * detuning_u + amplitude_v * feature


def _estimate_linear_fit_terms(
    scan_u: np.ndarray,
    voltage_v: np.ndarray,
    center_u: float,
    linewidth_u: float,
    tau_u: float,
    coupling: float,
) -> tuple[float, float, float]:
    feature = _reflected_cavity_feature(scan_u, center_u, linewidth_u, tau_u, coupling)
    design = np.column_stack((np.ones_like(scan_u), scan_u - center_u, feature))
    try:
        baseline_v, slope_v_per_span, amplitude_v = np.linalg.lstsq(design, voltage_v, rcond=None)[0]
    except np.linalg.LinAlgError:
        baseline_v = float(np.median(voltage_v))
        slope_v_per_span = 0.0
        amplitude_v = float(np.ptp(voltage_v))
    return float(baseline_v), float(slope_v_per_span), float(amplitude_v)


def _faddeeva_reflected_ringdown_model(
    time_us: np.ndarray,
    alpha_mhz_per_us: float,
    kappa_mhz: float,
    center_us: float,
    eta_tot: float,
    eta_r: float,
    offset_v: float,
    scale_v: float,
) -> np.ndarray:
    alpha_mhz_per_us = max(float(alpha_mhz_per_us), np.finfo(float).eps)
    kappa_mhz = max(float(kappa_mhz), np.finfo(float).eps)
    eta_r = max(float(eta_r), 0.0)

    tau = kappa_mhz * (time_us - center_us)
    xi = max(alpha_mhz_per_us / (kappa_mhz * kappa_mhz), np.finfo(float).eps)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        z = (1.0 + 1.0j) * 0.5 * math.sqrt(xi) * (-tau + 1.0j / (2.0 * xi))
        field = 0.5 * math.sqrt(math.pi / (2.0 * xi)) * np.exp(1.0j * math.pi / 4.0) * wofz(z)
        reflected_power = np.square(np.abs(math.sqrt(eta_r) - 2.0 * eta_tot * field))

    return offset_v + scale_v * reflected_power


def _estimate_faddeeva_linear_terms(
    time_us: np.ndarray,
    voltage_v: np.ndarray,
    alpha_mhz_per_us: float,
    kappa_mhz: float,
    center_us: float,
    eta_tot: float,
    eta_r: float,
) -> tuple[float, float]:
    reflected_power = _faddeeva_reflected_ringdown_model(
        time_us,
        alpha_mhz_per_us,
        kappa_mhz,
        center_us,
        eta_tot,
        eta_r,
        0.0,
        1.0,
    )
    design = np.column_stack((np.ones_like(time_us), reflected_power))
    try:
        offset_v, scale_v = np.linalg.lstsq(design, voltage_v, rcond=None)[0]
    except np.linalg.LinAlgError:
        scale_v = float(np.ptp(voltage_v))
        offset_v = float(np.median(voltage_v) - scale_v * np.median(reflected_power))
    return float(offset_v), float(scale_v)


def _estimate_half_width_u(scan_u: np.ndarray, voltage_v: np.ndarray, baseline_v: float) -> float:
    centered = voltage_v - baseline_v
    peak_idx = int(np.argmax(np.abs(centered)))
    peak = centered[peak_idx]
    if peak == 0.0:
        return 0.03

    signed = centered if peak > 0 else -centered
    half_height = abs(peak) * 0.5

    left = peak_idx
    while left > 0 and signed[left] > half_height:
        left -= 1

    right = peak_idx
    while right < len(scan_u) - 1 and signed[right] > half_height:
        right += 1

    width_u = max((scan_u[right] - scan_u[left]) * 0.5, 0.01)
    return min(width_u, 0.5)


def fit_scanned_ringdown(
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    initial_guess: FitInitialGuess | None = None,
) -> FitResult:
    finite = np.isfinite(time_s) & np.isfinite(voltage_v)
    time_s = np.asarray(time_s[finite], dtype=np.float64)
    voltage_v = np.asarray(voltage_v[finite], dtype=np.float64)
    if len(time_s) < 12:
        raise RuntimeError("Need at least 12 finite points to fit a ringdown trace.")

    order = np.argsort(time_s)
    time_s = time_s[order]
    voltage_v = voltage_v[order]

    span_s = float(time_s[-1] - time_s[0])
    if span_s <= 0.0:
        raise RuntimeError("Trace time axis has zero span.")

    scan_u_full = (time_s - time_s[0]) / span_s
    stride = max(1, int(math.ceil(len(time_s) / MAX_FIT_POINTS)))
    scan_u = scan_u_full[::stride]
    fit_voltage = voltage_v[::stride]

    edge_count = max(3, len(scan_u) // 10)
    edge_u = np.concatenate((scan_u[:edge_count], scan_u[-edge_count:]))
    edge_v = np.concatenate((fit_voltage[:edge_count], fit_voltage[-edge_count:]))

    signal_span_v = float(np.ptp(fit_voltage))
    signal_scale_v = max(signal_span_v, float(np.std(fit_voltage)), 1e-9)

    try:
        slope_guess, intercept_guess = np.polyfit(edge_u, edge_v, 1)
    except np.linalg.LinAlgError:
        slope_guess = 0.0
        intercept_guess = float(np.median(edge_v))

    edge_baseline = float(np.median(edge_v))
    center_idx = int(np.argmax(np.abs(fit_voltage - edge_baseline)))
    center_u_guess = float(scan_u[center_idx])
    baseline_guess = float(intercept_guess + slope_guess * center_u_guess)
    amplitude_guess = float(fit_voltage[center_idx] - baseline_guess)
    if abs(amplitude_guess) < signal_scale_v * 1e-3:
        amplitude_guess = signal_scale_v

    linewidth_guess_u = _estimate_half_width_u(scan_u, fit_voltage, baseline_guess)
    tau_guess_u = min(max(linewidth_guess_u, 0.005), 0.5)

    if initial_guess is not None:
        if initial_guess.center_u is not None:
            center_u_guess = initial_guess.center_u
        if initial_guess.linewidth_u is not None:
            linewidth_guess_u = initial_guess.linewidth_u
        if initial_guess.tau_s is not None:
            tau_guess_u = initial_guess.tau_s / span_s

    min_step_u = max(float(np.median(np.diff(scan_u))), np.finfo(float).eps)
    lower = np.array(
        [
            baseline_guess - 5.0 * signal_scale_v,
            -20.0 * signal_scale_v,
            -20.0 * signal_scale_v,
            0.0,
            2.0 * min_step_u,
            2.0 * min_step_u,
            0.1,
        ],
        dtype=np.float64,
    )
    upper = np.array(
        [
            baseline_guess + 5.0 * signal_scale_v,
            20.0 * signal_scale_v,
            20.0 * signal_scale_v,
            1.0,
            2.0,
            5.0,
            2.5,
        ],
        dtype=np.float64,
    )

    noise_v = float(np.median(np.abs(fit_voltage - np.median(fit_voltage))) * 1.4826)
    noise_v = max(noise_v, signal_scale_v * 0.01, 1e-12)

    def residual(params: np.ndarray) -> np.ndarray:
        return (_scanned_ringdown_model(scan_u, params) - fit_voltage) / noise_v

    def make_initial(
        center_u: float,
        linewidth_u: float,
        tau_u: float,
        coupling: float,
    ) -> np.ndarray:
        center_u = float(np.clip(center_u, lower[3] + 1e-12, upper[3] - 1e-12))
        linewidth_u = float(np.clip(linewidth_u, lower[4] + 1e-12, upper[4] - 1e-12))
        tau_u = float(np.clip(tau_u, lower[5] + 1e-12, upper[5] - 1e-12))
        coupling = float(np.clip(coupling, lower[6] + 1e-12, upper[6] - 1e-12))
        baseline_v, slope_v_per_span, amplitude_v = _estimate_linear_fit_terms(
            scan_u,
            fit_voltage,
            center_u,
            linewidth_u,
            tau_u,
            coupling,
        )
        if abs(amplitude_v) < signal_scale_v * 1e-3:
            amplitude_v = amplitude_guess
        initial = np.array(
            [
                baseline_v,
                slope_v_per_span,
                amplitude_v,
                center_u,
                linewidth_u,
                tau_u,
                coupling,
            ],
            dtype=np.float64,
        )
        return np.clip(initial, lower + 1e-12, upper - 1e-12)

    initial_candidates = [
        make_initial(center_u_guess, linewidth_guess_u, tau_guess_u, 1.0),
        make_initial(center_u_guess, linewidth_guess_u, tau_guess_u * 0.5, 0.8),
        make_initial(center_u_guess, linewidth_guess_u, tau_guess_u * 2.0, 1.2),
        make_initial(center_u_guess, linewidth_guess_u * 0.5, tau_guess_u, 1.0),
        make_initial(center_u_guess, linewidth_guess_u * 2.0, tau_guess_u, 1.0),
    ]

    result = None
    best_cost = math.inf
    seen: set[tuple[float, ...]] = set()
    for initial in initial_candidates:
        key = tuple(round(float(value), 12) for value in initial)
        if key in seen:
            continue
        seen.add(key)
        candidate = least_squares(
            residual,
            initial,
            bounds=(lower, upper),
            loss="soft_l1",
            f_scale=1.0,
            max_nfev=350,
        )
        if candidate.cost < best_cost:
            result = candidate
            best_cost = float(candidate.cost)

    if result is None:
        raise RuntimeError("Fit did not run.")

    fitted_full = _scanned_ringdown_model(scan_u_full, result.x)
    rms_error_v = float(np.sqrt(np.mean(np.square(fitted_full - voltage_v))))
    baseline_v, _, amplitude_v, center_u, linewidth_u, tau_u, coupling = result.x

    return FitResult(
        fitted_voltage_v=fitted_full,
        tau_s=float(tau_u * span_s),
        linewidth_s=float(linewidth_u * span_s),
        resonance_time_s=float(time_s[0] + center_u * span_s),
        amplitude_v=float(amplitude_v),
        baseline_v=float(baseline_v),
        coupling=float(coupling),
        coupling_label="q",
        rms_error_v=rms_error_v,
        success=bool(result.success),
        message=str(result.message),
    )


def fit_faddeeva_reflected_ringdown(
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    initial_guess: FitInitialGuess | None = None,
    chirp_mhz_per_us: float = DEFAULT_CHIRP_MHZ_PER_US,
    eta_r: float = DEFAULT_REFLECTION_ETA_R,
) -> FitResult:
    finite = np.isfinite(time_s) & np.isfinite(voltage_v)
    time_s = np.asarray(time_s[finite], dtype=np.float64)
    voltage_v = np.asarray(voltage_v[finite], dtype=np.float64)
    if len(time_s) < 12:
        raise RuntimeError("Need at least 12 finite points to fit a ringdown trace.")

    order = np.argsort(time_s)
    time_s = time_s[order]
    voltage_v = voltage_v[order]
    span_s = float(time_s[-1] - time_s[0])
    if span_s <= 0.0:
        raise RuntimeError("Trace time axis has zero span.")

    stride = max(1, int(math.ceil(len(time_s) / FADDEEVA_MAX_FIT_POINTS)))
    fit_time_s = time_s[::stride]
    fit_voltage = voltage_v[::stride]
    time_us = fit_time_s * 1e6
    time_us_full = time_s * 1e6
    span_us = max(float(time_us[-1] - time_us[0]), np.finfo(float).eps)

    edge_count = max(3, len(time_us) // 10)
    edge_v = np.concatenate((fit_voltage[:edge_count], fit_voltage[-edge_count:]))
    edge_baseline = float(np.median(edge_v))
    signal_span_v = float(np.ptp(fit_voltage))
    signal_scale_v = max(signal_span_v, float(np.std(fit_voltage)), 1e-9)

    center_us_guess = float(time_us[int(np.argmin(fit_voltage))])
    if initial_guess is not None and initial_guess.center_u is not None:
        center_us_guess = float(time_us[0] + initial_guess.center_u * span_us)

    linewidth_guess_u = _estimate_half_width_u(
        (fit_time_s - fit_time_s[0]) / span_s,
        fit_voltage,
        edge_baseline,
    )
    tau_guess_s = max(linewidth_guess_u * span_s, 1e-12)
    if initial_guess is not None and initial_guess.tau_s is not None:
        tau_guess_s = initial_guess.tau_s
    kappa_guess_mhz = 1.0 / max(tau_guess_s * 1e6, np.finfo(float).eps)

    min_step_us = max(float(np.median(np.diff(time_us))), np.finfo(float).eps)
    kappa_lower = max(1e-6, 1.0 / (span_us * 1e5))
    kappa_upper = max(1e3, 20.0 / min_step_us)
    center_pad_us = 0.1 * span_us
    lower = np.array(
        [
            kappa_lower,
            float(time_us[0] - center_pad_us),
            0.001,
            edge_baseline - 5.0 * signal_scale_v,
            -20.0 * signal_scale_v,
        ],
        dtype=np.float64,
    )
    upper = np.array(
        [
            kappa_upper,
            float(time_us[-1] + center_pad_us),
            1.5,
            edge_baseline + 5.0 * signal_scale_v,
            20.0 * signal_scale_v,
        ],
        dtype=np.float64,
    )

    noise_v = float(np.median(np.abs(fit_voltage - np.median(fit_voltage))) * 1.4826)
    noise_v = max(noise_v, signal_scale_v * 0.01, 1e-12)

    def make_initial(kappa_mhz: float, center_us: float, eta_tot: float) -> np.ndarray:
        kappa_mhz = float(np.clip(kappa_mhz, lower[0] + 1e-12, upper[0] - 1e-12))
        center_us = float(np.clip(center_us, lower[1] + 1e-12, upper[1] - 1e-12))
        eta_tot = float(np.clip(eta_tot, lower[2] + 1e-12, upper[2] - 1e-12))
        offset_v, scale_v = _estimate_faddeeva_linear_terms(
            time_us,
            fit_voltage,
            chirp_mhz_per_us,
            kappa_mhz,
            center_us,
            eta_tot,
            eta_r,
        )
        initial = np.array([kappa_mhz, center_us, eta_tot, offset_v, scale_v], dtype=np.float64)
        return np.clip(initial, lower + 1e-12, upper - 1e-12)

    center_candidates = [center_us_guess]
    kappa_candidates = [
        kappa_guess_mhz,
        kappa_guess_mhz * 0.5,
        kappa_guess_mhz * 2.0,
        10.0,
        100.0,
    ]
    eta_candidates = [0.35, 0.8]
    initial_candidates = [
        make_initial(kappa_mhz, center_us, eta_tot)
        for center_us in center_candidates
        for kappa_mhz in kappa_candidates
        for eta_tot in eta_candidates
    ]

    def residual(params: np.ndarray) -> np.ndarray:
        model = _faddeeva_reflected_ringdown_model(
            time_us,
            chirp_mhz_per_us,
            params[0],
            params[1],
            params[2],
            eta_r,
            params[3],
            params[4],
        )
        model = np.nan_to_num(model, nan=1e12, posinf=1e12, neginf=-1e12)
        return (model - fit_voltage) / noise_v

    result = None
    best_cost = math.inf
    seen: set[tuple[float, ...]] = set()
    for initial in initial_candidates:
        key = tuple(round(float(value), 10) for value in initial)
        if key in seen:
            continue
        seen.add(key)
        candidate = least_squares(
            residual,
            initial,
            bounds=(lower, upper),
            loss="soft_l1",
            f_scale=1.0,
            max_nfev=180,
        )
        if candidate.cost < best_cost:
            result = candidate
            best_cost = float(candidate.cost)

    if result is None:
        raise RuntimeError("Fit did not run.")

    kappa_mhz, center_us, eta_tot, offset_v, scale_v = result.x
    fitted_full = _faddeeva_reflected_ringdown_model(
        time_us_full,
        chirp_mhz_per_us,
        kappa_mhz,
        center_us,
        eta_tot,
        eta_r,
        offset_v,
        scale_v,
    )
    fitted_full = np.nan_to_num(fitted_full, nan=np.nanmedian(voltage_v))
    rms_error_v = float(np.sqrt(np.mean(np.square(fitted_full - voltage_v))))
    tau_s = float(1e-6 / max(kappa_mhz, np.finfo(float).eps))
    linewidth_s = float((kappa_mhz / (2.0 * math.pi * chirp_mhz_per_us)) * 1e-6)

    return FitResult(
        fitted_voltage_v=fitted_full,
        tau_s=tau_s,
        linewidth_s=linewidth_s,
        resonance_time_s=float(center_us * 1e-6),
        amplitude_v=float(scale_v),
        baseline_v=float(offset_v),
        coupling=float(eta_tot),
        coupling_label="eta",
        rms_error_v=rms_error_v,
        success=bool(result.success),
        message=str(result.message),
    )


def fit_ringdown_trace(
    time_s: np.ndarray,
    voltage_v: np.ndarray,
    initial_guess: FitInitialGuess | None,
    fit_model: str,
    chirp_mhz_per_us: float,
) -> FitResult:
    if fit_model == FADDEEVA_FIT_MODEL:
        return fit_faddeeva_reflected_ringdown(
            time_s,
            voltage_v,
            initial_guess=initial_guess,
            chirp_mhz_per_us=chirp_mhz_per_us,
        )
    return fit_scanned_ringdown(time_s, voltage_v, initial_guess)


def poll_worker(
    settings: SharedSettings,
    outbox: queue.Queue[tuple[str, Any]],
    stop_event: threading.Event,
) -> None:
    rm = None
    scope = None
    active_key: tuple[str, str] | None = None
    iteration = 0

    def close_current_scope() -> None:
        nonlocal rm, scope, active_key
        if scope is not None:
            try:
                scope.close()
            except Exception:
                pass
        if rm is not None:
            try:
                rm.close()
            except Exception:
                pass
        rm = None
        scope = None
        active_key = None

    try:
        while not stop_event.is_set():
            config = settings.get()
            key = (config.backend, config.resource)
            if scope is None or active_key != key:
                close_current_scope()
                rm = _resource_manager_for_backend(config.backend)
                scope = rm.open_resource(config.resource)
                active_key = key
                idn = scope.query("*IDN?").strip()
                outbox.put(("status", f"Connected to {idn}"))

            iteration += 1
            capture_started = time.monotonic()
            configure_scope(scope, config.channel, config.timeout_ms)
            time_s, voltage_v, source, scope_y_range_v, scope_x_range_s, time_unit = capture_rigol_trace(
                scope,
                config.channel,
            )

            fit = None
            fit_error = None
            try:
                fit = fit_ringdown_trace(
                    time_s,
                    voltage_v,
                    config.fit_initial,
                    config.fit_model,
                    config.chirp_mhz_per_us,
                )
            except Exception as exc:  # noqa: BLE001
                fit_error = str(exc)

            elapsed_s = time.monotonic() - capture_started
            cycle_period_s = settings.get().period_s
            outbox.put(
                (
                    "trace",
                    PollResult(
                        iteration=iteration,
                        captured_at=time.time(),
                        elapsed_s=elapsed_s,
                        period_s=cycle_period_s,
                        source=source,
                        scope_y_range_v=scope_y_range_v,
                        scope_x_range_s=scope_x_range_s,
                        time_unit=time_unit,
                        time_s=time_s,
                        voltage_v=voltage_v,
                        fit=fit,
                        fit_error=fit_error,
                    ),
                )
            )

            while not stop_event.is_set():
                remaining_s = capture_started + settings.get().period_s - time.monotonic()
                if remaining_s <= 0.0:
                    break
                stop_event.wait(min(remaining_s, 0.25))

    except Exception:  # noqa: BLE001
        outbox.put(("error", traceback.format_exc()))
    finally:
        close_current_scope()
        outbox.put(("stopped", None))


class RingdownApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Rigol Fabry-Perot Ringdown")
        self.geometry("1120x760")
        self.minsize(900, 600)

        self.resource_var = tk.StringVar(value=DEFAULT_RESOURCE)
        self.channel_var = tk.StringVar(value=DEFAULT_CHANNEL)
        self.backend_var = tk.StringVar(value="Auto")
        self.period_var = tk.StringVar(value=f"{DEFAULT_PERIOD_S:g}")
        self.timeout_var = tk.StringVar(value=str(DEFAULT_TIMEOUT_MS))
        self.fit_model_var = tk.StringVar(value=DEFAULT_FIT_MODEL)
        self.chirp_var = tk.StringVar(value=f"{DEFAULT_CHIRP_MHZ_PER_US:g}")
        self.init_tau_var = tk.StringVar(value="")
        self.init_center_var = tk.StringVar(value="")
        self.init_width_var = tk.StringVar(value="")
        self.trace_y_mode_var = tk.StringVar(value="auto")
        self.trace_y_min_var = tk.StringVar(value="")
        self.trace_y_max_var = tk.StringVar(value="")
        self.trend_y_mode_var = tk.StringVar(value="auto")
        self.trend_y_min_var = tk.StringVar(value="")
        self.trend_y_max_var = tk.StringVar(value="")
        self.max_trend_shots_var = tk.StringVar(value=str(DEFAULT_MAX_TREND_SHOTS))
        self.status_var = tk.StringVar(value="Idle")
        self.tau0_label_var = tk.StringVar(value=f"tau0 ({DEFAULT_TIME_UNIT.label})")
        self.trend_y_label_var = tk.StringVar(value=f"y range ({DEFAULT_TIME_UNIT.label})")

        self.live_settings: SharedSettings | None = None
        self.current_time_unit = DEFAULT_TIME_UNIT
        self.outbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event: threading.Event | None = None
        self.worker_thread: threading.Thread | None = None
        self.scan_thread: threading.Thread | None = None
        self.resource_options: dict[str, str] = {}
        self.current_scope_y_range_v: tuple[float, float] | None = None
        self.trace_y_range_entries: list[ttk.Entry] = []
        self.trend_y_range_entries: list[ttk.Entry] = []
        self.tau_shots: list[int] = []
        self.tau_values_s: list[float] = []

        self._build_ui()
        self.after(150, self._scan_resources)
        self.after(100, self._drain_outbox)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        style = ttk.Style(self)
        style.configure("Group.TLabelframe.Label", font=("", 10, "bold"))

        controls = ttk.Frame(self, padding=(12, 10, 12, 8))
        controls.grid(row=0, column=0, sticky="ew")
        controls.columnconfigure(1, weight=1)

        ttk.Label(controls, text="VISA resource").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.resource_combo = ttk.Combobox(
            controls,
            textvariable=self.resource_var,
            values=(),
            state="normal",
        )
        self.resource_combo.grid(row=0, column=1, sticky="ew")
        self.scan_button = ttk.Button(controls, text="Scan", command=self._scan_resources)
        self.scan_button.grid(row=0, column=2, sticky="w", padx=(8, 0))

        self.run_toggle_button = tk.Button(
            controls,
            command=self._toggle_acquisition,
            width=13,
            height=4,
            font=("", 13, "bold"),
            relief="raised",
            borderwidth=3,
        )
        self.run_toggle_button.grid(row=1, column=0, sticky="nsew", padx=(0, 12), pady=(8, 0))
        self._set_acquisition_button("idle")

        groups = ttk.Frame(controls)
        groups.grid(row=1, column=1, columnspan=2, sticky="w", pady=(8, 0))

        acquisition_group = ttk.LabelFrame(groups, text="Acquisition", style="Group.TLabelframe", padding=(8, 6))
        acquisition_group.grid(row=0, column=0, sticky="nw", padx=(0, 8))

        ttk.Label(acquisition_group, text="Poll period (s)").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(
            acquisition_group,
            from_=0.1,
            to=86400.0,
            increment=0.1,
            format="%.1f",
            textvariable=self.period_var,
            width=8,
        ).grid(row=0, column=1, sticky="w", padx=(4, 10))
        ttk.Label(acquisition_group, text="Timeout (ms)").grid(row=0, column=2, sticky="w")
        ttk.Entry(acquisition_group, textvariable=self.timeout_var, width=8).grid(
            row=0, column=3, sticky="w", padx=(4, 0)
        )
        ttk.Label(acquisition_group, text="Channel").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(
            acquisition_group,
            textvariable=self.channel_var,
            values=("CHAN1", "CHAN2", "CHAN3", "CHAN4"),
            width=7,
            state="normal",
        ).grid(row=1, column=1, sticky="w", padx=(4, 10), pady=(6, 0))
        ttk.Label(acquisition_group, text="Backend").grid(row=1, column=2, sticky="w", pady=(6, 0))
        ttk.Combobox(
            acquisition_group,
            textvariable=self.backend_var,
            values=("Auto", "@py"),
            width=7,
            state="readonly",
        ).grid(row=1, column=3, sticky="w", padx=(4, 0), pady=(6, 0))

        trace_group = ttk.LabelFrame(groups, text="Trace", style="Group.TLabelframe", padding=(8, 6))
        trace_group.grid(row=0, column=1, sticky="nw", padx=(0, 8))

        ttk.Label(trace_group, text="y range (V)").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            trace_group,
            text="Auto",
            variable=self.trace_y_mode_var,
            value="auto",
            command=self._on_y_range_controls_changed,
        ).grid(row=0, column=1, sticky="w", padx=(6, 0))
        ttk.Radiobutton(
            trace_group,
            text="Fixed",
            variable=self.trace_y_mode_var,
            value="fixed",
            command=self._on_y_range_controls_changed,
        ).grid(row=0, column=2, sticky="w", padx=(6, 0))
        ttk.Label(trace_group, text="min").grid(row=1, column=0, sticky="w", pady=(4, 0))
        trace_min_entry = ttk.Entry(trace_group, textvariable=self.trace_y_min_var, width=8)
        trace_min_entry.grid(row=1, column=1, sticky="w", padx=(4, 8), pady=(4, 0))
        ttk.Label(trace_group, text="max").grid(row=1, column=2, sticky="w", pady=(4, 0))
        trace_max_entry = ttk.Entry(trace_group, textvariable=self.trace_y_max_var, width=8)
        trace_max_entry.grid(row=1, column=3, sticky="w", padx=(4, 0), pady=(4, 0))
        self.trace_y_range_entries = [trace_min_entry, trace_max_entry]

        ttk.Separator(trace_group, orient=tk.HORIZONTAL).grid(
            row=2,
            column=0,
            columnspan=4,
            sticky="ew",
            pady=(7, 5),
        )
        ttk.Label(trace_group, text="Model").grid(row=3, column=0, sticky="w")
        ttk.Combobox(
            trace_group,
            textvariable=self.fit_model_var,
            values=(DEFAULT_FIT_MODEL, FADDEEVA_FIT_MODEL),
            width=18,
            state="readonly",
        ).grid(row=3, column=1, columnspan=3, sticky="w", padx=(4, 0))

        ttk.Label(trace_group, textvariable=self.tau0_label_var).grid(row=4, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(trace_group, textvariable=self.init_tau_var, width=9).grid(
            row=4, column=1, sticky="w", padx=(4, 8), pady=(6, 0)
        )
        ttk.Label(trace_group, text="alpha").grid(row=4, column=2, sticky="w", pady=(6, 0))
        ttk.Entry(trace_group, textvariable=self.chirp_var, width=9).grid(
            row=4, column=3, sticky="w", padx=(4, 0), pady=(6, 0)
        )
        ttk.Label(trace_group, text="u0").grid(row=5, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(trace_group, textvariable=self.init_center_var, width=9).grid(
            row=5, column=1, sticky="w", padx=(4, 8), pady=(6, 0)
        )
        ttk.Label(trace_group, text="w").grid(row=5, column=2, sticky="w", pady=(6, 0))
        ttk.Entry(trace_group, textvariable=self.init_width_var, width=9).grid(
            row=5, column=3, sticky="w", padx=(4, 0), pady=(6, 0)
        )

        trend_group = ttk.LabelFrame(groups, text="Trend", style="Group.TLabelframe", padding=(8, 6))
        trend_group.grid(row=0, column=2, sticky="nw")
        ttk.Label(trend_group, textvariable=self.trend_y_label_var).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            trend_group,
            text="Auto",
            variable=self.trend_y_mode_var,
            value="auto",
            command=self._on_y_range_controls_changed,
        ).grid(row=0, column=1, sticky="w", padx=(6, 0))
        ttk.Radiobutton(
            trend_group,
            text="Fixed",
            variable=self.trend_y_mode_var,
            value="fixed",
            command=self._on_y_range_controls_changed,
        ).grid(row=0, column=2, sticky="w", padx=(6, 0))
        ttk.Label(trend_group, text="min").grid(row=1, column=0, sticky="w", pady=(4, 0))
        trend_min_entry = ttk.Entry(trend_group, textvariable=self.trend_y_min_var, width=8)
        trend_min_entry.grid(row=1, column=1, sticky="w", padx=(4, 8), pady=(4, 0))
        ttk.Label(trend_group, text="max").grid(row=1, column=2, sticky="w", pady=(4, 0))
        trend_max_entry = ttk.Entry(trend_group, textvariable=self.trend_y_max_var, width=8)
        trend_max_entry.grid(row=1, column=3, sticky="w", padx=(4, 0), pady=(4, 0))
        self.trend_y_range_entries = [trend_min_entry, trend_max_entry]

        ttk.Label(trend_group, text="max shots").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(trend_group, textvariable=self.max_trend_shots_var, width=7).grid(
            row=2, column=1, sticky="w", padx=(4, 0), pady=(6, 0)
        )

        plot_frame = ttk.Frame(self, padding=(12, 4, 12, 4))
        plot_frame.grid(row=1, column=0, sticky="nsew")
        plot_frame.columnconfigure(0, weight=1)
        plot_frame.rowconfigure(0, weight=1)

        self.figure = Figure(figsize=(10, 6), dpi=100)
        grid = self.figure.add_gridspec(
            2,
            3,
            width_ratios=(1.25, 1.25, 1.0),
            height_ratios=(1.0, 1.0),
        )
        self.trace_ax = self.figure.add_subplot(grid[0, 0:2])
        self.tau_ax = self.figure.add_subplot(grid[0, 2])
        self.trend_ax = self.figure.add_subplot(grid[1, 0:3])

        self.trace_ax.set_title("Trace and fit")
        self.trace_ax.set_xlabel(f"Time from trigger ({self.current_time_unit.label})")
        self.trace_ax.set_ylabel("Voltage (V)")
        self.trace_ax.grid(True, alpha=0.25)
        (self.trace_line,) = self.trace_ax.plot([], [], color="#1f77b4", linewidth=1.1, label="Trace")
        (self.fit_line,) = self.trace_ax.plot([], [], color="#d62728", linewidth=1.8, label="Fit")
        self.fit_line.set_visible(False)
        self.trace_ax.legend(loc="best")

        self.tau_ax.set_xticks([])
        self.tau_ax.set_yticks([])
        self.tau_ax.set_title("Ringdown time")
        self.tau_number_text = self.tau_ax.text(
            0.5,
            0.58,
            "--",
            transform=self.tau_ax.transAxes,
            ha="center",
            va="center",
            fontsize=34,
            fontweight="bold",
        )
        self.fit_detail_text = self.tau_ax.text(
            0.5,
            0.28,
            "Fit: --",
            transform=self.tau_ax.transAxes,
            ha="center",
            va="center",
            fontsize=9,
            color="#444444",
            wrap=True,
        )

        self.trend_ax.set_title("Ringdown trend")
        self.trend_ax.set_xlabel("Shot")
        self.trend_ax.set_ylabel(f"Tau ({self.current_time_unit.label})")
        self.trend_ax.grid(True, alpha=0.25)
        (self.trend_line,) = self.trend_ax.plot(
            [],
            [],
            color="#2ca02c",
            marker="o",
            markersize=4,
            linewidth=1.4,
        )
        self.trend_ax.set_xlim(0.5, 1.5)
        self.trend_ax.set_ylim(0.0, 1.0)
        self.figure.subplots_adjust(left=0.075, right=0.975, top=0.93, bottom=0.09, wspace=0.32, hspace=0.52)

        self.canvas = FigureCanvasTkAgg(self.figure, master=plot_frame)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        toolbar = NavigationToolbar2Tk(self.canvas, plot_frame, pack_toolbar=False)
        toolbar.update()
        toolbar.grid(row=1, column=0, sticky="ew")

        status = ttk.Frame(self, padding=(12, 4, 12, 10))
        status.grid(row=2, column=0, sticky="ew")
        status.columnconfigure(0, weight=1)
        ttk.Label(status, textvariable=self.status_var, width=150).grid(row=0, column=0, sticky="w")

        for variable in (
            self.trace_y_mode_var,
            self.trace_y_min_var,
            self.trace_y_max_var,
            self.trend_y_mode_var,
            self.trend_y_min_var,
            self.trend_y_max_var,
        ):
            variable.trace_add("write", self._on_y_range_controls_changed)
        self._set_y_range_entry_states()

    def _parse_period(self, show_error: bool = False) -> float | None:
        try:
            value = float(self.period_var.get())
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError
        except ValueError:
            if show_error:
                messagebox.showerror("Invalid period", "Period must be a positive number of seconds.")
            return None
        return value

    def _parse_timeout(self, show_error: bool = True) -> int | None:
        try:
            value = int(float(self.timeout_var.get()))
            if value <= 0:
                raise ValueError
        except ValueError:
            if show_error:
                messagebox.showerror("Invalid timeout", "Timeout must be a positive number of milliseconds.")
            return None
        return value

    def _parse_optional_float(
        self,
        value: str,
        label: str,
        show_error: bool,
    ) -> float | None:
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = float(stripped)
            if not math.isfinite(parsed):
                raise ValueError
        except ValueError:
            if show_error:
                messagebox.showerror("Invalid input", f"{label} must be a number, or blank for auto.")
            return None
        return parsed

    def _parse_fit_initial(self, show_error: bool) -> FitInitialGuess | None:
        tau_value = self._parse_optional_float(self.init_tau_var.get(), "Initial tau", show_error)
        center_u = self._parse_optional_float(self.init_center_var.get(), "Initial u0", show_error)
        linewidth_u = self._parse_optional_float(self.init_width_var.get(), "Initial w", show_error)

        if tau_value is None and self.init_tau_var.get().strip():
            return None
        if center_u is None and self.init_center_var.get().strip():
            return None
        if linewidth_u is None and self.init_width_var.get().strip():
            return None

        if tau_value is not None and tau_value <= 0.0:
            if show_error:
                messagebox.showerror(
                    "Invalid input",
                    f"Initial tau must be positive, in {self.current_time_unit.label}.",
                )
            return None
        if center_u is not None and not 0.0 <= center_u <= 1.0:
            if show_error:
                messagebox.showerror("Invalid input", "Initial u0 must be between 0 and 1.")
            return None
        if linewidth_u is not None and linewidth_u <= 0.0:
            if show_error:
                messagebox.showerror("Invalid input", "Initial w must be positive.")
            return None

        return FitInitialGuess(
            center_u=center_u,
            linewidth_u=linewidth_u,
            tau_s=None if tau_value is None else tau_value * self.current_time_unit.seconds,
        )

    def _parse_chirp(self, show_error: bool) -> float | None:
        try:
            value = float(self.chirp_var.get())
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError
        except ValueError:
            if show_error:
                messagebox.showerror("Invalid input", "Alpha must be a positive chirp rate in MHz/us.")
            return None
        return value

    def _parse_y_range(
        self,
        min_var: tk.StringVar,
        max_var: tk.StringVar,
    ) -> tuple[float, float] | None:
        try:
            ymin = float(min_var.get())
            ymax = float(max_var.get())
            if not math.isfinite(ymin) or not math.isfinite(ymax) or ymin >= ymax:
                raise ValueError
        except ValueError:
            return None
        return ymin, ymax

    def _parse_max_trend_shots(self, show_error: bool) -> int | None:
        try:
            value = int(float(self.max_trend_shots_var.get()))
            if value <= 0:
                raise ValueError
        except ValueError:
            if show_error:
                messagebox.showerror("Invalid input", "Max trend shots must be a positive integer.")
            return None
        return value

    def _set_axis_divisions(self, ax: Any) -> None:
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        if math.isfinite(x0) and math.isfinite(x1) and x0 != x1:
            ax.set_xticks(np.linspace(x0, x1, SCOPE_X_DIVISIONS + 1))
            ax.xaxis.set_major_formatter(FuncFormatter(format_axis_tick))
        if math.isfinite(y0) and math.isfinite(y1) and y0 != y1:
            ax.set_yticks(np.linspace(y0, y1, SCOPE_Y_DIVISIONS + 1))
            ax.yaxis.set_major_formatter(FuncFormatter(format_axis_tick))
        ax.grid(True, alpha=0.25)

    def _set_y_range_entry_states(self) -> None:
        trace_state = "normal" if self.trace_y_mode_var.get() == "fixed" else "disabled"
        trend_state = "normal" if self.trend_y_mode_var.get() == "fixed" else "disabled"

        for entry in self.trace_y_range_entries:
            entry.configure(state=trace_state)
        for entry in self.trend_y_range_entries:
            entry.configure(state=trend_state)

    def _on_y_range_controls_changed(self, *_args: object) -> None:
        if not hasattr(self, "trace_ax"):
            return

        self._set_y_range_entry_states()
        self._apply_trace_y_range()
        if self.tau_values_s:
            self._update_trend()
        else:
            self._apply_trend_y_range(None)
            self._set_axis_divisions(self.trend_ax)
        self._set_axis_divisions(self.trace_ax)
        self.canvas.draw_idle()

    def _apply_trace_y_range(self) -> None:
        if self.trace_y_mode_var.get() == "fixed":
            fixed_range = self._parse_y_range(self.trace_y_min_var, self.trace_y_max_var)
            if fixed_range is not None:
                self.trace_ax.set_ylim(*fixed_range)
                return

        if self.current_scope_y_range_v is not None:
            self.trace_ax.set_ylim(*self.current_scope_y_range_v)
            return

        self.trace_ax.autoscale(enable=True, axis="y")
        self.trace_ax.relim()
        self.trace_ax.autoscale_view(scalex=True, scaley=True)

    def _apply_trend_y_range(self, tau_values: np.ndarray | None) -> None:
        if self.trend_y_mode_var.get() == "fixed":
            fixed_range = self._parse_y_range(self.trend_y_min_var, self.trend_y_max_var)
            if fixed_range is not None:
                self.trend_ax.set_ylim(*fixed_range)
                return

        if tau_values is None or len(tau_values) == 0:
            self.trend_ax.set_ylim(0.0, 1.0)
            return

        ymin = float(np.min(tau_values))
        ymax = float(np.max(tau_values))
        if ymin == ymax:
            ypad = max(abs(ymin) * 0.1, 1.0)
        else:
            ypad = max((ymax - ymin) * 0.12, 1.0)
        lower = max(0.0, ymin - ypad)
        self.trend_ax.set_ylim(lower, ymax + ypad)

    def _trim_trend(self) -> None:
        max_shots = self._parse_max_trend_shots(show_error=False)
        if max_shots is None:
            max_shots = DEFAULT_MAX_TREND_SHOTS
        if len(self.tau_shots) > max_shots:
            del self.tau_shots[:-max_shots]
            del self.tau_values_s[:-max_shots]

    def _reset_dashboard(self) -> None:
        self.current_scope_y_range_v = None
        self.tau_shots.clear()
        self.tau_values_s.clear()
        self.trace_line.set_data([], [])
        self.fit_line.set_data([], [])
        self.fit_line.set_visible(False)
        self.trend_line.set_data([], [])
        self.tau_number_text.set_text("--")
        self.fit_detail_text.set_text("Fit: --")
        self.trace_ax.relim()
        self._apply_trace_y_range()
        self.trend_ax.set_xlim(0.5, 1.5)
        self._apply_trend_y_range(None)
        self._set_axis_divisions(self.trace_ax)
        self._set_axis_divisions(self.trend_ax)
        self.canvas.draw_idle()

    def _update_trend(self) -> None:
        if not self.tau_values_s:
            self.trend_line.set_data([], [])
            self.trend_ax.set_xlim(0.5, 1.5)
            self._apply_trend_y_range(None)
            self._set_axis_divisions(self.trend_ax)
            return

        shots = np.asarray(self.tau_shots, dtype=np.float64)
        tau_values = np.asarray(self.tau_values_s, dtype=np.float64) / self.current_time_unit.seconds
        self.trend_line.set_data(shots, tau_values)

        if len(shots) == 1:
            self.trend_ax.set_xlim(shots[0] - 0.5, shots[0] + 0.5)
        else:
            xpad = max(0.5, float(np.ptp(shots)) * 0.05)
            self.trend_ax.set_xlim(float(shots[0] - xpad), float(shots[-1] + xpad))

        self._apply_trend_y_range(tau_values)
        self._set_axis_divisions(self.trend_ax)

    def _toggle_acquisition(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            if self.stop_event is not None and not self.stop_event.is_set():
                self._stop()
            return
        self._start()

    def _collect_worker_config(self, show_error: bool) -> WorkerConfig | None:
        period_s = self._parse_period(show_error=show_error)
        timeout_ms = self._parse_timeout(show_error=show_error)
        fit_initial = self._parse_fit_initial(show_error=show_error)
        chirp_mhz_per_us = self._parse_chirp(show_error=show_error)
        resource = self._selected_resource()
        channel = self.channel_var.get().strip().upper()
        fit_model = self.fit_model_var.get()

        if period_s is None or timeout_ms is None or fit_initial is None or chirp_mhz_per_us is None:
            return None
        if fit_model not in (DEFAULT_FIT_MODEL, FADDEEVA_FIT_MODEL):
            fit_model = DEFAULT_FIT_MODEL
        if not resource:
            if show_error:
                messagebox.showerror("Missing VISA resource", "Enter a VISA resource string.")
            return None
        if not channel:
            if show_error:
                messagebox.showerror("Missing channel", "Enter a Rigol channel such as CHAN1.")
            return None

        return WorkerConfig(
            resource=resource,
            channel=channel,
            backend=self.backend_var.get(),
            timeout_ms=timeout_ms,
            period_s=period_s,
            fit_model=fit_model,
            chirp_mhz_per_us=chirp_mhz_per_us,
            fit_initial=fit_initial,
        )

    def _scan_resources(self) -> None:
        if self.scan_thread is not None and self.scan_thread.is_alive():
            return

        backend = self.backend_var.get()
        self.status_var.set("Scanning VISA resources...")
        self.scan_button.configure(state="disabled")
        self.scan_thread = threading.Thread(
            target=self._scan_resources_worker,
            args=(backend,),
            daemon=True,
        )
        self.scan_thread.start()

    def _scan_resources_worker(self, backend: str) -> None:
        try:
            self.outbox.put(("resources", scan_visa_resources(backend)))
        except Exception:  # noqa: BLE001
            self.outbox.put(("scan_error", traceback.format_exc()))

    def _resource_label(self, info: VisaResourceInfo) -> str:
        if info.idn:
            return f"{info.resource} | {info.idn}"
        return info.resource

    def _selected_resource(self) -> str:
        selected = self.resource_var.get().strip()
        return self.resource_options.get(selected, selected)

    def _show_resources(self, resources: list[VisaResourceInfo]) -> None:
        self.resource_options = {self._resource_label(info): info.resource for info in resources}
        labels = list(self.resource_options)
        self.resource_combo.configure(values=labels)
        self.scan_button.configure(state="normal")

        if not labels:
            self.status_var.set("No VISA instruments found")
            return

        current = self._selected_resource()
        selected_label = next(
            (label for label, resource in self.resource_options.items() if resource == current),
            None,
        )
        if selected_label is None:
            selected_label = labels[0]
        self.resource_var.set(selected_label)
        self.status_var.set(f"Found {len(labels)} VISA instrument(s); selected {self.resource_options[selected_label]}")

    def _set_acquisition_button(self, state: str) -> None:
        if state == "running":
            self.run_toggle_button.configure(
                text="STOP\nRUNNING",
                bg="#b42318",
                fg="white",
                activebackground="#8f1d14",
                activeforeground="white",
            )
        elif state == "stopping":
            self.run_toggle_button.configure(
                text="STOPPING",
                bg="#b7791f",
                fg="white",
                activebackground="#975a16",
                activeforeground="white",
            )
        else:
            self.run_toggle_button.configure(
                text="START\nIDLE",
                bg="#1f7a4d",
                fg="white",
                activebackground="#16613d",
                activeforeground="white",
            )

    def _start(self) -> None:
        config = self._collect_worker_config(show_error=True)
        max_trend_shots = self._parse_max_trend_shots(show_error=True)

        if config is None or max_trend_shots is None:
            return

        self._reset_dashboard()
        self.stop_event = threading.Event()
        self.live_settings = SharedSettings(config)
        self.worker_thread = threading.Thread(
            target=poll_worker,
            args=(self.live_settings, self.outbox, self.stop_event),
            daemon=True,
        )
        self.worker_thread.start()

        self._set_acquisition_button("running")
        self.status_var.set("Starting acquisition...")

    def _stop(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
        self.status_var.set("Stopping acquisition...")
        self._set_acquisition_button("stopping")

    def _drain_outbox(self) -> None:
        if self.live_settings is not None and self.worker_thread is not None and self.worker_thread.is_alive():
            config = self._collect_worker_config(show_error=False)
            if config is not None:
                self.live_settings.set(config)

        while True:
            try:
                kind, payload = self.outbox.get_nowait()
            except queue.Empty:
                break

            if kind == "status":
                self.status_var.set(str(payload))
            elif kind == "trace":
                self._show_result(payload)
            elif kind == "error":
                self.status_var.set("Acquisition error")
                messagebox.showerror("Rigol acquisition error", str(payload))
            elif kind == "resources":
                self._show_resources(payload)
            elif kind == "scan_error":
                self.scan_button.configure(state="normal")
                self.status_var.set("VISA scan failed")
                messagebox.showerror("VISA scan failed", str(payload))
            elif kind == "stopped":
                self._set_acquisition_button("idle")
                self.live_settings = None
                if self.status_var.get() == "Stopping acquisition...":
                    self.status_var.set("Stopped")

        self.after(100, self._drain_outbox)

    def _show_result(self, result: PollResult) -> None:
        self.current_scope_y_range_v = result.scope_y_range_v
        self.current_time_unit = result.time_unit
        self.tau0_label_var.set(f"tau0 ({self.current_time_unit.label})")
        self.trend_y_label_var.set(f"y range ({self.current_time_unit.label})")
        self.trace_ax.set_xlabel(f"Time from trigger ({self.current_time_unit.label})")
        self.trend_ax.set_ylabel(f"Tau ({self.current_time_unit.label})")

        time_values = time_to_unit(result.time_s, self.current_time_unit)
        self.trace_line.set_data(time_values, result.voltage_v)

        if result.fit is not None:
            self.fit_line.set_data(time_values, result.fit.fitted_voltage_v)
            self.fit_line.set_visible(True)
            self.tau_number_text.set_text(format_time(result.fit.tau_s, self.current_time_unit))
            fit_quality = "ok" if result.fit.success else "check"
            self.fit_detail_text.set_text(
                f"Source: {result.source}\nFit: {fit_quality}\nRMS {result.fit.rms_error_v:.3g} V\nwidth {format_time(result.fit.linewidth_s, self.current_time_unit)}\n{result.fit.coupling_label} {result.fit.coupling:.3g}"
            )
            self.tau_shots.append(result.iteration)
            self.tau_values_s.append(result.fit.tau_s)
            self._trim_trend()
            self._update_trend()
        else:
            self.fit_line.set_visible(False)
            self.tau_number_text.set_text("--")
            error = result.fit_error or "unknown error"
            if len(error) > 70:
                error = error[:67] + "..."
            self.fit_detail_text.set_text(f"Source: {result.source}\nFit failed\n{error}")

        self.trace_ax.relim()
        self.trace_ax.autoscale_view(scalex=True, scaley=True)
        self._apply_trace_y_range()
        if result.scope_x_range_s is not None:
            self.trace_ax.set_xlim(
                float(result.scope_x_range_s[0] / self.current_time_unit.seconds),
                float(result.scope_x_range_s[1] / self.current_time_unit.seconds),
            )
        elif len(time_values) > 1:
            self.trace_ax.set_xlim(float(np.min(time_values)), float(np.max(time_values)))
        self._set_axis_divisions(self.trace_ax)
        self.canvas.draw_idle()

        timestamp = time.strftime("%H:%M:%S", time.localtime(result.captured_at))
        self.status_var.set(
            f"[{result.iteration}] {timestamp} source {result.source}, capture {result.elapsed_s:.3g} s, cycle {result.period_s:.3g} s"
        )

    def _on_close(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
        self.destroy()


def main() -> None:
    app = RingdownApp()
    app.mainloop()


if __name__ == "__main__":
    main()

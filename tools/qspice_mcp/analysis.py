"""Waveform metric extraction, step-response measurement, plotting, and parameter sweeps."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import time
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .qraw import QrawData, load_qraw
from .runner import default_sim_dir, resolve_out_dir, run_qspice_sim

_TRAPEZOID = getattr(np, "trapezoid", np.trapz)

# Clean schematic-ready matplotlib styling (matches hardware/sim/qspice/run_qspice_sims.py)
_PLOT_RCPARAMS = {
    "figure.facecolor": "white",
    "axes.facecolor": "#FAFAFA",
    "axes.edgecolor": "#444444",
    "axes.linewidth": 0.9,
    "axes.grid": True,
    "grid.color": "#DCDCDC",
    "grid.linestyle": "--",
    "grid.linewidth": 0.6,
    "font.family": "DejaVu Sans",
    "font.size": 8.5,
    "axes.titlesize": 9.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.5,
    "legend.fontsize": 7.5,
    "legend.framealpha": 0.92,
    "legend.edgecolor": "#CCCCCC",
}

_PALETTE = [
    "#1B4F72",
    "#B40028",
    "#1E8449",
    "#D68910",
    "#6C3483",
    "#117A65",
    "#A04000",
    "#2E4053",
]


def _r(val: float, sig: int = 6) -> float:
    """Round a float cleanly for compact JSON output."""
    if not np.isfinite(val):
        return float(val)
    return float(f"{val:.{sig}g}")


def _summarize_real_signal(x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    y_f = np.asarray(y, dtype=np.float64)
    x_f = np.asarray(x, dtype=np.float64)
    if y_f.size == 0:
        return {"empty": True}

    idx_min = int(np.argmin(y_f))
    idx_max = int(np.argmax(y_f))
    vmin = float(y_f[idx_min])
    vmax = float(y_f[idx_max])

    # Time/x-weighted mean and RMS when x is strictly monotonic and spans > 0
    if x_f.size >= 2 and x_f[-1] > x_f[0] and np.all(np.diff(x_f) >= 0):
        span = float(x_f[-1] - x_f[0])
        mean_val = float(_TRAPEZOID(y_f, x_f) / span)
        rms_val = float(np.sqrt(max(0.0, float(_TRAPEZOID(y_f * y_f, x_f) / span))))
    else:
        mean_val = float(np.mean(y_f))
        rms_val = float(np.sqrt(float(np.mean(y_f * y_f))))

    return {
        "min": _r(vmin),
        "max": _r(vmax),
        "peak_to_peak": _r(vmax - vmin),
        "mean": _r(mean_val),
        "rms": _r(rms_val),
        "start": _r(float(y_f[0])),
        "final": _r(float(y_f[-1])),
        "x_at_min": _r(float(x_f[idx_min])) if x_f.size == y_f.size else None,
        "x_at_max": _r(float(x_f[idx_max])) if x_f.size == y_f.size else None,
    }


def _find_level_crossings_logx(freq: np.ndarray, mag_db: np.ndarray, level_db: float) -> list[float]:
    """Find frequencies where `mag_db` crosses `level_db` using log-frequency linear interpolation."""
    diff = mag_db - level_db
    crossings: list[float] = []
    for i in range(len(diff) - 1):
        d0, d1 = float(diff[i]), float(diff[i + 1])
        if d0 == 0.0:
            crossings.append(_r(float(freq[i])))
        elif (d0 < 0.0 < d1) or (d0 > 0.0 > d1):
            frac = -d0 / (d1 - d0)
            f0, f1 = float(freq[i]), float(freq[i + 1])
            if f0 > 0 and f1 > 0:
                fc = 10.0 ** (np.log10(f0) + frac * (np.log10(f1) - np.log10(f0)))
            else:
                fc = f0 + frac * (f1 - f0)
            crossings.append(_r(float(fc)))
    return crossings


def _summarize_ac_signal(freq: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    f = np.asarray(freq, dtype=np.float64)
    yc = np.asarray(y)
    if yc.size == 0:
        return {"empty": True}

    mag = np.abs(yc)
    mag_db = 20.0 * np.log10(np.maximum(mag, 1e-30))
    phase_deg = np.angle(yc, deg=True)

    idx_max = int(np.argmax(mag_db))
    idx_min = int(np.argmin(mag_db))
    max_db = float(mag_db[idx_max])
    min_db = float(mag_db[idx_min])

    minus_3db = _find_level_crossings_logx(f, mag_db, max_db - 3.0103)

    # Pick compact key frequencies: start, clean powers of 10 in range, end
    key_indices: list[int] = [0]
    if f.size >= 2 and f[0] > 0 and f[-1] > f[0]:
        dec_lo = int(np.ceil(np.log10(f[0])))
        dec_hi = int(np.floor(np.log10(f[-1])))
        for dec in range(dec_lo, dec_hi + 1):
            target = 10.0 ** dec
            idx = int(np.argmin(np.abs(f - target)))
            if idx not in key_indices:
                key_indices.append(idx)
        # If range spans < 1 decade, add midpoint
        if len(key_indices) == 1:
            key_indices.append(f.size // 2)
    if (f.size - 1) not in key_indices:
        key_indices.append(f.size - 1)
    key_indices.sort()

    key_points = [
        {
            "freq_hz": _r(float(f[i])),
            "mag_db": _r(float(mag_db[i]), 5),
            "phase_deg": _r(float(phase_deg[i]), 4),
        }
        for i in key_indices
    ]

    return {
        "max_db": _r(max_db, 5),
        "max_db_freq_hz": _r(float(f[idx_max])),
        "min_db": _r(min_db, 5),
        "min_db_freq_hz": _r(float(f[idx_min])),
        "start_db": _r(float(mag_db[0]), 5),
        "final_db": _r(float(mag_db[-1]), 5),
        "minus_3db_freqs_hz": minus_3db[:8],
        "key_points": key_points,
    }


def summarize_qraw(
    qraw_path: str | Path,
    signals: list[str] | None = None,
) -> dict[str, Any]:
    """Return compact numeric metrics per signal for a QSPICE `.qraw` file."""
    qraw = load_qraw(qraw_path)
    x = qraw.data[qraw.x_name]

    if signals:
        selected = [qraw.resolve_signal(s) for s in signals]
    else:
        selected = [v.lower() for v in qraw.var_names[1:]]

    metrics: dict[str, Any] = {}
    for sig in selected:
        y = qraw.data[sig]
        if qraw.is_complex or np.iscomplexobj(y):
            metrics[sig] = _summarize_ac_signal(x, y)
        else:
            metrics[sig] = _summarize_real_signal(x, y)

    return {
        "ok": True,
        "qraw_path": str(qraw.path),
        "analysis_type": qraw.analysis_type,
        "is_complex": qraw.is_complex,
        "num_points": qraw.n_pts,
        "x_axis": qraw.x_name,
        "x_range": [_r(float(x[0])), _r(float(x[-1]))] if x.size else None,
        "signal_count": len(metrics),
        "metrics": metrics,
    }


def _first_crossing(x: np.ndarray, y: np.ndarray, target: float, rising: bool) -> float | None:
    """Linearly interpolated first crossing of `target` in the direction `rising`."""
    for i in range(len(y) - 1):
        y0, y1 = float(y[i]), float(y[i + 1])
        crossed = (y0 <= target <= y1 and y1 > y0) if rising else (y0 >= target >= y1 and y1 < y0)
        if crossed:
            frac = (target - y0) / (y1 - y0)
            return float(x[i] + frac * (x[i + 1] - x[i]))
    return None


def measure_step(
    qraw_path: str | Path,
    signal: str,
    low: float | None = None,
    high: float | None = None,
) -> dict[str, Any]:
    """Measure step-response timing (10-90% rise/fall, overshoot %, settling time, steady-state)."""
    qraw = load_qraw(qraw_path)
    if qraw.is_complex:
        return {
            "ok": False,
            "error": "measure_step requires a real (transient/DC) waveform, not a complex AC sweep.",
        }

    sig_key = qraw.resolve_signal(signal)
    x = np.asarray(qraw.data[qraw.x_name], dtype=np.float64)
    y = np.asarray(qraw.data[sig_key], dtype=np.float64)
    if y.size < 2:
        return {"ok": False, "error": f"Waveform '{sig_key}' has fewer than 2 points."}

    tail_n = max(5, y.size // 20)
    steady_state = float(np.median(y[-tail_n:]))
    y_low = float(y[0]) if low is None else float(low)
    y_high = steady_state if high is None else float(high)
    delta = y_high - y_low
    if abs(delta) < 1e-12:
        return {
            "ok": False,
            "signal": sig_key,
            "low": _r(y_low),
            "high": _r(y_high),
            "steady_state": _r(steady_state),
            "error": "Step amplitude (high - low) is effectively zero; specify explicit low/high.",
        }

    rising = delta > 0
    lvl_10 = y_low + 0.1 * delta
    lvl_50 = y_low + 0.5 * delta
    lvl_90 = y_low + 0.9 * delta

    t_10 = _first_crossing(x, y, lvl_10, rising)
    t_50 = _first_crossing(x, y, lvl_50, rising)
    t_90 = _first_crossing(x, y, lvl_90, rising)

    edge_time = (t_90 - t_10) if (t_10 is not None and t_90 is not None and t_90 >= t_10) else None

    # Measure overshoot and settling after the 10% crossing (or full trace if not found)
    start_idx = int(np.searchsorted(x, t_10)) if t_10 is not None else 0
    y_post = y[start_idx:]
    x_post = x[start_idx:]

    if rising:
        peak_val = float(np.max(y_post))
        overshoot_pct = max(0.0, (peak_val - y_high) / abs(delta) * 100.0)
    else:
        peak_val = float(np.min(y_post))
        overshoot_pct = max(0.0, (y_high - peak_val) / abs(delta) * 100.0)

    def _settling_time(tol_frac: float) -> float | None:
        tol = abs(delta) * tol_frac
        outside = np.where(np.abs(y_post - y_high) > tol)[0]
        if outside.size == 0:
            return 0.0
        last_out = int(outside[-1])
        if last_out >= len(x_post) - 1:
            return None  # Never settled within tolerance by end of trace
        t_ref = t_10 if t_10 is not None else float(x[0])
        return float(x_post[last_out + 1] - t_ref)

    t_settle_2pct = _settling_time(0.02)
    t_settle_1pct = _settling_time(0.01)

    res: dict[str, Any] = {
        "ok": True,
        "qraw_path": str(qraw.path),
        "signal": sig_key,
        "edge": "rising" if rising else "falling",
        "low": _r(y_low),
        "high": _r(y_high),
        "steady_state": _r(steady_state),
        "t_10_s": _r(t_10) if t_10 is not None else None,
        "t_50_s": _r(t_50) if t_50 is not None else None,
        "t_90_s": _r(t_90) if t_90 is not None else None,
        "overshoot_pct": _r(overshoot_pct, 4),
        "peak_value": _r(peak_val),
        "settling_time_2pct_s": _r(t_settle_2pct) if t_settle_2pct is not None else None,
        "settling_time_1pct_s": _r(t_settle_1pct) if t_settle_1pct is not None else None,
    }
    if rising:
        res["rise_time_10_90_s"] = _r(edge_time) if edge_time is not None else None
    else:
        res["fall_time_90_10_s"] = _r(edge_time) if edge_time is not None else None
    return res


def _auto_time_scale(span_s: float) -> tuple[float, str]:
    abs_s = abs(span_s)
    if abs_s < 1e-9:
        return 1e12, "ps"
    if abs_s < 1e-6:
        return 1e9, "ns"
    if abs_s < 1e-3:
        return 1e6, "µs"
    if abs_s < 1.0:
        return 1e3, "ms"
    return 1.0, "s"


def _auto_freq_scale(max_hz: float) -> tuple[float, str]:
    if max_hz >= 1e9:
        return 1e-6, "MHz"
    if max_hz >= 1e6:
        return 1e-3, "kHz"
    return 1.0, "Hz"


def plot_waveforms(
    qraw_path: str | Path,
    signals: list[str],
    x_range: list[float] | None = None,
    out_png: str | Path | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Generate a clean matplotlib PNG (auto linear or Bode log-x for AC) and return its path."""
    if not signals:
        return {"ok": False, "error": "At least one signal must be specified to plot."}

    qraw = load_qraw(qraw_path)
    resolved = [qraw.resolve_signal(s) for s in signals]
    x = np.asarray(qraw.data[qraw.x_name], dtype=np.float64)

    if x_range is not None:
        if len(x_range) != 2 or x_range[0] >= x_range[1]:
            return {"ok": False, "error": "x_range must be a 2-element list [xmin, xmax] with xmin < xmax."}
        mask = (x >= float(x_range[0])) & (x <= float(x_range[1]))
        if not np.any(mask):
            return {"ok": False, "error": f"No data points fall within x_range={x_range}."}
    else:
        mask = np.ones(x.shape, dtype=bool)

    x_plot = x[mask]

    if out_png is not None:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        plots_dir = resolve_out_dir() / "plots"
        plots_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(f"{qraw.path}|{resolved}|{x_range}|{title}".encode()).hexdigest()[:8]
        png_path = plots_dir / f"{qraw.path.stem}_{digest}.png"

    plot_title = title or qraw.title or qraw.path.stem

    with plt.rc_context(_PLOT_RCPARAMS):
        if qraw.is_complex or qraw.x_name == "frequency":
            scale, unit = _auto_freq_scale(float(np.max(x_plot)))
            fx = x_plot * scale
            fig, (ax_mag, ax_ph) = plt.subplots(2, 1, figsize=(7.6, 5.0), dpi=220, sharex=True)
            fig.suptitle(plot_title, fontsize=10, fontweight="bold")
            for idx, sig in enumerate(resolved):
                yc = np.asarray(qraw.data[sig])[mask]
                mag_db = 20.0 * np.log10(np.maximum(np.abs(yc), 1e-30))
                ph_deg = np.angle(yc, deg=True)
                clr = _PALETTE[idx % len(_PALETTE)]
                ax_mag.semilogx(fx, mag_db, color=clr, lw=1.6, label=sig)
                ax_ph.semilogx(fx, ph_deg, color=clr, lw=1.3, ls="--", label=sig)
            ax_mag.set_ylabel("Magnitude (dB)")
            ax_mag.legend(loc="best")
            ax_ph.set_ylabel("Phase (deg)")
            ax_ph.set_xlabel(f"Frequency ({unit})")
            ax_ph.set_ylim(-190, 190)
            fig.tight_layout()
            fig.savefig(png_path, dpi=220)
            plt.close(fig)
            plot_type = "bode"
        else:
            if qraw.x_name == "time":
                span = float(x_plot[-1] - x_plot[0]) if x_plot.size >= 2 else float(np.max(np.abs(x_plot)))
                scale, unit = _auto_time_scale(span)
                xlabel = f"Time ({unit})"
            else:
                scale, unit = 1.0, ""
                xlabel = qraw.x_name
            xp = x_plot * scale

            v_sigs = [s for s in resolved if not s.startswith("i(")]
            i_sigs = [s for s in resolved if s.startswith("i(")]

            fig, ax1 = plt.subplots(figsize=(7.6, 3.8), dpi=220)
            ax1.set_title(plot_title)

            if v_sigs and i_sigs:
                for idx, sig in enumerate(v_sigs):
                    ax1.plot(xp, np.asarray(qraw.data[sig], dtype=np.float64)[mask],
                             color=_PALETTE[idx % len(_PALETTE)], lw=1.6, label=sig)
                ax1.set_ylabel("Voltage / Signal")
                ax2 = ax1.twinx()
                for idx, sig in enumerate(i_sigs):
                    clr = _PALETTE[(len(v_sigs) + idx) % len(_PALETTE)]
                    ax2.plot(xp, np.asarray(qraw.data[sig], dtype=np.float64)[mask],
                             color=clr, lw=1.3, ls="--", label=sig)
                ax2.set_ylabel("Current (A)")
                ax2.grid(False)
                h1, l1 = ax1.get_legend_handles_labels()
                h2, l2 = ax2.get_legend_handles_labels()
                ax1.legend(h1 + h2, l1 + l2, loc="best")
            else:
                for idx, sig in enumerate(resolved):
                    ax1.plot(xp, np.asarray(qraw.data[sig], dtype=np.float64)[mask],
                             color=_PALETTE[idx % len(_PALETTE)], lw=1.6, label=sig)
                ax1.set_ylabel("Current (A)" if i_sigs else "Voltage / Value")
                ax1.legend(loc="best")

            ax1.set_xlabel(xlabel)
            fig.tight_layout()
            fig.savefig(png_path, dpi=220)
            plt.close(fig)
            plot_type = "linear"

    return {
        "ok": True,
        "qraw_path": str(qraw.path),
        "png_path": str(png_path),
        "plot_type": plot_type,
        "signals_plotted": resolved,
        "x_axis": qraw.x_name,
        "x_range_applied": [float(x_plot[0]), float(x_plot[-1])] if x_plot.size else None,
    }


def _apply_param_to_netlist(text: str, param_name: str, value: str) -> tuple[str, str]:
    """Return `(modified_netlist_text, substitution_mode)` without touching any file on disk."""
    esc = re.escape(param_name)

    # 1. Existing `.param ... <param_name>=<old>`
    param_line_re = re.compile(
        rf"^(\s*\.param\b[^\r\n]*?\b{esc}\s*=\s*)([^\s,]+)",
        re.IGNORECASE | re.MULTILINE,
    )
    if param_line_re.search(text):
        return param_line_re.sub(rf"\g<1>{value}", text, count=1), "param_update"

    # 2. Referenced as `{param_name}` -> insert `.param param_name=value` before `.end`
    brace_re = re.compile(rf"\{{{esc}\}}", re.IGNORECASE)
    if brace_re.search(text):
        return _insert_before_end(text, f".param {param_name}={value}"), "param_insert"

    # 3. Direct component reference (e.g., `R_load v5_out 0 20` or `C41 dvdt_n 0 10n Rser=20m`)
    comp_re = re.compile(
        rf"^(\s*{esc}\s+\S+\s+\S+\s+)(\S+)",
        re.IGNORECASE | re.MULTILINE,
    )
    if comp_re.search(text):
        return comp_re.sub(rf"\g<1>{value}", text, count=1), "component_value"

    # 4. Fallback: insert `.param` before `.end`
    return _insert_before_end(text, f".param {param_name}={value}"), "param_insert_unreferenced"


def _insert_before_end(text: str, directive: str) -> str:
    end_re = re.compile(r"^\s*\.end\b", re.IGNORECASE | re.MULTILINE)
    m = end_re.search(text)
    if m:
        return text[: m.start()] + directive + "\n" + text[m.start() :]
    return text.rstrip() + "\n" + directive + "\n.end\n"


def run_param_sweep(
    cir_path: str | Path,
    param_name: str,
    values: list[str | float | int],
    measure_signal: str,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Run a parameterized sweep using temporary copies of `cir_path` (never modifying the original)."""
    if not values:
        return {"ok": False, "error": "values must be a non-empty list."}

    src_cir = Path(cir_path).expanduser()
    if not src_cir.is_absolute() and not src_cir.is_file():
        candidate = default_sim_dir() / src_cir
        if candidate.is_file():
            src_cir = candidate
    src_cir = src_cir.resolve()

    if not src_cir.is_file():
        return {"ok": False, "error": f"Netlist file not found: {src_cir}"}

    orig_text = src_cir.read_text(encoding="utf-8", errors="replace")
    sweep_id = hashlib.sha1(f"{src_cir}|{param_name}|{values}|{time.time()}".encode()).hexdigest()[:8]
    sweep_dir = resolve_out_dir() / "sweeps" / f"{src_cir.stem}_{param_name}_{sweep_id}"
    sweep_dir.mkdir(parents=True, exist_ok=True)

    t_start = time.perf_counter()
    deadline = t_start + max(5, int(timeout_s))
    runs: list[dict[str, Any]] = []
    sub_mode = ""

    for idx, val in enumerate(values):
        remaining = deadline - time.perf_counter()
        if remaining <= 1.0:
            runs.append({"value": val, "ok": False, "error": f"Sweep timeout ({timeout_s} s) exceeded"})
            break

        val_str = str(val)
        mod_text, sub_mode = _apply_param_to_netlist(orig_text, param_name, val_str)
        safe_val = re.sub(r"[^A-Za-z0-9._-]+", "_", val_str)
        tmp_cir = sweep_dir / f"{src_cir.stem}_{idx:02d}_{safe_val}.cir"
        tmp_cir.write_text(mod_text, encoding="utf-8")

        sim_res = run_qspice_sim(
            tmp_cir,
            timeout_s=max(5, int(remaining)),
            out_dir=sweep_dir,
            copy_to_out_dir=False,
        )
        if not sim_res["ok"]:
            runs.append(
                {
                    "value": val,
                    "ok": False,
                    "runtime_s": sim_res.get("runtime_s", 0.0),
                    "error": sim_res.get("error"),
                }
            )
            continue

        qraw_p = sim_res["qraw_path"]
        try:
            summary = summarize_qraw(qraw_p, signals=[measure_signal])
            sig_key = next(iter(summary["metrics"]))
            entry: dict[str, Any] = {
                "value": val,
                "ok": True,
                "runtime_s": sim_res["runtime_s"],
                "qraw_path": qraw_p,
                "metrics": summary["metrics"][sig_key],
            }
            if not summary["is_complex"]:
                step = measure_step(qraw_p, sig_key)
                if step.get("ok"):
                    entry["step"] = {
                        k: step[k]
                        for k in (
                            "edge",
                            "rise_time_10_90_s",
                            "fall_time_90_10_s",
                            "overshoot_pct",
                            "settling_time_2pct_s",
                            "steady_state",
                        )
                        if k in step
                    }
            runs.append(entry)
        except Exception as exc:
            runs.append(
                {
                    "value": val,
                    "ok": False,
                    "runtime_s": sim_res["runtime_s"],
                    "qraw_path": qraw_p,
                    "error": str(exc),
                }
            )

    total_runtime = round(time.perf_counter() - t_start, 3)
    all_ok = bool(runs) and all(r.get("ok") for r in runs)
    result: dict[str, Any] = {
        "ok": all_ok,
        "cir_path": str(src_cir),
        "param_name": param_name,
        "substitution_mode": sub_mode,
        "measure_signal": measure_signal,
        "sweep_dir": str(sweep_dir),
        "total_runtime_s": total_runtime,
        "run_count": len(runs),
        "runs": runs,
    }
    if sub_mode == "param_insert_unreferenced":
        result["warning"] = (
            f"Parameter '{param_name}' was not found in .param, {{{param_name}}}, or component names; "
            "inserted as .param before .end."
        )
    return result

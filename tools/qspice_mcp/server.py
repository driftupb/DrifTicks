"""QSPICE Headless Circuit Simulation MCP Server.

Exposes clean, compact, agent-friendly MCP tools for running QSPICE64 headlessly,
parsing `.qraw` binary waveforms, computing transient and AC summary metrics,
measuring step response timing, rendering clean matplotlib plots, and executing
safe non-destructive parameter sweeps.

Run over stdio:
    python -m tools.qspice_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .analysis import (
    measure_step as _measure_step,
    plot_waveforms as _plot_waveforms,
    run_param_sweep as _run_param_sweep,
    summarize_qraw as _summarize_qraw,
)
from .runner import list_cir_files, run_qspice_sim

mcp = FastMCP("qspice")


@mcp.tool()
def list_sims(sim_dir: str | None = None) -> dict[str, Any]:
    """List available `.cir` testbench netlists with their first-line title and analysis types.

    Args:
        sim_dir: Optional directory to scan for `.cir` files. Defaults to
            `QSPICE_SIM_DIR`, `<repo>/hardware/sim/qspice` (if present), or CWD.
    """
    try:
        return list_cir_files(sim_dir=sim_dir)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@mcp.tool()
def run_sim(
    cir_path: str,
    timeout_s: int = 60,
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Run QSPICE64 headlessly on a `.cir` netlist and return compact execution results.

    Copies the netlist into a scratch/output directory before running so the original
    `.cir` file and its directory are never modified.

    Args:
        cir_path: Path (or filename within the default sim dir) to a `.cir` netlist.
        timeout_s: Maximum runtime in seconds (default 60).
        out_dir: Optional output directory for `.qraw` and `.log` files (defaults to temp scratch dir).
    """
    try:
        return run_qspice_sim(cir_path=cir_path, timeout_s=timeout_s, out_dir=out_dir)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@mcp.tool()
def summarize_qraw(
    qraw_path: str,
    signals: list[str] | None = None,
) -> dict[str, Any]:
    """Return compact numeric metrics per signal from a QSPICE `.qraw` binary waveform file.

    For real (transient/DC/OP) waveforms: returns `min`, `max`, `peak_to_peak`, `mean`,
    `rms`, `start`, and `final`. For complex AC sweeps: returns `max_db`, `min_db`,
    `-3 dB` frequencies, and magnitude/phase at key decade frequencies.

    Args:
        qraw_path: Path to a `.qraw` file produced by `run_sim` or QSPICE.
        signals: Optional list of signal names (e.g. `["v(v5_out)", "i(vusb)"]` or `["v5_out"]`).
            If omitted, summarizes all non-axis signals.
    """
    try:
        return _summarize_qraw(qraw_path=qraw_path, signals=signals)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@mcp.tool()
def measure_step(
    qraw_path: str,
    signal: str,
    low: float | None = None,
    high: float | None = None,
) -> dict[str, Any]:
    """Measure step-response timing metrics for a transient waveform.

    Computes 10–90% rise/fall time, 10%/50%/90% crossing times, overshoot (%),
    settling time (±2% and ±1%), and steady-state value.

    Args:
        qraw_path: Path to a real (transient) `.qraw` file.
        signal: Signal name (e.g. `"v(v5_out)"` or `"v5_out"`).
        low: Optional initial level override (auto-detected from start if omitted).
        high: Optional final/target level override (auto-detected from steady-state tail if omitted).
    """
    try:
        return _measure_step(qraw_path=qraw_path, signal=signal, low=low, high=high)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@mcp.tool()
def plot_waveforms(
    qraw_path: str,
    signals: list[str],
    x_range: list[float] | None = None,
    out_png: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Generate a clean matplotlib PNG plot of `.qraw` waveforms and return its path.

    Automatically selects linear axes (with auto time scaling and dual y-axes when mixing
    voltages and currents) for transient/DC sims, or a 2-panel Bode magnitude/phase plot
    (log-x frequency) for AC sweeps.

    Args:
        qraw_path: Path to a `.qraw` file.
        signals: List of signal names to plot.
        x_range: Optional `[xmin, xmax]` window in raw x-axis units (seconds or Hz).
        out_png: Optional output PNG path (defaults to `<scratch>/plots/<stem>_<hash>.png`).
        title: Optional plot title override.
    """
    try:
        return _plot_waveforms(
            qraw_path=qraw_path,
            signals=signals,
            x_range=x_range,
            out_png=out_png,
            title=title,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@mcp.tool()
def run_param_sweep(
    cir_path: str,
    param_name: str,
    values: list[str | float | int],
    measure_signal: str,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Run a non-destructive parameterized sweep using temporary copies of a `.cir` netlist.

    Never modifies the original `.cir` file. Supports updating an existing `.param`,
    inserting `.param` for `{param_name}` placeholders, or sweeping a 2-terminal
    component value directly (e.g. `param_name="C41"`, `values=["4.7n", "10n", "22n"]`).

    Args:
        cir_path: Path (or filename within the default sim dir) to the `.cir` netlist.
        param_name: `.param` identifier or component reference to sweep.
        values: List of SPICE values (strings like `"10n"`, `"4.7k"` or numbers).
        measure_signal: Signal to summarize across all sweep runs.
        timeout_s: Total timeout budget across all runs in seconds (default 120).
    """
    try:
        return _run_param_sweep(
            cir_path=cir_path,
            param_name=param_name,
            values=values,
            measure_signal=measure_signal,
            timeout_s=timeout_s,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

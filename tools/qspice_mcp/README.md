# QSPICE Headless Circuit Simulation MCP Server (`qspice_mcp`)

A lightweight, reusable **Model Context Protocol (MCP)** server for running **QSPICE64** SPICE simulations headlessly, parsing `.qraw` binary waveforms into compact numeric summaries, measuring step-response timing, rendering clean matplotlib plots (linear transient/DC and log-x Bode AC), and executing non-destructive parameter sweeps.

## Architecture

| Layer | Module | Latency | What It Does |
| --- | --- | --- | --- |
| **Headless QSPICE Runner** | `runner.py` | ~0.2–5 s | Discovers `QSPICE64.exe`, lists `.cir` testbenches with title/analysis metadata, copies netlists into an isolated scratch directory, runs `QSPICE64.exe -o <log> <cir>`, and summarizes log errors/warnings. |
| **Binary `.qraw` Parser** | `qraw.py` | ~5–50 ms | Parses QSPICE real (`<f8`/`<f4`) and complex (`<c16`/`<c8`) `.qraw` binary waveforms directly via NumPy without dumping raw data into agent context. |
| **Waveform Metrics, Plotting & Sweeps** | `analysis.py` | ~10–300 ms | Computes time-weighted transient/DC metrics, AC Bode magnitude/phase + `-3 dB` crossings, 10–90% step timing/overshoot/settling, matplotlib PNG plots, and temporary-copy parameter sweeps. |
| **FastMCP Stdio Server** | `server.py` | — | Exposes 6 compact JSON MCP tools over stdio via `mcp.server.fastmcp.FastMCP`. |

## Prerequisites

- **Python 3.11+** with `mcp>=1.0.0`, `numpy>=1.24.0`, `matplotlib>=3.7.0`:
  ```powershell
  pip install -r tools/qspice_mcp/requirements.txt
  ```
- **QSPICE** (`QSPICE64.exe` installed at `C:\Program Files\QSpice\QSPICE64.exe`, on `PATH`, or pointed to via `QSPICE_EXE`).

## Available MCP Tools (6)

| Tool | Purpose |
| --- | --- |
| `list_sims(sim_dir=None)` | List available `.cir` files with first-line title, detected analysis directives (`.tran`, `.ac`, `.dc`, `.op`, `.step`), and `.param` declarations. |
| `run_sim(cir_path, timeout_s=60, out_dir=None)` | Run QSPICE64 headlessly on a scratch copy of `cir_path` (never modifying the original), returning `{ok, runtime_s, qraw_path, log_summary, signals}`. |
| `summarize_qraw(qraw_path, signals=None)` | Return compact numeric metrics per signal: `min`, `max`, `peak_to_peak`, `mean`, `rms`, `start`, `final` for real traces; `max_db`, `min_db`, `-3 dB` frequencies, and key decade magnitude/phase points for AC sweeps. |
| `measure_step(qraw_path, signal, low=None, high=None)` | Measure 10–90% rise/fall time, 10%/50%/90% crossing times, overshoot (%), ±2%/±1% settling times, and steady-state value. |
| `plot_waveforms(qraw_path, signals, x_range=None, out_png=None, title=None)` | Render a clean matplotlib PNG (auto linear with time scaling + dual V/I axes for transient/DC, or 2-panel log-x Bode plot for AC) and return its path. |
| `run_param_sweep(cir_path, param_name, values, measure_signal, timeout_s=120)` | Run a non-destructive sweep over temp copies of `cir_path` (supports `.param` update/insert or direct 2-terminal component value sweep) and return a compact comparison table. |

## Safety Guarantees

- **Original `.cir` files are never modified or overwritten.** `run_sim` and `run_param_sweep` always write temporary netlists, `.qraw`, `.log`, and default `.png` plots to a scratch directory (`%TEMP%\qspice_mcp` or `QSPICE_MCP_OUT_DIR`).
- **Graceful error reporting.** Missing `QSPICE64.exe`, missing netlists, timeouts, convergence failures, and unknown signal names return structured `{ok: false, error: ...}` responses instead of unhandled exceptions.

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "qspice": {
      "command": "python",
      "args": ["-m", "tools.qspice_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.qspice]
command = "python"
args = ["-m", "tools.qspice_mcp.server"]
startup_timeout_sec = 30

[mcp_servers.qspice.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `QSPICE_EXE` (or `QSPICE64_PATH`): explicit path to `QSPICE64.exe` if not in `C:\Program Files\QSpice\` or on `PATH`
- `QSPICE_SIM_DIR`: default directory for `list_sims()` and relative `.cir` filenames (defaults to `<repo>/hardware/sim/qspice`)
- `QSPICE_MCP_OUT_DIR`: override the default scratch directory (`%TEMP%\qspice_mcp`) for `.qraw`, `.log`, plots, and sweep temp files

## Running Manually (Smoke Test)

```powershell
python -m tools.qspice_mcp.server
```

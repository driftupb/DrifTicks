# KiCad 10 PCB Inspection, Geometry, Impedance & DRC MCP Server (`kicad_pcb_mcp`)

A lightweight, reusable, **strictly read-only** **Model Context Protocol (MCP)** server for inspecting **KiCad 10** `.kicad_pcb` and `.kicad_pro` files — covering board summaries, physical stackup extraction, `PCB_GROUP` boundary tracing, inter-group MST ratsnest crossing scoring, closed-form stackup impedance calculations, `kicad-cli` DRC auditing, and crisp layer PNG rendering.

## Architecture

| Layer | Coverage | Latency | What It Does |
| --- | --- | --- | --- |
| **Pure-Python S-Expr & `.kicad_pro` Parser** | Stackup, layers, nets, netclasses | ~5–25 ms | Parses `(setup (stackup ...))`, `(layers ...)`, `(net ...)`, and `.kicad_pro` `net_settings` directly with zero KiCad startup overhead. |
| **KiCad 10 `pcbnew` Subprocess Bridge** | Footprints, pads, tracks, vias, zones, `PCB_GROUP`s | ~0.5–1.5 s cold (~1 ms cached) | Invokes KiCad 10's bundled `python.exe` (`pcbnew`) in a read-only subprocess so the MCP server runs in any Python 3.11+ venv. Caches snapshots by `(path, mtime, size)`. |
| **Geometry & Impedance Engine** | Boundaries, MST crossings, Hammerstad/CPWG/diff-pair | ~5–50 ms | Traces intra-group copper exits, scores inter-group ratsnest crossings & bbox overlaps, and solves microstrip/CPWG/differential trace widths from the actual board stackup. |
| **Official `kicad-cli` + PyMuPDF + Compositor** | DRC, layer PNGs, dark viewport composites, 3D raytracing & boundary cards | ~1–6 s | Runs `kicad-cli pcb drc`, `pcb export pdf`, and `pcb render` against ephemeral `%TEMP%` project copies (zero `.lck` files in repo) and renders crisp dark-viewport shots, studio/ortho 3D renders, and 4-sided group boundary diagrams. |

> **Safety Guarantee:** All tools are **strictly READ-ONLY** on `.kicad_pcb` and `.kicad_pro` files. Before invoking `kicad-cli`, the target board and project files are staged into an isolated temp directory (`%TEMP%\kicad_pcb_mcp`) and cleaned up automatically so `kicad-cli` can never leave `~*.kicad_pro.lck` files in the live workspace or hang on OneDrive sync.

## Prerequisites

- **Python 3.11+** with `mcp>=1.0.0` and `PyMuPDF>=1.24.0` (`pip install -r tools/kicad_pcb_mcp/requirements.txt`)
- **KiCad 10** (auto-discovered at `C:\Program Files\KiCad\10.0\bin\python.exe` and `C:\Program Files\KiCad\10.0\bin\kicad-cli.exe`; override via `KICAD_PYTHON_PATH` / `KICAD_CLI_PATH`)

## Available MCP Tools (11)

| Tool | Speed | Purpose |
| --- | --- | --- |
| `summarize_board(pcb_path)` | ~1 s / ~1 ms cached | Compact JSON summary of footprints, tracks, vias, zones, groups, ungrouped items, board outline bbox, copper layers, and physical stackup (dielectrics, `Er`, copper oz, solder mask). |
| `list_groups(pcb_path)` | ~1 s / ~1 ms cached | Lists every `PCB_GROUP` (index, name, label, bbox, footprint count, main ICs/connectors, internal track/via/zone counts) plus ungrouped footprints. |
| `list_netclasses(pcb_path_or_pro)` | ~15 ms | Reads `.kicad_pro` netclasses (track width, clearance, diff-pair width/gap, via sizes, wildcard patterns) and counts mapped nets from `.kicad_pcb`. |
| `extract_group_boundaries(pcb_path, anchor_ref="U1", exclude_power=True)` | ~20 ms | Finds every `PCB_GROUP` sharing signal nets with `anchor_ref`, traces intra-group copper to each net's outermost exit pad/TP, and returns per-edge (`N/E/S/W`) order + unwrapped 1D clockwise sequence. |
| `score_ratsnest_crossings(pcb_path, exclude_power=True)` | ~30 ms | Builds Euclidean MST per inter-group signal net and reports total crossings, total wirelength (mm), group bbox overlaps, and top 10 crossing-hotspot nets & group pairs. |
| `calc_impedance_from_stackup(pcb_path, target_z0=50.0, target_zdiff=100.0, layer="F.Cu", ref_layer="In1.Cu")` | ~10 ms | Computes single-ended microstrip (bare & solder-mask coated), CPWG, and edge-coupled differential microstrip trace widths/gaps directly from the board stackup (Hammerstad-Jensen / Ghione-Naldi / IPC-2141). |
| `run_drc_summary(pcb_path, severity="all")` | ~2 s | Runs `kicad-cli pcb drc --format json --severity-all` on a staged `%TEMP%` copy and returns violation counts by rule ID, unconnected count, and concise offending-item summaries. |
| `export_layer_png(pcb_path, layers, bbox=None, dpi=150, out_png=None)` | ~1.5 s | Exports selected layers to 1:1 PDF via `kicad-cli pcb export pdf` and renders a crisp PNG (auto-cropped to board outline or zoomed to `bbox=[xmin,ymin,xmax,ymax]` mm) via PyMuPDF. |
| `render_viewport_shot(pcb_path, layers, bbox=None, width_px=2400, annotate_nets=True, show_vias=True, out_png=None)` | ~3 s | High-resolution dark KiCad viewport composite with translucent multi-layer copper, bright vector-highlighted tracks, gold PTH & silver via rings, drill cutouts, and net-name overlays. |
| `render_pcb_3d(pcb_path, preset="studio_3q", side="top", rotate=None, zoom=1.0, width=1600, height=900, out_png=None)` | ~3–6 s | Raytraced 3D render via `kicad-cli pcb render` with tuned `studio_3q`, `studio_3q_transparent`, and `ortho` lighting presets (resolves `${KIPRJMOD}` in `%TEMP%` so project 3D models render cleanly). |
| `render_group_boundaries_png(pcb_path, anchor_ref="U1", out_png=None)` | ~1 s | Renders a 4-sided group-boundary card overview & unwrapped 1D clockwise exit sequence PNG for `anchor_ref` and all connected `PCB_GROUP`s. |

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "kicad_pcb": {
      "command": "python",
      "args": ["-m", "tools.kicad_pcb_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.kicad_pcb]
command = "python"
args = ["-m", "tools.kicad_pcb_mcp.server"]
startup_timeout_sec = 60

[mcp_servers.kicad_pcb.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `KICAD_PYTHON_PATH`: explicit path to KiCad's bundled `python.exe` (default auto-detects KiCad 10/9/8)
- `KICAD_CLI_PATH`: explicit path to `kicad-cli.exe` / `kicad-cli`
- `KICAD_PCB_MCP_TEMP_DIR`: custom scratch directory for temporary DRC/PDF/PNG files (default `%TEMP%\kicad_pcb_mcp`)

## Running Manually (Smoke Test)

```powershell
python -m tools.kicad_pcb_mcp.server
```

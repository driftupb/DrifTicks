# KiCad 10 Schematic, Library & Footprint MCP Server (`kicad_sch_lib_mcp`)

A clean, reusable, **read-only-by-default** **Model Context Protocol (MCP)** server for inspecting, auditing, diffing, and visually rendering **KiCad 10** schematics (`.kicad_sch`), symbol libraries (`.kicad_sym`), footprint libraries (`.pretty` / `.kicad_mod`), 3D model links, and vendor `LIB_*.zip` archives.

## Architecture

| Layer | Latency | What It Does |
| --- | --- | --- |
| **Pure-Python S-Expression Inspector** (`lib_inspect.py`) | ~5–80 ms | Reuses `tools/kicad/organize_kicad_libs.py` (`parse`, `children`, `walk`, `value`) to search built-in & project symbols/footprints, extract exact pin tables + `extends` chains, inspect pad geometry/courtyards, and verify 3D `(model ...)` paths on disk. |
| **KiCad 10 CLI & Schematic Verifier** (`sch_verify.py`) | ~1–10 s | Invokes `kicad-cli` in isolated temp directories (never littering the repo) for live netlist export/diffing, JSON ERC summaries, `compact_sch.audit_schematic` layout/constraint checks, and PyMuPDF (`fitz`) PDF-to-PNG page/crop rendering. |
| **Footprint Spec Auditor & Overlay Plotter** (`footprint_audit.py`) | ~20–250 ms | Audits `.kicad_mod` pads, pitch, spans, exposed pads, and courtyard clearance against datasheet nominal specs (`pass`/`warn`/`fail` millimeter deltas) and renders millimeter-scaled matplotlib overlays for visual toe/heel verification. |
| **Safe Dry-Run ZIP Importer** (`zip_import.py`) | ~20 ms | Read-only dry-run preview of SamacSys/Mouser `LIB_*.zip` archives using `organize_kicad_libs.py` normalization rules, reporting symbols, footprints, 3D models, and disk conflicts before any write occurs. |

## Prerequisites

- **Python 3.11+** with dependencies (`pip install -r tools/kicad_sch_lib_mcp/requirements.txt`):
  - `mcp>=1.0.0`
  - `PyMuPDF>=1.24.0` (`fitz`, for `render_sch_page`)
- **KiCad 10** (`C:\Program Files\KiCad\10.0\bin\kicad-cli.exe` on Windows, or `kicad-cli` on `PATH`)

## Available MCP Tools (13)

| Tool | Speed | Purpose |
| --- | --- | --- |
| `search_symbols(query, lib_dir, max_results)` | ~20 ms | Search KiCad 10 built-in or project `.kicad_sym` libraries by name or `Lib:Symbol`. |
| `inspect_symbol_pins(lib_path, symbol_name)` | ~10 ms | Return exact pin table (`number`, `name`, `type`, `style`, `pos`, `hidden`, `unit`), `extends` chain, and all symbol properties. |
| `search_footprints(query, lib_dir, max_results)` | ~20 ms | Search KiCad 10 built-in or project `.pretty` footprint directories. |
| `inspect_footprint_pads(kicad_mod_path, kiprjmod_dir)` | ~10 ms | Return exact pad coordinates, sizes, drills, layers, grouped X/Y spans, `F.Fab`/`F.CrtYd` bboxes, and 3D `(model ...)` resolution status. |
| `check_3d_links(pretty_dir, kiprjmod_dir)` | ~30 ms | Audit every `.kicad_mod` in a `.pretty` library for broken, missing, or non-portable absolute 3D model paths. |
| `plot_footprint_overlay(kicad_mod_path, expected_spec=None, out_png=None)` | ~200 ms | Render a millimeter-scaled matplotlib overlay of pads, segmented `F.Paste`, `F.Fab`, `F.SilkS`, and `F.CrtYd` with optional green datasheet nominal pad/body/EP outlines for toe/heel verification. |
| `audit_land_pattern_spec(kicad_mod_path, expected_spec)` | ~15 ms | Compare footprint pad width, length, pitch, inner/outer span, exposed pad, body, and courtyard clearance against datasheet nominal specs, returning structured `pass`/`warn`/`fail` millimeter deltas. |
| `export_netlist_summary(sch_path, out_net, ref_prefix, net_prefix)` | ~3 s | Export live netlist via `kicad-cli` (staged in `%TEMP%`) and return compact grouped BOM + net-to-pin summary. |
| `diff_netlists(baseline_net, current_net)` | ~40 ms | Exact diff of components, properties (`Value`, `Footprint`, `MPN`, `Datasheet`, `lib_id`), and net-to-pin connectivity (`zero_electrical_drift`). |
| `run_erc_summary(sch_path, severity)` | ~3 s | Run `kicad-cli sch erc --format json` (staged in `%TEMP%`) and return counts by rule ID + concise list of violations. |
| `audit_schematic_constraints(sch_path, netlist_path, min_passive, forbid_packages, ...)` | ~5 s | Wraps `compact_sch.audit_schematic` (wire crossings, symbol/GND collisions, missing BOM fields, footprint existence) plus configurable passive-size and package-type policy checks. |
| `render_sch_page(sch_path, page, dpi, crop_bbox, out_png)` | ~4 s | Export PDF via `kicad-cli sch export pdf` (staged in `%TEMP%`) and render the requested page (or `[x0, y0, x1, y1]` crop) to PNG via PyMuPDF. |
| `plan_vendor_zip_import(zip_path, target_lib_dir, library_name=None, model_prefix)` | ~20 ms | Strictly read-only dry-run preview of symbols, footprints, 3D models, and disk conflicts inside a SamacSys/Mouser `LIB_*.zip` (auto-infers `library_name` when omitted). |

## Safety Guarantees

- All inspection, audit, diff, render, and ZIP planning tools are **read-only** on project files — they never silently overwrite `.kicad_sch`, `.kicad_pro`, `.kicad_sym`, or `.kicad_mod`.
- Before invoking `kicad-cli`, each schematic tree (`*.kicad_sch`, `.kicad_pro`, and `sym-lib-table` with `${KIPRJMOD}` rewritten) is staged into an isolated temp directory (`%TEMP%/kicad_sch_lib_mcp`, override via `KICAD_MCP_TEMP_DIR`) and cleaned up automatically, guaranteeing `kicad-cli` can never leave `~*.kicad_pro.lck` files in the live workspace or hang on OneDrive sync.

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "kicad_sch_lib": {
      "command": "python",
      "args": ["-m", "tools.kicad_sch_lib_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.kicad_sch_lib]
command = "python"
args = ["-m", "tools.kicad_sch_lib_mcp.server"]
startup_timeout_sec = 60

[mcp_servers.kicad_sch_lib.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `KICAD_CLI_PATH`: explicit path to `kicad-cli.exe` / `kicad-cli` (defaults to `C:\Program Files\KiCad\10.0\bin\kicad-cli.exe` or `PATH`)
- `KICAD10_SYMBOL_DIR`, `KICAD10_FOOTPRINT_DIR`, `KICAD10_3DMODEL_DIR`: override KiCad 10 built-in share directories
- `KICAD_MCP_TEMP_DIR`: override temp directory for `kicad-cli` intermediate outputs and rendered PNGs

## Running Manually (Smoke Test)

```powershell
python -m tools.kicad_sch_lib_mcp.server
```

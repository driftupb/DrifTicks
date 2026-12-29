# KiCad 10 Deterministic PCB Layout Authoring & Optimization MCP Server (`kicad_pcb_author_mcp`)

Companion **authoring, combinatorial placement, PDN verification, and routing-bridge** MCP server to the strictly read-only [`kicad_pcb_mcp`](../kicad_pcb_mcp/README.md).

## Interface-driven placement

For a fresh, rectangular, front-side layout, use `plan_from_interfaces` as an alternative to rigid cluster floorplanning. The tool returns proposed poses in mm and degrees without writing a board. Stage the project and its project rules in scratch first. Give all locked parts and IC/oscillator anchors fixed poses. Keep board-specific coordinates in the experiment.

- `fixed` maps each reference to `[x, y, angle]` in KiCad coordinates. Use multiples of 90 degrees. The planner rejects boards containing tracks or vias. Check zones, cutouts, keepouts and connector overhang separately.
- `intent.owners` maps members to anchors. `intent.links` contains terminal pairs such as `{"from":"U1.1","to":"R1.1","max_mm":3,"role":"source","weight":10}`. Each pair must share a connected non-ground net. Distance means Euclidean pad-center separation. Weight affects candidate preference and cannot excuse a missed limit.
- Capacitor assignment uses compatible rails, sheet hierarchy, pin usage and stable reference order. Check the returned bindings. Inference cannot determine the designer's intended owner from a global rail alone. Provide explicit links for exceptional cases. Banks of at least five free two-pad capacitors can use a joint CP-SAT solve. Test points follow the functional parts.
- `corridors` contains reserved rectangles `[left, top, right, bottom]` in mm. Pass the applicable rectangles to `add_decoupling_fanout_and_planes` too. Before routing, use `audit_electrical_links` with the original intent, the returned `bindings` and the empty corridors. It reloads the board and checks the assigned pins and conservative courtyard, pad, via and track bounds. Copper pours are outside this check. Remove occupied corridors from later checks after adding their intended traces.

### Optional rear probe banks

Pass `probe_banks` to `plan_from_interfaces` for explicitly selected front-side test pads on a new staging board. Each entry has a name, board-coordinate center, rows ordered as viewed from the back and an optional pitch in mm. For example, `[{"name":"Debug","center":[72,80],"rows":[["TP1","TP2"],["TP3","TP4"]],"pitch":4.5}]`. The planner reverses the X order for the physical back view. Keep these references out of `fixed`. Only unlocked, single centered SMD pads up to 1.1 mm with small courtyards are supported. The planner tests nearby bank translations against through holes and other banks. Reserve space separately for fixtures or enclosures.

Use the returned layer with each pose when applying operations. Recheck F.Cu and B.Cu after saving. Use `include_plane_probes=True` in `add_decoupling_fanout_and_planes` to include single-pad probes on the selected plane nets in the via pass. Slow signal and local supply probes still require their own routing. Check for skipped pads, probe access, DRC and connection status. The solver does not infer a signal's bandwidth or choose measurement points on the user's behalf.

Inspect `ok`, `unconstrained`, `outside`, `links` and `bindings` before using `apply_board_ops` on a scratch copy. Inspect skipped fanouts and run KiCad DRC with zone refill and schematic parity on the saved board. Check ignored tests, project exclusions, netclasses and custom rule precedence. The placement checks cannot establish electrical performance or fabrication readiness.

Run the isolated unit suite with `python -B -m unittest tools.kicad_pcb_author_mcp.test_intent`. Restart the MCP server to load changes in an already running session.

## Philosophy: Semantic Intent (LLM) + Deterministic Solvers (Python / OR-Tools / KiCad 10)

Rather than asking an LLM to guess raw `(x, y)` coordinates, `kicad_pcb_author_mcp` implements a **7-stage deterministic pipeline**:

| Stage | Tools | Engine |
| --- | --- | --- |
| **0. Stackup, DRC & Netclasses** | `list_stackup_presets`, `apply_stackup_and_drc_preset`, `calc_current_capacity`, `setup_pcb_netclasses` | JLC3313/JLC7628/2L presets, `.kicad_dru` generator, Hammerstad-Jensen/IPC-2141 impedance + IPC-2152 trace & via current sizing |
| **1. Clustering & Block Reuse** | `extract_clusters_and_blocks` | Hierarchical sheet + netlist partitioning (excluding global planes) + exact `networkx` VF2 structural graph isomorphism for repeated channels |
| **2. Local IC-Cluster Placement** | `solve_local_cluster`, `replicate_cluster_layout` | **Google OR-Tools CP-SAT** (`AddNoOverlap2D`, discrete `0.1 mm`/`0.05 mm` grid, `0/90/180/270°`, attached decoupling via-landing halos, linear L1 + half-perimeter compactness) |
| **3. Global Macro Floorplanning** | `solve_floorplan` | **Multi-Start Simulated Annealing** over rigid cluster boxes directly minimizing exact MST ratsnest crossings, wirelength, overlap, and zone violations; emits `boundary_groups` for `cubemx2_mcp.optimize_pinout_crossings` |
| **4. Tier-1 Fanout & QSPICE PDN** | `add_decoupling_fanout_and_planes`, `sim_pdn_from_placement` | Locked short-stub + GND via fanout, solid `In1.Cu`/`In2.Cu` zones, and rule-of-thumb RLC extraction (stackup $L'$, Goldfarb via $L$, MLCC ESL/ESR + DC bias) $\to$ headless `qspice_mcp` AC impedance sweep |
| **5. Bulk Routing & DRC** | `run_freerouting` | KiCad 10 `ExportSpecctraDSN` $\to$ headless FreeRouting CLI $\to$ `ImportSpecctraSES` $\to$ `ZONE_FILLER` $\to$ `kicad-cli pcb drc` |
| **6. Silkscreen RefDes & Arrows** | `place_refdes_and_arrows` | **OR-Tools CP-SAT** Point-Feature Label Placement (avoiding pads/vias/edges) with automatic `F.SilkS` leader-line chevron callout arrows for crowded passives |
| **Low-Level Atomic Ops** | `inspect_rich_board`, `apply_board_ops` | Subprocess KiCad 10 `pcbnew` worker with true `F.CrtYd`/`B.CrtYd` extraction and `.lck`-checked atomic writes |

## Safety Guarantees

- **Non-destructive by default:** Every mutation tool writes to an explicit `output_pcb` path (or `%TEMP%\kicad_pcb_author_mcp\staged_boards` if omitted) and refuses to overwrite any directory containing a KiCad `.lck` file unless `force=True`.
- **Zero lock-file leaks:** Read-only extraction and staged CLI verification never touch live `hardware/` directories.

## Prerequisites

- **Python 3.11+** (`pip install -r tools/kicad_pcb_author_mcp/requirements.txt`)
- **KiCad 10** (`C:\Program Files\KiCad\10.0\bin\python.exe` and `kicad-cli.exe`)
- *(Optional, Stage 4 PDN sweep)* **QSPICE64** (`qspice_mcp`)
- *(Optional, Stage 5 bulk autoroute)* **Java 17+** + `freerouting.jar` (auto-discovered in KiCad 3rdparty plugins or via `FREEROUTING_JAR`)

## MCP Client Registration

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "kicad_pcb_author": {
      "command": "python",
      "args": ["-m", "tools.kicad_pcb_author_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.kicad_pcb_author]
command = "python"
args = ["-m", "tools.kicad_pcb_author_mcp.server"]
startup_timeout_sec = 60

[mcp_servers.kicad_pcb_author.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

## Running Tests & Benchmarks

```powershell
python -m tools.kicad_pcb_author_mcp.test_mcp
```

See [`tools/kicad/KICAD_PCB_LAYOUT_GUIDE.md`](../kicad/KICAD_PCB_LAYOUT_GUIDE.md) for the complete end-to-end headless PCB layout methodology and benchmark results.

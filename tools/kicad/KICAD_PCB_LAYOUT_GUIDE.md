# KiCad 10 Deterministic Headless PCB Layout Guide

This guide documents the repeatable, solver-driven workflow for executing **headless PCB layout** in **KiCad 10** using [`kicad_pcb_author_mcp`](../kicad_pcb_author_mcp/README.md) paired with read-only [`kicad_pcb_mcp`](../kicad_pcb_mcp/README.md), [`cubemx2_mcp`](../cubemx2_mcp/README.md), and [`qspice_mcp`](../qspice_mcp/README.md). It is written for both **human engineers** and **future AI agents**.

---

## 1. Core Methodology: Semantic Intent vs. Deterministic Geometry

LLMs should **never guess raw `(x, y)` coordinates** for PCB footprints or tracks. Instead:
- **The LLM** reads `requirements.md`, datasheets, and schematic semantics (`extract_power_tree`, `detect_subcircuits`) and compiles **declarative engineering constraints** (stackup preset, rail currents, target impedances, hot-loop nets, analog/digital zones, paired differential passives, decoupling max radii, locked mechanicals).
- **Deterministic solvers** execute all spatial optimization:
  1. **Google OR-Tools CP-SAT (`AddNoOverlap2D`)** for local IC-cluster placement (`5–35` passives around one locked anchor IC).
  2. **VF2 Graph Isomorphism** (`networkx`) for detecting and stamping copy-pasted channels (e.g., 4× ADC front-end channels, 3× BNC buffers).
  3. **Multi-Start Simulated Annealing** for inter-group macro floorplanning directly minimizing exact MST ratsnest crossings.
  4. **Deterministic Tier-1 Micro-Routing** (decoupling stub+via fanout, solid planes, critical diff/hot-loop copper) **locked** before FreeRouting bulk routing.
  5. **QSPICE Rule-of-Thumb PDN Verification** from actual placed `(x, y)` + stackup $L'$ + Goldfarb via $L$.
  6. **OR-Tools CP-SAT Point-Feature Label Placement** for RefDes placement with automatic `F.SilkS` leader arrows.

```text
Schematic (.kicad_sch) + Requirements
  │
  ▼ [Stage 0] bootstrap stackup & rules
  ├─ apply_stackup_and_drc_preset (JLC3313 4L + .kicad_dru)
  ├─ calc_current_capacity (IPC-2152) + calc_impedance_from_stackup
  └─ setup_pcb_netclasses (.kicad_pro)
  │
  ▼ [Stage 1] partition & detect repeated channels
  └─ extract_clusters_and_blocks -> JSON Placement Spec + VF2 isomorphic families
  │
  ▼ [Stage 2] local IC-cluster placement (OR-Tools CP-SAT)
  ├─ solve_local_cluster (0.1mm grid, courtyard + GND via halo + pin-side align)
  └─ replicate_cluster_layout (stamp canonical CH1 onto CH2..CH4)
  │
  ▼ [Stage 3] global macro floorplanning (Multi-Start SA)
  ├─ solve_floorplan (exact MST crossings + zero overlap + zone affinity)
  └─ (optional) cubemx2_mcp.optimize_pinout_crossings <-> re-rotate border clusters
  │
  ▼ [Stage 4] Tier-1 fanout + QSPICE PDN Gate
  ├─ add_decoupling_fanout_and_planes (locked GND vias + In1.Cu/In2.Cu pours)
  └─ sim_pdn_from_placement -> QSPICE64 AC Z_PDN(f) sweep & anti-resonance audit
  │
  ▼ [Stage 5] Tier-2 bulk routing & DRC closure
  ├─ run_freerouting (ExportSpecctraDSN -> freerouting.jar -> ImportSpecctraSES -> ZONE_FILLER)
  └─ kicad_pcb.run_drc_summary (target: 0 errors, 0 unconnected)
  │
  ▼ [Stage 6] silkscreen RefDes & callout arrows + visual verification
  ├─ place_refdes_and_arrows (CP-SAT PFLP + automatic F.SilkS leader arrows)
  └─ kicad_pcb.render_viewport_shot + render_pcb_3d
```

---

## 2. Exact Step-by-Step Playbook for Agents

### Stage 0 — From-Scratch Bootstrap, Mandated 4L Stackup, DRC & Netclasses
**Mandated 4-Layer Stackup (`JLCPCB_4L_JLC3313_1oz`):**
- **L1 (`F.Cu`):** Signal / Power
- **L2 (`In1.Cu`):** Solid `GND` plane
- **L3 (`In2.Cu`):** Solid `+3V3` plane
- **L4 (`B.Cu`):** Signal

1. **From a bare `.kicad_sch` (zero manual KiCad GUI import):** Call `bootstrap_board_from_schematic(sch_path, output_pcb, width_mm=100, height_mm=100, corner_radius_mm=4.0, stackup_preset="JLCPCB_4L_JLC3313_1oz", corner_mounting_holes={...}, edge_connectors=[...])`.
   - Exports live netlist via staged `kicad-cli`, loads every `.kicad_mod` from `fp-lib-table` + KiCad 10 libraries, generates rounded-corner `Edge.Cuts`, applies JLC3313 stackup + `.kicad_dru`, and locks corner mounting holes and edge-assigned connectors (e.g. BNCs on `S`, all other connectors on `N`).
2. Run `setup_pcb_netclasses(pro_path, pcb_path, power_rails=[...], controlled_impedances=[...])` to size every rail via IPC-2152 and controlled-impedance nets via `calc_impedance_from_stackup`.

### Stage 1 — Functional Clustering & Isomorphic Block Detection
Run `extract_clusters_and_blocks(path)` on either `.kicad_sch` (early planning) or `.kicad_pcb`:
- Automatically excludes global plane nets (`GND`, `+3V3`, etc.) so unrelated passives do not collapse into one cluster.
- Binds decoupling capacitors to their parent IC power pins.
- Runs exact **VF2 graph isomorphism** to discover identical blocks (`ISO_*`) with exact `ref_map` dictionaries (e.g., `DrifTicks` 3× BNC buffers `U11/U12/U20`; `daq-shield-rev-2` 4× analog input channels `J201..J204`).
- **Agent review step:** Inspect the returned clusters and add any domain-specific overrides before Stage 2:
  - `hot_loop_nets`: switching converter `SW`/`LX` nodes and input-cap loops (weighted 4×).
  - `paired_components`: differential or matched pairs (enforces collinearity + identical rotation).
  - `side_preferences`: e.g. `{"R1": "E"}` to force connector-side series terminators toward an edge.
  - `keep_order`: monotone X/Y ordering for sequential bus resistors.

### Stage 2 — Local IC-Cluster Placement (`solve_local_cluster` + `replicate_cluster_layout`)
For each active IC cluster (typically 4–30 passives):
1. **Combine LLM Semantic Intent with CP-SAT:** Never run `solve_local_cluster` blindly without compiling human/EE intent into `semantic_rules`:
   - `{"kind": "adjacent_indicator", "ref": "D2", "side": "E", "parallel_to_anchor": True}` — keeps status LEDs hugging & aligned along the IC they monitor.
   - `{"kind": "serviceable", "ref": "R80", "extra_clearance_mm": 1.0, "side": "N", "between": ["U13", "U22"]}` — places 0 Ω ammeter links / solder jumpers out in the open between upstream & downstream blocks with probe/iron clearance.
   - `{"kind": "inline_corridor", "refs": ["D5", "R32", "JP1"], "to_ref": "J8", "max_lateral_mm": 7.0}` — forces ESD protection and bus termination strictly into the flow corridor between driver and connector (zero loop-back / illegal stubs).
2. Call `solve_local_cluster(pcb_path, anchor_ref, passive_refs, grid_mm=0.1, respect_board_obstacles=True, use_external_net_gravity=True, include_anchor_power_rails=True, semantic_rules=..., output_pcb=...)`.
   - Enforces **per-layer (`F.Cu`/`B.Cu`/PTH) disjunctive hard non-overlap** against every other footprint on the board + strict `Edge.Cuts` containment.
   - Pulls passives connected to external connectors/ICs toward their exact external pad coordinates (`use_external_net_gravity=True`).
   - Preserves pad-to-IC edges for non-GND rails on `anchor_ref` (`+5V`, `+3V3`, `VOUT`) so pull-ups and jumpers orient directly toward their IC pins.
   - Extends every shunt-to-GND capacitor's courtyard outward on its `GND` side by `decoupling_via_halo_mm` (`0.85 mm`) so dedicated GND vias always fit.
3. **Mandatory Placement Verification Gate:** Always refill zones (`fill_zones=True`), run `kicad_pcb.run_drc_summary(severity="error")`, and verify **0 `courtyards_overlap`**, **0 `shorting_items`**, **0 `clearance`**, and **0 `solder_mask_bridge`** before proceeding—and visually inspect `render_viewport_shot`!
4. For isomorphic families (`isomorphic_clusters`), solve **only the canonical instance once**, then stamp it onto every replicate via `replicate_cluster_layout(pcb_path, source_anchor, target_anchor, ref_map, ...)`.

### Stage 3 — Global Macro Floorplanning (`solve_floorplan`)
1. Pass all solved cluster groups into `solve_floorplan(...)` with board-edge connectors in `locked_clusters`, `corridor_mm=1.5` (routing highways between blocks), and optional `zone_targets` (e.g., analog West, switching/digital East).
2. The SA engine directly minimizes exact **MST ratsnest crossings** + weighted wirelength + hard zero-overlap & board containment.
3. **Optional Pinout Co-Optimization:** Pass `mcu_anchor_cluster="CL_U5"` to receive `pinring_boundary_groups`, then feed directly into `cubemx2_mcp.optimize_pinout_crossings` when MCU pins are still assignable.

### Stage 4 — Tier-1 Dual-Plane Fanout (`GND` + `+3V3`), Planes & QSPICE PDN Gate
**Never let FreeRouting handle decoupling vias, switching hot loops, or coupled differential pairs.**
1. Run `add_decoupling_fanout_and_planes(pcb_path, plane_nets=["GND", "+3V3"], add_gnd_plane_layer="In1.Cu", add_pwr_plane_layer="In2.Cu", pwr_plane_net="+3V3", fill_zones=True, ...)`:
   - Drops locked short stubs + vias on **BOTH** `GND` pads (to L2 `In1.Cu`) **and** `+3V3` pads (to L3 `In2.Cu`) of capacitors, pours/refills both planes cleanly, and optionally places perimeter GND stitching vias.
2. Pre-route and lock any switching regulator hot loops and high-speed differential pairs (`apply_board_ops` with `locked: true`).
3. Run `sim_pdn_from_placement(pcb_path, rail_net, target_ic_ref, target_impedance_ohm=0.5, run_qspice=True)`:
   - Derives $L' = Z_0 \sqrt{\varepsilon_{\text{eff}}} / c$ from the actual board stackup, Goldfarb via inductance $L_{\text{via}}$, MLCC package ESL/ESR + DC-bias derating, and plane cavity capacitance.
   - Executes a headless QSPICE64 AC sweep (`1 kHz – 500 MHz`) and flags anti-resonance peaks or excessive cap-to-pin mounting inductance. Tighten `decoupling_max_dist_mm` or adjust bypass values if `max_z_pdn_ohm > target_impedance_ohm`.

### Stage 5 — FreeRouting Bulk Route & DRC Closure
1. Call `run_freerouting(pcb_path, output_pcb, max_passes=20, fill_zones_after=True, run_drc=True)`.
   - Exports Specctra `.dsn` via KiCad 10 `pcbnew` (Tier-1 locked tracks/vias remain fixed obstacles).
   - Runs headless `freerouting.jar` (auto-discovered in KiCad 3rdparty plugins or via `FREEROUTING_JAR`), imports `.ses`, refills zones via `ZONE_FILLER`, and executes `kicad-cli pcb drc`.
   - If `freerouting.jar` is not yet installed, cleanly exports `.dsn` and prints the exact Java CLI invocation.

### Stage 6 — Silkscreen RefDes & Callout-Arrow Placement
1. Call `place_refdes_and_arrows(pcb_path, char_size_mm=0.80, enable_callout_arrows=True, output_pcb=...)`.
   - Uses CP-SAT PFLP to place RefDes in conflict-free adjacent courtyard slots (never touching exposed pads, vias, or board edges).
   - Automatically switches crowded passives to open silkscreen pockets with crisp `F.SilkS` leader lines + chevron arrowheads.
2. Run final verification gates:
   - `kicad_pcb.run_drc_summary` (`0` errors, `0` unconnected)
   - `kicad_pcb.render_viewport_shot` (full board + critical cluster crops)
   - `kicad_pcb.render_pcb_3d` (`studio_3q` + `ortho` top/bottom)

---

## 3. Known-Good Reference Benchmarks (`DrifTicks-REV1.1` & `daq-shield-rev-2`)

Validated directly against hand-laid [`DrifTicks-REV1.1.kicad_pcb`](../../hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb) (257 footprints, 213 nets, 4L 100×100 mm) and [`daq-shield-rev-2.kicad_sch`](../../../../01_Academic/Research/CONTI-2/Analiza%20Vibratii%20-%20Chestii%20Alex/hardware/electronics/daq-shield/daq-shield-rev-2/hardware/kicad/daq-shield-rev-2.kicad_sch) (322 components, 287 nets):

- **VF2 Isomorphic Block Detection:**
  - `DrifTicks-REV1.1.kicad_pcb`: automatically detected `ISO_U11` (3× identical 5-component BNC buffer blocks: `U11`, `U12`, `U20`).
  - `daq-shield-rev-2.kicad_sch`: automatically detected `ISO_J201` (4× identical 9-component analog input channels: `J201`, `J202`, `J203`, `J204`).
- **Stage-2 CP-SAT Local Cluster Solver vs. Hand-Laid `DrifTicks-REV1.1` (`0.1 mm` grid, 0 overlaps across all 8 clusters):**

| Cluster | Active IC | Passives | Local L1 Wirelength (Hand → CP-SAT) | BBox Area (Hand → CP-SAT) | Overlaps |
| --- | --- | ---: | ---: | ---: | ---: |
| `CL_U19` | `LAN8742A` (QFN-25 PHY) | 23 | `210.6 → 181.7 mm` (**-14.0%**) | `1010.9 → 498.9 mm²` (**-50.6%**) | 0 |
| `CL_U22` | `TPS259630` (eFuse) | 10 | `61.3 → 49.9 mm` (**-18.6%**) | `123.3 → 183.1 mm²` (+48.4%) | 0 |
| `CL_U13` | `LDL212DR` (LDO) | 8 | `48.1 → 30.4 mm` (**-36.8%**) | `120.8 → 111.1 mm²` (**-8.0%**) | 0 |
| `CL_U16` | `TCAN1472` (CAN-FD) | 9 | `74.4 → 55.6 mm` (**-25.2%**) | `186.8 → 139.1 mm²` (**-25.5%**) | 0 |
| `CL_U7` | `DAC70501` (16-bit DAC) | 11 | `294.5 → 47.7 mm` (**-83.8%**) | `902.3 → 108.6 mm²` (**-88.0%**) | 0 |
| `CL_U11` | `74LVC2G34` (BNC Buf) | 4 | `15.8 → 12.9 mm` (**-17.8%**) | `42.6 → 51.5 mm²` (+20.9%) | 0 |
| `CL_U1` | `MAX-M10M` (GNSS) | 8 | `97.0 → 33.9 mm` (**-65.1%**) | `276.5 → 233.5 mm²` (**-15.5%**) | 0 |
| `CL_Y1` | `10 MHz Osc` | 7 | `31.1 → 31.2 mm` (+0.1%) | `151.5 → 91.9 mm²` (**-39.4%**) | 0 |

- **Stage-3 SA Floorplanner:** Eliminated `6 → 0` macro overlaps (`396.0 → 0.0 mm²`) and `2.06 → 0.0` out-of-bounds score with `0` inter-group crossings in `4.5 s`.
- **Stage-4/5/6 Verification:** `5/5` U19 decoupling caps auto-fanned with locked GND vias, headless QSPICE64 PDN AC sweep ran live on `+3V3` (`L'=0.220 nH/mm`, `Z_max @ U5 = 0.234 Ω` PASS vs `Z_max @ U19 = 3.455 Ω @ 500 MHz`), `489 KB` Specctra `.dsn` exported cleanly from KiCad 10, and CP-SAT RefDes placed `9` adjacent labels + `10` automatic `F.SilkS` callout arrows (`30` segments) with zero pad collisions.

---

## 4. Safety & Operational Rules

- **Never overwrite live boards in-place without staging:** Always write solver outputs to a staging path (`output_pcb=...`), inspect via `render_viewport_shot` and `run_drc_summary`, and only promote once clean.
- **Close KiCad GUI before touching `.kicad_pro`:** `setup_pcb_netclasses` and `apply_board_ops` automatically abort if a `.lck` file is present.
- **Run the unified offline verification suite** after any tooling change:
  ```powershell
  python tools/run_all_mcp_tests.py
  ```

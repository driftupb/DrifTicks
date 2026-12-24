# KiCad 10 Programmatic Schematic Workflow Guide

This guide documents the complete, repeatable workflow used to build, style, and verify the **DrifTicks** KiCad 10 schematics programmatically. It is written for both **human engineers** and **future AI agents** so anyone can reproduce ERC-clean, netlist-verified, compact schematics end-to-end without guessing.

> **Start here if you want working code immediately:** run [`tools/kicad/example_minimal_block.py`](example_minimal_block.py) into a scratch directory. It builds a complete `5V -> 3.3V` LDO block, writes matching `.kicad_pro` / `sym-lib-table` / `fp-lib-table` files, runs `audit_schematic()` (`0` ERC errors, `0` warnings, `0` collisions), verifies the exported netlist, and renders a PNG.

---

## 1. Tooling Inventory & Architecture

### Pipeline Overview
```text
Vendor Datasheets / ZIPs ──► [1. PyMuPDF (fitz)] Extract pinouts & figure PNGs
                         ──► [2. kicad-cli fp/sym upgrade] Import into DrifTicks library
                         ──► [3. Mouser Search API] Pick in-stock MPNs (>= 0603, no BGA/LGA)
                                        │
                                        ▼
Netlist & Rules (.kicad_pro) ──► [4. JSON net_settings] Wire colors, widths, netclass patterns
                                        │
                                        ▼
Python Builder Script        ──► [5. compact_sch.py (CompactSchBuilder)] Emit .kicad_sch
                                        │
                                        ▼
Verification Loop            ──► [6. audit_schematic() + kicad-cli + fitz]
                                     ├─ kicad-cli sch erc --severity-all (0E / 0W)
                                     ├─ kicad-cli sch export netlist (pin-by-pin check)
                                     ├─ Geometric collision checks (GND/wire/symbol)
                                     ├─ BOM & package constraint checks (>= 0603, on-disk FP)
                                     └─ kicad-cli sch export pdf -> PNG + 2x zoom crops
```

### Committed Files (`tools/kicad/`)
| File | Purpose |
|---|---|
| `organize_kicad_libs.py` | S-expression parser/serializer (`parse`, `dump`, `children`, `value`) reused across all scripts, plus reference library-organization helpers. |
| `compact_sch.py` | Core schematic engine: `CompactSchBuilder` (symbol embedding, `extends` flattening, relative pin placement, decoupling banks, channel routing, auto 4-way junction wire splitting) and `audit_schematic()` (ERC, netlist export, collision checks, BOM/footprint validation). |
| `bom_consolidator.py` | Project BOM consolidation utility. For schematic generation, only its `discover_mouser_key()` helper is reused to read `MOUSER_API_KEY` from environment / Windows registry / `.env` without printing or committing secrets. |
| `example_minimal_block.py` | Clean, self-contained runnable template showing the exact `CompactSchBuilder` + `audit_schematic()` + PDF/PNG render pattern on a `5V -> 3.3V` LDO block. |
| `KICAD_SCHEMATIC_GUIDE.md` | This end-to-end reference guide. |

### External Tools & Environment
- **Python:** 3.13+ with `PyMuPDF` (`fitz`) and `requests` (for Mouser API).
- **KiCad 10 CLI:** `C:\Program Files\KiCad\10.0\bin\kicad-cli.exe`
- **KiCad 10 Built-in Libraries:**
  - Symbols: `C:\Program Files\KiCad\10.0\share\kicad\symbols`
  - Footprints: `C:\Program Files\KiCad\10.0\share\kicad\footprints`
- **Project Libraries:** `hardware/libraries/kicad/DrifTicks.kicad_sym`, `DrifTicks.pretty/`, and `3dmodels/` (registered via project `sym-lib-table` and `fp-lib-table`).

### Scratch-Only vs. Committed Scripts
Temporary one-off scripts, API caches, intermediate PDFs, PNG renders, and ERC/netlist reports live **outside the repo** (in a scratch folder) so the repository stays clean. During DrifTicks Rev 1–5 development, those scratch scripts fell into 6 small categories:
1. **PDF extraction (`extract_manual.py`, `search_manual.py`):** TOC search, targeted text extraction, and reference-figure PNG rendering via `fitz`.
2. **Library import (`setup_max_m10m_lib.py`, `build_drifticks_library.py`):** Unzipped vendor `LIB_*.zip` packages, rewrote 3D paths to `${KIPRJMOD}/../libraries/kicad/3dmodels/...`, built signal-flow-grouped symbols with collapsed power pins, and ran `kicad-cli fp/sym upgrade`.
3. **Mouser parametric lookup (`mouser_search*.py`):** Queried Mouser API for in-stock ≥ `0603` passives/discretes, cached JSON responses locally, and printed compact MPN/stock/price/datasheet tables.
4. **Net-class writer (`update_kicad_pro_full.py`):** Updated `net_settings` (`classes` + `netclass_patterns`) in `DrifTicks-REV1.kicad_pro`.
5. **Schematic generator (`generate_full_system_a2_v4.py`):** Used `CompactSchBuilder` to emit `DrifTicks-REV1.kicad_sch` (the exact pattern captured in `tools/kicad/example_minimal_block.py`).
6. **Auditing & visual crops (`verify_schematic.py`):** Ran `audit_schematic()`, parsed `erc.json` / `.net`, and rendered full-page + 2× zoom PNGs via `fitz`.

---

## 2. Exact End-to-End Pipeline

### Step 1 — Extract Only Needed Datasheet Text & Reference Figures
Never dump entire PDFs into context. Use a short `fitz` script to inspect the TOC, pull only the pinout/electrical tables, and render specific reference schematic pages as PNGs:

```python
import fitz

doc = fitz.open("docs/datasheets/DS_LAN8742_00001989A.pdf")
# 1. Search TOC for pinout / reference schematic sections
for lvl, title, pg in doc.get_toc():
    if any(k in title.lower() for k in ("pin", "schematic", "application", "strap")):
        print(f"L{lvl} p.{pg}: {title}")

# 2. Render only the reference figure page (1-indexed page 31 -> index 30)
doc[30].get_pixmap(dpi=150).save("scratch/fig_3_23.png")
```

### Step 2 — Import & Upgrade Vendor Symbols, Footprints, and 3D Models
1. Place custom/vendor footprints into `hardware/libraries/kicad/DrifTicks.pretty/` and 3D models into `hardware/libraries/kicad/3dmodels/`.
2. Rewrite any absolute/vendor 3D model path inside `.kicad_mod` to a project-relative path:
   `${KIPRJMOD}/../libraries/kicad/3dmodels/<ModelName>.stp`
3. Upgrade the footprint **directory** (not individual `.kicad_mod` files) and symbol library to KiCad 10 format:

```powershell
& "C:\Program Files\KiCad\10.0\bin\kicad-cli.exe" fp upgrade --force "hardware\libraries\kicad\DrifTicks.pretty"
& "C:\Program Files\KiCad\10.0\bin\kicad-cli.exe" sym upgrade "hardware\libraries\kicad\DrifTicks.kicad_sym"
```

4. Register the project libraries in `hardware/DriftTicks-REV1/sym-lib-table` and `fp-lib-table` using `${KIPRJMOD}/../libraries/kicad/...`.
5. **Custom symbol design rules:**
   - **Prefer KiCad 10 built-in generics** (`Device:R`, `Device:C`, `Device:L`, `Device:LED`, `Device:FerriteBead_Small`, `74xGxx:*`, `Connector:*`, `Mechanical:*`, `power:*`) for all standard supporting parts.
   - **Reorder pins on custom ICs** so their Y-order is monotone with external blocks (e.g., `STDC14` `SWDIO`/`SWCLK`/`SWO`/`NRST` and `USB-C` `D-`/`D+` align dead-straight with `STM32` pins; MagJack `TD±`/`RD±` align dead-straight with PHY `TX±`/`RX±`).
   - **Collapse duplicate `VDD` / `GND` pins** by stacking duplicates at the exact same `(x, y)` with `(hide yes)`. Keep the single visible primary pin as `power_in` and set every hidden stacked duplicate pin to `passive` so KiCad ERC never reports `multiple_net_names` while preserving every physical pin in the netlist.

### Step 3 — Verify Real, In-Stock MPNs via Mouser Search API
Reuse `discover_mouser_key()` from `tools/kicad/bom_consolidator.py` (never print, log, or commit the key). Filter candidates by stock > 0, active lifecycle, package ≥ `0603`, no BGA/LGA, and mainstream families (Murata, YAGEO, KEMET, Panasonic, TI, Microchip, Wurth, onsemi):

```python
import sys, requests
sys.path.insert(0, "tools/kicad")
from bom_consolidator import discover_mouser_key

api_key = discover_mouser_key()
resp = requests.post(
    f"https://api.mouser.com/api/v1/search/keyword?apiKey={api_key}",
    json={"SearchByKeywordRequest": {"keyword": "49.9 ohm 1% 0603 YAGEO", "records": 10, "searchOptions": "InStock"}},
    timeout=15,
).json()

for p in resp.get("SearchResults", {}).get("Parts", []):
    mpn = p.get("ManufacturerPartNumber", "")
    stock = p.get("Availability", "")
    price = (p.get("PriceBreaks") or [{}])[0].get("Price", "")
    ds = p.get("DataSheetUrl", "")
    if "0603" in p.get("Description", "") or "0603" in mpn:
        print(f"{mpn:<24} | {stock:<18} | {price:<8} | {ds}")
```

Every placed non-power component must carry five BOM properties: `Reference` (`U` not `IC`), `Value`, `Footprint` (verified to exist on disk), `MPN`, and `Datasheet` (direct URL).

### Step 4 — Configure `.kicad_pro` Net Classes (`net_settings`)
> **Important:** Close the project in KiCad GUI before editing `.kicad_pro` externally; otherwise KiCad GUI will overwrite `net_settings` on save.

Define explicit `wire_width` (mils) and `schematic_color` in `<Project>.kicad_pro`. Notice the **leading slash rule**: global power symbols (`GND`, `+3V3`, `+1V8`, `+5V`) have **no** leading `/`, while local labels on the root sheet **do** require a leading `/` (`/RF_*`, `/ETH_*`, `/CAN_*`):

```json
{
  "net_settings": {
    "classes": [
      {"name": "Default", "wire_width": 8,  "schematic_color": "rgba(0, 0, 0, 0.0)"},
      {"name": "GND",     "wire_width": 24, "schematic_color": "rgb(0, 0, 0)"},
      {"name": "PWR_5V",  "wire_width": 24, "schematic_color": "rgb(190, 20, 60)"},
      {"name": "PWR_3V3", "wire_width": 24, "schematic_color": "rgb(210, 35, 35)"},
      {"name": "ETH_MDI", "wire_width": 16, "schematic_color": "rgb(0, 120, 170)"},
      {"name": "CAN_DIFF","wire_width": 18, "schematic_color": "rgb(200, 90, 0)"}
    ],
    "netclass_patterns": [
      {"pattern": "GND",     "netclass": "GND"},
      {"pattern": "+5V",     "netclass": "PWR_5V"},
      {"pattern": "+3V3",    "netclass": "PWR_3V3"},
      {"pattern": "/ETH_TD*","netclass": "ETH_MDI"},
      {"pattern": "/ETH_RD*","netclass": "ETH_MDI"},
      {"pattern": "/CAN_P",  "netclass": "CAN_DIFF"},
      {"pattern": "/CAN_N",  "netclass": "CAN_DIFF"}
    ]
  }
}
```

### Step 5 — Generate the `.kicad_sch` with `CompactSchBuilder`
See [`tools/kicad/example_minimal_block.py`](example_minimal_block.py) for the complete runnable script. The core layout pattern is:

1. **Top-down power, left-to-right signals:** Power OR-ing and cascaded LDOs (`+5V` → `+3V3` → `+1V8`) sit across the top; host connectors (`USB-C`, `STDC14`, `RJ45/PHY`) sit left of the MCU; downstream blocks (`DPLL/Clocks`, `CAN-FD`, `Status LEDs`) sit right of the MCU with `BNCs` on the far right; self-contained subsystems (`GNSS`) sit below; grounded M3 mounting holes and 1:1 matched `2.0 mm` GND TestPoints line the bottom strip.
2. **Register symbols once:** `sch.register("Device", "R")` for KiCad built-ins; `sch.register("DrifTicks", "LDL212DR", lib_path=PROJ_SYM)` for project symbols.
3. **Place anchor IC, then build outward relatively:** Use `place()` for the main IC, then `place_by_pin()` to abut series passives (`0 mm` gap) and align branches directly on pin Y coordinates.
4. **Decoupling banks & GND:** Use `pack_decoupling_bank()` (with explicit `sch.junction()` on each tap into an existing rail) and `gnd_on_pin(pin_xy, drop=0.0)` so `GND` triangles sit directly on pins (or 1 grid step away). Keep decoupling caps placed *above* ICs at least `2.54 mm` clear of the IC top border so their `GND` triangles never clip the IC body.
5. **Direct pin-to-pin wiring & uniform pair spacing:** Connect every signal with continuous wires (`wire()`, `poly()`, `route_channel()`), keeping differential/bus pairs (`I2C`, `USB`, `CAN`, `ETH_MDI`, `UART`) at uniform `2.54 mm` pitch. Terminate pending host stubs with a `2.0 mm` TestPoint or place the local label right at the wire endpoint.
6. **Hide `PWR_FLAG` text:** `sch.pwr_flag(x, y)` satisfies ERC on passive-fed power rails without visual clutter.
7. **Write out:** `sch.write(OUT_SCH)` automatically runs `_split_wires_at_junctions()` so every 4-way intersection is properly split for KiCad GUI and netlist export.

### Step 6 — Run the Full Verification Loop
Run `audit_schematic()` at the bottom of your generator script (or via CLI commands below) and inspect **every** gate:

```powershell
# 1. KiCad ERC (all severities -> JSON)
& "C:\Program Files\KiCad\10.0\bin\kicad-cli.exe" sch erc --severity-all --format json --output scratch\erc.json hardware\DriftTicks-REV1\DrifTicks-REV1.kicad_sch

# 2. Export Netlist (MANDATORY: read back rails, diff pairs, decoupling caps, and TPs!)
& "C:\Program Files\KiCad\10.0\bin\kicad-cli.exe" sch export netlist --output scratch\out.net hardware\DriftTicks-REV1\DrifTicks-REV1.kicad_sch

# 3. Export PDF for visual PNG & 2x zoom-crop inspection
& "C:\Program Files\KiCad\10.0\bin\kicad-cli.exe" sch export pdf --output scratch\out.pdf hardware\DriftTicks-REV1\DrifTicks-REV1.kicad_sch
```

**Mandatory Pass Gates (`audit_schematic` + visual check):**
| Gate | Target | What It Catches |
|---|---|---|
| `erc_errors` / `erc_warnings` | **0 / 0** | Unconnected pins, undriven power rails, missing footprints, dangling wire stubs |
| **Exported `.net` netlist check** | **100% verified** | Missing junctions (orphaned decoupling caps), accidental shorts (`CAN_P`/`CAN_N`), disconnected TVS diodes |
| `gnd_wire_collisions` | **0** | `GND` triangles touching unrelated wires |
| `symbol_wire_collisions` | **0** | TestPoint circles, resistor bodies, or IC rectangles intersecting unrelated wires |
| `symbol_symbol_collisions` | **0** | `GND` triangles clipping IC bodies, overlapping passives/connectors |
| `constraint_violations` | **0** | Missing BOM fields, footprints missing on disk, passives `< 0603`, disallowed BGA/LGA |
| **Visual PNG + 2× zoom crops** | **Clean** | Overlapping `Ref`/`Value` text, net labels bumping wires, heading or title-block collisions |

---

## 3. Reference Template (`tools/kicad/example_minimal_block.py`)
Run the committed reference template directly to test your environment or copy it as the starting point for a new schematic:

```powershell
python tools/kicad/example_minimal_block.py --out-dir "$env:TEMP\kicad_example_block"
```

It exercises `register()`, `place()`, `place_by_pin()`, `pack_decoupling_bank()`, `gnd_on_pin()`, `route_channel()`, `power()`, `pwr_flag()`, `label()`, `heading()`, `note()`, `write()`, `audit_schematic()`, PDF export, and PNG rendering — and asserts `0` ERC errors, `0` warnings, `0` collisions, and `0` constraint violations.

---

## 4. Plain-Language Troubleshooting Table

| Problem | Cause | Fix |
|---|---|---|
| **4-way wire intersection is disconnected in KiCad GUI / netlist** | KiCad treats two unbroken crossing wires with a `(junction)` on top as unconnected unless the wires actually end at the junction coordinate. | Solved automatically by `_split_wires_at_junctions()` inside `CompactSchBuilder.write()`. Always verify via exported `.net` netlist. |
| **Decoupling cap is missing from power rail in `.net` netlist** | A vertical stub from `pack_decoupling_bank()` meets a continuous horizontal rail without a `(junction)` at the T-intersection. | Place an explicit `sch.junction(cap_x, rail_y)` at every tap into a continuous wire, and check the exported netlist pin count. |
| **Off-grid ERC errors (`pin_not_connected` by 0.02 mm)** | Python `:.4g` formatting rounds `121.92` to `121.9`, silently shifting pins off the `1.27 mm` / `2.54 mm` grid. | Always use `fmt()` from `compact_sch.py` (exact fixed-precision decimal trimming) and `round(..., 4)` in math. |
| **ERC `multiple_net_names` on collapsed power/GND pins** | Stacking multiple `power_in` pins at the same `(x, y)` confuses KiCad ERC when hidden duplicates are also `power_in`. | Keep the single visible primary pin as `power_in` and set all hidden stacked duplicate pins to `passive`. |
| **ERC fails or built-in symbol renders blank in `.kicad_sch`** | KiCad library symbols using `(extends "ParentSym")` are not self-contained when copied into `(lib_symbols ...)`. | Always register symbols via `CompactSchBuilder.register()`, which calls `extract_embedded_symbol()` to flatten inheritance. |
| **Horizontal passive text is rotated sideways or upside down** | In KiCad 10, a `rot=90` passive needs property angle `90` to keep text horizontal; `rot=180` flips text justification onto the body. | Use `rot=0` (vertical) or `rot=90` (horizontal) for non-polarized passives (`R`, `C`, `L`); avoid `rot=180`. |
| **`kicad-cli` ignores `.kicad_pro` net colors or `sym-lib-table`** | `kicad-cli` only loads `.kicad_pro` when its filename stem exactly matches `.kicad_sch`, and looks for `sym-lib-table` / `fp-lib-table` in the schematic's directory. | Keep `<Name>.kicad_sch` and `<Name>.kicad_pro` stems identical and place `sym-lib-table` / `fp-lib-table` beside them. |
| **`kicad-cli fp upgrade` fails on a `.kicad_mod` file** | `kicad-cli fp upgrade` expects a `.pretty` library directory, not a single footprint file. | Pass the `.pretty` directory: `kicad-cli fp upgrade --force path\to\Lib.pretty`. |
| **ERC `unconnected_wire_endpoint` on a labeled stub** | A wire stub has a net label in the middle, leaving its far tip dangling with no pin or label. | Terminate pending stubs with a `2.0 mm` TestPoint, or place the local label at the exact endpoint `(x, y)` of the stub. |
| **Random missing wires/GND after editing a generator script** | Calling `sch.elements.pop()` or slicing `sch.elements` removes previously appended primitives (each helper may append 1–3 elements). | Never mutate `sch.elements` directly; write clean final placements and delete unused draft code. |

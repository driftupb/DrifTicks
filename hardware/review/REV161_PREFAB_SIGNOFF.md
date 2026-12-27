# DrifTicks-REV1 (rev161) — Pre-Fab Hardware Review & Sign-Off Pack

- **Target Project:** `hardware/DriftTicks-REV1/DrifTicks-REV1.kicad_pro` (strictly read-only; all KiCad 10 CLI checks executed in isolated `%TEMP%\dt_signoff_check\`)
- **MCU / Firmware Target:** `STM32H725ZET6` (LQFP-144) — `software/firmware/DrifTicks-REV1-STM32H725ZET6/DrifTicks-REV1-STM32H725ZET6.ioc`
- **Fab Target:** JLCPCB 4-Layer Standard (ENIG, green solder mask)
- **Overall Verdict:** **CONDITIONAL GO** — Electrical, VCAP, SCH↔PCB↔IOC parity, 3D model resolution, and Mouser BOM are **100% clean**, with **1 remaining DRC error (`via_dangling` on `CAN_P`)** and **1 duplicate GND via (`holes_co_located`)** to delete in KiCad PCB Editor before freezing Gerbers/CPL.

---

## 1. Electrical & Mechanical Gate Checks (Isolated Temp Copy)

### 1.1 Schematic ERC (`kicad-cli sch erc --format json --severity-all`)
| Metric | Result | Status |
| --- | --- | --- |
| Hierarchical sheets checked | 10 | PASS |
| Errors | **0** | PASS |
| Unwaived warnings | **0** | PASS |
| Exclusions / waivers | 0 | PASS |

### 1.2 PCB DRC (`kicad-cli pcb drc --format json --severity-all`)
Live `.kicad_pro` JLCPCB 4L+ design rules verified:
- `min_track_width`: `0.10 mm` | `min_clearance`: `0.10 mm` | `min_copper_edge_clearance`: `0.10 mm`
- `min_via_diameter`: `0.25 mm` | `min_via_annular_width`: `0.075 mm` | `min_through_hole_diameter`: `0.20 mm`
- `min_hole_to_hole`: `0.20 mm` | `min_hole_clearance`: `0.10 mm` | `solder_mask_to_copper_clearance`: `0.09 mm`

| Gate Category | Count | Status |
| --- | --- | --- |
| **Unconnected ratsnest items** | **0** | **PASS (VCAP tie verified)** |
| **Schematic parity violations** | **0** | **PASS** |
| **Copper-to-edge / Clearance / Silk-over-pad / Drill & Annular-ring** | **0** | **PASS** |
| **DRC Errors** | **1** | **FIX BEFORE GERBER** |
| **DRC Warnings** | **11** | **1 fix recommended, 10 cosmetic/benign** |

**Exact Breakdown of the 12 DRC Items:**

| Rule ID | Severity | Count | Location / Details | Disposition |
| --- | --- | --- | --- | --- |
| `via_dangling` | **Error** | 1 | `Via [CAN_P]` at `(112.500, 42.500) mm` (`F.Cu–B.Cu`) — connected on only one layer | **Must fix:** remove dangling via before Gerber export |
| `holes_co_located` | Warning | 1 | Two stacked `Via [GND]` at `(122.500, 87.500) mm` (`F.Cu–B.Cu`) | **Recommended fix:** delete duplicate via to prevent fab drill double-hit |
| `silk_overlap` | Warning | 2 | `R57` reference text overlapping `R57` `F.Silkscreen` body at `(152.652, 53.923) mm` | Cosmetic — optional nudge |
| `silk_edge_clearance` | Warning | 8 | `J3, J4, J5, J11` (2 segments each at `Y = 137.9 mm` vs `Edge.Cuts`) | Benign — expected overhang for edge-mount BNC outlines (clipped by fab) |

### 1.3 VCAP Compliance Verification
- **Net:** `/[3] Project Architecture/MCU - STM32H725, USB-C & STDC14/VCAP`
- **Connected pads (6/6):** `U5` pins `68`, `103`, `140` + `C29` (2.2 µF), `C78` (2.2 µF), `C79` (2.2 µF) — total `6.6 µF` distributed at all three VCAP pins per STM32H725 datasheet.
- **Copper routing:** 29 track/via segments tying all 3 VCAP pins and local 2.2 µF caps into a single continuous net with **0 unconnected items** (visually confirmed in `crop_stm32_fanout.png`).

### 1.4 SCH ↔ PCB ↔ CubeMX `.ioc` Parity & 3D Models
| Verification Check | Result | Status |
| --- | --- | --- |
| SCH ↔ PCB components | 276 SCH symbols ↔ 277 PCB footprints (`G***` = board-only `lib_PULSAR:Logo_Drift_N`) | **100% PASS** |
| Value / Footprint / DNP parity | 0 value, 0 footprint, 0 DNP mismatches (`R54, R55, R56` DNP in both SCH & PCB) | **100% PASS** |
| Pin-to-net parity | 0 mismatches across all 821 pads | **100% PASS** |
| CubeMX `.ioc` pin parity (`U5`) | **144/144 pins checked:** 45 power/dedicated, 63 unconnected, **36/36 active signals matched**, 0 conflicts, 0 unconfigured, 0 symbol mismatches | **100% PASS** |
| 3D model resolution | **194 / 194 (100%)** resolved, **0 missing** (83 footprints without 3D models are non-3D features: 77× `TP*`, 4× `H1–H4`, 1× `JP1`, 1× `G***`) | **100% PASS** |

---

## 2. Refreshed Visual Review Assets

1. **9 Raytraced 3D Renders (`2560×1440`, high quality):** `hardware/review/renders/01..09.png`
   - Visually verified `01_hero_3q_bnc_logo.png`, `08_closeup_stm32_drift.png`, and `09_closeup_rf_eth.png`:
     - `D1` (`SZESD7205DT5G` / `ESD7L5` SOT-723) seated cleanly on the GNSS RF path.
     - `SHT4x.wrl` and all 0603/IC 3D bodies cleanly seated; `R54–R56` correctly rendered as bare DNP ENIG pads.
     - Patched MagJack (`ARJM11D7-009-AB-EW2`) and USB-C receptacle STEP colors render in clean metallic silver-gray without specular blowout.
2. **High-Res PCB Viewport Screenshots:** `hardware/review/layout_shots/*.png` (via `tools/kicad/presets/drifticks_rev1_viewport.json`)
   - Visually verified `00_full_board_annotated.png` and `crop_stm32_fanout.png`:
     - Confirmed continuous `B.Cu` VCAP tie trace connecting `U5` pins `140–103–68` and `C78/C79/C29`.
     - Confirmed RMII length-matched meanders, USB-C differential pair routing, and full-board GND stitching via grid.
3. **10-Page Hierarchical Schematic PDF:** `hardware/review/DrifTicks-REV1_rev161_multisheet.pdf` (10 pages, exported from isolated temp copy).

---

## 3. Final Mouser BOM & Cart Cost (1-Board Order)

Exported via `kicad-cli sch export bom --exclude-dnp` (honoring KiCad 10's `Exclude from BOM` on `J1, J3–J5, J8, J11`, `H1–H4`, `JP1`, `TP1–TP91`, and `DNP` on `R54–R56`) and consolidated with `tools/mouser_bom_mcp` (`consolidate_bom_impl`).

> **Tooling note:** KiCad 10 `.net` exports encode `exclude_from_bom` and `dnp` as bare properties `(property (name "exclude_from_bom"))` without a `(value ...)` child; exporting via `kicad-cli sch export bom --exclude-dnp` ensures `J1, J3–J5, J8, J11` (including `J8` `S4B-XH-A(LF)(SN)`, currently 0 stock at Mouser) and `R54–R56` are cleanly excluded before Mouser consolidation.

| Order Profile | Unique MPNs | Total Pcs | OOS Parts | Lifecycle Issues | Total (RON) | Approx. EUR (`1 EUR ≈ 4.975 RON`) |
| --- | --- | --- | --- | --- | --- | --- |
| **1-Board Exact** (`attrition=0%`, no rounding) | 59 | 185 | **0** | **0** | **308.58 RON** | **~€62.03** |
| **1-Board + Hand-Solder Passive Spares** (`attrition=20%`, price-break tier rounding) | 59 | 323 (+138 spares) | **0** | **0** | **303.56 RON** | **~€61.02** |

*Ordering with 20% passive attrition + Mouser 10/50/100 tier rounding provides **138 extra hand-solder passive spares** while costing **5.02 RON (~€1.01) less** than exact quantities due to price breaks.*

### Top 10 Cost Drivers (1-Board Exact)
| MPN | Value | Qty | Unit (RON) | Ext (RON) | Mouser Stock |
| --- | --- | --- | --- | --- | --- |
| `STM32H725ZET6` | STM32H725ZET6 | 1 | 61.90 | 61.90 | 1,202 |
| `MAX-M10M-20B` | MAX-M10M-20B | 1 | 37.40 | 37.40 | 883 |
| `CDCE913PWR` | CDCE913PWR | 1 | 25.25 | 25.25 | 1,876 |
| `DAC60501MDGSR` | DAC60501MDGSR | 1 | 16.16 | 16.16 | 1,483 |
| `ARJM11D7-009-AB-EW2` | ARJM11D7-009-AB-EW2 | 1 | 15.94 | 15.94 | 2,127 |
| `XLH53V010.000000I` | XLH53V010.000000I | 1 | 11.66 | 11.66 | 732 |
| `GRM188R61E225KA12D` | 2u2 (0603) | 54 | 0.171 | 9.23 | 680,113 |
| `SHT40-AD1B-R2` | SHT40-AD1B-R2 | 1 | 9.15 | 9.15 | 63,038 |
| `M50-3600742` | STDC14 | 1 | 8.51 | 8.51 | 5,281 |
| `TCAN1472VDDFRQ1` | TCAN1472VDDFRQ1 | 1 | 8.29 | 8.29 | 102 |

---

## 4. Go / No-Go Checklist for Gerber, Drill & CPL Export

- [x] **ERC clean:** 0 errors, 0 unwaived warnings across 10 sheets.
- [x] **Ratsnest clean:** 0 unconnected items; all 6 VCAP pads tied on copper (`29` track/via items).
- [x] **JLCPCB 4L clearances & drills:** 0 clearance, copper-to-edge, silk-over-pad, or drill/annular-ring violations.
- [x] **SCH ↔ PCB ↔ CubeMX `.ioc` parity:** 100% component, footprint, value, DNP, pin-net, and 36/36 active MCU signal parity.
- [x] **3D models & visual review:** 194/194 3D models resolved; 9 raytraced renders, viewport crops, and 10-page schematic PDF refreshed and inspected.
- [x] **Mouser BOM ready:** 59 unique MPNs, 0 OOS, 0 lifecycle issues (`303.56 RON / ~€61.02` with 138 passive spares).
- [ ] **BLOCKER (1 item):** Delete dangling `CAN_P` via at `(112.500, 42.500) mm` (`via_dangling` DRC error).
- [ ] **RECOMMENDED (1 item):** Delete duplicate stacked `GND` via at `(122.500, 87.500) mm` (`holes_co_located` DRC warning).
- [ ] **OPTIONAL (cosmetic):** Nudge `R57` silkscreen reference at `(152.652, 53.923) mm` to clear `silk_overlap`.

Once the dangling `CAN_P` via (and duplicate `GND` via) are removed and DRC re-confirms **0 errors**, **DrifTicks-REV1 (rev161) is GO for JLCPCB 4L Gerber, Excellon drill, and CPL export.**

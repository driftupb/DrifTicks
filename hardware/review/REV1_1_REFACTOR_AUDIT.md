# DrifTicks REV1.1 — PCB-Frozen Schematic Refactor Audit (v3 Final)

**Date:** 2026-12-27  
**Revision:** `REV 1.1` (3.3 V-Only Option C, PCB-Frozen Documentation Pass v3)  
**Designer:** Alex Constantinescu | **Reviewer:** N/A  
**Deliverable PDF:** [DrifTicks-REV1.1_multisheet.pdf](file:///c:/Users/const/OneDrive/Documents/REORGANIZARE/Proiecte/03_OpenSource/DrifTicks/hardware/review/DrifTicks-REV1.1_multisheet.pdf) (11 × A3, pure white canvas, no grid)

---

## 1. PCB-Freeze & Verification Gate Summary

| Verification Gate | Result | Details |
|---|---|---|
| **KiCad ERC (`kicad-cli sch erc`)** | **PASS (0 / 0)** | **0 errors, 0 warnings, 0 violations** across all 11 sheets |
| **Component Count & RefDes Diff** | **PASS (0 diff)** | `258 → 258` components (`0` added, `0` removed, `0` RefDes or multi-unit letter changes) |
| **Footprint & MPN Diff** | **PASS (0 diff)** | `0` footprint changes, `0` MPN changes |
| **Pin-to-Net Connectivity Diff** | **PASS (0 diff)** | `216 → 216` nets; `0` lost pin-sets, `0` new pin-sets (100% electrical equivalence) |
| **Direct-Wired Net Name Preservation** | **PASS (100%)** | `CAN_TX`, `CAN_RX`, `CAN_STB`, `LED_1_RED`, `LED_2_GRN`, `LED_3_YEL`, `LED_4_RED`, `+5V`, `VDD_ANT_FILT`, `+3V3`, `GND`, `CLK_10M_HSE`, `CLK_50M_MAC`, `CLK_50M_PHY` retained exact original net names |
| **STM32CubeMX `.ioc` Pin Parity** | **PASS (36 / 36)** | `36/36` active MCU pins matched, `45` power/dedicated, `63` NC, `0` conflicts/issues |
| **Frozen REV 1.0 Baseline Safety** | **PASS** | `hardware/DriftTicks-REV1/` and `software/firmware/DrifTicks-REV1-STM32H725ZET6/` untouched; `0` `.lck` files |

---

## 2. Consolidated 11 × A3 Sheet Architecture

Eliminated old Sheet 11 (`07_CAN_LEDs_Mech.kicad_sch`) by consolidating its blocks into Sheets 5 and 6 while keeping every reference designator, footprint, and pin connection intact:

1. **Sheet 01** (`DrifTicks-REV1.1.kicad_sch`) — Cover & system overview (`11 × A3` index, status badge, timing targets, BOM/DNP conventions)
2. **Sheet 02** (`00_Block_Diagram.kicad_sch`) — System block diagram, timing path summary, VCXO 2nd-order loop filter plot (`27.6 Hz`, `-85.6 dB @ 10 kHz`), and start-up flowchart
3. **Sheet 03** (`00_Project_Architecture.kicad_sch`) — Hierarchical architecture (7 electrical sub-sheets, Sheets 4–10; reflects consolidated Sheets 5 & 6)
4. **Sheet 04** (`01_Power.kicad_sch`) — Continuous left-to-right power chain (`VBUS_USB/CAN → LM66100 → U22 TPS259630 → direct +5V wire → U13 LDL212DR → +3V3`), clean `C9`/`C41`/`D17`/`R73`/`D18` spacing, UVLO/OVLO/`I_LIM` design note & probe table
5. **Sheet 05** (`02b_MCU_Power.kicad_sch`) — `U5B` with tightly packed shoulder-to-shoulder direct-wired decoupling combs (`C25–C79`, repeated `2u2` values hidden with bank headers), compact `U5C` (63 NC pins), `H1–H4` M3 mounting holes, and dense `2×15` GND probe matrix (`TP55–61, TP65, TP69–90`, `"GND"` hidden)
6. **Sheet 06** (`02_MCU_USB_Debug.kicad_sch`) — `USB-C` + concise notes (left), `STDC14` (`J7`) + `U5A` (center), and **direct-wired CAN-FD** (`U16`, `J8`, `D5`, `JP1`, `R31–R33`, `C30–C31`, `TP47–TP48`) + **direct-wired Status LEDs** (`R37–R40`, `D6–D9`) on right
7. **Sheet 07** (`03_Ethernet.kicad_sch`) — `LAN8742A` on A3, clean single-line `49R9 1%` on `R42–R45`, horizontal `R46`, right-aligned `TP17–TP23` column (`TP24` inline on `Net-(U19-nRST)`), strap table & concise callouts
8. **Sheet 08** (`04_GNSS_Antenna.kicad_sch`) — `MAX-M10M` + active antenna supervisor (`U2`/`U3`/`U4`), **direct-wired `VDD_ANT_FILT`**, clean `FB1`/`C1`/`TP31`/`U3C`/`C7` clearances, state table & concise callouts
9. **Sheet 09** (`05_ClockTree_DPLL.kicad_sch`) — `DAC70501` (`+3V3` clear on pin 5), 2nd-order RC filter, `XLH53` VCXO, clean `U9` (`DrifTicks:74LVC1G34` — hidden sideways inner pin text, identical pins `1–5`), clean `Y2` (`DrifTicks:SG-210STF` — non-overlapping internal pin names), and `U23C` + `C82` pulled directly above `U23A`/`U23B` inside the 50 MHz RMII block
10. **Sheet 10** (`06_BNC_Outputs.kicad_sch`) — 4× 50 Ω BNC launch channels, `Rout ≈ 18 Ω` matching table (`1.65 Vpp` into `50 Ω`), and crisp side-by-side `DESIGN NOTE:` (straight vertical leader to `U20B`) and `LAYOUT NOTE:` (straight vertical leader to `D15`)
11. **Sheet 11** (`08_Revision_History.kicad_sch`) — Non-electrical chronological revision log (`0` footprints, `0` nets) with wide non-clipping columns and concise 2-line governance note

---

## 3. Expected Net-Name String Changes (PCBNew Sync Checklist)

Only **3 local hierarchical net strings** changed due to cross-sheet consolidation (all 3 have **100% identical pin sets** and match existing wildcard rules in `DrifTicks-REV1.1.kicad_pro`):

| Net | Pins | Previous Net String | Current Net String | `.kicad_pro` Rule Match |
|---|---|---|---|---|
| `VCAP` | 6 (`U5` 68/103/140, `C29/C78/C79`) | `/[3] Project Architecture/MCU - STM32H725, USB-C & STDC14/VCAP` | `/[3] Project Architecture/MCU - Power & Decoupling/VCAP` | `*/VCAP` → `ANALOG_VC` |
| `CAN_P` | 4 (`U16` 7, `J8` 3, `R32` 1, `D5` 1) | `/[3] Project Architecture/CAN-FD, Status LEDs & Mechanical/CAN_P` | `/[3] Project Architecture/MCU - STM32H725, USB-C & STDC14/CAN_P` | `*/CAN_*` → `CAN_BUS` |
| `CAN_N` | 4 (`U16` 6, `J8` 2, `JP1` 2, `D5` 2) | `/[3] Project Architecture/CAN-FD, Status LEDs & Mechanical/CAN_N` | `/[3] Project Architecture/MCU - STM32H725, USB-C & STDC14/CAN_N` | `*/CAN_*` → `CAN_BUS` |

### Required KiCad PCBNew Sync Procedure
1. Open `hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb` in KiCad PCB Editor.
2. Run **Tools → Update PCB from Schematic (`F8`)**.
3. **CHECK** **"Re-link footprints to schematic symbols based on their reference designators"** (required because `U5B`/`U5C`/`C25–C79`/`H1–H4`/`TP55–TP90` moved to Sheet 5 and CAN-FD/LEDs moved to Sheet 6).
4. Verify in the Change Summary that **0 footprints are added, 0 removed, 0 moved**, and only the 3 renamed local net strings above (`VCAP`, `CAN_P`, `CAN_N`) update on their existing pads/traces. Re-pour zones (`B`) and run DRC to confirm zero netclass/zone regressions.

---

## 4. Section 5 Audit Discrepancies (Frozen — No Nets/BOM Altered)

1. **Sheet 4 (`U22` eFuse `R71`):** BOM/schematic component remains `R71 = 1k` (`RC0603FR-071KL`, `I_LIM ≈ 0.91 A` typ). Note updated to document actual `1k` BOM value alongside the legacy `909 Ω` (`1 A`) reference without altering the part.
2. **Sheet 6 (Status LEDs `D6–D9`):** Preserved exact frozen PCB net-to-diode wiring (`PE2/LED_4_RED → R37 → D6`, `PE4/LED_3_YEL → R38 → D7`, `PE6/LED_2_GRN → R39 → D8`, `PC13/LED_1_RED → R40 → D9`) and flagged it explicitly in `CONSTRAINT: LED MAP (AUDIT #2)` on Sheet 6.
3. **Stale `TP51–54` note:** Removed stale text reference to non-existent `TP51–54` (zero TPs added/deleted).
4. **Sheet 5 (`TP55–TP90` header):** Corrected header text from legacy `TP55–108` to exact laid-out list `30× GND Probe Returns: TP55–61, TP65, TP69–90` (packed cleanly in a `2×15` matrix without renumbering).

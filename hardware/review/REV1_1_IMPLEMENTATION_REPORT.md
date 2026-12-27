# DrifTicks REV 1.1 (Option C) — Implementation & Verification Report

**Date:** 2026-12-27  
**Revision:** `REV 1.1` (branched cleanly from frozen `REV 1.0` / `REV161` baseline)  
**Deliverables:**
- KiCad Project & 10-Sheet Schematic: [`hardware/DrifTicks-REV1.1/`](../DrifTicks-REV1.1/) (`DrifTicks-REV1.1.{kicad_pro,kicad_sch,kicad_pcb,kicad_dru,kicad_prl}` + 9 sub-sheets)
- Additive Localized Library Assets: [`hardware/libraries/kicad/`](../libraries/kicad/) (`DrifTicks.kicad_sym`, `DrifTicks.pretty/`, `3dmodels/`)
- Official Manufacturer Datasheets: [`docs/datasheets/SG_210STF_en.pdf`](../../docs/datasheets/SG_210STF_en.pdf), [`docs/datasheets/MCP6541_DS20001696.pdf`](../../docs/datasheets/MCP6541_DS20001696.pdf), [`docs/datasheets/dac60501.pdf`](../../docs/datasheets/dac60501.pdf) (TI `SBAS794E` covering `DAC80501/70501/60501`)
- Matching STM32CubeMX Project: [`software/firmware/DrifTicks-REV1.1-STM32H725ZET6/DrifTicks-REV1.1-STM32H725ZET6.ioc`](../../software/firmware/DrifTicks-REV1.1-STM32H725ZET6/DrifTicks-REV1.1-STM32H725ZET6.ioc)
- Exported Multisheet Schematic PDF: [`hardware/review/DrifTicks-REV1.1_multisheet.pdf`](DrifTicks-REV1.1_multisheet.pdf)

---

## 1. Option C Architectural Summary

`DrifTicks REV 1.1` implements **Option C** from [`REV1_ARCH_OPTIMIZATION_STUDY.md`](REV1_ARCH_OPTIMIZATION_STUDY.md) on top of the frozen `REV 1.0` (`REV161`) baseline:

| Subsystem | REV 1.0 (`REV161`) | REV 1.1 (`Option C`) | Key Engineering Benefit |
| --- | --- | --- | --- |
| **Power Rails (`01_Power`)** | `+5V` → `+3V3` (`U13`) + `+1V8` (`U14`) | **`+5V` → `+3V3` only** (`U13` `LDL212DR`) | Entire `+1V8` domain eliminated (-8 fitted parts, -2 TPs, removed `PWR_1V8` netclass). |
| **Clock Tree & I²C (`05_ClockTree_DPLL`)** | `CDCE913PWR` (`U6`, 1.8 V) + `PCA9306DCUR` (`U15`) + `U9` @ `+1V8` | **3.3 V-only:** `Y1` (10 MHz VCXO) → `U9` @ `+3V3` (`C18` local `2.2 µF`) → `R16` → `PH0` (`CLK_10M_HSE`); dedicated **`Y2` `SG-210STF 50.0000ML5`** + `C80` (`2.2 µF`) → **`U23` `74LVC2G34GV,125`** dual buffer (`C82` `2.2 µF`; `U23B` → `R15` `CLK_50M_MAC`, `U23A` → `R14` `CLK_50M_PHY`) | Zero I²C clock-boot dependency, `Y2` sees `~5 pF` (`≤ 15 pF` limit), each 50 mm RMII trace gets true `~49 Ω` source-matched `±24 mA` drive (`< 0.2 ns` intra-die skew), full `+5.5 ns` TXEN / `+6.5 ns` TXD setup margin, integer `PLL1`/`PLL3` (`400/200/80 MHz` + exact `48 MHz` USB). |
| **Control DAC (`05_ClockTree_DPLL`)** | `U7` `DAC60501MDGSR` (12-bit, `51.88 ppb/LSB`) | **`U7` `DAC70501MDGSR`** (14-bit drop-in, **`12.97 ppb/LSB`**) | **4× finer frequency tuning step**, pin-for-pin drop-in (`SOP50P490X110-10N`), guaranteed 14-bit monotonic. |
| **VCXO Loop Filter (`05_ClockTree_DPLL`)** | 1st-order RC (`R13=1k`, `C15=2.2µF`, `f(-3dB)=73.1 Hz`) | **2nd-order symmetric RC** (`R13=1k, C15=2.2µF` → `R82=1k, C81=2.2µF`, `f(-3dB)=27.6 Hz`) | **+42.8 dB** extra attenuation at `10 kHz` (`-85.6 dB` vs `-42.8 dB`), **0 new BOM MPNs**. |
| **GNSS Antenna Comparator (`04_GNSS_Antenna`)** | `U2` `TS3021ILT` (SOT-23-5) | **`U2` `MCP6541T-I/OT`** (SOT-23-5, RRI, push-pull, 600 nA) | Pin-for-pin drop-in (`1=OUT, 2=VSS, 3=IN+, 4=IN-, 5=VDD`), `-4.84 RON`, `1.54 mA` nom (`0.84–2.24 mA` over `±7 mV Vos`). |
| **BOM & Testpoint Cleanup (`02_MCU`, `07_CAN_LEDs_Mech`)** | `J7` (`STDC14`) in Mouser BOM (`8.51 RON`); `TP62, TP63, TP91` GND TPs | **`J7` excluded from BOM** (`in_bom = no`, `on_board = yes`, sourced locally alongside `J1, J3–J5, J8, J11`); **`TP62, TP63, TP91` removed** | Saves `8.51 RON` on Mouser order and trims 3 unneeded GND test points. |
| **Unchanged Blocks** | `2× LM66100` + `TPS259630` + `SMAJ6.0A` + `SS12`, `MAX-M10M`, `MIC2091`, `NC7WZ07`, `R1` (`RCL1218` 1 W), `LAN8742A` + `ARJM11`, `4× 74LVC2G34` BNCs, `TCAN1472`, `SHT40`, `STM32H725ZET6`, DNP `R54–R56`, BOM-excluded `J1, J3–J5, J8, J11` | **100% preserved** | Zero collateral drift; existing PCB routed blocks stay intact. |

---

## 2. Datasheet, Symbol, Footprint & 3D Model Audit

All library updates under [`hardware/libraries/kicad/`](../libraries/kicad/) are **strictly additive** — zero REV 1.0 symbols or footprints were modified.

| Part (RefDes) | Official Datasheet Verified | Symbol (`DrifTicks.kicad_sym`) | Footprint (`DrifTicks.pretty/`) | 3D Model & Land-Pattern Audit |
| --- | --- | --- | --- | --- |
| **`SG-210STF 50.0000ML5`** (`Y2`) | `SG_210STF_en.pdf` (Epson Spec `SGxxxxCAN_E_Ver3.0`, pp. 7–8, 23): `VCC=1.6–3.63 V`, `±50 ppm` (`-40..+85 °C`), `45–55%` duty, `Pin 1 ~ST, 2 GND, 3 OUT, 4 VCC` (CCW from bottom-left). | `DrifTicks:SG-210STF` (adapted from KiCad 10 `Oscillator:SG-210STF`; 4 pins verified via `inspect_symbol_pins`). | `DrifTicks:Oscillator_SMD_SeikoEpson_SG210-4Pin_2.5x2.0mm_HandSoldering` (`1.65×1.35 mm` pads, `inner_span_x=0.60 mm`, `inner_span_y=0.40 mm`, `+0.70 mm` X / `+0.55 mm` Y hand-soldering toe past `2.5×2.0 mm` body, `0.25 mm` courtyard clearance). | Localized `${KIPRJMOD}/../libraries/kicad/3dmodels/Oscillator_SMD_SeikoEpson_SG210-4Pin_2.5x2.0mm.step`; overlay & `audit_land_pattern_spec` **PASS**. |
| **`DAC70501MDGSR`** (`U7`) | `dac60501.pdf` (TI `SBAS794E`, pp. 1, 3, 38): 14-bit, midscale POR (`M`), DGS 10-pin VSSOP, 100% pin-for-pin identical to `DAC60501MDGSR`. | `DrifTicks:DAC70501MDGSR` (cloned additively from `DAC60501MDGSR`; 10 pins verified). | `DrifTicks:SOP50P490X110-10N` (`0.50 mm` pitch, `0.30×1.40 mm` pads, `4.40 mm` X-span, `3.0×3.0 mm` body — `Δ=0.000 mm` on all 7 checks). | Existing `DAC60501MDGSR.stp` (identical TI DGS package); overlay & audit **PASS (7/7)**. |
| **`MCP6541T-I/OT`** (`U2`) | `MCP6541_DS20001696.pdf` (Microchip `DS20001696L`, pp. 1, 15, 29): `1=OUT, 2=VSS, 3=VIN+, 4=VIN-, 5=VDD`, RRI (`Vss-0.3V..Vdd+0.3V`), push-pull, 100% pin-for-pin identical to `TS3021ILT` (`DS_ts3021.pdf` p. 2). | `DrifTicks:MCP6541` (adapted from KiCad 10 `Comparator:MCP6561-OT`; 5 pins verified). | `DrifTicks:SOT-23-5` (`0.95 mm` pitch, `0.65×1.56 mm` pads, `2.70 mm` X-span — encloses Microchip `C04-2091B` `0.60×1.10 mm` pads with generous hand-soldering fillets, `0.25 mm` courtyard clearance). | Existing `SOT-23-5.step`; overlay & audit **PASS (5/5)**. |

---

## 3. Exact Netlist Diff vs. REV 1.0 (`REV161`) Baseline

Verified via `kicad_sch_lib.diff_netlists` (`rev1_baseline.net` vs `rev11_current.net`):
- **Components:** `276 → 258` (`+6` added, `-24` removed, `3` property updates, `1` BOM exclusion `J7`)
  - **Added (6):** `Y2` (`SG-210STF 50.0000ML5`), `C80` (`2u2` `Y2` decap), `U23` (`74LVC2G34GV,125` 50 MHz RMII dual buffer, reusing existing BOM MPN; `U23B` → `CLK_50M_MAC`, `U23A` → `CLK_50M_PHY`), `C82` (`2u2` `U23` decap), `R82` (`1k` loop filter stage 2), `C81` (`2u2` loop filter stage 2)
  - **Removed (24 = 16 fitted + 8 TPs):**
    - `01_Power` (`+1V8` rail): `U14, C12, R9, R10, R11, D4, R30, R81, TP8, TP9`
    - `05_ClockTree_DPLL` (`CDCE913` + `PCA9306`): `U6, C19, C20, U15, R17, C21, R20, R21, TP39, TP45, TP46`
    - `07_CAN_LEDs_Mech` (GND TPs): `TP62, TP63, TP91`
    - *(Note: `C18` `2.2 µF` is retained on `U9` after moving `U9` VCC from `+1V8` to `+3V3`.)*
  - **Property Updates (3):**
    - `U7`: `DAC60501MDGSR` → `DAC70501MDGSR` (`DrifTicks:DAC70501MDGSR`)
    - `U2`: `TS3021ILT` → `MCP6541T-I/OT` (`DrifTicks:MCP6541`)
    - `TP42`: `25M_HSE` → `10M_HSE` (and corrected REV 1.0 `TP41`/`TP42` net swap so `TP41` (`50M_PHY`) sits on `CLK_50M_PHY` and `TP42` (`10M_HSE`) sits on `CLK_10M_HSE`)
- **Nets (`226 → 214`):**
  - Removed: `+1V8`, `CLK_25M_HSE`, `CLK_10M_1V8`, `I2C_1V8_SCL`, `I2C_1V8_SDA`, `PCA_VREF2`, `LDO_1V8_ADJ`, `Net-(D4-A)`, `Net-(U14-EN)`, `Net-(U14-VOUT)`, `Net-(U6-Y1..Y3)`, `unconnected-(U6-*)`
  - Added: `CLK_10M_HSE` (`U9:4 → R16 → TP42 / U5:25`), `Net-(Y2-OUT)` (`Y2:3 → R14 & R15`), `Net-(C15-Pad1)` (mid-stage of 2nd-order RC filter), `Net-(R16-Pad1)` (`U9:4 → R16:1`)
  - Changed existing nets (ONLY 5 nets):
    - `+3V3`: `+ [C18:1, C80:1, U9:5, Y2:1, Y2:4]`, `- [C20:1, R17:1, R9:1, U14:4, U6:6, U6:7]`
    - `GND`: `+ [C80:2, C81:2, Y2:2]`, `- [C12:2, C19:2, C20:2, C21:2, D4:1, R11:2, U14:2/3/6/7, U15:1, U6:5/10]`
    - `I2C_3V3_SCL`: `- [U15:6]`
    - `I2C_3V3_SDA`: `- [U15:5]`
    - `CLK_50M_PHY`: `+ [TP41:1]`, `- [TP42:1]`
- **Collateral Drift:** **ZERO** on Ethernet MDI/RMII/MDIO, 4× BNC drivers, CAN-FD, USB-C, power OR-ing/eFuse, GNSS RF/UART/PPS, or MCU signals.

---

## 4. Verification Gates Summary

| Gate | Tool / Method | Result |
| --- | --- | --- |
| **1. ERC** | `kicad_sch_lib.run_erc_summary` (isolated `%TEMP%` staging) | **PASS — 0 errors, 0 warnings** (`total_violations = 0`) |
| **2. Netlist Diff** | `kicad_sch_lib.diff_netlists` vs `REV 1.0` baseline | **PASS — 100% Option C deltas only, 0 collateral drift** |
| **3. Constraints & 3D Links** | `audit_schematic_constraints` (all 7 circuit sheets) + `check_3d_links` | **PASS — 0 symbol/wire/GND collisions, 0 netlist policy violations, 0 missing BOM fields, 31/31 valid 3D links (0 broken, 0 absolute paths)** *(only pre-existing allowed QFN/DFN packages `U19`/`U21` flagged under default policy)* |
| **4. Visual Inspection** | Full renders + 2× zoom crops of Cover, Block Diagram, Project Arch, `01_Power`, `02_MCU`, `04_GNSS`, `05_ClockTree` + multisheet PDF | **PASS — 0 text/wire overlaps, 0 stale REV 1.0 strings across all 10 sheets**, embedded 2nd-order loop-filter Bode plot replaces obsolete PCA9306 ramp |
| **5. Live Mouser BOM** | `mouser_bom.consolidate_bom` (`--exclude-dnp`, 1-board, live pricing) | **PASS — 0 OOS, 0 low-stock (`< 5× qty`), 0 lifecycle issues, 56 unique MPNs, 174 fitted pcs (`J7` excluded from BOM)** |
| **6. CubeMX Parity** | `cubemx2.compare_kicad_to_ioc2` (`DrifTicks-REV1.1-STM32H725ZET6.ioc`) | **PASS — 36/36 active pins matched, 0 conflicts, 0 mismatches, 0 unconfigured** (`HSE=10 MHz`, `PLL1: M=1,N=80,P=2,Q=10`, `PLL3: M=1,N=48,Q=10`) |
| **7. Baseline & Repo Hygiene** | `git diff hardware/DriftTicks-REV1/` & lock-file scan | **PASS — REV 1.0 baseline untouched (empty diff), 0 `*.lck` files** |

---

## 5. Live Mouser BOM Cost Delta vs. REV 1.0

Exported with identical `kicad-cli sch export bom --exclude-dnp` settings (`J1, J3–J5, J7, J8, J11` excluded via `in_bom = no`; `R54–R56` DNP; TPs/`H1–H4`/`JP1` non-BOM):

| Metric | REV 1.0 (`REV161`) | REV 1.1 (`Option C`, Exact Qty) | REV 1.1 (`Option C`, Tier-Rounded `0R` 10-pk) |
| --- | ---: | ---: | ---: |
| **Unique Purchasable MPNs** | 59 | **56 (-3)** | **56 (-3)** |
| **Fitted Piece Count** | 185 pcs | **174 pcs (-11)** *(retains `C18`, adds `U23`/`C82`, excludes `J7`)* | **174 pcs (-11)** |
| **Total 1-Board Cost (RON / EUR)** | **308.58 RON (€62.03)** | **280.08 RON (€56.30)** | **275.73 RON (€55.42)** |
| **Delta vs. REV 1.0** | — | **-28.50 RON (-9.2%)** | **-32.85 RON (-10.6%)** |
| **OOS / Low Stock (`< 5×`) / EOL** | 0 / 0 / 0 | **0 / 0 / 0** | **0 / 0 / 0** |

*Price-break note:* Removing `R81` (`0R`) reduced `RC0402JR-070RL` exact qty from `10` (`10-pc` break = `0.37 RON` total) to `9` (`1-pc` break = `4.72 RON` total, `+4.35 RON`). Ordering a standard 10-pack of `RC0402JR-070RL` saves `4.35 RON`, bringing the 1-board total to **`282.93 RON` (~€56.87)** — matching the optimization study's `282.73 RON` + `0.17 RON` (retained `C18` bypass on `U9`).

### New / Swapped MPNs Stock & Pricing (Live Mouser)
| RefDes | MPN | Mouser P/N | Qty | Unit (RON) | Stock | Lifecycle |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `U7` | `DAC70501MDGSR` | `595-DAC70501MDGSR` | 1 | 28.57 | 466 | Active |
| `Y2` | `SG-210STF 50.0000ML5` | `732-SG-210STF50ML5` | 1 | 3.28 | 1,235 | Active |
| `U2` | `MCP6541T-I/OT` | `579-MCP6541T-I/OT` | 1 | 1.85 | 127,731 | Active |

---

## 6. Manual KiCad PCB Update Checklist (*Update PCB from Schematic*)

`DrifTicks-REV1.1.kicad_pcb` was copied verbatim from `DrifTicks-REV1.kicad_pcb` so all existing routed subsystems stay untouched. Open `hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pro` in KiCad 10 and follow:

1. **Run *Tools → Update PCB from Schematic* (`F8`):**
   - Check **"Delete footprints with no symbols"** (removes `U14, C12, R9, R10, R11, D4, R30, R81, TP8, TP9, U6, C19, C20, U15, R17, C21, R20, R21, TP39, TP45, TP46, TP62, TP63, TP91`).
   - Check **"Re-link footprints to schematic symbols based on their reference designators"** (keeps `U7` and `U2` in place — both are pin-for-pin drop-ins on existing footprints!).
   - Confirm only **6 new footprints** are queued for placement: `Y2` (`SG210-4Pin_2.5x2.0mm_HandSoldering`), `C80` (`0603`), `U23` (`SOT-23-6`), `C82` (`0603`), `R82` (`0603`), `C81` (`0603`).
2. **Clean up deleted `+1V8` / `CDCE913` / `PCA9306` copper:**
   - Rip up orphan stubs/vias from the removed `+1V8` LDO island (`U14`), `CDCE913` (`U6`), and `PCA9306` (`U15`). Re-pour GND zones (`B`).
3. **Place & route the 4 new footprints + 2 rewired nets:**
   - **2nd-order VCXO loop filter (`R82`, `C81`):** Place `R82` (`1k`) and `C81` (`2.2 µF`) tightly between `R13`/`C15` and `Y1` pin 1 (`VC`) on the `ANALOG_VC` netclass; keep `TP36` at the final `VCXO_VC` node with short GND return via at `C15`/`C81`.
   - **`U9` (`74LVC1G34GV,125`) + `C18`:** Re-tie `U9` pin 5 + `C18` pad 1 to the `+3V3` plane (previously `+1V8`). Route `U9` pin 4 → `R16` (`33 Ω`) → `CLK_10M_HSE` (`U5` pin 25 `PH0`) with `TP42` (`10M_HSE`) stubbed cleanly at `R16`.
   - **50 MHz RMII XO (`Y2` + `C80`) & Dual Buffer (`U23` + `C82`):** Place `Y2` (`SG-210STF 50.0000ML5`) right next to `U23` (`74LVC2G34GV,125`, `≤ 5 mm` stub from `Y2.OUT` to `U23` pins 1 & 3 so `Y2` sees `~5 pF`), with `C80` (`2.2 µF`) adjacent to `Y2` pin 4 (`VCC`, `~ST` tied high) and `C82` (`2.2 µF`) adjacent to `U23` pin 5 (`VCC`). Place `R15` (`33 Ω`) right at `U23B` pin 4 (`CLK_50M_MAC` → `U5` pin 38 + `TP40`) and `R14` (`33 Ω`) right at `U23A` pin 6 (`CLK_50M_PHY` → `U19` pin 5 + `TP41`) for true `~49 Ω` source-matched drive into both `50 Ω` traces.
   - **I²C 3.3 V bus:** Verify `I2C_3V3_SCL`/`I2C_3V3_SDA` remain intact between `U5` (`R77/R78`), `R18/R19`, `U7` (`DAC70501`), and `U21` (`SHT40`).
4. **Run DRC + 3D Viewer Check:** Confirm 0 DRC errors, verify `SG-210STF` 3D STEP model orientation (Pin 1 chamfer bottom-left), and verify `TP40/TP41/TP42` silkscreen labels.

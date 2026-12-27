# REV 16.0 — STM32H725ZET6 migration audit

26 December 2026. Project: `hardware/DriftTicks-REV1/`. Baseline: captured **live** schematic, not generated 15.3.

## Drift preservation

Before changing the live project the 15.3 generator was run in isolation. Its export had 288 component records / 177 nets / 715 pin memberships; live had 286 / 177 / 713. The exhaustive pre-edit report is `REV160_STEP0_DRIFT_REPORT.md` (277 differing component records and 20 differing net names/memberships, plus per-sheet object differences). Exact normalized object records, both original netlists, original BOM, isolated generator and complete live backup are in `C:\Users\const\AppData\Local\Temp\DrifTicks-H725-20261226`.

Manual changes retained include local library footprint selections (notably U6), antenna supervisor filter supply and comparator wiring, Ethernet PHY MDI and CAN/USB protection pin changes, TP49/50 removal, USB labels on the connector side of the series resistors, and the live sheet layouts. The three non-target sheets (Ethernet, GNSS and coax outputs) remain byte-identical. U19's library definition was synchronized to its live embedded schematic drawing to avoid a library mismatch warning; its schematic and connectivity were not modified.

## Pin and power audit

`REV160_H725_PIN_AUDIT.csv` records each of the 144 numbered pins, DS13311 rev 5 Table 8 location, assigned net, endpoint and AF evidence from Table 9. All 37 specified signal assignments pass; 60 NC pins (including PH1 and VLXSMPS) are explicit. BOOT0 retains its pull-down; NRST retains its debug wiring. The USB and I2C series links preserve the distinct MCU-side and connector/bus-side nets. The pin table's layer/via intentions are PCB work, not verified here.

- 13 VDD and 3 VDDLDO pins, VDDA, VREF+, VBAT, PDR_ON, VDD33USB and VDD50USB: +3V3. All VSS/VSSA are GND.
- AN5419 rev 3 Figure 4 LDO-only configuration, as approved: VSSSMPS (14), VDDSMPS (16), VFBSMPS (17) GND; VLXSMPS (15) NC. No buck inductor.
- VCAP 68/103/140 tied to a single VCORE net; exactly two 2.2 uF external capacitors per DS13311 Table 15 (±20%, ESR <100 mΩ). The third pin is tied to the same net. The selected MLCC capacitance/ESR must remain compliant at operating conditions; no measurement is claimed.
- VDD decoupling uses 2.2 uF and 100 nF per pin, plus bulk; VDDLDO, analog, VBAT and USB have dedicated decoupling per reference circuit. Firmware note requires `HAL_PWREx_ConfigSupply(PWR_LDO_SUPPLY)`.
- HSE bypass: 25 MHz PH0, PH1 NC. PLL1 M=5/N=160/P=2 gives 400 MHz system clock; 200 MHz timer kernel at the documented bus divider configuration (5 ns nominal); Q=10 gives 80 MHz FDCAN. PLL3 M=5/N=48/Q=5 gives 48 MHz USB. RMII reference clock 50 MHz directly at PA1. Arithmetic and DS13311 limits cross-checked; CubeMX MCP could not initialize its home directory, so no CubeMX-generated clock validation is claimed.
- PD2 is TIM3_ETR AF2, retaining the existing global `CLK_10M_TIM5_ETR` net name for compatibility; chart and MCU notes identify the actual peripheral. PA4 DAC1_OUT1 continues on `STM32_DAC_OUT`. The PA15 reset-state JTDI pull-up and I2C1 100/400 kHz notes are included.

## Library and BOM

Imported vendor symbol and STEP, with the symbol regrouped into I/O, supply and explicit-NC units, audited against DS13311. KiCad 10 upgrade run on isolated vendor symbol and footprint. `DrifTicks:QFP50P2200X2200X160-144N` has 144 numbered pads, 0.50 mm pitch, no EP; the land pattern is adjusted to DS13311 Figure 82 (0.35 × 1.35 mm pad, 22.60 mm outer span, 19.90 mm inner span; courtyard 23.45 mm square with pin 1 identified). `STM32H725ZET6.stp` is linked using `${KIPRJMOD}/../libraries/kicad/3dmodels/STM32H725ZET6.stp`.

Existing BOM changes: U5, plus approved R37–R40 (all four THT indicator series resistors, 330 Ω → 1 kΩ). The new MPN `RC0603FR-071KL` is already used R8/R13, resulting in six identical resistors per board. Only 35 new components, all 0603 capacitors (C44–C78); no removal. The thirteen existing 0402 links R12, R35–R36, R54–R57, R76–R81 are approved exceptions. Existing package types unchanged outside the MCU. No missing BOM properties. The SMD power LEDs are unchanged.

Mouser snapshot (RON; stock/price subject to change, active lifecycle):

| MPN | New qty / board | Stock | Price @1 |
|---|---:|---:|---:|
| STM32H725ZET6 | 1 | 1,202 | 61.90 |
| RC0603FR-071KL | 4 (6 total) | 2,916,588 | 0.476 |
| GRM188R6YA225KA12D | 13 | 314,086 | 0.615 |
| C0603C104K5RAC7867 | 17 | 773,173 | 0.663 |
| CC0603KPX7R8BB105 | 3 | 34,501 | 1.47 |
| KGM15BR51C475KT | 2 | 16,143 | 2.99 |

RC0603FR-071KL at the 10-piece price was 0.07 RON each; order 10 for one board plus spares. MCU at 10 pieces: 48.52 RON each. Prices are a point-in-time distributor snapshot, not a quotation.

## Verification

- Exhaustive normalized comparison against live baseline: no unintended changes to existing non-MCU device pin memberships or existing BOM fields. Only U5 and R37–40 changed records (ignoring the MCU sheet title); 35 new capacitors. Renamed MCU hierarchy path and four automatic MCU-side USB/I2C nets reflect the migration; no other existing named net changed.
- KiCad 10 `sch erc --severity-all`: 0 violations, 0 errors, 0 warnings.
- `audit_schematic` across all seven circuit sheets: 0 symbol/wire, symbol/symbol or GND/wire collisions; no unsplit 4-way disconnects in additional geometry audit. Existing sanctioned package/0402 exceptions retained. All BOM metadata present.
- Exported all ten PDF pages and visually reviewed all pages, with zoomed MCU I/O, LDO/SMPS and unused-pin panels; no new visible overlap found on the modified sheets. Existing non-target artwork retained. A2 MCU page accommodates LQFP144 and decoupling.
- Live promotion guarded by hashes of baseline sheets/library and KiCad GUI/lock check. Primary PCB, Human schematic, project settings and preferences left unchanged. This is not a PCB migration; layout, via intentions, firmware validation and physical measurements remain outstanding.

Verification artifacts (netlists, BOMs, ERC, page PNGs and final PDF) are in the scratch directory above, not in the project folder.

## Follow-up — simplified MCU decoupling (user-directed)

The original migration BOM above is superseded for the MCU decoupling network. The live `02_MCU_USB_Debug.kicad_sch` now contains one 2.2 µF capacitor per VDD (13) and VDDLDO (3) pin, two 2.2 µF VCAP capacitors across the three common VCAP pins, and the three existing 1 µF capacitors dedicated to VDDA/VREF+, VBAT and USB. The 17 added 100 nF capacitors and two added 4.7 µF bulk capacitors were removed: C44–C47, C49, C51, C53, C55, C57, C59, C61, C63, C65, C66, C70, C71, C73, C75 and C77. Netlist count is now 302 components (16 added relative to original live STM32C593 baseline); every surviving component record and connection is unchanged. The four THT LED resistor changes remain intact.

This is a user-selected departure from AN5419 Rev 3 Table 2/Fig. 4's discrete 100 nF and 4.7 µF arrangement; the three VDDLDO 2.2 µF capacitors provide 6.6 µF nominal combined capacitance. Effective capacitance, placement and supply transient behavior still require PCB/bring-up validation. Both the staged and live ERC report zero violations, and the modified sheet's collision audit is clean. The updated PDF was visually inspected around the decoupling panel. No other schematic, project, preference or PCB files were modified. Follow-up netlists, BOM, PDF and audit are in `C:\Users\const\AppData\Local\Temp\DrifTicks-H725-Decoupling-20261226`.

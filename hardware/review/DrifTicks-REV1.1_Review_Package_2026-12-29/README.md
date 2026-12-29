# DrifTicks REV 1.1 — Hardware Design Review Package

**Generated:** 2026-12-29  
**Source Project:** `hardware/DrifTicks-REV1.1/` (`DrifTicks-REV1.1.kicad_sch` + `DrifTicks-REV1.1.kicad_pcb`, KiCad 10.0.6)  
**Target Firmware Scaffold:** `software/firmware/DrifTicks-REV1.1-STM32H725ZET6/DrifTicks-REV1.1-STM32H725ZET6.ioc`

---

## 1. System Overview

**DrifTicks** is a GNSS-disciplined 10 MHz laboratory timebase and acquisition timing generator developed at DRIFT.

- **MCU:** STM32H725ZET6 (LQFP-144), debugged via USB-C + STDC14 (`J7`)
- **GNSS Receiver:** u-blox MAX-M10M-20B (`U1`) with edge-mount SMA (`J1`) and active antenna supervision (`U2` MCP6541T-I/OT, `U3` NC7WZ07P6X, `U4` MIC2091)
- **Disciplined Clock Tree:** 10 MHz VCXO (`Y1`) steered by 14-bit monotonic DAC (`U7` DAC70501MDGSR) through a 2nd-order symmetric RC loop filter (`R13/C15` → `R82/C81`), buffered via `U9` (`74LVC1G34GV,125`) to `PH0` (`CLK_10M_HSE`); dedicated 50 MHz XO (`Y2` SG-210STF 50.0000ML5) + dual buffer (`U23` `74LVC2G34GV,125`) for RMII MAC/PHY clocks
- **Outputs:** 4× buffered 50 Ω coaxial BNC outputs (`J3` 10 MHz, `J4` SAMP, `J11` TRIG, `J5` 1 PPS) driven by `74LVC2G34GV,125` drivers with ESD protection
- **Communications:** 10/100 Ethernet (`U19` LAN8742A + `J10` ARJM11D7 MagJack), CAN-FD (`U16` TCAN1472), USB-C (`J6`), I²C temperature/humidity sensor (`U21` SHT40)
- **Power Architecture (REV 1.1):** Single `+5V` → `+3V3` domain (`U17/U18` LM66100 OR-ing → `U22` TPS259630 eFuse → `U13` LDL212DR 3.3 V LDO; legacy `+1V8` rail removed in REV 1.1)

---

## 2. PCB Stackup & Board Statistics

| Parameter | Value |
| --- | --- |
| **Dimensions** | 100.05 mm × 100.05 mm, 1.58 mm nominal thickness |
| **Layer Count** | 4-Layer (`F.Cu` / `In1.Cu` GND / `In2.Cu` +3V3 / `B.Cu`) |
| **Copper Weights** | Outer: 1.0 oz (0.035 mm), Inner: 0.5 oz (0.0152 mm) |
| **Dielectric** | FR4 (Er = 4.5, tan δ = 0.02): Prepreg 0.0994 mm / Core 1.265 mm / Prepreg 0.0994 mm |
| **Counts** | 257 footprints, 2,184 tracks, 166 arcs, 1,341 vias, 4 copper zones, 213 nets |
| **Schematic BOM** | 256 components (excl. DNP in `DrifTicks-REV1.1_BOM.csv`) |

---

## 3. Automated Verification Summary (Pre-Review Audit)

All checks were executed directly against the live `DrifTicks-REV1.1` project files via KiCad 10.0.6 CLI (full JSON reports in `04_bom_and_reports/`):

| Check | Status | Summary / Actionable Findings |
| --- | --- | --- |
| **Schematic ERC** | **3 Errors, 6 Warnings** | • **3× `pin_to_pin` errors:** `#FLG808` (`PWR_FLAG`) shorted to `#FLG426` (`01_Power`), `#FLG603` (`03_Ethernet`), and `#FLG711` (`04_GNSS_Antenna`) after PDN rail consolidation onto `+3V3`.<br>• **3× `multiple_net_names` warnings:** `+3V3` merged with `VDD_ETH_3V3`, `VDD_ANT_FILT`, and `VDD_VCXO`.<br>• **3× `lib_symbol_mismatch` warnings:** `U5` (`STM32H725ZET6`) differs from library copy in `DrifTicks.kicad_sym`. |
| **PCB DRC** | **0 Errors, 0 Unconnected, 15 Warnings** | • **0 unconnected items** (all nets fully routed).<br>• **8× `silk_edge_clearance` warnings:** Expected overhang of edge-mount BNC connectors (`J3, J4, J5, J11`).<br>• **5× `silk_overlap` warnings:** Minor silkscreen overlaps on `TP90, TP91, TP43, TP44, R57` and logo polygon `G***`.<br>• **2× `text_thickness` warnings:** TrueType attribution text on `F.SilkS`. |
| **3D Model Links** | **PASS (31/31 valid)** | 0 broken links, 0 absolute paths (`${KIPRJMOD}/../libraries/kicad/3dmodels/...`). Only 3 non-body footprints (`MountingHole`, `SolderJumper`, `TestPoint`) have no 3D model. |
| **CubeMX Pin Parity** | **29 Matched, 7 Flagged** | `compare_kicad_to_ioc2` reports 0 unconfigured pins and 0 symbol pin mismatches; 7 timer/DAC AF naming strings (`S_TIM2_CH3`, `COMP_DAC11_group`, etc.) in `.ioc` flagged against DFP table (verify in CubeMX GUI before firmware gen). |

---

## 4. Package Contents

```text
DrifTicks-REV1.1_Review_Package_2026-12-29/
├── README.md                                  # This review guide & audit summary
├── DrifTicks-REV1.1_Review_Package_2026-12-29.zip  # Single-file archive ready to send
├── 01_schematics/
│   ├── DrifTicks-REV1.1_Schematic.pdf         # 11-page vector schematic PDF
│   └── png_300dpi/                            # All 11 sheets rendered at 300 DPI (4961x3508 px)
│       ├── 01_Cover_System_Overview.png
│       ├── 02_Block_Diagram_Timing.png
│       ├── 03_Project_Architecture.png
│       ├── 04_Power_Input_Protection_3V3_LDO.png
│       ├── 05_MCU_Power_SpareIO_Mech.png
│       ├── 06_MCU_IOs_USBC_CANFD_Debug.png
│       ├── 07_Ethernet_PHY_LAN8742A.png
│       ├── 08_GNSS_Receiver_Antenna.png
│       ├── 09_ClockTree_DAC_VCXO_50MHzXO.png
│       ├── 10_Coaxial_BNC_Outputs.png
│       └── 11_Revision_History.png
├── 02_pcb_layout/
│   ├── DrifTicks-REV1.1_PCB_Layers.pdf        # Multi-page PCB layer plot PDF
│   ├── layers_300dpi/                         # Clean 300 DPI individual copper & fab layers
│   │   ├── 01_F_Cu_top.png
│   │   ├── 02_In1_Cu_GND.png
│   │   ├── 03_In2_Cu_3V3.png
│   │   ├── 04_B_Cu_bottom.png
│   │   ├── 05_F_SilkS_Fab_CrtYd.png
│   │   └── 06_B_SilkS_Fab_CrtYd.png
│   └── viewport_annotated/                    # High-res dark viewport composites & subsystem crops
│       ├── 00_full_board_annotated.png
│       ├── 01_all_copper_composite.png
│       ├── crop_stm32_fanout.png
│       ├── crop_gnss_rf_sma.png
│       ├── crop_ethernet_magjack.png
│       ├── crop_usbc_can_power.png
│       ├── crop_clock_vcxo_dac.png
│       └── crop_bnc_outputs.png
├── 03_3d_renders/                             # Fresh raytraced 3D renders (KiCad 10)
│   ├── 01_iso_3q_top.png
│   ├── 02_top_ortho.png
│   └── 03_bottom_ortho.png
└── 04_bom_and_reports/
    ├── DrifTicks-REV1.1_BOM.csv               # Exported BOM (DNP excluded)
    ├── erc_summary.json                       # Full KiCad ERC report
    ├── drc_summary.json                       # Full KiCad DRC report
    ├── board_summary.json                     # PCB stackup & element counts
    ├── 3d_links_audit.json                    # 3D model path verification
    ├── cubemx_parity.json                     # KiCad-to-CubeMX pinout check
    └── pdn_plots/                             # PDN impedance & Murata cap plots
```

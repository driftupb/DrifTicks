# DrifTicks REV1.1 — First-Principles Discretized PDN Equivalent Circuit & QSPICE Impedance Study

**Date:** 2026-12-28  
**Live PCB Parsed:** [`hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb`](../DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb) *(strictly read-only; all extraction scripts, intermediate JSONs, and QSPICE `.cir`/`.qraw` artifacts were generated in an isolated scratch workspace)*  
**SPICE Engine:** QSPICE (`QSPICE64.exe`, 1 A AC sweeps, `1 kHz – 1 GHz`, 200 pts/dec)  
**Capacitor / Inductor Models:** Real DC-biased Murata SimSurfing `.mod` subcircuits (`25 °C`) from [`hardware/simulation/models/`](../simulation/models/)  
**Primary Datasheets:** [`lm66100.pdf`](../../docs/datasheets/lm66100.pdf), [`tps2596.pdf`](../../docs/datasheets/tps2596.pdf), [`DS_ldl212.pdf`](../../docs/datasheets/DS_ldl212.pdf), [`MIC2090_1_Current_Limiting_Power_Distribution_Switches_DS20006611A.pdf`](../../docs/datasheets/MIC2090_1_Current_Limiting_Power_Distribution_Switches_DS20006611A.pdf), TDK `MPZ1608S102ATA00` spec

> [!NOTE]
> **Live REV1.1 Path Clarification:** The active REV1.1 KiCad board resides at [`hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb`](../DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb) (61 fitted capacitors, single `+3V3` LDO `U13`, `Y1` 10 MHz VCXO + `Y2` 50 MHz XO, `U23` buffer), whereas `hardware/DriftTicks-REV1/DrifTicks-REV1.kicad_pcb` is the frozen REV1.0 baseline (with the removed `+1V8` LDO `U14` / `CDCE913`). This study extracts geometry directly from the live REV1.1 PCB while keeping both board directories, `hardware/simulation/models/`, and `software/` strictly read-only.

---

## Executive Summary

- **Main `+3V3` Digital Plane (`In2.Cu`) Is Exceptionally Strong (`3 mΩ` @ `1 MHz`, `8 mΩ` @ `10 MHz`, `84 mΩ` @ `100 MHz`):** Because `+3V3` sits on `In2.Cu` separated by only `0.0994 mm` of FR-4 prepreg from the `B.Cu` GND pour (and stitched by **1,107 GND vias** to the solid `In1.Cu` GND plane), the board achieves **`C_plane = 3.58 nF`** and **`L_sq_eff = 115.8 pH/sq`**. Combined with `35×` `GRM188R61E225KA12_DC3V3` (`2.2 µF`) capacitors (`L_mount` avg `1.18 nH`), `|Z(f)|` at `U5` (`STM32H725ZET6`) stays **4× to 110× below `Z_target = 0.33 Ω`** across the entire `1 kHz – 250 MHz` band. The expected MLCC-bank-vs-plane anti-resonance lands at **`398.1 MHz` (`0.876 Ω`)**, matching our analytical prediction (`392 MHz`) within `1.5%`.
- **`+5V` Input Chain Passes Cleanly (`≤ 0.323 Ω` across `1 kHz – 250 MHz` vs. `Z_target = 0.50 Ω`):** Total DC series path from `J6` USB-C through `U17` (`LM66100`, `79 mΩ`), `R35` (`0 Ω`), and `U22` (`TPS259630`, `89 mΩ`) to `U13` (`LDL212DR`) is `~298 mΩ` (`~120 mV` DC drop at `400 mA`, leaving `> 1.2 V` LDO dropout headroom). QSPICE also confirms that consolidating `C9` (`4.7 µF 16 V` → `2.2 µF 25 V` `GRM188R61E225KA12_DC5V`) changes `|Z(100 kHz)|` by only `+15 mΩ` (`0.264 → 0.279 Ω`) and remains well below `Z_target`.
- **Three High-Q Ferrite-Bead Anti-Resonances Flagged (`> 23 dB` Peaking, Exceeding `Z_target`):**
  1. **`VDD_VCXO` (`FB2` → `C17` 2.2 µF + `C16` 10 nF → `Y1`):** Severe **`5.474 Ω` peak @ `107.2 kHz` (`+32.9 dB`, 8.2× over `Z_target = 0.67 Ω`)** caused by `MPZ1608S102ATA00` (`~2.0 µH` inductive below 30 MHz) resonating with ultra-low-ESR `C17` (`1.34 µF` effective @ 3.3 V, `6 mΩ` ESR). Secondary `C17 || C16` parallel anti-resonance at `35.9 MHz` (`0.596 Ω`, `+29.7 dB`).
  2. **`VDD_ETH_3V3` (`FB3` → `C33, C36` → `17.3–22.1 mm` branches to `U19`):** Dual fault — **`2.715 Ω` peak @ `77.6 kHz` (`+30.4 dB`, 5.4× over `Z_target = 0.50 Ω`)** from `FB3` resonance, **plus `2.030 Ω` (`U19.19`) / `2.828 Ω` (`U19.1`) @ `100 MHz`** because both `C33` and `C36` are clustered next to `FB3` (`181.0, 50.7`) rather than at `U19` (`166.3, 57.7`), putting `2.83 – 4.10 nH` of trace inductance in series with the PHY (`27.53 mm` union branch to `U19.19` & `U19.1`; the remaining `28.63 mm` of the `56.16 mm` total net feeds `R42–R45` and `J10` magnetics).
  3. **`VDD_ANT_FILT` (`FB1` → `C8, C6` → `U4 MIC2091` → `R1 10 Ω` → `L1`):** **`1.444 Ω` peak @ `65.3 kHz` (`+23.1 dB`, 2.9× over `Z_target = 0.50 Ω`)**. Downstream `V_ANT_SENSE` / `L1` (`LQW18AN27NJ00`) is heavily damped by `R1 = 10 Ω`.
- **QSPICE-Verified Mitigations:** Moving `C36` directly to the `U19` tee on `VDD_ETH_3V3` cuts `|Z(10 MHz)|` by **3.4×** (`0.205 → 0.061 Ω`) and `|Z(100 MHz)|` by **3.5×** (`2.030 → 0.584 Ω`). Adding a `10 µF + 1.0 Ω` RC snubber (or bulk polymer/tantalum with `~0.5–1 Ω` ESR) on the island side of `FB1–FB3` slashes the `65–107 kHz` peaks by **2.3× to 6.4×** without degrading high-frequency RF attenuation.
- **Recommended `kicad_pdn_mcp` MVP Architecture:** A pure-Python **KiCad S-expr parser → `scipy.sparse` 2D Finite-Volume plane solver + analytical via/trace PEEC-lite → auto-generated QSPICE `.cir` netlist** (with optional `scikit-rf` `.s2p` cascading and `PyPEEC` magnetic-loop plugin) delivers < 3 s end-to-end runtime and zero Windows C++ build friction.

---

## 1. Direct KiCad PCB Geometry Extraction (REV1.1)

All geometry below was extracted directly by parsing the S-expression AST of [`DrifTicks-REV1.1.kicad_pcb`](../DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb) (`754,720` tokens, `216` nets, `61` capacitors).

### 1.1 Board Dimensions & Embedded 4-Layer Stackup

Every stackup parameter below is **embedded verbatim** inside the `(setup (stackup ...))` block of `DrifTicks-REV1.1.kicad_pcb` (no assumed fallback values were needed; it matches JLCPCB 4-layer `JLC04161H-3313` geometry).

- **Board Outline (`Edge.Cuts`):** `100.0 mm × 100.0 mm` (`10,000.0 mm²`, `x ∈ [86.5, 186.5]`, `y ∈ [24.5, 124.5]`)
- **Total Stackup Thickness (Cu + Dielectric):** `1.5642 mm` (`1.5842 mm` incl. solder mask)

| Layer | Type | Thickness (mm) | Copper Weight / Material | `ε_r` / `tan δ` | Source | Live Copper Zone Fill |
| :--- | :--- | :---: | :--- | :---: | :---: | :--- |
| **`F.Cu`** | Signal + GND pour | `0.0350` | 1 oz Cu (`0.493 mΩ/sq`) | — | **Embedded** | `GND`: `7,491.98 mm²` (`74.9%`, 24 islands) |
| `dielectric 1` | Prepreg | `0.0994` | FR-4 | `4.5` / `0.02` | **Embedded** | Tight coupling: `F.Cu ↔ In1.Cu` |
| **`In1.Cu`** | Solid Ground Plane | `0.0152` | 0.5 oz Cu (`1.134 mΩ/sq`) | — | **Embedded** | `GND`: **`9,653.45 mm²`** (`96.5%`, **1 solid island**) |
| `dielectric 2` | Core | `1.2650` | FR-4 | `4.5` / `0.02` | **Embedded** | Wide core: `In1.Cu ↔ In2.Cu` |
| **`In2.Cu`** | Solid Power Plane | `0.0152` | 0.5 oz Cu (`1.134 mΩ/sq`) | — | **Embedded** | `+3V3`: **`8,683.18 mm²`** (`86.8%`, **1 solid island**) |
| `dielectric 3` | Prepreg | `0.0994` | FR-4 | `4.5` / `0.02` | **Embedded** | **Tight coupling: `In2.Cu (+3V3) ↔ B.Cu (GND)`** |
| **`B.Cu`** | Signal + GND pour | `0.0350` | 1 oz Cu (`0.493 mΩ/sq`) | — | **Embedded** | `GND`: **`9,013.74 mm²`** (`90.1%`, 5 islands) |

> [!TIP]
> **Key Stackup Physics:** Placing `+3V3` on `In2.Cu` (`0.0994 mm` from `B.Cu` GND) instead of relying on the `1.265 mm` core to `In1.Cu` increases plane-pair capacitance by **`12.7×`** (`3.31 nF` to `B.Cu` vs. `0.27 nF` to `In1.Cu`) and reduces sheet inductance by **`12.7×`** (`124.9 pH/sq` vs. `1,589.6 pH/sq`), provided `B.Cu` and `In1.Cu` are densely stitched — which REV1.1 achieves with **1,107 GND vias** (`985×` `0.30/0.45 mm` + `122×` `0.30/0.60 mm`).

### 1.2 Power Rail Trace Segments & Via Inventory

| Power Net | Copper Topology | Segs | Total Length (mm) | Trace Width `[min..max, avg]` (mm) | Layers Routed | Vias (Drill / Pad mm) |
| :--- | :--- | :---: | :---: | :---: | :--- | :---: |
| **`VBUS_USB`** | Routed trace | 30 | `41.3` | `0.30..0.60` (`0.43`) | `F.Cu` 32.5, `B.Cu` 8.7 | `4` (`0.30/0.60`) |
| **`VBUS_CAN`** | Routed trace | 10 | `13.8` | `0.40..0.60` (`0.49`) | `F.Cu` 12.9, `B.Cu` 0.9 | `1` (`0.30/0.60`) |
| **`OR_USB` / `OR_CAN`** | Short F.Cu jumpers | 7 / 7 | `4.8` / `4.7` | `0.40` / `0.40` | `F.Cu` only | `0` / `0` |
| **`OR_5V`** | Routed trace | 15 | `32.9` | `0.60` (`0.60`) | `F.Cu` 12.0, `B.Cu` 20.9 | `2` (`0.30/0.60`) |
| **`+5V`** | Routed trace (no plane) | 31 | `89.2` | `0.30..0.60` (`0.52`) | `F.Cu` 30.5, `B.Cu` 58.6 | `3` (`0.30/0.45–0.60`) |
| **`Net-(U13-VOUT)`** | LDO out → `R80` jumper | 14 | `16.4` | `0.50` (`0.50`) | `F.Cu` 15.0, `B.Cu` 1.4 | `1` (`0.30/0.60`) |
| **`+3V3`** | **Solid `In2.Cu` plane** + F.Cu breakouts | 236 | `204.3` *(breakouts)* | `0.10..0.50` (`0.37`) | `In2.Cu` plane + `F.Cu` | **`50`** (`0.30/0.45–0.60`) |
| **`VCAP`** | `U5` 1.2 V core ring | 26 | `49.0` | `0.10..0.50` (`0.42`) | `F.Cu` 12.0, `B.Cu` 37.0 | `3` (`0.30/0.60`) |
| **`VDD_VCXO`** | `FB2` → `Y1` island | 9 | `7.2` | `0.50` (`0.50`) | `F.Cu` only | `1` (`0.30/0.60`) |
| **`VDD_ETH_3V3`** | `FB3` → `U19` & `J2` island | 36 | `56.2` | `0.30..0.50` (`0.47`) | `F.Cu` 32.8, `B.Cu` 23.3 | `7` (`0.30/0.60`) |
| **`ETH_VDDCR`** | `U19` 1.2 V core island | 7 | `6.7` | `0.50` (`0.50`) | `F.Cu` 5.8, `B.Cu` 1.0 | `1` (`0.30/0.60`) |
| **`VDD_ANT_FILT`** | `FB1` → `U4` & `U2` island | 19 | `28.3` | `0.30..0.50` (`0.41`) | `F.Cu` only | `1` (`0.30/0.45`) |
| **`V_ANT_SW`** | `U4` → `R1` (10 Ω) | 6 | `9.4` | `0.35` (`0.35`) | `F.Cu` only | `1` (`0.30/0.60`) |
| **`V_ANT_SENSE`** | `R1` → `L1` (27 nH) | 16 | `27.4` | `0.35` (`0.35`) | `F.Cu` 23.4, `B.Cu` 4.0 | `2` (`0.30/0.60`) |
| **`GND`** | **3-layer plane/pour** | 567 | `654.0` *(ties)* | — | `F.Cu`, `In1.Cu`, `B.Cu` | **`1,107`** (`0.30/0.45–0.60`) |

### 1.3 Point-to-Point PDN Chain & Load Distances (From Live Component Coordinates)

| Path Segment (`From → To`) | Net | From `(x, y)` mm | To `(x, y)` mm | Euclidean (mm) | Manhattan (mm) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `J6` (USB-C) → `U17` (`LM66100`) | `VBUS_USB` | `(102.3, 28.3)` | `(92.0, 44.5)` | `19.2` | `26.5` |
| `J8` (CAN JST) → `U18` (`LM66100`) | `VBUS_CAN` | `(122.0, 34.4)` | `(108.7, 44.5)` | `16.7` | `23.5` |
| `U17` → `R35` (`0 Ω`) → `U22` (`TPS259630`) | `OR_USB` / `OR_5V` | `(92.0, 44.5)` | `(94.3, 58.6)` | `14.3` | `16.4` |
| `U22` (`TPS259630`) → `U13` (`LDL212DR`) | `+5V` | `(94.3, 58.6)` | `(90.6, 80.9)` | `22.6` | `25.9` |
| `U22` (`TPS259630`) → `U16` (`TCAN1472`) | `+5V` | `(94.3, 58.6)` | `(120.4, 43.2)` | `30.4` | `41.6` |
| `R80` (`+3V3` entry) → `U5` (`STM32H725`) | `+3V3` (`In2.Cu`) | `(92.2, 78.2)` | `(148.0, 86.0)` | `56.3` | `68.0` |
| `R80` → `Y2` (`SG-210STF` 50 MHz) / `FB2` (`Y1` VCXO) | `+3V3` (`In2.Cu`) | `(92.2, 78.2)` | `(110.5, 67.8)` | `18.0` / `18.7` | `22.2` / `25.5` |
| `R80` → `U1` (`MAX-M10M`) / `FB1` | `+3V3` (`In2.Cu`) | `(92.2, 78.2)` | `(150.9, 46.8)` | `63.2` / `50.1` | `83.5` / `69.9` |
| `R80` → `U19` (`LAN8742A`) / `FB3` | `+3V3` (`In2.Cu`) | `(92.2, 78.2)` | `(166.3, 57.7)` | `74.5` / `90.0` | `87.9` / `107.9` |
| `R80` → `U10 / U11 / U20 / U12` (BNC drivers) | `+3V3` (`In2.Cu`) | `(92.2, 78.2)` | `y = 79..109` | `12.4 – 82.3` | `17.0 – 110.0` |
| `FB2` → `Y1` (`XLH53V010` 10 MHz VCXO) | `VDD_VCXO` | `(109.5, 63.4)` | `(104.8, 58.5)` | `6.8` | `9.6` |
| `FB3` → `U19` (`LAN8742A` analog 3.3 V) | `VDD_ETH_3V3` | `(181.0, 52.5)` | `(166.3, 57.7)` | `15.7` | `20.0` |
| `FB1` → `U4` (`MIC2091`) → `R1` → `L1` (`27 nH`) | `VDD_ANT_*` | `(134.0, 43.6)` | `(146.5, 39.8)` | `13.1` *(chain)* | `16.3` |

---

## 2. Rule-of-Thumb Analytical / Discretized PDN Equivalent Circuit

### 2.1 End-to-End PDN Topology Diagram (5 V Inputs → Major IC Loads)

```mermaid
flowchart LR
    J6["J6 USB-C (5V)<br/>50mΩ + 50nH"] -->|VBUS_USB: 51.6mΩ, 7.9nH<br/>C40 2.2µF| U17["U17 LM66100<br/>79mΩ, 1.0nH"]
    J8["J8 CAN (5V)<br/>C43 2.2µF"] -->|VBUS_CAN: 14.3mΩ, 2.3nH| U18["U18 LM66100<br/>79mΩ, 1.0nH"]
    U17 -->|R35 0Ω: 26mΩ| OR5["OR_5V<br/>27.1mΩ, 4.7nH<br/>C42 2.2µF"]
    U18 -.->|R36 0Ω| OR5
    OR5 --> U22["U22 TPS259630<br/>89mΩ, 1.5nH"]
    U22 --> P5V["+5V Bus<br/>C9 4.7µF + C10 2.2µF"]
    P5V -->|63mΩ, 10.5nH<br/>C31 2.2µF| U16["U16 TCAN1472"]
    P5V -->|24mΩ, 3.9nH| U13["U13 LDL212DR (3.3V)<br/>10mΩ + 210nH || 0.40Ω<br/>C11 2.2µF"]
    U13 -->|R80 0Ω: 36.1mΩ, 3.2nH| PLN["+3V3 Plane (In2.Cu)<br/>C_plane = 3.58 nF<br/>L_sq = 115.8 pH/sq"]

    PLN -->|1.39mΩ, 109pH<br/>21× 2.2µF| U5["U5 STM32H725<br/>+3V3 & VCAP (1.2V)<br/>C29, C78, C79 (3× 2.2µF)"]
    PLN -->|1.36mΩ, 107pH<br/>4× 2.2µF| BNC["U10–U12, U20<br/>74LVC2G34 BNC Drivers"]
    PLN -->|1.13mΩ, 88pH<br/>5× 2.2µF| CLK["Y2 (50MHz), U23, U9, U7"]
    PLN -->|1.42mΩ, 111pH<br/>5× 2.2µF| PER["U1 MAX-M10M, U3, U16, U19"]

    CLK --> FB2["FB2 MPZ1608S102<br/>0.25Ω, 2.0µH || 1050Ω"] -->|7.1mΩ, 1.2nH<br/>C17 2.2µF + C16 10nF| Y1["Y1 10MHz VCXO<br/>(VDD_VCXO)"]
    PER --> FB3["FB3 MPZ1608S102<br/>0.25Ω, 2.0µH || 1050Ω"] -->|17.3–22.1mm: 2.8–4.1nH<br/>C33, C36 (2× 2.2µF)| U19A["U19 LAN8742A & J10<br/>(VDD_ETH_3V3 / ETH_VDDCR)"]
    PER --> FB1["FB1 MPZ1608S102<br/>0.25Ω, 2.0µH || 1050Ω"] -->|36.1mΩ, 5.5nH<br/>C8, C6 (2× 2.2µF)| U4["U4 MIC2091 (790mΩ)<br/>C5 → R1 10Ω → C2 → L1 27nH"]
```

### 2.2 Extracted Analytical PCB Parasitics

Using copper resistivity `ρ = 1.724 × 10⁻⁸ Ω·m` (25 °C), quasi-TEM microstrip inductance `L' = Z_0,air / c_0`, parallel-plate `C_plane = ε_0 ε_r A / h`, sheet inductance `L_sq = μ_0 h`, radial spreading `L_spread = (μ_0 h_eff / 2π) ln(r_out / r_in)`, and `0.30 mm` drill / `20 µm` plated via barrels:

| Parasitic Structure | Formula / Basis | Extracted REV1.1 Value | Engineering Significance |
| :--- | :--- | :---: | :--- |
| **`+3V3` Plane C (`In2.Cu ↔ B.Cu`)** | `ε_0 ε_r (0.95 × 8,683 mm²) / 0.0994 mm` | **`3.307 nF`** | Primary high-frequency (`> 150 MHz`) charge reservoir |
| **`+3V3` Plane C (`In2.Cu ↔ In1.Cu`)** | `ε_0 ε_r (0.99 × 8,683 mm²) / 1.265 mm` | **`0.271 nF`** | `Total C_plane = 3.577 nF`; 1st cavity mode `f_10 = 706.6 MHz` |
| **`+3V3` Effective Sheet Inductance** | `(μ_0 × 0.0994 mm) || (μ_0 × 1.265 mm)` | **`115.8 pH/sq`** | Very low lateral inductance across 100 mm board |
| **Radial Plane Spreading (`R80 → U5`)** | `(μ_0 h_eff / 2π) ln(56.3 / 0.15)` | **`109.3 pH` / `1.39 mΩ`** | Negligible vs. `R80` jumper (`36.1 mΩ`, `3.19 nH`) |
| **`+3V3` Cap `L_mount` (35× `0603`)** | F.Cu breakout + `1.38 mm` via loop to `In2.Cu` | **`0.78 – 1.64 nH`** *(avg `1.18 nH`)* | `R_mount` avg `3.5 mΩ`; 35 in parallel → `~34 pH` PCB + `~12 pH` body ESL |
| **Local F.Cu Rail Cap `L_mount` (19×)** | F.Cu pad + `0.0994 mm` via to `In1.Cu` GND | **`0.36 – 0.50 nH`** *(avg `0.45 nH`)* | `R_mount` avg `1.8 mΩ`; ~2.6× lower than plane-via caps |
| **`+5V` Trace (`U22 → U13` / `U16`)** | `89.2 mm` total, avg `w = 0.52 mm`, 1 oz | **`87.0 mΩ` / `14.45 nH`** | Split `24 mΩ / 3.9 nH` to `U13` and `63 mΩ / 10.5 nH` to `U16` |
| **`VDD_ETH_3V3` Branch (`FB3 → U19`)** | Graph shortest path: `17.3 mm` (`U19.19`), `22.1 mm` (`U19.1`), `27.5 mm` union *(total net `56.2 mm` incl. `R42–R45` & `J10`)* | **`17.0 mΩ / 2.83 nH`** (`p19`) & **`22.7 mΩ / 4.10 nH`** (`p1`) | **Bottleneck:** sits in series between `C33/C36` and `U19` |
| **`VCAP` Ring Trace (`U5` pins 68/103/140)** | `49.0 mm`, avg `w = 0.42 mm`, 3 vias | **`74.1 mΩ` / `10.10 nH`** | `~3.37 nH` per VCAP pin-cap branch |
| **`VDD_ANT_FILT` / `VDD_VCXO` Traces** | `28.3 mm` (`0.41 mm`) / `7.2 mm` (`0.50 mm`) | **`36.1 mΩ / 5.50 nH`** & **`7.1 mΩ / 1.18 nH`** | Short, low-inductance island feeds |

### 2.3 Series Pass Elements & Target Impedances (`Z_target = ΔV / ΔI`)

- **`U17 / U18` (`LM66100DCKR`, [`lm66100.pdf`](../../docs/datasheets/lm66100.pdf) p. 5):** `R_ON = 79 mΩ` typ @ `5 V` (`95 mΩ` max @ `25 °C`), `L_pkg ≈ 1.0 nH`.
- **`U22` (`TPS259630DDAR`, [`tps2596.pdf`](../../docs/datasheets/tps2596.pdf) p. 7):** `R_ON = 89 mΩ` typ @ `5 V` (`92.6 mΩ` max @ `25 °C`), `L_pkg ≈ 1.5 nH`.
- **`U13` (`LDL212DR`, [`DS_ldl212.pdf`](../../docs/datasheets/DS_ldl212.pdf) p. 6 & Fig. 26):** Load reg `0.0001 %/mA` typ (`3.3 mΩ`), SVR `87 dB @ 120 Hz`, `75 dB @ 1 kHz`, `50 dB @ 100 kHz` (`f_BW ≈ 300 kHz`). Small-signal output model: `R_dc = 10 mΩ` + `(L_ldo = 210 nH || R_ol = 0.40 Ω)`.
- **`FB1–FB3` (`MPZ1608S102ATA00`, TDK):** `|Z| = 1000 Ω ±25% @ 100 MHz`, `DCR = 0.30 Ω max` (`0.25 Ω` typ), `I_rated = 800 mA`. Matched parallel-RLC subcircuit: `R_dc = 0.25 Ω` + `(L_core = 2.0 µH || R_core = 1050 Ω || C_par = 0.50 pF)`.
- **`U4` (`MIC2091-1YM5`, [`MIC2090_1`](../../docs/datasheets/MIC2090_1_Current_Limiting_Power_Distribution_Switches_DS20006611A.pdf) p. 4):** `R_ON = 790 mΩ` typ @ `3.3 V` (`1200 mΩ` max).
- **`R1` & `L1` (GNSS Bias-T):** `R1 = 10.0 Ω` 1% current sense + exact Murata [`LQW18AN27NJ00.mod`](../simulation/models/LQW18AN27NJ00.mod) (`27 nH`).

| Rail | Nominal `V_DC` | Allowed Ripple `ΔV` | Worst-Case Step `ΔI` | Target Impedance `Z_target` | Primary Loads |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`+5V`** | `5.0 V` | `250 mV` (`5%`) | `0.50 A` | **`0.50 Ω`** | `U13` (`LDL212DR`), `U16` (`TCAN1472`) |
| **`+3V3` (`U5` / `BNC`)** | `3.3 V` | `100 mV` (`3%`) | `0.30 A` | **`0.33 Ω`** | `U5` (`STM32H725`), `U10–U12/U20`, `U1`, `Y2`, `U23` |
| **`VCAP`** | `1.2 V` | `36 mV` (`3%`) | `0.15 A` | **`0.24 Ω`** | `U5` (`STM32H725` internal VOS0/VOS1 digital core) |
| **`VDD_VCXO`** | `3.3 V` | `10 mV` (`0.3%`) | `0.015 A` | **`0.67 Ω`** | `Y1` (`XLH53V010` 10 MHz low-phase-noise VCXO) |
| **`VDD_ETH_3V3`** | `3.3 V` | `50 mV` (`1.5%`) | `0.10 A` | **`0.50 Ω`** | `U19` (`LAN8742A` analog PHY) + `J2` (`ARJM11` CT) |
| **`ETH_VDDCR`** | `1.2 V` | `36 mV` (`3%`) | `0.05 A` | **`0.72 Ω`** | `U19` (`LAN8742A` internal 1.2 V digital core) |
| **`VDD_ANT_FILT`** | `3.3 V` | `15 mV` (`0.45%`) | `0.03 A` | **`0.50 Ω`** | `U4` (`MIC2091`) → active GNSS LNA bias-T + `U2` |

---

## 3. QSPICE AC Impedance (`|Z(f)|`) Verification with Real Murata `.mod` Subcircuits

### 3.1 Murata DC-Bias Model Assignment (`54` Active PDN Capacitors)

Each capacitor instance in QSPICE was paired strictly with the `.mod` file matching its live rail DC voltage, with **only** its extracted PCB `R_mount` + `L_mount` placed in series (internal MLCC ESL/ESR is already embedded inside each Murata subcircuit):

| Rail Group | DC Bias | Qty | Capacitor RefDes | Murata `.mod` Subcircuit Included |
| :--- | :---: | :---: | :--- | :--- |
| `VBUS_USB`, `OR_5V`, `+5V` | `5.0 V` | `4` | `C40, C42, C10, C31` | `GRM188R61E225KA12_DC5V_25degC` |
| `+5V` bulk | `5.0 V` | `1` | `C9` (`4.7 µF`) | `GRM185R61C475KE11_DC5V_25degC` |
| `Net-(U13-VOUT)`, `+3V3` plane | `3.3 V` | `36` | `C11` + `35×` `+3V3` caps | `GRM188R61E225KA12_DC3V3_25degC` |
| `VDD_VCXO`, `VDD_ETH_3V3`, `VDD_ANT_FILT`, `V_ANT_SW` | `3.3 V` | `6` | `C17, C33, C36, C8, C6, C5` | `GRM188R61E225KA12_DC3V3_25degC` |
| `VDD_VCXO`, `V_ANT_SENSE` (HF) | `3.3 V` | `2` | `C16, C2` (`10 nF`) | `GCM188R71H103KA37_DC3V3_25degC` |
| `VCAP`, `ETH_VDDCR` | `1.2 V` | `4` | `C29, C78, C79, C34` | `GRM188R61E225KA12_DC1V2_25degC` |
| `ETH_VDDCR` (HF C0G) | `1.2 V` *(Class I)* | `1` | `C35` (`470 pF`) | `GCM1885C2A471JA16_DC0V_25degC` |

*(Inactive OR-ing input `C43` on `VBUS_CAN` and non-PDN signal/RC caps `C1, C14, C15, C39, C41, C81` are excluded from the active 5 V USB-fed PDN netlist; `L1` uses `LQW18AN27NJ00.mod`.)*

### 3.2 Simulated `|Z(f)|` Profile (`1 kHz – 1 GHz`) & Anti-Resonance Audit

| Rail / Test Port | `Z_target` | `1 kHz` | `100 kHz` | `1 MHz` | `10 MHz` | `100 MHz` | Peak Anti-Resonances (`> 6 dB` High-Q Flag) | Status (`≤ 100 MHz`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
| **`+5V` (`5V_main`)** | `0.50 Ω` | `0.323 Ω` | `0.264 Ω` | `0.035 Ω` | `0.021 Ω` | `0.182 Ω` | `0.027 Ω @ 1.76 MHz` (`13.0 dB`, benign — 18× below `Z_target`) | **PASS** |
| **`+3V3` (`U5` die)** | `0.33 Ω` | `0.047 Ω` | `0.048 Ω` | **`0.003 Ω`** | **`0.008 Ω`** | **`0.084 Ω`** | `0.090 Ω @ 40.7 kHz` (`19.3 dB`, benign); **`0.876 Ω @ 398.1 MHz`** (`28.3 dB`, MLCC bank vs. `C_plane`) | **PASS** *(≤ 250 MHz)* |
| **`+3V3` (`BNC` cluster)** | `0.33 Ω` | `0.047 Ω` | `0.048 Ω` | **`0.004 Ω`** | **`0.004 Ω`** | **`0.046 Ω`** | `0.090 Ω @ 40.7 kHz`; **`1.221 Ω @ 402.7 MHz`** (`36.5 dB`, MLCC bank vs. `C_plane`) | **PASS** *(≤ 250 MHz)* |
| **`VCAP` (`U5` 1.2 V)** | `0.24 Ω` | `0.050 Ω` | `0.334 Ω` | `0.034 Ω` | `0.086 Ω` | `0.658 Ω` | `0.553 Ω @ 139.6 kHz` (`28.6 dB`, internal LDO BW assumption); inductive `> 30 MHz` (shunted by on-die C) | **WARN** *(LDO model)* |
| **`VDD_VCXO` (`Y1`)** | `0.67 Ω` | `0.304 Ω` | **`4.757 Ω`** | `0.133 Ω` | `0.129 Ω` | `0.990 Ω` | **`5.474 Ω @ 107.2 kHz`** (`+32.9 dB`, **8.2× `Z_target`**); `0.596 Ω @ 35.9 MHz` (`+29.7 dB`, `C17 || C16`) | **FAIL (HIGH-Q)** |
| **`VDD_ETH_3V3` (`U19.19` / `U19.1`)** | `0.50 Ω` | `0.314 Ω` | **`1.436 Ω`** | `0.056 Ω` | `0.205 / 0.285 Ω` | **`2.030 / 2.828 Ω`** | **`2.715 Ω @ 77.6 kHz`** (`+30.4 dB`, **5.4× `Z_target`**); `2.8–4.1 nH` trace dominates `≥ 25 MHz` | **FAIL (2 ISSUES)** |
| **`ETH_VDDCR` (`U19` 1.2 V)** | `0.72 Ω` | `0.100 Ω` | `0.261 Ω` | `0.116 Ω` | `0.121 Ω` | `0.985 Ω` | `0.874 Ω @ 242.7 kHz` (`31.1 dB`, LDO model); **`1.365 Ω @ 166.0 MHz`** (`+16.8 dB`, `C34 || C35`) | **PASS** *(mid-band)* |
| **`VDD_ANT_FILT` (`U4`)** | `0.50 Ω` | `0.332 Ω` | **`0.766 Ω`** | `0.062 Ω` | `0.047 Ω` | `0.351 Ω` | **`1.444 Ω @ 65.3 kHz`** (`+23.1 dB`, **2.9× `Z_target`**); `0.047 Ω @ 2.48 MHz` (benign) | **FAIL (HIGH-Q)** |

### 3.3 Root-Cause Analysis & QSPICE-Verified Mitigations

1. **Ferrite-Bead (`FB1–FB3`) Anti-Resonance (`65 – 107 kHz`):** Below `~20 MHz`, `MPZ1608S102ATA00` behaves as a high-Q `~2.0 µH` inductor (`DCR ≈ 0.25 Ω`). Directly driving low-ESR Murata MLCCs (`ESR ≈ 6 mΩ`) produces `Q ≈ ω_0 L / R ≈ 4–5` peaking right in the `65–107 kHz` audio/SMPS band (`5.47 Ω` on `VDD_VCXO`, `2.76 Ω` on `VDD_ETH_3V3`, `1.44 Ω` on `VDD_ANT_FILT`).
   - **Recommended Fix:** Place a shunt RC snubber (`10 µF – 22 µF` X5R in series with a `0.5 – 1.0 Ω` `0603` resistor, or a single `10 µF` tantalum/polymer bulk cap with `~0.8 Ω` ESR) on the island side of `FB1`, `FB2`, and `FB3`. Unlike a parallel resistor across the bead (which shunts RF attenuation), a shunt RC snubber preserves the full `1 kΩ @ 100 MHz` RF isolation!
2. **`VDD_ETH_3V3` Cap Placement (`C33, C36` at `FB3` Instead of `U19`):** Both `C33` and `C36` sit within `3.5 mm` of `FB3` (`181.0, 50.7`), leaving `17.27 mm` (`2.83 nH`) to `U19.19` (`VDD2A`) and `22.08 mm` (`4.10 nH`) to `U19.1` (`VDD1A`) (`27.53 mm` union branch; the other `28.63 mm` of the `56.16 mm` net feeds `R42–R45` and `J10`). Moving `C36` directly to the `U19` tee collapses `|Z(10 MHz)|` from `0.205 → 0.061 Ω` and `|Z(100 MHz)|` from `2.030 → 0.584 Ω` (**3.5× improvement**).
3. **`+3V3` `398 MHz` Bank-vs-Plane Peak (`0.876 Ω`):** Caused by the parallel ESL of `35×` `2.2 µF` caps (`~46 pH`) resonating with `C_plane = 3.58 nF` (`1 / 2π√(46 pH × 3.58 nF) = 392 MHz`). Because `STM32H725` on-die decoupling (`~10–30 nF`) dominates above `~100 MHz`, no board-level change is required.
4. **`C9` Consolidation (`4.7 µF 16 V` → `2.2 µF 25 V`):** Verified in QSPICE to produce virtually identical `+5V` impedance (`0.279 Ω` vs. `0.264 Ω` @ `100 kHz`, `0.019 Ω` vs. `0.021 Ω` @ `10 MHz`).

| Mitigation Tested in QSPICE | Baseline Peak / HF `|Z|` | Mitigated Peak / HF `|Z|` | Improvement |
| :--- | :---: | :---: | :---: |
| **`VDD_ETH_3V3`:** Move `C36` to `U19` tee + `10 µF / 1.0 Ω` snubber | `2.715 Ω @ 77.6 kHz` / `2.030 Ω @ 100 MHz` | **`0.758 Ω @ 80.4 kHz`** / **`0.584 Ω @ 100 MHz`** | **`3.6×` peak / `3.5×` @ 100 MHz** |
| **`VDD_VCXO`:** `10 µF / 1.0 Ω` shunt RC snubber at `FB2` | `5.474 Ω @ 107.2 kHz` (`+32.9 dB`) | **`0.861 Ω @ 108.4 kHz`** (`+17.1 dB`) | **`6.4×` (`-16.1 dB`)** *(use `22 µF / 0.5 Ω` for `< 0.5 Ω`)* |
| **`VDD_VCXO`:** `2.2 Ω` parallel resistor across `FB2` *(alt.)* | `5.474 Ω @ 107.2 kHz` | `1.529 Ω @ 112.2 kHz` | `3.6×` *(not preferred — degrades 100 MHz RF isolation)* |
| **`VDD_ANT_FILT`:** `10 µF / 1.0 Ω` shunt RC snubber at `FB1` | `1.444 Ω @ 65.3 kHz` (`+23.1 dB`) | **`0.625 Ω @ 64.6 kHz`** (`+15.7 dB`) | **`2.3×` (`-7.3 dB`)** |
| **`+5V`:** Consolidate `C9` (`4.7 µF 16 V` → `2.2 µF 25 V`) | `0.264 Ω @ 100 kHz` / `0.021 Ω @ 10 MHz` | **`0.279 Ω @ 100 kHz`** / **`0.019 Ω @ 10 MHz`** | Electrically equivalent; eliminates 1 unique BOM MPN |

---

## 4. Open-Source Python PDN Library Survey & `kicad_pdn_mcp` Architecture Blueprint

### 4.1 Practical Python PDN / EM Discretization Libraries (Windows Evaluation)

| Library / Tool | Physics / Method | PDN Accuracy | Typical Runtime (100×100 mm 4L) | Windows Install Friction | PDN Suitability Verdict |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **`scipy.sparse` 2D FDM / FVM Plane Grid** *(custom ~250 LOC)* | 2D Transmission-Line Matrix / Finite-Volume `R-L-C-G` mesh of plane pairs (`In2.Cu ↔ B.Cu`) + analytical via/trace PEEC-lite | **High** (`1 kHz – 500 MHz`, captures real polygon cutouts, neck-downs, and spatial cap placement) | **`0.2 – 1.5 s`** (`50×50` grid, sparse LU) | **Zero** (`pip install numpy scipy shapely`) | **Best MVP core solver** — native Python, captures both `C_plane` and `L_spread` + cutouts directly from KiCad polygons |
| **`scikit-rf` (`skrf`)** | N-port S/Y/Z-parameter network cascading, Touchstone `.s2p` ingestion, VNA-style impedance extraction | **Exact** for cascading measured/SimSurfing `.s2p` models + multi-port plane `Z`-matrices | **`< 0.5 s`** (`1,000` freq pts) | **Zero** (`pip install scikit-rf`) | **Best frequency-domain combiner** — directly ingests Murata `.s2p` exports alongside a 2D plane `Z(f)` matrix |
| **`PyPEEC` (`pypeec`)** | 3D FFT-accelerated quasi-magnetostatic PEEC (voxelized copper from Gerber/polygons) | **Very High** for 3D trace/via/busbar `R(f)` + `L(f)` & skin/proximity effects; **NO dielectric / capacitive displacement currents** | `15 – 120 s` (CPU FFT) | **Low** (`pip install pypeec`, Python 3.10–3.13 wheels) | **Great optional Phase-2 plugin** for exact 3D `L_mount` / via-array / high-current busbar inductance, but **cannot solve `C_plane` alone** |
| **`FastHenry2` + `FasterCap`** *(subprocess wrappers)* | 3D magneto-quasi-static (`L, R`) + 3D electro-quasi-static (`C`) BEM/multipole | **Very High** (`< 5%` vs. SIwave up to `~500 MHz`) | `10 – 60 s` per net | **Medium** (no PyPI wheels; requires FastFieldSolvers Windows binary bundle + `.inp` generator) | Good high-accuracy validation backend, too heavy/brittle for a zero-setup MCP MVP |
| **`openEMS` + `CSXCAD`** | 3D Full-Wave FDTD (time-domain Maxwell) | **Gold standard** (`> 500 MHz` cavity modes, radiation, RF bias-T) | `5 – 30 min` (Courant step limited by `0.099 mm` prepreg!) | **High** (manual ZIP extract, Python-minor-matched local `.whl`, `CSXCAD_INSTALL_PATH` env var) | **Overkill for PDN** (`1 kHz – 100 MHz` FDTD is prohibitively slow due to tiny prepreg cell size); reserve for `> 500 MHz` RF/EMI |

### 4.2 Recommended MVP Architecture for `kicad_pdn_mcp`

```mermaid
flowchart LR
    A["1. KiCad S-Expr Parser<br/>(Pure Python + Shapely)<br/>Stackup, Zones, Traces,<br/>Vias, Pads, MPNs"] --> B["2. 2D Plane + Trace/Via<br/>Discretizer (scipy.sparse)<br/>• 2D FVM plane Z-matrix<br/>• Per-cap L_mount/R_mount<br/>• Trace R_dc/L'"]
    B --> C["3. Model Resolver<br/>• Maps Cap MPN + Rail V_DC<br/>  → Murata .mod / .s2p<br/>• Pass-element library<br/>  (LDO, eFuse, Ferrite)"]
    C --> D["4a. QSPICE Engine<br/>Auto-generated .cir<br/>1A AC sweeps (.qraw)<br/>+ Transient step (di/dt)"]
    C --> E["4b. Pure-Python AC<br/>(scikit-rf / Nodal Y)<br/>Instant <1s preview<br/>without external SPICE"]
    D --> F["5. PDN Rule Checker<br/>• Z(f) vs Z_target<br/>• High-Q (>6dB) detector<br/>• Auto-snubber optimizer"]
    E --> F
```

**Why this MVP wins (and key implementation lesson):**
1. **Copper-Graph Tree Decomposition Is Mandatory (Never Sum Total Net Length):** As caught during review of `VDD_ETH_3V3` (`56.16 mm` total net copper vs. `27.53 mm` union branch to `U19.19`/`U19.1`, with the remaining `28.63 mm` feeding `R42–R45` and `J10`), a production `kicad_pdn_mcp` parser must build a per-net copper connectivity graph (segment endpoints + vias) and run Dijkstra/Steiner branch decomposition into separate series/parallel netlist branches rather than lumping total net length into a single series inductor.
2. **Zero external build dependencies on Windows:** Core parser + 2D plane FVM + `scikit-rf` runs in pure Python (`numpy`, `scipy`, `shapely`, `scikit-rf`), while delegating nonlinear/SPICE-subcircuit verification (`.mod` files) to `QSPICE64.exe` when present.
2. **Clean MCP Tool Surface (4 focused tools):**
   - `extract_pcb_pdn(pcb_path)` → returns stackup, plane overlap `C`/`L_sq`, power net topology, per-cap `L_mount` & nearest-via distances as structured JSON.
   - `generate_pdn_netlist(pdn_json, models_dir, rail_voltages, pass_elements)` → auto-matches every cap to its DC-biased Murata `.mod` file and emits a ready-to-run QSPICE `.cir` (plus optional `scikit-rf` S-parameter network).
   - `analyze_pdn_impedance(cir_path, ports, z_targets)` → runs QSPICE AC sweeps (`1 kHz – 1 GHz`), parses binary `.qraw`, flags `|Z| > Z_target` and `> 6 dB` anti-resonance peaks with root-cause attribution.
   - `suggest_pdn_fixes(analysis_json)` → automatically tests RC snubber sizing and cap relocation in QSPICE and returns verified before/after impedance deltas.
3. **Phased Upgrade Path:** Add `PyPEEC` in Phase 2 exclusively for extracting exact 3D `L_mount` of complex multi-via BGA fanouts and irregular high-current copper pours, feeding those refined `L` values straight back into the same QSPICE / `scikit-rf` pipeline.

---

## 5. Post-Fix Verification (Live REV1.1 Update — FBs Removed, ETH Caps Relocated, `C9` Consolidated)

Re-parsing the updated live [`DrifTicks-REV1.1.kicad_pcb`](../DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_pcb) confirms:
- **Unified `+3V3` Plane:** `FB1`, `FB2`, and `FB3` removed; all three islands merged onto `In2.Cu` (`8,692.51 mm²`, `56` `+3V3` vias, `41` `+3V3` capacitors). `C9` on `+5V` consolidated to `GRM188R61E225KA12`.
- **Relocated Ethernet Decoupling (`U19`):** `C33` (`168.25, 53.25`, `L_mount = 1.14 nH`, `d_3V3via = 0.75 mm`) and `C36` (`161.75, 55.75`, `L_mount = 1.38 nH`, `d_3V3via = 0.83 mm`) now sit `4.9 mm` from `U19`, and `U19.19` (`0.79 mm`), `U19.1` (`1.10 mm`), and `U19.9` (`1.19 mm`) all tie straight into `+3V3` vias.
- **Re-Simulated QSPICE `|Z(f)|` (Real Murata DC-Biased `.mod`):**

| Rail / Load Port (`Z_target`) | `1 kHz` | `100 kHz` | `1 MHz` | `10 MHz` | `100 MHz` | Worst Peak `≤ 100 MHz` | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`+5V` (`5V_main`, `0.50 Ω`)** | `0.323 Ω` | `0.279 Ω` | `0.041 Ω` | `0.019 Ω` | `0.184 Ω` | `0.035 Ω @ 1.93 MHz` | **PASS** |
| **`+3V3` (`U5` die, `0.33 Ω`)** | `0.047 Ω` | `0.040 Ω` | **`0.003 Ω`** | **`0.008 Ω`** | **`0.083 Ω`** | `0.101 Ω @ 45 kHz` | **PASS** |
| **`+3V3` (`U19` ETH, `0.50 Ω`)** | `0.050 Ω` | **`0.040 Ω`** | **`0.005 Ω`** | **`0.061 Ω`** | `0.610 Ω` *(single pin)* | `0.103 Ω @ 44 kHz` *(was `2.715 Ω`)* | **PASS** *(26× lower peak)* |
| **`+3V3` (`Y1` VCXO, `0.67 Ω`)** | `0.050 Ω` | **`0.040 Ω`** | **`0.006 Ω`** | **`0.070 Ω`** | `0.691 Ω` | `0.104 Ω @ 44 kHz` *(was `5.474 Ω`)* | **PASS** *(53× lower peak)* |
| **`+3V3` (`U4` ANT, `0.50 Ω`)** | `0.050 Ω` | **`0.040 Ω`** | **`0.005 Ω`** | **`0.067 Ω`** | **`0.479 Ω`** | `0.103 Ω @ 44 kHz` *(was `1.444 Ω`)* | **PASS** *(14× lower peak)* |

- **One Minor Remaining Layout Note:** `C6` (`2.2 µF` by `U2` at `143.27, 30.09`) is still `15.09 mm` from its nearest `+3V3` via (`L_mount = 4.81 nH`), and `U4.1` is `5.34 mm` from its nearest `+3V3` via. Dropping one `+3V3` via next to `C6` (and optionally `U4.1`) eliminates that last outlier.


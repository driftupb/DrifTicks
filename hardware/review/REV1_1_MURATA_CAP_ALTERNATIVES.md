# DrifTicks REV1.1 — Murata Electronics Capacitor Audit & SimSurfing PDN Migration Report

**Date:** 2026-12-28  
**Schematic Audited:** [`hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_sch`](../DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_sch) *(exported fresh via `kicad-cli sch export bom --exclude-dnp` and `kicad-cli sch export netlist --format kicadxml`; strictly read-only on `hardware/DriftTicks-REV1/`, `hardware/DrifTicks-REV1.1/`, and `software/`)*  
**Pricing / Stock Source:** Live Mouser Search API via `tools.mouser_bom_mcp` (sequential queries; currency `RON`, FX reference `1 EUR ≈ 4.975 RON`)  
**Scope:** All **61 fitted capacitors** (`6` unique MPNs, 100% `0603` / 1608 metric) on a **1-board REV1.1 build**

> [!NOTE]
> **Schematic Path Note:** The live REV1.1 design resides in `hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_sch` (branched from the frozen REV1.0 baseline in `hardware/DriftTicks-REV1/`). This audit reflects the live REV1.1 BOM (61 fitted capacitors: `+C80, C81, C82` added and `-C12, C19, C20, C21` removed relative to REV1.0). All 6 unique capacitor MPNs exist in both revisions, so every recommended Murata swap is directly applicable.

---

## Executive Summary

- **100% Murata Coverage Achieved:** Every capacitor on DrifTicks REV1.1 (`61/61` pcs, `6/6` unique MPNs) now maps to an **Active**, **RoHS Compliant**, **MOQ = 1** cut-tape **Murata Electronics** (`GRM` / `GCM`) MLCC with massive Mouser stock (`≥ 38,277` pcs per line — **> 7,600×** the 1-board requirement).
- **Negligible 1:1 Swap Cost:** Migrating all 5 non-Murata capacitor MPNs (7 pcs total) to Active Murata equivalents while keeping the existing Murata `GRM188R61E225KA12D` (54 pcs) adds only **`+0.097 RON` (`+0.019 EUR`)** per board (`13.753 → 13.850 RON`).
- **Net Savings via Safe Consolidation:** Consolidating `C9` (`4.7 µF` 16V 0.5 mm thin X5R on `+5V`) into the existing `GRM188R61E225KA12D` (`2.2 µF` 25V 0.8 mm X5R, Qty `54 → 55`) yields virtually identical effective capacitance at `5.0 V` DC bias (`~1.3 µF` vs `~1.3 µF`), cuts unique capacitor MPNs from **6 → 5**, increases voltage margin (`16 V → 25 V`), and turns the entire Murata migration into a **net cost savings of `-0.872 RON` (`-0.175 EUR`)** per board (`12.881 RON` total).
- **Legacy `GRM188` Lifecycle Traps Avoided:** Live Mouser verification caught that Murata's classic 50 V `0603` parts (`GRM1885C1H470JA01D`, `GRM1885C1H471JA01D`, `GRM188R71H103KA01D`, `GRM188R71H104KA93D`, `GRM188R71E104KA01D`) are now **NRND / Obsolete / FSO**. All recommended replacements use Murata's **Active** `GCM188` (AEC-Q200) and `GRM188R72A` / `GRM185R6` lines — several at **higher voltage ratings (100 V)** and **lower or equal cost**.
- **Stale Schematic Descriptions Noted (Read-Only):** In the live schematic, `C2/C16/C41` (`CML0603X7R103KT50V`, SEI Stackpole) and `C9` (`CC0603KRX5R7BB475`, YAGEO) carry stale `"Murata"` text in their `Description` field, and `C39` (`CC0603MPX7R7BB104`, YAGEO 16 V 20%) carries stale `"50V ... KEMET"` text. Swapping to the Murata MPNs below brings BOM reality in line with intent.

---

## 1. Complete Capacitor Swap Table (DrifTicks REV1.1 — 1-Board Build)

All parts are `0603` (`1608` metric, `DrifTicks:C_0603_1608Metric`), **Active**, **RoHS Compliant**, and **MOQ = 1 / Mult = 1** on Mouser.

| RefDes | Qty | Value | Pkg | Rail / Circuit Function | Current MPN (Mfr, Diel/V, Tol) | Cur Unit / Ext (RON) | Recommended Murata MPN & Mouser PN | New Spec (Diel/V, Tol, Grade) | Mouser Stock | New Unit / Ext (RON) | Δ Ext (RON) | Exact Drop-In? |
| :--- | :---: | :---: | :---: | :--- | :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| **`C1`** | 1 | `47 pF` | `0603` | `RF_ANT_50R ↔ RF_IN_50R` (GNSS L1 1.575 GHz RF DC block) | `CL10C470JB8NNNC`<br>*(Samsung, C0G 50 V 5%)* | `0.615` / `0.615` | **`GCM1885C2A470JA16D`**<br>`81-GCM1885C2A470J16D` | `C0G` (`5C`), **100 V**, 5%, AEC-Q200 | `138,493` | `0.476` / `0.476` | **`-0.139`** | **Yes** *(100 V upgrade)* |
| **`C35`** | 1 | `470 pF` | `0603` | `ETH_VDDCR` (`1.2 V` LAN8742A internal core HF bypass) | `C0603C471J5GACTU`<br>*(KEMET, C0G 50 V 5%)* | `0.524` / `0.524` | **`GCM1885C2A471JA16D`**<br>`81-GCM1885C2A471J16D` | `C0G` (`5C`), **100 V**, 5%, AEC-Q200 | `102,151` | `0.524` / `0.524` | **`0.000`** | **Yes** *(100 V upgrade)* |
| **`C2, C16, C41`** | 3 | `10 nF` | `0603` | `C2`: `V_ANT_SENSE` (`3.3 V`)<br>`C16`: `VDD_VCXO` (`3.3 V`)<br>`C41`: `U22` `TPS259630` `dV/dT` soft-start | `CML0603X7R103KT50V`<br>*(SEI Stackpole, X7R 50 V 10%)* | `0.572` / `1.716` | **`GCM188R71H103KA37D`**<br>`81-GCM188R71H103KA7D` | `X7R` (`R7`), **50 V**, 10%, AEC-Q200 | `414,111` | `0.572` / `1.716` | **`0.000`** | **Yes** *(exact spec, AEC-Q200)* |
| **`C39`** | 1 | `100 nF` | `0603` | `NRST` (`3.3 V`, `STM32H725` reset RC filter) | `CC0603MPX7R7BB104`<br>*(YAGEO, X7R 16 V 20%)* | `0.524` / `0.524` | **`GRM188R72A104KA35D`**<br>`81-GRM188R72A104KA35` | `X7R` (`R7`), **100 V**, **10%** | `2,693,565` | `0.760` / `0.760` | **`+0.236`** | **Yes** *(100 V & 10% upgrade)* |
| **`C9`** | 1 | `4.7 µF` | `0603` | `+5V` bulk MLCC (`U22` eFuse out / `U13` LDO in) | `CC0603KRX5R7BB475`<br>*(YAGEO, X5R 16 V 10%)* | `1.140` / `1.140` | **`GRM185R61C475KE11J`**<br>`81-GRM185R61C475KE1J` | `X5R` (`R6`), **16 V**, 10%, 0.5 mm low-profile | `38,277` | `1.140` / `1.140` | **`0.000`** | **Yes** *(see §2 consolidation note)* |
| **`C3–C8, C10, C11, C13–C15, C17, C18, C22–C34, C36–C38, C40, C42–C44, C48, C50, C52, C54, C56, C58, C60, C62–C64, C67–C69, C72, C74, C76, C78–C82`** | 54 | `2.2 µF` | `0603` | `+3V3` (35), `VDD_ANT_FILT` (2), `VDD_ETH_3V3` (2), `VDD_VCXO` (1), `V_ANT_SW` (1), `U13-VOUT` (1), `VCAP` `1.2 V` (3), `ETH_VDDCR` `1.2 V` (1), `U7-VREFIO` `2.5 V` (1), `VCXO` loop filter (2), `+5V`/`OR_5V`/`VBUS_*` (5) | `GRM188R61E225KA12D`<br>*(Murata, X5R 25 V 10%)* | `0.171`* / `9.234` | **KEEP `GRM188R61E225KA12D`**<br>`81-GRM188R61E225KA2D` | `X5R` (`R6`), **25 V**, 10%, 0.8 mm | `680,093` | `0.171`* / `9.234` | **`0.000`** | **Already Murata (KEEP)** |
| **TOTAL (1:1 Swap)** | **61** | — | **`0603`** | **All 6 unique MPNs** | **5 non-Murata + 1 Murata** | **`13.753`** | **6/6 Active Murata** | **100% Active, RoHS, MOQ=1** | **≥ 38k** | **`13.850`** | **`+0.097`** | **100% Drop-In** |

*\*`GRM188R61E225KA12D` hits the Mouser `qty ≥ 50` price break (`0.171 RON/pc` vs `0.476 RON` at qty 1 and `0.246 RON` at qty 10).*

### Alternate / Higher-Stock Reel-Code Equivalents (Identical Electrical Die)
- **`10 nF`:** `GCM188R71H103KA37J` (`81-GCM188R71H103KA7J`) is the 330 mm-reel twin of `GCM188R71H103KA37D` — identical electricals & SimSurfing model, `3,275,937` in stock, same `0.572 RON` (MOQ=1).
- **`47 pF`:** `GCM1885C2A470JA16J` (`81-GCM1885C2A470JA6J`) is the 330 mm-reel twin of `GCM1885C2A470JA16D` — `195,050` in stock, same `0.476 RON` (MOQ=1).
- **`4.7 µF` (25 V 0.8 mm optional upgrade for `C9`):** If a higher-voltage `0.8 mm`-thick `4.7 µF` is desired instead of `GRM185R61C475KE11J` (or consolidation), **`GRM188C81E475KE11D`** (`81-GRM188C81E475KE1D`, `25 V` `X6S` 10% `0603`, Active, RoHS, stock `358`, `1.850 RON`, `+0.710 RON`) is in stock on Mouser (`GRM188R61E475KE11D` `25 V X5R` is Active but currently `0` stock on Mouser).

---

## 2. Cost & Part-Consolidation Summary

### 2.1 Exact 1-Board Cost Comparison (`1 EUR ≈ 4.975 RON`)

| Scenario | Unique Cap MPNs | Total Fitted Qty | Total Cost (RON) | Total Cost (EUR) | Δ vs. Current BOM (RON) | Δ vs. Current BOM (EUR) | Engineering Assessment |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Current REV1.1 BOM** | 6 | 61 | `13.753` | `2.764` | `0.000` | `0.000` | Mixed Samsung / SEI / YAGEO / KEMET / Murata; no unified SimSurfing coverage |
| **Option 1 (Recommended 1:1 Murata Swap)** | 6 | 61 | **`13.850`** | **`2.784`** | **`+0.097`** | **`+0.019`** | Exact 1:1 capacitance/footprint drop-in; 100% Active Murata; < 2 euro cents delta |
| **Option 2 (Recommended + Consolidate `C9 → 2.2 µF`)** | **5** | 61 | **`12.881`** | **`2.589`** | **`-0.872`** | **`-0.175`** | **Best overall:** cuts 1 unique MPN, upgrades `C9` to `25 V`, equal `C_eff` at `5 V`, **saves money** |
| **Option 3 (Upgrade all 54× `2.2 µF` → 35 V `GRM188R6YA225KA12D`)** | 6 | 61 | `17.306` | `3.479` | `+3.553` | `+0.714` | Modest DC-bias gain on 5 V rails (`0.235 RON` @ qty 50+, stock `314,086`) |
| **Option 4 (Split 49× 25 V + 5× 35 V on 5 V rails)** | 7 | 61 | `19.745` | `3.969` | `+5.992` | `+1.204` | **Anti-pattern:** dropping 54 → 49 loses the `qty=50` price break (`0.171 → 0.246 RON`), costing more than upgrading all 54 pcs! |
| **Option 5 (Upgrade all 54× `2.2 µF` → 25 V X7R `GRM188Z71E225KE43D`)** | 6 | 61 | `33.236` | `6.681` | `+19.483` | `+3.916` | Unnecessary for lab/indoor `+85 °C` GPSDO (`0.530 RON` @ qty 50+, stock `190,201`) |

### 2.2 Part-Consolidation Audit (Low-Qty Values)

| Candidate | Qty | Can Consolidate? | Engineering Rationale |
| :--- | :---: | :---: | :--- |
| **`C9` (`4.7 µF` on `+5V`)** | 1 | **YES → `GRM188R61E225KA12D` (`2.2 µF` 25 V)** | `C9` sits in parallel with `C10` (`2.2 µF`) and `C31` (`2.2 µF`) on `+5V`. Because `GRM185R61C475KE11J` is a `0.5 mm`-thin `16 V` `0603` X5R, its DC-bias collapse at `5.0 V` leaves only `~1.2–1.4 µF` effective — essentially identical to a `0.8 mm`-thick `25 V` `GRM188R61E225KA12D` (`~1.25–1.40 µF` at `5.0 V`). Three parallel `GRM188R61E225KA12D` (`C9 + C10 + C31`) provide `~3.9 µF` effective at `5.0 V`, nearly **4×** `U13` (`LDL212DR`) minimum input capacitance (`1.0 µF`), while eliminating 1 unique MPN and saving `0.969 RON`. |
| **`C1` (`47 pF` GNSS RF)** | 1 | **NO — Keep Unique** | Series RF DC-blocking capacitor at `1.57542 GHz` (GPS L1). `47 pF` C0G `0603` gives `|X_C| ≈ 2.15 Ω` with SRF near L1; larger values introduce excessive parasitic inductance/insertion loss. |
| **`C35` (`470 pF` `ETH_VDDCR`)** | 1 | **NO — Keep Unique** | Explicitly required by Microchip `LAN8742A` (`DS00001989A`) in parallel with `C34` (`2.2 µF`) on the `1.2 V` internal core regulator for low impedance above `50–100 MHz`. |
| **`C2, C16, C41` (`10 nF`)** | 3 | **NO — Keep Unique** | `C41` directly sets the `U22` (`TPS259630`) eFuse soft-start `dV/dT` slew rate (`t_ss ∝ C_dVdT`); changing to `2.2 µF` would slow startup by `220×`. `C2` (`V_ANT_SENSE`) and `C16` (`VDD_VCXO`) provide high-SRF `~25–35 MHz` decoupling. |
| **`C39` (`100 nF` `NRST`)** | 1 | **NO — Keep Unique** | Datasheet-mandated `STM32H725` (`DS13311` / `AN5486`) `100 nF` reset filter on `NRST`. Substituting `2.2 µF` would slow `NRST` rise time by `22×` and risk ST-Link/SWD reset-attach timeouts. |

---

## 3. SimSurfing & PDN Modeling Notes

### 3.1 Exact Murata SimSurfing Lookup Keys

Murata **SimSurfing** (`https://ds.murata.co.jp/simsurfing/mlcc.html`) indexes S-parameter (`.s2p`, 2-port shunt-thru / series-thru at selectable `V_DC` and temperature) and SPICE netlist (`.mod` / `.ckt`) models by the **base part number without the final reel-packaging suffix** (`D` / `J`), written with or without `#`:

| BOM Value | Recommended Orderable MPN | SimSurfing Lookup Key (`#` form) | SimSurfing Base Prefix | Typical SRF (MHz) | Typical ESR @ SRF (mΩ) |
| :--- | :--- | :--- | :--- | :---: | :---: |
| `47 pF` C0G 100 V | `GCM1885C2A470JA16D` | `GCM1885C2A470JA16#` | `GCM1885C2A470JA16` | `~1,050–1,200` | `~40–60` |
| `470 pF` C0G 100 V | `GCM1885C2A471JA16D` | `GCM1885C2A471JA16#` | `GCM1885C2A471JA16` | `~330–380` | `~25–40` |
| `10 nF` X7R 50 V | `GCM188R71H103KA37D` | `GCM188R71H103KA37#` | `GCM188R71H103KA37` | `~26–32` | `~20–35` |
| `100 nF` X7R 100 V | `GRM188R72A104KA35D` | `GRM188R72A104KA35#` | `GRM188R72A104KA35` | `~9–12` | `~12–22` |
| `4.7 µF` X5R 16 V | `GRM185R61C475KE11J` | `GRM185R61C475KE11#` | `GRM185R61C475KE11` | `~2.2–2.8` | `~4–8` |
| `2.2 µF` X5R 25 V | `GRM188R61E225KA12D` | `GRM188R61E225KA12#` | `GRM188R61E225KA12` | `~3.2–4.0` | `~4–8` |
| *(Opt.)* `2.2 µF` X5R 35 V | `GRM188R6YA225KA12D` | `GRM188R6YA225KA12#` | `GRM188R6YA225KA12` | `~3.2–4.0` | `~4–8` |

> [!TIP]
> **PDN Extraction Workflow:** For each Class II MLCC (`GRM188R61E225KA12#`, `GRM185R61C475KE11#`, `GRM188R72A104KA35#`, `GCM188R71H103KA37#`), export **separate `.s2p` / SPICE models per rail DC-bias voltage** (`1.2 V`, `2.5 V`, `3.3 V`, `5.0 V`) in SimSurfing at `25 °C` (and `55 °C` worst-case ambient) rather than using the `0 V` unbiased model — DC bias shifts both `C_eff` and SRF upward (`f_SRF ∝ 1/√C_eff`).

### 3.2 Expected DC-Bias Derated `C_eff` (`25 °C`, Typical Murata Characteristics)

*(Values below are engineering estimates from Murata `0603` Class II dielectric curves; replace with exact SimSurfing `C(V_DC)` exports during PDN simulation.)*

| Murata SimSurfing Key | Nominal `C` | Dielectric / `V_rated` / Thick | `C_eff` @ `1.2 V` | `C_eff` @ `2.5 V` | `C_eff` @ `3.3 V` | `C_eff` @ `5.0 V` | Notes |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :--- |
| `GCM1885C2A470JA16#` | `47 pF` | `C0G` / `100 V` / `0.8 mm` | `47.0 pF` (100%) | `47.0 pF` (100%) | `47.0 pF` (100%) | `47.0 pF` (100%) | Class I — zero DC-bias loss |
| `GCM1885C2A471JA16#` | `470 pF` | `C0G` / `100 V` / `0.8 mm` | `470 pF` (100%) | `470 pF` (100%) | `470 pF` (100%) | `470 pF` (100%) | Class I — zero DC-bias loss |
| `GCM188R71H103KA37#` | `10 nF` | `X7R` / `50 V` / `0.8 mm` | `~9.9 nF` (~99%) | `~9.8 nF` (~98%) | `~9.7 nF` (~97%) | `~9.5 nF` (~95%) | Negligible loss at ≤ 5 V |
| `GRM188R72A104KA35#` | `100 nF` | `X7R` / `100 V` / `0.8 mm` | `~99 nF` (~99%) | `~98 nF` (~98%) | `~97 nF` (~97%) | `~95 nF` (~95%) | 100 V rating eliminates bias droop on `NRST` |
| `GRM188R61E225KA12#` | `2.2 µF` | `X5R` / `25 V` / `0.8 mm` | `~2.05 µF` (~93%) | `~1.80 µF` (~82%) | **`~1.60 µF` (~73%)** | **`~1.30 µF` (~59%)** | Excellent retention at `1.2–3.3 V`; solid `~1.3 µF` at `5.0 V` |
| `GRM185R61C475KE11#` | `4.7 µF` | `X5R` / `16 V` / `0.5 mm` | `~4.0 µF` (~85%) | `~2.7 µF` (~57%) | **`~2.1 µF` (~45%)** | **`~1.3 µF` (~28%)** | Thin `0.5 mm` body collapses sharply at `5.0 V` → strong case to consolidate `C9` into `GRM188R61E225KA12D` |
| *(Opt.)* `GRM188R6YA225KA12#` | `2.2 µF` | `X5R` / `35 V` / `0.8 mm` | `~2.10 µF` (~95%) | `~1.90 µF` (~86%) | `~1.72 µF` (~78%) | `~1.45 µF` (~66%) | Only `+11%` more `C_eff` at `5.0 V` than `25 V` `1E` part |

### 3.3 Rail-by-Rail Effective Decoupling Budget (Option 1 / Option 2)

| Power Domain / Net | DC Bias | Capacitors on Net | Nominal Total | Est. Derated `C_eff` (Option 1 / Option 2) | Key IC / Stability Margin |
| :--- | :---: | :--- | :---: | :---: | :--- |
| **`+5V`** (eFuse out → `U13` LDO & `U16` CAN) | `5.0 V` | `C9` (`4.7 µF` or `2.2 µF`), `C10`, `C31` (`2× 2.2 µF`) | `9.1 µF` / `6.6 µF` | **`~3.9 µF` / `~3.9 µF`** | `U13` `LDL212DR` min `C_IN = 1.0 µF` (**3.9× margin**) |
| **`OR_5V` / `VBUS_USB` / `VBUS_CAN`** | `5.0 V` | `C42`, `C40`, `C43` (`1× 2.2 µF` each) | `2.2 µF` each | **`~1.3 µF` each** | `LM66100` / `TPS259630` input decoupling; USB-C `VBUS` cap `≤ 10 µF` inrush limit satisfied |
| **`+3V3` (main digital plane + `U13-VOUT`)** | `3.3 V` | `35×` on `+3V3` + `C11` (`U13-VOUT`) = `36× 2.2 µF` | `79.2 µF` | **`~57.6 µF`** | `U13` `LDL212DR` min `C_OUT = 1.0 µF`; massive distributed `Z(f)` margin for `STM32H725` + `4×` BNC drivers + `Y2`/`U23` |
| **`VDD_ETH_3V3` / `VDD_ANT_FILT` / `V_ANT_SW` / `VDD_VCXO`** | `3.3 V` | `2×`, `2×`, `1×`, `1× 2.2 µF` (+ `C16` `10 nF` on `VDD_VCXO`) | `2.2–4.4 µF` | **`~1.6–3.2 µF`** | Ferrite-isolated analog/clock islands (`FB1–FB3`) |
| **`VCAP` (`STM32H725` internal LDO)** | `1.2 V` | `C29, C78, C79` (`3× 2.2 µF`) | `6.6 µF` | **`~6.15 µF`** | `STM32H725` requires `3× 2.2 µF` (`≥ 4.4 µF` eff. total) — **well within spec** |
| **`ETH_VDDCR` (`LAN8742A` core)** | `1.2 V` | `C34` (`2.2 µF`) + `C35` (`470 pF`) | `2.2 µF + 470 pF` | **`~2.05 µF + 470 pF`** | `LAN8742A` requires `≥ 1 µF` + `470 pF` — **2× margin** |
| **`Net-(U7-VREFIO)` (`DAC70501` ref)** | `2.5 V` | `C14` (`2.2 µF`) | `2.2 µF` | **`~1.80 µF`** | TI `DAC70501` requires `≥ 150 nF` on `VREFIO` |
| **`VCXO` Loop Filter (`C15`, `C81`)** | `~1.65 V` | `C15` (`Net-(C15-Pad1)`), `C81` (`VCXO_VC`) (`2× 2.2 µF`) | `2.2 µF` / stage | **`~1.95 µF` / stage** | 2nd-order RC corner shifts gently from `27.6 Hz → ~31 Hz` at midscale `1.65 V` (still `> 83 dB` rejection @ `10 kHz`) |

---

## Appendix: Machine-Readable PDN Ingestion Tables

### A.1 JSON Mapping Table (for PDN / SimSurfing Automation)

```json
{
  "board": "DrifTicks-REV1.1",
  "schematic": "hardware/DrifTicks-REV1.1/DrifTicks-REV1.1.kicad_sch",
  "audit_date": "2026-12-28",
  "currency": "RON",
  "eur_to_ron": 4.975,
  "total_fitted_caps": 61,
  "swap_groups": [
    {
      "value": "47pF",
      "package": "0603",
      "qty": 1,
      "refdes": ["C1"],
      "nets": {"RF_ANT_50R / RF_IN_50R": ["C1"]},
      "dc_bias_v": 0.0,
      "current_mpn": "CL10C470JB8NNNC",
      "current_mfr": "Samsung Electro-Mechanics",
      "current_unit_ron": 0.615,
      "murata_mpn": "GCM1885C2A470JA16D",
      "mouser_pn": "81-GCM1885C2A470J16D",
      "simsurfing_id": "GCM1885C2A470JA16#",
      "dielectric": "C0G",
      "voltage_v": 100,
      "tolerance_pct": 5,
      "mouser_stock": 138493,
      "murata_unit_ron": 0.476,
      "delta_ext_ron": -0.139,
      "consolidate_to": null
    },
    {
      "value": "470pF",
      "package": "0603",
      "qty": 1,
      "refdes": ["C35"],
      "nets": {"ETH_VDDCR": ["C35"]},
      "dc_bias_v": 1.2,
      "current_mpn": "C0603C471J5GACTU",
      "current_mfr": "KEMET",
      "current_unit_ron": 0.524,
      "murata_mpn": "GCM1885C2A471JA16D",
      "mouser_pn": "81-GCM1885C2A471J16D",
      "simsurfing_id": "GCM1885C2A471JA16#",
      "dielectric": "C0G",
      "voltage_v": 100,
      "tolerance_pct": 5,
      "mouser_stock": 102151,
      "murata_unit_ron": 0.524,
      "delta_ext_ron": 0.0,
      "consolidate_to": null
    },
    {
      "value": "10nF",
      "package": "0603",
      "qty": 3,
      "refdes": ["C2", "C16", "C41"],
      "nets": {
        "V_ANT_SENSE": ["C2"],
        "VDD_VCXO": ["C16"],
        "Net-(U22-dV/dT)": ["C41"]
      },
      "dc_bias_v": 3.3,
      "current_mpn": "CML0603X7R103KT50V",
      "current_mfr": "SEI Stackpole",
      "current_unit_ron": 0.572,
      "murata_mpn": "GCM188R71H103KA37D",
      "mouser_pn": "81-GCM188R71H103KA7D",
      "simsurfing_id": "GCM188R71H103KA37#",
      "dielectric": "X7R",
      "voltage_v": 50,
      "tolerance_pct": 10,
      "mouser_stock": 414111,
      "murata_unit_ron": 0.572,
      "delta_ext_ron": 0.0,
      "consolidate_to": null
    },
    {
      "value": "100nF",
      "package": "0603",
      "qty": 1,
      "refdes": ["C39"],
      "nets": {"NRST": ["C39"]},
      "dc_bias_v": 3.3,
      "current_mpn": "CC0603MPX7R7BB104",
      "current_mfr": "YAGEO",
      "current_unit_ron": 0.524,
      "murata_mpn": "GRM188R72A104KA35D",
      "mouser_pn": "81-GRM188R72A104KA35",
      "simsurfing_id": "GRM188R72A104KA35#",
      "dielectric": "X7R",
      "voltage_v": 100,
      "tolerance_pct": 10,
      "mouser_stock": 2693565,
      "murata_unit_ron": 0.76,
      "delta_ext_ron": 0.236,
      "consolidate_to": null
    },
    {
      "value": "4.7uF",
      "package": "0603",
      "qty": 1,
      "refdes": ["C9"],
      "nets": {"+5V": ["C9"]},
      "dc_bias_v": 5.0,
      "current_mpn": "CC0603KRX5R7BB475",
      "current_mfr": "YAGEO",
      "current_unit_ron": 1.14,
      "murata_mpn": "GRM185R61C475KE11J",
      "mouser_pn": "81-GRM185R61C475KE1J",
      "simsurfing_id": "GRM185R61C475KE11#",
      "dielectric": "X5R",
      "voltage_v": 16,
      "tolerance_pct": 10,
      "mouser_stock": 38277,
      "murata_unit_ron": 1.14,
      "delta_ext_ron": 0.0,
      "consolidate_to": "GRM188R61E225KA12D"
    },
    {
      "value": "2.2uF",
      "package": "0603",
      "qty": 54,
      "refdes": [
        "C3", "C4", "C5", "C6", "C7", "C8", "C10", "C11", "C13", "C14",
        "C15", "C17", "C18", "C22", "C23", "C24", "C25", "C26", "C27", "C28",
        "C29", "C30", "C31", "C32", "C33", "C34", "C36", "C37", "C38", "C40",
        "C42", "C43", "C44", "C48", "C50", "C52", "C54", "C56", "C58", "C60",
        "C62", "C63", "C64", "C67", "C68", "C69", "C72", "C74", "C76", "C78",
        "C79", "C80", "C81", "C82"
      ],
      "nets": {
        "+3V3": ["C3", "C4", "C7", "C13", "C18", "C22", "C23", "C24", "C25", "C26", "C27", "C28", "C30", "C32", "C37", "C38", "C44", "C48", "C50", "C52", "C54", "C56", "C58", "C60", "C62", "C63", "C64", "C67", "C68", "C69", "C72", "C74", "C76", "C80", "C82"],
        "Net-(U13-VOUT)": ["C11"],
        "VDD_ANT_FILT": ["C6", "C8"],
        "VDD_ETH_3V3": ["C33", "C36"],
        "VDD_VCXO": ["C17"],
        "V_ANT_SW": ["C5"],
        "+5V": ["C10", "C31"],
        "OR_5V": ["C42"],
        "VBUS_USB": ["C40"],
        "VBUS_CAN": ["C43"],
        "VCAP": ["C29", "C78", "C79"],
        "ETH_VDDCR": ["C34"],
        "Net-(U7-VREFIO)": ["C14"],
        "Net-(C15-Pad1)": ["C15"],
        "VCXO_VC": ["C81"]
      },
      "dc_bias_v_by_net": {
        "+3V3": 3.3,
        "Net-(U13-VOUT)": 3.3,
        "VDD_ANT_FILT": 3.3,
        "VDD_ETH_3V3": 3.3,
        "VDD_VCXO": 3.3,
        "V_ANT_SW": 3.3,
        "+5V": 5.0,
        "OR_5V": 5.0,
        "VBUS_USB": 5.0,
        "VBUS_CAN": 5.0,
        "VCAP": 1.2,
        "ETH_VDDCR": 1.2,
        "Net-(U7-VREFIO)": 2.5,
        "Net-(C15-Pad1)": 1.65,
        "VCXO_VC": 1.65
      },
      "current_mpn": "GRM188R61E225KA12D",
      "current_mfr": "Murata Electronics",
      "current_unit_ron": 0.171,
      "murata_mpn": "GRM188R61E225KA12D",
      "mouser_pn": "81-GRM188R61E225KA2D",
      "simsurfing_id": "GRM188R61E225KA12#",
      "dielectric": "X5R",
      "voltage_v": 25,
      "tolerance_pct": 10,
      "mouser_stock": 680093,
      "murata_unit_ron": 0.171,
      "delta_ext_ron": 0.0,
      "consolidate_to": null
    }
  ]
}
```

### A.2 CSV Mapping Table (Flat Per-Rail PDN Import)

```csv
Value,Package,Rail,DC_Bias_V,Qty,RefDes,Current_MPN,Murata_MPN,Mouser_PN,SimSurfing_ID,Dielectric,Voltage_V,Stock,Unit_RON,Ext_RON,Delta_RON,Est_Ceff_uF_Each
47pF,0603,RF_ANT_50R/RF_IN_50R,0.0,1,"C1",CL10C470JB8NNNC,GCM1885C2A470JA16D,81-GCM1885C2A470J16D,GCM1885C2A470JA16#,C0G,100,138493,0.476,0.476,-0.139,0.000047
470pF,0603,ETH_VDDCR,1.2,1,"C35",C0603C471J5GACTU,GCM1885C2A471JA16D,81-GCM1885C2A471J16D,GCM1885C2A471JA16#,C0G,100,102151,0.524,0.524,0.000,0.000470
10nF,0603,V_ANT_SENSE,3.3,1,"C2",CML0603X7R103KT50V,GCM188R71H103KA37D,81-GCM188R71H103KA7D,GCM188R71H103KA37#,X7R,50,414111,0.572,0.572,0.000,0.0097
10nF,0603,VDD_VCXO,3.3,1,"C16",CML0603X7R103KT50V,GCM188R71H103KA37D,81-GCM188R71H103KA7D,GCM188R71H103KA37#,X7R,50,414111,0.572,0.572,0.000,0.0097
10nF,0603,Net-(U22-dV/dT),3.3,1,"C41",CML0603X7R103KT50V,GCM188R71H103KA37D,81-GCM188R71H103KA7D,GCM188R71H103KA37#,X7R,50,414111,0.572,0.572,0.000,0.0097
100nF,0603,NRST,3.3,1,"C39",CC0603MPX7R7BB104,GRM188R72A104KA35D,81-GRM188R72A104KA35,GRM188R72A104KA35#,X7R,100,2693565,0.760,0.760,+0.236,0.097
4.7uF,0603,+5V,5.0,1,"C9",CC0603KRX5R7BB475,GRM185R61C475KE11J,81-GRM185R61C475KE1J,GRM185R61C475KE11#,X5R,16,38277,1.140,1.140,0.000,1.30
2.2uF,0603,+3V3,3.3,35,"C3,C4,C7,C13,C18,C22,C23,C24,C25,C26,C27,C28,C30,C32,C37,C38,C44,C48,C50,C52,C54,C56,C58,C60,C62,C63,C64,C67,C68,C69,C72,C74,C76,C80,C82",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,5.985,0.000,1.60
2.2uF,0603,Net-(U13-VOUT),3.3,1,"C11",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.60
2.2uF,0603,VDD_ANT_FILT,3.3,2,"C6,C8",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.342,0.000,1.60
2.2uF,0603,VDD_ETH_3V3,3.3,2,"C33,C36",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.342,0.000,1.60
2.2uF,0603,VDD_VCXO,3.3,1,"C17",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.60
2.2uF,0603,V_ANT_SW,3.3,1,"C5",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.60
2.2uF,0603,+5V,5.0,2,"C10,C31",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.342,0.000,1.30
2.2uF,0603,OR_5V,5.0,1,"C42",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.30
2.2uF,0603,VBUS_USB,5.0,1,"C40",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.30
2.2uF,0603,VBUS_CAN,5.0,1,"C43",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.30
2.2uF,0603,VCAP,1.2,3,"C29,C78,C79",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.513,0.000,2.05
2.2uF,0603,ETH_VDDCR,1.2,1,"C34",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,2.05
2.2uF,0603,Net-(U7-VREFIO),2.5,1,"C14",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.80
2.2uF,0603,Net-(C15-Pad1),1.65,1,"C15",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.95
2.2uF,0603,VCXO_VC,1.65,1,"C81",GRM188R61E225KA12D,GRM188R61E225KA12D,81-GRM188R61E225KA2D,GRM188R61E225KA12#,X5R,25,680093,0.171,0.171,0.000,1.95
```

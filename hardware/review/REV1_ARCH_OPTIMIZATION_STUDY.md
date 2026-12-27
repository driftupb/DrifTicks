# DrifTicks REV1 — First-Principles Architectural Cost & Performance-Floor Optimization Study

**Scope:** Architecture-level BOM cost and timing/holdover performance-floor study for **DrifTicks REV1 (`rev161` baseline)** following the migration from STM32C593 to **STM32H725ZET6** (LQFP-144). PCB layout changes are explicitly permitted. All `hardware/DriftTicks-REV1/` and `software/` files were inspected strictly read-only.

**Verification Basis:** Every MPN, unit price (1-board exact, RON & EUR at `1 EUR ≈ 4.975 RON`), lifecycle status, and stock count (≥ 5× required qty) was verified via `tools/mouser_bom_mcp`; every IC/MCU electrical limit via `tools/datasheet_pdf_mcp` (`DS_stm32h725ae.pdf`, `DS_LAN8742_00001989A.pdf`, `REN_XL_Crystal_Oscillators_Datasheet_DST_20220302.pdf`, `dac60501.pdf`, `DS_ts3021.pdf`, `lm66100.pdf`, `tps2596.pdf`, `MIC2090_1...pdf`) and `tools/cubemx2_mcp` PLL checks; and loop-filter / antenna-supervisor behavior via `tools/qspice_mcp` headless simulations.

---

## 1. Baseline Summary (`REV161` Live)

### 1.1 Live Mouser BOM & Subsystem Cost Breakdown
Exported via `kicad-cli sch export bom --exclude-dnp` (`J1`, `J3–J5`, `J8`, `J11` excluded from BOM; `R54–R56` DNP) and consolidated at 1-board exact (`attrition=0%`, `rounding=False`):

- **Total Live Mouser BOM:** **308.58 RON (~€62.03)** — **59 unique purchasable MPNs**, **185 fitted pieces**, **0 OOS**, **0 lifecycle issues**.
- *(Reference: with 20% passive attrition + Mouser tier rounding, 323 pcs = 303.56 RON / ~€61.02.)*

| Schematic Sheet / Subsystem | Fitted Pcs | Live Cost (RON) | Live Cost (EUR) | Share of BOM | Key Cost Drivers |
| --- | ---: | ---: | ---: | ---: | --- |
| `02_MCU_USB_Debug` | 38 | 87.17 | €17.52 | 28.2% | `STM32H725ZET6` (61.90), `M50-3600742` (8.51), `USBLC6-2SC6Y` (4.37) |
| `05_ClockTree_DPLL` | 27 | **75.78** | **€15.23** | **24.6%** | `CDCE913PWR` (25.25), `DAC60501MDGSR` (16.16), `XLH53V010` (11.66), `SHT40` (9.15), `PCA9306DCUR` (5.35) |
| `04_GNSS_Antenna` | 22 | **56.58** | **€11.37** | **18.3%** | `MAX-M10M-20B` (37.40), `TS3021ILT` (6.69), `SZESD7205DT5G` (3.37), `RCL1218` 10R (2.23) |
| `03_Ethernet` | 23 | 29.28 | €5.89 | 9.5% | `ARJM11D7-009-AB-EW2` (15.94), `LAN8742A-CZ-TR` (7.28) |
| `01_Power` | 37 | **26.86** | **€5.40** | **8.7%** | `TPS259630DDAR` (5.08), `2× LDL212DR` (4.66), `2× LM66100DCKR` (3.42), `2× SMAJ6.0A` (2.76) |
| `07_CAN_LEDs_Mech` | 15 | 17.58 | €3.53 | 5.7% | `TCAN1472VDDFRQ1` (8.29), `SZNUP2105LT1G` (1.95) |
| `06_BNC_Outputs` | 23 | 15.33 | €3.08 | 5.0% | `4× DF3A6.8LFV,L3F` (4.56), `4× 74LVC2G34GV,125` (4.56), `8× 82R` (3.81) |
| **TOTAL (`REV161` Live)** | **185** | **308.58** | **€62.03** | **100.0%** | **59 unique MPNs, 0 OOS** |

### 1.2 Baseline Timing & Holdover Performance Floor
- **Disciplined Oscillator (`Y1`, `XLH53V010.000000I`):** 10 MHz LVCMOS VCXO, `±50 ppm` APR, `kV = 85 ppm/V` typical (`0.5–2.8 V`), uncompensated crystal stability `±25 ppm` to `±50 ppm` over `-40 to +85 °C` (`~0.5–1.0 ppm/°C` typical indoor slope around 25 °C), phase jitter `750 fs` typ (12 kHz–20 MHz @ 125 MHz).
- **Control DAC (`U7`, `DAC60501MDGSR`):** 12-bit, guaranteed monotonic (`DNL = ±1 LSB max`), internal `2.500 V` VREF (`10 ppm/°C` typ), `14 µVpp` noise (`0.1–10 Hz`).
  - **Voltage step:** `2.500 V / 4096 = 0.6104 mV/LSB`.
  - **Frequency tuning resolution:** `0.6104 mV × 85 ppm/V =` **`51.88 ppb/LSB`**.
- **VCXO Loop Filter (`R13 = 1 kΩ`, `C15 = 2.2 µF`):** 1st-order RC, QSPICE-verified `f(-3 dB) = 73.05 Hz`, `-22.84 dB @ 1 kHz`, `-42.81 dB @ 10 kHz`, DC attenuation `-0.09 dB` (1.0% into `100 kΩ` VC input).
- **Theoretical 100 µs Holdover Duration (`t = 100 µs / |Δf/f|`):**
  - **Indoor lab (`±1 °C` ambient drift, `~0.5 ppm`):** **`200 s` (~3.3 min)** to accumulate `100 µs` phase error.
  - **Worst-case industrial (`-40 to +85 °C`, `±25 ppm`):** **`4.0 s`**.
- **Ethernet RMII Timing (`DS_stm32h725ae.pdf` Table 121 + `DS_LAN8742_00001989A.pdf` Table 5-13):** External 50 MHz `REF_CLK IN` mode gives **`+5.5 ns`** TXEN setup margin (`20.0 - 10.5 - 4.0`) and **`+6.5 ns`** TXD setup margin (`20.0 - 9.5 - 4.0`).

---

## 2. Subsystem-by-Subsystem Trade-Off Tables

### Axis 1 — Clock Tree Rethink (Eliminating `CDCE913PWR` + `PCA9306DCUR` + Entire `+1V8` Rail)

#### Exact `+1V8` + `CDCE913` + `PCA9306` Removal Credit (Verified from KiCad Netlist)
In `REV161`, `+1V8` **only** feeds `U6` (`CDCE913PWR`), `U15` (`PCA9306DCUR`), and `U9` (`74LVC1G34GV,125`). Moving `U9` to `+3V3` to buffer `10 MHz VCXO → PH0 (HSE_BYPASS)` eliminates **17 fitted pieces totaling `37.52 RON` (~€7.54)** before adding the 3.3 V Ethernet clock:

| Removed Group | Exact RefDes Removed | Pcs | Savings (RON) |
| --- | --- | ---: | ---: |
| `+1V8` LDO & LED (`01_Power`) | `U14` (`LDL212DR`), `C12` (`2u2`), `R9, R11` (`10k`), `R10` (`5.1k`), `D4` (`PWR_1V8`), `R30` (`82R`), `R81` (`0R`) | 8 | 4.362 |
| I2C Level Shifter (`05_ClockTree`) | `U15` (`PCA9306DCUR`), `R17` (`100k`), `C21` (`100n`), `R20, R21` (`4.7k`), `C19` (`2u2`) | 6 | 7.569 |
| Clock Synth (`05_ClockTree`) | `U6` (`CDCE913PWR`), `C18, C20` (`2u2`) *(33R `R14–R16` retained for 50M/10M damping)* | 3 | 25.592 |
| **Gross Removal Credit** | **17 parts + entire `+1V8` power domain** | **17** | **37.523** |

#### STM32H725ZET6 Integer PLL Proof for `HSE = 10 MHz` (`PH0` `HSE_BYPASS`)
Per `DS13311 Rev 5` Table 35 (`fHSE_ext = 4–50 MHz`), Table 43 (`PLL1` Wide VCO: `fPLL_IN = 2–16 MHz`, `fVCO = 192–836 MHz`, `VOS1 fPLL_P ≤ 400 MHz`), and Table 45 (`PLL2/PLL3` Wide VCO, p. 153: `fPLL_IN = 2–16 MHz`, `fVCO = 192–960 MHz`):

| Domain | PLL Config (`HSE = 10 MHz`) | Exact Output | Datasheet Limit Check | Improvement vs. Legacy `25 MHz` HSE |
| --- | --- | --- | --- | --- |
| `SYSCLK` / `HCLK` / `TIM` | `PLL1`: `M=1` (`fIN=10 MHz`), `N=80` (`VCO=800 MHz`), `P=2` | **400.000 MHz** (`HCLK=200`, `TIM=200`) | PASS (`fIN=10 MHz ∈ [2,16]`, `VCO=800 ∈ [192,836]`) | **2× higher PFD (10 vs 5 MHz) & 2× lower N (80 vs 160) → -6 dB in-band PLL phase noise!** Table 43: `9 ps` c2c / `7 ps` period jitter typ @ 800 MHz VCO |
| `FDCAN3` | `PLL1Q`: `Q=10` | **80.000 MHz** | PASS (exact integer) | Same exact 80 MHz, zero fractional error |
| `USB FS` *(on `USB_OTG_HS` internal FS PHY, `RCC_D2CCIP2R.USBSEL = 0b10`)* | `PLL3`: `M=1` (`fIN=10 MHz`), `N=48` (`VCO=480 MHz`), `Q=10` *(Alts: `N=72, VCO=720 MHz, Q=15` for lowest jitter; `N=24, VCO=240 MHz, Q=5` for lowest power)* | **48.000 MHz** | PASS (`fIN=10 MHz ∈ [2,16]`, `VCO ∈ [192,960]` per `DS13311` Table 45 & §3.43) | Pure-integer **0 ppm** 48 MHz clock for internal 12 Mbps Full-Speed PHY locked to 10 MHz VCXO (zero fractional-N needed; `HSI48 + CRS` synced to USB SOF remains available as a zero-PLL fallback) |

#### Quantitative Comparison of All Three 3.3 V-Only Clock Tree Alternatives

| Option | Candidate MPN (Mouser Verified) | Stock | Lifecycle | Unit + Support (RON) | Net Δ vs. Baseline | RMII TXEN Margin | RMII Clock Spec vs. `LAN8742A` Table 5-14 (`±50 ppm`, `40–60%`, `<150 ps p-p`) | Pros / Cons & Layout Impact |
| --- | --- | ---: | --- | ---: | ---: | --- | --- | --- |
| **Baseline** | `CDCE913PWR` + `PCA9306` + `U14` | 1,868 | Active | 37.52 | 0.00 | **+5.5 ns** | PASS (VCXO-coherent) | Requires `+1V8` rail, I2C boot dependency, highest cost. |
| **Opt 1A (Pin-Strapped ×5 PLL)** | `501MLFT` (Renesas/IDT ICS501) | 2,203 | **End of Life** | 9.68 + 0.17 = 9.85 | **-27.67 RON** | **+5.5 ns** | **MARGINAL:** `45–55%` duty, `25 ps` 1σ / `±70 ps` (`140 ps p-p`) abs period jitter vs `150 ps p-p` max! | **REJECTED for new spin:** EOL lifecycle AND `140 ps p-p` jitter sits right at the `150 ps p-p` `LAN8742A` ceiling. *(Note: TI `CDCS503PWR` [9.47 RON] & `CDCS504TPWRQ1` [8.29 RON] are Active but only support `×1/×4`, NOT `×5`!)* |
| **Opt 1B (3.3 V I2C Synth)** | `SI5351C-B-GM` (Skyworks, QFN-20 w/ `CLKIN`) *(Alt: TI `CDCE906PWR`, 3.3 V TSSOP-20, 1,395 stk, `28.46 RON`)* | 41,557 | Active | 25.25 + 0.34 = 25.59 | **-11.93 RON** *(or -8.72 for `CDCE906`)* | **+5.5 ns** | PASS (`~40–60 ps p-p`) | Drops `+1V8`/`PCA9306` and stays 10 MHz-coherent, **but** costs ~25–28 RON (vs. 3.28 RON for a 50 MHz XO) and still needs I2C boot. *(Exhaustive Mouser sweep confirmed cheap pin-strapped `×5` parts—`ICS501/502`, `PT7C4511`, `NB3N502`, `CY22150`—are EOL/0-stock; active `CDCS503/504` only do `×1/×4`; `PL611-01` is blank OTP; `LMK3C0105` has no `CLKIN`.)* |
| **Opt 2 (Dedicated 50 MHz 3.3 V Crystal XO) — WINNER** | **`SG-210STF 50.0000ML5`** (Epson, 2520) *(Alt: `ASE2-50.000MHZ-L-C-T` @ 5.03 RON, 986 stk; `7X-50.000MBE-T` @ 7.06 RON, 1,782 stk)* | **1,235** | **Active** | **3.28 + 0.17 = 3.45** | **-34.07 RON (-€6.85)** | **+5.5 ns** | **WIDE PASS:** `±50 ppm` (`-40..+85 °C`), `45–55%` duty, crystal phase noise `-158 dBc/Hz @ 100 kHz` (`<15 ps p-p` jitter, 10× below limit!) | **Best overall:** Zero I2C boot dependency, zero EOL risk, 10× jitter margin, preserves full `+5.5 ns` TXEN / `+6.5 ns` TXD margin, frees **34.07 RON** & **15 parts**. Ethernet 100BASE-TX is asynchronous (`±50 ppm`), while STM32H725 `ETH_PTP` timestamps run off `HCLK` (locked to 10 MHz VCXO). **Layout impact: Medium** (remove `U6/U14/U15`, add 2520 XO near `U19`/`PA1`). |
| **Opt 3 (25 MHz Crystal on `LAN8742A` `REFCLKO`)** | `TSX-3225 25.0000MF10Z-C0` (Epson, 10 ppm) + `2× 18pF` | 282 | Active | 2.00 + 1.23 - 0.95 = 2.28 | **-35.25 RON** | **+1.2–1.5 ns (TIGHT!)** | PASS (internal PHY PLL) | Saves only **1.18 RON (€0.24)** over Opt 2 while slashing TXEN setup margin from `+5.5 ns` to `20.0 - 10.5 - 7.5 = +2.0 ns` gross (`~1.2–1.5 ns` after PCB trace + skew per `LAN8742A` Table 5-12) and requiring `LED2/nINTSEL` strap inversion (`R51` pull-down). **Not worth €0.24.** |

---

### Axis 2 — Oscillator, DAC & Control Loop (Cost-Down vs. Performance Floor)

#### 2A. Control DAC Comparison (Verified via `dac60501.pdf` & `DS_stm32h725ae.pdf` Tables 90–92)

| DAC Option | MPN (Mouser Verified) | Stock | Unit Cost (RON) | Δ vs. `DAC60501` | Bits / DNL / Monotonicity | VREF Drift | Step on `XLH53V` (`85 ppm/V`) | Step on S3 VCTCXO (`12.5 ppm/V`) | Layout Impact |
| --- | --- | ---: | ---: | ---: | --- | --- | ---: | ---: | --- |
| **Baseline** | `DAC60501MDGSR` | 1,483 | 16.16 | 0.00 | 12-bit / `±1 LSB` / **12-bit mono** | `10 ppm/°C` typ | **51.88 ppb/LSB** | 7.63 ppb/LSB | None |
| **Cost-Down (Internal DAC + `VREFBUF`)** | STM32H725 `PA4` (`DAC1_OUT1`) + `VREFBUF` | On-MCU | **0.00** | **-16.33** *(incl. decap)* | 12-bit / `±2 LSB` / **10-bit mono** | `VREFINT + 100 ppm/°C` *(up to ~130 ppm/°C)* | 51.88 ppb/LSB *(effective 10-bit mono)* | **7.63 ppb/LSB** | **Low–Med:** Must disconnect `U5.35 (VREF+)` from `+3V3` and decouple with `1–2.2 µF`! Populate `R56` (0R), remove `U7`. |
| **Cost-Down + Ext VREF** | STM32H725 `PA4` + `REF3025EAIDBZR` (SOT-23-3) | 661 | 8.08 | **-8.08** | 12-bit / `±2 LSB` / 10-bit mono | `20 ppm/°C` max | 51.88 ppb/LSB | **7.63 ppb/LSB** | **Low–Med:** Isolate `VREF+`, add SOT-23-3 `REF3025EAIDBZR`. |
| **14-Bit Drop-In** | **`DAC70501MDGSR`** (VSSOP-10) | **466** | **28.57** | **+12.41** | **14-bit** / `±1 LSB` / **14-bit mono** | `10 ppm/°C` typ | **12.97 ppb/LSB (4×)** | 1.91 ppb/LSB | **Zero** (pin-for-pin drop-in for `U7`) |
| **16-Bit Drop-In** | **`DAC80501MDGSR`** (VSSOP-10) | **2,226** | **45.21** | **+29.05** | **16-bit** / `±1 LSB` / **16-bit mono** | **`5 ppm/°C` typ** | **3.24 ppb/LSB (16×)** | 0.48 ppb/LSB | **Zero** (pin-for-pin drop-in for `U7`) |

*Note on STM32H725 `DAC1_OUT1` headroom:* With output buffer ON, `VDAC_OUT = 0.2 V` to `VREF+ - 0.2 V` (`0.2–2.3 V` at `2.5 V` VREF), which sits cleanly inside both `XLH53V010` (`0.5–2.8 V`) and `ECS-VC-TXO32-S3` (`0.5–2.5 V`) linear control windows.

#### 2B. 10 MHz Disciplined Oscillator Comparison (Holdover Floor)

| Oscillator Option | MPN (Mouser Verified) | Stock | Unit Cost (RON) | Δ vs. `XLH53V` | Stability (`-40..+85 °C`) | Pull Range / `kV` | 100 µs Holdover (Lab `±1–5 °C`) | 100 µs Holdover (Full `-40..+85 °C`) | Notes & Layout Impact |
| --- | --- | ---: | ---: | ---: | --- | --- | ---: | ---: | --- |
| **Baseline VCXO** | `XLH53V010.000000I` (Renesas, 5032) | 732 | 11.66 | 0.00 | `±25 ppm` (uncomp.) | `±50 ppm` APR (`85 ppm/V`) | ~200 s (3.3 min @ 0.5 ppm) | **4.0 s** | Native 3.3 V LVCMOS. |
| **Stratum-3 VCTCXO (Iso-Cost Floor Winner)** | **`ECS-VC-TXO32-S3-33-100-BN-TR`** (ECS, 3225) | **1,232** | **61.58** *(+1.98 squarer)* | **+51.90** | **`±0.28 ppm` (±280 ppb!)** | `±10–15 ppm` (`~12.5 ppm/V`) | **`~9,090 s` (~2.5 hr @ ±5 °C)** | **`357 s` (~6.0 min — 90×!)** | Clipped sinewave (`≥0.8 Vpp`): requires AC-coupling (`10 nF`) + `74LVC1GU04GV,125` (`0.663 RON`, 188 stk) + `100 kΩ` self-bias squarer. **Layout impact: Medium.** |
| **HCMOS VCTCXO** | `LFTVXO009912` (IQD `CFPT-126`, 7050) | 1,491 | 85.60 | +73.94 | `±0.50 ppm` | `±5 ppm` min (`~5 ppm/V`) | `~5,000 s` (~1.4 hr) | `200 s` (3.3 min) | Native HCMOS, no squarer, but **+24 RON pricier** and **1.8× worse** thermal stability than `ECS-VC-TXO32-S3`. |

#### 2C. VCXO Loop Filter Upgrade (QSPICE Verified — Zero New BOM MPNs)
Adding one `1 kΩ` (`RC0603FR-071KL`, `0.476 RON`) and one `2.2 µF` (`GRM188R61E225KA12D`, `0.171 RON`) converts the 1st-order RC filter into a **2nd-order passive RC low-pass** for **`+0.65 RON`** and **0 new MPNs**:

| Topology | DC Loss (into `100 kΩ` VC) | `f(-3 dB)` | Mag @ `1 kHz` | Mag @ `10 kHz` | Mag @ `100 kHz` | 1% Settling | Cost Δ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Baseline 1st-Order (`1k + 2.2µF`)** | -0.09 dB (1.0%) | 73.05 Hz | -22.84 dB | -42.81 dB | -62.81 dB | 9.8 ms | 0.00 |
| **2nd-Order Symmetric (`1k+2.2µF → 1k+2.2µF`) — RECOMMENDED** | **-0.17 dB (2.0%)** | **27.57 Hz** | **-45.78 dB (+22.9 dB)** | **-85.63 dB (+42.8 dB)** | **-125.62 dB (+62.8 dB)** | ~25 ms | **+0.65 RON** |
| **2nd-Order Asymmetric (`1k+2.2µF → 4.7k+2.2µF`)** | -0.48 dB (5.4%) | 12.70 Hz | -59.10 dB (+36.3 dB) | -99.07 dB (+56.3 dB) | -139.06 dB (+76.3 dB) | ~60 ms | +0.65 RON |

---

### Axis 3 — Power Input Protection & OR-ing (`01_Power`, Keeping `LDL212DR` on `+3V3`)

| Sub-Block | Current Baseline | Alternative Evaluated (Mouser Verified) | Stock | Cost Δ (RON) | Verdict & Engineering Rationale |
| --- | --- | --- | ---: | ---: | --- |
| **Dual-5V Ideal Diode OR-ing** | `2× LM66100DCKR` (`3.42 RON`, `79 mΩ` typ, 1.5 A, reverse-blocking) | **`1× LM66200DRLR`** (`3.33 RON`, dual-input ideal diode OR-ing, `40 mΩ`, 2.5 A, SOT-583) | 33,950 | **-0.09** | **Optional area/part-count win (-1 IC):** Identical price, half the `R_ON` (`40` vs `79 mΩ`), automatic highest-voltage / priority OR-ing. |
| **Schottky Diode OR-ing (Tested & Rejected)** | `2× LM66100DCKR` (`3.42 RON`) | `2× SS12_R1_00001` (`2.38 RON`) or `2× PMEG2010BER-QX` (`4.66 RON`) | 2,167 | -1.04 to +1.24 | **REJECTED:** Saves at most `1.04 RON` (€0.21) while adding `350–450 mV` voltage drop (reducing `LDL212DR` dropout margin on sagging USB ports) and reverse leakage back-feeding an unpowered USB/CAN host. |
| **eFuse / OVP / OCP** | `TPS259630DDAR` (`5.08 RON`, 2.7–19 V, 89 mΩ, OVP + OCP + soft-start) | `TPS259530DSGR` (`4.94 RON`, WSON-8) or discrete polyfuse + TVS | 3,538 | -0.14 | **KEEP `TPS259630DDAR`:** Only `0.14 RON` difference vs WSON-8 `TPS2595` (harder to hand-solder than SOIC-8 `DDAR`). Removing eFuse loses true overvoltage clamping (`>6.1 V` CAN 5 V fault protection). |
| **TVS & Reverse Protection** | `2× SMAJ6.0A/TR13` (`2.76`) + `SS12` (`1.19`) | Keep as-is | 5,900 | 0.00 | **KEEP:** `3.95 RON` total for full dual-port 400 W surge + negative-transient clamping is already cost-optimal. |

---

### Axis 4 — BNC Output Drivers & ESD (`06_BNC_Outputs`)

| Driver Architecture | MPN (Mouser Verified) | Stock | Total Cost (RON) | Δ vs. Baseline | 50 Ω Drive & Skew / Crosstalk Analysis | Verdict |
| --- | --- | ---: | ---: | ---: | --- | --- |
| **Baseline (Per-Channel Dual Gate)** | `4× 74LVC2G34GV,125` + `8× 82R` + `4× DF3A6.8LFV,L3F` | 2,464 | 4.56 *(drivers only)* | 0.00 | `±48 mA` combined per channel (`~8 Ω || 82 Ω/2 ≈ 49 Ω` source-matched → clean `1.65 Vpp` into `50 Ω`), **zero inter-channel ground bounce** (isolated SOT-23-6 + local `2.2 µF` decap per BNC). | **KEEP (Optimal)** |
| **1:4 Clock Fanout Buffer** | `LMK1C1104APWR` (TI, TSSOP-8) | 3,500 | 15.89 | **+11.33** | **ARCHITECTURALLY INCOMPATIBLE:** `LMK1C1104` / `CDCLVC1104` has **1 input → 4 identical outputs**, whereas DrifTicks drives **4 independent signals** (`10 MHz`, `SAMP`, `1 PPS`, `TRIG`). Even if used only for 10 MHz, it costs 3.5× more than all 4 `74LVC2G34GV,125` combined. | **REJECTED** |
| **Single Quad Buffer (`74LVC125A`)** | `SN74LVC125APWR` (~1.50 RON) | — | ~1.50 | -3.06 | Only 1 gate/channel (`~16 Ω` Rout, `24 mA` max vs `48 mA` needed for `50 Ω` back-terminated `33 mA` drive) and shared `VCC/GND` bondwire couples 10 MHz switching noise into `1 PPS` and `TRIG`. | **REJECTED** |

---

### Axis 5 — GNSS Active Antenna Supervisor (`04_GNSS_Antenna`)

| Component | Baseline MPN & Cost | Candidate MPN (Mouser Verified) | Stock | Cost Δ (RON) | Datasheet & QSPICE Verification | Verdict |
| --- | --- | --- | ---: | ---: | --- | --- |
| **High-Side Open-Detect Comparator (`U2`)** | `TS3021ILT` (`6.69 RON`, RRI, `Vos = ±6 mV` max @ 25 °C) | **`MCP6541T-I/OT`** (Microchip, SOT-23-5, RRI `Vss-0.3V` to `Vdd+0.3V`, push-pull, `Vos = ±7 mV` max, 600 nA) *(Alt: `NCS2200SN1T1G` @ `1.66 RON`, 14,574 stk)* | **127,731** | **-4.84** | **QSPICE verified** with live `R3 = 470 Ω` / `R4 = 100 kΩ` (`V_ref_drop = 15.4 mV`): across full `±7 mV` `Vos` corner, `I_trip = 0.84–2.24 mA` (1.54 mA nom) — cleanly separates open (`0 mA`) from active antenna (`5–30 mA`). *(Trap avoided: `LMV331` @ 1.00 RON is NOT rail-to-rail input and fails at `3.285 V`!)* | **SWAP (`-4.84 RON`)** — Low layout impact (check SOT-23-5 pinout vs `TS3021`). |
| **Current-Sense Shunt (`R1`, 10 Ω)** | `RCL121810R0FKEK` (`2.23 RON`, 1 W) | `RMHT0805FT10R0` (`1.47 RON`, 0.5 W, 0805) | 9,770 | **-0.76** | QSPICE verified `P(R1) = 119 mW` at `MIC2091` `100 mA` limit (`~225 mW` at `150 mA` worst-case before thermal shutdown). `0.5 W` gives `>2.2×` margin; `1 W` `RCL1218` gives `4.4×` margin for `+0.76 RON`. | **Optional (`-0.76 RON` in Cost-Down; keep 1 W in Balanced/Perf).** |
| **Switch + Logic (`U4`, `U3`)** | `MIC2091-1YM5-TR` (`1.24`) + `NC7WZ07P6X` (`0.48`) | Keep as-is | 55,245 | 0.00 | Already `1.72 RON` combined for true 100 mA hardware current limiting + open-drain fault/short reporting. | **KEEP** |

---

## 3. Three Concrete Pareto Proposals

### 3.1 Side-by-Side Architecture, BOM Delta & Performance Floor Table

| Metric / Subsystem | Baseline (`REV161` Live) | **Option A: Max Cost-Down** | **Option B: Iso-Cost Perf Floor** *(B1: Stratum-3 VCTCXO)* | *(B2 Alt: 16-bit DAC Floor)* | **Option C: Recommended Sweet Spot** |
| --- | --- | --- | --- | --- | --- |
| **Total Mouser BOM (1-Board Exact)** | **308.58 RON (€62.03)** | **253.14 RON (€50.88)** | **305.89 RON (€61.49)** *(≤ Baseline!)* | **299.37 RON (€60.17)** *(≤ Baseline!)* | **282.73 RON (€56.83)** |
| **BOM Delta vs. Baseline** | — | **-55.45 RON (-18.0%)** | **-2.69 RON (-0.9%)** | **-9.22 RON (-3.0%)** | **-25.86 RON (-8.4%)** |
| **Fitted Piece Count** | 185 pcs | **169 pcs (-16)** | **175 pcs (-10)** | **172 pcs (-13)** | **172 pcs (-13)** |
| **`+1V8` Rail (`U14`) & `PCA9306` (`U15`)** | Present (14 parts) | **ELIMINATED** | **ELIMINATED** | **ELIMINATED** | **ELIMINATED** |
| **Ethernet 50 MHz Clock** | `CDCE913PWR` (I2C) | `SG-210STF 50.0000ML5` | `SG-210STF 50.0000ML5` | `SG-210STF 50.0000ML5` | `SG-210STF 50.0000ML5` |
| **MCU `PH0` HSE Clock** | 25 MHz (via `CDCE913`) | **10 MHz VCXO** (via `U9` @ 3.3V) | **10 MHz VCTCXO** (via `U9` @ 3.3V) | **10 MHz VCXO** (via `U9` @ 3.3V) | **10 MHz VCXO** (via `U9` @ 3.3V) |
| **RMII TXEN Setup Margin** | +5.5 ns | **+5.5 ns** | **+5.5 ns** | **+5.5 ns** | **+5.5 ns** |
| **10 MHz Disciplined Oscillator** | `XLH53V010` (±25 ppm) | `XLH53V010` (±25 ppm) | **`ECS-VC-TXO32-S3` (±0.28 ppm!)** + `74LVC1GU04` | `XLH53V010` (±25 ppm) | `XLH53V010` (±25 ppm) |
| **Control DAC & Reference** | `DAC60501MDGSR` (12b, 10 ppm/°C) | STM32 `DAC1` (12b) + `VREFBUF` | STM32 `DAC1` (12b) + `VREFBUF` *(+8.08 RON for `REF3025EAIDBZR`)* | **`DAC80501MDGSR`** (16b, `5 ppm/°C`) | **`DAC70501MDGSR`** (14b, `10 ppm/°C`) |
| **VCXO Loop Filter** | 1st-order RC (`73 Hz`) | **2nd-order RC (`27.6 Hz`, +43 dB @ 10 kHz)** | **2nd-order RC (`27.6 Hz`, +43 dB @ 10 kHz)** | **2nd-order RC (`27.6 Hz`, +43 dB @ 10 kHz)** | **2nd-order RC (`27.6 Hz`, +43 dB @ 10 kHz)** |
| **Frequency Step Resolution** | 51.88 ppb/LSB | 51.88 ppb/LSB *(10b mono)* | **7.63 ppb/LSB (6.8×)** | **3.24 ppb/LSB (16×)** | **12.97 ppb/LSB (4×)** |
| **100 µs Holdover (Indoor `±1–5 °C`)** | ~200 s (3.3 min) | ~200 s (3.3 min) | **`~9,090 s` (~2.5 hr!)** | ~200 s (3.3 min) | ~200 s (3.3 min) |
| **100 µs Holdover (`-40..+85 °C` Max)** | 4.0 s | 4.0 s | **`357 s` (~6.0 min — 90×!)** | 4.0 s | 4.0 s |
| **Power Input OR-ing & Protection** | `2× LM66100` + `TPS259630` + `U13` | `1× LM66200DRLR` + `TPS259630` + `U13` | `2× LM66100` + `TPS259630` + `U13` | `2× LM66100` + `TPS259630` + `U13` | `2× LM66100` + `TPS259630` + `U13` |
| **GNSS Antenna Supervisor** | `TS3021ILT` + `RCL1218` 1W | `MCP6541T-I/OT` + `RMHT0805` 0.5W | `MCP6541T-I/OT` + `RCL1218` 1W | `MCP6541T-I/OT` + `RCL1218` 1W | `MCP6541T-I/OT` + `RCL1218` 1W |
| **BNC Drivers & ESD** | `4× 74LVC2G34` + `4× DF3A6.8LFV` | Unchanged | Unchanged | Unchanged | Unchanged |
| **PCB Layout Spin Severity** | — | Medium | Medium–High (squarer + `VREF+` split) | **Low–Medium** (drop `1V8`/`U6`/`U15`, add 2520 XO) | **Low–Medium** (drop `1V8`/`U6`/`U15`, add 2520 XO) |

### 3.2 Proposal Recommendations
- **Choose Option A (`253.14 RON`, -18.0%)** if absolute lowest BOM cost is the primary objective and GPSDO operation is predominantly GNSS-locked (where the 1 Hz disciplining loop tracks out internal `VREFBUF` thermal drift).
- **Choose Option B (`305.89 RON`, -0.9% — Stratum-3 VCTCXO)** if **GNSS-denied holdover** is the primary engineering KPI: for **2.69 RON less than baseline**, holdover jumps **90×** (`357 s` worst-case / `~2.5 hr` lab) and tuning resolution tightens **6.8×** (`7.63 ppb/LSB`). *(If strict 16-bit DAC monotonicity and zero clipped-sinewave analog circuitry are preferred over holdover, **Option B2** delivers `3.24 ppb/LSB` at `299.37 RON`.)*
- **Choose Option C (`282.73 RON`, -8.4% — Recommended Balanced Sweet Spot)** for the cleanest REV1.1 / REV2 spin: it eliminates the entire `+1V8` rail, `CDCE913PWR`, `PCA9306DCUR`, and I2C clock-boot sequencing; saves **25.86 RON (~€5.20)** and **13 parts**; upgrades DAC resolution **4×** (`12.97 ppb/LSB`) via pin-for-pin `DAC70501MDGSR`; adds **+42.8 dB** of 10 kHz DAC noise rejection for `0.65 RON`; and requires zero analog squarer tuning or `VREF+` rail splitting.

---

## 4. Open Verification Checks Before Committing to a Layout Spin

1. **`SG-210STF 50.0000ML5` RMII Fanout Integrity (QSPICE / Bench):** Confirm that driving both `LAN8742A` (`XTAL1`, `~5 pF`) and `STM32H725` (`PA1`, `~5 pF`) via a short symmetric Y-branch with dual `33 Ω` series damping resistors (`R14`, `R15`) meets `LAN8742A` Table 5-14 (`40–60%` duty, `<150 ps p-p` jitter) and exhibits `<0.3 ns` clock skew between PHY and MAC.
2. **STM32H725 `10 MHz` HSE Bypass Firmware Bring-Up:** Update `.ioc` (`RCC.HSE_VALUE=10000000`, `PLL1 M=1, N=80, P=2, Q=10`, `PLL3 M=1, N=48, Q=10`), verify `ETH_PTP` subsecond timestamp accuracy against `1 PPS`, and confirm **USB FS** enumeration (on the `USB_OTG_HS` internal FS PHY) at 48.000 MHz without `HSI48`.
3. **Option A / B1 Only — `VREF+` Isolation & `DAC1_OUT1` DNL Check:** On the PCB, sever the direct `+3V3` tie to `U5.35 (VREF+)` and add a local `1 µF` (`0.5–1.5 µF` per `DS13311` Table 92) capacitor to `VSSA`; bench-verify `DAC1_OUT1` monotonicity and `VREFBUF` thermal drift over a `25 → 55 °C` enclosure warm-up.
4. **Option B1 Only — Clipped-Sinewave Squarer Bench Check:** Verify `ECS-VC-TXO32-S3-33-100-BN-TR` (`0.8 Vpp` clipped sine) → `10 nF` → `74LVC1GU04GV,125` (`100 kΩ` feedback bias) duty cycle (`47–53%`) and additive phase jitter on a 10 MHz phase-noise analyzer / scope before driving `U9` (`PH0`) and `U10` (`BNC_10MHz`).
5. **`MCP6541T-I/OT` Pinout & Open/Short Threshold Bench Check:** Verify SOT-23-5 pin assignment (`Pin 1 OUT`, `Pin 2 VSS`, `Pin 3 IN+`, `Pin 4 IN-`, `Pin 5 VDD`) against the existing `TS3021ILT` footprint (note `TS3021ILT` has `Pin 5 VCC` / `Pin 2 GND` — verify exact pin-by-pin match in KiCad symbol before layout!) and bench-test open (`0 mA`), nominal (`15 mA`), and dead-short (`0 Ω`) antenna states.

# DrifTicks REV1 · schematic 10.0

24 December 2026 | Engineering changes from rev90 | Prototype validation pending

## Changes and remaining checks

- **B1 / J7** uses the project footprint Harwin_M50-3600742. Compare the [Harwin drawing](https://www.mouser.com/datasheet/2/181/M50_360-1133637.pdf), sheet 2. Two columns at ±1.94 mm, odd pins left, 1.27 mm pitch, 2.62 × 0.80 mm pads, 6.50 mm span and 1.26 mm gap. Mark pad 1 and check cable access on the PCB. No 3D model included.
- **M4 / U19** now has external 10 kΩ pull-ups R64–66 on pins 11, 8 and 7. Check mode 111 at nRST release and read back the straps. Keep the MCU pins high impedance until sampling. R51 holds reset low. Firmware must hold PC0 low for at least 25 ms after valid power and until the reference clock is stable.
- **M5 / U4** has a 100 kΩ EN pull-down R67. R59 remains on FAULT only. Measure EN during GNSS startup and retry. The [MIC2091](https://ww1.microchip.com/downloads/en/DeviceDoc/MIC2090_1.pdf) table gives 250 mA maximum at VOUT = 0. At an assumed 250 mA through 10 Ω +1%, R1 dissipates 0.631 W or 63 mJ per 100 ms. The [Vishay RCL1218](https://www.vishay.com/docs/20046/rcle3.pdf) is rated 1 W at 70 °C under specified mounting conditions. A downstream short leaves voltage across R1, so that table row alone cannot bound the actual waveform. Measure peak and RMS current, retry timing and temperature with the final copper.
- **M6 / inputs** corrects D10 polarity. D10 and D16 have pad 1 on raw CAN and USB power respectively. D18 and D17 clamp negative excursions at the corresponding eFuse outputs. All four pad 2 connections go to GND. U23 and U22 feed U18 and U17 respectively. Connect both eFuse thermal pads to GND with short returns. Place the TVS parts at the connectors. See [TI TPS2596](https://www.ti.com/lit/ds/symlink/tps2596.pdf), pp. 4–8, 28 and 34, [Littelfuse SMAJ](https://www.littelfuse.com/assetdocs/littelfuse_tvs_diode_smaj_datasheet?assetguid=13c2a823-03b8-4d1f-9ddc-9b44670aed9d) and [Vishay B120](https://www.vishay.com/docs/88946/b120.pdf).
- **M8** corrects the Samsung C1 description. Retain U5 pending receipt. Mouser returned zero available for STM32C593RET6 and S4B-XH-A(LF)(SN). Confirm J8 allocation before ordering. No substitute connector qualified.
- **O1** retains R46/R47. At fixed LED voltage, 330 Ω would raise current by 42% and save one feeder. Verify reset levels and brightness before adopting that option.
- **Drawing** moves the PHY, translator, BNC clamp, reset and antenna captions and adds startup notes. All seven intentional exceptions remain in force. C41 and C44 are new 10 nF slew timing parts. C9 remains 4.7 µF bulk. Bypass capacitors remain 2.2 µF. With paired 82 Ω paths into 50 Ω, the ideal per-gate current is 18.13 mA at 3.3 V and 19.04 mA at 3.45 V with −1% resistors. Verify the 18.5 mA target on hardware.

## Input operating envelope

Use regulated 5 V sources rated for at least 1.5 A each. The 909 Ω setting gives 0.949–1.051 A per input at the TI test point, before resistor tolerance. The 10 nF ramp estimate is 1.13 ms to 5 V. The two paths can share current. Neither a combined 1 A ceiling nor USB host current negotiation is implemented. Do not rely on unrestricted power from a PC port. The latch-off parts require reset after a latched fault.

The 27 kΩ / 2.4 kΩ / 8.2 kΩ divider sets nominal OVLO at 5.50 V. Including 1% resistor extremes and 1.17–1.22 V threshold gives about 5.28–5.68 V before leakage. The upper corner exceeds the [LM66100](https://www.ti.com/lit/ds/symlink/lm66100.pdf) recommended 5.5 V. Scope each input and protected node on hot plug, source removal, dual feed, short and load steps. Check against 6 V absolute maximum including overshoot. Check U16 gets at least 4.5 V at maximum load and minimum source voltage. The raw TVS is pulse protection only. Exclude sustained 12/24 V and reverse polarity. Firmware and physical tests remain outstanding.

## Mouser API snapshot · 24 December 2026

All eight new order codes returned MOQ and multiple 1. Lifecycle fields were blank. Recheck availability and manufacturer status at release. Prices are RON per part.

| Manufacturer and MPN | Stock | 1 | 10 |
|---|---:|---:|---:|
| TI TPS259630DDAT | 21140 | 5.72 | 4.13 |
| Vishay RCL121810R0FKEK | 5486 | 2.23 | 0.931 |
| Vishay B120-E3/61T | 10790 | 1.95 | 0.958 |
| Littelfuse SMAJ6.0A | 1832 | 2.38 | 1.25 |
| Panasonic ERJ-3EKF9090V | 26977 | 0.476 | 0.112 |
| Yageo RC0603FR-072K4L | 104969 | 0.476 | 0.08 |
| Yageo RC0603FR-078K2L | 11306 | 0.476 | 0.08 |
| Yageo RC0603FR-0727KL | 275049 | 0.476 | 0.08 |

## Reproduction and verification

Run from the repository root with KiCad 10 installed. Use a disposable staging directory outside the project. The generator copies project settings into staging and reads the project libraries. It does not install its output.

```powershell
python -B hardware/review/generate_full_system_a1_v10.py "$env:TEMP/DrifTicks-check/REV1"
```

- 249 references including DNP, 69 distinct MPN fields, 174 nets and 682 terminals. Added C40–45, D16–18, R64–77 and U22–23. No removals. The original 234 component units retained their UUIDs. All footprint files resolved and all numbered pad sets matched the exported pin sets.
- The generator compares against rev90.net. Only D10.1/2 and U17.1/U18.1 move among the original terminals. J7 and R1 change footprints. The live export matched staged parts, footprints, MPNs, datasheet fields and pin maps. KiCad reported registry preference write errors and existing temporary directories, but all three exports returned success.
- ERC severity-all with project settings returned zero violations. The geometry audit returned 58 non-junction crossings, zero GND/wire, symbol/wire and symbol/symbol collisions, and zero project constraint flags using the existing U1, U19, U21, Y1 allowlist. Seven four-way wire joins had dots and single-net membership. No unsplit junctions found. PDF review included the whole A1 sheet and enlarged power, PHY/debug, translator, GNSS and BNC regions.


Schematic SHA-256: 56dbf3165bcb50d2343d70e6b2ba0cf1816582c89ac618257fec75ae08e350f3

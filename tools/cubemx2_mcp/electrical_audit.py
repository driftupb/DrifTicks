"""Electrical, IO-structure, and reset/strap state auditor for STM32CubeMX2 projects.

Inspects every assigned pin in an `.ioc2` (and optionally active KiCad schematic pins)
against ST's official DFP `*_pinout.json` metadata (`io_structure`, `power_source`,
reset/debug/boot pad attributes) to catch common schematic & bring-up traps:
- 3.3 V-only (`TT`) vs 5 V-tolerant (`FT`) pins
- I2C Fast-Mode Plus (`FT_f`) capability on I2C pins
- Analog (`FT_a`) capability on ADC/DAC/COMP pins
- Non-debug functions placed on reset-active JTAG/SWD/BOOT0 pins (`PA15` JTDI, `PB4` NJTRST, `PB3` JTDO, `PH2-BOOT0`)
- ETH RMII RX PHY-strap reminder (`CRS_DV`, `RXD0`, `RXD1`)
- HSE `PH1-OSC_OUT` usage when `PH0-OSC_IN` is active
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .dfp_db import McuPinoutDB, load_pinout_db
from .ioc1_parser import extract_ioc1_pinout_state, is_ioc1_file, parse_ioc1
from .ioc2_parser import extract_pinout_state, normalize_pin_short_name, parse_ioc2
from .kicad_compare import extract_stm32_pins_from_netlist

DEBUG_RESET_PADS = {
    "JTMS": "PA13/JTMS-SWDIO defaults to SWDIO with internal pull-up out of reset.",
    "SWDIO": "SWDIO defaults to debug AF0 with internal pull-up out of reset.",
    "JTCK": "PA14/JTCK-SWCLK defaults to SWCLK with internal pull-down out of reset.",
    "SWCLK": "SWCLK defaults to debug AF0 with internal pull-down out of reset.",
    "JTDI": "JTDI (PA15) defaults to JTAG AF0 with internal pull-up out of reset until firmware reconfigures it.",
    "JTDO": "JTDO/SWO (PB3) defaults to JTAG AF0 out of reset until firmware reconfigures it.",
    "NJTRST": "NJTRST (PB4) defaults to JTAG AF0 with internal pull-up out of reset until firmware reconfigures it.",
}


def audit_pin_electricals(
    ioc2_path: str | Path,
    kicad_netlist_or_sch: str | Path | None = None,
    mcu_ref: str | None = None,
) -> dict[str, Any]:
    """Audit electrical IO structures, tolerance, Fm+/analog flags, and reset/strap caveats (.ioc2 or .ioc)."""
    if is_ioc1_file(ioc2_path):
        pinout = extract_ioc1_pinout_state(parse_ioc1(ioc2_path))
    else:
        doc = parse_ioc2(ioc2_path)
        pinout = extract_pinout_state(doc)
    db: McuPinoutDB = load_pinout_db(ioc2_path)

    # Optional KiCad net context by pin position
    kicad_by_pos: dict[str, dict[str, Any]] = {}
    if kicad_netlist_or_sch:
        kd = extract_stm32_pins_from_netlist(
            kicad_netlist_or_sch,
            mcu_ref=mcu_ref,
            mcu_hint=db.meta.get("mcu"),
        )
        for p in kd["pins"]:
            kicad_by_pos[str(p["position"])] = p

    findings: list[dict[str, Any]] = []
    pin_table: list[dict[str, Any]] = []
    rmii_rx_pins: list[str] = []
    hse_in_used = False
    hse_out_sig: str | None = None

    for pname, entries in sorted(
        pinout["assigned_pins"].items(),
        key=lambda kv: int(kv[1][0]["position"]) if kv[1] and kv[1][0]["position"].isdigit() else 999,
    ):
        pad = db.resolve_pad(pname) or pname
        meta = db.die_pads.get(pad, {})
        io_struct = meta.get("io_structure") or {}
        io_type = io_struct.get("type", "")
        io_opts = list(io_struct.get("options") or [])
        io_label = io_type + ("_" + "".join(io_opts) if io_opts else "")
        positions = db.pad_to_positions.get(pad, [])
        pos = positions[0] if positions else (entries[0].get("position", "") if entries else "")
        short_pin = normalize_pin_short_name(pad)
        signals = [e["signal"] for e in entries]
        labels = entries[0].get("labels", []) if entries else []
        kinfo = kicad_by_pos.get(pos)
        net_name = kinfo["short_net"] if kinfo else (labels[0] if labels else "")

        pin_table.append(
            {
                "position": pos,
                "pin": short_pin,
                "die_pad": pad,
                "signals": signals,
                "net_or_label": net_name,
                "io_structure": io_label,
                "five_volt_tolerant": io_type == "FT",
                "fast_mode_plus": "f" in io_opts,
                "analog_capable": "a" in io_opts,
                "power_source": meta.get("power_source"),
            }
        )

        # 1. 3.3V-only (TT) pin check
        if io_type == "TT":
            findings.append(
                {
                    "severity": "warning",
                    "category": "not_5v_tolerant",
                    "pin": short_pin,
                    "position": pos,
                    "signals": signals,
                    "net": net_name,
                    "message": f"{short_pin} (pin {pos}, {net_name or signals}) is '{io_label}' (3.3 V only, NOT 5 V tolerant).",
                }
            )

        for sig in signals:
            su = sig.upper()
            # 2. I2C Fast-Mode Plus capability check
            if ("I2C" in su or "I3C" in su) and (su.endswith("_SCL") or su.endswith("_SDA")):
                if "f" not in io_opts:
                    findings.append(
                        {
                            "severity": "info",
                            "category": "i2c_no_fm_plus",
                            "pin": short_pin,
                            "position": pos,
                            "signal": sig,
                            "net": net_name,
                            "message": f"{short_pin} ({sig}) has IO structure '{io_label}' (no 'f' / Fast-Mode Plus 20 mA sink); fine for 100/400 kHz I2C, not 1 MHz Fm+.",
                        }
                    )

            # 3. Analog pin capability check
            if any(su.startswith(p) for p in ("ADC", "DAC", "COMP")) and not su.endswith("_OUT"):
                if "a" not in io_opts and io_type == "FT":
                    findings.append(
                        {
                            "severity": "warning",
                            "category": "missing_analog_option",
                            "pin": short_pin,
                            "position": pos,
                            "signal": sig,
                            "message": f"{short_pin} ({sig}) does not advertise analog option 'a' in '{io_label}'.",
                        }
                    )

            # 4. Reset-state debug/JTAG pin check when repurposed for non-DEBUG function
            if not su.startswith(("DEBUG_", "SYS_J", "SYS_SW")):
                for dbg_tok, desc in DEBUG_RESET_PADS.items():
                    if dbg_tok in pad.upper():
                        findings.append(
                            {
                                "severity": "warning",
                                "category": "reset_debug_pin_repurposed",
                                "pin": short_pin,
                                "position": pos,
                                "signal": sig,
                                "net": net_name,
                                "message": f"{short_pin} ({net_name or sig}) shares reset JTAG/SWD pad '{pad}': {desc}",
                            }
                        )
                        break

            # 5. Track ETH RMII RX pins (commonly strapped by external PHY like LAN8742A)
            if su in ("ETH1_RMII_CRS_DV", "ETH1_RMII_RXD0", "ETH1_RMII_RXD1", "ETH_RMII_CRS_DV", "ETH_RMII_RXD0", "ETH_RMII_RXD1"):
                rmii_rx_pins.append(f"{short_pin}({sig})")

            # 6. Track HSE pins
            if su == "RCC_OSC_IN":
                hse_in_used = True
            if short_pin.upper() == "PH1":
                hse_out_sig = sig

    # Check BOOT0 pin if connected in KiCad or assigned
    boot_pad = next((p for p in db.die_pads if "BOOT" in p.upper()), None)
    if boot_pad:
        bpos = db.pad_to_positions.get(boot_pad, [""])[0]
        if boot_pad in pinout["assigned_pins"]:
            findings.append(
                {
                    "severity": "warning",
                    "category": "boot0_pin_assigned",
                    "pin": normalize_pin_short_name(boot_pad),
                    "position": bpos,
                    "message": f"BOOT0 pin {boot_pad} (pin {bpos}) is assigned as a runtime signal; ensure external circuit cannot pull it HIGH during reset.",
                }
            )

    if rmii_rx_pins:
        findings.append(
            {
                "severity": "info",
                "category": "eth_phy_strap_reminder",
                "pins": rmii_rx_pins,
                "message": f"ETH RMII RX pins ({', '.join(rmii_rx_pins)}) are often sampled as PHY bootstrap straps during PHY reset; keep them High-Z/input until PHY nRST is released.",
            }
        )

    if hse_in_used and hse_out_sig and hse_out_sig != "RCC_OSC_OUT":
        findings.append(
            {
                "severity": "info",
                "category": "hse_bypass_ph1_shared",
                "pin": "PH1",
                "signal": hse_out_sig,
                "message": f"PH0 uses RCC_OSC_IN while PH1 is assigned to {hse_out_sig}; only valid in HSE Bypass mode (not crystal resonator mode).",
            }
        )

    counts = {
        "error": sum(1 for f in findings if f["severity"] == "error"),
        "warning": sum(1 for f in findings if f["severity"] == "warning"),
        "info": sum(1 for f in findings if f["severity"] == "info"),
    }
    return {
        "mcu": db.meta.get("mcu"),
        "package": db.package_name,
        "audited_pin_count": len(pin_table),
        "severity_counts": counts,
        "findings": findings,
        "pins": pin_table,
    }

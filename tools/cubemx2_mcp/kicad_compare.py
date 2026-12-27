"""Cross-check a KiCad netlist or schematic against an STM32CubeMX2 .ioc2 project and ST DFP database.

Strictly READ-ONLY on KiCad inputs: when given a `.kicad_sch`, exports a netlist
into a temporary directory via `kicad-cli` and removes the temporary file afterwards.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tools.kicad_common.kicad_env import (
    find_kicad_cli,
    run_kicad_cli,
    stage_kicad_project,
)
from tools.kicad_common.sexp import (
    find_children as _find_children,
    get_val as _get_val,
    parse_unquoted as _parse_sexpr,
)

from .dfp_db import McuPinoutDB, load_pinout_db
from .ioc1_parser import extract_ioc1_pinout_state, is_ioc1_file, parse_ioc1
from .ioc2_parser import extract_pinout_state, normalize_pin_short_name, parse_ioc2

POWER_AND_DEDICATED_PADS = {
    "VDD",
    "VSS",
    "VDDA",
    "VSSA",
    "VDDIO",
    "VDDIO2",
    "VDDUSB",
    "VDD33USB",
    "VDD50USB",
    "VDDLDO",
    "VDDSMPS",
    "VSSSMPS",
    "VFBSMPS",
    "VLXSMPS",
    "VDDCORE",
    "VDDMMC",
    "VDDDSI",
    "VSSDSI",
    "VBAT",
    "VREF+",
    "VREF-",
    "VCAP",
    "NRST",
    "PDR_ON",
}

_POWER_RAIL_NAMES = {
    "GND",
    "DGND",
    "AGND",
    "PGND",
    "GNDA",
    "GNDD",
    "VSS",
    "VSSA",
    "VCC",
    "VDD",
    "VDDA",
    "VBUS",
    "VBAT",
    "VCAP",
}
_POWER_RAIL_RE = re.compile(r"^[+-]\d+(?:[._V]\d*)?V?\d*(?:_[A-Z0-9]+)?$", re.IGNORECASE)


def normalize_kicad_pin_name(pinfunction: str, position: str | None = None) -> str:
    """Normalize KiCad/SamacSys pinfunction names to match ST DFP/CubeMX1 die pad names.

    Handles trailing KiCad pin-position suffixes (`PE2_1`, `PDR_ON_142`, `VSS_1_A1`),
    SamacSys/vendor numbered power/dedicated suffixes (`VSS_1_6` -> `VSS`,
    `VDD_13_144` -> `VDD`, `VCAP_1_68` -> `VCAP`, `VDDLDO_1_70` -> `VDDLDO`,
    `VDD_1` -> `VDD`), and slash/hyphen alternate annotations (`PC14-OSC32_IN_10` -> `PC14`).
    Preserves real non-numeric suffixes such as `PDR_ON` and `PA0_C`.
    """
    name = pinfunction.strip()
    if position:
        pos_suffix = f"_{position.strip()}"
        if name.upper().endswith(pos_suffix.upper()) and len(name) > len(pos_suffix):
            name = name[: -len(pos_suffix)]
    name = re.sub(r"(?:_\d+)+$", "", name)
    name = name.split("/", 1)[0]
    return normalize_pin_short_name(name)


def _is_power_rail_net(net_name: str) -> bool:
    short = net_name.rsplit("/", 1)[-1].strip()
    if not short:
        return False
    su = short.upper()
    if su in _POWER_RAIL_NAMES:
        return True
    if _POWER_RAIL_RE.match(short):
        return True
    return False


def extract_stm32_pins_from_netlist(
    netlist_or_sch: str | Path,
    mcu_ref: str | None = None,
    mcu_hint: str | None = None,
) -> dict[str, Any]:
    """Extract STM32 pin-to-net mapping from a KiCad `.net` or `.kicad_sch` file (read-only)."""
    src = Path(netlist_or_sch).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"KiCad file not found: {src}")

    if src.suffix.lower() == ".kicad_sch":
        kicad_cli = find_kicad_cli()
        if not kicad_cli:
            raise FileNotFoundError(
                "kicad-cli not found; pass a pre-exported .net netlist or set KICAD_CLI_PATH."
            )
        with stage_kicad_project(src, prefix="cubemx2_mcp_net_") as (staged_sch, stage_dir):
            net_path = stage_dir / f"{src.stem}.net"
            proc = run_kicad_cli(
                [
                    "sch",
                    "export",
                    "netlist",
                    "--format",
                    "kicadsexpr",
                    "--output",
                    str(net_path),
                    str(staged_sch),
                ],
                kicad_cli=kicad_cli,
                timeout=90,
                cwd=stage_dir,
            )
            if proc.returncode != 0 or not net_path.is_file():
                raise RuntimeError(f"kicad-cli netlist export failed: {proc.stderr or proc.stdout}")
            net_text = net_path.read_text(encoding="utf-8", errors="replace")
    else:
        net_text = src.read_text(encoding="utf-8", errors="replace")

    tree = _parse_sexpr(net_text)

    comps_nodes = _find_children(tree, "components")
    nets_nodes = _find_children(tree, "nets")
    if not comps_nodes or not nets_nodes:
        raise ValueError(f"Invalid KiCad netlist structure in {src}")

    comps: dict[str, dict[str, str]] = {}
    mcu_candidates: list[dict[str, str]] = []
    for comp in _find_children(comps_nodes[0], "comp"):
        ref = _get_val(comp, "ref") or ""
        val = _get_val(comp, "value") or ""
        fp = _get_val(comp, "footprint") or ""
        comps[ref] = {"ref": ref, "value": val, "footprint": fp}
        if mcu_ref and ref.upper() == mcu_ref.upper():
            mcu_candidates.append(comps[ref])
        elif not mcu_ref:
            if mcu_hint and mcu_hint.upper() in val.upper():
                mcu_candidates.insert(0, comps[ref])
            elif "STM32" in val.upper():
                mcu_candidates.append(comps[ref])

    if not mcu_candidates:
        raise ValueError(f"No STM32 component found in {src} (mcu_ref={mcu_ref}, mcu_hint={mcu_hint})")
    mcu = mcu_candidates[0]
    ref_target = mcu["ref"]

    net_nodes: dict[str, list[tuple[str, str, str, str]]] = {}
    comp_pin_net: dict[tuple[str, str], str] = {}
    for net in _find_children(nets_nodes[0], "net"):
        nname = _get_val(net, "name") or ""
        nds: list[tuple[str, str, str, str]] = []
        for nd in _find_children(net, "node"):
            r = _get_val(nd, "ref") or ""
            p = _get_val(nd, "pin") or ""
            pf = _get_val(nd, "pinfunction") or ""
            pt = _get_val(nd, "pintype") or ""
            nds.append((r, p, pf, pt))
            comp_pin_net[(r, p)] = nname
        net_nodes[nname] = nds

    pins: list[dict[str, Any]] = []
    for nname, nds in net_nodes.items():
        for r, p, pf, pt in nds:
            if r != ref_target:
                continue
            peers: list[str] = []
            series_hops: list[dict[str, str]] = []
            norm_pf = normalize_kicad_pin_name(pf, p).upper()
            is_pwr_pin_or_rail = (
                norm_pf in POWER_AND_DEDICATED_PADS
                or pt in ("power_in", "power_out")
                or _is_power_rail_net(nname)
            )
            for pr, pp, ppf, _ in nds:
                if pr == ref_target:
                    continue
                pval = comps.get(pr, {}).get("value", "")
                peers.append(f"{pr}.{pp}({pval})")
                # Trace through 2-pin series resistors on signal nets (never walk pull-downs across GND/power rails)
                if not is_pwr_pin_or_rail and pr.startswith("R") and pp in ("1", "2"):
                    other_p = "2" if pp == "1" else "1"
                    far_net = comp_pin_net.get((pr, other_p))
                    if far_net and not _is_power_rail_net(far_net):
                        series_hops.append(
                            {"resistor": pr, "value": pval, "far_net": far_net}
                        )

            effective_net = nname
            if nname.startswith("Net-(") and series_hops:
                effective_net = series_hops[0]["far_net"]
            # Strip KiCad hierarchical sheet prefix for readability (keep raw_net too)
            short_net = effective_net.rsplit("/", 1)[-1]
            pins.append(
                {
                    "position": p,
                    "kicad_pinfunction": pf,
                    "kicad_pintype": pt,
                    "raw_net": nname,
                    "effective_net": effective_net,
                    "short_net": short_net,
                    "unconnected": nname.startswith("unconnected-"),
                    "peers": peers[:6],
                    "series_hops": series_hops,
                }
            )

    pins.sort(key=lambda x: int(x["position"]) if x["position"].isdigit() else 9999)
    return {"mcu": mcu, "pins": pins}


def infer_expected_signals_from_net(short_net: str, available_signals: list[str]) -> list[str]:
    """Heuristically suggest matching ST signal names on a pin from a schematic net name."""
    u = short_net.upper()
    avail_upper = {s.upper(): s for s in available_signals}
    matches: list[str] = []

    def add_matching(pred) -> None:
        for su, orig in avail_upper.items():
            if pred(su) and orig not in matches:
                matches.append(orig)

    # Exact / high-specificity rules
    if "HSE" in u or "OSC_IN" in u:
        add_matching(lambda s: s == "RCC_OSC_IN")
    if "OSC_OUT" in u:
        add_matching(lambda s: s == "RCC_OSC_OUT")
    if "OSC32_IN" in u or "LSE_IN" in u:
        add_matching(lambda s: s == "RCC_OSC32_IN")
    if "OSC32_OUT" in u or "LSE_OUT" in u:
        add_matching(lambda s: s == "RCC_OSC32_OUT")
    if "SWDIO" in u:
        add_matching(lambda s: "SWDIO" in s)
    if "SWCLK" in u:
        add_matching(lambda s: "SWCLK" in s)
    if u == "SWO" or "TRACESWO" in u:
        add_matching(lambda s: "TRACESWO" in s or s.endswith("-SWO") or s.endswith("_SWO"))
    if "USB_DM" in u or "USB_D-" in u:
        add_matching(lambda s: s == "USB_DM" or s.endswith("_FS_DM"))
    if "USB_DP" in u or "USB_D+" in u:
        add_matching(lambda s: s == "USB_DP" or s.endswith("_FS_DP"))
    if "DAC" in u:
        add_matching(lambda s: s.startswith("DAC") and "OUT" in s)
    if "ETH" in u or "RMII" in u or "50M_MAC" in u:
        if "50M" in u or "REF_CLK" in u:
            add_matching(lambda s: "RMII_REF_CLK" in s)
        elif "CRS_DV" in u:
            add_matching(lambda s: "RMII_CRS_DV" in s)
        elif "TXEN" in u or "TX_EN" in u:
            add_matching(lambda s: "RMII_TX_EN" in s)
        elif "TXD0" in u:
            add_matching(lambda s: "RMII_TXD0" in s)
        elif "TXD1" in u:
            add_matching(lambda s: "RMII_TXD1" in s)
        elif "RXD0" in u:
            add_matching(lambda s: "RMII_RXD0" in s)
        elif "RXD1" in u:
            add_matching(lambda s: "RMII_RXD1" in s)
        elif "MDIO" in u:
            add_matching(lambda s: s.endswith("_MDIO"))
        elif "MDC" in u:
            add_matching(lambda s: s.endswith("_MDC"))
        elif "NRST" in u or "RST" in u or "RESET" in u:
            add_matching(lambda s: s == "GPIO")
    if "I2C" in u:
        if "SCL" in u:
            add_matching(lambda s: "I2C" in s and s.endswith("_SCL"))
        elif "SDA" in u:
            add_matching(lambda s: "I2C" in s and s.endswith("_SDA"))
    if "CAN" in u:
        if "RX" in u:
            add_matching(lambda s: "CAN" in s and s.endswith("_RX"))
        elif "TX" in u:
            add_matching(lambda s: "CAN" in s and s.endswith("_TX"))
        elif "STB" in u or "SHDN" in u or "EN" in u:
            add_matching(lambda s: s == "GPIO")
    # Explicit TIMx_ETR or TIMx_CHy in net name
    m_tim = re.search(r"(TIM\d+)_(ETR|CH\d+N?)", u)
    if m_tim:
        want = f"{m_tim.group(1)}_{m_tim.group(2)}"
        add_matching(lambda s: s == want)
    # GNSS UART convention: GNSS_RXD is receiver's RX pin -> MCU TX; GNSS_TXD is receiver's TX -> MCU RX
    if "GNSS_RXD" in u or "GPS_RXD" in u:
        add_matching(lambda s: ("USART" in s or "UART" in s) and s.endswith("_TX"))
    elif "GNSS_TXD" in u or "GPS_TXD" in u:
        add_matching(lambda s: ("USART" in s or "UART" in s) and s.endswith("_RX"))
    elif "1PPS" in u or "TRIG" in u or "SAMP_CLK" in u:
        add_matching(lambda s: s.startswith("TIM") and ("_CH" in s or "_ETR" in s))
    if any(k in u for k in ("LED", "RESET", "NRST", "EXTINT", "DBG_", "BOOT")):
        add_matching(lambda s: s == "GPIO")

    return matches


def compare_kicad_with_ioc2(
    kicad_netlist_or_sch: str | Path,
    ioc2_path: str | Path,
    mcu_ref: str | None = None,
) -> dict[str, Any]:
    """Compare all STM32 pins from KiCad against ST's pinout DB and a CubeMX2 `.ioc2` or CubeMX1 `.ioc` project."""
    if is_ioc1_file(ioc2_path):
        pinout_state = extract_ioc1_pinout_state(parse_ioc1(ioc2_path))
    else:
        doc = parse_ioc2(ioc2_path)
        pinout_state = extract_pinout_state(doc)
    db: McuPinoutDB = load_pinout_db(ioc2_path)
    mcu_variant = db.meta.get("mcu")

    kicad_data = extract_stm32_pins_from_netlist(
        kicad_netlist_or_sch,
        mcu_ref=mcu_ref,
        mcu_hint=mcu_variant,
    )

    # Index .ioc2 assignments by short pin name and die_pad
    ioc2_by_short: dict[str, list[dict[str, Any]]] = {}
    for pname, entries in pinout_state["assigned_pins"].items():
        ioc2_by_short.setdefault(normalize_pin_short_name(pname).upper(), []).extend(entries)
    ioc2_labels_by_short: dict[str, list[str]] = {}
    for pname, lbls in pinout_state["labels"].items():
        ioc2_labels_by_short.setdefault(normalize_pin_short_name(pname).upper(), []).extend(lbls)

    summary_counts = {
        "total_pins": 0,
        "power_or_dedicated": 0,
        "unconnected": 0,
        "matched": 0,
        "unconfigured_in_ioc2": 0,
        "mismatched_or_conflict": 0,
        "symbol_pin_mismatch": 0,
    }
    pin_reports: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    for kp in kicad_data["pins"]:
        summary_counts["total_pins"] += 1
        pos = kp["position"]
        st_pad = db.pos_to_pad.get(pos)
        st_short = normalize_pin_short_name(st_pad) if st_pad else None

        # Verify KiCad symbol pin function matches ST DFP die pad at that package pin number
        k_pf_short = normalize_kicad_pin_name(kp["kicad_pinfunction"], pos)
        pad_name_ok = bool(st_short and k_pf_short.upper() == st_short.upper())
        if not pad_name_ok:
            summary_counts["symbol_pin_mismatch"] += 1
            issues.append(
                {
                    "severity": "error",
                    "position": pos,
                    "type": "symbol_pin_mismatch",
                    "message": f"Pin {pos}: KiCad symbol has '{kp['kicad_pinfunction']}' but ST DFP has '{st_pad}'",
                }
            )

        if st_pad in POWER_AND_DEDICATED_PADS or (st_short and st_short.upper() in POWER_AND_DEDICATED_PADS):
            summary_counts["power_or_dedicated"] += 1
            continue

        if kp["unconnected"]:
            summary_counts["unconnected"] += 1
            # Flag if .ioc2 mistakenly assigned a signal to an unconnected schematic pin!
            if st_short and st_short.upper() in ioc2_by_short:
                assigned = [e["signal"] for e in ioc2_by_short[st_short.upper()]]
                summary_counts["mismatched_or_conflict"] += 1
                issues.append(
                    {
                        "severity": "warning",
                        "position": pos,
                        "pin": st_short,
                        "type": "ioc2_assigned_but_unconnected_in_kicad",
                        "message": f"Pin {pos} ({st_short}) is unconnected in KiCad but assigned {assigned} in .ioc2",
                    }
                )
            continue

        avail_sigs = [s["name"] for s in db.pad_signals.get(st_pad, [])] if st_pad else []
        suggested = infer_expected_signals_from_net(kp["short_net"], avail_sigs)
        ioc2_entries = ioc2_by_short.get(st_short.upper(), []) if st_short else []
        ioc2_signals = [e["signal"] for e in ioc2_entries]
        ioc2_labels = ioc2_labels_by_short.get(st_short.upper(), []) if st_short else []

        status = "ok"
        note = ""
        if st_pad and "BOOT0" in st_pad.upper():
            status = "boot_pin"
            note = "Dedicated BOOT0 pin (external pulldown/boot strap)"
            summary_counts["power_or_dedicated"] += 1
        elif not ioc2_signals:
            status = "unconfigured_in_ioc2"
            summary_counts["unconfigured_in_ioc2"] += 1
            note = (
                f"Active KiCad net '{kp['short_net']}' is not assigned in .ioc2"
                + (f"; candidate ST signals: {suggested}" if suggested else "")
            )
            issues.append(
                {
                    "severity": "warning",
                    "position": pos,
                    "pin": st_short,
                    "net": kp["short_net"],
                    "type": "unconfigured_in_ioc2",
                    "suggested_signals": suggested,
                    "message": note,
                }
            )
        else:
            # Check if every assigned signal is legal on this pad and compatible with heuristic
            illegal = [sig for sig in ioc2_signals if sig not in avail_sigs]
            if illegal:
                status = "illegal_af"
                summary_counts["mismatched_or_conflict"] += 1
                note = f"Assigned signal(s) {illegal} are NOT valid on {st_short}"
                issues.append(
                    {
                        "severity": "error",
                        "position": pos,
                        "pin": st_short,
                        "net": kp["short_net"],
                        "type": "illegal_af",
                        "message": note,
                    }
                )
            elif len(set(ioc2_signals)) > 1:
                status = "conflict"
                summary_counts["mismatched_or_conflict"] += 1
                note = f"Multiple conflicting signals on {st_short}: {ioc2_signals}"
                issues.append(
                    {
                        "severity": "error",
                        "position": pos,
                        "pin": st_short,
                        "net": kp["short_net"],
                        "type": "pin_conflict",
                        "message": note,
                    }
                )
            elif suggested and not any(sig in suggested for sig in ioc2_signals):
                status = "signal_mismatch"
                summary_counts["mismatched_or_conflict"] += 1
                note = f"Net '{kp['short_net']}' suggests {suggested}, but .ioc2 has {ioc2_signals}"
                issues.append(
                    {
                        "severity": "warning",
                        "position": pos,
                        "pin": st_short,
                        "net": kp["short_net"],
                        "type": "signal_mismatch",
                        "expected": suggested,
                        "actual": ioc2_signals,
                        "message": note,
                    }
                )
            else:
                status = "matched"
                summary_counts["matched"] += 1

        pin_reports.append(
            {
                "position": pos,
                "pin": st_short,
                "die_pad": st_pad,
                "net": kp["short_net"],
                "raw_net": kp["raw_net"],
                "series_hops": kp["series_hops"],
                "ioc2_signals": ioc2_signals,
                "ioc2_afs": [e.get("af") for e in ioc2_entries if e.get("af")],
                "ioc2_labels": ioc2_labels,
                "suggested_signals": suggested,
                "status": status,
                "note": note,
            }
        )

    return {
        "kicad_mcu": kicad_data["mcu"],
        "ioc2_mcu": mcu_variant,
        "package": db.package_name,
        "summary": summary_counts,
        "issues_count": len(issues),
        "issues": issues,
        "active_pins": pin_reports,
    }

"""Instant constraint-based STM32 pinout feasibility solver over ST DFP pinout databases.

Given an MCU (or `.ioc2`), a list of required peripheral signals/bundles, optional fixed pins,
optional excluded pins, optional package-side preferences (`Left`/`Bottom`/`Right`/`Top`),
and a required spare GPIO count, solves for a conflict-free pinout in <50 ms or reports
exact unsatisfiable conflicts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .dfp_db import McuPinoutDB, compute_package_side, load_pinout_db
from .ioc2_parser import normalize_pin_short_name

# Convenient shorthand expansions (each entry can be a single signal or list of CubeMX2/CubeMX1 aliases)
BUNDLE_EXPANSIONS: dict[str, list[list[str]]] = {
    "ETH1_RMII": [
        ["ETH1_RMII_REF_CLK", "ETH_RMII_REF_CLK"],
        ["ETH1_RMII_CRS_DV", "ETH_RMII_CRS_DV"],
        ["ETH1_RMII_RXD0", "ETH_RMII_RXD0"],
        ["ETH1_RMII_RXD1", "ETH_RMII_RXD1"],
        ["ETH1_RMII_TX_EN", "ETH_RMII_TX_EN"],
        ["ETH1_RMII_TXD0", "ETH_RMII_TXD0"],
        ["ETH1_RMII_TXD1", "ETH_RMII_TXD1"],
        ["ETH1_MDC", "ETH_MDC"],
        ["ETH1_MDIO", "ETH_MDIO"],
    ],
    "ETH_RMII": [
        ["ETH_RMII_REF_CLK", "ETH1_RMII_REF_CLK"],
        ["ETH_RMII_CRS_DV", "ETH1_RMII_CRS_DV"],
        ["ETH_RMII_RXD0", "ETH1_RMII_RXD0"],
        ["ETH_RMII_RXD1", "ETH1_RMII_RXD1"],
        ["ETH_RMII_TX_EN", "ETH1_RMII_TX_EN"],
        ["ETH_RMII_TXD0", "ETH1_RMII_TXD0"],
        ["ETH_RMII_TXD1", "ETH1_RMII_TXD1"],
        ["ETH_MDC", "ETH1_MDC"],
        ["ETH_MDIO", "ETH1_MDIO"],
    ],
    "USB_FS": [["USB_DM", "USB_OTG_FS_DM"], ["USB_DP", "USB_OTG_FS_DP"]],
    "SWD": [
        ["DEBUG_SWDIO", "DEBUG_JTMS-SWDIO", "SYS_JTMS-SWDIO"],
        ["DEBUG_SWCLK", "DEBUG_JTCK-SWCLK", "SYS_JTCK-SWCLK"],
    ],
    "SWD_SWO": [
        ["DEBUG_SWDIO", "DEBUG_JTMS-SWDIO", "SYS_JTMS-SWDIO"],
        ["DEBUG_SWCLK", "DEBUG_JTCK-SWCLK", "SYS_JTCK-SWCLK"],
        ["DEBUG_TRACESWO", "DEBUG_JTDO-SWO", "SYS_JTDO-SWO"],
    ],
    "HSE_BYPASS": [["RCC_OSC_IN"]],
    "HSE_XTAL": [["RCC_OSC_IN"], ["RCC_OSC_OUT"]],
    "LSE_XTAL": [["RCC_OSC32_IN"], ["RCC_OSC32_OUT"]],
}


def _expand_signal_list(db: McuPinoutDB, raw_signals: list[str]) -> tuple[list[str], list[str]]:
    """Expand known peripheral shorthands (e.g. 'ETH_RMII', 'ETH1_RMII', 'I2C1', 'FDCAN1', 'USART3') into concrete ST signals."""
    all_sig_names = {s["name"].upper(): s["name"] for s in db.signals}
    expanded: list[str] = []
    unknown: list[str] = []

    def _add(sig: str) -> None:
        if sig not in expanded:
            expanded.append(sig)

    for item in raw_signals:
        u = item.strip().upper()
        if u in all_sig_names:
            _add(all_sig_names[u])
            continue
        if u in BUNDLE_EXPANSIONS:
            for alias_group in BUNDLE_EXPANSIONS[u]:
                matched = next((all_sig_names[a.upper()] for a in alias_group if a.upper() in all_sig_names), None)
                if matched:
                    _add(matched)
                else:
                    unknown.append(f"{item}->{alias_group[0]}")
            continue
        # Smart instance shorthands: I2Cn -> SCL+SDA, FDCANn -> RX+TX, USARTn/UARTn/LPUARTn -> TX+RX, SPIn -> SCK+MISO+MOSI
        auto_suffixes: list[str] | None = None
        if u.startswith("I2C") and "_" not in u:
            auto_suffixes = ["_SCL", "_SDA"]
        elif u.startswith("FDCAN") and "_" not in u:
            auto_suffixes = ["_RX", "_TX"]
        elif (u.startswith("USART") or u.startswith("UART") or u.startswith("LPUART")) and "_" not in u:
            auto_suffixes = ["_TX", "_RX"]
        elif u.startswith("SPI") and "_" not in u:
            auto_suffixes = ["_SCK", "_MISO", "_MOSI"]
        if auto_suffixes:
            ok_any = False
            for suf in auto_suffixes:
                cand = u + suf
                if cand in all_sig_names:
                    _add(all_sig_names[cand])
                    ok_any = True
                else:
                    unknown.append(f"{item}->{cand}")
            if ok_any:
                continue
        unknown.append(item)

    return expanded, unknown


def plan_pinout(
    mcu_or_ioc2: str | Path,
    required_signals: list[str],
    *,
    fixed_pins: dict[str, str] | None = None,
    excluded_pins: list[str] | None = None,
    prefer_sides: dict[str, str] | None = None,
    gpio_count: int = 0,
    max_backtracks: int = 50_000,
) -> dict[str, Any]:
    """Solve for a conflict-free pin assignment on an STM32 package using MRV backtracking.

    Args:
        mcu_or_ioc2: MCU part name (e.g. 'STM32C593RET6') or path to an `.ioc2` file.
        required_signals: List of ST signal names (e.g. `['TIM2_ETR', 'TIM2_CH1']`) or
                          shorthand bundles (`'ETH1_RMII'`, `'USB_FS'`, `'SWD_SWO'`, `'HSE_BYPASS'`,
                          `'I2C1'`, `'FDCAN1'`, `'USART3'`, `'SPI1'`).
        fixed_pins: Optional mapping of either `{pin: signal}` or `{signal: pin}` to lock specific pins.
        excluded_pins: Optional list of pin names or numbers to keep off-limits (e.g. `['PH2', 'PA10']`).
        prefer_sides: Optional `{signal_or_instance_prefix: 'Left'|'Bottom'|'Right'|'Top'}` to bias QFP edge placement.
        gpio_count: Minimum number of free GPIO-capable pins required after peripheral placement.
    """
    db: McuPinoutDB = load_pinout_db(mcu_or_ioc2)
    signals, unknown_signals = _expand_signal_list(db, required_signals)

    if unknown_signals:
        return {
            "feasible": False,
            "mcu": db.meta.get("mcu"),
            "package": db.package_name,
            "reason": "unknown_or_unsupported_signals",
            "unsupported_signals": unknown_signals,
            "message": f"Signal(s) not supported on {db.meta.get('mcu', db.package_name)}: {unknown_signals}",
        }

    # Build excluded die_pad set
    excluded_pads: set[str] = set()
    for ep in excluded_pins or []:
        pad = db.resolve_pad(ep)
        if pad:
            excluded_pads.add(pad)

    # Parse fixed_pins (accept both {pin: signal} and {signal: pin})
    sig_to_fixed_pad: dict[str, str] = {}
    pad_to_fixed_sig: dict[str, str] = {}
    fixed_errors: list[str] = []
    all_sig_upper = {s["name"].upper(): s["name"] for s in db.signals}

    for k, v in (fixed_pins or {}).items():
        pad_k = db.resolve_pad(k)
        pad_v = db.resolve_pad(v)
        if pad_k and v.strip().upper() in all_sig_upper:
            pad, sig = pad_k, all_sig_upper[v.strip().upper()]
        elif pad_v and k.strip().upper() in all_sig_upper:
            pad, sig = pad_v, all_sig_upper[k.strip().upper()]
        else:
            fixed_errors.append(f"Could not resolve fixed pair '{k}': '{v}'")
            continue

        if sig != "GPIO":
            chk = db.check_signal_legality(pad, sig)
            if not chk["valid"]:
                fixed_errors.append(chk.get("reason", f"Illegal fixed pin {k}={v}"))
                continue
            if sig not in signals:
                signals.append(sig)
            sig_to_fixed_pad[sig] = pad
        if pad in pad_to_fixed_sig and pad_to_fixed_sig[pad] != sig:
            fixed_errors.append(f"Pin {normalize_pin_short_name(pad)} fixed to multiple signals: {pad_to_fixed_sig[pad]} and {sig}")
            continue
        pad_to_fixed_sig[pad] = sig
        if sig == "GPIO":
            excluded_pads.add(pad)

    if fixed_errors:
        return {
            "feasible": False,
            "mcu": db.meta.get("mcu"),
            "package": db.package_name,
            "reason": "invalid_fixed_pins",
            "errors": fixed_errors,
        }

    # Build candidate pad domains per signal
    pref_norm = {k.strip().upper(): v.strip().capitalize() for k, v in (prefer_sides or {}).items()}

    def _pad_side(pad: str) -> str | None:
        positions = db.pad_to_positions.get(pad, [])
        return compute_package_side(db.package_name, db.package_type, positions[0]) if positions else None

    def _preferred_side_for_signal(sig: str) -> str | None:
        su = sig.upper()
        if su in pref_norm:
            return pref_norm[su]
        for k, side in pref_norm.items():
            if su.startswith(k):
                return side
        return None

    domains: dict[str, list[dict[str, Any]]] = {}
    empty_domain_sigs: list[str] = []
    for sig in signals:
        cands: list[dict[str, Any]] = []
        fixed_p = sig_to_fixed_pad.get(sig)
        for s in db.signals:
            if s["name"] != sig:
                continue
            pad = s["die_pad"]
            if fixed_p and pad != fixed_p:
                continue
            if not fixed_p and pad in excluded_pads:
                continue
            if not fixed_p and pad in pad_to_fixed_sig and pad_to_fixed_sig[pad] != sig:
                continue
            positions = db.pad_to_positions.get(pad, [])
            side = _pad_side(pad)
            pref = _preferred_side_for_signal(sig)
            # Prefer matching side, then avoid debug/boot pins unless needed, then ascending pin number
            is_boot_or_dbg = any(t in pad.upper() for t in ("BOOT", "SWDIO", "SWCLK", "JTMS", "JTCK", "JTDI", "JTDO", "NJTRST"))
            score = (
                0 if (pref and side == pref) else (1 if pref else 0),
                1 if (is_boot_or_dbg and not sig.startswith("DEBUG_")) else 0,
                int(positions[0]) if positions and positions[0].isdigit() else 999,
            )
            cands.append(
                {
                    "pad": pad,
                    "short_pin": normalize_pin_short_name(pad),
                    "positions": positions,
                    "side": side,
                    "af": s.get("function", {}).get("id"),
                    "type": s.get("function", {}).get("type"),
                    "instance": s.get("instance"),
                    "score": score,
                }
            )
        cands.sort(key=lambda c: c["score"])
        if not cands:
            empty_domain_sigs.append(sig)
        domains[sig] = cands

    if empty_domain_sigs:
        return {
            "feasible": False,
            "mcu": db.meta.get("mcu"),
            "package": db.package_name,
            "reason": "no_available_pins_for_signal",
            "signals_without_candidates": empty_domain_sigs,
        }

    # MRV Backtracking solver
    assignment: dict[str, dict[str, Any]] = {}
    used_pads: set[str] = set()
    backtracks = 0
    deepest_conflict: list[str] = []

    def backtrack() -> bool:
        nonlocal backtracks, deepest_conflict
        if len(assignment) == len(signals):
            return True
        if backtracks >= max_backtracks:
            return False

        # Pick unassigned signal with smallest remaining legal domain (MRV)
        best_sig = None
        best_cands: list[dict[str, Any]] | None = None
        for sig in signals:
            if sig in assignment:
                continue
            rem = [c for c in domains[sig] if c["pad"] not in used_pads]
            if best_cands is None or len(rem) < len(best_cands):
                best_sig = sig
                best_cands = rem
                if len(rem) == 0:
                    break

        assert best_sig is not None and best_cands is not None
        if not best_cands:
            # Record what occupied every candidate pad of best_sig for conflict diagnostics
            blockers = [
                f"{c['short_pin']}(taken by {next(s for s, a in assignment.items() if a['pad'] == c['pad'])})"
                for c in domains[best_sig]
                if c["pad"] in used_pads
            ]
            deepest_conflict = [f"{best_sig} blocked: {', '.join(blockers)}"]
            return False

        for cand in best_cands:
            assignment[best_sig] = cand
            used_pads.add(cand["pad"])
            if backtrack():
                return True
            del assignment[best_sig]
            used_pads.remove(cand["pad"])
            backtracks += 1
        return False

    solved = backtrack()
    if not solved:
        return {
            "feasible": False,
            "mcu": db.meta.get("mcu"),
            "package": db.package_name,
            "reason": "pin_conflict_unsatisfiable",
            "backtracks": backtracks,
            "conflict_hint": deepest_conflict,
            "tightest_signals": [
                {"signal": s, "candidate_pins": [c["short_pin"] for c in domains[s]]}
                for s in sorted(signals, key=lambda x: len(domains[x]))[:8]
            ],
        }

    # Calculate remaining spare GPIO pads
    all_gpio_pads = [
        pad
        for pad, meta in db.die_pads.items()
        if meta.get("type") == "gpio" and "BOOT" not in pad.upper()
    ]
    spare_gpio_pads = [
        {
            "pin": normalize_pin_short_name(pad),
            "positions": db.pad_to_positions.get(pad, []),
            "side": _pad_side(pad),
        }
        for pad in all_gpio_pads
        if pad not in used_pads and pad not in excluded_pads
    ]
    spare_gpio_pads.sort(key=lambda x: int(x["positions"][0]) if x["positions"] and x["positions"][0].isdigit() else 999)

    enough_gpios = len(spare_gpio_pads) >= gpio_count

    solution_rows = []
    side_counts: dict[str, int] = {}
    for sig, cand in assignment.items():
        if cand["side"]:
            side_counts[cand["side"]] = side_counts.get(cand["side"], 0) + 1
        solution_rows.append(
            {
                "position": cand["positions"][0] if cand["positions"] else "",
                "side": cand["side"],
                "pin": cand["short_pin"],
                "signal": sig,
                "instance": cand["instance"],
                "af": cand["af"],
                "type": cand["type"],
                "fixed": sig in sig_to_fixed_pad,
            }
        )
    solution_rows.sort(key=lambda r: int(r["position"]) if r["position"].isdigit() else 999)

    return {
        "feasible": enough_gpios,
        "mcu": db.meta.get("mcu"),
        "package": db.package_name,
        "assigned_signal_count": len(solution_rows),
        "spare_gpio_count": len(spare_gpio_pads),
        "requested_gpio_count": gpio_count,
        "enough_gpios": enough_gpios,
        "side_distribution": side_counts,
        "assignments": solution_rows,
        "spare_gpios": spare_gpio_pads,
    }

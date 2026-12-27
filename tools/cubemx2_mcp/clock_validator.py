"""ST DFP Clock-Tree Rule Validator.

Evaluates official ST CMSIS DFP `Descriptors/clock/*_clock.json` node bounds
(`min`, `max`, `oneOf`) and conditional `actions` (such as STM32C593's rule
restricting HSE to {8,16,24,32,48} MHz when PSI = 144/160 MHz vs allowing 25/50 MHz
at PSI = 100 MHz) directly in Python (~20 ms, zero CubeMX2 CLI overhead).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .dfp_db import find_mcu_descriptors
from .ioc2_parser import extract_mcu_identity, extract_peripherals, extract_pinout_state, parse_ioc2


def _collect_clock_nodes(clock_json: dict[str, Any]) -> dict[str, dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = {}

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if "id" in obj and "type" in obj:
                nodes[str(obj["id"])] = obj
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for it in obj:
                walk(it)

    walk(clock_json)
    return nodes


def _to_number(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val.strip())
        except ValueError:
            return None
    return None


def _eval_clock_condition(
    expr: str,
    clock_values: dict[str, Any],
    allocated_signals: set[str],
    bound_peripherals: set[str],
) -> bool:
    """Safely evaluate ST DFP clock condition expressions without Python eval().

    Supports:
    - `$clock.<ID>.value == <num|'str'>` and `!=`, `>`, `>=`, `<`, `<=`
    - `$get('pinout.isSignalAllocated','<SIG>')`
    - `$get('peripheral.isBound','<PERIPH>')`
    - Boolean operators `&&`, `||`, `!`, and parentheses `(...)`.
    """

    def _resolve_atom(atom: str) -> bool:
        s = atom.strip()
        if s.startswith("!"):
            return not _resolve_atom(s[1:])
        m_pin = re.match(r"^\$get\(\s*'pinout\.isSignalAllocated'\s*,\s*'([^']+)'\s*\)$", s)
        if m_pin:
            return m_pin.group(1) in allocated_signals
        m_per = re.match(r"^\$get\(\s*'peripheral\.isBound'\s*,\s*'([^']+)'\s*\)$", s)
        if m_per:
            return m_per.group(1) in bound_peripherals

        m_cmp = re.match(
            r"^\$clock\.([A-Za-z0-9_]+)\.(value|outFrequency)\s*(==|!=|>=|<=|>|<)\s*(.+)$",
            s,
        )
        if m_cmp:
            cid, field, op, rhs_raw = m_cmp.groups()
            entry = clock_values.get(cid)
            lhs = entry.get(field) if isinstance(entry, dict) else entry
            rhs_raw = rhs_raw.strip()
            if (rhs_raw.startswith("'") and rhs_raw.endswith("'")) or (
                rhs_raw.startswith('"') and rhs_raw.endswith('"')
            ):
                rhs: Any = rhs_raw[1:-1]
                lhs_s = str(lhs) if lhs is not None else ""
                if op == "==":
                    return lhs_s == rhs
                if op == "!=":
                    return lhs_s != rhs
                return False
            rhs_num = _to_number(rhs_raw)
            lhs_num = _to_number(lhs)
            if rhs_num is None or lhs_num is None:
                if op == "==":
                    return str(lhs) == rhs_raw
                if op == "!=":
                    return str(lhs) != rhs_raw
                return False
            if op == "==":
                return abs(lhs_num - rhs_num) < 1e-6
            if op == "!=":
                return abs(lhs_num - rhs_num) >= 1e-6
            if op == ">":
                return lhs_num > rhs_num
            if op == ">=":
                return lhs_num >= rhs_num
            if op == "<":
                return lhs_num < rhs_num
            if op == "<=":
                return lhs_num <= rhs_num
        return False

    # Recursive descent over ||, &&, and (...)
    s = expr.strip()

    def _split_top_level(text: str, sep: str) -> list[str]:
        parts: list[str] = []
        depth = 0
        in_sq = False
        in_dq = False
        start = 0
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq and not in_dq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif depth == 0 and text[i : i + len(sep)] == sep:
                    parts.append(text[start:i])
                    i += len(sep)
                    start = i
                    continue
            i += 1
        parts.append(text[start:])
        return parts

    def _eval(text: str) -> bool:
        t = text.strip()
        if not t:
            return False
        # Strip outer matching parentheses
        while t.startswith("(") and t.endswith(")"):
            depth = 0
            wraps = True
            for idx, ch in enumerate(t):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                if depth == 0 and idx < len(t) - 1:
                    wraps = False
                    break
            if wraps:
                t = t[1:-1].strip()
            else:
                break
        or_parts = _split_top_level(t, "||")
        if len(or_parts) > 1:
            return any(_eval(p) for p in or_parts)
        and_parts = _split_top_level(t, "&&")
        if len(and_parts) > 1:
            return all(_eval(p) for p in and_parts)
        return _resolve_atom(t)

    return _eval(s)


def validate_clock_constraints(
    ioc2_path: str | Path,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate an `.ioc2` project's clock settings against ST's official DFP `*_clock.json` rules.

    Args:
        ioc2_path: Path to the `.ioc2` file.
        overrides: Optional dict of `{clock_id: value}` overrides for instant what-if checks
                   (e.g. `{"HSE": 25000000, "PSI": 144000000, "PSI_Clock_Mux": "HSE_inputid"}`).
    """
    doc = parse_ioc2(ioc2_path)
    ident = extract_mcu_identity(doc)
    if not ident.variant:
        raise ValueError(f"Could not determine MCU variant from {ioc2_path}")

    desc = find_mcu_descriptors(
        ident.variant,
        pack_vendor=ident.pack_vendor,
        pack_name=ident.pack_name,
        pack_version=ident.pack_version,
    )
    clock_desc_path = desc["descriptors"].get("clock")
    if not clock_desc_path or not Path(clock_desc_path).is_file():
        return {
            "valid": True,
            "mcu": ident.variant,
            "warning": f"No DFP clock descriptor found for {ident.variant}; skipped DFP clock-rule validation.",
            "errors": [],
            "warnings": [],
        }

    clock_desc = json.loads(Path(clock_desc_path).read_text(encoding="utf-8"))
    nodes = _collect_clock_nodes(clock_desc)

    clk_store = doc.get_json(".settings/clock.store.json") or {}
    clock_values: dict[str, dict[str, Any]] = {}
    for item in clk_store.get("userSettings", []):
        if isinstance(item, dict) and item.get("id"):
            clock_values[str(item["id"])] = {
                "value": item.get("value"),
                "outFrequency": item.get("outFrequency"),
                "isLocked": item.get("isLocked"),
            }

    # Apply optional what-if overrides (normalize mux labels like 'HSE' -> 'HSE_inputid' if matching node possible_Input)
    applied_overrides: dict[str, Any] = {}
    for cid, raw_val in (overrides or {}).items():
        val = raw_val
        node = nodes.get(cid)
        if node and isinstance(raw_val, str) and "possible_Input" in node:
            for pi in node["possible_Input"]:
                if raw_val == pi.get("label") or raw_val == pi.get("from"):
                    val = pi.get("input_Id", raw_val)
                    break
        cur = clock_values.setdefault(cid, {"value": val, "outFrequency": _to_number(val), "isLocked": False})
        cur["value"] = val
        if _to_number(val) is not None:
            cur["outFrequency"] = _to_number(val)
        applied_overrides[cid] = val

    pinout = extract_pinout_state(doc)
    allocated_signals: set[str] = set()
    for entries in pinout["assigned_pins"].values():
        for e in entries:
            if e.get("signal"):
                allocated_signals.add(str(e["signal"]))

    periphs = extract_peripherals(doc)
    bound_peripherals = set(periphs.keys())
    # Map peripheral store names to clock descriptor conventions (e.g. USB_DRD_FS -> USB_DRD_FS.DEVICE)
    if "USB_DRD_FS" in bound_peripherals:
        bound_peripherals.add("USB_DRD_FS.DEVICE")

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    conditional_rules_triggered: list[dict[str, Any]] = []

    for cid, node in nodes.items():
        if cid not in clock_values:
            continue
        cur_val = clock_values[cid]["value"]
        cur_freq = _to_number(clock_values[cid].get("outFrequency"))
        cur_num = _to_number(cur_val)
        check_num = cur_num if cur_num is not None else cur_freq

        # Check whether this node is enabled by any `enable` action
        enable_actions = [a for a in node.get("actions", []) if a.get("type") == "enable" and a.get("condition")]
        node_enabled = True
        if enable_actions:
            node_enabled = all(
                _eval_clock_condition(a["condition"], clock_values, allocated_signals, bound_peripherals)
                for a in enable_actions
            )

        # 1. Evaluate conditional `set` actions (e.g., HSE restricted oneOf when PSI=144/160M vs 100M)
        for act in node.get("actions", []):
            if act.get("type") != "set" or not act.get("condition"):
                continue
            cond = act["condition"]
            if _eval_clock_condition(cond, clock_values, allocated_signals, bound_peripherals):
                rule_info: dict[str, Any] = {"clock_id": cid, "condition": cond}
                if "oneOf" in act:
                    allowed = [x.get("const") for x in act["oneOf"] if "const" in x]
                    allowed_nums = [_to_number(x) for x in allowed]
                    rule_info["allowed_values"] = allowed
                    rule_info["current_value"] = cur_num if cur_num is not None else cur_val
                    ok = any(
                        (a is not None and check_num is not None and abs(a - check_num) < 1e-6)
                        or str(raw) == str(cur_val)
                        for raw, a in zip(allowed, allowed_nums)
                    )
                    rule_info["satisfied"] = ok
                    conditional_rules_triggered.append(rule_info)
                    if not ok:
                        # Also list any alternative sibling `set` conditions on the same node where current value IS legal
                        alternatives = []
                        for other in node.get("actions", []):
                            if other is act or other.get("type") != "set" or "oneOf" not in other:
                                continue
                            o_allowed = [_to_number(x.get("const")) for x in other["oneOf"]]
                            if any(a is not None and check_num is not None and abs(a - check_num) < 1e-6 for a in o_allowed):
                                alternatives.append(other.get("condition"))
                        errors.append(
                            {
                                "category": "dfp_clock_conditional_rule",
                                "clock_id": cid,
                                "current_value": cur_num if cur_num is not None else cur_val,
                                "allowed_values": allowed,
                                "condition": cond,
                                "alternative_valid_conditions": alternatives,
                                "message": (
                                    f"Clock '{cid}' = {cur_val} violates ST DFP conditional rule "
                                    f"({cond}): allowed values are {allowed}."
                                    + (
                                        f" Value {cur_val} is valid under: {alternatives}"
                                        if alternatives
                                        else ""
                                    )
                                ),
                            }
                        )

        # Skip min/max checks on disabled/unused clock branches (e.g., LSE when not allocated, USB when disabled)
        if not node_enabled:
            continue

        # 2. Check node-level min / max bounds
        if check_num is not None:
            min_v = _to_number(node.get("min"))
            max_v = _to_number(node.get("max"))
            if min_v is not None and check_num < min_v - 1e-6:
                errors.append(
                    {
                        "category": "dfp_clock_min",
                        "clock_id": cid,
                        "current_value": check_num,
                        "min": min_v,
                        "message": f"Clock '{cid}' = {check_num:g} Hz is below minimum {min_v:g} Hz.",
                    }
                )
            if max_v is not None and check_num > max_v + 1e-6:
                errors.append(
                    {
                        "category": "dfp_clock_max",
                        "clock_id": cid,
                        "current_value": check_num,
                        "max": max_v,
                        "message": f"Clock '{cid}' = {check_num:g} Hz exceeds maximum {max_v:g} Hz.",
                    }
                )

        # 3. Check static `oneOf` on distinct oscillators/dividers (like PSI)
        if "oneOf" in node and node.get("type") in ("distinctFrequencieOscillator", "divider"):
            allowed = [x.get("const") for x in node["oneOf"] if not x.get("isRemoved")]
            allowed_nums = [_to_number(x) for x in allowed]
            if check_num is not None and allowed_nums:
                if not any(a is not None and abs(a - check_num) < 1e-6 for a in allowed_nums):
                    errors.append(
                        {
                            "category": "dfp_clock_oneof",
                            "clock_id": cid,
                            "current_value": check_num,
                            "allowed_values": allowed,
                            "message": f"Clock '{cid}' = {check_num:g} is not in allowed set {allowed}.",
                        }
                    )

    # 4. Special sanity check: if USB is enabled and USB_RNG_Clock_Source uses PSI_DIV_3 while PSI != 144 MHz
    usb_src = clock_values.get("USB_RNG_Clock_Source", {}).get("value")
    psi_val = _to_number(clock_values.get("PSI", {}).get("value"))
    if ("USB_DRD_FS" in bound_peripherals or "USB_DM" in allocated_signals) and usb_src == "PSI_DIV_3_inputid":
        if psi_val is not None and abs(psi_val / 3.0 - 48_000_000) > 1000:
            errors.append(
                {
                    "category": "usb_clock_mismatch",
                    "clock_id": "USBFS_Input_Clock",
                    "usb_source": usb_src,
                    "computed_freq": psi_val / 3.0,
                    "required_freq": 48_000_000,
                    "message": (
                        f"USBFS clock sourced from PSI_DIV_3 gives {psi_val/3e6:.2f} MHz (PSI={psi_val/1e6:g} MHz), "
                        f"not 48 MHz. Use HSI_DIV_3 (48 MHz) or set PSI = 144 MHz."
                    ),
                }
            )

    return {
        "valid": len(errors) == 0,
        "mcu": ident.variant,
        "clock_descriptor": clock_desc_path,
        "applied_overrides": applied_overrides,
        "conditional_rules_evaluated": conditional_rules_triggered,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }

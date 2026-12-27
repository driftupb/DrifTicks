"""STM32CubeMX2 MCP Server.

Exposes clean, compact, agent-friendly MCP tools combining:
1. Instant pure-Python `.ioc2` store inspection and ST CMSIS DFP JSON pinout DB queries
   (<50 ms, zero backend startup overhead).
2. Official `cube mx` CLI mutations, peripheral enabling, sw-config updates, and
   clock-tree validation (reusing a live MX backend when present).
3. Read-only KiCad netlist / schematic cross-checking against ST DFP + `.ioc2`.

Run over stdio:
    python -m tools.cubemx2_mcp.server
"""

from __future__ import annotations

import atexit
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .cli_bridge import CubeMX2CLI
from .clock_validator import validate_clock_constraints as _validate_clock_constraints
from .dfp_db import find_mcu_descriptors, load_pinout_db
from .electrical_audit import audit_pin_electricals as _audit_pin_electricals
from .ioc1_parser import (
    assign_pins_ioc1,
    create_ioc1_file,
    extract_ioc1_pinout_state,
    generate_code_ioc1,
    inspect_ioc1,
    is_ioc1_file,
    parse_ioc1,
)
from .ioc2_parser import (
    copy_ioc2_safely,
    extract_clock_summary,
    extract_mcu_identity,
    extract_peripherals,
    extract_pinout_state,
    normalize_pin_short_name,
    parse_ioc2,
)
from .kicad_compare import compare_kicad_with_ioc2
from .pinout_solver import plan_pinout as _plan_pinout
from .pinring_optimizer import optimize_pinout_crossings as _optimize_pinout_crossings
from .pinring_render import render_pinring_png as _render_pinring_png
from .product_finder import search_stm32_parts

mcp = FastMCP("stm32cubemx2")
_cli = CubeMX2CLI()


def _cleanup_on_exit() -> None:
    # Only shut down if the user explicitly opts in via env var so we don't kill a user's GUI MX2.
    import os

    if os.environ.get("CUBEMX2_MCP_AUTO_SHUTDOWN", "0") == "1" and _cli.available:
        try:
            _cli.shutdown_instances()
        except Exception:
            pass


atexit.register(_cleanup_on_exit)


@mcp.tool()
def inspect_ioc2(path: str) -> dict[str, Any]:
    """Summarize an STM32CubeMX2 `.ioc2` or STM32CubeMX 1 `.ioc` project compactly without dumping raw files.

    Returns MCU part, package, pack/DB info, clock summary, enabled peripherals, assigned pins,
    labels, and any detected pinout conflicts.
    """
    if is_ioc1_file(path):
        return inspect_ioc1(path)
    doc = parse_ioc2(path)
    ident = extract_mcu_identity(doc)
    pinout = extract_pinout_state(doc)
    periphs = extract_peripherals(doc)
    clocks = extract_clock_summary(doc)

    package_info: dict[str, Any] = {}
    try:
        if ident.variant:
            db = load_pinout_db(path)
            package_info = {
                "package_name": db.package_name,
                "package_type": db.package_type,
                "die_name": db.characteristics.get("die_name"),
                "num_ios": db.characteristics.get("NbIOs"),
                "pinout_descriptor": str(db.path),
            }
    except Exception as exc:
        package_info = {"error": str(exc)}

    compact_pins: list[dict[str, Any]] = []
    for pname, entries in sorted(
        pinout["assigned_pins"].items(),
        key=lambda kv: int(kv[1][0]["position"]) if kv[1] and kv[1][0]["position"].isdigit() else 999,
    ):
        for e in entries:
            compact_pins.append(
                {
                    "position": e["position"],
                    "pin": e["short_pin"],
                    "signal": e["signal"],
                    "af": e["af"],
                    "instance": e["instance"],
                    "pinned": e["pinned"],
                    "source": e["source"],
                    "labels": e["labels"],
                }
            )

    return {
        "file": str(doc.path),
        "mx2_version": doc.mx2_version,
        "format_version": doc.format_version,
        "working_area_id": doc.working_area_id,
        "mcu": {
            "variant": ident.variant,
            "pack_vendor": ident.pack_vendor,
            "pack_name": ident.pack_name,
            "pack_version": ident.pack_version,
            "board_type": ident.board_type,
        },
        "package": package_info,
        "embedded_files": sorted(doc.files.keys()),
        "enabled_peripherals": sorted(periphs.keys()),
        "clock_summary": clocks,
        "assigned_pin_count": len(compact_pins),
        "assigned_pins": compact_pins,
        "labels": pinout["labels"],
        "excluded_pins": pinout["excluded_pins"],
        "conflicts": pinout["conflicts"],
        "cli_available": _cli.available,
        "cli_path": _cli.cube_exe,
    }


@mcp.tool()
def list_available_af(
    mcu_or_ioc2: str,
    filter_signal: str | None = None,
    filter_peripheral: str | None = None,
    filter_pin: str | None = None,
    include_gpio: bool = False,
) -> dict[str, Any]:
    """Query valid alternate functions, analog, and additional signals from ST's official DFP pinout DB.

    Args:
        mcu_or_ioc2: Either an `.ioc2` file path or an MCU part name (e.g. 'STM32C593RET6').
        filter_signal: Optional substring filter on signal name (e.g. 'RMII', 'TIM2_ETR', 'I2C1_SCL').
        filter_peripheral: Optional substring filter on peripheral instance (e.g. 'ETH1', 'FDCAN1', 'TIM2').
        filter_pin: Optional pin name ('PA1', 'PB12', 'PH0') or package pin number ('15').
        include_gpio: Include generic 'GPIO' entries when True (default False).
    """
    db = load_pinout_db(mcu_or_ioc2)
    matches = db.query_signals(
        pin=filter_pin,
        peripheral=filter_peripheral,
        signal=filter_signal,
        include_gpio=include_gpio,
    )
    return {
        "mcu": db.meta.get("mcu"),
        "pack": f"{db.meta.get('pack_vendor')}.{db.meta.get('pack_name')}.{db.meta.get('pack_version')}",
        "package": db.package_name,
        "package_type": db.package_type,
        "match_count": len(matches),
        "signals": matches,
    }


@mcp.tool()
def get_pin_status(path: str, pins_or_nets: list[str] | None = None) -> dict[str, Any]:
    """Inspect current assignment, labels, possible signals, and conflicts for specific pins, labels, or signals.

    Supports both CubeMX2 `.ioc2` and CubeMX1 `.ioc` files.
    """
    if is_ioc1_file(path):
        parsed = parse_ioc1(path)
        pinout = extract_ioc1_pinout_state(parsed)
        file_str = str(parsed["path"])
    else:
        doc = parse_ioc2(path)
        pinout = extract_pinout_state(doc)
        file_str = str(doc.path)
    db = load_pinout_db(path)

    assigned_by_pad: dict[str, list[dict[str, Any]]] = {}
    for pname, entries in pinout["assigned_pins"].items():
        pad = db.resolve_pad(pname) or pname
        assigned_by_pad.setdefault(pad, []).extend(entries)

    labels_by_pad: dict[str, list[str]] = {}
    for pname, lbls in pinout["labels"].items():
        pad = db.resolve_pad(pname) or pname
        labels_by_pad.setdefault(pad, []).extend(lbls)

    target_pads: list[str] = []
    unresolved: list[str] = []

    if not pins_or_nets:
        target_pads = sorted(
            assigned_by_pad.keys(),
            key=lambda p: int(db.pad_to_positions.get(p, ["999"])[0])
            if db.pad_to_positions.get(p, ["999"])[0].isdigit()
            else 999,
        )
    else:
        for q in pins_or_nets:
            pad = db.resolve_pad(q)
            if pad:
                if pad not in target_pads:
                    target_pads.append(pad)
                continue
            # Match by label or assigned signal substring
            qu = q.strip().upper()
            found_any = False
            for p, lbls in labels_by_pad.items():
                if any(qu in l.upper() for l in lbls):
                    found_any = True
                    if p not in target_pads:
                        target_pads.append(p)
            for p, entries in assigned_by_pad.items():
                if any(qu in e["signal"].upper() or qu in e["instance"].upper() for e in entries):
                    found_any = True
                    if p not in target_pads:
                        target_pads.append(p)
            if not found_any:
                unresolved.append(q)

    items: list[dict[str, Any]] = []
    for pad in target_pads:
        info = db.get_pin_info(pad)
        cur = assigned_by_pad.get(pad, [])
        items.append(
            {
                "pin": info["short_name"],
                "die_pad": pad,
                "positions": info["positions"],
                "sides": info["sides"],
                "io_structure": info["io_structure"],
                "current_assignments": cur,
                "labels": labels_by_pad.get(pad, []),
                "possible_signals": [
                    f"{s['signal']}({s['af'] or s['type']})" for s in info["signals"]
                ],
                "has_conflict": len({(e["signal"], e["instance"]) for e in cur}) > 1,
            }
        )

    return {
        "file": file_str,
        "queried_count": len(items),
        "unresolved_queries": unresolved,
        "global_conflicts": pinout["conflicts"],
        "pins": items,
    }


@mcp.tool()
def assign_pins(
    path: str,
    assignments: list[dict[str, Any]],
    output_path: str,
    pin_signals: bool = True,
    save: bool = True,
) -> dict[str, Any]:
    """Safely apply pin -> signal/AF/label assignments to a target `.ioc2` or CubeMX1 `.ioc` copy.

    Never mutates `path` when `output_path` is different. Validates every `(pin, signal)` against
    ST's pinout database (DFP JSON for `.ioc2`, CubeMX1 XML for `.ioc`) first, writes atomically
    with `.bak` backup, and saves cleanly.
    """
    if is_ioc1_file(path) or is_ioc1_file(output_path):
        return assign_pins_ioc1(path, assignments, output_path, pin_signals=pin_signals)
    if not _cli.available:
        return {"ok": False, "error": "STM32CubeMX2 CLI (`cube`) is not installed or not found."}

    db = load_pinout_db(path)

    # Pre-validate all pin/signal pairs against ST DFP DB before touching any file
    precheck_errors: list[dict[str, Any]] = []
    normalized_ops: list[dict[str, Any]] = []
    for idx, item in enumerate(assignments):
        pin_q = str(item.get("pin", "")).strip()
        sig_q = item.get("signal")
        label_q = item.get("label")
        lock_pin = item.get("pinned", pin_signals)

        pad = db.resolve_pad(pin_q)
        if not pad:
            precheck_errors.append({"index": idx, "pin": pin_q, "error": f"Unknown pin '{pin_q}'"})
            continue
        short_pin = normalize_pin_short_name(pad)
        canonical_sig: str | None = None
        if sig_q:
            chk = db.check_signal_legality(pad, str(sig_q))
            if not chk["valid"]:
                precheck_errors.append({"index": idx, "pin": short_pin, "signal": sig_q, **chk})
                continue
            canonical_sig = chk["signal"]
        normalized_ops.append(
            {
                "pin": short_pin,
                "die_pad": pad,
                "signal": canonical_sig,
                "label": str(label_q).strip() if label_q else None,
                "pinned": bool(lock_pin),
            }
        )

    if precheck_errors:
        return {
            "ok": False,
            "stage": "dfp_precheck",
            "errors": precheck_errors,
            "message": "Aborted before modifying any file due to illegal pin/signal assignments.",
        }

    src = Path(path).resolve()
    dst = Path(output_path).resolve()
    copy_info = None
    if src != dst:
        copy_info = copy_ioc2_safely(src, dst, fresh_working_area_id=True, backup_if_exists=True)
    else:
        # Even in-place, create a .bak backup first
        copy_info = copy_ioc2_safely(src, dst, fresh_working_area_id=False, backup_if_exists=True)

    results: list[dict[str, Any]] = []
    cli_errors: list[dict[str, Any]] = []
    for op in normalized_ops:
        pin_name = op["pin"]
        op_res: dict[str, Any] = {"pin": pin_name, "signal": op["signal"], "label": op["label"]}
        if op["signal"]:
            r_assign = _cli.run_project_cmd(
                ["pinout", "assign-signal"],
                dst,
                ["--pin", pin_name, "--signal", op["signal"]],
            )
            op_res["assign_ok"] = r_assign["ok"]
            if not r_assign["ok"]:
                op_res["assign_error"] = r_assign.get("data") or r_assign.get("stderr") or r_assign.get("error")
                cli_errors.append(op_res)
            elif op["pinned"] and op["signal"] != "GPIO":
                r_pin = _cli.run_project_cmd(
                    ["pinout", "pin-signal"],
                    dst,
                    ["--pin", pin_name, "--signal", op["signal"]],
                )
                op_res["pin_lock_ok"] = r_pin["ok"]
        if op["label"]:
            r_lbl = _cli.run_project_cmd(
                ["pinout", "add-label"],
                dst,
                ["--pin", pin_name, "--label", op["label"]],
            )
            op_res["label_ok"] = r_lbl["ok"]
            if not r_lbl["ok"]:
                op_res["label_error"] = r_lbl.get("data") or r_lbl.get("stderr") or r_lbl.get("error")
                cli_errors.append(op_res)
        results.append(op_res)

    save_res = _cli.save_project(dst) if save else {"ok": True, "skipped": True}
    return {
        "ok": len(cli_errors) == 0 and bool(save_res.get("ok")),
        "output_path": str(dst),
        "copy_info": copy_info,
        "applied_count": len(results),
        "error_count": len(cli_errors),
        "errors": cli_errors,
        "saved": bool(save_res.get("ok")),
        "results": results,
    }


@mcp.tool()
def configure_project(
    path: str,
    output_path: str,
    enable_peripherals: list[dict[str, str]] | None = None,
    sw_config: list[dict[str, str]] | None = None,
    clock_settings: list[dict[str, str]] | None = None,
    pin_assignments: list[dict[str, Any]] | None = None,
    assign_pins_first: bool = True,
    save: bool = True,
) -> dict[str, Any]:
    """Configure pins, peripherals, sw-config parameters, and clock settings on an `.ioc2` copy.

    By default (`assign_pins_first=True`), board-specific pin assignments are applied and pinned
    BEFORE enabling peripherals so CubeMX2's auto-solver binds peripheral needs onto the exact
    board pins rather than default alternate pins.
    """
    if not _cli.available:
        return {"ok": False, "error": "STM32CubeMX2 CLI (`cube`) is not installed or not found."}

    src = Path(path).resolve()
    dst = Path(output_path).resolve()
    copy_info = copy_ioc2_safely(
        src,
        dst,
        fresh_working_area_id=(src != dst),
        backup_if_exists=True,
    )

    sw_proj = _cli.get_sw_project_name(dst)
    errors: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "output_path": str(dst),
        "sw_project": sw_proj,
        "copy_info": copy_info,
        "peripherals": [],
        "sw_config": [],
        "clocks": [],
        "pins": [],
    }

    def _apply_pins() -> None:
        if not pin_assignments:
            return
        db = load_pinout_db(dst)
        for op in pin_assignments:
            pin_q = str(op.get("pin", "")).strip()
            pad = db.resolve_pad(pin_q)
            short_pin = normalize_pin_short_name(pad) if pad else pin_q
            sig = op.get("signal")
            lbl = op.get("label")
            pinned = op.get("pinned", True)
            item: dict[str, Any] = {"pin": short_pin, "signal": sig, "label": lbl, "ok": True}
            if sig:
                chk = db.check_signal_legality(short_pin, str(sig))
                if not chk["valid"]:
                    item["ok"] = False
                    item["error"] = chk
                    errors.append(item)
                    report["pins"].append(item)
                    continue
                r_a = _cli.run_project_cmd(
                    ["pinout", "assign-signal"], dst, ["--pin", short_pin, "--signal", chk["signal"]]
                )
                if not r_a["ok"]:
                    item["ok"] = False
                    item["assign_error"] = r_a.get("data") or r_a.get("stderr") or r_a.get("error")
                    errors.append(item)
                elif pinned and chk["signal"] != "GPIO":
                    _cli.run_project_cmd(
                        ["pinout", "pin-signal"], dst, ["--pin", short_pin, "--signal", chk["signal"]]
                    )
            if lbl:
                r_l = _cli.run_project_cmd(
                    ["pinout", "add-label"], dst, ["--pin", short_pin, "--label", str(lbl)]
                )
                if not r_l["ok"]:
                    item["ok"] = False
                    item["label_error"] = r_l.get("data") or r_l.get("stderr") or r_l.get("error")
                    errors.append(item)
            report["pins"].append(item)

    if assign_pins_first:
        _apply_pins()

    for p in enable_peripherals or []:
        periph_id = p["peripheral"]
        extra = ["--peripheral", periph_id, "--software-project", sw_proj]
        if p.get("mode"):
            extra.extend(["--mode", p["mode"]])
        if p.get("override"):
            extra.append("--override")
        res = _cli.run_project_cmd(["peripherals", "enable"], dst, extra)
        item = {"peripheral": periph_id, "mode": p.get("mode"), "ok": res["ok"]}
        if not res["ok"]:
            item["error"] = res.get("data") or res.get("stderr") or res.get("error")
            errors.append(item)
        report["peripherals"].append(item)

    for sc in sw_config or []:
        res_id = sc["resource"]
        ppath = sc["parameter_path"]
        val = str(sc["value"])
        res = _cli.run_project_cmd(
            ["sw-config", "set-parameter-value"],
            dst,
            ["-r", res_id, "--parameter-path", ppath, "-v", val],
        )
        item = {"resource": res_id, "parameter_path": ppath, "value": val, "ok": res["ok"]}
        if not res["ok"]:
            item["error"] = res.get("data") or res.get("stderr") or res.get("error")
            errors.append(item)
        report["sw_config"].append(item)

    for clk in clock_settings or []:
        cid = clk["id"]
        val = str(clk["value"])
        res = _cli.run_project_cmd(["clock", "set-value"], dst, ["--id", cid, "--value", val])
        item = {"id": cid, "value": val, "ok": res["ok"]}
        if not res["ok"]:
            item["error"] = res.get("data") or res.get("stderr") or res.get("error")
            errors.append(item)
        report["clocks"].append(item)

    if not assign_pins_first:
        _apply_pins()

    if save:
        save_res = _cli.save_project(dst)
        report["saved"] = bool(save_res.get("ok"))
        if not save_res.get("ok"):
            errors.append(
                {"stage": "save", "error": save_res.get("data") or save_res.get("stderr") or save_res.get("error")}
            )

    report["ok"] = len(errors) == 0
    report["error_count"] = len(errors)
    report["errors"] = errors
    return report


@mcp.tool()
def validate_project(path: str, use_cli: bool = True) -> dict[str, Any]:
    """Validate a CubeMX2 `.ioc2` or CubeMX1 `.ioc` project for structural integrity, AF legality,
    pin conflicts, and (for `.ioc2`) ST DFP + CLI clock tree validity.
    """
    if is_ioc1_file(path):
        parsed = parse_ioc1(path)
        props = parsed["props"]
        mcu_name = props.get("Mcu.Name") or props.get("Mcu.UserName") or ""
        pinout = extract_ioc1_pinout_state(parsed)
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        if not mcu_name:
            errors.append({"category": "structure", "message": "Missing Mcu.Name in .ioc file"})
        for c in pinout["conflicts"]:
            errors.append({"category": "pinout_conflict", **c})
        af_checked = 0
        try:
            db = load_pinout_db(path)
            for pname, entries in pinout["assigned_pins"].items():
                for e in entries:
                    af_checked += 1
                    chk = db.check_signal_legality(pname, e["signal"])
                    if not chk["valid"]:
                        errors.append(
                            {
                                "category": "illegal_af",
                                "pin": pname,
                                "signal": e["signal"],
                                "message": chk.get("reason"),
                            }
                        )
        except Exception as exc:
            warnings.append({"category": "cubemx1_db_lookup", "message": f"Could not load CubeMX1 XML DB: {exc}"})
        return {
            "valid": len(errors) == 0,
            "format": "cubemx1_ioc",
            "file": str(parsed["path"]),
            "mcu": mcu_name,
            "assigned_signals_checked": af_checked,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "errors": errors,
            "warnings": warnings,
        }

    doc = parse_ioc2(path)
    ident = extract_mcu_identity(doc)
    pinout = extract_pinout_state(doc)
    periphs = extract_peripherals(doc)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    # 1. Structural store check
    required_stores = [
        "File: .settings/pinout.store.json",
        "File: .settings/clock.store.json",
        "File: project/.settings/peripherals.store.json",
    ]
    for req in required_stores:
        if req not in doc.files:
            errors.append({"category": "structure", "message": f"Missing embedded store: {req}"})

    # 2. Pinout conflict check
    for c in pinout["conflicts"]:
        errors.append({"category": "pinout_conflict", **c})

    # 3. AF legality check against ST DFP DB
    af_checked = 0
    try:
        db = load_pinout_db(path)
        for pname, entries in pinout["assigned_pins"].items():
            for e in entries:
                af_checked += 1
                chk = db.check_signal_legality(pname, e["signal"])
                if not chk["valid"]:
                    errors.append(
                        {
                            "category": "illegal_af",
                            "pin": pname,
                            "signal": e["signal"],
                            "message": chk.get("reason"),
                        }
                    )
                elif e.get("af") and chk.get("af") and e["af"] != chk["af"]:
                    errors.append(
                        {
                            "category": "af_id_mismatch",
                            "pin": pname,
                            "signal": e["signal"],
                            "ioc2_af": e["af"],
                            "dfp_af": chk["af"],
                        }
                    )
    except Exception as exc:
        warnings.append({"category": "dfp_lookup", "message": f"Could not load ST DFP DB: {exc}"})

    # 3b. ST DFP clock-tree rule check (catches silicon conditional oneOf rules missed by CLI)
    dfp_clock_report: dict[str, Any] = {}
    try:
        dfp_clock_report = _validate_clock_constraints(path)
        for ce in dfp_clock_report.get("errors", []):
            errors.append(ce)
        for cw in dfp_clock_report.get("warnings", []):
            warnings.append(cw)
    except Exception as exc:
        warnings.append({"category": "dfp_clock_lookup", "message": f"Could not run DFP clock validation: {exc}"})

    # 4. Official CubeMX2 CLI checks (clock tree status + live backend parse check)
    cli_report: dict[str, Any] = {"ran": False}
    if use_cli and _cli.available:
        cli_report["ran"] = True
        clk_res = _cli.run_project_cmd(["clock", "get-clock-status"], path)
        cli_report["clock_status_raw"] = clk_res.get("data")
        if not clk_res["ok"]:
            errors.append(
                {
                    "category": "clock_cli",
                    "message": "cube mx clock get-clock-status failed",
                    "detail": clk_res.get("data") or clk_res.get("error"),
                }
            )
        else:
            msg = ""
            if isinstance(clk_res.get("data"), dict):
                msg = str(clk_res["data"].get("data", ""))
            if msg and "no erroneous" not in msg.lower():
                errors.append({"category": "clock_tree", "message": msg})

        mcu_res = _cli.run_project_cmd(["hw-platform", "mcu-info"], path)
        cli_report["mcu_info_ok"] = mcu_res["ok"]
        if not mcu_res["ok"]:
            errors.append(
                {
                    "category": "project_load",
                    "message": "CubeMX2 CLI failed to load project",
                    "detail": mcu_res.get("data") or mcu_res.get("error"),
                }
            )

        needs_res = _cli.run_project_cmd(["pinout", "needs"], path)
        if needs_res["ok"] and isinstance(needs_res.get("data"), dict):
            cli_report["pinout_needs"] = needs_res["data"].get("data")

    return {
        "valid": len(errors) == 0,
        "file": str(doc.path),
        "mcu": ident.variant,
        "enabled_peripherals": sorted(periphs.keys()),
        "assigned_signals_checked": af_checked,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "dfp_clock_validation": dfp_clock_report,
        "cli_validation": cli_report,
    }


@mcp.tool()
def compare_kicad_to_ioc2(
    kicad_netlist_or_sch: str,
    ioc2_path: str,
    mcu_ref: str | None = None,
) -> dict[str, Any]:
    """Cross-check every non-power/GND STM32 pin in a KiCad netlist or schematic against an `.ioc2` project.

    Strictly read-only on KiCad files. Traces series resistors (0R, 22R, 33R, etc.) to
    resolve downstream signal names, verifies schematic pin numbers against ST's DFP package
    bonding table, and reports unconfigured, mismatched, illegal, or conflicting pins.
    """
    return compare_kicad_with_ioc2(kicad_netlist_or_sch, ioc2_path, mcu_ref=mcu_ref)


@mcp.tool()
def query_cubemx_cli(
    path: str,
    domain: str,
    command: str,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Run an inspection subcommand on the official `cube mx` CLI (read-only allowlisted commands).

    Supported domains/commands include:
    - `clock`: `get-clock`, `get-clocks`, `find-clock`, `list-possible-values`, `get-clock-status`, `get-clock-constraints`
    - `peripherals`: `list`, `view`, `description`, `resource`
    - `sw-config`: `list-configurations`, `list-parameters`, `list-available-parameters`, `get-parameter-value`, `get-parameter-possible-values`
    - `pinout`: `all-pins`, `assigned-pins`, `pin`, `needs`, `group`
    - `exti`: `list-lines`, `list-hw-resources`, `is-used`
    - `nvic`: `list-interrupts`, `get-grouping`, `get-priority`
    - `hw-platform`: `mcu-info`, `board-info`
    """
    allowlist: dict[str, set[str]] = {
        "clock": {
            "get-clock",
            "get-clocks",
            "find-clock",
            "list-possible-values",
            "get-clock-status",
            "get-clock-constraints",
            "get-clock-items",
        },
        "peripherals": {"list", "view", "description", "resource"},
        "sw-config": {
            "list-configurations",
            "list-parameters",
            "list-available-parameters",
            "get-parameter-value",
            "get-parameter-possible-values",
            "get-parameter-actions",
        },
        "pinout": {"all-pins", "assigned-pins", "pin", "needs", "group"},
        "exti": {"list-lines", "list-hw-resources", "list-sw-instances", "is-used"},
        "nvic": {"list-interrupts", "get-grouping", "get-priority", "get-interrupt", "get-interrupts-by-instance"},
        "hw-platform": {"mcu-info", "board-info"},
    }
    if domain not in allowlist or command not in allowlist[domain]:
        return {
            "ok": False,
            "error": f"Command '{domain} {command}' is not in the read-only allowlist. "
            f"Use `assign_pins` or `configure_project` for safe copy-based mutations.",
            "allowed": {k: sorted(v) for k, v in allowlist.items()},
        }
    return _cli.run_project_cmd([domain, command], path, extra_args or [])


@mcp.tool()
def find_stm32_parts(
    required_peripherals: list[str] | None = None,
    package_style: str | None = None,
    package_contains: str | None = None,
    family: str | None = None,
    min_pins: int | None = None,
    max_pins: int | None = None,
    min_flash_kb: int | None = None,
    min_ram_kb: int | None = None,
    min_freq_mhz: int | None = None,
    source_filter: str | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """Search local ST MCU databases (CubeMX2 DFP packs + CubeMX1 families.xml) for matching STM32 parts.

    Args:
        required_peripherals: Peripheral requirements, e.g. `["USB_FS", "ETH", "FDCAN"]`
                              (supports aliases: `ETH`/`Ethernet`, `FDCAN`/`CAN-FD`, `CAN`,
                              `USB_FS`/`USB 2.0 FS`, `USB_HS`, `USB`, `DAC`, `I2C`, `I3C`,
                              `SPI`, `UART`, `USART`, `TIM32`, `OCTOSPI`/`XSPI`).
        package_style: Optional package category: `"leaded"` (`LQFP`/`TQFP`/`TSSOP`/`SO`/`DIP`),
                       `"qfn"`, `"bga"`, or `"wlcsp"`.
        package_contains: Optional substring filter on package name (e.g. `"LQFP64"`, `"LQFP100"`).
        family: Optional STM32 family substring (e.g. `"STM32H5"`, `"STM32C5"`, `"STM32H7"`).
        min_pins / max_pins: Optional pin count bounds.
        min_flash_kb / min_ram_kb / min_freq_mhz: Optional memory and clock bounds.
        source_filter: Optional `"cubemx2"` or `"cubemx1"` to restrict database source.
        limit: Max individual parts to return (default 40; `subfamily_summary` always covers all matches).
    """
    return search_stm32_parts(
        required_peripherals=required_peripherals,
        package_style=package_style,
        package_contains=package_contains,
        family=family,
        min_pins=min_pins,
        max_pins=max_pins,
        min_flash_kb=min_flash_kb,
        min_ram_kb=min_ram_kb,
        min_freq_mhz=min_freq_mhz,
        source_filter=source_filter,
        limit=limit,
    )


@mcp.tool()
def validate_clock_constraints(
    path: str,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate an `.ioc2` project's clock configuration against ST's official DFP `*_clock.json` rules (~20 ms).

    Evaluates node `min`/`max` bounds, static `oneOf` oscillators/dividers, conditional silicon
    `actions` (e.g., STM32C593 HSE frequency restrictions at PSI=144/160 MHz vs PSI=100 MHz),
    and USB 48 MHz clock checks. Supports optional `overrides` dict for instant what-if analysis.
    """
    return _validate_clock_constraints(path, overrides=overrides)


@mcp.tool()
def plan_pinout(
    mcu_or_ioc2: str,
    required_signals: list[str],
    fixed_pins: dict[str, str] | None = None,
    excluded_pins: list[str] | None = None,
    prefer_sides: dict[str, str] | None = None,
    gpio_count: int = 0,
) -> dict[str, Any]:
    """Solve for a conflict-free STM32 pinout in <50 ms directly over ST's DFP pinout database.

    Accepts concrete ST signal names (e.g. `TIM2_ETR`, `TIM2_CH1`, `DAC1_OUT1`) as well as
    convenient bundles (`ETH1_RMII`, `USB_FS`, `SWD`, `SWD_SWO`, `HSE_BYPASS`, `HSE_XTAL`,
    `LSE_XTAL`, `I2C1`, `FDCAN1`, `USART3`, `SPI1`). Supports locking specific board pins
    (`fixed_pins`), excluding pins (`excluded_pins`), biasing LQFP edge placement
    (`prefer_sides` with `Left`/`Bottom`/`Right`/`Top`), and verifying remaining spare GPIOs.
    """
    return _plan_pinout(
        mcu_or_ioc2,
        required_signals,
        fixed_pins=fixed_pins,
        excluded_pins=excluded_pins,
        prefer_sides=prefer_sides,
        gpio_count=gpio_count,
    )


@mcp.tool()
def optimize_pinout_crossings(
    mcu_or_ioc: str | list[str],
    boundary_groups: list[dict[str, Any]],
    flexible_groups: list[dict[str, Any]] | None = None,
    fixed_pins: dict[str, str] | None = None,
    excluded_pins: list[str] | None = None,
    objective: str = "min_via_hops",
    try_rotations: bool = True,
) -> dict[str, Any]:
    """Optimize STM32 pin-mux assignments for minimum cyclic crossings or weighted top-layer (L1) via hops.

    Package- and board-agnostic across both CubeMX 1 (XML) and CubeMX 2 (DFP JSON) databases.
    Accepts either a single `mcu_or_ioc` or a list of candidate MCUs to rank.

    Args:
        mcu_or_ioc: MCU part name, `.ioc`/`.ioc2` path, or list of candidate MCUs to compare & rank.
        boundary_groups: Ordered clockwise outer PCB groups, each `{"name", "fixed", "reversible",
            "anchor", "can_reorder", "signals": [{"net", "signal"?, "weight"?}, ...]}`.
        flexible_groups: Optional instance-agnostic peripheral bindings, each
            `{"name", "family" (e.g. "USB", "ETH", "TIM32", "TIM", "FDCAN|CAN", "I2C", "USART|UART", "SPI", "DAC"),
            "pins": {"net": "role_suffix"}, "distinct_from"?: "...", "exclude_instances"?: [...]}`.
        fixed_pins: Optional `{net_name: pin_name}` hard pin locks.
        excluded_pins: Optional list of MCU pin names/numbers to avoid.
        objective: `"min_via_hops"` (exact weighted L1 planar DP, default) or `"min_crossings"`.
        try_rotations: Test 0/90/180/270 deg physical MCU rotations (default True).
    """
    return _optimize_pinout_crossings(
        mcu_or_ioc=mcu_or_ioc,
        boundary_groups=boundary_groups,
        flexible_groups=flexible_groups,
        fixed_pins=fixed_pins,
        excluded_pins=excluded_pins,
        objective=objective,
        try_rotations=try_rotations,
    )


@mcp.tool()
def render_pinring_png(
    optimization_result: dict[str, Any],
    out_png: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Render a layer-coded pin-ring PNG (solid L1 planar traces vs. dashed via-hopped traces) from an `optimize_pinout_crossings` result.

    Requires optional `matplotlib`; returns a clear error message if matplotlib is not installed.
    """
    return _render_pinring_png(
        optimization_result=optimization_result,
        out_png=out_png,
        title=title,
    )


@mcp.tool()
def audit_pin_electricals(
    ioc2_path: str,
    kicad_netlist_or_sch: str | None = None,
    mcu_ref: str | None = None,
) -> dict[str, Any]:
    """Audit assigned `.ioc2` pins for 5V tolerance (`FT` vs `TT`), I2C Fm+ (`FT_f`), analog (`FT_a`),
    repurposed JTAG/SWD/BOOT0 reset-state pins, ETH RMII PHY-strap caveats, and HSE bypass sharing.
    """
    return _audit_pin_electricals(
        ioc2_path,
        kicad_netlist_or_sch=kicad_netlist_or_sch,
        mcu_ref=mcu_ref,
    )


@mcp.tool()
def create_ioc2_project(
    mcu: str,
    project_name: str,
    project_location: str,
    empty_project: bool = True,
    pack_name: str | None = None,
    pack_version: str | None = None,
    overwrite: bool = False,
    format_preference: str = "auto",
) -> dict[str, Any]:
    """Create a new STM32CubeMX2 `.ioc2` or STM32CubeMX 1 `.ioc` project headlessly.

    When `format_preference='auto'` (default):
    - Uses `cube mx project create-from-mcu` (`.ioc2`) if `mcu` exists in installed CubeMX2 DFP packs.
    - Automatically falls back to creating a clean CubeMX 1 `.ioc` from local CubeMX 1 MCU XMLs
      for H5/H7/F4/G4/U5/L4/etc. parts. Pass `format_preference='ioc1'` or `'ioc2'` to force one.
    """
    pref = format_preference.strip().lower()
    use_mx2 = pref == "ioc2"
    if pref == "auto":
        try:
            find_mcu_descriptors(mcu)
            use_mx2 = True
        except FileNotFoundError:
            use_mx2 = False

    if not use_mx2:
        return create_ioc1_file(mcu, project_name, project_location, overwrite=overwrite)

    if not _cli.available:
        return {"ok": False, "error": "STM32CubeMX2 CLI (`cube`) is not installed or not found."}

    loc = Path(project_location).resolve()
    loc.mkdir(parents=True, exist_ok=True)
    args = [
        "project",
        "create-from-mcu",
        "--cpn",
        mcu.strip(),
        "--project-location",
        str(loc),
        "--project-name",
        project_name.strip(),
    ]
    if empty_project:
        args.append("--empty-project")
    if pack_name:
        args.extend(["--pack-name", pack_name.strip()])
    if pack_version:
        args.extend(["--pack-version", pack_version.strip()])
    if overwrite:
        args.append("--overwrite")

    res = _cli._run_raw(args, timeout=180)
    # Locate the created .ioc2 file
    created = list(loc.rglob(f"{project_name.strip()}.ioc2"))
    return {
        "ok": res["ok"],
        "mcu": mcu,
        "project_name": project_name,
        "project_location": str(loc),
        "ioc2_path": str(created[0]) if created else None,
        "data": res.get("data"),
        "stderr": res.get("stderr") or None,
    }


@mcp.tool()
def generate_code(
    ioc2_path: str,
    destination: str,
    format: str = "CMake",
    source: str = "include-packs-from-local",
    build_profile: str = "Debug",
    toolchain: str = "GCC",
    build_targets: list[str] | None = None,
    software_project: str | None = None,
    force: bool = False,
    diff: str = "keep_user",
) -> dict[str, Any]:
    """Generate buildable firmware source/project files from a CubeMX2 `.ioc2` or CubeMX1 `.ioc`."""
    if is_ioc1_file(ioc2_path):
        return generate_code_ioc1(ioc2_path, destination, toolchain=format)
    if not _cli.available:
        return {"ok": False, "error": "STM32CubeMX2 CLI (`cube`) is not installed or not found."}

    dst = Path(destination).resolve()
    dst.mkdir(parents=True, exist_ok=True)

    resolved_targets = list(build_targets) if build_targets else []
    if not resolved_targets:
        ident = extract_mcu_identity(parse_ioc2(ioc2_path))
        if ident.variant:
            prof = build_profile.strip().lower()
            if "debug" in prof and "release" in prof:
                resolved_targets = [f".debug_{toolchain}+{ident.variant}", f".release_{toolchain}+{ident.variant}"]
            else:
                tag = "release" if "release" in prof else "debug"
                resolved_targets = [f".{tag}_{toolchain}+{ident.variant}"]

    extra = [
        "--destination",
        str(dst),
        "--format",
        format,
        "--source",
        source,
        "--diff",
        diff,
    ]
    if resolved_targets:
        extra.append("--build-target")
        extra.extend(resolved_targets)
    else:
        extra.extend(["--build-profile", build_profile])
    if software_project:
        extra.extend(["--software-project", software_project])
    if force:
        extra.append("--force")

    res = _cli.run_project_cmd(["ide-project", "generate"], ioc2_path, extra, timeout=240)
    generated_files = sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file())
    return {
        "ok": res["ok"],
        "ioc2_path": str(Path(ioc2_path).resolve()),
        "destination": str(dst),
        "format": format,
        "generated_file_count": len(generated_files),
        "sample_files": generated_files[:25],
        "data": res.get("data"),
        "stderr": res.get("stderr") or None,
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

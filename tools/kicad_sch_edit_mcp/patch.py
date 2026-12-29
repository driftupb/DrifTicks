"""Surgical in-place AST editing for existing KiCad 10 `.kicad_sch` files.

Edits only the targeted S-expression nodes — preserving all manual KiCad layout tweaks,
wire geometry, and PCB footprint UUID links. Includes lock-file protection and an atomic
temp-staged `apply_patch_batch` workflow that verifies zero unintended netlist drift
before committing to disk.
"""

from __future__ import annotations

import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from tools.kicad.compact_sch import clear_lib_cache, extract_embedded_symbol, fmt, sym_to_sch_delta
from tools.kicad_common.kicad_env import find_kicad_cli
from tools.kicad_common.sexp import children, dump, parse, quoted, value
from tools.kicad_sch_author_mcp.audit import audit_geometry, diff_netlists


def _check_no_lock(sch_path: Path) -> None:
    for lck in sch_path.parent.glob("~*.kicad_pro.lck"):
        raise RuntimeError(f"KiCad lock file detected ({lck.name}). Close KiCad GUI before editing {sch_path.name}.")


def collect_hierarchy_sheets(root_sch: Path) -> list[Path]:
    """Return `[root_sch, ...]` for every `.kicad_sch` reachable via `(sheet (property "Sheetfile" ...))`."""
    visited: list[Path] = []
    seen: set[Path] = set()

    def _walk(p: Path) -> None:
        rp = p.resolve()
        if rp in seen or not rp.is_file():
            return
        seen.add(rp)
        visited.append(rp)
        tree = parse(rp.read_text(encoding="utf-8"))
        for sh in children(tree, "sheet"):
            for pr in children(sh, "property"):
                if value(pr[1]) == "Sheetfile":
                    child_p = (rp.parent / value(pr[2])).resolve()
                    _walk(child_p)

    _walk(root_sch)
    return visited


def _get_sym_prop(sym_node: list[Any], key: str) -> list[Any] | None:
    for pr in children(sym_node, "property"):
        if value(pr[1]) == key:
            return pr
    return None


def _set_or_add_flag(sym_node: list[Any], tag: str, flag_val: str) -> None:
    existing = children(sym_node, tag)
    if existing:
        existing[0][1] = flag_val
    else:
        # Insert after (unit ...) or (at ...)
        ins = 1
        for i, item in enumerate(sym_node[1:], start=1):
            if isinstance(item, list) and item and item[0] in ("lib_id", "at", "unit", "mirror"):
                ins = i + 1
        sym_node.insert(ins, [tag, flag_val])


def _set_or_add_prop(sym_node: list[Any], key: str, new_val: str) -> str | None:
    pr = _get_sym_prop(sym_node, key)
    if pr is not None:
        old_val = value(pr[2])
        pr[2] = quoted(new_val)
        return old_val
    at_n = children(sym_node, "at")
    sx = at_n[0][1] if at_n else "0"
    sy = at_n[0][2] if at_n else "0"
    new_pr = parse(
        f'(property {quoted(key)} {quoted(new_val)} (at {sx} {sy} 0) '
        f'(effects (font (size 1.27 1.27)) (hide yes)))'
    )
    # Insert right after last existing property
    ins = len(sym_node)
    for i, item in enumerate(sym_node):
        if isinstance(item, list) and item and item[0] == "property":
            ins = i + 1
    sym_node.insert(ins, new_pr)
    return None


def patch_component_properties(
    sch_path: str | Path,
    patches: list[dict[str, Any]],
    traverse_hierarchy: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Batch-update component properties (`Value`, `Footprint`, `MPN`, `Datasheet`, `dnp`, `in_bom`, custom fields) in-place.

    Each patch item:
        {"ref": "R13", "properties": {"Value": "2k", "MPN": "..."}, "dnp": True, "in_bom": False}
    """
    p = Path(sch_path).resolve()
    if not dry_run:
        _check_no_lock(p)

    by_ref: dict[str, dict[str, Any]] = {str(item["ref"]): item for item in patches}
    sheets = collect_hierarchy_sheets(p) if traverse_hierarchy else [p]
    changes: list[dict[str, Any]] = []
    matched_refs: set[str] = set()
    modified_files: list[str] = []

    for sp in sheets:
        tree = parse(sp.read_text(encoding="utf-8"))
        file_changed = False
        for sym in children(tree, "symbol"):
            ref_pr = _get_sym_prop(sym, "Reference")
            if ref_pr is None:
                continue
            ref = value(ref_pr[2])
            if ref not in by_ref:
                continue
            matched_refs.add(ref)
            spec = by_ref[ref]
            for pk, pv in (spec.get("properties") or {}).items():
                old = _set_or_add_prop(sym, str(pk), str(pv))
                if old != str(pv):
                    changes.append({"file": sp.name, "ref": ref, "field": pk, "old": old, "new": str(pv)})
                    file_changed = True
            if "dnp" in spec and spec["dnp"] is not None:
                fv = "yes" if spec["dnp"] else "no"
                _set_or_add_flag(sym, "dnp", fv)
                changes.append({"file": sp.name, "ref": ref, "field": "dnp", "new": fv})
                file_changed = True
            if "in_bom" in spec and spec["in_bom"] is not None:
                fv = "yes" if spec["in_bom"] else "no"
                _set_or_add_flag(sym, "in_bom", fv)
                changes.append({"file": sp.name, "ref": ref, "field": "in_bom", "new": fv})
                file_changed = True

        if file_changed:
            modified_files.append(str(sp))
            if not dry_run:
                sp.write_text(dump(tree) + "\n", encoding="utf-8")

    unmatched = sorted(set(by_ref.keys()) - matched_refs)
    return {
        "dry_run": dry_run,
        "sheets_scanned": len(sheets),
        "modified_files": modified_files,
        "change_count": len(changes),
        "changes": changes,
        "unmatched_refs": unmatched,
    }


def _symbol_pin_positions(tree: list[Any], sym_node: list[Any]) -> list[tuple[float, float]]:
    """Compute exact schematic `(x, y)` coordinates for all pins of `sym_node`."""
    lid_n = children(sym_node, "lib_id")
    at_n = children(sym_node, "at")
    if not lid_n or not at_n:
        return []
    lid = value(lid_n[0][1])
    sx, sy = float(at_n[0][1]), float(at_n[0][2])
    rot = int(float(at_n[0][3])) if len(at_n[0]) > 3 else 0
    mir_n = children(sym_node, "mirror")
    mirror = str(mir_n[0][1]) if mir_n else None
    unit_n = children(sym_node, "unit")
    unit = int(unit_n[0][1]) if unit_n else 1

    lib_syms_n = children(tree, "lib_symbols")
    if not lib_syms_n:
        return []
    lib_sym = next((s for s in children(lib_syms_n[0], "symbol") if value(s[1]) == lid), None)
    if lib_sym is None:
        return []

    pts: list[tuple[float, float]] = []
    for sub in children(lib_sym, "symbol"):
        sname = value(sub[1])
        parts = sname.rsplit("_", 2)
        u_idx = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else 0
        if u_idx not in (0, unit):
            continue
        for p in children(sub, "pin"):
            pat = children(p, "at")[0]
            dx, dy = sym_to_sch_delta(float(pat[1]), float(pat[2]), rot, mirror)
            pts.append((round(sx + dx, 4), round(sy + dy, 4)))
    return pts


def nudge_elements(
    sch_path: str | Path,
    nudges: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Surgically nudge component fields, labels, text boxes, or symbols (with wire rubber-banding) in-place.

    Supported `kind` values:
      - `"field"`: `{"kind": "field", "ref": "R1", "field": "Reference"|"Value", "dx": 1.27, "dy": -1.27}`
      - `"label"`: `{"kind": "label", "name": "I2C_SCL", "dx": 2.54, "dy": 0, "index": 0}`
      - `"text"`:  `{"kind": "text", "contains": "DESIGN NOTE", "dx": 5.08, "dy": 0}`
      - `"symbol"`: `{"kind": "symbol", "ref": "R1", "dx": 2.54, "dy": 0, "unit": 1, "rubber_band": True}`
    """
    p = Path(sch_path).resolve()
    if not dry_run:
        _check_no_lock(p)

    tree = parse(p.read_text(encoding="utf-8"))
    applied: list[dict[str, Any]] = []
    errors: list[str] = []

    for nd in nudges:
        kind = str(nd.get("kind", "")).lower()
        dx = float(nd.get("dx", 0.0))
        dy = float(nd.get("dy", 0.0))

        if kind == "field":
            ref = str(nd["ref"])
            field = str(nd.get("field", "Reference"))
            found = False
            for sym in children(tree, "symbol"):
                rpr = _get_sym_prop(sym, "Reference")
                if rpr and value(rpr[2]) == ref:
                    fpr = _get_sym_prop(sym, field)
                    if fpr:
                        at = children(fpr, "at")
                        if at:
                            at[0][1] = fmt(float(at[0][1]) + dx)
                            at[0][2] = fmt(float(at[0][2]) + dy)
                            applied.append({"kind": "field", "ref": ref, "field": field, "dx": dx, "dy": dy})
                            found = True
            if not found:
                errors.append(f"field nudge target not found: {ref}.{field}")

        elif kind == "label":
            name = str(nd["name"])
            target_idx = int(nd.get("index", 0))
            matches = [
                lb
                for tag in ("label", "global_label", "hierarchical_label")
                for lb in children(tree, tag)
                if value(lb[1]) == name
            ]
            if target_idx < len(matches):
                at = children(matches[target_idx], "at")[0]
                at[1] = fmt(float(at[1]) + dx)
                at[2] = fmt(float(at[2]) + dy)
                applied.append({"kind": "label", "name": name, "index": target_idx, "dx": dx, "dy": dy})
            else:
                errors.append(f"label nudge target not found: {name}[{target_idx}]")

        elif kind == "text":
            substr = str(nd["contains"])
            found = False
            for txt in children(tree, "text"):
                if substr in value(txt[1]):
                    at = children(txt, "at")[0]
                    at[1] = fmt(float(at[1]) + dx)
                    at[2] = fmt(float(at[2]) + dy)
                    applied.append({"kind": "text", "contains": substr, "dx": dx, "dy": dy})
                    found = True
                    break
            if not found:
                errors.append(f"text nudge target not found containing: {substr!r}")

        elif kind == "symbol":
            ref = str(nd["ref"])
            unit_filter = nd.get("unit")
            rubber_band = bool(nd.get("rubber_band", True))
            found = False
            for sym in children(tree, "symbol"):
                rpr = _get_sym_prop(sym, "Reference")
                if not rpr or value(rpr[2]) != ref:
                    continue
                un = children(sym, "unit")
                u_val = int(un[0][1]) if un else 1
                if unit_filter is not None and u_val != int(unit_filter):
                    continue

                old_pins = _symbol_pin_positions(tree, sym) if rubber_band else []
                at = children(sym, "at")[0]
                at[1] = fmt(float(at[1]) + dx)
                at[2] = fmt(float(at[2]) + dy)
                # Shift all symbol properties along with the body
                for pr in children(sym, "property"):
                    pat = children(pr, "at")
                    if pat:
                        pat[0][1] = fmt(float(pat[0][1]) + dx)
                        pat[0][2] = fmt(float(pat[0][2]) + dy)

                wires_stretched = 0
                if rubber_band and old_pins:
                    for w in children(tree, "wire"):
                        pts_n = children(w, "pts")
                        if not pts_n:
                            continue
                        for xy in children(pts_n[0], "xy"):
                            wx, wy = float(xy[1]), float(xy[2])
                            if any(math.hypot(wx - px, wy - py) <= 0.05 for px, py in old_pins):
                                xy[1] = fmt(wx + dx)
                                xy[2] = fmt(wy + dy)
                                wires_stretched += 1

                applied.append({
                    "kind": "symbol",
                    "ref": ref,
                    "unit": u_val,
                    "dx": dx,
                    "dy": dy,
                    "wires_stretched": wires_stretched,
                })
                found = True
            if not found:
                errors.append(f"symbol nudge target not found: {ref}")
        else:
            errors.append(f"unsupported nudge kind: {kind!r}")

    if applied and not dry_run:
        p.write_text(dump(tree) + "\n", encoding="utf-8")

    return {
        "sch_path": str(p),
        "dry_run": dry_run,
        "applied_count": len(applied),
        "applied": applied,
        "errors": errors,
    }


def sync_symbol_from_lib(
    sch_path: str | Path,
    lib_id: str,
    source_lib_path: str | Path,
    source_symbol: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Refresh an embedded `(lib_symbols ...)` entry in-place from a `.kicad_sym` file to clear `lib_symbol_mismatch`."""
    p = Path(sch_path).resolve()
    if not dry_run:
        _check_no_lock(p)
    if ":" not in lib_id:
        raise ValueError(f"lib_id must be 'Library:Symbol', got {lib_id!r}")
    lib_name, sym_name = lib_id.split(":", 1)
    src_sym_name = source_symbol or sym_name

    clear_lib_cache()
    new_sym_node, _ = extract_embedded_symbol(lib_name, src_sym_name, Path(source_lib_path).resolve())
    new_sym_node[1] = quoted(lib_id)

    tree = parse(p.read_text(encoding="utf-8"))
    lib_syms_n = children(tree, "lib_symbols")
    if not lib_syms_n:
        raise RuntimeError(f"No (lib_symbols ...) block found in {p.name}")

    replaced = False
    ls = lib_syms_n[0]
    for i, item in enumerate(ls):
        if isinstance(item, list) and item and item[0] == "symbol" and value(item[1]) == lib_id:
            ls[i] = new_sym_node
            replaced = True
            break
    if not replaced:
        raise KeyError(f"Embedded symbol {lib_id!r} not found in {p.name}")

    if not dry_run:
        p.write_text(dump(tree) + "\n", encoding="utf-8")
    return {"sch_path": str(p), "lib_id": lib_id, "source_lib": str(Path(source_lib_path).resolve()), "dry_run": dry_run, "replaced": True}


def apply_patch_batch(
    root_sch_path: str | Path,
    property_patches: list[dict[str, Any]] | None = None,
    nudges_by_sheet: dict[str, list[dict[str, Any]]] | None = None,
    allow_netlist_change: bool = False,
    run_geometry_check: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Atomically test property patches + nudges in `%TEMP%`, verify zero unintended netlist drift, then commit."""
    root_p = Path(root_sch_path).resolve()
    if not dry_run:
        _check_no_lock(root_p)

    sheets = collect_hierarchy_sheets(root_p)
    proj_dir = root_p.parent

    with tempfile.TemporaryDirectory(prefix="kicad_patch_batch_") as td:
        stage_dir = Path(td)
        # Copy all sheets, .kicad_pro, and lib tables (rewriting ${KIPRJMOD})
        for sp in sheets:
            shutil.copy2(sp, stage_dir / sp.name)
        for ext in ("*.kicad_pro", "sym-lib-table", "fp-lib-table"):
            for f in proj_dir.glob(ext):
                txt = f.read_text(encoding="utf-8")
                if f.name in ("sym-lib-table", "fp-lib-table"):
                    txt = txt.replace("${KIPRJMOD}", proj_dir.as_posix())
                (stage_dir / f.name).write_text(txt, encoding="utf-8")

        staged_root = stage_dir / root_p.name
        prop_res = None
        if property_patches:
            prop_res = patch_component_properties(staged_root, property_patches, traverse_hierarchy=True, dry_run=False)

        nudge_results: dict[str, Any] = {}
        touched_names: set[str] = set()
        if prop_res:
            touched_names.update(Path(m).name for m in prop_res["modified_files"])
        for sname, nd_list in (nudges_by_sheet or {}).items():
            target = stage_dir / sname
            if not target.is_file():
                raise FileNotFoundError(f"Sheet {sname!r} not found in hierarchy of {root_p.name}")
            nudge_results[sname] = nudge_elements(target, nd_list, dry_run=False)
            if nudge_results[sname]["applied_count"] > 0:
                touched_names.add(sname)

        # Verify electrical equivalence against live root_sch
        net_diff = None
        if find_kicad_cli():
            net_diff = diff_netlists(root_p, staged_root)
            if not allow_netlist_change and not net_diff["zero_electrical_drift"]:
                return {
                    "committed": False,
                    "dry_run": dry_run,
                    "aborted_reason": "Unintended electrical netlist drift detected (set allow_netlist_change=True to override).",
                    "netlist_diff": net_diff,
                    "property_result": prop_res,
                    "nudge_results": nudge_results,
                }

        geom_reports: dict[str, Any] = {}
        if run_geometry_check:
            for sname in sorted(touched_names):
                geom_reports[sname] = audit_geometry(stage_dir / sname)

        committed_files: list[str] = []
        if not dry_run:
            for sname in sorted(touched_names):
                shutil.copy2(stage_dir / sname, proj_dir / sname)
                committed_files.append(str(proj_dir / sname))

        return {
            "committed": not dry_run,
            "dry_run": dry_run,
            "committed_files": committed_files,
            "netlist_diff": net_diff,
            "property_result": prop_res,
            "nudge_results": nudge_results,
            "geometry_reports": {k: {"pass": v["pass"], "issues_total": v["issues_total"]} for k, v in geom_reports.items()},
        }

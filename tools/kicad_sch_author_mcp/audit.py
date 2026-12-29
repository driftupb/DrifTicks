"""Geometry, layout, ERC, BOM, netlist-equivalence, and cropped PNG rendering audits for KiCad 10 schematics."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import fitz

from tools.kicad.compact_sch import (
    _lib_sym_graphics_bbox,
    _seg_hits_box,
    _xform_pt,
    audit_schematic,
    sym_to_sch_delta,
)
from tools.kicad_common.kicad_env import find_kicad_share_dir, run_kicad_cli, stage_kicad_project
from tools.kicad_common.sexp import children, parse, value

from .primitives import PAPER_DIMS

_PASSIVE_SIZE_RE = re.compile(r"(?:^|[_-])(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?:[_-]|$)")
_SIZE_ORDER = ["01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"]


def _is_on_grid(val: float, grid: float = 1.27, tol: float = 0.02) -> bool:
    if grid <= 0:
        return True
    rem = abs(val - round(val / grid) * grid)
    return rem <= tol


def _pt_on_seg_interior(px: float, py: float, x1: float, y1: float, x2: float, y2: float, tol: float = 0.05) -> bool:
    """Return True if `(px, py)` lies strictly inside segment `(x1, y1)-(x2, y2)` (not at endpoints)."""
    if math.hypot(px - x1, py - y1) <= tol or math.hypot(px - x2, py - y2) <= tol:
        return False
    # Axis-aligned fast path + general collinearity check
    if min(x1, x2) - tol <= px <= max(x1, x2) + tol and min(y1, y2) - tol <= py <= max(y1, y2) + tol:
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < tol:
            return False
        dist = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / seg_len
        return dist <= tol
    return False


def _extract_sheet_geometry(sch_path: Path) -> dict[str, Any]:
    """Parse a KiCad 10 `.kicad_sch` into structured symbol, pin, wire, junction, and label geometry."""
    tree = parse(sch_path.read_text(encoding="utf-8"))
    paper_n = children(tree, "paper")
    paper = value(paper_n[0][1]) if paper_n else "A3"
    pw, ph = PAPER_DIMS.get(paper, (420.0, 297.0))

    # Embedded lib_symbols -> pins + graphics bbox
    lib_pins: dict[str, dict[int, list[tuple[str, float, float, str]]]] = {}
    lib_bboxes: dict[str, tuple[float, float, float, float] | None] = {}
    lib_units: dict[str, set[int]] = {}
    lib_syms_n = children(tree, "lib_symbols")
    if lib_syms_n:
        for sym in children(lib_syms_n[0], "symbol"):
            lid = value(sym[1])
            lib_bboxes[lid] = _lib_sym_graphics_bbox(sym)
            unit_map: dict[int, list[tuple[str, float, float, str]]] = {}
            units_seen: set[int] = set()
            for sub in children(sym, "symbol"):
                sname = value(sub[1])
                parts = sname.rsplit("_", 2)
                u_idx = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else 0
                if u_idx > 0:
                    units_seen.add(u_idx)
                for p in children(sub, "pin"):
                    at = children(p, "at")[0]
                    px, py = float(at[1]), float(at[2])
                    num_n = children(p, "number")
                    pnum = value(num_n[0][1]) if num_n else ""
                    ptype = str(p[1])
                    unit_map.setdefault(u_idx, []).append((pnum, px, py, ptype))
            lib_pins[lid] = unit_map
            lib_units[lid] = units_seen

    wires: list[tuple[float, float, float, float]] = []
    for w in children(tree, "wire"):
        pts = children(children(w, "pts")[0], "xy")
        if len(pts) >= 2:
            wires.append((float(pts[0][1]), float(pts[0][2]), float(pts[1][1]), float(pts[1][2])))

    junctions: list[tuple[float, float]] = []
    for j in children(tree, "junction"):
        at = children(j, "at")[0]
        junctions.append((float(at[1]), float(at[2])))

    labels: list[dict[str, Any]] = []
    for tag in ("label", "global_label", "hierarchical_label"):
        for lb in children(tree, tag):
            txt = value(lb[1])
            at = children(lb, "at")[0]
            labels.append({
                "kind": tag,
                "name": txt,
                "x": float(at[1]),
                "y": float(at[2]),
                "rot": int(float(at[3])) if len(at) > 3 else 0,
            })

    symbols: dict[str, dict[str, Any]] = {}
    power_syms: list[dict[str, Any]] = []
    for sym in children(tree, "symbol"):
        lid = value(children(sym, "lib_id")[0][1])
        at = children(sym, "at")[0]
        sx, sy = float(at[1]), float(at[2])
        rot = int(float(at[3])) if len(at) > 3 else 0
        mir_n = children(sym, "mirror")
        mirror = str(mir_n[0][1]) if mir_n else None
        unit_n = children(sym, "unit")
        unit = int(unit_n[0][1]) if unit_n else 1

        props: dict[str, dict[str, Any]] = {}
        for pr in children(sym, "property"):
            k, v = value(pr[1]), value(pr[2])
            pat = children(pr, "at")
            eff = children(pr, "effects")
            hidden = False
            if eff:
                for h in children(eff[0], "hide"):
                    if len(h) == 1 or str(h[1]) == "yes":
                        hidden = True
            props[k] = {
                "value": v,
                "x": float(pat[0][1]) if pat else sx,
                "y": float(pat[0][2]) if pat else sy,
                "hidden": hidden,
            }

        ref = props.get("Reference", {}).get("value", "")
        val = props.get("Value", {}).get("value", "")
        pin_dict: dict[str, list[float]] = {}
        for u_key in (0, unit):
            for pnum, lx, ly, _ in lib_pins.get(lid, {}).get(u_key, []):
                dx, dy = sym_to_sch_delta(lx, ly, rot, mirror)
                pin_dict[pnum] = [round(sx + dx, 4), round(sy + dy, 4)]

        bb = lib_bboxes.get(lid)
        bbox = None
        if bb is not None:
            corners = [_xform_pt(x, y, sx, sy, rot, mirror) for x in (bb[0], bb[2]) for y in (bb[1], bb[3])]
            bbox = [
                round(min(c[0] for c in corners), 4),
                round(min(c[1] for c in corners), 4),
                round(max(c[0] for c in corners), 4),
                round(max(c[1] for c in corners), 4),
            ]

        entry = {
            "ref": ref,
            "value": val,
            "lib_id": lid,
            "unit": unit,
            "pos": [round(sx, 4), round(sy, 4)],
            "rot": rot,
            "mirror": mirror,
            "bbox": bbox,
            "pins": pin_dict,
            "props": props,
        }
        if ref.startswith("#"):
            power_syms.append(entry)
        else:
            key = ref if ref not in symbols else f"{ref}[{unit}]"
            symbols[key] = entry

    return {
        "paper": paper,
        "paper_size": [pw, ph],
        "wires": wires,
        "junctions": junctions,
        "labels": labels,
        "symbols": symbols,
        "power_syms": power_syms,
        "lib_units": lib_units,
    }


def query_sheet_layout(sch_path: str | Path) -> dict[str, Any]:
    """Return placed symbols, exact pin coords, bounding boxes, content bounds, and free zones."""
    p = Path(sch_path).resolve()
    g = _extract_sheet_geometry(p)
    pw, ph = g["paper_size"]

    xs: list[float] = []
    ys: list[float] = []
    for sym in g["symbols"].values():
        if sym["bbox"]:
            xs.extend([sym["bbox"][0], sym["bbox"][2]])
            ys.extend([sym["bbox"][1], sym["bbox"][3]])
        for px, py in sym["pins"].values():
            xs.append(px)
            ys.append(py)
    for x1, y1, x2, y2 in g["wires"]:
        xs.extend([x1, x2])
        ys.extend([y1, y2])

    bounds = (
        {"min_x": round(min(xs), 2), "min_y": round(min(ys), 2), "max_x": round(max(xs), 2), "max_y": round(max(ys), 2)}
        if xs
        else {"min_x": 0.0, "min_y": 0.0, "max_x": 0.0, "max_y": 0.0}
    )

    # Candidate free zones inside the standard drawable area (margin 15 mm, title block 45 mm at bottom-right)
    free_zones: list[dict[str, float]] = []
    if xs:
        if pw - 15.0 - bounds["max_x"] >= 40.0:
            free_zones.append({
                "name": "right_column",
                "x": round(bounds["max_x"] + 10.16, 2),
                "y": 25.4,
                "w": round(pw - 15.0 - (bounds["max_x"] + 10.16), 2),
                "h": round(ph - 65.0, 2),
            })
        if ph - 50.0 - bounds["max_y"] >= 30.0:
            free_zones.append({
                "name": "bottom_band",
                "x": 20.32,
                "y": round(bounds["max_y"] + 10.16, 2),
                "w": round(pw - 135.0, 2),
                "h": round(ph - 50.0 - (bounds["max_y"] + 10.16), 2),
            })
    else:
        free_zones.append({"name": "main_canvas", "x": 20.32, "y": 25.4, "w": round(pw - 40.0, 2), "h": round(ph - 75.0, 2)})

    compact_syms = {
        k: {
            "ref": v["ref"],
            "value": v["value"],
            "lib_id": v["lib_id"],
            "unit": v["unit"],
            "pos": v["pos"],
            "rot": v["rot"],
            "bbox": v["bbox"],
            "pins": v["pins"],
        }
        for k, v in g["symbols"].items()
    }

    return {
        "sch_path": str(p),
        "paper": g["paper"],
        "paper_size": g["paper_size"],
        "symbol_count": len(compact_syms),
        "wire_count": len(g["wires"]),
        "junction_count": len(g["junctions"]),
        "label_count": len(g["labels"]),
        "content_bounds": bounds,
        "free_zones": free_zones,
        "symbols": compact_syms,
    }


def audit_geometry(
    sch_path: str | Path,
    grid_mm: float = 1.27,
    check_vertical_pullups: bool = True,
    max_gnd_stem_mm: float = 5.08,
    proj_fp_dir: str | Path | None = None,
    allowed_lga_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Run deep geometric, alignment, collision, and style audits on a KiCad 10 `.kicad_sch`."""
    p = Path(sch_path).resolve()
    fp_dir = Path(proj_fp_dir).resolve() if proj_fp_dir else None
    base = audit_schematic(p, proj_fp_dir=fp_dir, allowed_lga_refs=set(allowed_lga_refs or []))
    g = _extract_sheet_geometry(p)
    wires = g["wires"]
    junctions = g["junctions"]

    # 1. Off-grid wires and pins
    off_grid_wires: list[dict[str, Any]] = []
    for x1, y1, x2, y2 in wires:
        if not (_is_on_grid(x1, grid_mm) and _is_on_grid(y1, grid_mm) and _is_on_grid(x2, grid_mm) and _is_on_grid(y2, grid_mm)):
            off_grid_wires.append({"from": [x1, y1], "to": [x2, y2]})

    off_grid_pins: list[dict[str, Any]] = []
    for skey, sym in g["symbols"].items():
        for pnum, (px, py) in sym["pins"].items():
            if not (_is_on_grid(px, grid_mm) and _is_on_grid(py, grid_mm)):
                off_grid_pins.append({"ref": skey, "pin": pnum, "pos": [px, py]})

    # 2. Unsplit T-taps / 4-way wire intersections (wire endpoint touching interior of another wire without a junction)
    junc_set = {(round(jx, 2), round(jy, 2)) for jx, jy in junctions}
    unsplit_t_taps: list[dict[str, Any]] = []
    for i, (x1, y1, x2, y2) in enumerate(wires):
        for ex, ey in ((x1, y1), (x2, y2)):
            for j, (ax, ay, bx, by) in enumerate(wires):
                if i == j:
                    continue
                if _pt_on_seg_interior(ex, ey, ax, ay, bx, by):
                    if (round(ex, 2), round(ey, 2)) not in junc_set:
                        unsplit_t_taps.append({"at": [round(ex, 3), round(ey, 3)], "reason": "wire_endpoint_on_wire_interior_without_junction"})

    # Also flag any junction placed on the interior of a wire that was NOT split into two segments
    unsplit_junctions: list[dict[str, Any]] = []
    for jx, jy in junctions:
        for x1, y1, x2, y2 in wires:
            if _pt_on_seg_interior(jx, jy, x1, y1, x2, y2):
                unsplit_junctions.append({"at": [round(jx, 3), round(jy, 3)], "wire": [[x1, y1], [x2, y2]]})
                break

    # 3. Long GND stems (> max_gnd_stem_mm)
    long_gnd_stems: list[dict[str, Any]] = []
    gnd_pts: set[tuple[float, float]] = set()
    power_pts: set[tuple[float, float]] = set()
    for ps in g["power_syms"]:
        p1 = ps["pins"].get("1")
        if not p1:
            continue
        pt = (round(p1[0], 2), round(p1[1], 2))
        if ps["value"] == "GND":
            gnd_pts.add(pt)
            # Check single wire directly attached to GND pin
            attached = [
                w for w in wires
                if (round(w[0], 2), round(w[1], 2)) == pt or (round(w[2], 2), round(w[3], 2)) == pt
            ]
            if len(attached) == 1:
                w = attached[0]
                length = math.hypot(w[2] - w[0], w[3] - w[1])
                if length > max_gnd_stem_mm + 0.05:
                    long_gnd_stems.append({"at": [p1[0], p1[1]], "stem_mm": round(length, 2), "limit_mm": max_gnd_stem_mm})
        elif ps["value"] != "PWR_FLAG":
            power_pts.add(pt)

    # 4. Horizontal pull-up / pull-down resistors (optional style check)
    horizontal_pull_resistors: list[dict[str, Any]] = []
    if check_vertical_pullups:
        for skey, sym in g["symbols"].items():
            if sym["lib_id"] == "Device:R" and sym["rot"] in (90, 270):
                p1 = sym["pins"].get("1")
                p2 = sym["pins"].get("2")
                if p1 and p2:
                    t1 = (round(p1[0], 2), round(p1[1], 2))
                    t2 = (round(p2[0], 2), round(p2[1], 2))
                    if (t1 in gnd_pts or t1 in power_pts) != (t2 in gnd_pts or t2 in power_pts):
                        horizontal_pull_resistors.append({"ref": skey, "value": sym["value"], "pos": sym["pos"], "rot": sym["rot"]})

    # 5. Text (Ref/Value) overlaps against non-owning symbol bodies
    text_collisions: list[dict[str, Any]] = []
    sym_boxes = [(k, v["bbox"]) for k, v in g["symbols"].items() if v["bbox"] is not None]
    for skey, sym in g["symbols"].items():
        for prop_name in ("Reference", "Value"):
            pr = sym["props"].get(prop_name)
            if not pr or pr.get("hidden") or not pr.get("value"):
                continue
            tx, ty = pr["x"], pr["y"]
            tw = max(2.0, len(pr["value"]) * 0.9)
            th = 1.4
            tbox = (tx - tw / 2.0, ty - th / 2.0, tx + tw / 2.0, ty + th / 2.0)
            for other_k, ob in sym_boxes:
                if other_k == skey:
                    continue
                if tbox[0] < ob[2] and tbox[2] > ob[0] and tbox[1] < ob[3] and tbox[3] > ob[1]:
                    text_collisions.append({
                        "owner": skey,
                        "field": prop_name,
                        "text": pr["value"],
                        "collides_with": other_k,
                        "at": [round(tx, 2), round(ty, 2)],
                    })

    def _cnt(v: Any) -> int:
        return int(v) if isinstance(v, int) else len(v)

    issues_total = (
        _cnt(base["symbol_symbol_collisions"])
        + _cnt(base["symbol_wire_collisions"])
        + _cnt(base["gnd_wire_collisions"])
        + len(off_grid_wires)
        + len(off_grid_pins)
        + len(unsplit_t_taps)
        + len(unsplit_junctions)
        + len(long_gnd_stems)
        + len(horizontal_pull_resistors)
        + len(text_collisions)
    )

    return {
        "sch_path": str(p),
        "pass": issues_total == 0,
        "issues_total": issues_total,
        "metrics": {
            "bom_parts": base.get("bom_parts", 0),
            "wires": base.get("wires", 0),
            "crossings": base.get("crossings", 0),
            "width_mm": base.get("width_mm"),
            "height_mm": base.get("height_mm"),
        },
        "symbol_symbol_collisions": base["symbol_symbol_collisions"],
        "symbol_wire_collisions": base["symbol_wire_collisions"],
        "gnd_wire_collisions": base["gnd_wire_collisions"],
        "off_grid_wires": off_grid_wires,
        "off_grid_pins": off_grid_pins,
        "unsplit_t_taps": unsplit_t_taps,
        "unsplit_junctions": unsplit_junctions,
        "long_gnd_stems": long_gnd_stems,
        "horizontal_pull_resistors": horizontal_pull_resistors,
        "text_collisions": text_collisions,
    }


def _footprint_exists(fp: str, proj_fp_dir: Path | None) -> bool:
    if ":" not in fp:
        return False
    lib, mod = fp.split(":", 1)
    if proj_fp_dir:
        for cand in (proj_fp_dir / f"{mod}.kicad_mod", proj_fp_dir / f"{lib}.pretty" / f"{mod}.kicad_mod"):
            if cand.is_file():
                return True
    builtin_fp = find_kicad_share_dir("footprints", "KICAD10_FOOTPRINT_DIR")
    return (builtin_fp / f"{lib}.pretty" / f"{mod}.kicad_mod").is_file()


def run_erc_and_bom_audit(
    sch_path: str | Path,
    severity: str = "all",
    min_passive: str = "0603",
    allow_0402_values: list[str] | None = None,
    forbid_packages: list[str] | None = None,
    allowed_package_refs: list[str] | None = None,
    proj_fp_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run lock-safe `kicad-cli` ERC + BOM completeness + package policy + multi-unit audit."""
    p = Path(sch_path).resolve()
    allow_0402 = {v.upper() for v in (allow_0402_values if allow_0402_values is not None else ["0R", "0R (DNP)"])}
    forbid = [f.upper() for f in (forbid_packages if forbid_packages is not None else ["BGA", "LGA"])]
    allowed_refs = set(allowed_package_refs or [])
    fp_dir = Path(proj_fp_dir).resolve() if proj_fp_dir else None
    min_idx = _SIZE_ORDER.index(min_passive) if min_passive in _SIZE_ORDER else _SIZE_ORDER.index("0603")

    with stage_kicad_project(p) as (staged_sch, stage_dir):
        erc_json = stage_dir / "erc.json"
        net_file = stage_dir / "out.net"

        sev_flag = "--severity-all" if severity == "all" else f"--severity-{severity}"
        run_kicad_cli(["sch", "erc", sev_flag, "--format", "json", "-o", str(erc_json), str(staged_sch)], cwd=stage_dir)
        run_kicad_cli(["sch", "export", "netlist", "-o", str(net_file), str(staged_sch)], cwd=stage_dir)

        erc_data = json.loads(erc_json.read_text(encoding="utf-8"))
        net_text = net_file.read_text(encoding="utf-8")

    # Summarize ERC violations
    violations: list[dict[str, Any]] = []
    by_rule: dict[str, int] = {}
    for sh in erc_data.get("sheets", []):
        for v in sh.get("violations", []):
            rule = str(v.get("type", "unknown"))
            by_rule[rule] = by_rule.get(rule, 0) + 1
            violations.append({
                "sheet": sh.get("path", "/"),
                "severity": v.get("severity", "error"),
                "type": rule,
                "description": v.get("description", ""),
            })

    # Parse BOM components from exported netlist
    net_tree = parse(net_text)
    bom_violations: list[str] = []
    comps_node = children(net_tree, "components")
    comp_count = 0
    if comps_node:
        for comp in children(comps_node[0], "comp"):
            ref_n = children(comp, "ref")
            val_n = children(comp, "value")
            fp_n = children(comp, "footprint")
            ds_n = children(comp, "datasheet")
            ref = value(ref_n[0][1]) if ref_n else ""
            val = value(val_n[0][1]) if val_n else ""
            fp = value(fp_n[0][1]) if fp_n else ""
            ds = value(ds_n[0][1]) if ds_n else ""
            props = {}
            for pr in children(comp, "property"):
                nm = children(pr, "name")
                vl = children(pr, "value")
                if nm and vl:
                    props[value(nm[0][1])] = value(vl[0][1])
            mpn = props.get("MPN", "")
            comp_count += 1

            if not fp:
                bom_violations.append(f"{ref}: missing Footprint")
            elif not _footprint_exists(fp, fp_dir):
                bom_violations.append(f"{ref}: footprint not found on disk ({fp})")
            if not mpn:
                bom_violations.append(f"{ref}: missing MPN")
            if not ds or ds == "~":
                bom_violations.append(f"{ref}: missing Datasheet")

            # Passive size check
            m = _PASSIVE_SIZE_RE.search(fp)
            if m:
                sz = m.group(1)
                if sz in _SIZE_ORDER and _SIZE_ORDER.index(sz) < min_idx:
                    if not (sz == "0402" and val.upper() in allow_0402):
                        bom_violations.append(f"{ref} ({val}): passive footprint {fp} smaller than {min_passive}")

            # Forbidden package check
            fp_up = fp.upper()
            if ref not in allowed_refs:
                for bad in forbid:
                    if bad in fp_up:
                        bom_violations.append(f"{ref}: forbidden package type {bad} in {fp}")

    return {
        "sch_path": str(p),
        "erc_pass": len(violations) == 0,
        "bom_pass": len(bom_violations) == 0,
        "pass": len(violations) == 0 and len(bom_violations) == 0,
        "sheet_count": len(erc_data.get("sheets", [])),
        "component_count": comp_count,
        "erc_violation_count": len(violations),
        "erc_by_rule": by_rule,
        "erc_violations": violations[:50],
        "bom_violation_count": len(bom_violations),
        "bom_violations": bom_violations[:50],
    }


def _net_partition(net_text: str, ignore_ref_prefixes: tuple[str, ...] = ("TP",)) -> set[frozenset[str]]:
    if "(nets" not in net_text:
        return set()
    data = net_text.split("(nets", 1)[1]
    groups: set[frozenset[str]] = set()
    for chunk in re.split(r"\(net\s+\(code ", data)[1:]:
        nodes = frozenset(
            f"{r}.{p}"
            for r, p in re.findall(r'\(node\s+\(ref "([^"]+)"\)\s+\(pin "([^"]+)"', chunk)
            if not any(r.startswith(pfx) for pfx in ignore_ref_prefixes)
        )
        if nodes:
            groups.add(nodes)
    return groups


def diff_netlists(
    baseline_path: str | Path,
    current_path: str | Path,
    ignore_tp: bool = True,
) -> dict[str, Any]:
    """Compare two `.net` files (or `.kicad_sch` files, auto-exported via `kicad-cli`) for exact pin-set equivalence."""
    def _load_net_text(path: Path) -> str:
        if path.suffix.lower() == ".kicad_sch":
            with stage_kicad_project(path) as (staged_sch, stage_dir):
                nf = stage_dir / "export.net"
                run_kicad_cli(["sch", "export", "netlist", "-o", str(nf), str(staged_sch)], cwd=stage_dir)
                return nf.read_text(encoding="utf-8")
        return path.read_text(encoding="utf-8")

    b_path = Path(baseline_path).resolve()
    c_path = Path(current_path).resolve()
    pfx = ("TP",) if ignore_tp else ()
    g_base = _net_partition(_load_net_text(b_path), ignore_ref_prefixes=pfx)
    g_curr = _net_partition(_load_net_text(c_path), ignore_ref_prefixes=pfx)
    only_base = sorted([sorted(s) for s in (g_base - g_curr)])
    only_curr = sorted([sorted(s) for s in (g_curr - g_base)])
    return {
        "baseline": str(b_path),
        "current": str(c_path),
        "baseline_net_count": len(g_base),
        "current_net_count": len(g_curr),
        "zero_electrical_drift": len(only_base) == 0 and len(only_curr) == 0,
        "only_in_baseline": only_base[:25],
        "only_in_current": only_curr[:25],
    }


def render_sheet_crop(
    sch_path: str | Path,
    page: int = 1,
    dpi: int = 150,
    crop_bbox_mm: list[float] | None = None,
    focus_refs: list[str] | None = None,
    margin_mm: float = 15.0,
    out_png: str | Path | None = None,
) -> dict[str, Any]:
    """Export PDF via `kicad-cli` (staged in `%TEMP%`) and render full page or cropped region to PNG."""
    p = Path(sch_path).resolve()
    if focus_refs and crop_bbox_mm is None:
        g = _extract_sheet_geometry(p)
        xs, ys = [], []
        for r in focus_refs:
            sym = g["symbols"].get(r)
            if sym:
                if sym["bbox"]:
                    xs.extend([sym["bbox"][0], sym["bbox"][2]])
                    ys.extend([sym["bbox"][1], sym["bbox"][3]])
                else:
                    xs.append(sym["pos"][0])
                    ys.append(sym["pos"][1])
        if xs and ys:
            crop_bbox_mm = [
                max(0.0, min(xs) - margin_mm),
                max(0.0, min(ys) - margin_mm),
                max(xs) + margin_mm,
                max(ys) + margin_mm,
            ]

    with stage_kicad_project(p) as (staged_sch, stage_dir):
        pdf_path = stage_dir / "render.pdf"
        run_kicad_cli(["sch", "export", "pdf", "-o", str(pdf_path), str(staged_sch)], cwd=stage_dir)
        doc = fitz.open(pdf_path)
        total_pages = len(doc)
        if page < 1 or page > total_pages:
            doc.close()
            raise ValueError(f"Page {page} out of range (1..{total_pages})")
        pg = doc[page - 1]

        clip = None
        if crop_bbox_mm is not None and len(crop_bbox_mm) == 4:
            # Convert mm to PDF points (1 inch = 25.4 mm = 72 pt)
            mm2pt = 72.0 / 25.4
            clip = fitz.Rect(
                crop_bbox_mm[0] * mm2pt,
                crop_bbox_mm[1] * mm2pt,
                crop_bbox_mm[2] * mm2pt,
                crop_bbox_mm[3] * mm2pt,
            )

        pix = pg.get_pixmap(dpi=dpi, clip=clip)
        if out_png is None:
            tmp_dir = Path(os.environ.get("KICAD_MCP_TEMP_DIR", tempfile.gettempdir())) / "kicad_sch_author_renders"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            out_path = tmp_dir / f"{p.stem}_p{page}.png"
        else:
            out_path = Path(out_png).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out_path))
        w_px, h_px = pix.width, pix.height
        doc.close()

    return {
        "sch_path": str(p),
        "out_png": str(out_path),
        "page": page,
        "total_pages": total_pages,
        "dpi": dpi,
        "crop_bbox_mm": crop_bbox_mm,
        "width_px": w_px,
        "height_px": h_px,
    }

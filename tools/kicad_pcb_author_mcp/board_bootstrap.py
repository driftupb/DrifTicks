"""Stage 0 (From-Scratch): Headless Schematic-to-PCB Bootstrapper & Declarative Mechanical Placer.

Builds a brand-new KiCad 10 `.kicad_pcb` directly from a `.kicad_sch` schematic with ZERO
manual KiCad GUI import:
1. Exports the live schematic netlist via `kicad-cli` (staged in `%TEMP%`, zero `.lck` files).
2. Resolves every `Lib:Footprint` against project `fp-lib-table` (`${KIPRJMOD}` expanded)
   and KiCad 10 built-in footprint libraries, loading exact `.kicad_mod` pads/courtyards via `pcbnew`.
3. Generates `Edge.Cuts` (rectangular or rounded-corner outline via `SHAPE_T_SEGMENT` + `SHAPE_T_ARC`).
4. Declaratively places & locks:
   - Corner mounting holes (`corner_mounting_holes`)
   - Edge-assigned connectors (`edge_connectors`, e.g., BNCs on South edge, all other connectors on North edge)
5. Applies the mandated 4-layer stackup preset (`JLCPCB_4L_JLC3313_1oz`: L1=Sig/Power,
   L2=`In1.Cu` GND, L3=`In2.Cu` `+3V3`, L4=Sig) and `.kicad_dru` DRC rules.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

MM_TO_NM = 1_000_000


def _nm(mm: float) -> int:
    return int(round(float(mm) * MM_TO_NM))


def _ref_prefix(ref: str) -> str:
    m = re.match(r"^([A-Za-z_]+)", ref or "")
    return m.group(1).upper() if m else ""


def _natural_key(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", ref or "")
    if m:
        return (m.group(1), int(m.group(2)), m.group(3))
    return (ref or "", 0, "")


# ---------------------------------------------------------------------------
# Subprocess Worker (executed by KiCad 10's bundled python.exe)
# ---------------------------------------------------------------------------
def _draw_rounded_edge_cuts(
    board: Any,
    x0: float,
    y0: float,
    w: float,
    h: float,
    r: float,
    stroke_mm: float = 0.15,
) -> None:
    import pcbnew

    x1 = x0 + w
    y1 = y0 + h
    r = max(0.0, min(r, 0.45 * min(w, h)))
    lid = pcbnew.Edge_Cuts
    sw = _nm(stroke_mm)

    def _add_seg(ax: float, ay: float, bx: float, by: float) -> None:
        if math.hypot(bx - ax, by - ay) < 1e-4:
            return
        seg = pcbnew.PCB_SHAPE(board)
        seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
        seg.SetLayer(lid)
        seg.SetStart(pcbnew.VECTOR2I(_nm(ax), _nm(ay)))
        seg.SetEnd(pcbnew.VECTOR2I(_nm(bx), _nm(by)))
        seg.SetWidth(sw)
        board.Add(seg)

    def _add_arc(sx: float, sy: float, mx: float, my: float, ex: float, ey: float) -> None:
        arc = pcbnew.PCB_SHAPE(board)
        arc.SetShape(pcbnew.SHAPE_T_ARC)
        arc.SetLayer(lid)
        arc.SetArcGeometry(
            pcbnew.VECTOR2I(_nm(sx), _nm(sy)),
            pcbnew.VECTOR2I(_nm(mx), _nm(my)),
            pcbnew.VECTOR2I(_nm(ex), _nm(ey)),
        )
        arc.SetWidth(sw)
        board.Add(arc)

    if r < 1e-3:
        _add_seg(x0, y0, x1, y0)
        _add_seg(x1, y0, x1, y1)
        _add_seg(x1, y1, x0, y1)
        _add_seg(x0, y1, x0, y0)
        return

    # 4 straight sides
    _add_seg(x0 + r, y0, x1 - r, y0)  # Top (North)
    _add_seg(x1, y0 + r, x1, y1 - r)  # Right (East)
    _add_seg(x1 - r, y1, x0 + r, y1)  # Bottom (South)
    _add_seg(x0, y1 - r, x0, y0 + r)  # Left (West)

    # 4 circular corner arcs (midpoint at 45 deg on circle of radius r)
    d = r * (1.0 - math.sqrt(0.5))
    # Top-Left (NW)
    _add_arc(x0, y0 + r, x0 + d, y0 + d, x0 + r, y0)
    # Top-Right (NE)
    _add_arc(x1 - r, y0, x1 - d, y0 + d, x1, y0 + r)
    # Bottom-Right (SE)
    _add_arc(x1, y1 - r, x1 - d, y1 - d, x1 - r, y1)
    # Bottom-Left (SW)
    _add_arc(x0 + r, y1, x0 + d, y1 - d, x0, y1 - r)


def _worker_build_board(spec_path: str) -> dict[str, Any]:
    import pcbnew

    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    out_pcb = spec["output_pcb"]
    Path(out_pcb).parent.mkdir(parents=True, exist_ok=True)

    board = pcbnew.NewBoard(out_pcb)
    board.SetCopperLayerCount(int(spec.get("copper_layers", 4)))

    # Draw rounded or rectangular Edge.Cuts
    ox = float(spec.get("origin_x_mm", 50.0))
    oy = float(spec.get("origin_y_mm", 50.0))
    bw = float(spec.get("width_mm", 100.0))
    bh = float(spec.get("height_mm", 100.0))
    cr = float(spec.get("corner_radius_mm", 3.0))
    _draw_rounded_edge_cuts(board, ox, oy, bw, bh, cr)

    # Register all nets
    net_objs: dict[str, Any] = {}
    for net_name in spec.get("nets", []):
        if not net_name or net_name in net_objs:
            continue
        ni = pcbnew.NETINFO_ITEM(board, net_name)
        board.Add(ni)
        net_objs[net_name] = ni

    # Load all footprints from resolved `.pretty` directories
    loaded_count = 0
    missing_fps: list[dict[str, str]] = []
    fp_objs: dict[str, Any] = {}

    for comp in spec.get("components", []):
        ref = comp["ref"]
        pretty_dir = comp.get("pretty_dir")
        fp_name = comp.get("fp_name")
        if not pretty_dir or not fp_name:
            missing_fps.append({"ref": ref, "footprint": comp.get("footprint", "")})
            continue
        try:
            fp = pcbnew.FootprintLoad(pretty_dir, fp_name)
        except Exception:
            fp = None
        if fp is None:
            missing_fps.append({"ref": ref, "footprint": comp.get("footprint", "")})
            continue

        fp.SetFPIDAsString(comp["footprint"])
        fp.SetReference(ref)
        if comp.get("path"):
            fp.SetPath(pcbnew.KIID_PATH(comp["path"]))
        fp.SetSheetname(comp.get("sheet_name", ""))
        fp.SetExcludedFromBOM(comp["exclude_from_bom"])
        fp.SetDNP(comp.get("dnp", False))
        for name, value in comp.get("fields", {}).items():
            fp.SetField(name, value)
            field = fp.GetField(name)
            if field:
                field.SetVisible(False)
        fp.SetValue(comp.get("value", ""))
        if comp.get("sheet_file") and hasattr(fp, "SetSheetfile"):
            try:
                fp.SetSheetfile(comp["sheet_file"])
            except Exception:
                pass
        board.Add(fp)

        # Assign pad nets
        pin_nets = comp.get("pin_nets", {})
        for pad in fp.Pads():
            pnum = str(pad.GetNumber() or "")
            nname = pin_nets.get(pnum)
            if nname and nname in net_objs:
                pad.SetNet(net_objs[nname])

        fp.SetPosition(pcbnew.VECTOR2I(_nm(comp["x"]), _nm(comp["y"])))
        fp.SetOrientationDegrees(float(comp.get("rot_deg", 0.0)))
        fp.SetLocked(bool(comp.get("locked", False)))
        fp_objs[ref] = fp
        loaded_count += 1

    # -----------------------------------------------------------------------
    # Geometry-Aware Edge-Connector Auto-Alignment, Pad Containment & Spacing
    # -----------------------------------------------------------------------
    # Uses the ACTUAL loaded pcbnew pads & courtyard bboxes so:
    # 1. Every edge connector's mating face points outward (auto-inferred from
    #    signal-pad-to-body vector unless `rot_deg` is explicitly forced).
    # 2. 100% of copper/PTH/NPTH pads stay strictly INSIDE Edge.Cuts (>= pad_edge_clearance_mm).
    # 3. Connectors are spaced along their edge with ZERO overlap against each other or corner MHs.
    edge_placed_actual: list[dict[str, Any]] = []
    mh_keepout_r = 4.0  # M3 screw head + washer keepout radius (mm)
    mh_coords = [
        (fp_objs[r].GetPosition().x * 1e-6, fp_objs[r].GetPosition().y * 1e-6)
        for r in spec.get("mounting_hole_refs", [])
        if r in fp_objs
    ]

    def _fp_pad_and_body_bboxes_mm(fp: Any) -> tuple[list[float], list[float]]:
        """Return `(pad_bbox_mm, body_bbox_mm)` at fp's current pose."""
        bb_body = fp.GetBoundingBox(False, False)
        body = [
            bb_body.GetLeft() * 1e-6,
            bb_body.GetTop() * 1e-6,
            bb_body.GetRight() * 1e-6,
            bb_body.GetBottom() * 1e-6,
        ]
        px0, py0, px1, py1 = 1e9, 1e9, -1e9, -1e9
        for p in fp.Pads():
            ppos = p.GetPosition()
            psz = p.GetSize()
            dr = p.GetDrillSize()
            hw = 0.5 * max(psz.x, dr.x) * 1e-6
            hh = 0.5 * max(psz.y, dr.y) * 1e-6
            px, py = ppos.x * 1e-6, ppos.y * 1e-6
            px0 = min(px0, px - hw)
            py0 = min(py0, py - hh)
            px1 = max(px1, px + hw)
            py1 = max(py1, py + hh)
        if px0 > px1:
            return (body, body)
        return ([px0, py0, px1, py1], body)

    def _infer_mating_rotation(fp: Any, edge: str) -> float:
        """Infer `rot_deg in {0, 90, 180, 270}` so the connector's mating/shroud side faces outward."""
        # Outward unit normal in KiCad screen coords (X right, Y down)
        target_vec = {"N": (0.0, -1.0), "S": (0.0, 1.0), "E": (1.0, 0.0), "W": (-1.0, 0.0)}.get(edge, (0.0, -1.0))
        # Inspect at rot=0 around origin: signal/THT pads cluster on the PCB-inward side,
        # while the mating shroud/barrel extends toward the outward mating side!
        fp.SetPosition(pcbnew.VECTOR2I(0, 0))
        fp.SetOrientationDegrees(0.0)
        pad_bb, body_bb = _fp_pad_and_body_bboxes_mm(fp)
        # Measure how far the body protrudes beyond the pads on each of the 4 sides
        protrusions = {
            (0.0, -1.0): pad_bb[1] - body_bb[1],  # North protrusion
            (0.0, 1.0): body_bb[3] - pad_bb[3],   # South protrusion
            (1.0, 0.0): body_bb[2] - pad_bb[2],   # East protrusion
            (-1.0, 0.0): pad_bb[0] - body_bb[0],  # West protrusion
        }
        best_local_dir, best_prot = max(protrusions.items(), key=lambda kv: kv[1])
        if best_prot < 0.3:
            # Fallback: body center relative to pad center
            pcx = 0.5 * (pad_bb[0] + pad_bb[2])
            pcy = 0.5 * (pad_bb[1] + pad_bb[3])
            bcx = 0.5 * (body_bb[0] + body_bb[2])
            bcy = 0.5 * (body_bb[1] + body_bb[3])
            vx, vy = bcx - pcx, bcy - pcy
            if abs(vx) >= abs(vy):
                best_local_dir = (1.0 if vx >= 0 else -1.0, 0.0)
            else:
                best_local_dir = (0.0, 1.0 if vy >= 0 else -1.0)

        # Find rot in {0, 90, 180, 270} mapping best_local_dir -> target_vec
        # KiCad forward rotation: (lx, ly) -> (lx*c + ly*s, -lx*s + ly*c)
        for rot in (0.0, 90.0, 180.0, 270.0):
            rad = math.radians(rot)
            rx = best_local_dir[0] * math.cos(rad) + best_local_dir[1] * math.sin(rad)
            ry = -best_local_dir[0] * math.sin(rad) + best_local_dir[1] * math.cos(rad)
            if rx * target_vec[0] + ry * target_vec[1] > 0.9:
                return rot
        return {"N": 180.0, "S": 0.0, "E": 90.0, "W": 270.0}.get(edge, 0.0)

    for grp in spec.get("edge_connector_groups", []):
        edge = grp["edge"]
        refs = [r for r in grp["refs"] if r in fp_objs]
        if not refs:
            continue
        pad_edge_clr = float(grp.get("pad_edge_clearance_mm", 0.6))
        forced_rot = grp.get("rot_deg")  # None -> auto-infer per footprint!
        desired_overhang = float(grp.get("overhang_mm", 0.5))

        # 1. Determine rotation & span along edge for each connector
        items = []
        for ref in refs:
            fp = fp_objs[ref]
            # Per-ref explicit override or auto-infer from actual geometry
            rot = float(forced_rot) if forced_rot is not None else _infer_mating_rotation(fp, edge)
            fp.SetPosition(pcbnew.VECTOR2I(0, 0))
            fp.SetOrientationDegrees(rot)
            pbb, bbb = _fp_pad_and_body_bboxes_mm(fp)
            # Span along the edge axis (X for N/S, Y for E/W)
            span = (bbb[2] - bbb[0]) if edge in ("N", "S") else (bbb[3] - bbb[1])
            items.append((ref, fp, rot, pbb, bbb, max(span, 2.0)))

        # 2. Compute usable span along edge clearing corner mounting holes + M3 keepout
        corner_margin = max(float(spec.get("corner_radius_mm", 4.0)) + 5.0, 9.5)
        if edge in ("N", "S"):
            s_lo, s_hi = ox + corner_margin, ox + bw - corner_margin
        else:
            s_lo, s_hi = oy + corner_margin, oy + bh - corner_margin

        total_span = sum(it[5] for it in items)
        avail = max(1.0, s_hi - s_lo)
        gap = max(1.5, (avail - total_span) / (len(items) + 1))
        cursor = s_lo + max(0.0, 0.5 * (avail - (total_span + gap * (len(items) - 1))))

        for ref, fp, rot, pbb, bbb, span in items:
            # Center along edge axis so body sits cleanly in its allocated slot [cursor, cursor + span]
            if edge in ("N", "S"):
                body_mid_off = 0.5 * (bbb[0] + bbb[2])
                cx = cursor + 0.5 * span - body_mid_off
                # Depth axis (Y): place mating face flush (+ desired_overhang outside Edge.Cuts),
                # THEN strictly clamp so 100% of pads remain >= pad_edge_clr inside Edge.Cuts!
                if edge == "N":
                    cy_flush = (oy - desired_overhang) - bbb[1]
                    cy_min_pads = (oy + pad_edge_clr) - pbb[1]
                    cy = max(cy_flush, cy_min_pads)
                else:  # S
                    cy_flush = (oy + bh + desired_overhang) - bbb[3]
                    cy_max_pads = (oy + bh - pad_edge_clr) - pbb[3]
                    cy = min(cy_flush, cy_max_pads)
            else:
                body_mid_off = 0.5 * (bbb[1] + bbb[3])
                cy = cursor + 0.5 * span - body_mid_off
                if edge == "W":
                    cx_flush = (ox - desired_overhang) - bbb[0]
                    cx_min_pads = (ox + pad_edge_clr) - pbb[0]
                    cx = max(cx_flush, cx_min_pads)
                else:  # E
                    cx_flush = (ox + bw + desired_overhang) - bbb[2]
                    cx_max_pads = (ox + bw - pad_edge_clr) - pbb[2]
                    cx = min(cx_flush, cx_max_pads)

            fp.SetPosition(pcbnew.VECTOR2I(_nm(cx), _nm(cy)))
            fp.SetOrientationDegrees(rot)
            fp.SetLocked(True)
            cursor += span + gap
            edge_placed_actual.append(
                {"ref": ref, "value": fp.GetValue() or "", "edge": edge, "x": round(cx, 3), "y": round(cy, 3), "rot_deg": rot}
            )

    pcbnew.SaveBoard(out_pcb, board)
    return {
        "ok": True,
        "output_pcb": str(Path(out_pcb).resolve()),
        "loaded_footprints": loaded_count,
        "missing_footprints": missing_fps,
        "net_count": len(net_objs),
        "board_bbox_mm": [ox, oy, ox + bw, oy + bh],
        "edge_connectors_placed": edge_placed_actual,
    }


# ---------------------------------------------------------------------------
# Host-Side Library Resolver & Declarative Mechanical Placement Engine
# ---------------------------------------------------------------------------
def _parse_fp_lib_table(project_dir: Path) -> dict[str, Path]:
    """Parse project `fp-lib-table` (resolving `${KIPRJMOD}`) + KiCad 10 built-in footprints."""
    from tools.kicad_common.sexp import children, get_val, parse_unquoted

    libs: dict[str, Path] = {}

    # 1. KiCad 10 built-in footprints
    builtin_root = Path(
        os.environ.get("KICAD10_FOOTPRINT_DIR")
        or r"C:\Program Files\KiCad\10.0\share\kicad\footprints"
    )
    if builtin_root.is_dir():
        for pdir in builtin_root.glob("*.pretty"):
            libs[pdir.stem] = pdir

    # 2. Project fp-lib-table (overrides built-ins if same nickname)
    tbl_path = project_dir / "fp-lib-table"
    if tbl_path.is_file():
        tree = parse_unquoted(tbl_path.read_text(encoding="utf-8", errors="replace"))
        for lib_node in children(tree, "lib"):
            name = get_val(lib_node, "name")
            uri = get_val(lib_node, "uri")
            if not name or not uri:
                continue
            resolved_uri = (
                uri.replace("${KIPRJMOD}", project_dir.resolve().as_posix())
                .replace("${KICAD10_FOOTPRINT_DIR}", builtin_root.as_posix())
                .replace("${KICAD9_FOOTPRINT_DIR}", builtin_root.as_posix())
                .replace("${KICAD8_FOOTPRINT_DIR}", builtin_root.as_posix())
            )
            p = Path(resolved_uri).expanduser()
            if p.is_dir():
                libs[name] = p.resolve()
    return libs


def _resolve_footprint(fp_str: str, lib_map: dict[str, Path]) -> tuple[str | None, str | None]:
    if not fp_str or ":" not in fp_str:
        return (None, None)
    lib_name, fp_name = fp_str.split(":", 1)
    pdir = lib_map.get(lib_name)
    if pdir and (pdir / f"{fp_name}.kicad_mod").is_file():
        return (str(pdir), fp_name)
    # Fallback scan if library nickname differs
    for _, cand_dir in lib_map.items():
        if (cand_dir / f"{fp_name}.kicad_mod").is_file():
            return (str(cand_dir), fp_name)
    return (None, None)


def _export_sch_netlist_struct(sch_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Export live `.net` from `.kicad_sch` via staged `kicad-cli` and parse components + nets."""
    from tools.kicad_common.kicad_env import run_kicad_cli, stage_kicad_project
    from tools.kicad_common.sexp import children, find_child, get_val, parse_unquoted

    with stage_kicad_project(sch_path) as (staged_sch, stage_dir):
        net_file = stage_dir / "bootstrap.net"
        run_kicad_cli(["sch", "export", "netlist", "--output", str(net_file), str(staged_sch)])
        tree = parse_unquoted(net_file.read_text(encoding="utf-8", errors="replace"))

    comps_node = find_child(tree, "components")
    nets_node = find_child(tree, "nets")

    comps: dict[str, dict[str, Any]] = {}
    if comps_node:
        for c in children(comps_node, "comp"):
            ref = get_val(c, "ref") or ""
            if not ref:
                continue
            val = get_val(c, "value") or ""
            fp = get_val(c, "footprint") or ""
            sheet_file = ""
            for prop in children(c, "property"):
                if get_val(prop, "name") == "Sheetfile":
                    sheet_file = get_val(prop, "value") or ""
            props = {get_val(x, "name"): get_val(x, "value") or "" for x in children(c, "property")}
            props["Datasheet"] = get_val(c, "datasheet") or ""
            props["Description"] = get_val(c, "description") or ""
            chain = find_child(c, "sheetpath")
            parent = (get_val(chain, "tstamps") or "/") if chain else "/"
            uid = get_val(c, "tstamps")
            comps[ref] = {
                "path": parent.rstrip("/") + "/" + uid if uid else "",
                "sheet_name": props.get("Sheetname", ""),
                "dnp": "dnp" in props,
                "exclude_from_bom": "exclude_from_bom" in props,
                "fields": {k:v for k,v in props.items() if k and v and not k.startswith("ki_")
                           and k not in ("Sheetname", "Sheetfile", "dnp", "exclude_from_bom", "exclude_from_board")},
                "ref": ref,
                "value": val,
                "footprint": fp,
                "sheet_file": sheet_file,
                "pin_nets": {},
            }

    all_nets: set[str] = set()
    if nets_node:
        for n in children(nets_node, "net"):
            nname = get_val(n, "name") or ""
            if nname:
                all_nets.add(nname)
            for nd in children(n, "node"):
                ref = get_val(nd, "ref") or ""
                pin = get_val(nd, "pin") or ""
                if ref in comps and nname:
                    comps[ref]["pin_nets"][pin] = nname

    return (sorted(comps.values(), key=lambda c: _natural_key(c["ref"])), sorted(all_nets))


def bootstrap_board_from_schematic(
    sch_path: str | Path,
    output_pcb: str | Path,
    *,
    width_mm: float = 100.0,
    height_mm: float = 100.0,
    corner_radius_mm: float = 4.0,
    origin_x_mm: float = 50.0,
    origin_y_mm: float = 50.0,
    stackup_preset: str = "JLCPCB_4L_JLC3313_1oz",
    corner_mounting_holes: dict[str, Any] | None = None,
    edge_connectors: list[dict[str, Any]] | None = None,
    locked_placements: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Create a brand-new KiCad 10 `.kicad_pcb` directly from a `.kicad_sch` schematic,
    generate a rounded-corner `Edge.Cuts`, apply the mandated 4L stackup/DRC preset,
    and declaratively place & lock corner mounting holes and edge connectors.

    Example `corner_mounting_holes`:
        `{"inset_mm": 4.0, "match_prefix": "H"}` (or explicit `{"refs": ["H1","H2","H3","H4"], "inset_mm": 4.0}`)
    Example `edge_connectors`:
        `[
            {"edge": "S", "match_value_contains": ["BNC"], "inset_mm": 0.0, "rot_deg": 0},
            {"edge": "N", "match_other_connectors": True, "inset_mm": 6.0, "rot_deg": 180}
        ]`
    """
    from tools.kicad_common.kicad_env import find_kicad_python

    from .pcbnew_ops import check_no_kicad_lock, get_author_scratch_dir
    from .rules import apply_stackup_and_drc_preset

    sch = Path(sch_path).expanduser().resolve()
    if not sch.is_file():
        raise FileNotFoundError(f"Schematic not found: {sch}")
    out = Path(output_pcb).expanduser().resolve()
    check_no_kicad_lock(out, force=force)

    out.parent.mkdir(parents=True, exist_ok=True)
    src_pro = sch.with_suffix(".kicad_pro")
    dst_pro = out.with_suffix(".kicad_pro")
    inherit_project = src_pro.is_file() and not dst_pro.exists()
    comps, nets = _export_sch_netlist_struct(sch)
    lib_map = _parse_fp_lib_table(sch.parent)

    for c in comps:
        pdir, fp_name = _resolve_footprint(c["footprint"], lib_map)
        c["pretty_dir"] = pdir
        c["fp_name"] = fp_name
        c["x"] = origin_x_mm + width_mm * 0.5
        c["y"] = origin_y_mm + height_mm * 0.5
        c["rot_deg"] = 0.0
        c["locked"] = False

    comp_by_ref = {c["ref"]: c for c in comps}
    assigned_refs: set[str] = set()

    # 1. Explicit locked placements (if any)
    for lp in locked_placements or []:
        ref = lp["ref"]
        if ref in comp_by_ref:
            comp_by_ref[ref]["x"] = float(lp["x"])
            comp_by_ref[ref]["y"] = float(lp["y"])
            comp_by_ref[ref]["rot_deg"] = float(lp.get("rot_deg", 0.0))
            comp_by_ref[ref]["locked"] = True
            assigned_refs.add(ref)

    # 2. Corner mounting holes (4 symmetric corners inside rounded Edge.Cuts)
    mh_placed: list[str] = []
    if corner_mounting_holes is not None:
        inset = float(corner_mounting_holes.get("inset_mm", max(4.0, corner_radius_mm)))
        if corner_mounting_holes.get("refs"):
            mh_refs = [r for r in corner_mounting_holes["refs"] if r in comp_by_ref]
        else:
            pref = str(corner_mounting_holes.get("match_prefix", "H")).upper()
            mh_refs = [c["ref"] for c in comps if _ref_prefix(c["ref"]) == pref and c["ref"] not in assigned_refs]
        corners = [
            (origin_x_mm + inset, origin_y_mm + inset),
            (origin_x_mm + width_mm - inset, origin_y_mm + inset),
            (origin_x_mm + width_mm - inset, origin_y_mm + height_mm - inset),
            (origin_x_mm + inset, origin_y_mm + height_mm - inset),
        ]
        for ref, (cx, cy) in zip(mh_refs[:4], corners):
            comp_by_ref[ref]["x"] = round(cx, 3)
            comp_by_ref[ref]["y"] = round(cy, 3)
            comp_by_ref[ref]["rot_deg"] = 0.0
            comp_by_ref[ref]["locked"] = True
            assigned_refs.add(ref)
            mh_placed.append(ref)

    # 3. Declarative edge connectors (resolved in KiCad worker using exact pad & body geometry!)
    edge_connector_groups: list[dict[str, Any]] = []
    ordered_rules = sorted(
        list(edge_connectors or []),
        key=lambda r: 1 if r.get("match_other_connectors") else 0,
    )
    for rule in ordered_rules:
        edge = str(rule.get("edge", "N")).upper()
        if rule.get("refs"):
            matched = [r for r in rule["refs"] if r in comp_by_ref and r not in assigned_refs]
        elif rule.get("match_value_contains"):
            toks = [t.upper() for t in rule["match_value_contains"]]
            matched = [
                c["ref"]
                for c in comps
                if c["ref"] not in assigned_refs
                and _ref_prefix(c["ref"]) in ("J", "P")
                and any(t in (c["value"] + " " + c["footprint"]).upper() for t in toks)
            ]
        elif rule.get("match_other_connectors"):
            matched = [
                c["ref"]
                for c in comps
                if c["ref"] not in assigned_refs and _ref_prefix(c["ref"]) in ("J", "P")
            ]
        else:
            matched = []

        if not matched:
            continue
        for ref in matched:
            assigned_refs.add(ref)
        edge_connector_groups.append(
            {
                "edge": edge,
                "refs": matched,
                "rot_deg": rule.get("rot_deg"),  # None -> auto-infer per connector from pad-to-body vector!
                "overhang_mm": float(rule.get("overhang_mm", 0.5)),
                "pad_edge_clearance_mm": float(rule.get("pad_edge_clearance_mm", 0.6)),
            }
        )

    # 4. Place all remaining unassigned footprints on a clean non-overlapping staging grid
    #    inside the board interior (Stage 2 & Stage 3 will place every IC & passive from scratch!)
    unassigned = [c for c in comps if c["ref"] not in assigned_refs and c["pretty_dir"]]
    cols = max(1, int(math.ceil(math.sqrt(len(unassigned)))))
    gx0 = origin_x_mm + 12.0
    gy0 = origin_y_mm + 16.0
    step_x = max(4.0, (width_mm - 24.0) / max(1, cols))
    step_y = max(4.0, (height_mm - 32.0) / max(1, math.ceil(len(unassigned) / cols)))
    for idx, c in enumerate(unassigned):
        r_i = idx // cols
        c_i = idx % cols
        c["x"] = round(gx0 + c_i * step_x, 3)
        c["y"] = round(gy0 + r_i * step_y, 3)

    # 5. Invoke KiCad 10 bundled Python worker to build the brand-new .kicad_pcb
    kicad_py = find_kicad_python()
    if not kicad_py:
        raise RuntimeError("KiCad 10 bundled Python (`pcbnew`) not found.")

    spec_payload = {
        "output_pcb": str(out),
        "copper_layers": 4 if "4L" in stackup_preset else 2,
        "origin_x_mm": origin_x_mm,
        "origin_y_mm": origin_y_mm,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "corner_radius_mm": corner_radius_mm,
        "nets": nets,
        "components": comps,
        "mounting_hole_refs": mh_placed,
        "edge_connector_groups": edge_connector_groups,
    }
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        prefix="pcb_boot_",
        dir=str(get_author_scratch_dir("specs")),
        encoding="utf-8",
        delete=False,
    ) as tf:
        json.dump(spec_payload, tf)
        spec_file = Path(tf.name)

    try:
        proc = subprocess.run(
            [kicad_py, str(Path(__file__).resolve()), str(spec_file)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"board_bootstrap worker failed: {(proc.stderr or proc.stdout).strip()}")
        build_res = json.loads(proc.stdout)
    finally:
        spec_file.unlink(missing_ok=True)

    # Copy matching .kicad_pro from schematic if present so netclasses carry over
    src_pro = sch.with_suffix(".kicad_pro")
    dst_pro = out.with_suffix(".kicad_pro")
    if inherit_project:
        shutil.copy2(src_pro, dst_pro)

    # 6. Apply mandated 4L JLC3313 stackup + DRC rules
    st_res = apply_stackup_and_drc_preset(out, preset=stackup_preset, output_pcb=out, force=force)

    # New designs must not inherit stale per-item DRC exemptions or disabled
    # clearance from a layout with unrelated item UUIDs. Leave source projects alone.
    inherited_ignores = []
    removed_exclusions = 0
    if inherit_project:
        project = json.loads(dst_pro.read_text(encoding="utf-8"))
        settings = project["board"]["design_settings"]
        severity = settings.setdefault("rule_severities", {})
        inherited_ignores = sorted(k for k, v in severity.items() if v == "ignore")
        for key in ("clearance", "hole_clearance", "shorting_items", "courtyards_overlap",
                    "copper_edge_clearance", "solder_mask_bridge", "unconnected_items"):
            severity[key] = "error"
        severity["silk_over_copper"] = "warning"
        removed_exclusions = len(settings.get("drc_exclusions", []))
        settings["drc_exclusions"] = []
        dst_pro.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": not build_res["missing_footprints"],
        "schematic": str(sch),
        "source_ignored_checks": inherited_ignores,
        "removed_exclusion_count": removed_exclusions,
        "output_pcb": str(out),
        "board_size_mm": [width_mm, height_mm],
        "corner_radius_mm": corner_radius_mm,
        "stackup_preset": stackup_preset,
        "mandated_4l_layers": {
            "L1_F.Cu": "Sig/Power",
            "L2_In1.Cu": "GND",
            "L3_In2.Cu": "+3V3",
            "L4_B.Cu": "Sig",
        },
        "loaded_footprints": build_res["loaded_footprints"],
        "missing_footprints": build_res["missing_footprints"],
        "net_count": build_res["net_count"],
        "mounting_holes_placed": mh_placed,
        "edge_connectors_placed": build_res.get("edge_connectors_placed", []),
        "reference_impedances": st_res.get("reference_impedances", {}),
    }


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: board_bootstrap.py <spec.json>\n")
        sys.exit(2)
    res = _worker_build_board(sys.argv[1])
    sys.stdout.write(json.dumps(res, separators=(",", ":")))


if __name__ == "__main__":
    main()

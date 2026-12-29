"""Stage 6: Deterministic Reference Designator (RefDes) & Callout-Arrow Placement.

Formulates silkscreen labeling as a Point-Feature Label Placement (PFLP) problem:
1. Extracts hard silkscreen keepouts: all exposed copper pads (solder-mask openings),
   vias, board edges (`Edge.Cuts`), and visible RefDes text of any unmoved footprints.
2. Searches multiple adjacent rings (`gap = 0.28, 0.55, 0.85, 1.15 mm`) across all 8 compass
   directions and `{0, 90}` orientations BEFORE ever resorting to callout arrows, heavily
   preferring clean adjacent labels over arrows.
3. Solves pairwise non-overlapping slot selection via OR-Tools CP-SAT (`AddAtMostOne`).
4. Only when a component has zero valid adjacent slots, searches open silkscreen pockets
   and strictly verifies that EVERY segment of the leader line + chevron arrowhead is
   100% free of exposed pad/solder-mask openings, vias, and other RefDes boxes.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

from ortools.sat.python import cp_model

from .clustering import _natural_key
from .pcbnew_ops import apply_board_ops, extract_rich_board


def _boxes_overlap(a: list[float], b: list[float], margin: float = 0.0) -> bool:
    return not (
        a[2] + margin <= b[0]
        or b[2] + margin <= a[0]
        or a[3] + margin <= b[1]
        or b[3] + margin <= a[1]
    )


def _segment_hits_box(
    x1: float, y1: float, x2: float, y2: float, box: list[float], margin: float = 0.0
) -> bool:
    """Exact Liang-Barsky segment vs expanded AABB intersection test."""
    xmin, ymin = box[0] - margin, box[1] - margin
    xmax, ymax = box[2] + margin, box[3] + margin
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, x1 - xmin),
        (dx, xmax - x1),
        (-dy, y1 - ymin),
        (dy, ymax - y1),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _estimate_text_wh(ref: str, char_size_mm: float) -> tuple[float, float]:
    n = max(1, len(ref))
    w = n * char_size_mm * 0.82 + 0.20
    h = char_size_mm * 1.12 + 0.16
    return (w, h)


def _candidate_box(cx: float, cy: float, w: float, h: float, angle_deg: float) -> list[float]:
    if abs((angle_deg % 180.0) - 90.0) < 1.0:
        w, h = h, w
    return [cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h]


def _build_arrow_segments(
    text_box: list[float],
    target_xy: tuple[float, float],
    target_bbox: list[float],
    head_len_mm: float = 0.50,
    head_angle_deg: float = 28.0,
) -> list[dict[str, Any]]:
    """Build a crisp F.SilkS leader line + chevron arrowhead from text box edge to component."""
    tcx = 0.5 * (text_box[0] + text_box[2])
    tcy = 0.5 * (text_box[1] + text_box[3])
    tx, ty = target_xy

    dx, dy = tx - tcx, ty - tcy
    dist = math.hypot(dx, dy)
    if dist < 1e-4:
        return []
    ux, uy = dx / dist, dy / dist

    hw = 0.5 * (text_box[2] - text_box[0]) + 0.15
    hh = 0.5 * (text_box[3] - text_box[1]) + 0.15
    t_exit = min(hw / max(abs(ux), 1e-6), hh / max(abs(uy), 1e-6))
    sx = tcx + ux * t_exit
    sy = tcy + uy * t_exit

    tw = 0.5 * (target_bbox[2] - target_bbox[0]) + 0.20
    th = 0.5 * (target_bbox[3] - target_bbox[1]) + 0.20
    t_stop = min(tw / max(abs(ux), 1e-6), th / max(abs(uy), 1e-6))
    ex = tx - ux * t_stop
    ey = ty - uy * t_stop

    if math.hypot(ex - sx, ey - sy) < 0.40:
        return []

    base_ang = math.atan2(sy - ey, sx - ex)
    rad = math.radians(head_angle_deg)
    w1x = ex + head_len_mm * math.cos(base_ang + rad)
    w1y = ey + head_len_mm * math.sin(base_ang + rad)
    w2x = ex + head_len_mm * math.cos(base_ang - rad)
    w2y = ey + head_len_mm * math.sin(base_ang - rad)

    return [
        {"x1": round(sx, 3), "y1": round(sy, 3), "x2": round(ex, 3), "y2": round(ey, 3), "width_mm": 0.12, "layer": "F.SilkS"},
        {"x1": round(ex, 3), "y1": round(ey, 3), "x2": round(w1x, 3), "y2": round(w1y, 3), "width_mm": 0.12, "layer": "F.SilkS"},
        {"x1": round(ex, 3), "y1": round(ey, 3), "x2": round(w2x, 3), "y2": round(w2y, 3), "width_mm": 0.12, "layer": "F.SilkS"},
    ]


def place_refdes_and_arrows(
    pcb_path: str | Path,
    *,
    refs: list[str] | None = None,
    layer: str = "F.Cu",
    char_size_mm: float = 0.80,
    pad_clearance_mm: float = 0.18,
    text_clearance_mm: float = 0.15,
    enable_callout_arrows: bool = True,
    max_arrow_dist_mm: float = 6.5,
    time_limit_s: float = 5.0,
    output_pcb: str | Path | None = None,
    assembly_fallback: bool = False,
) -> dict[str, Any]:
    """Optimize RefDes silkscreen positions with zero pad/via/text collisions, reserving
    pad-free `F.SilkS` callout arrows strictly for crowded passives with no adjacent pocket.
    """
    t0 = time.perf_counter()
    rich = extract_rich_board(pcb_path)
    board_bb = rich.get("board_bbox_mm")
    ref_filter = set(refs) if refs else None

    # 1. Hard obstacle boxes: exposed pads (solder-mask openings), PTH, vias, unmoved RefDes
    pad_and_via_obstacles: list[list[float]] = []
    unmoved_text_obstacles: list[list[float]] = []

    for fp in rich["footprints"]:
        for p in fp.get("pads", []):
            if p.get("is_pth") or p.get("layer") == layer:
                hw = 0.5 * p["w"]
                hh = 0.5 * p["h"]
                pad_and_via_obstacles.append([p["x"] - hw, p["y"] - hh, p["x"] + hw, p["y"] + hh])
        if ref_filter is not None and fp["ref"] not in ref_filter and fp["layer"] == layer:
            rt = fp.get("ref_text") or {}
            if rt.get("visible", True) and rt.get("bbox_mm"):
                unmoved_text_obstacles.append(rt["bbox_mm"])
    for v in rich.get("vias", []):
        r = 0.5 * v["size_mm"]
        pad_and_via_obstacles.append([v["x"] - r, v["y"] - r, v["x"] + r, v["y"] + r])

    hard_obstacles = pad_and_via_obstacles + unmoved_text_obstacles
    if assembly_fallback:
        # Keep ink off component bodies and outline graphics, including adjacent parts.
        hard_obstacles += [fp["courtyard_bbox_mm"] for fp in rich["footprints"] if fp["layer"] == layer]
        enable_callout_arrows = False

    def _hits_hard_obstacle(box: list[float]) -> bool:
        if board_bb:
            if (
                box[0] < board_bb[0] + 0.35
                or box[1] < board_bb[1] + 0.35
                or box[2] > board_bb[2] - 0.35
                or box[3] > board_bb[3] - 0.35
            ):
                return True
        for ob in hard_obstacles:
            if _boxes_overlap(box, ob, margin=pad_clearance_mm):
                return True
        return False

    def _arrow_is_clean(segs: list[dict[str, Any]], placed_boxes: list[list[float]]) -> bool:
        """Verify EVERY arrow shaft & chevron segment has zero solder-mask/pad/via/text collisions."""
        if not segs:
            return False
        for s in segs:
            x1, y1, x2, y2 = s["x1"], s["y1"], s["x2"], s["y2"]
            # Check exposed pads & vias (solder-mask openings destroy silkscreen ink!)
            for ob in pad_and_via_obstacles:
                if _segment_hits_box(x1, y1, x2, y2, ob, margin=0.14):
                    return False
            for tb in placed_boxes:
                if _segment_hits_box(x1, y1, x2, y2, tb, margin=0.10):
                    return False
            for tb in unmoved_text_obstacles:
                if _segment_hits_box(x1, y1, x2, y2, tb, margin=0.10):
                    return False
        return True

    targets = [
        fp
        for fp in sorted(rich["footprints"], key=lambda f: _natural_key(f["ref"]))
        if fp["layer"] == layer
        and fp["ref"]
        and (ref_filter is None or fp["ref"] in ref_filter)
        and fp.get("ref_text", {}).get("visible", True)
    ]

    # 2. Multi-ring adjacent candidates (try 4 tight rings + both 0° & 90° BEFORE ever using arrows!)
    comp_candidates: dict[str, list[dict[str, Any]]] = {}
    for fp in targets:
        ref = fp["ref"]
        cy = fp["courtyard_bbox_mm"]
        cx = 0.5 * (cy[0] + cy[2])
        cy_mid = 0.5 * (cy[1] + cy[3])
        cw = cy[2] - cy[0]
        ch = cy[3] - cy[1]
        tw, th = _estimate_text_wh(ref, char_size_mm)
        if assembly_fallback:
            tw,th = len(ref)*char_size_mm*1.04+.30, char_size_mm*1.45+.2

        cands: list[dict[str, Any]] = []
        # Center body slot for large ICs whose center has no pads
        if cw >= tw + 1.2 and ch >= th + 1.2:
            box = _candidate_box(cx, cy_mid, tw, th, 0.0)
            if not _hits_hard_obstacle(box):
                cands.append({"name": "CENTER", "x": round(cx, 3), "y": round(cy_mid, 3), "angle_deg": 0.0, "box": box, "cost": 0})

        # Progressive rings: 0.25 -> 0.55 -> 0.90 -> 1.30 mm so nearly all labels stay clean & arrow-free
        for ring_idx, gap in enumerate((0.25, 0.55, 0.90, 1.30)):
            ring_pen = ring_idx * 8
            ring_specs = [
                ("N", cx, cy[1] - gap - 0.5 * th, 0.0, ring_pen + 1),
                ("S", cx, cy[3] + gap + 0.5 * th, 0.0, ring_pen + 1),
                ("W", cy[0] - gap - 0.5 * tw, cy_mid, 0.0, ring_pen + 2),
                ("E", cy[2] + gap + 0.5 * tw, cy_mid, 0.0, ring_pen + 2),
                ("W90", cy[0] - gap - 0.5 * th, cy_mid, 90.0, ring_pen + 3),
                ("E90", cy[2] + gap + 0.5 * th, cy_mid, 90.0, ring_pen + 3),
                ("N90", cx, cy[1] - gap - 0.5 * tw, 90.0, ring_pen + 5),
                ("S90", cx, cy[3] + gap + 0.5 * tw, 90.0, ring_pen + 5),
                ("NE", cy[2] + gap + 0.30 * tw, cy[1] - gap - 0.5 * th, 0.0, ring_pen + 6),
                ("NW", cy[0] - gap - 0.30 * tw, cy[1] - gap - 0.5 * th, 0.0, ring_pen + 6),
                ("SE", cy[2] + gap + 0.30 * tw, cy[3] + gap + 0.5 * th, 0.0, ring_pen + 6),
                ("SW", cy[0] - gap - 0.30 * tw, cy[3] + gap + 0.5 * th, 0.0, ring_pen + 6),
            ]
            for name, tx, ty, ang, cost in ring_specs:
                box = _candidate_box(tx, ty, tw, th, ang)
                if not _hits_hard_obstacle(box):
                    cands.append({"name": f"{name}_r{ring_idx}", "x": round(tx, 3), "y": round(ty, 3), "angle_deg": ang, "box": box, "cost": cost})
            # Cap candidates per component once we already have plenty of clean close options
            if len(cands) >= 14:
                break
        comp_candidates[ref] = cands[:18]

    # 3. CP-SAT Point-Feature Label Placement
    model = cp_model.CpModel()
    cand_vars: dict[tuple[str, int], cp_model.IntVar] = {}
    all_cands_flat: list[tuple[str, int, list[float]]] = []
    obj_terms: list[cp_model.LinearExpr] = []

    for fp in targets:
        ref = fp["ref"]
        cands = comp_candidates[ref]
        if not cands:
            continue
        vs = []
        for idx, c in enumerate(cands):
            v = model.NewBoolVar(f"lbl_{ref}_{idx}")
            cand_vars[(ref, idx)] = v
            vs.append(v)
            all_cands_flat.append((ref, idx, c["box"]))
            obj_terms.append((200 - c["cost"]) * v)
        model.AddAtMostOne(vs)

    m = len(all_cands_flat)
    for i in range(m):
        ri, ii, bi = all_cands_flat[i]
        vi = cand_vars[(ri, ii)]
        for j in range(i + 1, m):
            rj, ij, bj = all_cands_flat[j]
            if ri == rj:
                continue
            if _boxes_overlap(bi, bj, margin=text_clearance_mm):
                model.AddAtMostOne([vi, cand_vars[(rj, ij)]])

    model.Maximize(sum(obj_terms))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_s)
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)

    placed_refdes: list[dict[str, Any]] = []
    placed_boxes: list[list[float]] = []
    placed_refs: set[str] = set()

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for fp in targets:
            ref = fp["ref"]
            for idx, c in enumerate(comp_candidates[ref]):
                if solver.Value(cand_vars[(ref, idx)]) == 1:
                    placed_refdes.append(
                        {
                            "ref": ref,
                            "x": c["x"],
                            "y": c["y"],
                            "angle_deg": c["angle_deg"],
                            "char_size_mm": char_size_mm,
                            "mode": "adjacent",
                            "slot": c["name"],
                        }
                    )
                    placed_boxes.append(c["box"])
                    placed_refs.add(ref)
                    break

    # 4. Strictly pad-free / mask-free callout-arrow fallback (ONLY for truly trapped parts)
    silk_lines: list[dict[str, Any]] = []
    callout_refs: list[str] = []
    unplaced_refs: list[str] = []

    for fp in targets:
        ref = fp["ref"]
        if ref in placed_refs:
            continue
        if not enable_callout_arrows:
            unplaced_refs.append(ref)
            continue

        cy = fp["courtyard_bbox_mm"]
        cx = 0.5 * (cy[0] + cy[2])
        cy_mid = 0.5 * (cy[1] + cy[3])
        tw, th = _estimate_text_wh(ref, char_size_mm)

        found_pocket = False
        for radius in (2.2, 3.0, 4.0, 5.2, min(max_arrow_dist_mm, 6.5)):
            if radius > max_arrow_dist_mm:
                break
            for deg in range(0, 360, 15):
                rad = math.radians(deg)
                px = round(cx + radius * math.cos(rad), 3)
                py = round(cy_mid + radius * math.sin(rad), 3)
                box = _candidate_box(px, py, tw, th, 0.0)
                if _hits_hard_obstacle(box):
                    continue
                if any(_boxes_overlap(box, pb, margin=text_clearance_mm) for pb in placed_boxes):
                    continue
                segs = _build_arrow_segments(box, (cx, cy_mid), cy)
                if not _arrow_is_clean(segs, placed_boxes):
                    continue
                placed_refdes.append(
                    {
                        "ref": ref,
                        "x": px,
                        "y": py,
                        "angle_deg": 0.0,
                        "char_size_mm": char_size_mm,
                        "mode": "callout_arrow",
                        "arrow_dist_mm": round(radius, 2),
                    }
                )
                placed_boxes.append(box)
                placed_refs.add(ref)
                callout_refs.append(ref)
                silk_lines.extend(segs)
                found_pocket = True
                break
            if found_pocket:
                break
        if not found_pocket:
            unplaced_refs.append(ref)

    fab_refs = []
    if assembly_fallback:
        side = "F" if layer == "F.Cu" else "B"
        for label in placed_refdes:
            label.update(annotation_layer=side+".SilkS", thickness_mm=.15)
        for ref in unplaced_refs:
            fp = next(f for f in targets if f["ref"] == ref)
            x0,y0,x1,y1 = fp["courtyard_bbox_mm"]
            length = max(x1-x0,y1-y0)
            height = min(.8,.7*min(x1-x0,y1-y0),.9*length/(len(ref)+.5))
            placed_refdes.append(dict(ref=ref,annotation_layer=side+".Fab",
                                      x=(x0+x1)/2,y=(y0+y1)/2,angle_deg=0 if x1-x0>=y1-y0 else 90,
                                      char_size_mm=height,thickness_mm=.15*height))
            fab_refs.append(ref)
        unplaced_refs = []

    written_pcb = None
    if output_pcb is not None:
        written_pcb = apply_board_ops(
            pcb_path,
            {"refdes": placed_refdes, "silk_lines": silk_lines},
            output_pcb=output_pcb,
        )["output_pcb"]

    return {
        "ok": True,
        "runtime_s": round(time.perf_counter() - t0, 3),
        "target_count": len(targets),
        "adjacent_placed_count": len(placed_refs) - len(callout_refs),
        "callout_arrow_count": len(callout_refs),
        "unplaced_count": len(unplaced_refs),
        "assembly_only_refs": fab_refs,
        "callout_refs": callout_refs,
        "unplaced_refs": unplaced_refs,
        "added_silk_segments": len(silk_lines),
        "output_pcb": written_pcb,
    }

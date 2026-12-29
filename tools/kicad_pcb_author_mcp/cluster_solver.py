"""Stage 2: Deterministic Local IC-Cluster Placer (Google OR-Tools CP-SAT)
and Isomorphic Block Layout Replication.

Combines deterministic combinatorial optimization with explicit LLM-compiled
engineering & human-ergonomic intent:
- **Hard board-wide collision avoidance (`respect_board_obstacles=True`)**:
  Every non-cluster footprint on the board (same-side courtyards + all PTH pads/courtyards)
  and the board outline (`Edge.Cuts`) are hard `AddNoOverlap2D` obstacles.
- **External net gravity (`use_external_net_gravity=True`)**:
  Passives connected to external connectors/ICs (e.g., `D5`/`R32`/`JP1` between `U16` TCAN
  and `J8` CAN_JST) pull toward BOTH the anchor IC AND the external target pad.
- **Anchor power-rail awareness (`include_anchor_power_rails=True`)**:
  Non-GND rails present on `anchor_ref` (`+5V` on an LDO, `+3V3` on a transceiver, `VOUT`)
  keep exact pad-to-IC-pin wirelength edges so pull-ups (`R5`, `R33`) and jumpers (`R80`)
  orient straight toward their IC pins.
- **Outward GND-side via-landing halo for ALL shunt-to-GND capacitors** (not just regex rails).
- **First-class LLM Semantic Intent Rules (`semantic_rules`)**:
  * `adjacent_indicator`: keep status LEDs (`D2`) hugging & aligned along the IC body
  * `serviceable`: give 0R links / shunts / jumpers (`R80`, `JP1`) extra open probe/iron clearance
  * `inline_corridor`: constrain ESD/termination (`D5`, `R32`, `JP1`) strictly between driver and connector
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from ortools.sat.python import cp_model

from tools.kicad_pcb_mcp.geometry import _segments_intersect, is_power_or_gnd_net

from .clustering import _is_decoupling_cap, _is_gnd_net, _natural_key, _ref_prefix
from .pcbnew_ops import (
    apply_board_ops,
    extract_rich_board,
    rotate_local_bbox,
    rotate_local_xy,
    unrotate_local_xy,
)


def _to_ticks(mm: float, grid_mm: float) -> int:
    return int(round(mm / grid_mm))


def _from_ticks(ticks: int, grid_mm: float) -> float:
    return round(ticks * grid_mm, 4)


def _is_shunt_gnd_cap(fp: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    """Return `(True, gnd_pad_num, other_pad_num)` for ANY 2-pin capacitor with one pad on GND."""
    if _ref_prefix(fp["ref"]) != "C":
        return (False, None, None)
    pads = fp.get("pads", [])
    if len(pads) != 2:
        return (False, None, None)
    gnd_p = next((p for p in pads if _is_gnd_net(p.get("net", ""))), None)
    if not gnd_p:
        return (False, None, None)
    oth_p = next((p for p in pads if p is not gnd_p), None)
    if not oth_p or not oth_p.get("net"):
        return (False, None, None)
    return (True, str(gnd_p["num"]), str(oth_p["num"]))


def _compute_cluster_metrics(
    anchor_fp: dict[str, Any],
    passive_fps: list[dict[str, Any]],
    placements: dict[str, tuple[float, float, float]],
    local_edges: list[tuple[str, str, str, str, float]],
    decoupling_pairs: list[tuple[str, str, str, float]],
    external_obstacles_by_layer: dict[str, list[tuple[str, list[float]]]],
) -> dict[str, Any]:
    """Evaluate exact pad-to-pad wirelength, bbox area, local crossings, decoupling distances,
    intra-cluster overlaps, AND board-wide overlaps against external footprints.
    """
    fp_map = {anchor_fp["ref"]: anchor_fp}
    for pf in passive_fps:
        fp_map[pf["ref"]] = pf

    pad_xy: dict[tuple[str, str], tuple[float, float]] = {}
    courtyards: dict[str, list[float]] = {}
    for ref, fp in fp_map.items():
        if ref == anchor_fp["ref"]:
            cx, cy, rot = 0.0, 0.0, anchor_fp["rot_deg"]
        else:
            cx, cy, rot = placements[ref]
        lcy = rotate_local_bbox(fp["local_courtyard_mm"], rot)
        courtyards[ref] = [cx + lcy[0], cy + lcy[1], cx + lcy[2], cy + lcy[3]]
        for p in fp.get("pads", []):
            dx, dy = rotate_local_xy(p["lx"], p["ly"], rot)
            pad_xy[(ref, str(p["num"]))] = (cx + dx, cy + dy)

    xs0 = [bb[0] for bb in courtyards.values()]
    ys0 = [bb[1] for bb in courtyards.values()]
    xs1 = [bb[2] for bb in courtyards.values()]
    ys1 = [bb[3] for bb in courtyards.values()]
    w = max(xs1) - min(xs0)
    h = max(ys1) - min(ys0)

    total_l1 = 0.0
    total_l2 = 0.0
    segs: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
    for r1, p1, r2, p2, _ in local_edges:
        pt1 = pad_xy.get((r1, p1))
        pt2 = pad_xy.get((r2, p2))
        if pt1 is None or pt2 is None:
            continue
        total_l1 += abs(pt1[0] - pt2[0]) + abs(pt1[1] - pt2[1])
        total_l2 += math.hypot(pt1[0] - pt2[0], pt1[1] - pt2[1])
        segs.append((f"{r1}.{p1}-{r2}.{p2}", pt1, pt2))

    crossings = 0
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            if _segments_intersect(segs[i][1], segs[i][2], segs[j][1], segs[j][2]):
                crossings += 1

    decap_dists: list[dict[str, Any]] = []
    for cap_ref, cap_pad, ic_pin, max_r in decoupling_pairs:
        pt_c = pad_xy.get((cap_ref, cap_pad))
        pt_ic = pad_xy.get((anchor_fp["ref"], ic_pin))
        if pt_c and pt_ic:
            d_l1 = abs(pt_c[0] - pt_ic[0]) + abs(pt_c[1] - pt_ic[1])
            d_l2 = math.hypot(pt_c[0] - pt_ic[0], pt_c[1] - pt_ic[1])
            decap_dists.append(
                {
                    "cap": cap_ref,
                    "ic_pin": ic_pin,
                    "l1_mm": round(d_l1, 3),
                    "l2_mm": round(d_l2, 3),
                    "within_limit": d_l1 <= max_r + 1e-3,
                }
            )

    refs = list(courtyards.keys())
    intra_overlaps = 0
    for i in range(len(refs)):
        ba = courtyards[refs[i]]
        for j in range(i + 1, len(refs)):
            bb = courtyards[refs[j]]
            if min(ba[2], bb[2]) - max(ba[0], bb[0]) > 1e-3 and min(ba[3], bb[3]) - max(ba[1], bb[1]) > 1e-3:
                intra_overlaps += 1

    ext_overlaps: list[str] = []
    for ref in refs:
        if ref == anchor_fp["ref"]:
            continue
        fp = fp_map[ref]
        ba = courtyards[ref]
        has_pth_p = any(p.get("is_pth") for p in fp.get("pads", []))
        obs_list = (
            list({o[0]: o for o in (external_obstacles_by_layer.get("F.Cu", []) + external_obstacles_by_layer.get("B.Cu", []))}.values())
            if has_pth_p
            else external_obstacles_by_layer.get(fp["layer"], [])
        )
        for oref, ob in obs_list:
            if min(ba[2], ob[2]) - max(ba[0], ob[0]) > 1e-3 and min(ba[3], ob[3]) - max(ba[1], ob[1]) > 1e-3:
                ext_overlaps.append(f"{ref}x{oref}")

    return {
        "bbox_width_mm": round(w, 3),
        "bbox_height_mm": round(h, 3),
        "bbox_half_perimeter_mm": round(w + h, 3),
        "bbox_area_mm2": round(w * h, 2),
        "local_wirelength_l1_mm": round(total_l1, 3),
        "local_wirelength_l2_mm": round(total_l2, 3),
        "local_edge_count": len(segs),
        "local_crossings": crossings,
        "courtyard_overlaps": intra_overlaps,
        "external_board_overlaps": len(ext_overlaps),
        "external_overlap_pairs": ext_overlaps[:10],
        "decoupling_distances": decap_dists,
        "max_decoupling_l1_mm": round(max((d["l1_mm"] for d in decap_dists), default=0.0), 3),
    }


def solve_local_cluster(
    pcb_path: str | Path,
    anchor_ref: str,
    passive_refs: list[str],
    *,
    grid_mm: float = 0.1,
    ic_clearance_mm: float = 0.55,
    passive_clearance_mm: float = 0.35,
    board_edge_margin_mm: float = 0.6,
    decoupling_max_dist_mm: float = 3.5,
    decoupling_via_halo_mm: float = 0.85,
    enable_via_halos: bool = True,
    plane_nets: list[str] | None = None,
    respect_board_obstacles: bool = True,
    use_external_net_gravity: bool = True,
    include_anchor_power_rails: bool = True,
    alpha_compactness: float = 1.2,
    gamma_anti_sprawl: float = 0.12,
    search_radius_mm: float = 18.0,
    time_limit_s: float = 8.0,
    decoupling_overrides: list[dict[str, Any]] | None = None,
    side_preferences: dict[str, str] | None = None,
    paired_components: list[list[str]] | None = None,
    keep_order: list[dict[str, Any]] | None = None,
    hot_loop_nets: list[str] | None = None,
    semantic_rules: list[dict[str, Any]] | None = None,
    output_pcb: str | Path | None = None,
    create_group: bool = True,
    refill_zones: bool = True,
) -> dict[str, Any]:
    """Solve deterministic local placement `(x, y, rot)` for `passive_refs` around locked `anchor_ref`.

    Guarantees ZERO collisions against both intra-cluster parts AND all other footprints on the
    board (when `respect_board_obstacles=True`) plus strict `Edge.Cuts` containment.
    """
    t0 = time.perf_counter()
    rich = extract_rich_board(pcb_path)
    fp_by_ref = {fp["ref"]: fp for fp in rich["footprints"]}
    board_bb = rich.get("board_bbox_mm")

    if anchor_ref not in fp_by_ref:
        raise ValueError(f"Anchor footprint '{anchor_ref}' not found in {pcb_path}")
    anchor_fp = fp_by_ref[anchor_ref]
    ax, ay = anchor_fp["x"], anchor_fp["y"]
    a_rot = anchor_fp["rot_deg"]
    anchor_layer = anchor_fp["layer"]

    missing = [r for r in passive_refs if r not in fp_by_ref]
    if missing:
        raise ValueError(f"Passive footprints not found in board: {missing}")
    passive_fps = [fp_by_ref[r] for r in sorted(set(passive_refs) - {anchor_ref}, key=_natural_key)]
    if not passive_fps:
        raise ValueError("No passive footprints supplied for local cluster placement.")

    cluster_refs = {anchor_ref} | {pf["ref"] for pf in passive_fps}

    # Anchor local geometry (at its current board rotation, centered at local origin (0, 0))
    anchor_cy = rotate_local_bbox(anchor_fp["local_courtyard_mm"], a_rot)
    anchor_pads_local: dict[str, tuple[float, float, str]] = {}
    anchor_pads_by_net: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    anchor_non_gnd_rails: set[str] = set()
    for p in anchor_fp.get("pads", []):
        dx, dy = rotate_local_xy(p["lx"], p["ly"], a_rot)
        pnum = str(p["num"])
        net = p.get("net") or ""
        if not pnum:
            continue
        if pnum in anchor_pads_local and net and not _is_gnd_net(net):
            raise ValueError(f"{anchor_ref}.{pnum} has multiple physical pads, use explicit pad geometry")
        anchor_pads_local[pnum] = (dx, dy, net)
        if net:
            anchor_pads_by_net[net].append((pnum, dx, dy))
            if is_power_or_gnd_net(net) and not _is_gnd_net(net):
                anchor_non_gnd_rails.add(net)

    # Ensure search_radius_mm automatically accommodates large QFP/BGA anchors (e.g., 22x22mm STM32)
    ic_half_span = max(abs(anchor_cy[0]), abs(anchor_cy[1]), abs(anchor_cy[2]), abs(anchor_cy[3]))
    eff_search_radius = max(float(search_radius_mm), ic_half_span + 14.0)

    # -----------------------------------------------------------------------
    # 1. Board-wide hard obstacles (per-layer: F.Cu, B.Cu, and PTH blocking BOTH!)
    # -----------------------------------------------------------------------
    external_obstacles_by_layer: dict[str, list[tuple[str, list[float]]]] = {"F.Cu": [], "B.Cu": []}
    search_pad = eff_search_radius + 4.0
    for ref, fp in fp_by_ref.items():
        if ref in cluster_refs:
            continue
        bb = fp["courtyard_bbox_mm"]
        rel_bb = [bb[0] - ax, bb[1] - ay, bb[2] - ax, bb[3] - ay]
        if (
            rel_bb[2] < -search_pad
            or rel_bb[0] > search_pad
            or rel_bb[3] < -search_pad
            or rel_bb[1] > search_pad
        ):
            continue
        has_pth = any(p.get("is_pth") for p in fp.get("pads", []))
        if has_pth:
            external_obstacles_by_layer["F.Cu"].append((ref, rel_bb))
            external_obstacles_by_layer["B.Cu"].append((ref, rel_bb))
        elif fp["layer"] in external_obstacles_by_layer:
            external_obstacles_by_layer[fp["layer"]].append((ref, rel_bb))
    external_obstacles = external_obstacles_by_layer.get(anchor_layer, [])

    # -----------------------------------------------------------------------
    # 2. Local + External Net Graph
    # -----------------------------------------------------------------------
    hot_set = set(hot_loop_nets or [])
    net_pads: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ref in sorted(cluster_refs):
        for p in fp_by_ref[ref].get("pads", []):
            net = p.get("net") or ""
            if not net or _is_gnd_net(net):
                continue
            is_pwr = is_power_or_gnd_net(net)
            if (not is_pwr) or (net in hot_set) or (include_anchor_power_rails and net in anchor_non_gnd_rails):
                net_pads[net].append((ref, str(p["num"])))

    # Local edges: (ref1, pad1, ref2, pad2, weight)
    local_edges: list[tuple[str, str, str, str, float]] = []
    for net, endpoints in net_pads.items():
        if len(endpoints) < 2:
            continue
        is_pwr = is_power_or_gnd_net(net)
        wgt = 4.0 if net in hot_set else (1.8 if not is_pwr else 1.4)
        anchor_eps = [ep for ep in endpoints if ep[0] == anchor_ref]
        other_eps = [ep for ep in endpoints if ep[0] != anchor_ref]
        if anchor_eps:
            for o_ep in other_eps:
                # Pick nearest anchor pad on this net (using current coords as tie-breaker)
                ofp = fp_by_ref[o_ep[0]]
                ox_rel, oy_rel = ofp["x"] - ax, ofp["y"] - ay
                best_a = min(
                    anchor_eps,
                    key=lambda aep: math.hypot(
                        anchor_pads_local[aep[1]][0] - ox_rel,
                        anchor_pads_local[aep[1]][1] - oy_rel,
                    ),
                )
                local_edges.append((best_a[0], best_a[1], o_ep[0], o_ep[1], wgt))
            # Only chain passives on non-global signal nets (never chain unrelated pull-ups on +3V3!)
            if (not is_pwr) and 2 <= len(other_eps) <= 4:
                for k in range(len(other_eps) - 1):
                    local_edges.append((other_eps[k][0], other_eps[k][1], other_eps[k + 1][0], other_eps[k + 1][1], 0.9))
        elif not is_pwr:
            for k in range(len(other_eps) - 1):
                local_edges.append((other_eps[k][0], other_eps[k][1], other_eps[k + 1][0], other_eps[k + 1][1], wgt))

    # External net gravity: (passive_ref, passive_pad, ext_rel_x, ext_rel_y, weight, ext_ref)
    external_pulls: list[tuple[str, str, float, float, float, str]] = []
    if use_external_net_gravity:
        ext_net_pads: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
        for ref, fp in fp_by_ref.items():
            if ref in cluster_refs:
                continue
            for p in fp.get("pads", []):
                net = p.get("net") or ""
                if not net or is_power_or_gnd_net(net):
                    continue
                ext_net_pads[net].append((ref, p["x"] - ax, p["y"] - ay))

        for pf in passive_fps:
            pref = pf["ref"]
            for p in pf.get("pads", []):
                net = p.get("net") or ""
                if not net or net not in ext_net_pads:
                    continue
                # Pull toward the nearest external footprint pad sharing this signal net (e.g. J8 CAN_JST!)
                nearest_ext = min(ext_net_pads[net], key=lambda t: math.hypot(t[1], t[2]))
                # Clamp pull target to search window so far-away MCU pins pull directionally without dominating
                ex, ey = nearest_ext[1], nearest_ext[2]
                dist_ext = math.hypot(ex, ey)
                # Stronger pull for close connectors/targets (< 25mm), gentler directional pull for distant targets
                w_ext = 2.0 if dist_ext <= 25.0 else 0.7
                if dist_ext > search_radius_mm:
                    scale = search_radius_mm / dist_ext
                    ex, ey = ex * scale, ey * scale
                external_pulls.append((pref, str(p["num"]), ex, ey, w_ext, nearest_ext[0]))

    # Shunt-to-GND caps (ALL 2-pin caps with a GND pad get via halos!) & decoupling bindings
    override_by_cap = {d["cap_ref"]: d for d in (decoupling_overrides or [])}
    decoupling_pairs: list[tuple[str, str, str, float]] = []
    shunt_cap_gnd_info: dict[str, tuple[str, str]] = {}

    for pf in passive_fps:
        cref = pf["ref"]
        is_shunt, gnd_pnum, oth_pnum = _is_shunt_gnd_cap(pf)
        if is_shunt and gnd_pnum and oth_pnum:
            shunt_cap_gnd_info[cref] = (gnd_pnum, oth_pnum)

        is_decap, rail = _is_decoupling_cap(pf)
        if not is_decap and is_shunt and oth_pnum:
            # Also treat local regulator output caps like C11 (Net-(U13-VOUT) <-> GND) as decoupling caps!
            oth_net = next((p["net"] for p in pf["pads"] if str(p["num"]) == oth_pnum), None)
            if oth_net and oth_net in anchor_pads_by_net:
                is_decap = True
                rail = oth_net

        if cref in override_by_cap:
            ov = override_by_cap[cref]
            rail = ov.get("rail", rail)
            is_decap = True
        if not is_decap or not rail:
            continue
        pwr_pad = next((str(p["num"]) for p in pf["pads"] if p.get("net") == rail), None)
        if not pwr_pad:
            continue
        ic_pins = anchor_pads_by_net.get(rail, [])
        if not ic_pins:
            continue
        if cref in override_by_cap and override_by_cap[cref].get("target_pin"):
            chosen_pin = str(override_by_cap[cref]["target_pin"])
            max_r = float(override_by_cap[cref].get("max_dist_mm", decoupling_max_dist_mm))
        else:
            rel_x, rel_y = pf["x"] - ax, pf["y"] - ay
            chosen_pin = min(ic_pins, key=lambda t: math.hypot(t[1] - rel_x, t[2] - rel_y))[0]
            max_r = decoupling_max_dist_mm

        if chosen_pin not in {pin[0] for pin in ic_pins}:
            raise ValueError(f"{cref} cannot bind {anchor_ref}.{chosen_pin} on {rail}")
        # A specific power-pin binding supersedes any generic nearest-anchor edge.
        local_edges = [e for e in local_edges if (e[0], e[2], e[3]) != (anchor_ref, cref, pwr_pad)]
        decoupling_pairs.append((cref, pwr_pad, chosen_pin, max_r))
        local_edges.append((anchor_ref, chosen_pin, cref, pwr_pad, 2.8))

    orig_placements: dict[str, tuple[float, float, float]] = {
        pf["ref"]: (round(pf["x"] - ax, 4), round(pf["y"] - ay, 4), pf["rot_deg"])
        for pf in passive_fps
    }
    ref_metrics = _compute_cluster_metrics(
        anchor_fp, passive_fps, orig_placements, local_edges, decoupling_pairs, external_obstacles_by_layer
    )

    # -----------------------------------------------------------------------
    # 3. Parse Semantic Intent Rules (LLM Reasoning -> Hard/Soft CP-SAT Constraints)
    # -----------------------------------------------------------------------
    extra_clearance_by_ref: dict[str, float] = {}
    forced_side_by_ref: dict[str, str] = {k: v.upper() for k, v in (side_preferences or {}).items()}
    parallel_anchor_refs: set[str] = set()
    adjacent_indicator_specs: list[dict[str, Any]] = []
    inline_corridor_specs: list[dict[str, Any]] = []
    between_specs: list[tuple[str, str, str]] = []

    for rule in semantic_rules or []:
        kind = (rule.get("kind") or "").lower()
        if kind == "serviceable":
            ref = rule.get("ref")
            if ref in fp_by_ref:
                extra_clearance_by_ref[ref] = float(rule.get("extra_clearance_mm", 1.2))
                if rule.get("side"):
                    forced_side_by_ref[ref] = str(rule["side"]).upper()
                if rule.get("between") and len(rule["between"]) == 2:
                    between_specs.append((ref, str(rule["between"][0]), str(rule["between"][1])))
        elif kind == "adjacent_indicator":
            ref = rule.get("ref")
            if ref in fp_by_ref:
                adjacent_indicator_specs.append(rule)
                if rule.get("side"):
                    forced_side_by_ref[ref] = str(rule["side"]).upper()
                if rule.get("parallel_to_anchor", True):
                    parallel_anchor_refs.add(ref)
        elif kind == "inline_corridor":
            inline_corridor_specs.append(rule)

    # -----------------------------------------------------------------------
    # 4. Build OR-Tools CP-SAT Model
    # -----------------------------------------------------------------------
    model = cp_model.CpModel()
    half_box = _to_ticks(eff_search_radius, grid_mm)
    pad_clear_half = passive_clearance_mm * 0.5

    # Strict board-outline containment bounds in local ticks (only when respecting board context)
    if board_bb and respect_board_obstacles:
        brd_x0_t = _to_ticks(board_bb[0] + board_edge_margin_mm - ax, grid_mm)
        brd_y0_t = _to_ticks(board_bb[1] + board_edge_margin_mm - ay, grid_mm)
        brd_x1_t = _to_ticks(board_bb[2] - board_edge_margin_mm - ax, grid_mm)
        brd_y1_t = _to_ticks(board_bb[3] - board_edge_margin_mm - ay, grid_mm)
    else:
        brd_x0_t, brd_y0_t, brd_x1_t, brd_y1_t = -half_box, -half_box, half_box, half_box

    x_intervals: list[cp_model.IntervalVar] = []
    y_intervals: list[cp_model.IntervalVar] = []

    # Track per-passive expanded bounding box vars `(ex0_v, ey0_v, ex1_v, ey1_v)` for disjunctive
    # external-obstacle avoidance (NEVER add fixed external obstacles to the same AddNoOverlap2D,
    # because two pre-existing adjacent board parts touching each other would trigger false INFEASIBLE!).
    # Only the anchor IC + movable passives go into `AddNoOverlap2D`.
    ic_expand = max(0.0, ic_clearance_mm - pad_clear_half)
    ic_x0 = _to_ticks(anchor_cy[0] - ic_expand, grid_mm)
    ic_y0 = _to_ticks(anchor_cy[1] - ic_expand, grid_mm)
    ic_x1 = _to_ticks(anchor_cy[2] + ic_expand, grid_mm)
    ic_y1 = _to_ticks(anchor_cy[3] + ic_expand, grid_mm)
    x_intervals.append(model.NewFixedSizeIntervalVar(ic_x0, max(1, ic_x1 - ic_x0), "IC_x"))
    y_intervals.append(model.NewFixedSizeIntervalVar(ic_y0, max(1, ic_y1 - ic_y0), "IC_y"))

    cx_var: dict[str, cp_model.IntVar] = {}
    cy_var: dict[str, cp_model.IntVar] = {}
    rot_bools: dict[str, list[cp_model.IntVar]] = {}
    pad_x_var: dict[tuple[str, str], cp_model.IntVar] = {}
    pad_y_var: dict[tuple[str, str], cp_model.IntVar] = {}
    passive_bx: dict[str, tuple[cp_model.IntVar, cp_model.IntVar, cp_model.IntVar, cp_model.IntVar]] = {}
    bbox_x0_vars: list[cp_model.IntVar] = [model.NewConstant(_to_ticks(anchor_cy[0], grid_mm))]
    bbox_y0_vars: list[cp_model.IntVar] = [model.NewConstant(_to_ticks(anchor_cy[1], grid_mm))]
    bbox_x1_vars: list[cp_model.IntVar] = [model.NewConstant(_to_ticks(anchor_cy[2], grid_mm))]
    bbox_y1_vars: list[cp_model.IntVar] = [model.NewConstant(_to_ticks(anchor_cy[3], grid_mm))]

    allowed_rots = (0, 90, 180, 270)
    anchor_is_tall = (anchor_cy[3] - anchor_cy[1]) >= (anchor_cy[2] - anchor_cy[0])

    for pf in passive_fps:
        ref = pf["ref"]
        xv = model.NewIntVar(-half_box, half_box, f"x_{ref}")
        yv = model.NewIntVar(-half_box, half_box, f"y_{ref}")
        cx_var[ref] = xv
        cy_var[ref] = yv

        rbs = [model.NewBoolVar(f"rot_{ref}_{r}") for r in allowed_rots]
        model.AddExactlyOne(rbs)
        rot_bools[ref] = rbs

        # Semantic rule: `parallel_to_anchor` forces LED/indicator long axis parallel to anchor long axis
        if ref in parallel_anchor_refs:
            for r_idx, rot in enumerate(allowed_rots):
                rcy0 = rotate_local_bbox(pf["local_courtyard_mm"], rot)
                p_is_tall = (rcy0[3] - rcy0[1]) >= (rcy0[2] - rcy0[0])
                if p_is_tall != anchor_is_tall:
                    model.Add(rbs[r_idx] == 0)

        extra_clr = extra_clearance_by_ref.get(ref, 0.0)
        eff_pad_clr = pad_clear_half + extra_clr

        for r_idx, rot in enumerate(allowed_rots):
            rb = rbs[r_idx]
            rcy = list(rotate_local_bbox(pf["local_courtyard_mm"], rot))

            # Extend courtyard outward on EVERY plane-connected pad end (GND -> In1.Cu AND +3V3 -> In2.Cu!)
            if enable_via_halos and ref in shunt_cap_gnd_info and decoupling_via_halo_mm > 0:
                p_net_set = {n.upper() for n in (plane_nets if plane_nets is not None else ["GND", "+3V3"])}
                gnd_pnum, oth_pnum = shunt_cap_gnd_info[ref]
                g_pad = next((p for p in pf["pads"] if str(p["num"]) == gnd_pnum), None)
                o_pad = next((p for p in pf["pads"] if str(p["num"]) == oth_pnum), None)
                if g_pad and o_pad:
                    gx, gy = rotate_local_xy(g_pad["lx"], g_pad["ly"], rot)
                    ox, oy = rotate_local_xy(o_pad["lx"], o_pad["ly"], rot)
                    # Outward GND pad side
                    ux, uy = gx - ox, gy - oy
                    if abs(ux) >= abs(uy):
                        if ux >= 0:
                            rcy[2] += decoupling_via_halo_mm
                        else:
                            rcy[0] -= decoupling_via_halo_mm
                    else:
                        if uy >= 0:
                            rcy[3] += decoupling_via_halo_mm
                        else:
                            rcy[1] -= decoupling_via_halo_mm
                    # Also extend outward on the +3V3 (or other poured plane) pad side!
                    oth_net = (o_pad.get("net") or "").rsplit("/", 1)[-1].upper()
                    if oth_net in p_net_set:
                        ux2, uy2 = ox - gx, oy - gy
                        if abs(ux2) >= abs(uy2):
                            if ux2 >= 0:
                                rcy[2] += decoupling_via_halo_mm
                            else:
                                rcy[0] -= decoupling_via_halo_mm
                        else:
                            if uy2 >= 0:
                                rcy[3] += decoupling_via_halo_mm
                            else:
                                rcy[1] -= decoupling_via_halo_mm

            ex0 = _to_ticks(rcy[0] - eff_pad_clr, grid_mm)
            ey0 = _to_ticks(rcy[1] - eff_pad_clr, grid_mm)
            ex1 = _to_ticks(rcy[2] + eff_pad_clr, grid_mm)
            ey1 = _to_ticks(rcy[3] + eff_pad_clr, grid_mm)
            w_t = max(1, ex1 - ex0)
            h_t = max(1, ey1 - ey0)

            sx = model.NewIntVar(-half_box - abs(ex0) - 60, half_box + abs(ex1) + 60, f"sx_{ref}_{rot}")
            sy = model.NewIntVar(-half_box - abs(ey0) - 60, half_box + abs(ey1) + 60, f"sy_{ref}_{rot}")
            model.Add(sx == xv + ex0).OnlyEnforceIf(rb)
            model.Add(sy == yv + ey0).OnlyEnforceIf(rb)
            x_intervals.append(model.NewOptionalFixedSizeIntervalVar(sx, w_t, rb, f"ix_{ref}_{rot}"))
            y_intervals.append(model.NewOptionalFixedSizeIntervalVar(sy, h_t, rb, f"iy_{ref}_{rot}"))

        # True courtyard bounds (also enforced strictly inside board Edge.Cuts!)
        rcy_list = [rotate_local_bbox(pf["local_courtyard_mm"], r) for r in allowed_rots]
        bx0 = model.NewIntVar(-half_box - 60, half_box + 60, f"bx0_{ref}")
        by0 = model.NewIntVar(-half_box - 60, half_box + 60, f"by0_{ref}")
        bx1 = model.NewIntVar(-half_box - 60, half_box + 60, f"bx1_{ref}")
        by1 = model.NewIntVar(-half_box - 60, half_box + 60, f"by1_{ref}")
        model.Add(bx0 == xv + sum(_to_ticks(rcy_list[k][0], grid_mm) * rbs[k] for k in range(4)))
        model.Add(by0 == yv + sum(_to_ticks(rcy_list[k][1], grid_mm) * rbs[k] for k in range(4)))
        model.Add(bx1 == xv + sum(_to_ticks(rcy_list[k][2], grid_mm) * rbs[k] for k in range(4)))
        model.Add(by1 == yv + sum(_to_ticks(rcy_list[k][3], grid_mm) * rbs[k] for k in range(4)))
        bbox_x0_vars.append(bx0)
        bbox_y0_vars.append(by0)
        bbox_x1_vars.append(bx1)
        bbox_y1_vars.append(by1)
        passive_bx[ref] = (bx0, by0, bx1, by1)

        if board_bb and respect_board_obstacles:
            model.Add(bx0 >= brd_x0_t)
            model.Add(by0 >= brd_y0_t)
            model.Add(bx1 <= brd_x1_t)
            model.Add(by1 <= brd_y1_t)

        # Pad coordinate IntVars
        for p in pf.get("pads", []):
            pnum = str(p["num"])
            offsets = [rotate_local_xy(p["lx"], p["ly"], r) for r in allowed_rots]
            pxv = model.NewIntVar(-half_box - 60, half_box + 60, f"px_{ref}_{pnum}")
            pyv = model.NewIntVar(-half_box - 60, half_box + 60, f"py_{ref}_{pnum}")
            model.Add(pxv == xv + sum(_to_ticks(offsets[k][0], grid_mm) * rbs[k] for k in range(4)))
            model.Add(pyv == yv + sum(_to_ticks(offsets[k][1], grid_mm) * rbs[k] for k in range(4)))
            pad_x_var[(ref, pnum)] = pxv
            pad_y_var[(ref, pnum)] = pyv

        # Hard side preference relative to anchor IC
        sp = forced_side_by_ref.get(ref, "")
        if sp == "N":
            model.Add(by1 <= _to_ticks(anchor_cy[1], grid_mm))
        elif sp == "S":
            model.Add(by0 >= _to_ticks(anchor_cy[3], grid_mm))
        elif sp == "W":
            model.Add(bx1 <= _to_ticks(anchor_cy[0], grid_mm))
        elif sp == "E":
            model.Add(bx0 >= _to_ticks(anchor_cy[2], grid_mm))

    # Global exact 2D non-overlap (anchor IC + all movable passives)
    model.AddNoOverlap2D(x_intervals, y_intervals)

    # Disjunctive hard non-overlap: every movable passive vs every same-layer / PTH external obstacle!
    # (Safe even when two pre-existing external footprints touch each other on the board.)
    if respect_board_obstacles:
        ext_margin_t = max(1, _to_ticks(0.25, grid_mm))
        for pf in passive_fps:
            ref = pf["ref"]
            p_layer = pf["layer"]
            has_pth_p = any(p.get("is_pth") for p in pf.get("pads", []))
            obs_for_p = (
                list({o[0]: o for o in (external_obstacles_by_layer["F.Cu"] + external_obstacles_by_layer["B.Cu"])}.values())
                if has_pth_p
                else external_obstacles_by_layer.get(p_layer, [])
            )
            pbx0, pby0, pbx1, pby1 = passive_bx[ref]
            for oidx, (oref, ob) in enumerate(obs_for_p):
                ox0_t = _to_ticks(ob[0], grid_mm) - ext_margin_t
                oy0_t = _to_ticks(ob[1], grid_mm) - ext_margin_t
                ox1_t = _to_ticks(ob[2], grid_mm) + ext_margin_t
                oy1_t = _to_ticks(ob[3], grid_mm) + ext_margin_t
                b_left = model.NewBoolVar(f"el_{ref}_{oidx}")
                b_right = model.NewBoolVar(f"er_{ref}_{oidx}")
                b_above = model.NewBoolVar(f"ea_{ref}_{oidx}")
                b_below = model.NewBoolVar(f"eb_{ref}_{oidx}")
                model.Add(pbx1 <= ox0_t).OnlyEnforceIf(b_left)
                model.Add(pbx0 >= ox1_t).OnlyEnforceIf(b_right)
                model.Add(pby1 <= oy0_t).OnlyEnforceIf(b_above)
                model.Add(pby0 >= oy1_t).OnlyEnforceIf(b_below)
                model.AddBoolOr([b_left, b_right, b_above, b_below])

    # Decoupling radius hinge constraints
    decap_excess_vars: list[cp_model.IntVar] = []
    for cap_ref, cap_pad, ic_pin, max_r in decoupling_pairs:
        if (cap_ref, cap_pad) not in pad_x_var or ic_pin not in anchor_pads_local:
            continue
        ix_t = _to_ticks(anchor_pads_local[ic_pin][0], grid_mm)
        iy_t = _to_ticks(anchor_pads_local[ic_pin][1], grid_mm)
        dx_a = model.NewIntVar(0, 2 * half_box + 120, f"ddx_{cap_ref}")
        dy_a = model.NewIntVar(0, 2 * half_box + 120, f"ddy_{cap_ref}")
        model.AddAbsEquality(dx_a, pad_x_var[(cap_ref, cap_pad)] - ix_t)
        model.AddAbsEquality(dy_a, pad_y_var[(cap_ref, cap_pad)] - iy_t)
        cap_cy = fp_by_ref[cap_ref]["local_courtyard_mm"]
        cap_half = max(cap_cy[2] - cap_cy[0], cap_cy[3] - cap_cy[1]) * 0.5
        soft_r_t = _to_ticks(max(max_r, ic_clearance_mm + cap_half + 0.4), grid_mm)
        hard_r_t = _to_ticks(max(max_r * 3.5, ic_clearance_mm + cap_half + 10.0), grid_mm)
        model.Add(dx_a + dy_a <= hard_r_t)
        excess = model.NewIntVar(0, hard_r_t, f"dex_{cap_ref}")
        model.Add(excess >= dx_a + dy_a - soft_r_t)
        decap_excess_vars.append(excess)

    # Paired/differential component symmetry
    for pair in paired_components or []:
        if len(pair) == 2 and pair[0] in cx_var and pair[1] in cx_var:
            a_r, b_r = pair
            for k in range(4):
                model.Add(rot_bools[a_r][k] == rot_bools[b_r][k])
            align_x = model.NewBoolVar(f"alignx_{a_r}_{b_r}")
            model.Add(cx_var[a_r] == cx_var[b_r]).OnlyEnforceIf(align_x)
            model.Add(cy_var[a_r] == cy_var[b_r]).OnlyEnforceIf(align_x.Not())

    # Linear pin-order monotonicity
    for ord_spec in keep_order or []:
        axis = (ord_spec.get("axis") or "y").lower()
        seq = [r for r in ord_spec.get("refs", []) if r in cx_var]
        for k in range(len(seq) - 1):
            if axis == "x":
                model.Add(cx_var[seq[k]] <= cx_var[seq[k + 1]])
            else:
                model.Add(cy_var[seq[k]] <= cy_var[seq[k + 1]])

    # Semantic rule: `inline_corridor` (keep ESD/termination strictly in flow corridor anchor -> to_ref!)
    corridor_penalties: list[cp_model.IntVar] = []
    for c_idx, cspec in enumerate(inline_corridor_specs):
        to_ref = cspec.get("to_ref")
        if not to_ref or to_ref not in fp_by_ref:
            continue
        tfp = fp_by_ref[to_ref]
        tx, ty = tfp["x"] - ax, tfp["y"] - ay
        max_lat = float(cspec.get("max_lateral_mm", 4.5))
        # Axis-aligned corridor box between anchor (0, 0) and target (tx, ty)
        cx_lo = _to_ticks(min(0.0, tx) - max_lat, grid_mm)
        cx_hi = _to_ticks(max(0.0, tx) + max_lat, grid_mm)
        cy_lo = _to_ticks(min(0.0, ty) - max_lat, grid_mm)
        cy_hi = _to_ticks(max(0.0, ty) + max_lat, grid_mm)
        mid_x_t = _to_ticks(0.5 * tx, grid_mm)
        mid_y_t = _to_ticks(0.5 * ty, grid_mm)
        for r in cspec.get("refs", []):
            if r not in cx_var:
                continue
            # Hard corridor clamp along the primary flow axis (no going backward behind anchor!)
            if abs(ty) >= abs(tx):
                if ty < 0:  # Target is North of anchor -> stay North of anchor center (<= +1.5mm tolerance)
                    model.Add(cy_var[r] <= _to_ticks(1.5, grid_mm))
                    model.Add(cy_var[r] >= _to_ticks(ty - 1.5, grid_mm))
                else:
                    model.Add(cy_var[r] >= _to_ticks(-1.5, grid_mm))
                    model.Add(cy_var[r] <= _to_ticks(ty + 1.5, grid_mm))
            else:
                if tx < 0:
                    model.Add(cx_var[r] <= _to_ticks(1.5, grid_mm))
                    model.Add(cx_var[r] >= _to_ticks(tx - 1.5, grid_mm))
                else:
                    model.Add(cx_var[r] >= _to_ticks(-1.5, grid_mm))
                    model.Add(cx_var[r] <= _to_ticks(tx + 1.5, grid_mm))
            model.Add(cx_var[r] >= cx_lo)
            model.Add(cx_var[r] <= cx_hi)
            model.Add(cy_var[r] >= cy_lo)
            model.Add(cy_var[r] <= cy_hi)
            # Soft pull toward corridor midpoint
            dx_m = model.NewIntVar(0, 2 * half_box + 100, f"cm_x_{c_idx}_{r}")
            dy_m = model.NewIntVar(0, 2 * half_box + 100, f"cm_y_{c_idx}_{r}")
            model.AddAbsEquality(dx_m, cx_var[r] - mid_x_t)
            model.AddAbsEquality(dy_m, cy_var[r] - mid_y_t)
            corridor_penalties.extend([dx_m, dy_m])

    # Semantic rule: `adjacent_indicator` (hug the IC body directly!)
    indicator_penalties: list[cp_model.IntVar] = []
    for ind in adjacent_indicator_specs:
        r = ind.get("ref")
        if r not in cx_var:
            continue
        dx_i = model.NewIntVar(0, half_box + 50, f"ind_x_{r}")
        dy_i = model.NewIntVar(0, half_box + 50, f"ind_y_{r}")
        model.AddAbsEquality(dx_i, cx_var[r])
        model.AddAbsEquality(dy_i, cy_var[r])
        indicator_penalties.extend([dx_i, dy_i])

    # Semantic rule: `serviceable` with `between=[ref_a, ref_b]` pulls jumper onto the bridge between upstream & downstream
    between_penalties: list[cp_model.IntVar] = []
    for r, ra, rb in between_specs:
        if r not in cx_var or ra not in fp_by_ref or rb not in fp_by_ref:
            continue
        mx = 0.5 * ((fp_by_ref[ra]["x"] - ax) + (fp_by_ref[rb]["x"] - ax))
        my = 0.5 * ((fp_by_ref[ra]["y"] - ay) + (fp_by_ref[rb]["y"] - ay))
        mx_t = max(-half_box, min(half_box, _to_ticks(mx, grid_mm)))
        my_t = max(-half_box, min(half_box, _to_ticks(my, grid_mm)))
        dx_b = model.NewIntVar(0, 2 * half_box + 100, f"btw_x_{r}")
        dy_b = model.NewIntVar(0, 2 * half_box + 100, f"btw_y_{r}")
        model.AddAbsEquality(dx_b, cx_var[r] - mx_t)
        model.AddAbsEquality(dy_b, cy_var[r] - my_t)
        between_penalties.extend([dx_b, dy_b])

    # -----------------------------------------------------------------------
    # 5. Linear Objective
    # -----------------------------------------------------------------------
    obj_terms: list[cp_model.LinearExpr] = []
    SCALE = 10

    for idx_e, (r1, p1, r2, p2, wgt) in enumerate(local_edges):
        w_int = max(1, int(round(wgt * SCALE)))
        if r1 == anchor_ref and (r2, p2) in pad_x_var and p1 in anchor_pads_local:
            ix_t = _to_ticks(anchor_pads_local[p1][0], grid_mm)
            iy_t = _to_ticks(anchor_pads_local[p1][1], grid_mm)
            dx = model.NewIntVar(0, 2 * half_box + 120, f"edx_{idx_e}")
            dy = model.NewIntVar(0, 2 * half_box + 120, f"edy_{idx_e}")
            model.AddAbsEquality(dx, pad_x_var[(r2, p2)] - ix_t)
            model.AddAbsEquality(dy, pad_y_var[(r2, p2)] - iy_t)
            obj_terms.append(w_int * (dx + dy))
        elif (r1, p1) in pad_x_var and (r2, p2) in pad_x_var:
            dx = model.NewIntVar(0, 2 * half_box + 120, f"edx_{idx_e}")
            dy = model.NewIntVar(0, 2 * half_box + 120, f"edy_{idx_e}")
            model.AddAbsEquality(dx, pad_x_var[(r1, p1)] - pad_x_var[(r2, p2)])
            model.AddAbsEquality(dy, pad_y_var[(r1, p1)] - pad_y_var[(r2, p2)])
            obj_terms.append(w_int * (dx + dy))

    # External net gravity objective (pulls D5/R32/JP1 straight toward J8 CAN_JST, R23/R61 toward J4, etc.!)
    for idx_x, (pref, pnum, ex_mm, ey_mm, w_ext, _) in enumerate(external_pulls):
        if (pref, pnum) not in pad_x_var:
            continue
        ex_t = _to_ticks(ex_mm, grid_mm)
        ey_t = _to_ticks(ey_mm, grid_mm)
        dx = model.NewIntVar(0, 2 * half_box + 200, f"xedx_{idx_x}")
        dy = model.NewIntVar(0, 2 * half_box + 200, f"xedy_{idx_x}")
        model.AddAbsEquality(dx, pad_x_var[(pref, pnum)] - ex_t)
        model.AddAbsEquality(dy, pad_y_var[(pref, pnum)] - ey_t)
        obj_terms.append(max(1, int(round(w_ext * SCALE))) * (dx + dy))

    # Compactness: half-perimeter W + H
    if alpha_compactness > 0:
        min_x = model.NewIntVar(-half_box - 60, half_box + 60, "bb_min_x")
        max_x = model.NewIntVar(-half_box - 60, half_box + 60, "bb_max_x")
        min_y = model.NewIntVar(-half_box - 60, half_box + 60, "bb_min_y")
        max_y = model.NewIntVar(-half_box - 60, half_box + 60, "bb_max_y")
        model.AddMinEquality(min_x, bbox_x0_vars)
        model.AddMaxEquality(max_x, bbox_x1_vars)
        model.AddMinEquality(min_y, bbox_y0_vars)
        model.AddMaxEquality(max_y, bbox_y1_vars)
        obj_terms.append(max(1, int(round(alpha_compactness * SCALE))) * ((max_x - min_x) + (max_y - min_y)))

    # Anti-sprawl tie-breaker
    if gamma_anti_sprawl > 0:
        g_int = max(1, int(round(gamma_anti_sprawl * SCALE)))
        for pf in passive_fps:
            ref = pf["ref"]
            ax_d = model.NewIntVar(0, half_box, f"sp_x_{ref}")
            ay_d = model.NewIntVar(0, half_box, f"sp_y_{ref}")
            model.AddAbsEquality(ax_d, cx_var[ref])
            model.AddAbsEquality(ay_d, cy_var[ref])
            obj_terms.append(g_int * (ax_d + ay_d))

    # Automatic soft pin-side alignment (only when no conflicting external pull or forced side)
    a_x0_t = _to_ticks(anchor_cy[0], grid_mm)
    a_y0_t = _to_ticks(anchor_cy[1], grid_mm)
    a_x1_t = _to_ticks(anchor_cy[2], grid_mm)
    a_y1_t = _to_ticks(anchor_cy[3], grid_mm)
    seen_side_pen: set[tuple[str, str]] = set()
    for idx_e, (r1, p1, r2, p2, wgt) in enumerate(local_edges):
        if r1 != anchor_ref or r2 not in cx_var or p1 not in anchor_pads_local:
            continue
        if r2 in forced_side_by_ref or (r2, p1) in seen_side_pen:
            continue
        seen_side_pen.add((r2, p1))
        px_mm, py_mm, _ = anchor_pads_local[p1]
        d_n = abs(py_mm - anchor_cy[1])
        d_s = abs(anchor_cy[3] - py_mm)
        d_w = abs(px_mm - anchor_cy[0])
        d_e = abs(anchor_cy[2] - px_mm)
        edge = min((("N", d_n), ("S", d_s), ("W", d_w), ("E", d_e)), key=lambda t: t[1])[0]
        viol = model.NewIntVar(0, 2 * half_box + 120, f"sidev_{idx_e}")
        if edge == "N":
            model.Add(viol >= cy_var[r2] - a_y0_t)
        elif edge == "S":
            model.Add(viol >= a_y1_t - cy_var[r2])
        elif edge == "W":
            model.Add(viol >= cx_var[r2] - a_x0_t)
        else:
            model.Add(viol >= a_x1_t - cx_var[r2])
        obj_terms.append(max(1, int(round(1.0 * SCALE))) * viol)

    for ex in decap_excess_vars:
        obj_terms.append(40 * SCALE * ex)
    for cp_v in corridor_penalties:
        obj_terms.append(25 * SCALE * cp_v)
    for ind_v in indicator_penalties:
        obj_terms.append(35 * SCALE * ind_v)
    for btw_v in between_penalties:
        obj_terms.append(22 * SCALE * btw_v)

    model.Minimize(sum(obj_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit_s)
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 42
    status = solver.Solve(model)
    status_name = solver.StatusName(status)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {
            "ok": False,
            "status": status_name,
            "anchor_ref": anchor_ref,
            "error": (
                f"CP-SAT could not find a collision-free placement ({status_name}). "
                "Try relaxing `semantic_rules`, `ic_clearance_mm`, or increasing `search_radius_mm`."
            ),
            "runtime_s": round(time.perf_counter() - t0, 3),
        }

    solved_local: dict[str, tuple[float, float, float]] = {}
    board_transforms: list[dict[str, Any]] = [
        {"ref": anchor_ref, "x": round(ax, 4), "y": round(ay, 4), "rot_deg": a_rot}
    ]
    for pf in passive_fps:
        ref = pf["ref"]
        lx = _from_ticks(solver.Value(cx_var[ref]), grid_mm)
        ly = _from_ticks(solver.Value(cy_var[ref]), grid_mm)
        r_idx = next(k for k in range(4) if solver.Value(rot_bools[ref][k]) == 1)
        rot = float(allowed_rots[r_idx])
        solved_local[ref] = (lx, ly, rot)
        board_transforms.append(
            {
                "ref": ref,
                "x": round(ax + lx, 4),
                "y": round(ay + ly, 4),
                "rot_deg": rot,
                "rel_x": lx,
                "rel_y": ly,
            }
        )

    solved_metrics = _compute_cluster_metrics(
        anchor_fp, passive_fps, solved_local, local_edges, decoupling_pairs, external_obstacles_by_layer
    )

    if solved_metrics["courtyard_overlaps"] or solved_metrics["external_board_overlaps"]:
        return {"ok": False, "reason": "Continuous courtyard collision", "status": status_name,
                "solved_metrics": solved_metrics, "output_pcb": None}
    written_pcb = None
    if output_pcb is not None:
        ops: dict[str, Any] = {"footprints": board_transforms, "fill_zones": refill_zones}
        if create_group:
            ops["groups"] = [{"name": f"CL_{anchor_ref}", "refs": [anchor_ref] + [pf["ref"] for pf in passive_fps]}]
        res_write = apply_board_ops(pcb_path, ops, output_pcb=output_pcb)
        written_pcb = res_write["output_pcb"]

    def _pct_delta(new_v: float, old_v: float) -> float | None:
        if old_v <= 1e-6:
            return None
        return round((new_v - old_v) / old_v * 100.0, 1)

    return {
        "ok": True,
        "status": status_name,
        "runtime_s": round(time.perf_counter() - t0, 3),
        "anchor_ref": anchor_ref,
        "passive_count": len(passive_fps),
        "external_obstacle_count": len(external_obstacles) if respect_board_obstacles else 0,
        "external_net_pulls": len(external_pulls),
        "grid_mm": grid_mm,
        "solved_metrics": solved_metrics,
        "reference_metrics": ref_metrics,
        "vs_reference_pct": {
            "local_wirelength_l1_pct": _pct_delta(
                solved_metrics["local_wirelength_l1_mm"], ref_metrics["local_wirelength_l1_mm"]
            ),
            "bbox_area_pct": _pct_delta(
                solved_metrics["bbox_area_mm2"], ref_metrics["bbox_area_mm2"]
            ),
            "bbox_half_perimeter_pct": _pct_delta(
                solved_metrics["bbox_half_perimeter_mm"], ref_metrics["bbox_half_perimeter_mm"]
            ),
            "crossings_delta": solved_metrics["local_crossings"] - ref_metrics["local_crossings"],
        },
        "placements": board_transforms,
        "output_pcb": written_pcb,
    }


def replicate_cluster_layout(
    pcb_path: str | Path,
    source_anchor: str,
    target_anchor: str,
    ref_map: dict[str, str],
    *,
    target_anchor_xy: list[float] | None = None,
    target_anchor_rot_deg: float | None = None,
    output_pcb: str | Path | None = None,
    group_name: str | None = None,
    refill_zones: bool = True,
) -> dict[str, Any]:
    """Deterministically stamp `source_anchor`'s cluster layout onto an isomorphic `target_anchor`."""
    rich = extract_rich_board(pcb_path)
    fp_by_ref = {fp["ref"]: fp for fp in rich["footprints"]}

    if source_anchor not in fp_by_ref or target_anchor not in fp_by_ref:
        raise ValueError(f"Anchor missing: source={source_anchor}, target={target_anchor}")

    s_anc = fp_by_ref[source_anchor]
    t_anc = fp_by_ref[target_anchor]
    sx, sy, srot = s_anc["x"], s_anc["y"], s_anc["rot_deg"]
    tx = float(target_anchor_xy[0]) if target_anchor_xy else t_anc["x"]
    ty = float(target_anchor_xy[1]) if target_anchor_xy else t_anc["y"]
    trot = float(target_anchor_rot_deg) if target_anchor_rot_deg is not None else t_anc["rot_deg"]
    drot = (trot - srot) % 360.0

    transforms: list[dict[str, Any]] = [
        {"ref": target_anchor, "x": round(tx, 4), "y": round(ty, 4), "rot_deg": trot}
    ]
    for s_ref, t_ref in sorted(ref_map.items(), key=lambda kv: _natural_key(kv[0])):
        if s_ref == source_anchor or t_ref == target_anchor:
            continue
        if s_ref not in fp_by_ref or t_ref not in fp_by_ref:
            continue
        sfp = fp_by_ref[s_ref]
        lx, ly = unrotate_local_xy(sfp["x"] - sx, sfp["y"] - sy, srot)
        rx, ry = rotate_local_xy(lx, ly, trot)
        new_rot = (sfp["rot_deg"] + drot) % 360.0
        transforms.append(
            {
                "ref": t_ref,
                "x": round(tx + rx, 4),
                "y": round(ty + ry, 4),
                "rot_deg": round(new_rot, 2),
                "layer": sfp["layer"],
            }
        )

    written_pcb = None
    if output_pcb is not None:
        ops: dict[str, Any] = {"footprints": transforms, "fill_zones": refill_zones}
        if group_name:
            ops["groups"] = [{"name": group_name, "refs": [t["ref"] for t in transforms]}]
        written_pcb = apply_board_ops(pcb_path, ops, output_pcb=output_pcb)["output_pcb"]

    return {
        "ok": True,
        "source_anchor": source_anchor,
        "target_anchor": target_anchor,
        "delta_rot_deg": drot,
        "replicated_count": len(transforms),
        "placements": transforms,
        "output_pcb": written_pcb,
    }

"""Stage 3: Inter-Group Macro Floorplanner (Netlist-Driven Connector Front-End Docking +
Multi-Start Simulated Annealing + Exact OR-Tools CP-SAT Legalizer) & Fail-Fast EE Audit Gate.

Board-agnostic topological intelligence:
1. Automatic high-speed / RF / differential / clock / power-entry net weighting (`_auto_net_weight`).
2. Automatic 1-hop & 2-hop Connector Front-End Docking (`auto_dock_frontends=True`):
   - ESD/RF/termination passives 1-hop from any edge connector `J*` dock directly at `J*`.
   - Active front-end ICs (PHY, CAN transceiver, RF/GNSS module, BNC/ADC buffers; `< 60` pads)
     1–2 hops from `J*` dock directly inward of `J*` along the board's inward edge normal.
3. Multi-Start SA minimizes exact MST ratsnest crossings + weighted wirelength + docking springs.
4. Exact OR-Tools CP-SAT Macro Legalizer (`AddNoOverlap2D`) guarantees 0 overlaps & strict
   `Edge.Cuts` containment while strongly preserving front-end docking positions.
5. `audit_placement_quality(pcb_path)` enforces mechanical + EE invariants fail-fast.
"""

from __future__ import annotations

import math
import random
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from tools.kicad_pcb_mcp.geometry import _prim_mst, _segments_intersect, is_power_or_gnd_net

from .clustering import _is_gnd_net, _ref_prefix
from .pcbnew_ops import apply_board_ops, extract_rich_board, rotate_local_bbox, rotate_local_xy

_AUTO_NET_WEIGHT_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"(^|/)(RF_|ANT_(?:RF|50R))|_RF($|_)", re.IGNORECASE), 25.0),
    (re.compile(r"(^|/)(ETH_TD|ETH_RD|ETH_TX|ETH_RX|USB_D|CAN_P|CAN_N|CANH|CANL|BNC_|AIN)", re.IGNORECASE), 14.0),
    (re.compile(r"(^|/)(CLK_|OSC|VCXO|10M|50M|HSE|CNV|SAMP_CLK|1PPS|TRIG)", re.IGNORECASE), 10.0),
    (re.compile(r"(^|/)(VBUS|OR_5V|V_ANT|SW_|LX_|LDO_)", re.IGNORECASE), 8.0),
]


def _auto_net_weight(net_name: str, user_weights: dict[str, float]) -> float:
    if net_name in user_weights:
        return float(user_weights[net_name])
    for pat, w in _AUTO_NET_WEIGHT_PATTERNS:
        if pat.search(net_name):
            return w
    return 1.0


def _is_floorplan_signal_net(net_name: str) -> bool:
    """Keep signal nets AND directed power-entry nets (`VBUS_*`, `OR_5V`, `V_ANT*`), excluding solid planes."""
    if not net_name or _is_gnd_net(net_name):
        return False
    leaf = net_name.rsplit("/", 1)[-1].upper()
    if leaf in ("+3V3", "+5V", "+1V8", "+12V", "VDD", "VCC", "VSS"):
        return False
    if any(tok in leaf for tok in ("VBUS", "OR_5V", "V_ANT", "VOUT")):
        return True
    return not is_power_or_gnd_net(net_name)


def _macro_geometry(
    cluster_id: str,
    member_refs: list[str],
    fp_by_ref: dict[str, dict[str, Any]],
    corridor_mm: float,
    locked: bool,
) -> dict[str, Any]:
    """Compute a rigid macro's pivot (bbox center), local bbox, and local signal-net terminal offsets."""
    xs0, ys0, xs1, ys1 = [], [], [], []
    max_pads = 0
    has_connector = False
    has_active_ic = False
    for ref in member_refs:
        fp = fp_by_ref[ref]
        bb = fp["courtyard_bbox_mm"]
        xs0.append(bb[0])
        ys0.append(bb[1])
        xs1.append(bb[2])
        ys1.append(bb[3])
        max_pads = max(max_pads, len(fp.get("pads", [])))
        pref = _ref_prefix(ref)
        if pref in ("J", "P"):
            has_connector = True
        if pref in ("U", "IC"):
            has_active_ic = True

    cx = 0.5 * (min(xs0) + max(xs1))
    cy = 0.5 * (min(ys0) + max(ys1))
    half_c = corridor_mm * 0.5
    local_bb = [
        min(xs0) - cx - half_c,
        min(ys0) - cy - half_c,
        max(xs1) - cx + half_c,
        max(ys1) - cy + half_c,
    ]

    net_pts: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for ref in member_refs:
        fp = fp_by_ref[ref]
        for p in fp.get("pads", []):
            net = p.get("net") or ""
            if not _is_floorplan_signal_net(net):
                continue
            net_pts[net].append((p["x"] - cx, p["y"] - cy))

    net_local_xy = {
        net: (
            sum(pt[0] for pt in pts) / len(pts),
            sum(pt[1] for pt in pts) / len(pts),
        )
        for net, pts in net_pts.items()
    }

    return {
        "cluster_id": cluster_id,
        "members": list(member_refs),
        "orig_cx": cx,
        "orig_cy": cy,
        "local_bb": local_bb,
        "net_local_xy": net_local_xy,
        "locked": locked,
        "is_connector": has_connector,
        "is_active_ic": has_active_ic,
        "max_pads": max_pads,
    }


def _compute_auto_docking_targets(
    macros: list[dict[str, Any]],
    inter_nets: dict[str, list[int]],
    board_bbox: list[float],
) -> dict[int, tuple[float, float, float, str]]:
    """Auto-infer PIN-ALIGNED inward docking targets `(tx, ty, weight, conn_id)` for front-end
    ICs and protection/RF/termination passives connected within 1–2 hops of locked connectors.

    Key fix: Uses the EXACT `(px, py)` centroid of the SHARED PINS on the connector (not the
    connector's body center!). That guarantees:
      - `U18` (`VBUS_CAN` on `J8.4`, LEFT) docks LEFT of `U16` (`CAN_P/N` on `J8.2/3`, RIGHT) -> zero X-crossing!
      - Every BNC buffer (`U10/U11/U12/U20`) docks directly above its BNC's signal pin 3 (`y=124.6`), not barrel tip (`y=150`).
      - 2-hop traversal across series passives (`J1 -> C1 -> U1`, `J3 -> R22 -> U10`) docks the IC right behind the passive!
    """
    bx0, by0, bx1, by1 = board_bbox
    # Build macro adjacency graph keeping track of which shared nets connect (a, b)
    adj_nets: dict[tuple[int, int], list[str]] = defaultdict(list)
    adj: dict[int, set[int]] = defaultdict(set)
    for net, mids in inter_nets.items():
        for a in mids:
            for b in mids:
                if a != b:
                    adj[a].add(b)
                    adj_nets[(a, b)].append(net)

    dock_targets: dict[int, tuple[float, float, float, str]] = {}

    for c_idx, cm in enumerate(macros):
        if not (cm["locked"] and cm["is_connector"]):
            continue
        cx, cy = cm["orig_cx"], cm["orig_cy"]
        cbb = cm["local_bb"]
        dists = {"N": abs(cy - by0), "S": abs(by1 - cy), "W": abs(cx - bx0), "E": abs(bx1 - cx)}
        edge = min(dists, key=lambda k: dists[k])
        inward = {"N": (0.0, 1.0), "S": (0.0, -1.0), "W": (1.0, 0.0), "E": (-1.0, 0.0)}[edge]
        c_inward_edge = {
            "N": cy + cbb[3],
            "S": cy + cbb[1],
            "W": cx + cbb[2],
            "E": cx + cbb[0],
        }[edge]

        def _shared_pin_xy(target_nets: list[str]) -> tuple[float, float]:
            pts = [
                (cx + cm["net_local_xy"][n][0], cy + cm["net_local_xy"][n][1])
                for n in target_nets
                if n in cm["net_local_xy"]
            ]
            if not pts:
                return (cx, cy)
            return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

        def _dock_point(px: float, py: float, mbb: list[float], extra_mm: float) -> tuple[float, float]:
            m_depth = 0.5 * ((mbb[3] - mbb[1]) if edge in ("N", "S") else (mbb[2] - mbb[0]))
            if edge == "N":
                tx = px
                ty = max(py, c_inward_edge) + m_depth + extra_mm
            elif edge == "S":
                tx = px
                ty = min(py, c_inward_edge) - m_depth - extra_mm
            elif edge == "W":
                tx = max(px, c_inward_edge) + m_depth + extra_mm
                ty = py
            else:
                tx = min(px, c_inward_edge) - m_depth - extra_mm
                ty = py
            return (min(max(tx, bx0 + 3.0), bx1 - 3.0), min(max(ty, by0 + 3.0), by1 - 3.0))

        # 1-hop neighbors directly on connector pins
        hop1 = [nb for nb in adj.get(c_idx, ()) if not macros[nb]["locked"] and macros[nb]["max_pads"] < 60]
        # 2-hop front-end ICs across 1-hop series passives (e.g., J1 -> C1 -> U1, J3 -> R22 -> U10)
        hop2_map: dict[int, list[str]] = {}
        for h1 in hop1:
            if not macros[h1]["is_active_ic"]:
                h1_conn_nets = adj_nets[(c_idx, h1)]
                for nb2 in adj.get(h1, ()):
                    if nb2 != c_idx and not macros[nb2]["locked"] and macros[nb2]["is_active_ic"] and macros[nb2]["max_pads"] < 60:
                        hop2_map.setdefault(nb2, []).extend(h1_conn_nets)

        for nb in hop1:
            m = macros[nb]
            px, py = _shared_pin_xy(adj_nets[(c_idx, nb)])
            tx, ty = _dock_point(px, py, m["local_bb"], 1.5 if not m["is_active_ic"] else 3.0)
            w = 24.0 if not m["is_active_ic"] else 22.0
            if nb not in dock_targets or w > dock_targets[nb][2]:
                dock_targets[nb] = (tx, ty, w, cm["cluster_id"])

        for nb2, via_nets in hop2_map.items():
            if nb2 in dock_targets:
                continue
            m = macros[nb2]
            px, py = _shared_pin_xy(via_nets)
            tx, ty = _dock_point(px, py, m["local_bb"], 6.0)
            dock_targets[nb2] = (tx, ty, 20.0, cm["cluster_id"])

    return dock_targets


def _evaluate_floorplan(
    macros: list[dict[str, Any]],
    state: list[tuple[float, float, int]],
    inter_nets: dict[str, list[int]],
    board_bbox: list[float],
    net_weights: dict[str, float],
    zone_targets: dict[str, list[float]],
    dock_targets: dict[int, tuple[float, float, float, str]],
    chain_pairs: list[tuple[int, int, float]],
    mcu_idx: int | None,
    w_cross: float,
    w_wire: float,
    w_overlap: float,
    w_bounds: float,
    w_zone: float,
) -> tuple[float, dict[str, Any]]:
    """Compute total energy and exact metrics (crossings, wirelength, overlap area, out-of-bounds)."""
    n = len(macros)
    bbs: list[list[float]] = []
    for i in range(n):
        cx, cy, rot = state[i]
        lbb = rotate_local_bbox(macros[i]["local_bb"], rot)
        bbs.append([cx + lbb[0], cy + lbb[1], cx + lbb[2], cy + lbb[3]])

    overlap_area = 0.0
    overlap_pairs = 0
    for i in range(n):
        ba = bbs[i]
        for j in range(i + 1, n):
            bb = bbs[j]
            ox = min(ba[2], bb[2]) - max(ba[0], bb[0])
            oy = min(ba[3], bb[3]) - max(ba[1], bb[1])
            if ox > 1e-8 and oy > 1e-8:
                overlap_area += ox * oy
                overlap_pairs += 1

    bx0, by0, bx1, by1 = board_bbox
    oob = 0.0
    for i in range(n):
        if macros[i]["locked"]:
            continue
        ba = bbs[i]
        if ba[0] < bx0:
            oob += (bx0 - ba[0]) ** 2 + (bx0 - ba[0])
        if ba[1] < by0:
            oob += (by0 - ba[1]) ** 2 + (by0 - ba[1])
        if ba[2] > bx1:
            oob += (ba[2] - bx1) ** 2 + (ba[2] - bx1)
        if ba[3] > by1:
            oob += (ba[3] - by1) ** 2 + (ba[3] - by1)

    zone_pen = 0.0
    for i in range(n):
        cid = macros[i]["cluster_id"]
        if cid in zone_targets:
            zx0, zy0, zx1, zy1 = zone_targets[cid]
            cx, cy, _ = state[i]
            if cx < zx0:
                zone_pen += zx0 - cx
            elif cx > zx1:
                zone_pen += cx - zx1
            if cy < zy0:
                zone_pen += zy0 - cy
            elif cy > zy1:
                zone_pen += cy - zy1

    dock_pen = 0.0
    for idx, (tx, ty, dw, _) in dock_targets.items():
        cx, cy, _ = state[idx]
        dock_pen += dw * (abs(cx - tx) + abs(cy - ty))

    # Multi-stage chain cohesion (e.g. Power [U17, U18, U22, U13], Clock [U7, Y1, U9], RF [J1, C1, U1])
    chain_pen = 0.0
    for ia, ib, cw in chain_pairs:
        cxa, cya, _ = state[ia]
        cxb, cyb, _ = state[ib]
        chain_pen += cw * (abs(cxa - cxb) + abs(cya - cyb))

    # Gentle board-centering pull on central host MCU so it sits between North/South subsystems
    mcu_pen = 0.0
    if mcu_idx is not None and not macros[mcu_idx]["locked"]:
        mcx, mcy, _ = state[mcu_idx]
        bx_mid = 0.5 * (bx0 + bx1)
        by_mid = 0.5 * (by0 + by1)
        mcu_pen = 6.0 * (abs(mcx - bx_mid) + abs(mcy - by_mid))

    mst_edges: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
    wire_mm = 0.0
    weighted_wire = 0.0
    for net, mids in inter_nets.items():
        nodes: list[tuple[str, float, float]] = []
        for mid in mids:
            cx, cy, rot = state[mid]
            lx, ly = macros[mid]["net_local_xy"][net]
            rx, ry = rotate_local_xy(lx, ly, rot)
            nodes.append((str(mid), cx + rx, cy + ry))
        wgt = _auto_net_weight(net, net_weights)
        for _, _, p1, p2, dist in _prim_mst(nodes):
            wire_mm += dist
            weighted_wire += wgt * dist
            mst_edges.append((net, p1, p2))

    crossings = 0
    m = len(mst_edges)
    for i in range(m):
        ni, p1, p2 = mst_edges[i]
        for j in range(i + 1, m):
            nj, q1, q2 = mst_edges[j]
            if ni == nj:
                continue
            if _segments_intersect(p1, p2, q1, q2):
                crossings += 1

    energy = (
        w_cross * crossings
        + w_wire * weighted_wire
        + dock_pen
        + chain_pen
        + mcu_pen
        + w_overlap * overlap_area
        + w_bounds * oob
        + w_zone * zone_pen
    )
    return energy, {
        "crossings": crossings,
        "wirelength_mm": round(wire_mm, 2),
        "overlap_area_mm2": round(overlap_area, 3),
        "overlap_pairs": overlap_pairs,
        "out_of_bounds_score": round(oob, 3),
        "zone_penalty_mm": round(zone_pen, 2),
        "docking_penalty": round(dock_pen, 1),
        "energy": round(energy, 2),
    }


def solve_floorplan(
    pcb_path: str | Path,
    clusters: list[dict[str, Any]],
    *,
    locked_clusters: list[str] | None = None,
    board_bbox_mm: list[float] | None = None,
    edge_margin_mm: float = 1.2,
    corridor_mm: float = 0.8,
    grid_mm: float = 0.5,
    zone_targets: dict[str, list[float]] | None = None,
    net_weights: dict[str, float] | None = None,
    chain_groups: list[list[str]] | None = None,
    auto_dock_frontends: bool = True,
    weight_crossings: float = 6.0,
    weight_wirelength: float = 1.0,
    iterations: int = 1200,
    restarts: int = 3,
    seed: int = 42,
    mcu_anchor_cluster: str | None = None,
    output_pcb: str | Path | None = None,
) -> dict[str, Any]:
    """Optimize rigid macro `(x, y, rot)` placement via Netlist-Driven Connector Docking +
    Multi-Start Simulated Annealing + Exact OR-Tools CP-SAT Legalizer.
    """
    t0 = time.perf_counter()
    rich = extract_rich_board(pcb_path)
    fp_by_ref = {fp["ref"]: fp for fp in rich["footprints"]}

    raw_bb = board_bbox_mm or rich.get("board_bbox_mm")
    if not raw_bb:
        raise ValueError("Board outline not found; pass explicit `board_bbox_mm=[x0, y0, x1, y1]`.")
    usable_bb = [
        raw_bb[0] + edge_margin_mm,
        raw_bb[1] + edge_margin_mm,
        raw_bb[2] - edge_margin_mm,
        raw_bb[3] - edge_margin_mm,
    ]
    bw = usable_bb[2] - usable_bb[0]
    bh = usable_bb[3] - usable_bb[1]

    locked_set = set(locked_clusters or [])
    macros: list[dict[str, Any]] = []
    seen, ids = set(), set()
    for c in sorted(clusters, key=lambda x: x["cluster_id"]):
        valid_members = sorted(c.get("members", []))
        if (set(valid_members) - fp_by_ref.keys() or seen.intersection(valid_members)
                or len(valid_members) != len(set(valid_members)) or c["cluster_id"] in ids):
            raise ValueError(f"Unknown member, duplicate ownership or duplicate ID in {c['cluster_id']}")
        seen.update(valid_members)
        ids.add(c["cluster_id"])
        if not valid_members:
            continue
        cid = c["cluster_id"]
        is_locked = cid in locked_set or any(fp_by_ref[r].get("locked", False) for r in valid_members)
        macros.append(_macro_geometry(cid, valid_members, fp_by_ref, corridor_mm, is_locked))

    if len(macros) < 2:
        raise ValueError("Need at least 2 non-empty clusters for macro floorplanning.")

    net_to_macros: dict[str, list[int]] = defaultdict(list)
    for idx, m in enumerate(macros):
        for net in m["net_local_xy"]:
            net_to_macros[net].append(idx)
    inter_nets = {net: mids for net, mids in net_to_macros.items() if len(mids) >= 2}

    nw = net_weights or {}
    zt = zone_targets or {}
    dock_targets = _compute_auto_docking_targets(macros, inter_nets, usable_bb) if auto_dock_frontends else {}

    cid_to_idx = {m["cluster_id"]: i for i, m in enumerate(macros)}
    mcu_idx = cid_to_idx.get(mcu_anchor_cluster) if mcu_anchor_cluster else None

    # Build multi-stage chain pairs `(idx_a, idx_b, weight)` from explicit `chain_groups`
    chain_pairs: list[tuple[int, int, float]] = []
    for grp in chain_groups or []:
        idxs = [cid_to_idx[cid] for cid in grp if cid in cid_to_idx]
        for k in range(len(idxs) - 1):
            chain_pairs.append((idxs[k], idxs[k + 1], 25.0))
        # Also light all-pairs cohesion inside a chain group (keeps 3-4 stage blocks compact)
        for a_i in range(len(idxs)):
            for b_i in range(a_i + 2, len(idxs)):
                chain_pairs.append((idxs[a_i], idxs[b_i], 8.0))

    def _snap(v: float) -> float:
        return round(round(v / grid_mm) * grid_mm, 3)

    def _clamp_center(idx: int, cx: float, cy: float, rot: int) -> tuple[float, float]:
        lbb = rotate_local_bbox(macros[idx]["local_bb"], rot)
        min_cx = usable_bb[0] - lbb[0]
        max_cx = usable_bb[2] - lbb[2]
        min_cy = usable_bb[1] - lbb[1]
        max_cy = usable_bb[3] - lbb[3]
        nx = 0.5 * (usable_bb[0] + usable_bb[2]) if min_cx > max_cx else min(max(cx, min_cx), max_cx)
        ny = 0.5 * (usable_bb[1] + usable_bb[3]) if min_cy > max_cy else min(max(cy, min_cy), max_cy)
        return (_snap(nx), _snap(ny))

    # Smart initial state: start docked front-ends right at their inward connector targets!
    init_state: list[tuple[float, float, int]] = []
    for i, m in enumerate(macros):
        if not m["locked"] and i in dock_targets:
            tx, ty, _, _ = dock_targets[i]
            nx, ny = _clamp_center(i, tx, ty, 0)
            init_state.append((nx, ny, 0))
        else:
            init_state.append((m["orig_cx"], m["orig_cy"], 0))

    _, init_metrics = _evaluate_floorplan(
        macros, init_state, inter_nets, usable_bb, nw, zt, dock_targets, chain_pairs, mcu_idx,
        weight_crossings, weight_wirelength, 250.0, 250.0, 15.0,
    )

    movable = [i for i, m in enumerate(macros) if not m["locked"]]
    def reject(reason, metrics):
        return {"ok": False, "geometry_valid": False, "output_pcb": None, "reason": reason,
                "initial_metrics": init_metrics, "solved_metrics": metrics}

    if not movable:
        if init_metrics["overlap_pairs"]:
            return reject("Locked macro collision", init_metrics)
        return {"ok": True, "geometry_valid": True, "output_pcb": None,
                "note": "All clusters locked.", "initial_metrics": init_metrics, "solved_metrics": init_metrics}

    rng = random.Random(seed)
    best_global_state = list(init_state)
    best_global_e, best_global_metrics = _evaluate_floorplan(
        macros, init_state, inter_nets, usable_bb, nw, zt, dock_targets, chain_pairs, mcu_idx,
        weight_crossings, weight_wirelength, 250.0, 250.0, 15.0,
    )

    for restart in range(max(1, restarts)):
        cur_state = list(init_state)
        if restart > 0:
            for idx in movable:
                rot = rng.choice((0, 90, 180, 270))
                if idx in dock_targets:
                    tx, ty, _, _ = dock_targets[idx]
                    cx, cy = _clamp_center(idx, tx + rng.gauss(0.0, 4.0), ty + rng.gauss(0.0, 4.0), rot)
                else:
                    cx, cy = _clamp_center(
                        idx,
                        rng.uniform(usable_bb[0], usable_bb[2]),
                        rng.uniform(usable_bb[1], usable_bb[3]),
                        rot,
                    )
                cur_state[idx] = (cx, cy, rot)

        cur_e, cur_m = _evaluate_floorplan(
            macros, cur_state, inter_nets, usable_bb, nw, zt, dock_targets, chain_pairs, mcu_idx,
            weight_crossings, weight_wirelength, 250.0, 250.0, 15.0,
        )
        t_start = max(40.0, min(cur_e * 0.12, 2500.0))
        t_end = 0.25

        for step in range(iterations):
            frac = step / max(1, iterations - 1)
            temp = t_start * ((t_end / t_start) ** frac)
            step_scale = max(grid_mm * 2.0, (1.0 - 0.85 * frac) * 0.22 * max(bw, bh))

            cand = list(cur_state)
            move_roll = rng.random()
            if move_roll < 0.60:
                i = rng.choice(movable)
                cx, cy, rot = cand[i]
                nx, ny = _clamp_center(i, cx + rng.gauss(0.0, step_scale), cy + rng.gauss(0.0, step_scale), rot)
                cand[i] = (nx, ny, rot)
            elif move_roll < 0.85:
                i = rng.choice(movable)
                cx, cy, _ = cand[i]
                nrot = rng.choice((0, 90, 180, 270))
                nx, ny = _clamp_center(i, cx, cy, nrot)
                cand[i] = (nx, ny, nrot)
            elif len(movable) >= 2:
                i, j = rng.sample(movable, 2)
                cxi, cyi, roti = cand[i]
                cxj, cyj, rotj = cand[j]
                nxi, nyi = _clamp_center(i, cxj, cyj, roti)
                nxj, nyj = _clamp_center(j, cxi, cyi, rotj)
                cand[i] = (nxi, nyi, roti)
                cand[j] = (nxj, nyj, rotj)

            cand_e, cand_m = _evaluate_floorplan(
                macros, cand, inter_nets, usable_bb, nw, zt, dock_targets, chain_pairs, mcu_idx,
                weight_crossings, weight_wirelength, 250.0, 250.0, 15.0,
            )
            delta = cand_e - cur_e
            if delta <= 0.0 or rng.random() < math.exp(-delta / max(temp, 1e-6)):
                cur_state = cand
                cur_e = cand_e
                cur_m = cand_m
                is_better = (
                    (cand_m["overlap_pairs"] == 0 and best_global_metrics["overlap_pairs"] > 0)
                    or (
                        (cand_m["overlap_pairs"] == 0) == (best_global_metrics["overlap_pairs"] == 0)
                        and cand_e < best_global_e
                    )
                )
                if is_better:
                    best_global_state = list(cand)
                    best_global_e = cand_e
                    best_global_metrics = dict(cand_m)

    # CP-SAT Exact Macro Legalizer (guarantees 0 overlaps & strict Edge.Cuts containment
    # while strongly preserving docked front-end targets & SA positions!)
    if best_global_metrics["overlap_pairs"] > 0 or best_global_metrics["out_of_bounds_score"] > 0:
        from ortools.sat.python import cp_model

        leg_grid = min(0.05, grid_mm)
        if leg_grid <= 0:
            raise ValueError("grid_mm must be positive")

        def lower(mm):
            return math.floor(mm / leg_grid)

        def upper(mm):
            return math.ceil(mm / leg_grid)

        def _lt(mm: float) -> int:
            return int(round(mm / leg_grid))

        lm = cp_model.CpModel()
        lx_vars: dict[int, cp_model.IntVar] = {}
        ly_vars: dict[int, cp_model.IntVar] = {}
        x_ivs, y_ivs = [], []
        bx0_t, by0_t = upper(usable_bb[0]), upper(usable_bb[1])
        bx1_t, by1_t = lower(usable_bb[2]), lower(usable_bb[3])
        leg_obj = []

        for idx in movable:
            cx_sa, cy_sa, rot = best_global_state[idx]
            lbb = rotate_local_bbox(macros[idx]["local_bb"], rot)
            x0_off, y0_off, x1_off, y1_off = lower(lbb[0]), lower(lbb[1]), upper(lbb[2]), upper(lbb[3])
            w_t = max(1, x1_off - x0_off)
            h_t = max(1, y1_off - y0_off)
            lo_x, hi_x = bx0_t - x0_off, bx1_t - x1_off
            lo_y, hi_y = by0_t - y0_off, by1_t - y1_off
            if lo_x > hi_x or lo_y > hi_y:
                return reject(f"Macro does not fit: {macros[idx]['cluster_id']}",
                              {**best_global_metrics, "legalizer_status": "INFEASIBLE"})
            xv = lm.NewIntVar(lo_x, hi_x, f"mx_{idx}")
            yv = lm.NewIntVar(lo_y, hi_y, f"my_{idx}")
            lx_vars[idx] = xv
            ly_vars[idx] = yv
            sx = lm.NewIntVar(bx0_t - 5, bx1_t + 5, f"msx_{idx}")
            sy = lm.NewIntVar(by0_t - 5, by1_t + 5, f"msy_{idx}")
            lm.Add(sx == xv + x0_off)
            lm.Add(sy == yv + y0_off)
            x_ivs.append(lm.NewFixedSizeIntervalVar(sx, w_t, f"mix_{idx}"))
            y_ivs.append(lm.NewFixedSizeIntervalVar(sy, h_t, f"miy_{idx}"))

            # Anchor docked front-ends strongly to their connector target; others to SA target
            if idx in dock_targets:
                tx, ty, _, _ = dock_targets[idx]
                tgt_x, tgt_y, prio_w = _lt(tx), _lt(ty), 6
            else:
                tgt_x, tgt_y, prio_w = _lt(cx_sa), _lt(cy_sa), (3 if macros[idx]["is_active_ic"] else 1)
            dx = lm.NewIntVar(0, abs(bx1_t - bx0_t) + 50, f"mdx_{idx}")
            dy = lm.NewIntVar(0, abs(by1_t - by0_t) + 50, f"mdy_{idx}")
            lm.AddAbsEquality(dx, xv - tgt_x)
            lm.AddAbsEquality(dy, yv - tgt_y)
            leg_obj.append(prio_w * (dx + dy))

        lm.AddNoOverlap2D(x_ivs, y_ivs)

        # Disjunctive non-overlap against every locked macro (connectors & mounting holes)
        for idx in movable:
            _, _, rot = best_global_state[idx]
            lbb = rotate_local_bbox(macros[idx]["local_bb"], rot)
            x0_off, y0_off, x1_off, y1_off = lower(lbb[0]), lower(lbb[1]), upper(lbb[2]), upper(lbb[3])
            xv, yv = lx_vars[idx], ly_vars[idx]
            for j, m_lock in enumerate(macros):
                if not m_lock["locked"]:
                    continue
                lcx, lcy, lrot = best_global_state[j]
                l_bb = rotate_local_bbox(m_lock["local_bb"], lrot)
                ox0, oy0, ox1, oy1 = lower(lcx + l_bb[0]), lower(lcy + l_bb[1]), upper(lcx + l_bb[2]), upper(lcy + l_bb[3])
                bl, br, ba, bb_v = (lm.NewBoolVar(f"l_{idx}_{j}_{k}") for k in range(4))
                lm.Add(xv + x1_off <= ox0).OnlyEnforceIf(bl)
                lm.Add(xv + x0_off >= ox1).OnlyEnforceIf(br)
                lm.Add(yv + y1_off <= oy0).OnlyEnforceIf(ba)
                lm.Add(yv + y0_off >= oy1).OnlyEnforceIf(bb_v)
                lm.AddBoolOr([bl, br, ba, bb_v])

        # Also enforce multi-stage chain proximity directly inside CP-SAT Legalizer!
        for c_i, (ia, ib, cw) in enumerate(chain_pairs):
            if ia in lx_vars and ib in lx_vars:
                cdx = lm.NewIntVar(0, abs(bx1_t - bx0_t) + 50, f"cdx_{c_i}")
                cdy = lm.NewIntVar(0, abs(by1_t - by0_t) + 50, f"cdy_{c_i}")
                lm.AddAbsEquality(cdx, lx_vars[ia] - lx_vars[ib])
                lm.AddAbsEquality(cdy, ly_vars[ia] - ly_vars[ib])
                leg_obj.append(max(2, int(round(cw * 0.4))) * (cdx + cdy))

        # Gently center host MCU in legalizer too
        if mcu_idx is not None and mcu_idx in lx_vars:
            mdx_c = lm.NewIntVar(0, abs(bx1_t - bx0_t) + 50, "mcu_cx")
            mdy_c = lm.NewIntVar(0, abs(by1_t - by0_t) + 50, "mcu_cy")
            lm.AddAbsEquality(mdx_c, lx_vars[mcu_idx] - ((bx0_t + bx1_t) // 2))
            lm.AddAbsEquality(mdy_c, ly_vars[mcu_idx] - ((by0_t + by1_t) // 2))
            leg_obj.append(4 * (mdx_c + mdy_c))

        lm.Minimize(sum(leg_obj))
        lsolver = cp_model.CpSolver()
        lsolver.parameters.max_time_in_seconds = 10.0
        lsolver.parameters.num_search_workers = 1
        lsolver.parameters.random_seed = seed
        lsolver.parameters.max_deterministic_time = 2.0
        lstat = lsolver.Solve(lm)
        best_global_metrics["legalizer_status"] = lsolver.StatusName(lstat)
        if lstat in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            for idx in movable:
                _, _, rot = best_global_state[idx]
                best_global_state[idx] = (
                    round(lsolver.Value(lx_vars[idx]) * leg_grid, 3),
                    round(lsolver.Value(ly_vars[idx]) * leg_grid, 3),
                    rot,
                )
            best_global_e, best_global_metrics = _evaluate_floorplan(
                macros, best_global_state, inter_nets, usable_bb, nw, zt, dock_targets, chain_pairs, mcu_idx,
                weight_crossings, weight_wirelength, 250.0, 250.0, 15.0,
            )
            best_global_metrics["legalizer_status"] = lsolver.StatusName(lstat)

        else:
            return reject("Legalizer did not produce a feasible solution", best_global_metrics)

    if best_global_metrics["overlap_pairs"] or best_global_metrics["out_of_bounds_score"]:
        return reject("Continuous macro geometry failed after legalization", best_global_metrics)

    # Expand macro transforms to member footprints
    fp_transforms: list[dict[str, Any]] = []
    macro_summary: list[dict[str, Any]] = []
    groups_ops: list[dict[str, Any]] = []
    for idx, m in enumerate(macros):
        ncx, ncy, nrot = best_global_state[idx]
        macro_summary.append(
            {
                "cluster_id": m["cluster_id"],
                "locked": m["locked"],
                "docked_to": dock_targets[idx][3] if idx in dock_targets else None,
                "orig_center_mm": [round(m["orig_cx"], 3), round(m["orig_cy"], 3)],
                "new_center_mm": [round(ncx, 3), round(ncy, 3)],
                "delta_rot_deg": nrot,
                "member_count": len(m["members"]),
            }
        )
        groups_ops.append({"name": m["cluster_id"], "refs": m["members"]})
        for ref in m["members"]:
            fp = fp_by_ref[ref]
            lx = fp["x"] - m["orig_cx"]
            ly = fp["y"] - m["orig_cy"]
            rx, ry = rotate_local_xy(lx, ly, nrot)
            fp_transforms.append(
                {
                    "ref": ref,
                    "x": round(ncx + rx, 4),
                    "y": round(ncy + ry, 4),
                    "rot_deg": round((fp["rot_deg"] + nrot) % 360.0, 2),
                }
            )

    pinring_boundary: list[dict[str, Any]] = []
    if mcu_anchor_cluster:
        anc_idx = next((i for i, m in enumerate(macros) if m["cluster_id"] == mcu_anchor_cluster), None)
        if anc_idx is not None:
            acx, acy, _ = best_global_state[anc_idx]
            for i, m in enumerate(macros):
                if i == anc_idx:
                    continue
                shared = sorted(set(m["net_local_xy"]) & set(macros[anc_idx]["net_local_xy"]))
                if not shared:
                    continue
                mcx, mcy, _ = best_global_state[i]
                ang = (math.degrees(math.atan2(mcx - acx, -(mcy - acy))) % 360.0) / 360.0
                pinring_boundary.append({"name": m["cluster_id"], "t": round(ang, 4), "shared_nets": shared})
            pinring_boundary.sort(key=lambda g: g["t"])

    written_pcb = None
    if output_pcb is not None:
        written_pcb = apply_board_ops(
            pcb_path,
            {"footprints": fp_transforms, "groups": groups_ops},
            output_pcb=output_pcb,
        )["output_pcb"]

    return {
        "ok": True,
        "runtime_s": round(time.perf_counter() - t0, 3),
        "geometry_valid": True,
        "macro_count": len(macros),
        "movable_count": len(movable),
        "docked_frontend_count": len(dock_targets),
        "inter_group_net_count": len(inter_nets),
        "initial_metrics": init_metrics,
        "solved_metrics": best_global_metrics,
        "macros": macro_summary,
        "pinring_boundary_groups": pinring_boundary,
        "output_pcb": written_pcb,
    }


# ---------------------------------------------------------------------------
# Fail-Fast Post-Placement Mechanical & EE Audit Gate
# ---------------------------------------------------------------------------
def audit_placement_quality(
    pcb_path: str | Path,
    *,
    pad_edge_min_mm: float = 0.30,
    max_esd_rf_dist_mm: float = 15.0,
    max_frontend_ic_dist_mm: float = 25.0,
) -> dict[str, Any]:
    """Deterministic fail-fast audit checking:
    1. Any pad outside `Edge.Cuts` (or `< pad_edge_min_mm` from board edge).
    2. Pairwise same-layer courtyard overlaps.
    3. 1-hop connector protection/RF/termination passives > `max_esd_rf_dist_mm` from their connector.
    4. 1–2 hop front-end ICs (`< 60` pads) > `max_frontend_ic_dist_mm` from their mated connector.
    """
    rich = extract_rich_board(pcb_path)
    bb = rich.get("board_bbox_mm")
    fps = rich["footprints"]
    fp_by_ref = {f["ref"]: f for f in fps}

    # 1. Pad containment inside Edge.Cuts
    oob_pads: list[dict[str, Any]] = []
    if bb:
        bx0, by0, bx1, by1 = bb
        for fp in fps:
            for p in fp.get("pads", []):
                hw = 0.5 * max(p["w"], p.get("drill_mm", 0.0))
                hh = 0.5 * max(p["h"], p.get("drill_mm", 0.0))
                clr = min(
                    (p["x"] - hw) - bx0,
                    (p["y"] - hh) - by0,
                    bx1 - (p["x"] + hw),
                    by1 - (p["y"] + hh),
                )
                if clr < pad_edge_min_mm:
                    oob_pads.append(
                        {"ref": fp["ref"], "pad": p["num"], "edge_clearance_mm": round(clr, 3)}
                    )

    # 2. Same-layer courtyard overlaps
    overlaps: list[dict[str, Any]] = []
    for i in range(len(fps)):
        fa = fps[i]
        ba = fa["courtyard_bbox_mm"]
        for j in range(i + 1, len(fps)):
            fb = fps[j]
            if fa["layer"] != fb["layer"]:
                continue
            bb_j = fb["courtyard_bbox_mm"]
            ox = min(ba[2], bb_j[2]) - max(ba[0], bb_j[0])
            oy = min(ba[3], bb_j[3]) - max(ba[1], bb_j[1])
            if ox > 0.05 and oy > 0.05:
                overlaps.append({"a": fa["ref"], "b": fb["ref"], "area_mm2": round(ox * oy, 2)})

    # 3 & 4. Netlist-driven connector -> ESD/RF passive & front-end IC proximity checks
    net_to_refs: dict[str, set[str]] = defaultdict(set)
    for fp in fps:
        for p in fp.get("pads", []):
            net = p.get("net") or ""
            if _is_floorplan_signal_net(net):
                net_to_refs[net].add(fp["ref"])
    adj: dict[str, set[str]] = defaultdict(set)
    for rset in net_to_refs.values():
        for r in rset:
            adj[r].update(rset - {r})

    far_passives: list[dict[str, Any]] = []
    far_ics: list[dict[str, Any]] = []
    for fp in fps:
        ref = fp["ref"]
        if _ref_prefix(ref) not in ("J", "P"):
            continue
        for nb in sorted(adj.get(ref, ())):
            nfp = fp_by_ref[nb]
            pref = _ref_prefix(nb)
            # Measure from the actual connector contact, including offset BNC origins.
            contacts = [(p, q) for p in fp["pads"] for q in nfp["pads"]
                        if p["net"] == q["net"] and _is_floorplan_signal_net(p["net"])]
            d = round(min(math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for p,q in contacts), 3)
            if pref in ("D", "R", "C", "L", "JP") and d > max_esd_rf_dist_mm:
                far_passives.append({"connector": ref, "passive": nb, "dist_mm": d})
            elif pref in ("U", "IC") and len(nfp.get("pads", [])) < 60 and d > max_frontend_ic_dist_mm:
                far_ics.append({"connector": ref, "ic": nb, "dist_mm": d})
            # 2-hop front-end IC across a series resistor/cap
            if pref in ("R", "C", "L", "FB"):
                for nb2 in sorted(adj.get(nb, ())):
                    if nb2 == ref:
                        continue
                    nfp2 = fp_by_ref[nb2]
                    if _ref_prefix(nb2) in ("U", "IC") and len(nfp2.get("pads", [])) < 60:
                        onward = {q["net"] for q in nfp["pads"] if _is_floorplan_signal_net(q["net"])}
                        distances = [math.hypot(p["x"] - q["x"], p["y"] - q["y"])
                                     for p,_ in contacts for q in nfp2["pads"]
                                     if q["net"] in onward and q["net"] != p["net"]]
                        if not distances:
                            continue
                        d2 = round(min(distances), 3)
                        if d2 > max_frontend_ic_dist_mm:
                            far_ics.append({"connector": ref, "ic": nb2, "via": nb, "dist_mm": d2})

    # Deduplicate far_ics by (connector, ic)
    seen_ic = set()
    uniq_far_ics = []
    for item in sorted(far_ics, key=lambda x: -x["dist_mm"]):
        k = (item["connector"], item["ic"])
        if k not in seen_ic:
            seen_ic.add(k)
            uniq_far_ics.append(item)

    ok = (not oob_pads) and (not overlaps) and (not far_passives) and (not uniq_far_ics)
    return {
        "ok": ok,
        "pad_oob_count": len(oob_pads),
        "pad_oob_samples": oob_pads[:10],
        "courtyard_overlap_count": len(overlaps),
        "courtyard_overlaps": overlaps[:10],
        "far_connector_passive_count": len(far_passives),
        "far_connector_passives": sorted(far_passives, key=lambda x: -x["dist_mm"])[:15],
        "far_frontend_ic_count": len(uniq_far_ics),
        "far_frontend_ics": uniq_far_ics[:15],
    }

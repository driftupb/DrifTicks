#!/usr/bin/env python3
"""
Deterministic rigid-body PCB_GROUP floorplan optimizer for KiCad 10 (pcbnew).

Supports two modes:
  1. Default (unconstrained): Lock anchor groups by footprint ref (e.g. J3 J4 J5 J11)
     and optimize all remaining groups freely.
  2. --fit-outside-only: Automatically detect the Edge.Cuts boundary, keep all
     groups already inside/straddling Edge.Cuts (plus frame groups containing
     Edge.Cuts) locked in place, and move ONLY the groups currently outside
     Edge.Cuts to fit inside Edge.Cuts without colliding with pre-set groups
     or mounting holes while minimizing inter-group signal crossings & wirelength.

Run with KiCad 10 Python:
  "C:\\Program Files\\KiCad\\10.0\\bin\\python.exe" tools/kicad/solve_group_ratsnest.py ...
"""

import argparse
import fnmatch
import json
import math
import os
import random
import shutil
import subprocess
import sys
import time
from collections import defaultdict

import numpy as np

try:
    import pcbnew
except ImportError:  # Allows `--help` and utility imports outside KiCad's bundled Python
    pcbnew = None


DEFAULT_EXCLUDE_PATTERNS = [
    "GND",
    "VSS",
    "AGND",
    "DGND",
    "PGND",
    "VDD",
    "VCC",
    "+3V3",
    "+1V8",
    "+5V",
    "VBUS*",
    "VBAT*",
    "3V3*",
    "1V8*",
    "5V*",
    "unconnected-*",
]

DEFAULT_LOCK_REFS: list[str] = []


def nm_to_mm(val):
    return float(val) / 1_000_000.0


def mm_to_nm(val):
    return int(round(float(val) * 1_000_000.0))


def is_excluded_net(net_name, patterns):
    """Return (True, matched_pattern) if net_name is empty or matches any exclusion pattern."""
    if not net_name or not net_name.strip():
        return True, "<empty>"
    full = net_name.strip()
    leaf = full.rsplit("/", 1)[-1]
    full_u = full.upper()
    leaf_u = leaf.upper()
    for pat in patterns:
        pat_u = pat.upper()
        if fnmatch.fnmatchcase(full_u, pat_u) or fnmatch.fnmatchcase(leaf_u, pat_u):
            return True, pat
    return False, None


def convex_hull_2d(points):
    """Monotone chain 2D convex hull of [(x, y), ...]."""
    pts = sorted(set((round(float(x), 4), round(float(y), 4)) for x, y in points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def rotate_xy_kicad(rx, ry, deg):
    """Exact KiCad rotation formula for EDA_ANGLE(+deg, DEGREES_T) in screen coords (+X right, +Y down)."""
    rad = math.radians(deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return rx * c + ry * s, -rx * s + ry * c


def make_group_label(idx, fps):
    """Construct a readable group label from main ICs/connectors/LEDs."""
    refs = sorted(fps, key=lambda fp: fp.GetReference())
    priority = []
    for prefix in ("J", "U", "Y", "D", "SW", "JP", "H"):
        for fp in refs:
            r = fp.GetReference()
            v = fp.GetValue()
            if r.startswith(prefix):
                if prefix == "D" and "LED" not in v.upper() and any(
                    f.GetReference().startswith(("U", "J")) for f in refs
                ):
                    continue
                priority.append((r, v))
    if not priority:
        short = ",".join(fp.GetReference() for fp in refs[:3])
        return f"G{idx:02d}:{short}"
    head = []
    for r, v in priority[:3]:
        v_short = v.split("-")[0] if len(v) > 12 else v
        head.append(f"{r}({v_short})")
    if len(priority) > 3:
        head.append(f"+{len(priority)-3}")
    return f"G{idx:02d}: " + " ".join(head)


def footprint_tight_bbox_nm(fp):
    """Tight bbox of a single footprint from courtyards + pads (fallback to body bbox)."""
    minx = miny = 10**18
    maxx = maxy = -10**18
    has_cy = False
    for layer in (pcbnew.F_CrtYd, pcbnew.B_CrtYd):
        poly = fp.GetCourtyard(layer)
        if poly and poly.OutlineCount() > 0:
            b = poly.BBox()
            minx = min(minx, b.GetLeft())
            miny = min(miny, b.GetTop())
            maxx = max(maxx, b.GetRight())
            maxy = max(maxy, b.GetBottom())
            has_cy = True
    if not has_cy:
        b = fp.GetBoundingBox(False, False)
        minx = min(minx, b.GetLeft())
        miny = min(miny, b.GetTop())
        maxx = max(maxx, b.GetRight())
        maxy = max(maxy, b.GetBottom())
    for pad in fp.Pads():
        b = pad.GetBoundingBox()
        minx = min(minx, b.GetLeft())
        miny = min(miny, b.GetTop())
        maxx = max(maxx, b.GetRight())
        maxy = max(maxy, b.GetBottom())
    return minx, miny, maxx, maxy


def extract_group_tight_bbox_and_hull(group):
    """
    Compute tight bounding box (in nm) and local convex hull (in mm relative to pivot)
    from footprints' courtyards + pads + internal tracks/vias/shapes/zones.
    """
    minx = miny = 10**18
    maxx = maxy = -10**18
    corner_pts_nm = []

    def add_rect(l, t, r, bt):
        nonlocal minx, miny, maxx, maxy
        if r <= l and bt <= t:
            return
        minx = min(minx, l)
        miny = min(miny, t)
        maxx = max(maxx, r)
        maxy = max(maxy, bt)
        corner_pts_nm.extend([(l, t), (r, t), (r, bt), (l, bt)])

    for it in group.GetItems():
        if isinstance(it, pcbnew.FOOTPRINT):
            l, t, r, bt = footprint_tight_bbox_nm(it)
            add_rect(l, t, r, bt)
        else:
            b = it.GetBoundingBox()
            if b is not None:
                add_rect(b.GetLeft(), b.GetTop(), b.GetRight(), b.GetBottom())

    cx0_nm = (minx + maxx) // 2
    cy0_nm = (miny + maxy) // 2
    local_pts_mm = [(nm_to_mm(x - cx0_nm), nm_to_mm(y - cy0_nm)) for x, y in corner_pts_nm]
    hull_mm = convex_hull_2d(local_pts_mm)
    return (minx, miny, maxx, maxy), (cx0_nm, cy0_nm), hull_mm


def extract_board_model(
    board,
    lock_refs,
    exclude_patterns,
    allowed_angles,
    include_ungrouped=False,
    fit_outside_only=False,
):
    """Extract rigid-body group models, static obstacles (frame holes), ungrouped items, and inter-group nets."""
    lock_ref_set = set(r.upper() for r in lock_refs)
    groups = list(board.Groups())
    all_fps = list(board.GetFootprints())
    all_tracks = list(board.GetTracks())
    all_drawings = list(board.GetDrawings())
    all_zones = list(board.Zones())

    # Edge.Cuts bounding box across ALL board drawings (whether grouped or ungrouped)
    ec_pts = []
    for d in all_drawings:
        if d.GetLayerName() == "Edge.Cuts":
            b = d.GetBoundingBox()
            ec_pts.append((nm_to_mm(b.GetLeft()), nm_to_mm(b.GetTop()), nm_to_mm(b.GetRight()), nm_to_mm(b.GetBottom())))
    edge_cuts_bbox = None
    if ec_pts:
        edge_cuts_bbox = [
            min(p[0] for p in ec_pts),
            min(p[1] for p in ec_pts),
            max(p[2] for p in ec_pts),
            max(p[3] for p in ec_pts),
        ]

    grouped_uuids = set()
    fp_to_group = {}
    group_models = []
    extra_obstacles = []  # Individual locked obstacle boxes (e.g. H1..H4 inside frame group, or ungrouped interior fps)

    for idx, g in enumerate(groups):
        items = list(g.GetItems())
        g_fps = []
        type_counts = defaultdict(int)
        has_edge_cuts = False
        for it in items:
            grouped_uuids.add(it.m_Uuid.AsString())
            type_counts[type(it).__name__] += 1
            if isinstance(it, pcbnew.FOOTPRINT):
                fp_to_group[it.m_Uuid.AsString()] = idx
                g_fps.append(it)
            elif hasattr(it, "GetLayerName") and it.GetLayerName() == "Edge.Cuts":
                has_edge_cuts = True

        refs = sorted(fp.GetReference() for fp in g_fps)
        (minx, miny, maxx, maxy), (cx0_nm, cy0_nm), hull_mm = extract_group_tight_bbox_and_hull(g)
        x0, y0, x1, y1 = nm_to_mm(minx), nm_to_mm(miny), nm_to_mm(maxx), nm_to_mm(maxy)
        cx0 = nm_to_mm(cx0_nm)
        cy0 = nm_to_mm(cy0_nm)
        label = make_group_label(idx, g_fps)

        # Determine if group is completely outside Edge.Cuts
        outside_edge = False
        if edge_cuts_bbox is not None:
            ex0, ey0, ex1, ey1 = edge_cuts_bbox
            outside_edge = (x1 <= ex0) or (x0 >= ex1) or (y1 <= ey0) or (y0 >= ey1)

        if fit_outside_only:
            if edge_cuts_bbox is None:
                raise RuntimeError("--fit-outside-only requires Edge.Cuts on the board!")
            locked = has_edge_cuts or (not outside_edge)
            lock_matches = ["FRAME(Edge.Cuts)"] if has_edge_cuts else (["INSIDE/EDGE"] if locked else [])
        else:
            lock_matches = [r for r in refs if r.upper() in lock_ref_set]
            locked = has_edge_cuts or bool(lock_matches)
            if has_edge_cuts and "FRAME(Edge.Cuts)" not in lock_matches:
                lock_matches.append("FRAME(Edge.Cuts)")

        # If this is a board-frame group (contains Edge.Cuts), decompose its footprints
        # into individual static obstacles (e.g. corner mounting holes H1..H4) rather than
        # blocking the entire board interior with its bounding box.
        if has_edge_cuts:
            for fp in g_fps:
                fl, ft, fr, fbt = footprint_tight_bbox_nm(fp)
                fx0, fy0, fx1, fy1 = nm_to_mm(fl), nm_to_mm(ft), nm_to_mm(fr), nm_to_mm(fbt)
                extra_obstacles.append({
                    "ref": fp.GetReference(),
                    "value": fp.GetValue(),
                    "cx": 0.5 * (fx0 + fx1),
                    "cy": 0.5 * (fy0 + fy1),
                    "hx": 0.5 * (fx1 - fx0),
                    "hy": 0.5 * (fy1 - fy0),
                    "source": f"G{idx:02d}_frame",
                })

        rot_boxes = []
        for ang in allowed_angles:
            if abs(ang % 90.0) < 1e-9:
                hx0 = nm_to_mm(maxx - minx) * 0.5
                hy0 = nm_to_mm(maxy - miny) * 0.5
                k = int(round(ang / 90.0)) % 4
                if k % 2 == 0:
                    rot_boxes.append((0.0, 0.0, hx0, hy0))
                else:
                    rot_boxes.append((0.0, 0.0, hy0, hx0))
            else:
                rpts = [rotate_xy_kicad(px, py, ang) for px, py in hull_mm]
                xs = [p[0] for p in rpts]
                ys = [p[1] for p in rpts]
                ocx = 0.5 * (min(xs) + max(xs))
                ocy = 0.5 * (min(ys) + max(ys))
                hx = 0.5 * (max(xs) - min(xs))
                hy = 0.5 * (max(ys) - min(ys))
                rot_boxes.append((ocx, ocy, hx, hy))

        group_models.append({
            "id": idx,
            "uuid": g.m_Uuid.AsString(),
            "name": g.GetName(),
            "label": label,
            "refs": refs,
            "key_parts": [
                f"{fp.GetReference()}({fp.GetValue()})"
                for fp in sorted(g_fps, key=lambda f: f.GetReference())
                if not any(fp.GetReference().startswith(p) for p in ("C", "R", "FB", "TP"))
            ],
            "locked": locked,
            "is_frame": has_edge_cuts,
            "outside_edge_init": outside_edge,
            "lock_matches": lock_matches,
            "cx0_nm": cx0_nm,
            "cy0_nm": cy0_nm,
            "cx0": cx0,
            "cy0": cy0,
            "w0": nm_to_mm(maxx - minx),
            "h0": nm_to_mm(maxy - miny),
            "rot_boxes": rot_boxes,
            "item_counts": dict(type_counts),
        })

    # Ungrouped items
    ug_fps = []
    for fp in sorted(all_fps, key=lambda f: f.GetReference()):
        if fp.m_Uuid.AsString() not in grouped_uuids:
            px, py = nm_to_mm(fp.GetPosition().x), nm_to_mm(fp.GetPosition().y)
            ug_fps.append({"ref": fp.GetReference(), "value": fp.GetValue(), "x": px, "y": py})
            if fit_outside_only and edge_cuts_bbox is not None:
                fl, ft, fr, fbt = footprint_tight_bbox_nm(fp)
                fx0, fy0, fx1, fy1 = nm_to_mm(fl), nm_to_mm(ft), nm_to_mm(fr), nm_to_mm(fbt)
                ex0, ey0, ex1, ey1 = edge_cuts_bbox
                if not (fx1 <= ex0 or fx0 >= ex1 or fy1 <= ey0 or fy0 >= ey1):
                    extra_obstacles.append({
                        "ref": fp.GetReference(),
                        "value": fp.GetValue(),
                        "cx": 0.5 * (fx0 + fx1),
                        "cy": 0.5 * (fy0 + fy1),
                        "hx": 0.5 * (fx1 - fx0),
                        "hy": 0.5 * (fy1 - fy0),
                        "source": "ungrouped_interior",
                    })

    ungrouped = {
        "footprints": ug_fps,
        "tracks_vias": sum(1 for t in all_tracks if t.m_Uuid.AsString() not in grouped_uuids),
        "drawings": [
            (type(d).__name__, d.GetLayerName())
            for d in all_drawings
            if d.m_Uuid.AsString() not in grouped_uuids
        ],
        "zones": sum(1 for z in all_zones if z.m_Uuid.AsString() not in grouped_uuids),
    }

    # Collect pads by net and group
    net_group_pads = defaultdict(lambda: defaultdict(list))
    for fp in all_fps:
        gidx = fp_to_group.get(fp.m_Uuid.AsString(), -1)
        for pad in fp.Pads():
            nname = pad.GetNetname()
            px = nm_to_mm(pad.GetPosition().x)
            py = nm_to_mm(pad.GetPosition().y)
            net_group_pads[nname][gidx].append({
                "ref": fp.GetReference(),
                "pad": pad.GetNumber(),
                "x0": px,
                "y0": py,
            })

    included_nets = []
    excluded_nets = []
    ungrouped_only_nets = []
    # Also track non-GND power-rail neighbor links (used only as gentle tie-breaker for 0-signal-net LDOs)
    power_adj = defaultdict(set)

    for nname in sorted(net_group_pads.keys()):
        gmap = net_group_pads[nname]
        real_groups = sorted(g for g in gmap.keys() if g >= 0 and not group_models[g]["is_frame"])
        has_ungrouped = -1 in gmap
        total_pads = sum(len(v) for v in gmap.values())

        if len(real_groups) < 2:
            if len(real_groups) == 1 and has_ungrouped:
                excl, pat = is_excluded_net(nname, exclude_patterns)
                if not excl:
                    ungrouped_only_nets.append({
                        "name": nname,
                        "total_pads": total_pads,
                        "groups": real_groups,
                        "ungrouped_pads": [f"{p['ref']}.{p['pad']}" for p in gmap[-1]],
                    })
                    if not include_ungrouped:
                        continue
                else:
                    excluded_nets.append({
                        "name": nname,
                        "reason": f"pattern:{pat} (also ungrouped)",
                        "total_pads": total_pads,
                        "groups": sorted(gmap.keys()),
                    })
                    continue
            else:
                continue

        excl, pat = is_excluded_net(nname, exclude_patterns)
        if excl:
            excluded_nets.append({
                "name": nname,
                "reason": f"pattern:{pat}",
                "total_pads": total_pads,
                "groups": sorted(gmap.keys()),
            })
            # Record non-GND, non-empty power rail adjacency for 0-signal power blocks (e.g. +1V8 LDO)
            if nname and nname.upper() not in ("GND", "AGND", "DGND", "PGND", "VSS"):
                for a in real_groups:
                    for b in real_groups:
                        if a != b:
                            power_adj[a].add(b)
            continue

        net_groups_data = {}
        active_gids = sorted(g for g in gmap.keys() if (g >= 0 and not group_models[g]["is_frame"]) or (include_ungrouped and g == -1))
        for gid in active_gids:
            plist = gmap[gid]
            if gid >= 0:
                cx0 = group_models[gid]["cx0"]
                cy0 = group_models[gid]["cy0"]
                rot_pads = []
                for ang in allowed_angles:
                    pts = []
                    for p in plist:
                        rx, ry = rotate_xy_kicad(p["x0"] - cx0, p["y0"] - cy0, ang)
                        pts.append((rx, ry))
                    rot_pads.append(pts)
                net_groups_data[gid] = {
                    "pads_meta": [f"{p['ref']}.{p['pad']}" for p in plist],
                    "rot_pads": rot_pads,
                }
            else:
                pts = [(p["x0"], p["y0"]) for p in plist]
                net_groups_data[gid] = {
                    "pads_meta": [f"{p['ref']}.{p['pad']}" for p in plist],
                    "fixed_pads": pts,
                }

        included_nets.append({
            "id": len(included_nets),
            "name": nname,
            "short_name": nname.rsplit("/", 1)[-1],
            "total_pads": sum(len(gmap[g]) for g in active_gids),
            "groups": active_gids,
            "group_pads": net_groups_data,
        })

    return {
        "groups": group_models,
        "extra_obstacles": extra_obstacles,
        "ungrouped": ungrouped,
        "edge_cuts_bbox": edge_cuts_bbox,
        "included_nets": included_nets,
        "excluded_nets": excluded_nets,
        "ungrouped_only_nets": ungrouped_only_nets,
        "power_adj": {k: sorted(v) for k, v in power_adj.items()},
        "allowed_angles": allowed_angles,
        "fit_outside_only": fit_outside_only,
        "board_counts": {
            "footprints": len(all_fps),
            "tracks_vias": len(all_tracks),
            "drawings": len(all_drawings),
            "zones": len(all_zones),
            "groups": len(groups),
        },
    }


def build_mst_edges(model, dx, dy, ang_idx):
    """Fast pure-Python exact inter-group MST edge builder using real rotated pad positions."""
    groups = model["groups"]
    nets = model["included_nets"]
    N = len(groups)
    cx = [groups[i]["cx0"] + dx[i] for i in range(N)]
    cy = [groups[i]["cy0"] + dy[i] for i in range(N)]

    edges_x1 = []
    edges_y1 = []
    edges_x2 = []
    edges_y2 = []
    edges_net = []
    edges_g1 = []
    edges_g2 = []

    for net in nets:
        gids = net["groups"]
        gpads = net["group_pads"]
        k = len(gids)

        if k == 2:
            gA, gB = gids[0], gids[1]
            if gA >= 0:
                cxa, cya = cx[gA], cy[gA]
                pA = [(cxa + rx, cya + ry) for rx, ry in gpads[gA]["rot_pads"][ang_idx[gA]]]
            else:
                pA = gpads[gA]["fixed_pads"]
            if gB >= 0:
                cxb, cyb = cx[gB], cy[gB]
                pB = [(cxb + rx, cyb + ry) for rx, ry in gpads[gB]["rot_pads"][ang_idx[gB]]]
            else:
                pB = gpads[gB]["fixed_pads"]

            best_d2 = 1e30
            bx1 = by1 = bx2 = by2 = 0.0
            for ax, ay in pA:
                for qx, qy in pB:
                    d2 = (ax - qx) * (ax - qx) + (ay - qy) * (ay - qy)
                    if d2 < best_d2:
                        best_d2 = d2
                        bx1, by1, bx2, by2 = ax, ay, qx, qy
            edges_x1.append(bx1)
            edges_y1.append(by1)
            edges_x2.append(bx2)
            edges_y2.append(by2)
            edges_net.append(net["id"])
            edges_g1.append(gA)
            edges_g2.append(gB)
        else:
            world_pads = []
            for gid in gids:
                if gid >= 0:
                    cxg, cyg = cx[gid], cy[gid]
                    world_pads.append([(cxg + rx, cyg + ry) for rx, ry in gpads[gid]["rot_pads"][ang_idx[gid]]])
                else:
                    world_pads.append(gpads[gid]["fixed_pads"])

            cand = []
            for a in range(k):
                pA = world_pads[a]
                for b in range(a + 1, k):
                    pB = world_pads[b]
                    best_d2 = 1e30
                    bx1 = by1 = bx2 = by2 = 0.0
                    for ax, ay in pA:
                        for qx, qy in pB:
                            d2 = (ax - qx) * (ax - qx) + (ay - qy) * (ay - qy)
                            if d2 < best_d2:
                                best_d2 = d2
                                bx1, by1, bx2, by2 = ax, ay, qx, qy
                    cand.append((best_d2, a, b, bx1, by1, bx2, by2))
            cand.sort(key=lambda t: t[0])
            parent = list(range(k))

            def find(u):
                while parent[u] != u:
                    parent[u] = parent[parent[u]]
                    u = parent[u]
                return u

            added = 0
            for _, a, b, bx1, by1, bx2, by2 in cand:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb
                    edges_x1.append(bx1)
                    edges_y1.append(by1)
                    edges_x2.append(bx2)
                    edges_y2.append(by2)
                    edges_net.append(net["id"])
                    edges_g1.append(gids[a])
                    edges_g2.append(gids[b])
                    added += 1
                    if added == k - 1:
                        break

    return edges_x1, edges_y1, edges_x2, edges_y2, edges_net, edges_g1, edges_g2


def compute_crossings_fast(x1, y1, x2, y2, net_ids):
    """Exact segment-segment crossing count between segments of DIFFERENT nets."""
    E = len(x1)
    if E <= 1:
        return 0
    eps = 1e-9
    cnt = 0
    minx = [a if a < b else b for a, b in zip(x1, x2)]
    maxx = [b if a < b else a for a, b in zip(x1, x2)]
    miny = [a if a < b else b for a, b in zip(y1, y2)]
    maxy = [b if a < b else a for a, b in zip(y1, y2)]
    dx_e = [b - a for a, b in zip(x1, x2)]
    dy_e = [b - a for a, b in zip(y1, y2)]

    for i in range(E - 1):
        amx = maxx[i] + eps
        anx = minx[i] - eps
        amy = maxy[i] + eps
        any_ = miny[i] - eps
        ax1, ay1, ax2, ay2 = x1[i], y1[i], x2[i], y2[i]
        abx, aby = dx_e[i], dy_e[i]
        ni = net_ids[i]
        for j in range(i + 1, E):
            if net_ids[j] == ni:
                continue
            if amx < minx[j] or maxx[j] < anx or amy < miny[j] or maxy[j] < any_:
                continue
            bx1, by1 = x1[j], y1[j]
            cdx, cdy = dx_e[j], dy_e[j]
            d1 = cdx * (ay1 - by1) - cdy * (ax1 - bx1)
            d2 = cdx * (ay2 - by1) - cdy * (ax2 - bx1)
            if d1 * d2 > eps:
                continue
            d3 = abx * (by1 - ay1) - aby * (bx1 - ax1)
            d4 = abx * (y2[j] - ay1) - aby * (x2[j] - ax1)
            if d3 * d4 <= eps:
                cnt += 1
    return cnt


def get_crossing_details(x1, y1, x2, y2, net_ids):
    """Return list of (i, j, ix, iy) for every crossing pair i < j of distinct nets."""
    E = len(x1)
    crossings = []
    eps = 1e-9
    for i in range(E):
        ax1, ay1, ax2, ay2 = x1[i], y1[i], x2[i], y2[i]
        aminx, amaxx = (ax1, ax2) if ax1 <= ax2 else (ax2, ax1)
        aminy, amaxy = (ay1, ay2) if ay1 <= ay2 else (ay2, ay1)
        abx, aby = ax2 - ax1, ay2 - ay1
        ni = net_ids[i]
        for j in range(i + 1, E):
            if net_ids[j] == ni:
                continue
            bx1, by1, bx2, by2 = x1[j], y1[j], x2[j], y2[j]
            if amaxx < min(bx1, bx2) - eps or max(bx1, bx2) < aminx - eps:
                continue
            if amaxy < min(by1, by2) - eps or max(by1, by2) < aminy - eps:
                continue
            cdx, cdy = bx2 - bx1, by2 - by1
            d1 = cdx * (ay1 - by1) - cdy * (ax1 - bx1)
            d2 = cdx * (ay2 - by1) - cdy * (ax2 - bx1)
            d3 = abx * (by1 - ay1) - aby * (bx1 - ax1)
            d4 = abx * (by2 - ay1) - aby * (bx2 - ax1)
            if d1 * d2 <= eps and d3 * d4 <= eps:
                denom = abx * cdy - aby * cdx
                if abs(denom) > 1e-12:
                    t = ((bx1 - ax1) * cdy - (by1 - ay1) * cdx) / denom
                    ix = ax1 + t * abx
                    iy = ay1 + t * aby
                else:
                    ix = 0.5 * (max(aminx, min(bx1, bx2)) + min(amaxx, max(bx1, bx2)))
                    iy = 0.5 * (max(aminy, min(by1, by2)) + min(amaxy, max(by1, by2)))
                crossings.append((i, j, float(ix), float(iy)))
    return crossings


def compute_boxes_and_overlaps(model, dx, dy, ang_idx, margin, edge_margin=1.0):
    """
    Compute current tight AABB (cx, cy, hx, hy) for all groups, overlap metrics
    (skipping frame groups & locked-vs-locked pairs, and checking static extra_obstacles
    like mounting holes H1..H4), plus Edge.Cuts boundary violations when fit_outside_only=True.
    Returns (bcx, bcy, bhx, bhy, ovl_count, ovl_area, ovl_depth, edge_out_cnt, edge_viol).
    """
    groups = model["groups"]
    N = len(groups)
    bcx = [0.0] * N
    bcy = [0.0] * N
    bhx = [0.0] * N
    bhy = [0.0] * N
    locked = [g["locked"] for g in groups]
    is_frame = [g["is_frame"] for g in groups]

    for i in range(N):
        g = groups[i]
        ocx, ocy, hx, hy = g["rot_boxes"][ang_idx[i]]
        bcx[i] = g["cx0"] + dx[i] + ocx
        bcy[i] = g["cy0"] + dy[i] + ocy
        bhx[i] = hx
        bhy[i] = hy

    ovl_count = 0
    ovl_area = 0.0
    ovl_depth = 0.0

    # Group-vs-group overlaps (at least one must be FREE; ignore frame groups & locked-vs-locked)
    for i in range(N):
        if is_frame[i]:
            continue
        cxi, cyi = bcx[i], bcy[i]
        hxi, hyi = bhx[i] + margin, bhy[i] + margin
        for j in range(i + 1, N):
            if is_frame[j]:
                continue
            if locked[i] and locked[j]:
                continue
            ox = hxi + bhx[j] - abs(cxi - bcx[j])
            if ox > 1e-6:
                oy = hyi + bhy[j] - abs(cyi - bcy[j])
                if oy > 1e-6:
                    ovl_count += 1
                    ovl_area += ox * oy
                    ovl_depth += ox if ox < oy else oy

    # Free-group vs static extra_obstacles (e.g. H1..H4 mounting holes inside frame group)
    extra_obs = model["extra_obstacles"]
    if extra_obs:
        for i in range(N):
            if locked[i] or is_frame[i]:
                continue
            cxi, cyi = bcx[i], bcy[i]
            hxi, hyi = bhx[i] + margin, bhy[i] + margin
            for obs in extra_obs:
                ox = hxi + obs["hx"] - abs(cxi - obs["cx"])
                if ox > 1e-6:
                    oy = hyi + obs["hy"] - abs(cyi - obs["cy"])
                    if oy > 1e-6:
                        ovl_count += 1
                        ovl_area += ox * oy
                        ovl_depth += ox if ox < oy else oy

    # Edge.Cuts containment for FREE groups when fit_outside_only is enabled
    edge_out_cnt = 0
    edge_viol = 0.0
    if model["fit_outside_only"] and model["edge_cuts_bbox"] is not None:
        ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
        ix0 = ex0 + edge_margin
        iy0 = ey0 + edge_margin
        ix1 = ex1 - edge_margin
        iy1 = ey1 - edge_margin
        for i in range(N):
            if locked[i] or is_frame[i]:
                continue
            vx = 0.0
            vy = 0.0
            l = bcx[i] - bhx[i]
            r = bcx[i] + bhx[i]
            t = bcy[i] - bhy[i]
            b = bcy[i] + bhy[i]
            if l < ix0:
                vx += ix0 - l
            if r > ix1:
                vx += r - ix1
            if t < iy0:
                vy += iy0 - t
            if b > iy1:
                vy += b - iy1
            if vx > 1e-6 or vy > 1e-6:
                edge_out_cnt += 1
                edge_viol += vx + vy

    return bcx, bcy, bhx, bhy, ovl_count, ovl_area, ovl_depth, edge_out_cnt, edge_viol


def count_wire_through_boxes(x1, y1, x2, y2, g1s, g2s, bcx, bcy, bhx, bhy, is_frame):
    """Count inter-group MST segments passing through tight bbox of unrelated non-frame third group."""
    E = len(x1)
    N = len(bcx)
    if E == 0 or N <= 2:
        return 0
    shrink = 0.2
    xmins = [bcx[i] - max(bhx[i] - shrink, 0.1) for i in range(N)]
    xmaxs = [bcx[i] + max(bhx[i] - shrink, 0.1) for i in range(N)]
    ymins = [bcy[i] - max(bhy[i] - shrink, 0.1) for i in range(N)]
    ymaxs = [bcy[i] + max(bhy[i] - shrink, 0.1) for i in range(N)]

    cnt = 0
    for e in range(E):
        sx, sy = x1[e], y1[e]
        ex, ey = x2[e], y2[e]
        edx, edy = ex - sx, ey - sy
        emin_x = sx if sx < ex else ex
        emax_x = ex if sx < ex else sx
        emin_y = sy if sy < ey else ey
        emax_y = ey if sy < ey else sy
        ga, gb = g1s[e], g2s[e]
        inv_x = (1.0 / edx) if abs(edx) > 1e-12 else 0.0
        inv_y = (1.0 / edy) if abs(edy) > 1e-12 else 0.0
        for g in range(N):
            if g == ga or g == gb or is_frame[g]:
                continue
            if emax_x < xmins[g] or emin_x > xmaxs[g] or emax_y < ymins[g] or emin_y > ymaxs[g]:
                continue
            if inv_x != 0.0:
                tx1 = (xmins[g] - sx) * inv_x
                tx2 = (xmaxs[g] - sx) * inv_x
                if tx1 > tx2:
                    tx1, tx2 = tx2, tx1
            else:
                if sx < xmins[g] or sx > xmaxs[g]:
                    continue
                tx1, tx2 = 0.0, 1.0
            if inv_y != 0.0:
                ty1 = (ymins[g] - sy) * inv_y
                ty2 = (ymaxs[g] - sy) * inv_y
                if ty1 > ty2:
                    ty1, ty2 = ty2, ty1
            else:
                if sy < ymins[g] or sy > ymaxs[g]:
                    continue
                ty1, ty2 = 0.0, 1.0
            t_enter = tx1 if tx1 > ty1 else ty1
            if t_enter < 0.0:
                t_enter = 0.0
            t_exit = tx2 if tx2 < ty2 else ty2
            if t_exit > 1.0:
                t_exit = 1.0
            if t_exit > t_enter + 1e-6:
                cnt += 1
    return cnt


class FloorplanEvaluator:
    def __init__(
        self,
        model,
        margin=2.0,
        edge_margin=1.0,
        w_cross=1000.0,
        w_len=1.0,
        w_box_cross=15.0,
        metric="euclidean",
    ):
        self.model = model
        self.margin = margin
        self.edge_margin = edge_margin
        self.w_cross = w_cross
        self.w_len = w_len
        self.w_box_cross = w_box_cross
        self.metric = metric
        self.is_frame = [g["is_frame"] for g in model["groups"]]

        N = len(model["groups"])
        adj = defaultdict(set)
        deg = [0] * N
        for net in model["included_nets"]:
            gids = [g for g in net["groups"] if g >= 0]
            for a in gids:
                for b in gids:
                    if a != b:
                        adj[a].add(b)
                        deg[a] += 1
        self.adj = adj
        self.deg = deg

        locked_ids = [g["id"] for g in model["groups"] if g["locked"] and not g["is_frame"]]
        visited = set(locked_ids)
        stack = list(locked_ids)
        while stack:
            u = stack.pop()
            for v in adj[u]:
                if v not in visited:
                    visited.add(v)
                    stack.append(v)
        self.main_component = visited
        self.isolated_groups = [i for i in range(N) if i not in visited and not self.is_frame[i]]

        if model["fit_outside_only"] and model["edge_cuts_bbox"] is not None:
            ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
            self.anchor_x = 0.5 * (ex0 + ex1)
            self.anchor_y = 0.5 * (ey0 + ey1)
        elif locked_ids:
            self.anchor_x = float(np.mean([model["groups"][i]["cx0"] for i in locked_ids]))
            self.anchor_y = float(np.min([model["groups"][i]["cy0"] for i in locked_ids])) - 45.0
        else:
            self.anchor_x = float(np.mean([g["cx0"] for g in model["groups"]]))
            self.anchor_y = float(np.mean([g["cy0"] for g in model["groups"]]))

    def evaluate(self, dx, dy, ang_idx, include_box_cross=True, ovl_scale=1.0):
        bcx, bcy, bhx, bhy, ovl_cnt, ovl_area, ovl_depth, edge_out_cnt, edge_viol = compute_boxes_and_overlaps(
            self.model, dx, dy, ang_idx, self.margin, self.edge_margin
        )
        x1, y1, x2, y2, net_ids, g1s, g2s = build_mst_edges(self.model, dx, dy, ang_idx)
        crossings = compute_crossings_fast(x1, y1, x2, y2, net_ids)

        euclid_len = 0.0
        manh_len = 0.0
        for ax, ay, bx, by in zip(x1, y1, x2, y2):
            adx = abs(bx - ax)
            ady = abs(by - ay)
            euclid_len += math.hypot(adx, ady)
            manh_len += adx + ady
        wl = manh_len if self.metric == "manhattan" else euclid_len

        box_cross = 0
        if include_box_cross and self.w_box_cross > 0.0:
            box_cross = count_wire_through_boxes(x1, y1, x2, y2, g1s, g2s, bcx, bcy, bhx, bhy, self.is_frame)

        # Tie-breaker for 0-signal-net groups (e.g. +1V8 LDO): attract gently toward their power-rail neighbors
        iso_pen = 0.0
        if self.isolated_groups:
            power_adj = self.model.get("power_adj", {})
            for gid in self.isolated_groups:
                pnbrs = power_adj.get(gid, [])
                if pnbrs and self.model["fit_outside_only"]:
                    for nb in pnbrs:
                        iso_pen += 0.35 * math.hypot(bcx[gid] - bcx[nb], bcy[gid] - bcy[nb])
                else:
                    iso_pen += 0.25 * math.hypot(bcx[gid] - (self.anchor_x - 35.0), bcy[gid] - (self.anchor_y - 35.0))

        compact_pen = 0.0
        if not self.model["fit_outside_only"]:
            non_fr = [i for i in range(len(bcx)) if not self.is_frame[i]]
            minx = min(bcx[i] - bhx[i] for i in non_fr)
            maxx = max(bcx[i] + bhx[i] for i in non_fr)
            miny = min(bcy[i] - bhy[i] for i in non_fr)
            maxy = max(bcy[i] + bhy[i] for i in non_fr)
            compact_pen = 0.05 * ((maxx - minx) + (maxy - miny))

        ovl_pen = 0.0
        if ovl_cnt > 0:
            ovl_pen = ovl_scale * (60000.0 * ovl_cnt + 2000.0 * ovl_area + 5000.0 * ovl_depth)

        edge_pen = 0.0
        if edge_out_cnt > 0:
            edge_pen = ovl_scale * (50000.0 * edge_out_cnt + 5000.0 * edge_viol)

        cost = (
            ovl_pen
            + edge_pen
            + self.w_cross * crossings
            + self.w_box_cross * box_cross
            + self.w_len * wl
            + iso_pen
            + compact_pen
        )
        return {
            "cost": cost,
            "crossings": crossings,
            "box_cross": box_cross,
            "euclid_len": euclid_len,
            "manh_len": manh_len,
            "ovl_cnt": ovl_cnt,
            "ovl_area": ovl_area,
            "edge_out_cnt": edge_out_cnt,
            "edge_viol": edge_viol,
        }


def resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin=1.0, max_iter=300):
    """Deterministic minimum-translation-vector overlap removal + Edge.Cuts clamping keeping locked groups fixed."""
    groups = model["groups"]
    N = len(groups)
    dx = dx.copy()
    dy = dy.copy()
    locked = [g["locked"] for g in groups]
    is_frame = [g["is_frame"] for g in groups]
    extra_obs = model["extra_obstacles"]
    fit_edge = model["fit_outside_only"] and model["edge_cuts_bbox"] is not None
    if fit_edge:
        ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
        ix0, iy0 = ex0 + edge_margin, ey0 + edge_margin
        ix1, iy1 = ex1 - edge_margin, ey1 - edge_margin

    for _ in range(max_iter):
        bcx, bcy, bhx, bhy, ovl_cnt, _, _, edge_out_cnt, _ = compute_boxes_and_overlaps(
            model, dx, dy, ang_idx, margin, edge_margin
        )
        if ovl_cnt == 0 and edge_out_cnt == 0:
            break
        moved = False

        # Clamp free groups inside Edge.Cuts first
        if fit_edge:
            for i in range(N):
                if locked[i] or is_frame[i]:
                    continue
                if bcx[i] - bhx[i] < ix0:
                    shift = ix0 - (bcx[i] - bhx[i])
                    dx[i] += shift
                    bcx[i] += shift
                    moved = True
                elif bcx[i] + bhx[i] > ix1:
                    shift = ix1 - (bcx[i] + bhx[i])
                    dx[i] += shift
                    bcx[i] += shift
                    moved = True
                if bcy[i] - bhy[i] < iy0:
                    shift = iy0 - (bcy[i] - bhy[i])
                    dy[i] += shift
                    bcy[i] += shift
                    moved = True
                elif bcy[i] + bhy[i] > iy1:
                    shift = iy1 - (bcy[i] + bhy[i])
                    dy[i] += shift
                    bcy[i] += shift
                    moved = True

        # Push free groups away from static extra_obstacles (H1..H4)
        for i in range(N):
            if locked[i] or is_frame[i]:
                continue
            for obs in extra_obs:
                ddx = bcx[i] - obs["cx"]
                ddy = bcy[i] - obs["cy"]
                ox = (bhx[i] + obs["hx"] + margin + 0.05) - abs(ddx)
                oy = (bhy[i] + obs["hy"] + margin + 0.05) - abs(ddy)
                if ox > 0 and oy > 0:
                    moved = True
                    if ox < oy:
                        sgn = 1.0 if ddx >= 0 else -1.0
                        dx[i] += sgn * ox
                        bcx[i] += sgn * ox
                    else:
                        sgn = 1.0 if ddy >= 0 else -1.0
                        dy[i] += sgn * oy
                        bcy[i] += sgn * oy

        # Push overlapping non-frame group pairs apart (skipping locked-vs-locked)
        for i in range(N):
            if is_frame[i]:
                continue
            for j in range(i + 1, N):
                if is_frame[j] or (locked[i] and locked[j]):
                    continue
                ddx = bcx[j] - bcx[i]
                ddy = bcy[j] - bcy[i]
                ox = (bhx[i] + bhx[j] + margin + 0.05) - abs(ddx)
                oy = (bhy[i] + bhy[j] + margin + 0.05) - abs(ddy)
                if ox > 0 and oy > 0:
                    moved = True
                    if ox < oy:
                        sgn = 1.0 if ddx >= 0 else -1.0
                        if abs(ddx) < 1e-6:
                            sgn = 1.0 if (i + j) % 2 == 0 else -1.0
                        push = ox * 0.52
                        if locked[i]:
                            dx[j] += sgn * ox
                            bcx[j] += sgn * ox
                        elif locked[j]:
                            dx[i] -= sgn * ox
                            bcx[i] -= sgn * ox
                        else:
                            dx[i] -= sgn * push
                            dx[j] += sgn * push
                            bcx[i] -= sgn * push
                            bcx[j] += sgn * push
                    else:
                        sgn = 1.0 if ddy >= 0 else -1.0
                        if abs(ddy) < 1e-6:
                            sgn = -1.0
                        push = oy * 0.52
                        if locked[i]:
                            dy[j] += sgn * oy
                            bcy[j] += sgn * oy
                        elif locked[j]:
                            dy[i] -= sgn * oy
                            bcy[i] -= sgn * oy
                        else:
                            dy[i] -= sgn * push
                            dy[j] += sgn * push
                            bcy[i] -= sgn * push
                            bcy[j] += sgn * push
        if not moved:
            break
    return dx, dy


def build_cavity_fit_constructive(model, evaluator, margin, edge_margin, hub_angle_idx, order_seed=0):
    """
    Stage 1 for --fit-outside-only:
    Deterministically scans open collision-free interior cavities inside Edge.Cuts
    (at 1.0 mm resolution) to place each free group sequentially (highest degree/largest first)
    at the lowest-cost collision-free interior slot.
    """
    groups = model["groups"]
    N = len(groups)
    n_ang = len(model["allowed_angles"])
    locked = [g["locked"] for g in groups]
    is_frame = [g["is_frame"] for g in groups]
    free_ids = [i for i in range(N) if not locked[i] and not is_frame[i]]
    ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]

    dx = np.zeros(N, dtype=np.float64)
    dy = np.zeros(N, dtype=np.float64)
    ang_idx = np.zeros(N, dtype=np.int32)

    hub_id = max(free_ids, key=lambda i: (evaluator.deg[i], groups[i]["w0"] * groups[i]["h0"]))
    ang_idx[hub_id] = hub_angle_idx

    # Build static obstacle list (all locked non-frame groups + extra_obstacles like H1..H4)
    static_obs = []
    for i in range(N):
        if locked[i] and not is_frame[i]:
            ocx, ocy, hx, hy = groups[i]["rot_boxes"][0]
            static_obs.append((groups[i]["cx0"] + ocx, groups[i]["cy0"] + ocy, hx, hy))
    for obs in model["extra_obstacles"]:
        static_obs.append((obs["cx"], obs["cy"], obs["hx"], obs["hy"]))

    # Order free groups: hub first, then by (signal degree, area) descending (with slight shuffle for order_seed > 0)
    rest = [g for g in free_ids if g != hub_id]
    rest.sort(key=lambda i: (-evaluator.deg[i], -(groups[i]["w0"] * groups[i]["h0"]), i))
    if order_seed > 0:
        rrng = random.Random(order_seed)
        rrng.shuffle(rest)
    place_order = [hub_id] + rest

    placed_obs = list(static_obs)
    placed_ids = set(i for i in range(N) if locked[i] and not is_frame[i])

    # Precompute neighbor centroids as attraction targets for greedy cavity scoring
    def target_xy(gid):
        nbrs = [u for u in evaluator.adj.get(gid, []) if u in placed_ids]
        if not nbrs:
            nbrs = [u for u in model.get("power_adj", {}).get(gid, []) if u in placed_ids]
        if not nbrs:
            return 0.5 * (ex0 + ex1), 0.5 * (ey0 + ey1)
        tx = sum(groups[u]["cx0"] + dx[u] for u in nbrs) / len(nbrs)
        ty = sum(groups[u]["cy0"] + dy[u] for u in nbrs) / len(nbrs)
        return tx, ty

    grid_step = 1.5
    for gid in place_order:
        tx, ty = target_xy(gid)
        ang_choices = [hub_angle_idx] if gid == hub_id else list(range(n_ang))
        best_slot = None

        for a in ang_choices:
            ocx, ocy, hx, hy = groups[gid]["rot_boxes"][a]
            xmin = ex0 + edge_margin + hx
            xmax = ex1 - edge_margin - hx
            ymin = ey0 + edge_margin + hy
            ymax = ey1 - edge_margin - hy
            if xmin > xmax or ymin > ymax:
                continue

            xs = np.arange(xmin, xmax + 1e-6, grid_step)
            ys = np.arange(ymin, ymax + 1e-6, grid_step)
            for cx_c in xs:
                for cy_c in ys:
                    # Check collision against placed_obs
                    ok = True
                    for ox_c, oy_c, ohx, ohy in placed_obs:
                        if abs(cx_c - ox_c) < (hx + ohx + margin - 1e-6) and abs(cy_c - oy_c) < (hy + ohy + margin - 1e-6):
                            ok = False
                            break
                    if not ok:
                        continue
                    # Score candidate: distance to connected placed neighbors (plus tie-break toward interior)
                    d_score = math.hypot(cx_c - tx, cy_c - ty)
                    if best_slot is None or d_score < best_slot[0]:
                        best_slot = (d_score, float(cx_c), float(cy_c), a, ocx, ocy, hx, hy)

        if best_slot is not None:
            _, cx_w, cy_w, a_w, ocx, ocy, hx, hy = best_slot
            dx[gid] = cx_w - groups[gid]["cx0"] - ocx
            dy[gid] = cy_w - groups[gid]["cy0"] - ocy
            ang_idx[gid] = a_w
            placed_obs.append((cx_w, cy_w, hx, hy))
        else:
            # Fallback if cavity full: place at target and let resolve_overlaps handle best-effort
            dx[gid] = tx - groups[gid]["cx0"]
            dy[gid] = ty - groups[gid]["cy0"]
        placed_ids.add(gid)

    dx, dy = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin)

    # Greedy rotation sweep on non-hub free groups
    for gid in rest:
        best_a = ang_idx[gid]
        best_c = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False)["cost"]
        for a in range(n_ang):
            ang_idx[gid] = a
            tx, ty = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin, max_iter=60)
            c = evaluator.evaluate(tx, ty, ang_idx, include_box_cross=False)["cost"]
            if c < best_c:
                best_c = c
                best_a = a
        ang_idx[gid] = best_a
        dx, dy = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin, max_iter=60)

    return dx, dy, ang_idx, hub_id


def build_pin_angle_constructive(model, evaluator, margin, hub_angle_idx):
    """Stage 1 (Pin-Angle Guided) for unconstrained mode."""
    groups = model["groups"]
    N = len(groups)
    n_ang = len(model["allowed_angles"])
    locked = [g["locked"] for g in groups]
    is_frame = [g["is_frame"] for g in groups]
    free_ids = [i for i in range(N) if not locked[i] and not is_frame[i]]
    hub_id = max(free_ids, key=lambda i: evaluator.deg[i])

    dx = np.zeros(N, dtype=np.float64)
    dy = np.zeros(N, dtype=np.float64)
    ang_idx = np.zeros(N, dtype=np.int32)
    ang_idx[hub_id] = hub_angle_idx

    locked_ids = [i for i in range(N) if locked[i] and not is_frame[i]]
    if locked_ids:
        bnc_x = float(np.mean([groups[i]["cx0"] for i in locked_ids]))
        bnc_top = float(min(groups[i]["cy0"] - groups[i]["h0"] * 0.5 for i in locked_ids))
    else:
        bnc_x = float(np.mean([g["cx0"] for g in groups]))
        bnc_top = float(np.mean([g["cy0"] for g in groups]))

    _, _, hub_hx, hub_hy = groups[hub_id]["rot_boxes"][hub_angle_idx]
    hub_cx = bnc_x - 5.0
    hub_cy = bnc_top - hub_hy - margin - 14.0
    dx[hub_id] = hub_cx - groups[hub_id]["cx0"]
    dy[hub_id] = hub_cy - groups[hub_id]["cy0"]

    hub_nbr_vecs = defaultdict(list)
    for net in model["included_nets"]:
        gids = net["groups"]
        if hub_id in gids:
            hpads = net["group_pads"][hub_id]["rot_pads"][hub_angle_idx]
            hmx = sum(p[0] for p in hpads) / len(hpads)
            hmy = sum(p[1] for p in hpads) / len(hpads)
            for g in gids:
                if g >= 0 and g != hub_id and not locked[g]:
                    hub_nbr_vecs[g].append((hmx, hmy))

    placed = set(locked_ids) | {hub_id}
    for g, vecs in hub_nbr_vecs.items():
        mx = sum(v[0] for v in vecs) / len(vecs)
        my = sum(v[1] for v in vecs) / len(vecs)
        norm = math.hypot(mx, my)
        if norm < 1e-4:
            mx, my, norm = 0.0, -1.0, 1.0
        ux, uy = mx / norm, my / norm
        _, _, ghx, ghy = groups[g]["rot_boxes"][0]
        dist = max(hub_hx + ghx, hub_hy + ghy) + margin + 8.0
        dx[g] = (hub_cx + ux * dist) - groups[g]["cx0"]
        dy[g] = (hub_cy + uy * dist) - groups[g]["cy0"]
        placed.add(g)

    for _ in range(3):
        for g in free_ids:
            if g in placed:
                continue
            pnbrs = [u for u in evaluator.adj.get(g, []) if u in placed]
            if pnbrs:
                tcx = sum(groups[u]["cx0"] + dx[u] for u in pnbrs) / len(pnbrs)
                tcy = sum(groups[u]["cy0"] + dy[u] for u in pnbrs) / len(pnbrs)
                dx[g] = tcx - groups[g]["cx0"]
                dy[g] = tcy - groups[g]["cy0"]
                placed.add(g)

    iso_unplaced = [g for g in free_ids if g not in placed]
    for k, g in enumerate(iso_unplaced):
        dx[g] = (hub_cx - 75.0 + (k % 3) * 22.0) - groups[g]["cx0"]
        dy[g] = (hub_cy - 55.0 - (k // 3) * 16.0) - groups[g]["cy0"]
        placed.add(g)

    dx, dy = resolve_overlaps(model, dx, dy, ang_idx, margin)

    order = sorted([g for g in free_ids if g != hub_id], key=lambda i: (-evaluator.deg[i], i))
    for _ in range(2):
        for gid in order:
            best_a = ang_idx[gid]
            best_c = float("inf")
            for a in range(n_ang):
                ang_idx[gid] = a
                c = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False, ovl_scale=0.05)["cost"]
                if c < best_c:
                    best_c = c
                    best_a = a
            ang_idx[gid] = best_a
    dx, dy = resolve_overlaps(model, dx, dy, ang_idx, margin)
    return dx, dy, ang_idx, hub_id


def local_polish(model, evaluator, dx, dy, ang_idx, margin, edge_margin, rng):
    """
    Stage 3: Deterministic coordinate descent, exact rotation search, pairwise swaps,
    and fine grid search preserving feasibility (0 overlaps + inside Edge.Cuts).
    """
    groups = model["groups"]
    N = len(groups)
    n_ang = len(model["allowed_angles"])
    free_ids = [i for i in range(N) if not groups[i]["locked"] and not groups[i]["is_frame"]]
    free_by_deg = sorted(free_ids, key=lambda i: (-evaluator.deg[i], i))

    dx = dx.copy()
    dy = dy.copy()
    ang_idx = ang_idx.copy()
    dx, dy = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin)
    cur = evaluator.evaluate(dx, dy, ang_idx)

    def is_better_feasible(ev_new, ev_cur):
        if ev_new["ovl_cnt"] > ev_cur["ovl_cnt"]:
            return False
        if ev_new["edge_out_cnt"] > ev_cur["edge_out_cnt"]:
            return False
        return ev_new["cost"] < ev_cur["cost"] - 1e-6

    for _round in range(4):
        improved = False

        # Pass 1: Exhaustive single-group rotation + compass snap / interior cavity probe
        for gid in free_by_deg:
            orig_a = ang_idx[gid]
            best_state = (cur, dx.copy(), dy.copy(), orig_a)

            for a in range(n_ang):
                ang_idx[gid] = a
                ev = evaluator.evaluate(dx, dy, ang_idx)
                if ev["ovl_cnt"] > 0 or ev["edge_out_cnt"] > 0:
                    tx, ty = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin, max_iter=80)
                    ev = evaluator.evaluate(tx, ty, ang_idx)
                    if is_better_feasible(ev, best_state[0]):
                        best_state = (ev, tx, ty, a)
                elif is_better_feasible(ev, best_state[0]):
                    best_state = (ev, dx.copy(), dy.copy(), a)

            # In fit_outside_only mode, also scan a 3 mm interior grid for every free group + rotation!
            if model["fit_outside_only"] and model["edge_cuts_bbox"] is not None:
                ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
                for a in range(n_ang):
                    ocx, ocy, hx, hy = groups[gid]["rot_boxes"][a]
                    xmin = ex0 + edge_margin + hx
                    xmax = ex1 - edge_margin - hx
                    ymin = ey0 + edge_margin + hy
                    ymax = ey1 - edge_margin - hy
                    if xmin > xmax or ymin > ymax:
                        continue
                    dx_try = dx.copy()
                    dy_try = dy.copy()
                    ang_try = ang_idx.copy()
                    ang_try[gid] = a
                    for cx_c in np.arange(xmin, xmax + 1e-6, 3.0):
                        for cy_c in np.arange(ymin, ymax + 1e-6, 3.0):
                            dx_try[gid] = float(cx_c) - groups[gid]["cx0"] - ocx
                            dy_try[gid] = float(cy_c) - groups[gid]["cy0"] - ocy
                            _, _, _, _, ovl_t, _, _, eo_t, _ = compute_boxes_and_overlaps(
                                model, dx_try, dy_try, ang_try, margin, edge_margin
                            )
                            if ovl_t > best_state[0]["ovl_cnt"] or eo_t > best_state[0]["edge_out_cnt"]:
                                continue
                            ev = evaluator.evaluate(dx_try, dy_try, ang_try)
                            if is_better_feasible(ev, best_state[0]):
                                best_state = (ev, dx_try.copy(), dy_try.copy(), a)

            if best_state[0]["cost"] < cur["cost"] - 1e-6:
                cur = best_state[0]
                dx = best_state[1]
                dy = best_state[2]
                ang_idx[gid] = best_state[3]
                improved = True
            else:
                ang_idx[gid] = orig_a

        # Pass 2: Pairwise swap of free groups (all pairs; try best rotation for swapped pair)
        for idx_a in range(len(free_by_deg)):
            ga = free_by_deg[idx_a]
            for idx_b in range(idx_a + 1, len(free_by_deg)):
                gb = free_by_deg[idx_b]
                bcx, bcy, _, _, _, _, _, _, _ = compute_boxes_and_overlaps(model, dx, dy, ang_idx, margin, edge_margin)
                dx_try = dx.copy()
                dy_try = dy.copy()
                ocxa, ocya, _, _ = groups[ga]["rot_boxes"][ang_idx[ga]]
                ocxb, ocyb, _, _ = groups[gb]["rot_boxes"][ang_idx[gb]]
                dx_try[ga] = bcx[gb] - groups[ga]["cx0"] - ocxa
                dy_try[ga] = bcy[gb] - groups[ga]["cy0"] - ocya
                dx_try[gb] = bcx[ga] - groups[gb]["cx0"] - ocxb
                dy_try[gb] = bcy[ga] - groups[gb]["cy0"] - ocyb
                dx_try, dy_try = resolve_overlaps(model, dx_try, dy_try, ang_idx, margin, edge_margin, max_iter=100)
                ev = evaluator.evaluate(dx_try, dy_try, ang_idx)
                if is_better_feasible(ev, cur):
                    dx, dy, cur = dx_try, dy_try, ev
                    improved = True

        # Pass 3: Multi-scale coordinate descent sliding
        for step_mm in (6.0, 3.0, 1.5, 0.75, 0.25):
            for gid in free_by_deg:
                for ddx, ddy in (
                    (step_mm, 0.0), (-step_mm, 0.0), (0.0, step_mm), (0.0, -step_mm),
                    (step_mm, step_mm), (step_mm, -step_mm), (-step_mm, step_mm), (-step_mm, -step_mm),
                ):
                    dx[gid] += ddx
                    dy[gid] += ddy
                    _, _, _, _, ovl_t, _, _, eo_t, _ = compute_boxes_and_overlaps(
                        model, dx, dy, ang_idx, margin, edge_margin
                    )
                    if ovl_t <= cur["ovl_cnt"] and eo_t <= cur["edge_out_cnt"]:
                        ev = evaluator.evaluate(dx, dy, ang_idx)
                        if is_better_feasible(ev, cur):
                            cur = ev
                            improved = True
                            continue
                    dx[gid] -= ddx
                    dy[gid] -= ddy

        if not improved:
            break

    return dx, dy, ang_idx, cur


def run_sa_restart(model, evaluator, init_dx, init_dy, init_ang, margin, edge_margin, steps, seed):
    """Stage 2: Deterministic simulated annealing with soft-to-hard overlap & boundary schedule."""
    rng = random.Random(seed)
    groups = model["groups"]
    N = len(groups)
    n_ang = len(model["allowed_angles"])
    free_ids = [i for i in range(N) if not groups[i]["locked"] and not groups[i]["is_frame"]]
    fit_edge = model["fit_outside_only"] and model["edge_cuts_bbox"] is not None
    if fit_edge:
        ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
    ax_ref, ay_ref = evaluator.anchor_x, evaluator.anchor_y
    max_radius = 180.0

    dx = init_dx.copy()
    dy = init_dy.copy()
    ang_idx = init_ang.copy()

    best_feas = None
    init_ev = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False, ovl_scale=1.0)
    if init_ev["ovl_cnt"] == 0 and init_ev["edge_out_cnt"] == 0:
        best_feas = (init_ev["cost"], dx.copy(), dy.copy(), ang_idx.copy(), init_ev)

    t_start = 1600.0
    t_end = 2.5

    def ovl_schedule(frac):
        if frac < 0.55:
            return 0.002 + 0.03 * ((frac / 0.55) ** 2)
        if frac < 0.82:
            u = (frac - 0.55) / 0.27
            return 0.032 + 0.45 * (u * u)
        return 1.0

    cur_ovl_s = ovl_schedule(0.0)
    cur_ev = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False, ovl_scale=cur_ovl_s)
    cur_cost = cur_ev["cost"]

    for step in range(steps):
        frac = step / max(1, steps - 1)
        temp = t_start * ((t_end / t_start) ** frac)
        slide_scale = (14.0 if fit_edge else 20.0) * ((1.0 - frac) ** 1.2) + 0.6

        new_ovl_s = ovl_schedule(frac)
        if abs(new_ovl_s - cur_ovl_s) > 0.015:
            cur_ovl_s = new_ovl_s
            cur_ev = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False, ovl_scale=cur_ovl_s)
            cur_cost = cur_ev["cost"]

        move_r = rng.random()
        gid = rng.choice(free_ids)

        if move_r < 0.46:
            saved_indices = (gid,)
            saved_vals = ((dx[gid], dy[gid], ang_idx[gid]),)
            dx[gid] += rng.gauss(0.0, slide_scale)
            dy[gid] += rng.gauss(0.0, slide_scale)
        elif move_r < 0.68:
            saved_indices = (gid,)
            saved_vals = ((dx[gid], dy[gid], ang_idx[gid]),)
            new_a = rng.randrange(n_ang)
            if new_a == ang_idx[gid] and n_ang > 1:
                new_a = (new_a + rng.randrange(1, n_ang)) % n_ang
            ang_idx[gid] = new_a
            if rng.random() < 0.5:
                dx[gid] += rng.gauss(0.0, slide_scale * 0.4)
                dy[gid] += rng.gauss(0.0, slide_scale * 0.4)
        elif move_r < 0.84:
            if fit_edge:
                # Random teleport to an interior coordinate inside Edge.Cuts
                saved_indices = (gid,)
                saved_vals = ((dx[gid], dy[gid], ang_idx[gid]),)
                new_a = rng.randrange(n_ang)
                ocx, ocy, hx, hy = groups[gid]["rot_boxes"][new_a]
                tcx = rng.uniform(ex0 + edge_margin + hx, max(ex0 + edge_margin + hx, ex1 - edge_margin - hx))
                tcy = rng.uniform(ey0 + edge_margin + hy, max(ey0 + edge_margin + hy, ey1 - edge_margin - hy))
                dx[gid] = tcx - groups[gid]["cx0"] - ocx
                dy[gid] = tcy - groups[gid]["cy0"] - ocy
                ang_idx[gid] = new_a
            else:
                nbrs = list(evaluator.adj.get(gid, []))
                saved_indices = (gid,)
                saved_vals = ((dx[gid], dy[gid], ang_idx[gid]),)
                if nbrs:
                    nb = rng.choice(nbrs)
                    new_a = rng.randrange(n_ang)
                    ocx, ocy, hx, hy = groups[gid]["rot_boxes"][new_a]
                    nb_ocx, nb_ocy, nb_hx, nb_hy = groups[nb]["rot_boxes"][ang_idx[nb]]
                    nb_cx = groups[nb]["cx0"] + dx[nb] + nb_ocx
                    nb_cy = groups[nb]["cy0"] + dy[nb] + nb_ocy
                    side = rng.randrange(4)
                    jitter = rng.uniform(-10.0, 10.0)
                    pad_g = margin + rng.uniform(0.3, 5.0)
                    if side == 0:
                        tcx, tcy = nb_cx - (hx + nb_hx + pad_g), nb_cy + jitter
                    elif side == 1:
                        tcx, tcy = nb_cx + (hx + nb_hx + pad_g), nb_cy + jitter
                    elif side == 2:
                        tcx, tcy = nb_cx + jitter, nb_cy - (hy + nb_hy + pad_g)
                    else:
                        tcx, tcy = nb_cx + jitter, nb_cy + (hy + nb_hy + pad_g)
                    dx[gid] = tcx - groups[gid]["cx0"] - ocx
                    dy[gid] = tcy - groups[gid]["cy0"] - ocy
                    ang_idx[gid] = new_a
                else:
                    dx[gid] += rng.gauss(0.0, slide_scale)
                    dy[gid] += rng.gauss(0.0, slide_scale)
        elif len(free_ids) >= 2:
            g1, g2 = rng.sample(free_ids, 2)
            saved_indices = (g1, g2)
            saved_vals = ((dx[g1], dy[g1], ang_idx[g1]), (dx[g2], dy[g2], ang_idx[g2]))
            ocx1, ocy1, _, _ = groups[g1]["rot_boxes"][ang_idx[g1]]
            ocx2, ocy2, _, _ = groups[g2]["rot_boxes"][ang_idx[g2]]
            c1x, c1y = groups[g1]["cx0"] + dx[g1] + ocx1, groups[g1]["cy0"] + dy[g1] + ocy1
            c2x, c2y = groups[g2]["cx0"] + dx[g2] + ocx2, groups[g2]["cy0"] + dy[g2] + ocy2
            dx[g1] = c2x - groups[g1]["cx0"] - ocx1
            dy[g1] = c2y - groups[g1]["cy0"] - ocy1
            dx[g2] = c1x - groups[g2]["cx0"] - ocx2
            dy[g2] = c1y - groups[g2]["cy0"] - ocy2
            if rng.random() < 0.4:
                ang_idx[g1] = rng.randrange(n_ang)
            if rng.random() < 0.4:
                ang_idx[g2] = rng.randrange(n_ang)
        else:
            saved_indices = (gid,)
            saved_vals = ((dx[gid], dy[gid], ang_idx[gid]),)
            dx[gid] += rng.gauss(0.0, slide_scale)
            dy[gid] += rng.gauss(0.0, slide_scale)

        # Clamp within Edge.Cuts (in fit_edge mode) or generous radius
        for u in saved_indices:
            if fit_edge:
                ocx, ocy, hx, hy = groups[u]["rot_boxes"][ang_idx[u]]
                lo_x = ex0 + edge_margin + hx
                hi_x = max(lo_x, ex1 - edge_margin - hx)
                lo_y = ey0 + edge_margin + hy
                hi_y = max(lo_y, ey1 - edge_margin - hy)
                cx_u = groups[u]["cx0"] + dx[u] + ocx
                cy_u = groups[u]["cy0"] + dy[u] + ocy
                if cx_u < lo_x:
                    dx[u] = lo_x - groups[u]["cx0"] - ocx
                elif cx_u > hi_x:
                    dx[u] = hi_x - groups[u]["cx0"] - ocx
                if cy_u < lo_y:
                    dy[u] = lo_y - groups[u]["cy0"] - ocy
                elif cy_u > hi_y:
                    dy[u] = hi_y - groups[u]["cy0"] - ocy
            else:
                cx_u = groups[u]["cx0"] + dx[u]
                cy_u = groups[u]["cy0"] + dy[u]
                if cx_u < ax_ref - max_radius:
                    dx[u] = (ax_ref - max_radius) - groups[u]["cx0"]
                elif cx_u > ax_ref + max_radius:
                    dx[u] = (ax_ref + max_radius) - groups[u]["cx0"]
                if cy_u < ay_ref - max_radius:
                    dy[u] = (ay_ref - max_radius) - groups[u]["cy0"]
                elif cy_u > ay_ref + max_radius:
                    dy[u] = (ay_ref + max_radius) - groups[u]["cy0"]

        new_ev = evaluator.evaluate(dx, dy, ang_idx, include_box_cross=False, ovl_scale=cur_ovl_s)
        new_cost = new_ev["cost"]
        delta = new_cost - cur_cost

        accept = (delta <= 0.0) or (rng.random() < math.exp(-delta / max(temp, 1e-9)))
        if accept:
            cur_ev = new_ev
            cur_cost = new_cost
            if new_ev["ovl_cnt"] == 0 and new_ev["edge_out_cnt"] == 0:
                if best_feas is None or new_cost < best_feas[0]:
                    best_feas = (new_cost, dx.copy(), dy.copy(), ang_idx.copy(), new_ev)
        else:
            for idx_u, (ox, oy, oa) in zip(saved_indices, saved_vals):
                dx[idx_u] = ox
                dy[idx_u] = oy
                ang_idx[idx_u] = oa

        if (step + 1) % 500 == 0 and (cur_ev["ovl_cnt"] > 0 or cur_ev["edge_out_cnt"] > 0):
            rdx, rdy = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin, max_iter=120)
            rev = evaluator.evaluate(rdx, rdy, ang_idx, include_box_cross=False, ovl_scale=1.0)
            if rev["ovl_cnt"] == 0 and rev["edge_out_cnt"] == 0:
                if best_feas is None or rev["cost"] < best_feas[0]:
                    best_feas = (rev["cost"], rdx, rdy, ang_idx.copy(), rev)

    rep_dx, rep_dy = resolve_overlaps(model, dx, dy, ang_idx, margin, edge_margin, max_iter=300)
    rep_ev = evaluator.evaluate(rep_dx, rep_dy, ang_idx, include_box_cross=True, ovl_scale=1.0)
    cand_list = [(rep_ev["cost"], rep_dx, rep_dy, ang_idx.copy(), rep_ev)]
    if best_feas is not None:
        fev = evaluator.evaluate(best_feas[1], best_feas[2], best_feas[3], include_box_cross=True, ovl_scale=1.0)
        cand_list.append((fev["cost"], best_feas[1], best_feas[2], best_feas[3], fev))

    cand_list.sort(key=lambda t: (t[4]["ovl_cnt"], t[4]["edge_out_cnt"], t[4]["crossings"], t[0]))
    win = cand_list[0]
    return {"cost": win[0], "dx": win[1], "dy": win[2], "ang_idx": win[3], "eval": win[4]}


def solution_distance(model, sol_a, sol_b):
    groups = model["groups"]
    free_ids = [g["id"] for g in groups if not g["locked"] and not g["is_frame"]]
    d2 = 0.0
    ang_diff = 0
    for i in free_ids:
        d2 += (sol_a["dx"][i] - sol_b["dx"][i]) ** 2 + (sol_a["dy"][i] - sol_b["dy"][i]) ** 2
        if sol_a["ang_idx"][i] != sol_b["ang_idx"][i]:
            ang_diff += 1
    rmsd = math.sqrt(d2 / max(1, len(free_ids)))
    return rmsd + 6.0 * ang_diff


def optimize_floorplan(
    model,
    margin=2.0,
    edge_margin=1.0,
    restarts=20,
    steps=4000,
    seed=42,
    w_cross=1000.0,
    w_len=1.0,
    w_box_cross=15.0,
    metric="euclidean",
):
    evaluator = FloorplanEvaluator(
        model,
        margin=margin,
        edge_margin=edge_margin,
        w_cross=w_cross,
        w_len=w_len,
        w_box_cross=w_box_cross,
        metric=metric,
    )
    N = len(model["groups"])
    n_ang = len(model["allowed_angles"])
    free_ids = [g["id"] for g in model["groups"] if not g["locked"] and not g["is_frame"]]

    zero_dx = np.zeros(N, dtype=np.float64)
    zero_dy = np.zeros(N, dtype=np.float64)
    zero_ang = np.zeros(N, dtype=np.int32)
    before_ev = evaluator.evaluate(zero_dx, zero_dy, zero_ang)

    base_seeds = []
    if model["fit_outside_only"]:
        for a in range(n_ang):
            dx_c, dy_c, ang_c, _ = build_cavity_fit_constructive(model, evaluator, margin, edge_margin, a, order_seed=0)
            ev_c = evaluator.evaluate(dx_c, dy_c, ang_c)
            print(
                f"  [stage1 cavity-fit hub={model['allowed_angles'][a]:3.0f}deg] -> "
                f"crossings={ev_c['crossings']:2d}, euclid={ev_c['euclid_len']:6.1f}mm, "
                f"box_x={ev_c['box_cross']:2d}, ovl={ev_c['ovl_cnt']}, out={ev_c['edge_out_cnt']}",
                flush=True,
            )
            base_seeds.append((f"cavity_hub_{model['allowed_angles'][a]:.0f}deg", dx_c, dy_c, ang_c))
        # Extra shuffled cavity orders
        for s_ord in range(1, 5):
            a = s_ord % n_ang
            dx_c, dy_c, ang_c, _ = build_cavity_fit_constructive(model, evaluator, margin, edge_margin, a, order_seed=seed + s_ord * 97)
            base_seeds.append((f"cavity_ord{s_ord}_{model['allowed_angles'][a]:.0f}deg", dx_c, dy_c, ang_c))
    else:
        for a in range(n_ang):
            dx_p, dy_p, ang_p, _ = build_pin_angle_constructive(model, evaluator, margin, hub_angle_idx=a)
            ev_p = evaluator.evaluate(dx_p, dy_p, ang_p)
            print(
                f"  [stage1 pin-angle hub={model['allowed_angles'][a]:3.0f}deg] -> "
                f"crossings={ev_p['crossings']:2d}, euclid={ev_p['euclid_len']:6.1f}mm, "
                f"box_x={ev_p['box_cross']:2d}, ovl={ev_p['ovl_cnt']}",
                flush=True,
            )
            base_seeds.append((f"pin_hub_{model['allowed_angles'][a]:.0f}deg", dx_p, dy_p, ang_p))

    print(
        f"  [baseline BEFORE]           -> crossings={before_ev['crossings']:2d}, "
        f"euclid={before_ev['euclid_len']:6.1f}mm, box_x={before_ev['box_cross']:2d}, "
        f"ovl={before_ev['ovl_cnt']}, out={before_ev['edge_out_cnt']}",
        flush=True,
    )

    candidates = []
    for tag, bx, by, ba in base_seeds:
        bev = evaluator.evaluate(bx, by, ba)
        candidates.append({"cost": bev["cost"], "dx": bx.copy(), "dy": by.copy(), "ang_idx": ba.copy(), "eval": bev, "tag": tag + "_s1", "restart": -1})

    for r in range(restarts):
        r_seed = seed + r * 10007 + 13
        if r < len(base_seeds):
            tag, ix, iy, ia = base_seeds[r]
            ix, iy, ia = ix.copy(), iy.copy(), ia.copy()
        else:
            tag_base, bx, by, ba = base_seeds[r % len(base_seeds)]
            tag = f"perturb_{r}_{tag_base}"
            ix, iy, ia = bx.copy(), by.copy(), ba.copy()
            prng = random.Random(r_seed ^ 0x5A5A)
            for gid in free_ids:
                ix[gid] += prng.gauss(0.0, 12.0)
                iy[gid] += prng.gauss(0.0, 12.0)
                if prng.random() < 0.5:
                    ia[gid] = prng.randrange(n_ang)
            ix, iy = resolve_overlaps(model, ix, iy, ia, margin, edge_margin, max_iter=120)

        sol = run_sa_restart(model, evaluator, ix, iy, ia, margin, edge_margin, steps=steps, seed=r_seed)
        sol["tag"] = tag
        sol["restart"] = r
        candidates.append(sol)
        m = sol["eval"]
        print(
            f"  [restart {r+1:02d}/{restarts:02d}] {tag:<26s} -> crossings={m['crossings']:2d}, "
            f"euclid={m['euclid_len']:6.1f}mm, box_x={m['box_cross']:2d}, ovl={m['ovl_cnt']}, out={m['edge_out_cnt']}",
            flush=True,
        )

    candidates.sort(key=lambda s: (s["eval"]["ovl_cnt"], s["eval"]["edge_out_cnt"], s["eval"]["crossings"], s["cost"]))

    # Stage 3: Deep deterministic local polish on top 6 candidates
    n_pol = min(6, len(candidates))
    print(f"  Polishing top {n_pol} candidates ...", flush=True)
    for idx in range(n_pol):
        c = candidates[idx]
        rng_p = random.Random(seed + 99991 + idx)
        pdx, pdy, pang, pev = local_polish(model, evaluator, c["dx"], c["dy"], c["ang_idx"], margin, edge_margin, rng_p)
        c["dx"], c["dy"], c["ang_idx"], c["eval"], c["cost"] = pdx, pdy, pang, pev, pev["cost"]
        print(
            f"    [polish #{idx+1}] {c['tag']:<26s} -> crossings={pev['crossings']:2d}, "
            f"euclid={pev['euclid_len']:6.1f}mm, box_x={pev['box_cross']:2d}, ovl={pev['ovl_cnt']}, out={pev['edge_out_cnt']}",
            flush=True,
        )

    candidates.sort(key=lambda s: (s["eval"]["ovl_cnt"], s["eval"]["edge_out_cnt"], s["eval"]["crossings"], s["cost"]))

    top_distinct = []
    for c in candidates:
        if all(solution_distance(model, c, prev) >= 10.0 for prev in top_distinct):
            top_distinct.append(c)
        if len(top_distinct) == 3:
            break
    for c in candidates:
        if len(top_distinct) >= 3:
            break
        if c not in top_distinct:
            top_distinct.append(c)

    return before_ev, top_distinct, evaluator


def summarize_solution_details(model, dx, dy, ang_idx, margin, edge_margin, evaluator):
    ev = evaluator.evaluate(dx, dy, ang_idx)
    bcx, bcy, bhx, bhy, ovl_cnt, ovl_area, _, edge_out_cnt, edge_viol = compute_boxes_and_overlaps(
        model, dx, dy, ang_idx, margin, edge_margin
    )
    x1, y1, x2, y2, net_ids, g1s, g2s = build_mst_edges(model, dx, dy, ang_idx)
    crossings = get_crossing_details(x1, y1, x2, y2, net_ids)

    nets = model["included_nets"]
    net_cross_counts = defaultdict(int)
    pair_cross_counts = defaultdict(int)
    crossing_points = []
    crossed_edge_indices = set()

    for ei, ej, ix, iy in crossings:
        crossed_edge_indices.add(ei)
        crossed_edge_indices.add(ej)
        ni = nets[int(net_ids[ei])]["short_name"]
        nj = nets[int(net_ids[ej])]["short_name"]
        net_cross_counts[ni] += 1
        net_cross_counts[nj] += 1
        pair_cross_counts[tuple(sorted([ni, nj]))] += 1
        crossing_points.append([ix, iy, ni, nj])

    hotspots = sorted(net_cross_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    pair_hotspots = sorted(pair_cross_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]

    boxes_out = []
    for i, g in enumerate(model["groups"]):
        boxes_out.append({
            "id": i,
            "label": g["label"],
            "locked": g["locked"],
            "is_frame": g["is_frame"],
            "outside_edge_init": g["outside_edge_init"],
            "cx": float(bcx[i]),
            "cy": float(bcy[i]),
            "hx": float(bhx[i]),
            "hy": float(bhy[i]),
            "dx": float(dx[i]),
            "dy": float(dy[i]),
            "angle": float(model["allowed_angles"][ang_idx[i]]),
            "deg": int(evaluator.deg[i]),
        })

    edges_out = []
    for k in range(len(x1)):
        edges_out.append({
            "x1": float(x1[k]),
            "y1": float(y1[k]),
            "x2": float(x2[k]),
            "y2": float(y2[k]),
            "net": nets[int(net_ids[k])]["short_name"],
            "g1": int(g1s[k]),
            "g2": int(g2s[k]),
            "crossed": k in crossed_edge_indices,
        })

    return {
        "metrics": ev,
        "boxes": boxes_out,
        "extra_obstacles": model["extra_obstacles"],
        "edges": edges_out,
        "crossing_points": crossing_points,
        "net_hotspots": hotspots,
        "pair_hotspots": [(f"{a} x {b}", cnt) for (a, b), cnt in pair_hotspots],
    }


def snapshot_intra_group_geometry(board):
    groups = list(board.Groups())
    snap = []
    for g in groups:
        items = list(g.GetItems())
        pads_by_key = {}
        tracks_by_uuid = {}
        vias_by_uuid = {}
        fps_pos = {}
        for it in items:
            uid = it.m_Uuid.AsString()
            if isinstance(it, pcbnew.FOOTPRINT):
                fps_pos[uid] = (it.GetReference(), it.GetPosition().x, it.GetPosition().y, it.GetOrientationDegrees())
                for p in it.Pads():
                    pkey = f"{it.GetReference()}.{p.GetNumber()}:{p.m_Uuid.AsString()}"
                    pads_by_key[pkey] = (p.GetPosition().x, p.GetPosition().y, p.GetNetname())
            elif isinstance(it, pcbnew.PCB_VIA):
                vias_by_uuid[uid] = (it.GetPosition().x, it.GetPosition().y, it.GetNetname())
            elif isinstance(it, pcbnew.PCB_TRACK):
                tracks_by_uuid[uid] = (it.GetStart().x, it.GetStart().y, it.GetEnd().x, it.GetEnd().y, it.GetNetname())

        pad_keys = sorted(pads_by_key.keys())
        pad_dists = []
        if len(pad_keys) >= 2:
            k0 = pad_keys[0]
            p0x, p0y, _ = pads_by_key[k0]
            for idx_k in range(1, len(pad_keys)):
                ka = pad_keys[idx_k]
                kb = pad_keys[idx_k - 1]
                ax, ay, _ = pads_by_key[ka]
                bx, by, _ = pads_by_key[kb]
                pad_dists.append((k0, ka, math.hypot(ax - p0x, ay - p0y)))
                pad_dists.append((kb, ka, math.hypot(ax - bx, ay - by)))

        coincidences = []
        for tuid, (sx, sy, ex, ey, tn) in tracks_by_uuid.items():
            for end_idx, (tx, ty) in enumerate(((sx, sy), (ex, ey))):
                for pkey in pad_keys:
                    px, py, pn = pads_by_key[pkey]
                    if tn == pn and abs(tx - px) <= 2000 and abs(ty - py) <= 2000:
                        coincidences.append((tuid, end_idx, pkey))
                        break

        snap.append({
            "uuid": g.m_Uuid.AsString(),
            "fps_pos": fps_pos,
            "pads_by_key": pads_by_key,
            "tracks_by_uuid": tracks_by_uuid,
            "vias_by_uuid": vias_by_uuid,
            "coincidences": coincidences,
            "pad_dists": pad_dists,
        })
    return snap


def apply_transforms_and_verify(input_path, output_path, model, best_sol, before_snap):
    if os.path.abspath(input_path) == os.path.abspath(output_path):
        raise RuntimeError("Refusing to overwrite source PCB file!")

    board = pcbnew.LoadBoard(input_path)
    groups = list(board.Groups())
    uuid_to_group = {g.m_Uuid.AsString(): g for g in groups}

    for ginfo in model["groups"]:
        gid = ginfo["id"]
        if ginfo["locked"] or ginfo["is_frame"]:
            continue
        ang_deg = float(model["allowed_angles"][best_sol["ang_idx"][gid]])
        dx_nm = mm_to_nm(best_sol["dx"][gid])
        dy_nm = mm_to_nm(best_sol["dy"][gid])
        g = uuid_to_group[ginfo["uuid"]]

        pivot = pcbnew.VECTOR2I(int(ginfo["cx0_nm"]), int(ginfo["cy0_nm"]))
        if abs(ang_deg) > 1e-9:
            g.Rotate(pivot, pcbnew.EDA_ANGLE(ang_deg, pcbnew.DEGREES_T))
        if dx_nm != 0 or dy_nm != 0:
            g.Move(pcbnew.VECTOR2I(int(dx_nm), int(dy_nm)))

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    ok = pcbnew.SaveBoard(output_path, board)
    if not ok:
        raise RuntimeError(f"pcbnew.SaveBoard failed for {output_path}")

    reloaded = pcbnew.LoadBoard(output_path)
    after_snap = snapshot_intra_group_geometry(reloaded)

    counts_after = {
        "footprints": len(list(reloaded.GetFootprints())),
        "tracks_vias": len(list(reloaded.GetTracks())),
        "drawings": len(list(reloaded.GetDrawings())),
        "zones": len(list(reloaded.Zones())),
        "groups": len(list(reloaded.Groups())),
    }
    assert counts_after == model["board_counts"], f"Board item count mismatch! {counts_after} != {model['board_counts']}"

    max_locked_err_nm = 0
    max_pad_dist_err_nm = 0.0
    disconnect_count = 0
    total_checked_coinc = 0
    max_rigid_err_nm = 0

    after_by_uuid = {s["uuid"]: s for s in after_snap}
    for ginfo, bsnap in zip(model["groups"], before_snap):
        asnap = after_by_uuid[bsnap["uuid"]]
        gid = ginfo["id"]

        if ginfo["locked"] or ginfo["is_frame"]:
            for uid, (ref, x0, y0, o0) in bsnap["fps_pos"].items():
                _, x1, y1, o1 = asnap["fps_pos"][uid]
                max_locked_err_nm = max(max_locked_err_nm, abs(x1 - x0), abs(y1 - y0))
                assert abs(o1 - o0) < 1e-6, f"Locked footprint {ref} rotated!"
        else:
            ang_deg = float(model["allowed_angles"][best_sol["ang_idx"][gid]])
            dx_nm = mm_to_nm(best_sol["dx"][gid])
            dy_nm = mm_to_nm(best_sol["dy"][gid])
            cx0_nm, cy0_nm = ginfo["cx0_nm"], ginfo["cy0_nm"]
            for uid, (ref, x0, y0, _) in bsnap["fps_pos"].items():
                _, x1, y1, _ = asnap["fps_pos"][uid]
                rx, ry = rotate_xy_kicad(x0 - cx0_nm, y0 - cy0_nm, ang_deg)
                ex = round(cx0_nm + rx + dx_nm)
                ey = round(cy0_nm + ry + dy_nm)
                max_rigid_err_nm = max(max_rigid_err_nm, abs(x1 - ex), abs(y1 - ey))

        apads = asnap["pads_by_key"]
        for ka, kb, d0 in bsnap["pad_dists"]:
            ax, ay, _ = apads[ka]
            bx, by, _ = apads[kb]
            d1 = math.hypot(bx - ax, by - ay)
            max_pad_dist_err_nm = max(max_pad_dist_err_nm, abs(d1 - d0))

        atracks = asnap["tracks_by_uuid"]
        for tuid, end_idx, pkey in bsnap["coincidences"]:
            total_checked_coinc += 1
            sx, sy, ex, ey, _ = atracks[tuid]
            tx, ty = (sx, sy) if end_idx == 0 else (ex, ey)
            px, py, _ = apads[pkey]
            if math.hypot(tx - px, ty - py) > 3000.0:
                disconnect_count += 1

    return {
        "counts_after": counts_after,
        "max_locked_err_nm": int(max_locked_err_nm),
        "max_rigid_err_nm": int(max_rigid_err_nm),
        "max_pad_dist_err_nm": float(max_pad_dist_err_nm),
        "checked_pad_track_joints": int(total_checked_coinc),
        "disconnect_count": int(disconnect_count),
    }


def main():
    parser = argparse.ArgumentParser(description="Deterministic rigid-body KiCad PCB_GROUP ratsnest floorplan optimizer")
    parser.add_argument("--input", required=True, help="Path to source .kicad_pcb file")
    parser.add_argument("--output", required=True, help="Path to write solved .kicad_pcb file")
    parser.add_argument("--fit-outside-only", action="store_true", help="Lock all groups inside/straddling Edge.Cuts and fit ONLY outside groups inside Edge.Cuts")
    parser.add_argument("--margin", type=float, default=2.0, help="Minimum inter-group bbox clearance margin in mm (default: 2.0)")
    parser.add_argument("--edge-margin", type=float, default=1.0, help="Minimum clearance inside Edge.Cuts in mm for --fit-outside-only (default: 1.0)")
    parser.add_argument("--angle-step", type=float, default=90.0, help="Rotation step in degrees (default: 90)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed (default: 42)")
    parser.add_argument("--restarts", type=int, default=20, help="Number of SA restarts (default: 20)")
    parser.add_argument("--steps", type=int, default=4000, help="SA steps per restart (default: 4000)")
    parser.add_argument("--w-cross", type=float, default=1000.0)
    parser.add_argument("--w-len", type=float, default=1.0)
    parser.add_argument("--w-box-cross", type=float, default=15.0)
    parser.add_argument("--metric", choices=["euclidean", "manhattan"], default="euclidean")
    parser.add_argument("--lock-refs", nargs="*", default=DEFAULT_LOCK_REFS, help="Footprint references whose parent groups stay locked in place")
    parser.add_argument("--extra-exclude", nargs="*", default=[])
    parser.add_argument("--include-ungrouped", action="store_true")
    parser.add_argument("--report-json", default="")
    parser.add_argument("--plot-dir", default="")
    parser.add_argument("--plot-python", default="", help="Optional Python executable with matplotlib for plot_floorplan.py")
    args = parser.parse_args()

    if pcbnew is None:
        print(
            "ERROR: KiCad `pcbnew` module is not available in this Python interpreter. "
            "Run with KiCad's bundled python executable.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    t0 = time.perf_counter()

    if args.angle_step <= 0 or 360.0 % args.angle_step > 1e-6:
        raise ValueError(f"--angle-step must divide 360 evenly, got {args.angle_step}")
    n_ang = int(round(360.0 / args.angle_step))
    allowed_angles = [i * args.angle_step for i in range(n_ang)]
    exclude_patterns = list(DEFAULT_EXCLUDE_PATTERNS) + list(args.extra_exclude)

    print(f"Loading board: {args.input}", flush=True)
    board = pcbnew.LoadBoard(args.input)
    before_snap = snapshot_intra_group_geometry(board)
    model = extract_board_model(
        board,
        lock_refs=args.lock_refs,
        exclude_patterns=exclude_patterns,
        allowed_angles=allowed_angles,
        include_ungrouped=args.include_ungrouped,
        fit_outside_only=args.fit_outside_only,
    )

    print(f"\nBoard counts: {model['board_counts']}")
    if model["edge_cuts_bbox"]:
        ex0, ey0, ex1, ey1 = model["edge_cuts_bbox"]
        print(f"Edge.Cuts bbox: ({ex0:.2f}, {ey0:.2f})..({ex1:.2f}, {ey1:.2f}) -> {ex1-ex0:.2f} x {ey1-ey0:.2f} mm")

    free_gs = [g for g in model["groups"] if not g["locked"] and not g["is_frame"]]
    locked_gs = [g for g in model["groups"] if g["locked"] or g["is_frame"]]
    print(f"\nLocked / Pre-set groups ({len(locked_gs)}):")
    for g in locked_gs:
        print(f"  {g['label']:<48s}  reason={g['lock_matches']}  center=({g['cx0']:.1f},{g['cy0']:.1f})  size={g['w0']:.1f}x{g['h0']:.1f}mm")
    print(f"\nFree groups to optimize ({len(free_gs)}):")
    for g in free_gs:
        print(f"  {g['label']:<48s}  center=({g['cx0']:.1f},{g['cy0']:.1f})  size={g['w0']:.1f}x{g['h0']:.1f}mm")
    if model["extra_obstacles"]:
        print(f"\nStatic obstacles from frame/interior ({len(model['extra_obstacles'])}):")
        for obs in model["extra_obstacles"]:
            print(f"  {obs['ref']}({obs['value']}) at ({obs['cx']:.1f},{obs['cy']:.1f}) size={2*obs['hx']:.1f}x{2*obs['hy']:.1f}mm [{obs['source']}]")

    print("\n--- UNGROUPED ITEMS ---")
    ug = model["ungrouped"]
    ug_fp_strs = [f"{fp['ref']}({fp['value']})@({fp['x']:.1f},{fp['y']:.1f})" for fp in ug["footprints"]]
    print(f"  Footprints ({len(ug['footprints'])}): {ug_fp_strs}")
    print(f"  Tracks/Vias: {ug['tracks_vias']}, Drawings: {len(ug['drawings'])}, Zones: {ug['zones']}")
    if model["ungrouped_only_nets"]:
        print(f"  Single-group <-> ungrouped signal nets (NOT moved): {len(model['ungrouped_only_nets'])}")
        for un in model["ungrouped_only_nets"]:
            print(f"    {un['name']}: groups={un['groups']}, ungrouped_pads={un['ungrouped_pads']}")

    print(f"\n--- EXCLUDED INTER-GROUP NETS ({len(model['excluded_nets'])}) ---")
    for en in model["excluded_nets"]:
        print(f"  '{en['name']}'  ({en['total_pads']} pads, groups={en['groups']})  [{en['reason']}]")

    print(f"\n--- INCLUDED INTER-GROUP SIGNAL NETS ({len(model['included_nets'])}) ---")
    for net in model["included_nets"]:
        g_str = ", ".join(f"G{g:02d}:{net['group_pads'][g]['pads_meta']}" for g in net["groups"])
        print(f"  [{net['id']:02d}] {net['name']} ({net['total_pads']} pads, {len(net['groups'])} groups) -> {g_str}")

    print(
        f"\nRunning optimizer: fit_outside_only={args.fit_outside_only}, margin={args.margin}mm, "
        f"edge_margin={args.edge_margin}mm, angle_step={args.angle_step}deg, restarts={args.restarts}, "
        f"steps={args.steps}, seed={args.seed} ...",
        flush=True,
    )
    before_ev, top_distinct, evaluator = optimize_floorplan(
        model,
        margin=args.margin,
        edge_margin=args.edge_margin,
        restarts=args.restarts,
        steps=args.steps,
        seed=args.seed,
        w_cross=args.w_cross,
        w_len=args.w_len,
        w_box_cross=args.w_box_cross,
        metric=args.metric,
    )
    runtime_s = time.perf_counter() - t0

    N = len(model["groups"])
    before_det = summarize_solution_details(
        model, np.zeros(N), np.zeros(N), np.zeros(N, dtype=np.int32), args.margin, args.edge_margin, evaluator
    )
    top_details = [
        summarize_solution_details(model, s["dx"], s["dy"], s["ang_idx"], args.margin, args.edge_margin, evaluator)
        for s in top_distinct
    ]
    best_sol = top_distinct[0]
    best_det = top_details[0]

    print(f"\n=== OPTIMIZATION COMPLETE ({runtime_s:.2f} s, seed={args.seed}) ===")
    print(f"{'Metric':<34s} | {'Before':>12s} | {'After (Best)':>12s} | {'Delta':>12s}")
    print("-" * 80)
    print(f"{'Inter-group MST Crossings':<34s} | {before_det['metrics']['crossings']:>12d} | {best_det['metrics']['crossings']:>12d} | {best_det['metrics']['crossings'] - before_det['metrics']['crossings']:>+12d}")
    print(f"{'Euclidean Wirelength (mm)':<34s} | {before_det['metrics']['euclid_len']:>12.2f} | {best_det['metrics']['euclid_len']:>12.2f} | {best_det['metrics']['euclid_len'] - before_det['metrics']['euclid_len']:>+12.2f}")
    print(f"{'Manhattan Wirelength (mm)':<34s} | {before_det['metrics']['manh_len']:>12.2f} | {best_det['metrics']['manh_len']:>12.2f} | {best_det['metrics']['manh_len'] - before_det['metrics']['manh_len']:>+12.2f}")
    print(f"{'Wire-through-Group Count':<34s} | {before_det['metrics']['box_cross']:>12d} | {best_det['metrics']['box_cross']:>12d} | {best_det['metrics']['box_cross'] - before_det['metrics']['box_cross']:>+12d}")
    print(f"{'Free Overlaps (margin=' + str(args.margin) + 'mm)':<34s} | {before_det['metrics']['ovl_cnt']:>12d} | {best_det['metrics']['ovl_cnt']:>12d} | {best_det['metrics']['ovl_cnt'] - before_det['metrics']['ovl_cnt']:>+12d}")
    if args.fit_outside_only:
        print(f"{'Free Groups Outside Edge.Cuts':<34s} | {before_det['metrics']['edge_out_cnt']:>12d} | {best_det['metrics']['edge_out_cnt']:>12d} | {best_det['metrics']['edge_out_cnt'] - before_det['metrics']['edge_out_cnt']:>+12d}")

    print("\n--- TOP-3 DISTINCT CANDIDATES ---")
    for rank, (sol, det) in enumerate(zip(top_distinct, top_details), start=1):
        m = det["metrics"]
        print(
            f"  #{rank} [{sol['tag']}]: crossings={m['crossings']}, euclid={m['euclid_len']:.2f}mm, "
            f"manh={m['manh_len']:.2f}mm, box_cross={m['box_cross']}, ovl={m['ovl_cnt']}, out={m['edge_out_cnt']}"
        )

    print("\n--- PER-GROUP TRANSFORMS (BEST #1) ---")
    print(f"{'Group':<44s} | {'Locked':>6s} | {'dx (mm)':>8s} | {'dy (mm)':>8s} | {'Rot':>5s} | {'New Center (mm)':>17s}")
    print("-" * 104)
    for b in best_det["boxes"]:
        lk = "FRAME" if b["is_frame"] else ("YES" if b["locked"] else "MOVED")
        print(
            f"{b['label']:<44s} | {lk:>6s} | {b['dx']:>+8.2f} | {b['dy']:>+8.2f} | {b['angle']:>5.0f} | ({b['cx']:>6.2f}, {b['cy']:>6.2f})"
        )

    print("\n--- TOP REMAINING CROSSING HOTSPOTS (AFTER) ---")
    if not best_det["net_hotspots"]:
        print("  NONE! Zero inter-group signal crossings!")
    else:
        for n, cnt in best_det["net_hotspots"]:
            print(f"    {n:<28s}: {cnt} crossings")
        print("  By net pair (top 10):")
        for pair_s, cnt in best_det["pair_hotspots"]:
            print(f"    {pair_s:<48s}: {cnt}")

    print(f"\nWriting solved board to: {args.output}", flush=True)
    verify = apply_transforms_and_verify(args.input, args.output, model, best_sol, before_snap)
    print("\n--- RIGID-BODY INTEGRITY VERIFICATION (RELOADED OUTPUT) ---")
    print(f"  Counts match source:       {verify['counts_after']}")
    print(f"  Max locked group drift:    {verify['max_locked_err_nm']} nm (must be 0)")
    print(f"  Max rigid transform error: {verify['max_rigid_err_nm']} nm")
    print(f"  Max intra-group pad err:   {verify['max_pad_dist_err_nm']:.2f} nm")
    print(f"  Pad-to-track joints OK:    {verify['checked_pad_track_joints']} checked, {verify['disconnect_count']} disconnects")

    assert verify["max_locked_err_nm"] == 0, "Locked group moved!"
    assert verify["disconnect_count"] == 0, "Internal pad-to-track disconnect detected!"
    assert verify["max_pad_dist_err_nm"] < 1000.0, "Intra-group pad distance distorted!"

    report_path = args.report_json
    if args.plot_dir and not report_path:
        os.makedirs(args.plot_dir, exist_ok=True)
        report_path = os.path.join(args.plot_dir, "floorplan_report.json")

    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        report_data = {
            "args": vars(args),
            "runtime_s": runtime_s,
            "board_counts": model["board_counts"],
            "edge_cuts_bbox": model["edge_cuts_bbox"],
            "extra_obstacles": model["extra_obstacles"],
            "ungrouped": model["ungrouped"],
            "ungrouped_only_nets": model["ungrouped_only_nets"],
            "excluded_nets": model["excluded_nets"],
            "included_nets_summary": [
                {"id": n["id"], "name": n["name"], "short_name": n["short_name"], "total_pads": n["total_pads"], "groups": n["groups"]}
                for n in model["included_nets"]
            ],
            "before": before_det,
            "top_candidates": [
                {"rank": idx + 1, "tag": s["tag"], "details": d}
                for idx, (s, d) in enumerate(zip(top_distinct, top_details))
            ],
            "verification": verify,
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report_data, f, indent=2)
        print(f"Saved JSON report: {report_path}")

    if args.plot_dir:
        plotter = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plot_floorplan.py")
        if os.path.exists(plotter):
            raw_candidates = [
                args.plot_python or None,
                shutil.which("python"),
                shutil.which("python3"),
                shutil.which("py"),
                sys.executable,
            ]
            py_candidates = []
            for cand in raw_candidates:
                if cand and cand not in py_candidates:
                    py_candidates.append(cand)
            ran = False
            for py_exe in py_candidates:
                is_py_launcher = os.path.basename(py_exe).lower() in ("py", "py.exe")
                cmd = [py_exe, "-3", plotter] if is_py_launcher else [py_exe, plotter]
                cmd += ["--report", report_path, "--out-dir", args.plot_dir]
                try:
                    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
                except FileNotFoundError:
                    continue
                if res.returncode == 0:
                    if res.stdout:
                        print(res.stdout.strip())
                    ran = True
                    break
            if not ran:
                print("Plotter could not find a Python with matplotlib; run plot_floorplan.py with system Python.", file=sys.stderr)


if __name__ == "__main__":
    main()

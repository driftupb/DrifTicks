"""PCB geometry, group boundary tracing, netclass mapping, and ratsnest crossing analytics."""

from __future__ import annotations

import fnmatch
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .kicad_env import resolve_pro_and_pcb
from .pcbnew_bridge import load_board_snapshot
from .sexp_parser import parse_pcb_header

_POWER_NET_PATTERNS = (
    re.compile(r"^(?:A|D|P|CHASSIS_?)?GND\d*$", re.IGNORECASE),
    re.compile(r"^VSS\w*$", re.IGNORECASE),
    re.compile(r"^VCC\w*$", re.IGNORECASE),
    re.compile(r"^VDD\w*$", re.IGNORECASE),
    re.compile(r"^V(?:BUS|BAT|IN|OUT|REF|CAP|CORE|SYS|ANA|DIG|DDA|DDD)\w*$", re.IGNORECASE),
    re.compile(r"^[+-]\d+(?:[.,V]\d*)?V?\w*$", re.IGNORECASE),
    re.compile(r"^PWR_\w*$", re.IGNORECASE),
    re.compile(r"^V_ANT\w*$", re.IGNORECASE),
    re.compile(r"^OR_\w*$", re.IGNORECASE),
)

_MAIN_COMP_PREFIXES = ("U", "J", "P", "Y", "X", "T", "M", "Q", "SW", "BT", "FL")


def is_power_or_gnd_net(net_name: str) -> bool:
    """Return True if a net is empty, unconnected, or a power/ground rail."""
    if not net_name:
        return True
    low = net_name.lower()
    if low.startswith("unconnected-"):
        return True
    leaf = net_name.rsplit("/", 1)[-1].strip()
    if not leaf:
        return True
    for pat in _POWER_NET_PATTERNS:
        if pat.match(leaf):
            return True
    # Catch hierarchical power rails like /Power/VBUS_5V or /04_GNSS/VDD_ANT_FILT
    if any(tok in leaf.upper() for tok in ("GND", "VDD", "VCC", "VSS", "VBUS", "+3V3", "+5V", "+1V8", "+12V")):
        return True
    return False


def _natural_ref_key(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", ref)
    if m:
        return (m.group(1), int(m.group(2)), m.group(3))
    return (ref, 0, "")


def _group_label(group_idx: int, group_name: str, main_refs: list[str]) -> str:
    if group_name:
        return group_name
    if main_refs:
        return f"G{group_idx}({','.join(main_refs[:3])})"
    return f"G{group_idx}"


def _is_main_component(ref: str) -> bool:
    m = re.match(r"^([A-Za-z]+)", ref or "")
    if not m:
        return False
    return m.group(1).upper() in _MAIN_COMP_PREFIXES


def summarize_board(pcb_path: str) -> dict[str, Any]:
    """Summarize board counts, outline bbox, copper layers, and physical stackup."""
    snap = load_board_snapshot(pcb_path)
    hdr = parse_pcb_header(pcb_path)

    bbox = snap.get("board_bbox_mm")
    outline: dict[str, Any] = {"bbox_mm": bbox}
    if bbox:
        outline["width_mm"] = round(bbox[2] - bbox[0], 3)
        outline["height_mm"] = round(bbox[3] - bbox[1], 3)
    if hdr.get("board_thickness_mm") is not None:
        outline["thickness_mm"] = hdr["board_thickness_mm"]

    return {
        "file": hdr["file"],
        "pcbnew_version": snap.get("pcbnew_version"),
        "format_version": hdr.get("format_version"),
        "board_outline": outline,
        "copper_layer_count": snap.get("copper_layer_count"),
        "copper_layers": hdr.get("copper_layers") or snap.get("copper_layers", []),
        "counts": snap.get("counts", {}),
        "ungrouped_counts": snap.get("ungrouped_counts", {}),
        "stackup": hdr.get("stackup", {}),
    }


def list_groups(pcb_path: str) -> dict[str, Any]:
    """List every PCB_GROUP with bbox, footprint count, main ICs/connectors, internal copper, and ungrouped footprints."""
    snap = load_board_snapshot(pcb_path)

    fps_by_grp: dict[int, list[dict[str, Any]]] = defaultdict(list)
    ungrouped_fps: list[dict[str, Any]] = []
    for fp in snap.get("footprints", []):
        gidx = fp.get("group_idx")
        if gidx is None:
            ungrouped_fps.append(
                {
                    "ref": fp["ref"],
                    "value": fp["value"],
                    "layer": fp["layer"],
                    "x": fp["x"],
                    "y": fp["y"],
                }
            )
        else:
            fps_by_grp[gidx].append(fp)

    tracks_by_grp: Counter[int] = Counter()
    for tr in snap.get("tracks", []):
        if tr.get("group_idx") is not None:
            tracks_by_grp[tr["group_idx"]] += 1

    vias_by_grp: Counter[int] = Counter()
    for v in snap.get("vias", []):
        if v.get("group_idx") is not None:
            vias_by_grp[v["group_idx"]] += 1

    zones_by_grp: Counter[int] = Counter()
    for z in snap.get("zones", []):
        if z.get("group_idx") is not None:
            zones_by_grp[z["group_idx"]] += 1

    groups_out: list[dict[str, Any]] = []
    for grp in snap.get("groups", []):
        idx = grp["index"]
        name = grp.get("name") or ""
        gfps = sorted(fps_by_grp.get(idx, []), key=lambda f: _natural_ref_key(f["ref"]))
        main_comps = [
            {"ref": f["ref"], "value": f["value"]}
            for f in gfps
            if _is_main_component(f["ref"])
        ]
        main_refs = [c["ref"] for c in main_comps]

        bb = grp.get("bbox_mm")
        entry: dict[str, Any] = {
            "index": idx,
            "name": name,
            "label": _group_label(idx, name, main_refs),
            "bbox_mm": bb,
            "footprint_count": len(gfps),
            "main_components": main_comps,
            "internal_track_count": tracks_by_grp.get(idx, 0),
            "internal_via_count": vias_by_grp.get(idx, 0),
            "internal_zone_count": zones_by_grp.get(idx, 0),
        }
        if bb:
            entry["width_mm"] = round(bb[2] - bb[0], 3)
            entry["height_mm"] = round(bb[3] - bb[1], 3)
            entry["center_mm"] = [round((bb[0] + bb[2]) / 2.0, 3), round((bb[1] + bb[3]) / 2.0, 3)]
        groups_out.append(entry)

    ungrouped_fps.sort(key=lambda f: _natural_ref_key(f["ref"]))

    return {
        "file": str(Path(pcb_path).resolve()),
        "group_count": len(groups_out),
        "groups": groups_out,
        "ungrouped_footprint_count": len(ungrouped_fps),
        "ungrouped_footprints": ungrouped_fps,
    }


def list_netclasses(pcb_path_or_pro: str) -> dict[str, Any]:
    """Read netclass definitions from `.kicad_pro` and count mapped nets from `.kicad_pcb`."""
    pro_path, pcb_path = resolve_pro_and_pcb(pcb_path_or_pro)
    if pro_path is None:
        raise FileNotFoundError(
            f"Matching .kicad_pro project file not found alongside {pcb_path_or_pro}"
        )

    pro_data = json.loads(pro_path.read_text(encoding="utf-8"))
    ns = pro_data.get("net_settings") or {}
    raw_classes = ns.get("classes") or []
    assignments: dict[str, list[str] | str] = ns.get("netclass_assignments") or {}
    patterns: list[dict[str, str]] = ns.get("netclass_patterns") or []

    # Load actual board nets if .kicad_pcb is available
    board_nets: list[str] = []
    if pcb_path is not None:
        hdr = parse_pcb_header(pcb_path)
        board_nets = sorted(name for name in hdr.get("nets", {}).values() if name)

    # Index patterns by netclass
    patterns_by_nc: dict[str, list[str]] = defaultdict(list)
    for p in patterns:
        nc = p.get("netclass")
        pat = p.get("pattern")
        if nc and pat:
            patterns_by_nc[nc].append(pat)

    # Map each board net to its matched netclasses
    class_priority = {c.get("name", ""): c.get("priority", 2147483647) for c in raw_classes}
    matched_nets_by_nc: dict[str, list[str]] = defaultdict(list)
    primary_nets_by_nc: dict[str, list[str]] = defaultdict(list)

    for net in board_nets:
        matched: set[str] = set()
        # Explicit assignment
        if net in assignments:
            val = assignments[net]
            if isinstance(val, list):
                matched.update(str(v) for v in val if v)
            elif val:
                matched.add(str(val))
        # Wildcard pattern rules
        for p in patterns:
            pat = p.get("pattern") or ""
            nc = p.get("netclass") or ""
            if pat and nc and fnmatch.fnmatchcase(net, pat):
                matched.add(nc)

        if not matched:
            matched.add("Default")

        for nc in matched:
            matched_nets_by_nc[nc].append(net)

        # Highest precedence (lowest priority number) netclass
        primary = min(matched, key=lambda nc: (class_priority.get(nc, 2147483647), nc))
        primary_nets_by_nc[primary].append(net)

    classes_out: list[dict[str, Any]] = []
    for c in sorted(raw_classes, key=lambda x: (x.get("priority", 2147483647), x.get("name", ""))):
        name = c.get("name", "")
        mapped = matched_nets_by_nc.get(name, [])
        primary_mapped = primary_nets_by_nc.get(name, [])
        classes_out.append(
            {
                "name": name,
                "priority": c.get("priority"),
                "track_width_mm": c.get("track_width"),
                "clearance_mm": c.get("clearance"),
                "diff_pair_width_mm": c.get("diff_pair_width"),
                "diff_pair_gap_mm": c.get("diff_pair_gap"),
                "diff_pair_via_gap_mm": c.get("diff_pair_via_gap"),
                "via_diameter_mm": c.get("via_diameter"),
                "via_drill_mm": c.get("via_drill"),
                "microvia_diameter_mm": c.get("microvia_diameter"),
                "microvia_drill_mm": c.get("microvia_drill"),
                "patterns": patterns_by_nc.get(name, []),
                "mapped_net_count": len(mapped),
                "primary_net_count": len(primary_mapped),
                "sample_nets": mapped[:8],
            }
        )

    return {
        "pro_file": str(pro_path),
        "pcb_file": str(pcb_path) if pcb_path else None,
        "total_board_nets": len(board_nets),
        "netclass_count": len(classes_out),
        "netclasses": classes_out,
    }


def _classify_edge_and_perimeter(
    x: float, y: float, bbox: list[float]
) -> tuple[str, float, float]:
    """Map point `(x, y)` onto the nearest edge of `bbox=[xmin, ymin, xmax, ymax]`.

    KiCad coordinate system: X right, Y down.
    - N = top edge (ymin), clockwise left -> right
    - E = right edge (xmax), clockwise top -> bottom
    - S = bottom edge (ymax), clockwise right -> left
    - W = left edge (xmin), clockwise bottom -> top

    Returns `(edge_name, dist_to_edge_mm, unwrapped_perimeter_t_mm)`.
    """
    xmin, ymin, xmax, ymax = bbox
    w = max(xmax - xmin, 1e-6)
    h = max(ymax - ymin, 1e-6)

    cx = min(max(x, xmin), xmax)
    cy = min(max(y, ymin), ymax)

    dists = {
        "N": abs(y - ymin),
        "E": abs(xmax - x),
        "S": abs(ymax - y),
        "W": abs(x - xmin),
    }
    edge = min(dists, key=lambda k: dists[k])
    d_edge = dists[edge]

    if edge == "N":
        t = cx - xmin
    elif edge == "E":
        t = w + (cy - ymin)
    elif edge == "S":
        t = w + h + (xmax - cx)
    else:
        t = 2.0 * w + h + (ymax - cy)

    return edge, round(d_edge, 3), round(t, 3)


def extract_group_boundaries(
    pcb_path: str,
    anchor_ref: str = "U1",
    exclude_power: bool = True,
) -> dict[str, Any]:
    """Find every PCB_GROUP sharing signal nets with `anchor_ref`, trace intra-group copper to
    each net's outermost exit pad/TP, and return per-edge order + unwrapped 1D clockwise sequence.
    """
    snap = load_board_snapshot(pcb_path)
    footprints = snap.get("footprints", [])
    tracks = snap.get("tracks", [])
    vias = snap.get("vias", [])
    groups = snap.get("groups", [])

    # Locate anchor footprint
    anchor_fp = None
    for fp in footprints:
        if fp["ref"].upper() == anchor_ref.upper():
            anchor_fp = fp
            break
    if anchor_fp is None:
        raise ValueError(f"Anchor footprint '{anchor_ref}' not found in board.")

    anchor_group_idx = anchor_fp.get("group_idx")
    anchor_bbox = anchor_fp.get("bbox_mm") or [
        anchor_fp["x"] - 1.0,
        anchor_fp["y"] - 1.0,
        anchor_fp["x"] + 1.0,
        anchor_fp["y"] + 1.0,
    ]
    ax = (anchor_bbox[0] + anchor_bbox[2]) / 2.0
    ay = (anchor_bbox[1] + anchor_bbox[3]) / 2.0

    # Anchor signal nets and pad coordinates
    anchor_net_pads: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pad in anchor_fp.get("pads", []):
        net = pad.get("net") or ""
        if not net:
            continue
        if exclude_power and is_power_or_gnd_net(net):
            continue
        anchor_net_pads[net].append(pad)

    anchor_nets = set(anchor_net_pads.keys())

    # Index footprints, tracks, vias by group
    fps_by_grp: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for fp in footprints:
        if fp.get("group_idx") is not None:
            fps_by_grp[fp["group_idx"]].append(fp)

    tracks_by_grp_net: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for tr in tracks:
        gidx = tr.get("group_idx")
        net = tr.get("net") or ""
        if gidx is not None and net in anchor_nets:
            tracks_by_grp_net[(gidx, net)].append(tr)

    vias_by_grp_net: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for v in vias:
        gidx = v.get("group_idx")
        net = v.get("net") or ""
        if gidx is not None and net in anchor_nets:
            vias_by_grp_net[(gidx, net)].append(v)

    # Anchor's own boundary sequence for all shared nets
    anchor_exits: list[dict[str, Any]] = []
    for net, pads in anchor_net_pads.items():
        # Pick pad closest to anchor bbox edge
        best_pad = min(
            pads,
            key=lambda p: _classify_edge_and_perimeter(p["x"], p["y"], anchor_bbox)[1],
        )
        edge, d_edge, t = _classify_edge_and_perimeter(best_pad["x"], best_pad["y"], anchor_bbox)
        anchor_exits.append(
            {
                "net": net,
                "pad": f"{anchor_fp['ref']}.{best_pad['num']}",
                "x": best_pad["x"],
                "y": best_pad["y"],
                "edge": edge,
                "t_mm": t,
            }
        )
    anchor_exits.sort(key=lambda e: e["t_mm"])
    anchor_edges: dict[str, list[dict[str, Any]]] = {"N": [], "E": [], "S": [], "W": []}
    for e in anchor_exits:
        anchor_edges[e["edge"]].append(e)

    # Analyze each group sharing nets with anchor
    group_boundaries: list[dict[str, Any]] = []
    for grp in groups:
        idx = grp["index"]
        if idx == anchor_group_idx:
            continue
        gfps = fps_by_grp.get(idx, [])
        if not gfps:
            continue

        # Collect pads in this group on anchor_nets
        net_pads: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fp in gfps:
            for pad in fp.get("pads", []):
                net = pad.get("net") or ""
                if net in anchor_nets:
                    net_pads[net].append(
                        {
                            "ref": fp["ref"],
                            "value": fp["value"],
                            "pad_num": pad["num"],
                            "x": pad["x"],
                            "y": pad["y"],
                            "is_tp": fp["ref"].upper().startswith("TP"),
                        }
                    )

        if not net_pads:
            continue

        gbb = grp.get("bbox_mm")
        if not gbb:
            xs = [p["x"] for plist in net_pads.values() for p in plist]
            ys = [p["y"] for plist in net_pads.values() for p in plist]
            gbb = [min(xs), min(ys), max(xs), max(ys)]

        gx = (gbb[0] + gbb[2]) / 2.0
        gy = (gbb[1] + gbb[3]) / 2.0
        main_refs = [f["ref"] for f in sorted(gfps, key=lambda f: _natural_ref_key(f["ref"])) if _is_main_component(f["ref"])]

        exits: list[dict[str, Any]] = []
        for net, pads in net_pads.items():
            # Trace intra-group copper: combine pads + track endpoints + vias on this net
            g_tracks = tracks_by_grp_net.get((idx, net), [])
            g_vias = vias_by_grp_net.get((idx, net), [])

            # Candidate exit pads: prefer TP pads if present, else outermost pad closest to bbox perimeter
            candidates: list[dict[str, Any]] = []
            for p in pads:
                edge, d_edge, t = _classify_edge_and_perimeter(p["x"], p["y"], gbb)
                dist_from_center = math.hypot(p["x"] - gx, p["y"] - gy)
                dist_to_anchor = math.hypot(p["x"] - ax, p["y"] - ay)
                candidates.append(
                    {
                        "net": net,
                        "exit_pad": f"{p['ref']}.{p['pad_num']}",
                        "ref": p["ref"],
                        "is_tp": p["is_tp"],
                        "x": p["x"],
                        "y": p["y"],
                        "edge": edge,
                        "dist_to_bbox_edge_mm": d_edge,
                        "t_mm": t,
                        "dist_from_center_mm": round(dist_from_center, 3),
                        "dist_to_anchor_mm": round(dist_to_anchor, 3),
                        "intra_group_tracks": len(g_tracks),
                        "intra_group_vias": len(g_vias),
                    }
                )

            # Check if an intra-group track endpoint extends even closer to the boundary than any pad
            # (e.g., stub trace exiting the group)
            best_pad = min(
                candidates,
                key=lambda c: (
                    0 if c["is_tp"] else 1,
                    c["dist_to_bbox_edge_mm"],
                    c["dist_to_anchor_mm"],
                ),
            )

            # Record outermost copper endpoint if a track stub goes beyond the exit pad
            if g_tracks:
                best_tr_pt = None
                best_tr_d = best_pad["dist_to_bbox_edge_mm"]
                for tr in g_tracks:
                    for px, py in ((tr["x1"], tr["y1"]), (tr["x2"], tr["y2"])):
                        e_tr, d_tr, t_tr = _classify_edge_and_perimeter(px, py, gbb)
                        if d_tr + 0.25 < best_tr_d:
                            best_tr_d = d_tr
                            best_tr_pt = (px, py, e_tr, d_tr, t_tr)
                if best_tr_pt is not None and not best_pad["is_tp"]:
                    best_pad["copper_exit_xy"] = [best_tr_pt[0], best_tr_pt[1]]
                    best_pad["edge"] = best_tr_pt[2]
                    best_pad["dist_to_bbox_edge_mm"] = best_tr_pt[3]
                    best_pad["t_mm"] = best_tr_pt[4]

            exits.append(best_pad)

        exits.sort(key=lambda e: e["t_mm"])
        edges: dict[str, list[dict[str, Any]]] = {"N": [], "E": [], "S": [], "W": []}
        for e in exits:
            edges[e["edge"]].append(
                {
                    "net": e["net"],
                    "exit_pad": e["exit_pad"],
                    "x": e["x"],
                    "y": e["y"],
                    "t_mm": e["t_mm"],
                }
            )

        group_boundaries.append(
            {
                "group_index": idx,
                "group_name": grp.get("name") or "",
                "label": _group_label(idx, grp.get("name") or "", main_refs),
                "bbox_mm": gbb,
                "shared_net_count": len(exits),
                "edges": edges,
                "unwrapped_sequence": [
                    {
                        "net": e["net"],
                        "exit_pad": e["exit_pad"],
                        "edge": e["edge"],
                        "t_mm": e["t_mm"],
                        "x": e["x"],
                        "y": e["y"],
                    }
                    for e in exits
                ],
            }
        )

    group_boundaries.sort(key=lambda g: (-g["shared_net_count"], g["group_index"]))

    return {
        "file": str(Path(pcb_path).resolve()),
        "anchor": {
            "ref": anchor_fp["ref"],
            "value": anchor_fp["value"],
            "group_idx": anchor_group_idx,
            "bbox_mm": anchor_bbox,
            "signal_net_count": len(anchor_nets),
            "edges": anchor_edges,
            "unwrapped_sequence": anchor_exits,
        },
        "exclude_power": exclude_power,
        "connected_group_count": len(group_boundaries),
        "groups": group_boundaries,
    }


def _ccw(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    p4: tuple[float, float],
    eps: float = 1e-6,
) -> bool:
    """Return True if closed segments p1-p2 and p3-p4 properly cross (excluding shared endpoints)."""
    # Fast bbox reject
    if (
        max(p1[0], p2[0]) < min(p3[0], p4[0]) - eps
        or max(p3[0], p4[0]) < min(p1[0], p2[0]) - eps
        or max(p1[1], p2[1]) < min(p3[1], p4[1]) - eps
        or max(p3[1], p4[1]) < min(p1[1], p2[1]) - eps
    ):
        return False

    # Ignore shared endpoints
    for a in (p1, p2):
        for b in (p3, p4):
            if abs(a[0] - b[0]) <= 1e-4 and abs(a[1] - b[1]) <= 1e-4:
                return False

    d1 = _ccw(p3[0], p3[1], p4[0], p4[1], p1[0], p1[1])
    d2 = _ccw(p3[0], p3[1], p4[0], p4[1], p2[0], p2[1])
    d3 = _ccw(p1[0], p1[1], p2[0], p2[1], p3[0], p3[1])
    d4 = _ccw(p1[0], p1[1], p2[0], p2[1], p4[0], p4[1])

    return ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
        (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
    )


def _prim_mst(nodes: list[tuple[str, float, float]]) -> list[tuple[str, str, tuple[float, float], tuple[float, float], float]]:
    """Build Euclidean MST over `nodes = [(owner_id, x, y), ...]` using Prim's algorithm."""
    n = len(nodes)
    if n < 2:
        return []
    in_tree = [False] * n
    in_tree[0] = True
    edges: list[tuple[str, str, tuple[float, float], tuple[float, float], float]] = []

    for _ in range(n - 1):
        best_dist = float("inf")
        best_u = -1
        best_v = -1
        for u in range(n):
            if not in_tree[u]:
                continue
            _, ux, uy = nodes[u]
            for v in range(n):
                if in_tree[v]:
                    continue
                _, vx, vy = nodes[v]
                d = math.hypot(vx - ux, vy - uy)
                if d < best_dist:
                    best_dist = d
                    best_u = u
                    best_v = v
        if best_v < 0:
            break
        in_tree[best_v] = True
        ou, ux, uy = nodes[best_u]
        ov, vx, vy = nodes[best_v]
        edges.append((ou, ov, (ux, uy), (vx, vy), best_dist))
    return edges


def score_ratsnest_crossings(pcb_path: str, exclude_power: bool = True) -> dict[str, Any]:
    """Build MST per inter-group signal net and report total crossings, wirelength (mm),
    group bbox overlaps, and top 10 crossing-hotspot nets and group pairs.
    """
    snap = load_board_snapshot(pcb_path)
    groups = snap.get("groups", [])
    footprints = snap.get("footprints", [])

    # Build human-readable labels for groups
    fps_by_grp: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for fp in footprints:
        if fp.get("group_idx") is not None:
            fps_by_grp[fp["group_idx"]].append(fp)

    group_labels: dict[str, str] = {}
    for grp in groups:
        idx = grp["index"]
        main_refs = [
            f["ref"]
            for f in sorted(fps_by_grp.get(idx, []), key=lambda f: _natural_ref_key(f["ref"]))
            if _is_main_component(f["ref"])
        ]
        group_labels[f"G{idx}"] = _group_label(idx, grp.get("name") or "", main_refs)

    # Collect pads per (net, owner_id) where owner_id is "G<idx>" or "FP:<ref>"
    net_owner_pts: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for fp in footprints:
        gidx = fp.get("group_idx")
        owner = f"G{gidx}" if gidx is not None else f"FP:{fp['ref']}"
        if owner not in group_labels:
            group_labels[owner] = owner
        for pad in fp.get("pads", []):
            net = pad.get("net") or ""
            if not net:
                continue
            if exclude_power and is_power_or_gnd_net(net):
                continue
            net_owner_pts[net][owner].append((pad["x"], pad["y"]))

    # Build MST edges for every inter-group net (>= 2 distinct owners)
    mst_edges: list[dict[str, Any]] = []
    total_wirelength = 0.0
    inter_group_net_count = 0

    for net, owner_map in net_owner_pts.items():
        if len(owner_map) < 2:
            continue
        inter_group_net_count += 1
        # Use centroid of pads within each owner as the terminal point for that net
        nodes: list[tuple[str, float, float]] = []
        for owner, pts in owner_map.items():
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            nodes.append((owner, cx, cy))

        for ou, ov, p1, p2, dist in _prim_mst(nodes):
            total_wirelength += dist
            mst_edges.append(
                {
                    "net": net,
                    "u": ou,
                    "v": ov,
                    "p1": p1,
                    "p2": p2,
                    "length_mm": dist,
                }
            )

    # Count crossings across MST edges of different nets
    total_crossings = 0
    net_crossings: Counter[str] = Counter()
    group_pair_crossings: Counter[tuple[str, str]] = Counter()

    m = len(mst_edges)
    for i in range(m):
        ei = mst_edges[i]
        p1, p2 = ei["p1"], ei["p2"]
        net_i = ei["net"]
        pair_i = tuple(sorted((ei["u"], ei["v"])))
        for j in range(i + 1, m):
            ej = mst_edges[j]
            if ej["net"] == net_i:
                continue
            if _segments_intersect(p1, p2, ej["p1"], ej["p2"]):
                total_crossings += 1
                net_crossings[net_i] += 1
                net_crossings[ej["net"]] += 1
                pair_j = tuple(sorted((ej["u"], ej["v"])))
                group_pair_crossings[pair_i] += 1
                group_pair_crossings[pair_j] += 1

    # Group bbox overlaps
    overlaps: list[dict[str, Any]] = []
    valid_groups = [g for g in groups if g.get("bbox_mm")]
    for i in range(len(valid_groups)):
        ga = valid_groups[i]
        ba = ga["bbox_mm"]
        for j in range(i + 1, len(valid_groups)):
            gb = valid_groups[j]
            bb = gb["bbox_mm"]
            ox1 = max(ba[0], bb[0])
            oy1 = max(ba[1], bb[1])
            ox2 = min(ba[2], bb[2])
            oy2 = min(ba[3], bb[3])
            if ox2 > ox1 and oy2 > oy1:
                area = round((ox2 - ox1) * (oy2 - oy1), 3)
                overlaps.append(
                    {
                        "group_a": group_labels.get(f"G{ga['index']}", f"G{ga['index']}"),
                        "group_b": group_labels.get(f"G{gb['index']}", f"G{gb['index']}"),
                        "overlap_area_mm2": area,
                        "overlap_bbox_mm": [round(ox1, 3), round(oy1, 3), round(ox2, 3), round(oy2, 3)],
                    }
                )
    overlaps.sort(key=lambda o: -o["overlap_area_mm2"])

    top_nets = [
        {"net": net, "crossings": cnt}
        for net, cnt in net_crossings.most_common(10)
    ]
    top_group_pairs = [
        {
            "group_a": group_labels.get(a, a),
            "group_b": group_labels.get(b, b),
            "crossings": cnt,
        }
        for (a, b), cnt in group_pair_crossings.most_common(10)
    ]

    return {
        "file": str(Path(pcb_path).resolve()),
        "exclude_power": exclude_power,
        "inter_group_net_count": inter_group_net_count,
        "mst_edge_count": m,
        "total_crossings": total_crossings,
        "total_wirelength_mm": round(total_wirelength, 2),
        "group_bbox_overlap_count": len(overlaps),
        "group_bbox_overlaps": overlaps,
        "top_crossing_nets": top_nets,
        "top_crossing_group_pairs": top_group_pairs,
    }

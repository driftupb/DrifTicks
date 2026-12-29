"""Electrical placement constraints, independent of initial placement and net labels."""
from collections import Counter
import math


def endpoint(parts, identifier):
    ref, number = identifier.rsplit(".", 1)
    if not number or ref not in parts:
        raise ValueError(f"Unknown terminal {identifier}")
    pads = [p for p in parts[ref]["pads"] if p["num"] == number and p["net"]]
    if not pads or len({p["net"] for p in pads}) != 1 or pads[0]["net"].startswith("unconnected-"):
        raise ValueError(f"Missing, disconnected or ambiguous terminal {identifier}")
    return ref, pads


def compile_intent(parts, intent=None):
    """Validate path edges, assign local ownership and preserve independent budgets."""
    from .clustering import _is_gnd_net
    intent = intent or {}
    unknown = intent.keys() - {"links", "owners", "defer_test_points"}
    if unknown:
        raise ValueError(f"Unknown intent keys: {sorted(unknown)}")
    owners = dict(intent.get("owners", {}))
    for member, owner in owners.items():
        if member not in parts or owner not in parts or owner in owners:
            raise ValueError(f"Invalid ownership: {member} -> {owner}")
    links = []
    for edge in intent.get("links", []):
        if edge.keys() - {"from", "to", "max_mm", "role", "weight"}:
            raise ValueError(f"Unknown link property: {edge}")
        a, pa = endpoint(parts, edge["from"])
        b, pb = endpoint(parts, edge["to"])
        net = pa[0]["net"]
        if a == b or net != pb[0]["net"] or _is_gnd_net(net):
            raise ValueError(f"Invalid or disconnected link {edge}")
        limit = float(edge["max_mm"])
        weight = float(edge.get("weight", 10))
        if not all(math.isfinite(v) and v > 0 for v in (limit, weight)):
            raise ValueError("Invalid budget or weight")
        links.append({**edge, "net": net, "max_mm": limit, "weight": weight})
    return owners, links


def audit_links(parts, links):
    result = []
    for edge in links:
        _, pa = endpoint(parts, edge["from"])
        _, pb = endpoint(parts, edge["to"])
        d = min(math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for p in pa for q in pb)
        result.append({**edge, "distance_mm": round(d, 5), "ok": d <= edge["max_mm"] + 1e-6})
    return result


def supply_bindings(parts, caps, anchors, owners):
    """Match rail-compatible demand, sharing only after equivalent unused pins.
    Ties are resolved by natural reference order, never by staging coordinates.
    """
    from .clustering import _is_decoupling_cap, _natural_key, _ref_prefix
    def page(fp):
        path = fp.get("sheet_path", "")
        return path.rsplit("/", 1)[0] if path else ""

    uses, loads = Counter(), Counter()
    bindings = {}
    for ref in sorted(caps, key=lambda r: (r not in owners, _natural_key(r))):
        cap = parts[ref]
        decap, rail = _is_decoupling_cap(cap)
        if not decap:
            continue
        choices = []
        for a in anchors:
            if ref in owners and owners[ref] != a:
                continue
            fp = parts[a]
            if ref not in owners and _ref_prefix(a) not in ("U", "IC", "Y", "X"):
                continue
            same_page = bool(page(cap) and page(cap) == page(fp))
            same_file = bool(cap.get("sheet_file") and cap["sheet_file"] == fp.get("sheet_file"))
            if ref not in owners and cap.get("sheet_file") and not (same_page or same_file):
                continue
            pins = {p["num"] for p in fp["pads"] if p["net"] == rail and p["num"]}
            for pin in pins:
                rank = (not same_page, not same_file, uses[a, pin], loads[a, rail],
                        _natural_key(a), _natural_key("P" + pin))
                choices.append((rank, a, pin))
        if not choices:
            continue
        _, a, pin = min(choices)
        uses[a, pin] += 1
        loads[a, rail] += 1
        bindings[ref] = dict(cap_ref=ref, target_ic=a, target_pin=pin, rail=rail, max_dist_mm=3.5)
    return bindings


def audit_bindings(parts, bindings):
    """Check the exact saved capacitor-to-pin plan without reassigning nearby parts."""
    checks = []
    seen = set()
    for entry in bindings:
        cap = entry["cap_ref"]
        ic, pin = entry["target_ic"], entry["target_pin"]
        rail, limit = entry["rail"], float(entry["max_dist_mm"])
        if cap in seen or cap == ic or not rail or not math.isfinite(limit) or limit <= 0:
            raise ValueError(f"Invalid capacitor binding for {cap}")
        seen.add(cap)
        _, target = endpoint(parts, f"{ic}.{pin}")
        pads = [p for p in parts[cap]["pads"] if p["net"] == rail] if cap in parts else []
        if not pads or target[0]["net"] != rail:
            raise ValueError(f"Invalid supply connection {cap} -> {ic}.{pin} on {rail}")
        d = min(math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for p in pads for q in target)
        checks.append(dict(entry, distance_mm=round(d, 5), within_target=d <= limit + 1e-6))
    return checks


def validate_corridors(rectangles):
    """Board-coordinate rectangles reserved for signal escape (mm)."""
    result = []
    for rect in rectangles or []:
        l,t,r,b = map(float, rect)
        if not (l < r and t < b and all(math.isfinite(v) for v in (l,t,r,b))):
            raise ValueError(f"Invalid routing corridor {rect}")
        result.append((l,t,r,b))
    return result


def audit_corridors(rich, corridors):
    """Check saved placement and copper extents. Conservatively bound tracks by AABB.
    This checks pre-routing whitespace, not zones, impedance or route completion.
    """
    rects = validate_corridors(corridors)
    if rich["track_count"] != len(rich.get("track_boxes", [])):
        raise ValueError("Re-extract with include_tracks=True")
    obstacles = []
    for fp in rich["footprints"]:
        obstacles.append((fp["ref"],fp["courtyard_bbox_mm"]))
        for p in fp["pads"]:
            x,y = p["x"],p["y"]
            w,h = p["w"]/2, p["h"]/2
            obstacles.append((fp["ref"]+"."+p["num"],[x-w,y-h,x+w,y+h]))
    for v in rich["vias"]:
        x,y,h = v["x"],v["y"],v["size_mm"]/2
        obstacles.append((f"via {v['net']} at {x},{y}",[x-h,y-h,x+h,y+h]))
    for tr in rich.get("track_boxes", []):
        obstacles.append((f"{tr['layer']} {tr['net']}",tr["bbox"]))
    checks = []
    for l,t,r,b in rects:
        conflicts = [name for name,box in obstacles if not box or
                     (box[0]<r and box[1]<b and box[2]>l and box[3]>t)]
        checks.append({"box":[l,t,r,b],"conflicts":conflicts,"ok":not conflicts})
    return checks

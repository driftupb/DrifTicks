"""Deterministic, front-side placement experiment with fixed cells and pin budgets.

Inputs are extracted pcbnew geometry, not schematic symbols. This stage does not
route, move existing copper or guarantee KiCad DRC. No board writes here.
"""
from collections import defaultdict
import math
import numpy as np

from .clustering import _natural_key, _ref_prefix, _is_gnd_net
from .intent import compile_intent, supply_bindings, audit_links, audit_bindings
from .pcbnew_ops import rotate_local_bbox, rotate_local_xy


def construct_placement(rich, fixed, intent=None, margin_mm=1., gap_mm=.15, corridors=None, probe_banks=None, route_plan=None):
    """Place remaining small components around contacts. Fixed poses are [x,y,angle]."""
    parts = {p["ref"]: p for p in rich["footprints"]}
    if len(parts) != len(rich["footprints"]) or any(p["layer"] != "F.Cu" for p in parts.values()):
        raise ValueError("Requires unique references and front-side parts")
    if rich.get("track_count") or rich.get("vias"):
        raise ValueError("Use a copper-free staging board")
    if gap_mm < 0 or margin_mm < 0:
        raise ValueError("Invalid clearance")
    owners, links = compile_intent(parts, intent)
    anchors = [r for r in parts if _ref_prefix(r) in ("U","IC","X","Y")]
    bindings = supply_bindings(parts, parts.keys(), anchors, owners)
    for edge in links:
        for start,end in (("from","to"),("to","from")):
            cap,_ = edge[start].rsplit(".",1)
            device,pin = edge[end].rsplit(".",1)
            if cap in bindings and device in anchors and bindings[cap]["rail"] == edge["net"]:
                if cap in owners and owners[cap] != device:
                    raise ValueError(f"Conflicting owner for {cap}")
                bindings[cap].update(target_ic=device,target_pin=pin,max_dist_mm=edge["max_mm"])
    xmin,ymin,xmax,ymax = rich["board_bbox_mm"]
    from .intent import validate_corridors
    placed = {}
    boxes = {f"#corridor{i}": box for i,box in enumerate(validate_corridors(corridors))}
    netpoints = defaultdict(list)
    targets = defaultdict(list)
    for edge in links:
        for start,end in (("from","to"),("to","from")):
            r,p = edge[start].rsplit(".",1)
            u,q = edge[end].rsplit(".",1)
            targets[r].append((p,u,q,edge["max_mm"],edge["weight"]))
    for r,b in bindings.items():
        pin = next(p["num"] for p in parts[r]["pads"] if p["net"] == b["rail"])
        if not any(t[0] == pin for t in targets[r]):
            targets[r].append((pin,b["target_ic"],b["target_pin"],b["max_dist_mm"],20))

    def put(r,x,y,angle):
        f = parts[r]
        if angle % 90 or not all(math.isfinite(z) for z in (x,y,angle)):
            raise ValueError(f"Bad pose for {r}")
        a,b,c,d = rotate_local_bbox(f["local_courtyard_mm"],angle)
        box = (x+a,y+b,x+c,y+d)
        for other,(l,t,h,k) in boxes.items():
            if min(x+c,h) > max(x+a,l)+1e-6 and min(y+d,k) > max(y+b,t)+1e-6:
                raise ValueError(f"Collision {r} / {other}")
        boxes[r] = box
        pads = []
        for p in f["pads"]:
            dx,dy = rotate_local_xy(p["lx"],p["ly"],angle)
            moved = dict(p,x=x+dx,y=y+dy)
            if "w" in p and (angle-f["rot_deg"]) % 180:
                moved["w"], moved["h"] = p["h"], p["w"]
            pads.append(moved)
            if p["net"] and not r.startswith("TP"):
                netpoints[p["net"]].append((x+dx,y+dy))
        placed[r] = dict(f,x=x,y=y,rot_deg=angle,pads=pads)

    for r,f in parts.items():
        if f["locked"] and tuple(fixed.get(r,())) != (f["x"],f["y"],f["rot_deg"]):
            raise ValueError(f"Preserve locked pose of {r}")
    for r in sorted(fixed,key=_natural_key):
        put(r,*fixed[r])
    missing = (set(anchors) | set(owners.values())) - placed.keys()
    if missing:
        raise ValueError(f"Provide fixed anchor poses: {sorted(missing)}")

    from .pin_bank import solve_pin_bank
    banks = {}
    for u in sorted(anchors,key=_natural_key):
        caps = [(parts[r],b) for r,b in bindings.items()
                if b["target_ic"]==u and r not in placed and len(parts[r]["pads"])==2]
        if len(caps)<5:
            continue
        row = solve_pin_bank(placed[u],caps,boxes,rich["board_bbox_mm"],gap_mm,margin_mm)
        banks[u] = "joint" if row else "fallback"
        for pose in row or []:
            put(*pose)

    # Hand off routed anchor cells to infill. Routes may pass underneath their
    # own anchors and between pads, but deferred components must leave them free.
    if route_plan is not None:
        if route_plan.collisions():
            raise ValueError(f"Conflicting critical routes: {route_plan.collisions()}")
        for i, rect in enumerate(route_plan.envelopes()):
            boxes[f"#route{i}"] = rect

    def attraction(r):
        f = parts[r]
        terms = []
        for p in f["pads"]:
            n = p["net"]
            bound = [(u,q,m,w) for pin,u,q,m,w in targets[r] if pin==p["num"] and u in placed]
            if bound:
                for u,q,m,w in bound:
                    points = [(z["x"],z["y"]) for z in placed[u]["pads"] if z["num"]==q]
                    terms.append((p,points,m,w))
            elif n and not _is_gnd_net(n) and n not in ("+3V3","+5V") and netpoints.get(n):
                terms.append((p,netpoints[n],None,1))
        if not terms and r in owners:
            u = placed[owners[r]]
            terms.append(({"lx":0,"ly":0},[(u["x"],u["y"])],None,1))
        return terms

    def choose(r,terms):
        # Each candidate lattice is centered on an actual terminal, not the staging grid.
        if terms:
            base = max(terms,key=lambda term:term[3])
            x,y = base[1][0]
        else:
            x,y = (xmin+xmax)/2,(ymin+ymax)/2
        obstacles = np.array(list(boxes.values()),dtype=float).reshape(-1,4)
        for radius,step in [(7,.25),(16,.5),(max(xmax-xmin,ymax-ymin),1.)]:
            offsets = np.arange(-radius,radius+.01,step)
            xx, yy = np.meshgrid(offsets+x,offsets+y)
            best = None
            for angle in (0,90,180,270):
                l,t,h,k = rotate_local_bbox(parts[r]["local_courtyard_mm"],angle)
                xs,ys = xx[0],yy[:,0]
                mask = ((xx+l >= xmin+margin_mm)&(xx+h <= xmax-margin_mm)&
                        (yy+t >= ymin+margin_mm)&(yy+k <= ymax-margin_mm))
                # Rasterize forbidden center intervals, leaving the true footprint extents intact.
                left,top,right,bottom = obstacles.T
                ix = xs.searchsorted(left-h-gap_mm)
                jx = xs.searchsorted(right-l+gap_mm,side="right")
                iy = ys.searchsorted(top-k-gap_mm)
                jy = ys.searchsorted(bottom-t+gap_mm,side="right")
                for i in np.flatnonzero((ix<jx)&(iy<jy)):
                    mask[iy[i]:jy[i],ix[i]:jx[i]] = False
                X,Y = xx[mask], yy[mask]
                if not X.size:
                    continue
                cost = .001*np.hypot(X-x,Y-y)
                excess = np.zeros_like(cost)
                for p,points,limit,w in terms:
                    dx,dy = rotate_local_xy(p["lx"],p["ly"],angle)
                    ds = np.minimum.reduce([np.hypot(X+dx-a,Y+dy-b) for a,b in points])
                    if limit is not None:
                        excess = np.maximum(excess, np.maximum(0,ds-limit))
                    cost += ds*w
                i = np.lexsort((cost,excess))[0]
                candidate = (excess[i],cost[i],angle,float(X[i]),float(Y[i]))
                if best is None or candidate < best:
                    best = candidate
            if best:
                _,_,angle,cx,cy = best
                return cx,cy,angle
        raise ValueError(f"No free location found for {r}")

    # Distribute free ground probes over the board, without moving the signal probes.
    ground = sorted((r for r,p in parts.items() if r.startswith("TP") and p["pads"]
                     and _is_gnd_net(p["pads"][0]["net"])),key=_natural_key)
    cols = max(1,math.ceil(math.sqrt(len(ground))))
    probes = {r:(xmin+(i%cols+.5)*(xmax-xmin)/cols,
                 ymin+(i//cols+.5)*(ymax-ymin)/math.ceil(len(ground)/cols))
              for i,r in enumerate(ground)}
    back_refs = {r for group in probe_banks or [] for row in group["rows"] for r in row}
    remaining = set(parts) - placed.keys() - back_refs
    unconstrained = []
    while remaining:
        def priority(r):
            terms = attraction(r)
            tightest = min((m for _,_,m,_ in terms if m is not None),default=1000)
            return (r.startswith("TP"), not terms, tightest, -len(terms), _natural_key(r))
        r = min(remaining,key=priority)
        terms = attraction(r)
        if not terms and r in probes:
            terms = [({"lx":0,"ly":0},[probes[r]],None,1)]
        if not terms:
            unconstrained.append(r)
        put(r,*choose(r,terms))
        remaining.remove(r)
    back, bank_info = {}, []
    if probe_banks:
        from .probe_banks import plan_probe_banks
        back, bank_info = plan_probe_banks(rich, placed, probe_banks)
        for ref, pose in back.items():
            f = parts[ref]
            placed[ref] = dict(f, **pose, pads=[dict(f["pads"][0], x=pose["x"], y=pose["y"], layer="B.Cu")])
    results = audit_links(placed, links)
    outside = [r for r,(l,t,h,k) in boxes.items() if _ref_prefix(r) not in ("J","P")
               and min(l-xmin,t-ymin,xmax-h,ymax-k) < 0]
    checked = audit_bindings(placed, bindings.values())
    return {"ok": not outside and all(i["ok"] for i in results)
                  and all(b["within_target"] for b in checked),
            "pin_banks":banks,"links":results,"bindings":checked,"unconstrained":unconstrained,
            "outside":outside,"probe_banks":bank_info,"footprints":[back.get(p["ref"]) or {k:p[k] for k in ("ref","x","y","rot_deg")}
                                            for p in placed.values()]}


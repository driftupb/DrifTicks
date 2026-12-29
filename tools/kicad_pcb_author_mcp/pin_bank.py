"""One-row bypass placement around rectangular IC pin banks, in board coordinates."""
import math
from ortools.sat.python import cp_model
from .pcbnew_ops import rotate_local_bbox, rotate_local_xy


def solve_pin_bank(anchor, caps, boxes, bounds, gap, margin, pitch=.05):
    """Solve lateral offsets jointly. Each cap faces the IC, outside its courtyard.

    caps contains (footprint, binding) pairs. Quantization is conservative.
    Return None on an unsatisfied row rather than silently relaxing a distance.
    """
    model = cp_model.CpModel()
    items, objectives = [], []
    left,top,right,bottom = boxes[anchor["ref"]]
    floor = lambda x: math.floor(x / pitch)
    ceil = lambda x: math.ceil(x / pitch)
    x0,y0,x1,y1 = bounds
    xints,yints = [],[]
    for cap, binding in caps:
        r = cap["ref"]
        p = next(p for p in anchor["pads"] if p["num"] == binding["target_pin"])
        q = next(q for q in cap["pads"] if q["net"] == binding["rail"])
        px,py = p["x"],p["y"]
        side = min(range(4),key=lambda i:[right-px,py-top,px-left,bottom-py][i])
        nx,ny = ((1,0),(0,-1),(-1,0),(0,1))[side]
        rot = min((0,90,180,270),key=lambda a:sum(u*v for u,v in
                  zip(rotate_local_xy(q["lx"],q["ly"],a),(nx,ny))))
        l,t,h,k = rotate_local_bbox(cap["local_courtyard_mm"],rot)
        dx,dy = rotate_local_xy(q["lx"],q["ly"],rot)
        radial = [ceil(right+gap-l),floor(top-gap-k),floor(left-gap-h),ceil(bottom+gap-t)][side]
        depth = abs(radial*pitch+(dx-px if nx else dy-py))
        radius = binding["max_dist_mm"]
        if depth > radius:
            return None
        span = math.sqrt(radius**2-depth**2)
        center = py-dy if nx else px-dx
        lo,hi = ceil(center-span),floor(center+span)
        if lo > hi:
            return None
        lane = model.NewIntVar(lo,hi,r)
        x,y = (radial,lane) if nx else (lane,radial)
        for z,low,high in [(x,ceil(x0+margin-l),floor(x1-margin-h)),
                           (y,ceil(y0+margin-t),floor(y1-margin-k))]:
            model.Add(z>=low)
            model.Add(z<=high)
        for ref,(a,b,c,d) in boxes.items():
            if ref == anchor["ref"]:
                continue
            if nx and (radial*pitch+h+gap<=a or radial*pitch+l-gap>=c):
                continue
            if ny and (radial*pitch+k+gap<=b or radial*pitch+t-gap>=d):
                continue
            before,after = (floor(b-gap-k),ceil(d+gap-t)) if nx else (floor(a-gap-h),ceil(c+gap-l))
            if before >= hi or after <= lo:
                continue
            switch = model.NewBoolVar(f"{r}_{ref}")
            model.Add(lane<=before).OnlyEnforceIf(switch)
            model.Add(lane>=after).OnlyEnforceIf(switch.Not())
        xints.append(model.NewFixedSizeIntervalVar(x+floor(l),ceil(h+gap)-floor(l),r+"x"))
        yints.append(model.NewFixedSizeIntervalVar(y+floor(t),ceil(k+gap)-floor(t),r+"y"))
        delta = model.NewIntVar(0,ceil(radius)+1,r+"d")
        model.AddAbsEquality(delta,lane-round(center/pitch))
        objectives.append(delta)
        items.append((r,x,y,rot))
    model.AddNoOverlap2D(xints,yints)
    worst = model.NewIntVar(0,ceil(max(b["max_dist_mm"] for _,b in caps))+1,"worst")
    model.AddMaxEquality(worst,objectives)
    model.Minimize((len(caps)*(ceil(max(b["max_dist_mm"] for _,b in caps))+1)+1)*worst+sum(objectives))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers=1
    solver.parameters.max_deterministic_time=1.
    status=solver.Solve(model)
    if status not in (cp_model.OPTIMAL,cp_model.FEASIBLE):
        return None
    return [(r,round(solver.Value(x)*pitch,5),round(solver.Value(y)*pitch,5),angle)
            for r,x,y,angle in items]

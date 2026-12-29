"""Place explicit banks of centered SMD test pads on B.Cu at probe pitch."""
import math
import numpy as np


def plan_probe_banks(rich, placed, groups, *, margin=2.0):
    """Align groups near local contacts. Pre-routing only, without existing copper."""
    if rich.get("track_count") or rich.get("vias"):
        raise ValueError("Plan probe banks before copper")
    parts = {p["ref"]: p for p in rich["footprints"]}
    xmin, ymin, xmax, ymax = rich["board_bbox_mm"]
    poses, obstacles, report = {}, [], []
    for f in placed.values():
        for p in f["pads"]:
            if p.get("is_pth") or p.get("drill_mm", 0) or not p.get("is_smd"):
                obstacles.append((p["x"], p["y"], p["w"]/2 + 1.5, p["h"]/2 + 1.5))
    for group in groups:
        rows = group["rows"]
        cx, cy = map(float, group["center"])
        pitch = float(group.get("pitch", 4.5))
        if not rows or not all(rows) or not all(map(math.isfinite, (cx, cy, pitch))) or pitch < 3:
            raise ValueError("Invalid probe bank dimensions")
        # KiCad coordinates viewed from the front. Reverse X for reading from the back.
        slots = [(ref, ((len(row)-1)/2-col)*pitch, (i-(len(rows)-1)/2)*pitch)
                 for i, row in enumerate(rows) for col, ref in enumerate(row)]
        if len(set(s[0] for s in slots)) != len(slots):
            raise ValueError("Duplicate probe")
        grid = np.arange(-12, 12.01, .5)
        x, y = np.meshgrid(grid+cx, grid+cy)
        cost = len(slots) * np.hypot(x-cx, y-cy)
        valid = np.ones_like(x, dtype=bool)
        for ref, dx, dy in slots:
            f = parts[ref]
            if (ref in poses or ref in placed or not ref.startswith("TP") or f["locked"]
                    or len(f["pads"]) != 1 or max(map(abs, f["local_courtyard_mm"])) > 1.25):
                raise ValueError(f"Expected a free small probe: {ref}")
            p = f["pads"][0]
            if not (p["is_smd"] and p["net"] and p["lx"] == p["ly"] == 0
                    and max(p["w"],p["h"]) <= 1.1):
                raise ValueError(f"Unsupported probe pad: {ref}")
            X, Y = x+dx, y+dy
            valid &= (X >= xmin+margin) & (X <= xmax-margin) & (Y >= ymin+margin) & (Y <= ymax-margin)
            for a,b,w,h in obstacles:
                valid &= (np.abs(X-a) >= w) | (np.abs(Y-b) >= h)
            if p["net"] != "GND":
                targets = [q for k,fp in placed.items() if not k.startswith("TP")
                           for q in fp["pads"] if q["net"] == p["net"]]
                if not targets:
                    raise ValueError(f"No contact for {ref}")
                cost += np.minimum.reduce([np.hypot(X-q["x"],Y-q["y"]) for q in targets])
        if not valid.any():
            raise ValueError(f"No free space for {group['name']}")
        i = np.where(valid, cost, np.inf).argmin()
        for ref, dx, dy in slots:
            px, py = float(x.flat[i]+dx), float(y.flat[i]+dy)
            poses[ref] = dict(ref=ref, x=px, y=py, rot_deg=0, layer="B.Cu")
            obstacles.append((px,py,3.8,3.8))
        report.append(dict(name=group["name"], rows=rows, pitch_mm=pitch,
                           center=[float(x.flat[i]),float(y.flat[i])]))
    return poses, report

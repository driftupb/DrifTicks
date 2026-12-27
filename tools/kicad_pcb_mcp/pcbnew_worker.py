"""Standalone KiCad 10 `pcbnew` read-only extraction worker.

Invoked via subprocess using KiCad's bundled `python.exe` so the MCP server itself
can run in any Python 3.11+ venv without needing `pcbnew` installed directly.

Strictly READ-ONLY: only calls `pcbnew.LoadBoard()` and getter methods.
"""

from __future__ import annotations

import json
import math
import sys
from typing import Any

import pcbnew

MM_SCALE = 1e-6  # KiCad internal units are nanometers


def _mm(nm: int | float) -> float:
    return round(float(nm) * MM_SCALE, 4)


def _bbox_mm(box: Any) -> list[float] | None:
    if box is None:
        return None
    w = box.GetWidth()
    h = box.GetHeight()
    if w <= 0 and h <= 0:
        return None
    return [
        _mm(box.GetLeft()),
        _mm(box.GetTop()),
        _mm(box.GetRight()),
        _mm(box.GetBottom()),
    ]


def _item_uuid(item: Any) -> str:
    try:
        return item.m_Uuid.AsString()
    except Exception:
        return str(id(item))


def extract_board_data(pcb_path: str) -> dict[str, Any]:
    board = pcbnew.LoadBoard(pcb_path)

    # Map every grouped item UUID -> group index
    uuid_to_group: dict[str, int] = {}
    groups_out: list[dict[str, Any]] = []

    for idx, grp in enumerate(board.Groups()):
        items = list(grp.GetItems())
        for it in items:
            uuid_to_group[_item_uuid(it)] = idx
        gbb = _bbox_mm(grp.GetBoundingBox())
        groups_out.append(
            {
                "index": idx,
                "name": grp.GetName() or "",
                "bbox_mm": gbb,
                "item_count": len(items),
            }
        )

    # Copper layers
    copper_layers: list[str] = []
    for lid in range(pcbnew.PCB_LAYER_ID_COUNT):
        if board.IsLayerEnabled(lid):
            lname = board.GetLayerName(lid)
            std = board.GetStandardLayerName(lid)
            if std.endswith(".Cu"):
                copper_layers.append(lname)

    # Board outline bounding box
    board_bbox = _bbox_mm(board.GetBoardEdgesBoundingBox())

    # Footprints & pads
    footprints_out: list[dict[str, Any]] = []
    ungrouped_fps = 0
    for fp in board.GetFootprints():
        u = _item_uuid(fp)
        gidx = uuid_to_group.get(u)
        if gidx is None:
            ungrouped_fps += 1
        pos = fp.GetPosition()
        fp_bb = _bbox_mm(fp.GetBoundingBox(False, False))
        pads_out: list[dict[str, Any]] = []
        for pad in fp.Pads():
            ppos = pad.GetPosition()
            net_name = pad.GetNetname() or ""
            attr = pad.GetAttribute()
            is_smd = attr == pcbnew.PAD_ATTRIB_SMD
            pads_out.append(
                {
                    "num": pad.GetNumber() or "",
                    "net": net_name,
                    "x": _mm(ppos.x),
                    "y": _mm(ppos.y),
                    "is_smd": is_smd,
                    "layer": board.GetLayerName(pad.GetLayer()),
                }
            )
        try:
            rot_deg = round(fp.GetOrientationDegrees(), 2)
        except Exception:
            rot_deg = 0.0
        footprints_out.append(
            {
                "ref": fp.GetReference() or "",
                "value": fp.GetValue() or "",
                "fp_id": str(fp.GetFPID().GetUniStringLibItemName()),
                "layer": board.GetLayerName(fp.GetLayer()),
                "x": _mm(pos.x),
                "y": _mm(pos.y),
                "rot_deg": rot_deg,
                "bbox_mm": fp_bb,
                "group_idx": gidx,
                "pads": pads_out,
            }
        )

    # Tracks, arcs, and vias
    tracks_out: list[dict[str, Any]] = []
    vias_out: list[dict[str, Any]] = []
    track_count = 0
    arc_count = 0
    via_count = 0
    ungrouped_tracks = 0
    ungrouped_vias = 0

    for tr in board.GetTracks():
        u = _item_uuid(tr)
        gidx = uuid_to_group.get(u)
        tname = type(tr).__name__
        net_name = tr.GetNetname() or ""

        if tname == "PCB_VIA" or isinstance(tr, pcbnew.PCB_VIA):
            via_count += 1
            if gidx is None:
                ungrouped_vias += 1
            pos = tr.GetPosition()
            try:
                drill = _mm(tr.GetDrillValue())
            except Exception:
                drill = 0.0
            try:
                size = _mm(tr.GetWidth(tr.TopLayer()))
            except Exception:
                try:
                    size = _mm(tr.GetWidth(pcbnew.F_Cu))
                except Exception:
                    size = 0.0
            vias_out.append(
                {
                    "net": net_name,
                    "x": _mm(pos.x),
                    "y": _mm(pos.y),
                    "drill_mm": drill,
                    "size_mm": size,
                    "group_idx": gidx,
                }
            )
        else:
            is_arc = tname == "PCB_ARC" or isinstance(tr, pcbnew.PCB_ARC)
            if is_arc:
                arc_count += 1
            else:
                track_count += 1
            if gidx is None:
                ungrouped_tracks += 1
            s = tr.GetStart()
            e = tr.GetEnd()
            x1, y1, x2, y2 = _mm(s.x), _mm(s.y), _mm(e.x), _mm(e.y)
            try:
                length_mm = round(float(tr.GetLength()) * MM_SCALE, 4)
            except Exception:
                length_mm = round(math.hypot(x2 - x1, y2 - y1), 4)
            tracks_out.append(
                {
                    "type": "arc" if is_arc else "track",
                    "net": net_name,
                    "layer": board.GetLayerName(tr.GetLayer()),
                    "width_mm": _mm(tr.GetWidth()),
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "length_mm": length_mm,
                    "group_idx": gidx,
                }
            )

    # Zones
    zones_out: list[dict[str, Any]] = []
    ungrouped_zones = 0
    for z in board.Zones():
        u = _item_uuid(z)
        gidx = uuid_to_group.get(u)
        if gidx is None:
            ungrouped_zones += 1
        zones_out.append(
            {
                "net": z.GetNetname() or "",
                "layer": board.GetLayerName(z.GetLayer()),
                "name": z.GetZoneName() or "",
                "priority": int(z.GetAssignedPriority()),
                "is_filled": bool(z.IsFilled()),
                "group_idx": gidx,
            }
        )

    # Drawings count
    drawings = list(board.GetDrawings())
    ungrouped_drawings = sum(1 for d in drawings if _item_uuid(d) not in uuid_to_group)

    # Nets
    nets_info = board.GetNetsByName()
    net_names = sorted(str(k) for k in nets_info.keys() if str(k))

    return {
        "pcbnew_version": str(pcbnew.Version()),
        "board_bbox_mm": board_bbox,
        "copper_layer_count": int(board.GetCopperLayerCount()),
        "copper_layers": copper_layers,
        "counts": {
            "footprints": len(footprints_out),
            "tracks": track_count,
            "arcs": arc_count,
            "vias": via_count,
            "zones": len(zones_out),
            "groups": len(groups_out),
            "drawings": len(drawings),
            "nets": len(net_names),
        },
        "ungrouped_counts": {
            "footprints": ungrouped_fps,
            "tracks_and_arcs": ungrouped_tracks,
            "vias": ungrouped_vias,
            "zones": ungrouped_zones,
            "drawings": ungrouped_drawings,
            "total": ungrouped_fps + ungrouped_tracks + ungrouped_vias + ungrouped_zones + ungrouped_drawings,
        },
        "groups": groups_out,
        "footprints": footprints_out,
        "tracks": tracks_out,
        "vias": vias_out,
        "zones": zones_out,
        "net_names": net_names,
    }


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: pcbnew_worker.py <path-to-kicad_pcb>\n")
        sys.exit(2)
    data = extract_board_data(sys.argv[1])
    sys.stdout.write(json.dumps(data, separators=(",", ":")))


if __name__ == "__main__":
    main()

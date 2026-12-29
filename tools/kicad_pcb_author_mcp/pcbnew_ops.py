"""KiCad 10 `pcbnew` subprocess worker and bridge for rich PCB inspection & atomic mutations.

Runs inside KiCad's bundled Python (`C:\\Program Files\\KiCad\\10.0\\bin\\python.exe`) when
invoked as `__main__`, and exposes typed helper functions when imported by the MCP server
running in a normal Python 3.11+ environment.

Safety guarantees:
- Read-only inspection never saves or creates lock files.
- All mutation operations write atomically to an explicit `output_pcb` path (or a staged
  copy in `%TEMP%`) and refuse to overwrite a board whose project directory contains a
  KiCad `.lck` file unless `force=True`.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

MM_TO_NM = 1_000_000
NM_TO_MM = 1e-6


def rotate_local_xy(lx: float, ly: float, rot_deg: float) -> tuple[float, float]:
    """Rotate local footprint coordinates `(lx, ly)` by KiCad orientation `rot_deg`.

    Verified against KiCad 10 `pcbnew` (X right, Y down, +rot is CCW on screen):
      x' =  x*cos(a) + y*sin(a)
      y' = -x*sin(a) + y*cos(a)
    """
    r = rot_deg % 360.0
    if abs(r) < 1e-6:
        return (lx, ly)
    if abs(r - 90.0) < 1e-6:
        return (ly, -lx)
    if abs(r - 180.0) < 1e-6:
        return (-lx, -ly)
    if abs(r - 270.0) < 1e-6:
        return (-ly, lx)
    rad = math.radians(r)
    c = math.cos(rad)
    s = math.sin(rad)
    return (lx * c + ly * s, -lx * s + ly * c)


def unrotate_local_xy(dx: float, dy: float, rot_deg: float) -> tuple[float, float]:
    """Inverse of `rotate_local_xy`: map board offset `(dx, dy)` back to `rot=0` local frame."""
    return rotate_local_xy(dx, dy, -rot_deg)


def rotate_local_bbox(
    bbox: list[float], rot_deg: float
) -> list[float]:
    """Rotate a local axis-aligned bbox `[xmin, ymin, xmax, ymax]` by `rot_deg`."""
    x0, y0, x1, y1 = bbox
    corners = [
        rotate_local_xy(x0, y0, rot_deg),
        rotate_local_xy(x1, y0, rot_deg),
        rotate_local_xy(x1, y1, rot_deg),
        rotate_local_xy(x0, y1, rot_deg),
    ]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return [min(xs), min(ys), max(xs), max(ys)]


# ---------------------------------------------------------------------------
# Subprocess Worker Entrypoints (executed by KiCad's bundled python.exe)
# ---------------------------------------------------------------------------
def _mm(nm: int | float) -> float:
    return round(float(nm) * NM_TO_MM, 4)


def _nm(mm: float) -> int:
    return int(round(float(mm) * MM_TO_NM))


def _box_to_mm(box: Any) -> list[float] | None:
    if box is None:
        return None
    if box.GetWidth() <= 0 and box.GetHeight() <= 0:
        return None
    return [
        _mm(box.GetLeft()),
        _mm(box.GetTop()),
        _mm(box.GetRight()),
        _mm(box.GetBottom()),
    ]


def _worker_extract_rich(pcb_path: str, include_tracks: bool = False) -> dict[str, Any]:
    import pcbnew

    board = pcbnew.LoadBoard(pcb_path)
    board_bbox = _box_to_mm(board.GetBoardEdgesBoundingBox())

    uuid_to_group: dict[str, int] = {}
    groups_out: list[dict[str, Any]] = []
    for idx, grp in enumerate(board.Groups()):
        items = list(grp.GetItems())
        for it in items:
            try:
                uuid_to_group[it.m_Uuid.AsString()] = idx
            except Exception:
                pass
        groups_out.append(
            {
                "index": idx,
                "name": grp.GetName() or "",
                "bbox_mm": _box_to_mm(grp.GetBoundingBox()),
                "item_count": len(items),
            }
        )

    footprints_out: list[dict[str, Any]] = []
    for fp in board.GetFootprints():
        try:
            u = fp.m_Uuid.AsString()
        except Exception:
            u = str(id(fp))
        pos = fp.GetPosition()
        fx, fy = _mm(pos.x), _mm(pos.y)
        try:
            rot_deg = round(float(fp.GetOrientationDegrees()), 2)
        except Exception:
            rot_deg = 0.0
        layer_name = board.GetLayerName(fp.GetLayer())

        # Extract true courtyard bbox in board coords; fallback to pad+body bbox
        cy_layer = pcbnew.F_CrtYd if layer_name == "F.Cu" else pcbnew.B_CrtYd
        cy_bbox = None
        try:
            cy_poly = fp.GetCourtyard(cy_layer)
            if cy_poly is not None and cy_poly.OutlineCount() > 0:
                cy_bbox = _box_to_mm(cy_poly.BBox())
        except Exception:
            cy_bbox = None
        body_bbox = _box_to_mm(fp.GetBoundingBox(False, False))
        if cy_bbox is None:
            cy_bbox = body_bbox or [fx - 0.5, fy - 0.5, fx + 0.5, fy + 0.5]

        # Compute rotation-0 local courtyard by rotating footprint temporarily in-memory
        # (board is never saved in extract mode, so this is exact even for arbitrary angles)
        orig_pos = fp.GetPosition()
        orig_rot = fp.GetOrientationDegrees()
        fp.SetPosition(pcbnew.VECTOR2I(0, 0))
        fp.SetOrientationDegrees(0.0)
        local_cy = None
        try:
            cy0 = fp.GetCourtyard(cy_layer)
            if cy0 is not None and cy0.OutlineCount() > 0:
                local_cy = _box_to_mm(cy0.BBox())
        except Exception:
            local_cy = None
        if local_cy is None:
            local_cy = _box_to_mm(fp.GetBoundingBox(False, False)) or [-0.5, -0.5, 0.5, 0.5]

        local_pads: dict[str, dict[str, Any]] = {}
        for pad in fp.Pads():
            pnum = pad.GetNumber() or ""
            ppos = pad.GetPosition()
            psize = pad.GetSize()
            key = f"{pnum}@{ppos.x},{ppos.y}"
            local_pads[key] = {
                "num": pnum,
                "lx": _mm(ppos.x),
                "ly": _mm(ppos.y),
                "w": _mm(psize.x),
                "h": _mm(psize.y),
            }
        # Restore exact original state
        fp.SetOrientationDegrees(orig_rot)
        fp.SetPosition(orig_pos)

        pads_out: list[dict[str, Any]] = []
        for idx_p, pad in enumerate(fp.Pads()):
            ppos = pad.GetPosition()
            psize = pad.GetSize()
            px, py = _mm(ppos.x), _mm(ppos.y)
            lx, ly = unrotate_local_xy(px - fx, py - fy, rot_deg)
            p_rot = 0.0
            try:
                p_rot = round(float(pad.GetOrientationDegrees()), 2)
            except Exception:
                pass
            # Effective board-axis pad size
            pw_loc, ph_loc = _mm(psize.x), _mm(psize.y)
            if abs((p_rot % 180.0) - 90.0) < 10.0:
                pw_brd, ph_brd = ph_loc, pw_loc
            else:
                pw_brd, ph_brd = pw_loc, ph_loc
            attr = pad.GetAttribute()
            pads_out.append(
                {
                    "num": pad.GetNumber() or "",
                    "pad_uuid": pad.m_Uuid.AsString(),
                    "net": pad.GetNetname() or "",
                    "x": px,
                    "y": py,
                    "lx": round(lx, 4),
                    "ly": round(ly, 4),
                    "w": pw_brd,
                    "h": ph_brd,
                    "lw": pw_loc,
                    "lh": ph_loc,
                    "is_smd": attr == pcbnew.PAD_ATTRIB_SMD,
                    "is_pth": attr == pcbnew.PAD_ATTRIB_PTH,
                    "drill_mm": _mm(pad.GetDrillSize().x) if hasattr(pad, "GetDrillSize") else 0.0,
                    "layer": board.GetLayerName(pad.GetLayer()),
                }
            )

        # Reference text geometry
        ref_field = fp.Reference()
        ref_pos = ref_field.GetPosition()
        ref_bb = _box_to_mm(ref_field.GetBoundingBox())
        try:
            ref_angle = round(float(ref_field.GetTextAngleDegrees()), 2)
        except Exception:
            ref_angle = 0.0
        try:
            ref_size = ref_field.GetTextSize()
            ref_w_mm, ref_h_mm = _mm(ref_size.x), _mm(ref_size.y)
        except Exception:
            ref_w_mm, ref_h_mm = 0.8, 0.8

        try:
            sheet_file = fp.GetSheetfile() or ""
        except Exception:
            sheet_file = ""
        try:
            sheet_path = fp.GetPath().AsString() or ""
        except Exception:
            sheet_path = ""

        footprints_out.append(
            {
                "ref": fp.GetReference() or "",
                "value": fp.GetValue() or "",
                "fp_id": str(fp.GetFPID().GetUniStringLibItemName()),
                "layer": layer_name,
                "x": fx,
                "y": fy,
                "rot_deg": rot_deg,
                "locked": bool(fp.IsLocked()),
                "courtyard_bbox_mm": cy_bbox,
                "local_courtyard_mm": local_cy,
                "body_bbox_mm": body_bbox,
                "group_idx": uuid_to_group.get(u),
                "sheet_file": sheet_file,
                "sheet_path": sheet_path,
                "ref_text": {
                    "x": _mm(ref_pos.x),
                    "y": _mm(ref_pos.y),
                    "angle_deg": ref_angle,
                    "visible": bool(ref_field.IsVisible()),
                    "layer": ref_field.GetLayerName(),
                    "bbox_mm": ref_bb,
                    "char_w_mm": ref_w_mm,
                    "char_h_mm": ref_h_mm,
                },
                "pads": pads_out,
            }
        )

    vias_out: list[dict[str, Any]] = []
    track_boxes = []
    track_count = 0
    for tr in board.GetTracks():
        if isinstance(tr, pcbnew.PCB_VIA) or type(tr).__name__ == "PCB_VIA":
            pos = tr.GetPosition()
            try:
                sz = _mm(tr.GetWidth(pcbnew.F_Cu))
            except Exception:
                sz = 0.6
            try:
                dr = _mm(tr.GetDrillValue())
            except Exception:
                dr = 0.3
            vias_out.append(
                {
                    "net": tr.GetNetname() or "",
                    "x": _mm(pos.x),
                    "y": _mm(pos.y),
                    "size_mm": sz,
                    "drill_mm": dr,
                    "locked": bool(tr.IsLocked()),
                }
            )
        else:
            track_count += 1
            if include_tracks:
                track_boxes.append({"bbox":_box_to_mm(tr.GetBoundingBox()), "net":tr.GetNetname(),
                                    "layer":tr.GetLayerName()})

    return {
        "pcbnew_version": str(pcbnew.Version()),
        "board_bbox_mm": board_bbox,
        "copper_layer_count": int(board.GetCopperLayerCount()),
        "groups": groups_out,
        "footprints": footprints_out,
        "vias": vias_out,
        "track_count": track_count,
        **({"track_boxes": track_boxes} if include_tracks else {}),
    }


def _worker_apply_ops(spec_path: str) -> dict[str, Any]:
    """Apply a batch of deterministic mutations to a `.kicad_pcb` and save to `output_pcb`."""
    import pcbnew

    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    src_pcb = spec["pcb_path"]
    out_pcb = spec["output_pcb"]
    board = pcbnew.LoadBoard(src_pcb)

    fp_by_ref = {fp.GetReference(): fp for fp in board.GetFootprints()}
    nets_by_name = board.GetNetsByName()

    def _get_net(net_name: str):
        if net_name in nets_by_name:
            return nets_by_name[net_name]
        if net_name:
            raise ValueError(f"Unknown net {net_name!r}")
        return None

    def _layer_id(layer_name: str) -> int:
        lid = board.GetLayerID(layer_name)
        if lid < 0:
            raise ValueError(f"Unknown KiCad layer: {layer_name}")
        return lid

    summary: dict[str, int] = {
        "moved_footprints": 0,
        "deleted_tracks_vias": 0,
        "added_tracks": 0,
        "added_vias": 0,
        "added_zones": 0,
        "filled_zones": 0,
        "updated_groups": 0,
        "updated_refdes": 0,
        "added_silk_lines": 0,
    }

    # 0. Optional clear existing unlocked tracks/vias (e.g., before clean re-route benchmark)
    def _safe_remove_track(tr: Any) -> None:
        try:
            grp = tr.GetParentGroup()
            if grp is not None:
                grp.RemoveItem(tr)
        except Exception:
            pass
        board.RemoveNative(tr)

    if spec.get("clear_unlocked_tracks"):
        to_remove = [tr for tr in list(board.GetTracks()) if not tr.IsLocked()]
        for tr in to_remove:
            _safe_remove_track(tr)
            summary["deleted_tracks_vias"] += 1
    if spec.get("clear_all_tracks"):
        for tr in list(board.GetTracks()):
            _safe_remove_track(tr)
            summary["deleted_tracks_vias"] += 1

    # 1. Footprint placement transforms
    for tr in spec.get("footprints", []):
        ref = tr["ref"]
        fp = fp_by_ref.get(ref)
        if fp is None:
            continue
        if "layer" in tr and tr["layer"]:
            target_layer = _layer_id(tr["layer"])
            if fp.GetLayer() != target_layer:
                fp.Flip(fp.GetPosition(), False)
        if "x" in tr and "y" in tr:
            fp.SetPosition(pcbnew.VECTOR2I(_nm(tr["x"]), _nm(tr["y"])))
        if "rot_deg" in tr and tr["rot_deg"] is not None:
            fp.SetOrientationDegrees(float(tr["rot_deg"]))
        if "locked" in tr and tr["locked"] is not None:
            fp.SetLocked(bool(tr["locked"]))
        summary["moved_footprints"] += 1

    # 2. Board outline (optional rect or polygon on Edge.Cuts)
    outline = spec.get("board_outline")
    if outline:
        if outline.get("replace_existing", False):
            edge_lid = _layer_id("Edge.Cuts")
            for drw in list(board.GetDrawings()):
                if drw.GetLayer() == edge_lid:
                    board.Remove(drw)
        pts = outline.get("polygon_mm")
        if not pts and outline.get("rect_mm"):
            x0, y0, x1, y1 = outline["rect_mm"]
            pts = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        if pts and len(pts) >= 3:
            edge_lid = _layer_id("Edge.Cuts")
            for i in range(len(pts)):
                a = pts[i]
                b = pts[(i + 1) % len(pts)]
                seg = pcbnew.PCB_SHAPE(board)
                seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
                seg.SetLayer(edge_lid)
                seg.SetStart(pcbnew.VECTOR2I(_nm(a[0]), _nm(a[1])))
                seg.SetEnd(pcbnew.VECTOR2I(_nm(b[0]), _nm(b[1])))
                seg.SetWidth(_nm(outline.get("stroke_mm", 0.15)))
                board.Add(seg)

    # 3. PCB_GROUP creation/update
    for gspec in spec.get("groups", []):
        gname = gspec["name"]
        refs = gspec.get("refs", [])
        existing = None
        for g in board.Groups():
            if (g.GetName() or "") == gname:
                existing = g
                break
        if existing is None:
            existing = pcbnew.PCB_GROUP(board)
            existing.SetName(gname)
            board.Add(existing)
        for ref in refs:
            fp = fp_by_ref.get(ref)
            if fp is not None:
                existing.AddItem(fp)
        summary["updated_groups"] += 1

    # 4. Deterministic tracks (Tier-1 fanout / critical pre-routing)
    for tspec in spec.get("tracks", []):
        tr = pcbnew.PCB_TRACK(board)
        tr.SetStart(pcbnew.VECTOR2I(_nm(tspec["x1"]), _nm(tspec["y1"])))
        tr.SetEnd(pcbnew.VECTOR2I(_nm(tspec["x2"]), _nm(tspec["y2"])))
        tr.SetWidth(_nm(tspec.get("width_mm", 0.25)))
        tr.SetLayer(_layer_id(tspec.get("layer", "F.Cu")))
        net_obj = _get_net(tspec.get("net", ""))
        if net_obj is not None:
            tr.SetNet(net_obj)
        tr.SetLocked(bool(tspec.get("locked", True)))
        board.Add(tr)
        summary["added_tracks"] += 1

    # 5. Deterministic vias (fanout / stitching)
    for vspec in spec.get("vias", []):
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(_nm(vspec["x"]), _nm(vspec["y"])))
        via.SetViaType(pcbnew.VIATYPE_THROUGH)
        via.SetDrill(_nm(vspec.get("drill_mm", 0.3)))
        via.SetWidth(_nm(vspec.get("size_mm", 0.55)))
        net_obj = _get_net(vspec.get("net", ""))
        if net_obj is not None:
            via.SetNet(net_obj)
        via.SetLocked(bool(vspec.get("locked", True)))
        board.Add(via)
        summary["added_vias"] += 1

    # 6. Copper zones (In1.Cu GND / In2.Cu PWR, etc.)
    for zspec in spec.get("zones", []):
        zone = pcbnew.ZONE(board)
        zone.SetLayer(_layer_id(zspec["layer"]))
        net_obj = _get_net(zspec["net"])
        if net_obj is not None:
            zone.SetNet(net_obj)
        if zspec.get("name"):
            zone.SetZoneName(zspec["name"])
        zone.SetAssignedPriority(int(zspec.get("priority", 0)))
        zone.SetLocalClearance(_nm(zspec.get("clearance_mm", 0.2)))
        zone.SetMinThickness(_nm(zspec.get("min_thickness_mm", 0.2)))
        outline_pts = zspec.get("polygon_mm")
        if not outline_pts:
            bb = _box_to_mm(board.GetBoardEdgesBoundingBox())
            inset = float(zspec.get("edge_inset_mm", 0.3))
            if bb:
                outline_pts = [
                    [bb[0] + inset, bb[1] + inset],
                    [bb[2] - inset, bb[1] + inset],
                    [bb[2] - inset, bb[3] - inset],
                    [bb[0] + inset, bb[3] - inset],
                ]
        if outline_pts and len(outline_pts) >= 3:
            poly = zone.Outline()
            poly.NewOutline()
            for pt in outline_pts:
                poly.Append(_nm(pt[0]), _nm(pt[1]))
            board.Add(zone)
            summary["added_zones"] += 1

    # 7. RefDes placements & F.SilkS leader arrows
    for rspec in spec.get("refdes", []):
        fp = fp_by_ref.get(rspec["ref"])
        if fp is None:
            continue
        rf = fp.Reference()
        if rspec.get("annotation_layer"):
            layer = rspec["annotation_layer"]
            if layer not in ("F.Fab","B.Fab","F.SilkS","B.SilkS"):
                raise ValueError(f"Unsupported reference layer {layer}")
            rf.SetLayer(_layer_id(layer))
        if "x" in rspec and "y" in rspec:
            rf.SetPosition(pcbnew.VECTOR2I(_nm(rspec["x"]), _nm(rspec["y"])))
        if "angle_deg" in rspec and rspec["angle_deg"] is not None:
            rf.SetTextAngleDegrees(float(rspec["angle_deg"]))
        if "visible" in rspec and rspec["visible"] is not None:
            rf.SetVisible(bool(rspec["visible"]))
        if "char_size_mm" in rspec and rspec["char_size_mm"] is not None:
            sz = _nm(rspec["char_size_mm"])
            rf.SetTextSize(pcbnew.VECTOR2I(sz, sz))
        if rspec.get("thickness_mm"):
            rf.SetTextThickness(_nm(rspec["thickness_mm"]))
        summary["updated_refdes"] += 1

    if spec.get("clear_generated_arrows"):
        # No-op placeholder unless tagged; arrows added below are standard gr_line on F.SilkS
        pass

    for lspec in spec.get("silk_lines", []):
        seg = pcbnew.PCB_SHAPE(board)
        seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
        seg.SetLayer(_layer_id(lspec.get("layer", "F.SilkS")))
        seg.SetStart(pcbnew.VECTOR2I(_nm(lspec["x1"]), _nm(lspec["y1"])))
        seg.SetEnd(pcbnew.VECTOR2I(_nm(lspec["x2"]), _nm(lspec["y2"])))
        seg.SetWidth(_nm(lspec.get("width_mm", 0.12)))
        board.Add(seg)
        summary["added_silk_lines"] += 1

    # 8. Optional zone refill
    if spec.get("fill_zones"):
        zones = board.Zones()
        if len(zones) > 0:
            filler = pcbnew.ZONE_FILLER(board)
            filler.Fill(zones)
            summary["filled_zones"] = len(zones)

    # Save to explicit output path
    out_path = Path(out_pcb)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pcbnew.SaveBoard(str(out_path), board)

    # 9. Optional Specctra DSN export
    if spec.get("export_dsn"):
        dsn_path = Path(spec["export_dsn"])
        dsn_path.parent.mkdir(parents=True, exist_ok=True)
        ok_dsn = pcbnew.ExportSpecctraDSN(board, str(dsn_path))
        summary["dsn_exported"] = int(bool(ok_dsn))

    # 10. Optional Specctra SES import (re-save after import)
    if spec.get("import_ses"):
        ses_path = Path(spec["import_ses"])
        ok_ses = pcbnew.ImportSpecctraSES(board, str(ses_path))
        summary["ses_imported"] = int(bool(ok_ses))
        if ok_ses:
            if spec.get("fill_zones_after_ses", True):
                zones = board.Zones()
                if len(zones) > 0:
                    pcbnew.ZONE_FILLER(board).Fill(zones)
                    summary["filled_zones"] = len(zones)
            pcbnew.SaveBoard(str(out_path), board)

    return {"ok": True, "output_pcb": str(out_path.resolve()), "summary": summary}


# ---------------------------------------------------------------------------
# Host-Side Subprocess Wrappers (imported by MCP modules)
# ---------------------------------------------------------------------------
def get_author_scratch_dir(subdir: str = "") -> Path:
    base = Path(
        os.environ.get("KICAD_PCB_AUTHOR_TEMP_DIR")
        or (Path(tempfile.gettempdir()) / "kicad_pcb_author_mcp")
    )
    target = base / subdir if subdir else base
    target.mkdir(parents=True, exist_ok=True)
    return target


def check_no_kicad_lock(path: str | Path, *, force: bool = False) -> None:
    """Refuse to write into a project directory with an active KiCad `.lck` file."""
    if force:
        return
    p = Path(path).resolve()
    parent = p if p.is_dir() else p.parent
    if not parent.is_dir():
        return
    locks = list(parent.glob("*.lck"))
    if locks:
        names = ", ".join(lf.name for lf in locks[:5])
        raise RuntimeError(
            f"Refusing to modify {p.name}: KiCad GUI lock file(s) present in {parent} ({names}). "
            "Close KiCad or write to a separate `output_pcb` path."
        )


def _run_pcbnew_worker(mode: str, arg: str, timeout_s: int = 120) -> dict[str, Any]:
    from tools.kicad_common.kicad_env import find_kicad_python

    kicad_py = find_kicad_python()
    if not kicad_py:
        raise RuntimeError(
            "KiCad 10 bundled Python (`pcbnew`) not found. Install KiCad 10 or set KICAD_PYTHON_PATH."
        )
    proc = subprocess.run(
        [kicad_py, str(Path(__file__).resolve()), mode, arg],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"pcbnew_ops ({mode}) failed (exit {proc.returncode}): {err}")
    return json.loads(proc.stdout)


def extract_rich_board(pcb_path: str | Path, *, include_tracks: bool = False) -> dict[str, Any]:
    """Extract full footprint courtyards, local pad coordinates, RefDes geometry, groups, and vias."""
    p = Path(pcb_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"PCB file not found: {p}")
    return _run_pcbnew_worker("extract_tracks" if include_tracks else "extract", str(p))


def apply_board_ops(
    pcb_path: str | Path,
    ops: dict[str, Any],
    output_pcb: str | Path | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Apply placement, track/via, zone, group, RefDes, or DSN/SES operations atomically."""
    src = Path(pcb_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"PCB file not found: {src}")

    if output_pcb is None:
        scratch = get_author_scratch_dir("staged_boards")
        dst = scratch / f"{src.stem}_authored.kicad_pcb"
    else:
        dst = Path(output_pcb).expanduser().resolve()
        check_no_kicad_lock(dst, force=force)

    dst.parent.mkdir(parents=True, exist_ok=True)
    for suffix in (".kicad_pro", ".kicad_dru"):
        sidecar = src.with_suffix(suffix)
        target = dst.with_suffix(suffix)
        if sidecar.is_file() and not target.exists():
            shutil.copy2(sidecar, target)

    payload = dict(ops)
    payload["pcb_path"] = str(src)
    payload["output_pcb"] = str(dst)

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        prefix="pcb_ops_",
        dir=str(get_author_scratch_dir("specs")),
        encoding="utf-8",
        delete=False,
    ) as tf:
        json.dump(payload, tf, indent=2)
        spec_file = Path(tf.name)

    try:
        return _run_pcbnew_worker("apply", str(spec_file))
    finally:
        try:
            spec_file.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> None:
    if len(sys.argv) < 3:
        sys.stderr.write("Usage: pcbnew_ops.py <extract|apply> <path>\n")
        sys.exit(2)
    mode = sys.argv[1]
    arg = sys.argv[2]
    if mode in ("extract","extract_tracks"):
        res = _worker_extract_rich(arg, mode == "extract_tracks")
    elif mode == "apply":
        res = _worker_apply_ops(arg)
    else:
        raise ValueError(f"Unknown mode: {mode}")
    sys.stdout.write(json.dumps(res, separators=(",", ":")))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Reusable high-resolution KiCad PCB Editor viewport-style screenshot exporter.

Strictly READ-ONLY on the target .kicad_pcb and project files.

Pipeline:
  1. Exports exact per-layer vector PDFs via `kicad-cli pcb export pdf --mode-separate`
     into a temporary scratch directory (outside the repo).
  2. Extracts exact pad, via, track, footprint, and board-outline geometry via KiCad's
     bundled `pcbnew` Python (read-only) into a JSON snapshot in the scratch directory.
  3. Rasterizes each PDF layer at exact target resolution (4K+ / arbitrary DPI) using
     PyMuPDF (`fitz`), composites them onto a dark KiCad viewport canvas with authentic
     layer colors and true alpha blending, draws gold/silver PTH & via annular rings +
     drill cutouts, overlays crisp legible net names on pads/vias/tracks in zoomed crops,
     and adds a clean title/legend strip with a calibrated millimeter scale bar.
  4. Optionally exports high-quality orthographic 3D top/bottom renders via
     `kicad-cli pcb render --quality high`.

Usage:
  python tools/kicad/export_viewport_shots.py \
      --pcb hardware/DriftTicks-REV1/DrifTicks-REV1.kicad_pcb \
      --out hardware/review/layout_shots
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
import numpy as np
from PIL import Image, ImageDraw, ImageFont

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.kicad_common.kicad_env import (
    find_kicad_cli,
    find_kicad_python,
    run_kicad_cli,
    stage_kicad_project,
)

PT_PER_MM = 72.0 / 25.4
MM_PER_PT = 25.4 / 72.0

DEFAULT_KICAD_CLI = find_kicad_cli() or r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"
DEFAULT_KICAD_PYTHON = find_kicad_python() or r"C:\Program Files\KiCad\10.0\bin\python.exe"

# KiCad dark viewport palette (RGB tuples)
BG_COLOR = (19, 23, 30)          # #13171E dark slate viewport
HEADER_BG = (13, 17, 23)         # #0D1117 header strip
HEADER_BORDER = (42, 52, 68)     # #2A3444 subtle divider
GRID_MINOR = (28, 34, 45)        # subtle minor grid
GRID_MAJOR = (38, 46, 61)        # subtle major grid
HOLE_COLOR = (10, 13, 18)        # #0A0D12 dark drill hole
HOLE_RIM = (58, 66, 80)          # crisp inner drill edge
PTH_GOLD = (212, 168, 67)        # #D4A843 KiCad PTH pad gold
VIA_RING = (188, 198, 212)       # #BCC6D4 KiCad via annular ring

LAYER_COLORS: dict[str, tuple[int, int, int]] = {
    "F.Cu": (166, 44, 50),        # #A62C32 muted crimson (zone fill base)
    "In1.Cu": (56, 168, 108),     # #38A86C emerald green (GND)
    "In2.Cu": (232, 156, 30),     # #E89C1E warm amber (+3V3)
    "B.Cu": (38, 86, 172),        # #2656AC muted cobalt (zone fill base)
    "F.SilkS": (244, 241, 224),   # #F4F1E0 crisp warm ivory
    "B.SilkS": (232, 128, 240),   # #E880F0 crisp orchid magenta
    "F.CrtYd": (152, 168, 188),   # #98A8BC cool slate gray
    "B.CrtYd": (192, 132, 252),   # #C084FC soft violet
    "F.Mask": (239, 100, 100),    # #EF6464 coral red (fab pad openings)
    "B.Mask": (96, 165, 250),     # #60A5FA soft blue
    "Edge.Cuts": (244, 211, 94),  # #F4D35E KiCad yellow outline
}

# Distinct brighter shades for routed copper tracks/arcs so they pop cleanly over zone fills
TRACK_COLORS: dict[str, tuple[int, int, int]] = {
    "F.Cu": (255, 92, 92),        # #FF5C5C vivid bright coral-red tracks
    "B.Cu": (92, 182, 255),       # #5CB6FF vivid bright sky-blue tracks
    "In1.Cu": (96, 224, 152),     # #60E098 bright mint tracks
    "In2.Cu": (255, 200, 72),     # #FFC848 bright gold tracks
}

# Mapping from KiCad layer name -> filename suffix produced by `kicad-cli pcb export pdf --mode-separate`
PDF_LAYER_SUFFIX: dict[str, str] = {
    "F.Cu": "F_Cu",
    "In1.Cu": "In1_Cu",
    "In2.Cu": "In2_Cu",
    "B.Cu": "B_Cu",
    "F.SilkS": "F_Silkscreen",
    "B.SilkS": "B_Silkscreen",
    "F.CrtYd": "F_Courtyard",
    "B.CrtYd": "B_Courtyard",
    "F.Mask": "F_Mask",
    "B.Mask": "B_Mask",
    "Edge.Cuts": "Edge_Cuts",
}


# Inline read-only pcbnew extractor run via KiCad's bundled python.exe
PCBNEW_EXTRACTOR_CODE = r'''
import json, math, sys
import pcbnew

pcb_path = sys.argv[1]
out_json = sys.argv[2]

board = pcbnew.LoadBoard(pcb_path)
MM = 1e-6

bb = board.GetBoardEdgesBoundingBox()
board_bbox = [bb.GetLeft()*MM, bb.GetTop()*MM, bb.GetRight()*MM, bb.GetBottom()*MM]

copper_layers = []
for lid in range(pcbnew.PCB_LAYER_ID_COUNT):
    if board.IsLayerEnabled(lid):
        std = board.GetStandardLayerName(lid)
        if std.endswith(".Cu"):
            copper_layers.append(board.GetLayerName(lid))

# Full extents including overhanging connectors
all_min_x, all_min_y = board_bbox[0], board_bbox[1]
all_max_x, all_max_y = board_bbox[2], board_bbox[3]

footprints = []
pads = []
for fp in board.GetFootprints():
    ref = fp.GetReference() or ""
    val = fp.GetValue() or ""
    flayer = board.GetLayerName(fp.GetLayer())
    pos = fp.GetPosition()
    fbb = fp.GetBoundingBox(False, False)
    fbox = [fbb.GetLeft()*MM, fbb.GetTop()*MM, fbb.GetRight()*MM, fbb.GetBottom()*MM]
    all_min_x = min(all_min_x, fbox[0])
    all_min_y = min(all_min_y, fbox[1])
    all_max_x = max(all_max_x, fbox[2])
    all_max_y = max(all_max_y, fbox[3])
    footprints.append({
        "ref": ref,
        "value": val,
        "layer": flayer,
        "x": round(pos.x*MM, 4),
        "y": round(pos.y*MM, 4),
        "bbox": [round(v, 4) for v in fbox],
    })
    for pad in fp.Pads():
        ppos = pad.GetPosition()
        psize = pad.GetSize()
        dsize = pad.GetDrillSize()
        attr = pad.GetAttribute()
        is_pth = attr in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
        is_npth = attr == pcbnew.PAD_ATTRIB_NPTH
        try:
            rot = pad.GetOrientationDegrees()
        except Exception:
            rot = 0.0
        lset = pad.GetLayerSet()
        on_f = lset.Contains(pcbnew.F_Cu)
        on_b = lset.Contains(pcbnew.B_Cu)
        pads.append({
            "ref": ref,
            "num": pad.GetNumber() or "",
            "net": pad.GetNetname() or "",
            "x": round(ppos.x*MM, 4),
            "y": round(ppos.y*MM, 4),
            "w": round(psize.x*MM, 4),
            "h": round(psize.y*MM, 4),
            "rot": round(rot, 2),
            "drill_w": round(dsize.x*MM, 4),
            "drill_h": round(dsize.y*MM, 4),
            "is_pth": bool(is_pth),
            "is_npth": bool(is_npth),
            "on_f": bool(on_f),
            "on_b": bool(on_b),
            "shape": int(pad.GetShape()),
        })

vias = []
tracks = []
arcs = []
for tr in board.GetTracks():
    cls = tr.GetClass()
    if cls == "PCB_VIA":
        pos = tr.GetPosition()
        vias.append({
            "x": round(pos.x*MM, 4),
            "y": round(pos.y*MM, 4),
            "size": round(tr.GetWidth(pcbnew.F_Cu)*MM, 4),
            "drill": round(tr.GetDrillValue()*MM, 4),
            "net": tr.GetNetname() or "",
        })
    elif cls == "PCB_TRACK":
        s = tr.GetStart()
        e = tr.GetEnd()
        tracks.append({
            "x1": round(s.x*MM, 4),
            "y1": round(s.y*MM, 4),
            "x2": round(e.x*MM, 4),
            "y2": round(e.y*MM, 4),
            "w": round(tr.GetWidth()*MM, 4),
            "layer": board.GetLayerName(tr.GetLayer()),
            "net": tr.GetNetname() or "",
        })
    elif cls == "PCB_ARC":
        c = tr.GetCenter()
        s = tr.GetStart()
        e = tr.GetEnd()
        r = tr.GetRadius() * MM
        cx, cy = c.x * MM, c.y * MM
        a0 = math.atan2(s.y * MM - cy, s.x * MM - cx)
        a1 = math.atan2(e.y * MM - cy, e.x * MM - cx)
        # Use KiCad signed arc angle in radians
        try:
            sweep = tr.GetAngle().AsRadians()
        except Exception:
            sweep = a1 - a0
        steps = max(6, int(abs(sweep) / (math.pi / 16)) + 1)
        pts = []
        for i in range(steps + 1):
            ang = a0 + sweep * (i / steps)
            pts.append([round(cx + r * math.cos(ang), 4), round(cy + r * math.sin(ang), 4)])
        arcs.append({
            "pts": pts,
            "w": round(tr.GetWidth()*MM, 4),
            "layer": board.GetLayerName(tr.GetLayer()),
            "net": tr.GetNetname() or "",
        })

zones = []
for z in board.Zones():
    lset = [board.GetLayerName(lid) for lid in z.GetLayerSet().CuStack()]
    zones.append({
        "net": z.GetNetname() or "",
        "layers": lset,
        "is_filled": bool(z.IsFilled()),
    })

data = {
    "board_bbox": [round(v, 4) for v in board_bbox],
    "full_bbox": [round(all_min_x, 4), round(all_min_y, 4), round(all_max_x, 4), round(all_max_y, 4)],
    "copper_layers": copper_layers,
    "zones": zones,
    "footprints": footprints,
    "pads": pads,
    "vias": vias,
    "tracks": tracks,
    "arcs": arcs,
}
with open(out_json, "w", encoding="utf-8") as f:
    json.dump(data, f)
print(f"Extracted {len(footprints)} footprints, {len(pads)} pads, {len(vias)} vias, {len(tracks)} tracks, {len(arcs)} arcs")
'''


@dataclass
class LayerSpec:
    name: str
    alpha: float = 0.85
    color: tuple[int, int, int] | None = None
    legend_label: str | None = None


@dataclass
class ShotSpec:
    filename: str
    title: str
    subtitle: str
    layers: list[LayerSpec]
    bbox_mm: tuple[float, float, float, float] | None = None  # None = full board with overhang
    width_px: int = 4096
    mirror_x: bool = False
    draw_holes: bool = True
    draw_pth_rings: bool = True
    draw_via_rings: bool = True
    highlight_tracks: bool = True
    show_net_labels: bool = False
    full_board_annotations: bool = False
    net_label_layers: set[str] = field(default_factory=lambda: {"F.Cu", "B.Cu"})
    annotate_backside_tps: bool = False
    grid_minor_mm: float = 5.0
    grid_major_mm: float = 10.0


def load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    candidates: list[str] = []
    win_fonts = Path(r"C:\Windows\Fonts")
    if mono:
        candidates = (
            ["consolab.ttf", "lucon.ttf", "courbd.ttf"]
            if bold
            else ["consola.ttf", "lucon.ttf", "cour.ttf"]
        )
    else:
        candidates = (
            ["seguisb.ttf", "segoeuib.ttf", "arialbd.ttf"]
            if bold
            else ["segoeui.ttf", "arial.ttf"]
        )
    for name in candidates:
        p = win_fonts / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=max(6, size))
            except Exception:
                pass
    return ImageFont.load_default()


def export_pdfs(
    kicad_cli: str,
    pcb_path: Path,
    pdf_dir: Path,
    layers: list[str],
    check_zones: bool = False,
) -> dict[str, Path]:
    pdf_dir.mkdir(parents=True, exist_ok=True)
    print(f"[kicad-cli] Exporting {len(layers)} vector PDF layers...")
    with stage_kicad_project(pcb_path, prefix="vp_pdf_") as (staged_pcb, stage_dir):
        cmd_args = [
            "pcb",
            "export",
            "pdf",
            "--mode-separate",
            "--black-and-white",
            "--drill-shape-opt",
            "2",
            "--no-property-popups",
            "--scale",
            "1",
            "--layers",
            ",".join(layers),
            "-o",
            str(pdf_dir),
        ]
        if check_zones:
            cmd_args.append("--check-zones")
        cmd_args.append(str(staged_pcb))
        res = run_kicad_cli(cmd_args, kicad_cli=kicad_cli, timeout=180, cwd=stage_dir)
    if res.returncode != 0:
        raise RuntimeError(f"kicad-cli pdf export failed:\n{res.stdout}\n{res.stderr}")

    stem = pcb_path.stem
    mapping: dict[str, Path] = {}
    for layer in layers:
        suffix = PDF_LAYER_SUFFIX.get(layer, layer.replace(".", "_"))
        candidate = pdf_dir / f"{stem}-{suffix}.pdf"
        if candidate.exists():
            mapping[layer] = candidate
        else:
            # Fallback glob
            matches = list(pdf_dir.glob(f"*-{suffix}.pdf"))
            if matches:
                mapping[layer] = matches[0]
            else:
                print(f"[warn] Missing exported PDF for layer {layer} (expected {candidate.name})")
    return mapping


def extract_board_metadata(kicad_python: str, pcb_path: Path, out_json: Path) -> dict[str, Any]:
    print("[pcbnew] Extracting read-only board geometry & net metadata...")
    res = subprocess.run(
        [kicad_python, "-c", PCBNEW_EXTRACTOR_CODE, str(pcb_path), str(out_json)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"pcbnew extraction failed:\n{res.stdout}\n{res.stderr}")
    if res.stdout.strip():
        print(f"  {res.stdout.strip()}")
    with open(out_json, "r", encoding="utf-8") as f:
        return json.load(f)


def rasterize_pdf_mask(
    pdf_path: Path,
    bbox_mm: tuple[float, float, float, float],
    target_w: int,
    target_h: int,
    mirror_x: bool = False,
) -> np.ndarray:
    """Rasterize a black-on-white vector PDF clip region into a float32 [0..1] alpha mask."""
    x0, y0, x1, y1 = bbox_mm
    clip = fitz.Rect(x0 * PT_PER_MM, y0 * PT_PER_MM, x1 * PT_PER_MM, y1 * PT_PER_MM)
    scale_x = target_w / clip.width
    scale_y = target_h / clip.height
    mat = fitz.Matrix(scale_x, scale_y)

    doc = fitz.open(str(pdf_path))
    try:
        page = doc[0]
        pix = page.get_pixmap(matrix=mat, clip=clip, colorspace=fitz.csGRAY, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    finally:
        doc.close()

    # Ensure exact (target_h, target_w) in case of 1px rounding
    if arr.shape != (target_h, target_w):
        pil_tmp = Image.fromarray(arr, mode="L").resize((target_w, target_h), Image.Resampling.BILINEAR)
        arr = np.asarray(pil_tmp, dtype=np.uint8)

    if mirror_x:
        arr = np.fliplr(arr)

    # White (255) -> 0.0, Black (0) -> 1.0
    mask = (255.0 - arr.astype(np.float32)) * (1.0 / 255.0)
    return mask


def alpha_blend_layer(
    canvas: np.ndarray,
    mask: np.ndarray,
    color: tuple[int, int, int],
    opacity: float,
) -> None:
    """In-place Porter-Duff 'over' blend of a tinted mask onto float32 RGB canvas."""
    a = mask * opacity
    if not np.any(a > 1e-4):
        return
    a3 = a[:, :, None]
    col = np.array(color, dtype=np.float32)[None, None, :]
    canvas *= (1.0 - a3)
    canvas += col * a3


def mm_to_px(
    x_mm: float,
    y_mm: float,
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    y_offset: int,
) -> tuple[float, float]:
    x0, y0, x1, _ = bbox_mm
    if mirror_x:
        px = (x1 - x_mm) * px_per_mm
    else:
        px = (x_mm - x0) * px_per_mm
    py = (y_mm - y0) * px_per_mm + y_offset
    return px, py


def draw_grid(
    canvas: np.ndarray,
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    minor_mm: float,
    major_mm: float,
) -> None:
    """Draw a subtle KiCad-style coordinate grid onto the dark viewport canvas."""
    h, w, _ = canvas.shape
    x0, y0, x1, y1 = bbox_mm

    def draw_lines(step_mm: float, col: tuple[int, int, int], alpha: float) -> None:
        if step_mm <= 0 or step_mm * px_per_mm < 14:
            return
        start_x = math.ceil(x0 / step_mm) * step_mm
        x = start_x
        c = np.array(col, dtype=np.float32)
        while x <= x1:
            px = int(round((x1 - x) * px_per_mm if mirror_x else (x - x0) * px_per_mm))
            if 0 <= px < w:
                canvas[:, px, :] = canvas[:, px, :] * (1.0 - alpha) + c * alpha
            x += step_mm

        start_y = math.ceil(y0 / step_mm) * step_mm
        y = start_y
        while y <= y1:
            py = int(round((y - y0) * px_per_mm))
            if 0 <= py < h:
                canvas[py, :, :] = canvas[py, :, :] * (1.0 - alpha) + c * alpha
            y += step_mm

    draw_lines(minor_mm, GRID_MINOR, 0.55)
    draw_lines(major_mm, GRID_MAJOR, 0.75)


def draw_pth_and_vias(
    img: Image.Image,
    meta: dict[str, Any],
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    y_offset: int,
    draw_pth_rings: bool,
    draw_via_rings: bool,
    draw_holes: bool,
) -> None:
    """Overlay crisp KiCad-style gold PTH rings, silver via rings, and dark drill cutouts."""
    draw = ImageDraw.Draw(img, "RGBA")
    x0, y0, x1, y1 = bbox_mm
    margin = 4.0

    # Vias
    for v in meta["vias"]:
        vx, vy = v["x"], v["y"]
        if not (x0 - margin <= vx <= x1 + margin and y0 - margin <= vy <= y1 + margin):
            continue
        cx, cy = mm_to_px(vx, vy, bbox_mm, px_per_mm, mirror_x, y_offset)
        r_out = max(1.5, (v["size"] * 0.5) * px_per_mm)
        r_in = max(0.8, (v["drill"] * 0.5) * px_per_mm)
        if draw_via_rings:
            draw.ellipse(
                [cx - r_out, cy - r_out, cx + r_out, cy + r_out],
                fill=(*VIA_RING, 215),
                outline=(120, 130, 145, 220),
                width=max(1, int(round(px_per_mm * 0.03))),
            )
        if draw_holes:
            draw.ellipse(
                [cx - r_in, cy - r_in, cx + r_in, cy + r_in],
                fill=(*HOLE_COLOR, 255),
                outline=(*HOLE_RIM, 200),
                width=1,
            )

    # PTH / NPTH pads
    for p in meta["pads"]:
        if not p["is_pth"]:
            continue
        px_mm, py_mm = p["x"], p["y"]
        if not (x0 - margin <= px_mm <= x1 + margin and y0 - margin <= py_mm <= y1 + margin):
            continue
        cx, cy = mm_to_px(px_mm, py_mm, bbox_mm, px_per_mm, mirror_x, y_offset)
        dw = p["drill_w"]
        dh = p["drill_h"]
        pw = p["w"]
        ph = p["h"]
        # Handle 90/270 deg rotation for axis-aligned oval/rect pads
        rot = abs(p["rot"]) % 180.0
        if 45.0 <= rot <= 135.0:
            pw, ph = ph, pw
            dw, dh = dh, dw

        if draw_pth_rings and not p["is_npth"]:
            rx = max(2.0, (pw * 0.5) * px_per_mm)
            ry = max(2.0, (ph * 0.5) * px_per_mm)
            shape = p["shape"]
            if shape == 0:  # Circle
                draw.ellipse(
                    [cx - rx, cy - ry, cx + rx, cy + ry],
                    fill=(*PTH_GOLD, 210),
                    outline=(240, 200, 95, 235),
                    width=max(1, int(round(px_per_mm * 0.04))),
                )
            else:  # Rect / Oval / RoundRect
                rad = min(rx, ry) * (0.95 if shape == 2 else 0.25)
                draw.rounded_rectangle(
                    [cx - rx, cy - ry, cx + rx, cy + ry],
                    radius=rad,
                    fill=(*PTH_GOLD, 210),
                    outline=(240, 200, 95, 235),
                    width=max(1, int(round(px_per_mm * 0.04))),
                )

        if draw_holes and dw > 0 and dh > 0:
            hrx = max(1.0, (dw * 0.5) * px_per_mm)
            hry = max(1.0, (dh * 0.5) * px_per_mm)
            if abs(hrx - hry) < 0.5:
                draw.ellipse(
                    [cx - hrx, cy - hry, cx + hrx, cy + hry],
                    fill=(*HOLE_COLOR, 255),
                    outline=(*HOLE_RIM, 220),
                    width=max(1, int(round(px_per_mm * 0.03))),
                )
            else:
                draw.rounded_rectangle(
                    [cx - hrx, cy - hry, cx + hrx, cy + hry],
                    radius=min(hrx, hry),
                    fill=(*HOLE_COLOR, 255),
                    outline=(*HOLE_RIM, 220),
                    width=max(1, int(round(px_per_mm * 0.03))),
                )


def _short_net(net: str) -> str:
    if not net:
        return ""
    if net.startswith("unconnected-"):
        return "NC"
    if net.startswith("/"):
        net = net.split("/")[-1]
    return net


def _draw_rotated_text(
    base_img: Image.Image,
    text: str,
    cx: float,
    cy: float,
    angle_deg: float,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int, int],
    halo: tuple[int, int, int, int] = (10, 14, 20, 210),
    pill_bg: tuple[int, int, int, int] | None = None,
) -> None:
    """Draw anti-aliased text (optionally rotated) with dark outline/pill onto RGBA image."""
    dummy = ImageDraw.Draw(base_img)
    tb = dummy.textbbox((0, 0), text, font=font)
    tw = tb[2] - tb[0]
    th = tb[3] - tb[1]
    if tw <= 0 or th <= 0:
        return

    pad = 4 if pill_bg else 2
    tile_w = tw + pad * 2 + 4
    tile_h = th + pad * 2 + 4
    tile = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    tx = pad + 2 - tb[0]
    ty = pad + 2 - tb[1]

    if pill_bg is not None:
        td.rounded_rectangle(
            [1, 1, tile_w - 2, tile_h - 2],
            radius=max(2, tile_h // 4),
            fill=pill_bg,
            outline=(70, 82, 100, 180),
            width=1,
        )
    else:
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
            td.text((tx + dx, ty + dy), text, font=font, fill=halo)

    td.text((tx, ty), text, font=font, fill=fill)

    if abs(angle_deg) > 1.0:
        tile = tile.rotate(angle_deg, resample=Image.Resampling.BICUBIC, expand=True)

    paste_x = int(round(cx - tile.width / 2))
    paste_y = int(round(cy - tile.height / 2))
    base_img.alpha_composite(tile, dest=(paste_x, paste_y))


def draw_net_labels(
    img: Image.Image,
    meta: dict[str, Any],
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    y_offset: int,
    active_layers: set[str],
) -> None:
    """Overlay crisp, legible net names inside pads, vias, and along tracks on zoomed crops."""
    rgba = img.convert("RGBA")
    x0, y0, x1, y1 = bbox_mm
    font_cache: dict[int, ImageFont.FreeTypeFont] = {}

    def get_font(sz: int) -> ImageFont.FreeTypeFont:
        sz = max(8, min(36, sz))
        if sz not in font_cache:
            font_cache[sz] = load_font(sz, bold=True, mono=True)
        return font_cache[sz]

    occupied: list[tuple[float, float, float, float]] = []

    def overlaps(box: tuple[float, float, float, float]) -> bool:
        ax0, ay0, ax1, ay1 = box
        for bx0, by0, bx1, by1 in occupied:
            if ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0:
                return True
        return False

    # 1. Pad net labels (drawn directly inside each visible pad)
    for p in meta["pads"]:
        net = _short_net(p["net"])
        if not net:
            continue
        if not (x0 <= p["x"] <= x1 and y0 <= p["y"] <= y1):
            continue
        if not p["is_pth"]:
            if p["on_f"] and "F.Cu" not in active_layers:
                continue
            if p["on_b"] and "B.Cu" not in active_layers:
                continue

        cx, cy = mm_to_px(p["x"], p["y"], bbox_mm, px_per_mm, mirror_x, y_offset)
        pw_px = p["w"] * px_per_mm
        ph_px = p["h"] * px_per_mm
        rot = abs(p["rot"]) % 180.0
        if 45.0 <= rot <= 135.0:
            pw_px, ph_px = ph_px, pw_px

        # Determine text orientation along the longer pad axis
        vertical = ph_px > pw_px * 1.35
        long_px = ph_px if vertical else pw_px
        short_px = pw_px if vertical else ph_px
        if long_px < 18 or short_px < 9:
            continue

        # Truncate very long net names only if pad is tiny
        label = net
        max_chars = max(3, int(long_px / 5.5))
        if len(label) > max_chars:
            label = label[: max_chars - 1] + "…"

        # Fit font size cleanly inside pad
        fsize_by_h = int(short_px * 0.56)
        fsize_by_w = int((long_px * 0.90) / max(1, len(label) * 0.62))
        fsize = max(8, min(fsize_by_h, fsize_by_w, 22))
        if fsize < 8:
            continue

        font = get_font(fsize)
        angle = 90.0 if vertical else 0.0
        _draw_rotated_text(
            rgba,
            label,
            cx,
            cy,
            angle,
            font,
            fill=(255, 255, 255, 245),
            halo=(8, 12, 18, 225),
        )
        occupied.append((cx - pw_px * 0.5, cy - ph_px * 0.5, cx + pw_px * 0.5, cy + ph_px * 0.5))

    # 2. Track net labels (along straight signal segments, collision-avoided)
    # Sort longest segments first so clean straight runs get labeled first
    cand_tracks = []
    for tr in meta["tracks"]:
        if tr["layer"] not in active_layers:
            continue
        net = _short_net(tr["net"])
        if not net or net == "GND":
            continue
        mx = 0.5 * (tr["x1"] + tr["x2"])
        my = 0.5 * (tr["y1"] + tr["y2"])
        if not (x0 + 0.5 <= mx <= x1 - 0.5 and y0 + 0.5 <= my <= y1 - 0.5):
            continue
        length = math.hypot(tr["x2"] - tr["x1"], tr["y2"] - tr["y1"])
        if length * px_per_mm < 55:
            continue
        cand_tracks.append((length, tr, net, mx, my))

    cand_tracks.sort(key=lambda item: item[0], reverse=True)
    net_label_counts: dict[str, int] = {}

    for length, tr, net, mx, my in cand_tracks:
        if net_label_counts.get(net, 0) >= 3:
            continue
        p1x, p1y = mm_to_px(tr["x1"], tr["y1"], bbox_mm, px_per_mm, mirror_x, y_offset)
        p2x, p2y = mm_to_px(tr["x2"], tr["y2"], bbox_mm, px_per_mm, mirror_x, y_offset)
        cx = 0.5 * (p1x + p2x)
        cy = 0.5 * (p1y + p2y)
        dx = p2x - p1x
        dy = p2y - p1y
        # PIL rotate is counter-clockwise, screen Y points down -> angle = -atan2(dy, dx)
        angle = -math.degrees(math.atan2(dy, dx))
        if angle > 90.0:
            angle -= 180.0
        elif angle <= -90.0:
            angle += 180.0

        fsize = max(10, min(16, int(round(max(tr["w"] * px_per_mm * 0.72, 11)))))
        font = get_font(fsize)
        est_w = len(net) * fsize * 0.65 + 10
        est_h = fsize + 8
        rad = math.radians(abs(angle))
        bw = est_w * math.cos(rad) + est_h * math.sin(rad)
        bh = est_w * math.sin(rad) + est_h * math.cos(rad)
        box = (cx - bw * 0.5, cy - bh * 0.5, cx + bw * 0.5, cy + bh * 0.5)
        if overlaps(box):
            continue

        # Subtle layer-tinted pill border/text
        tcol = (255, 240, 240, 250) if tr["layer"] == "F.Cu" else (210, 232, 255, 250)
        _draw_rotated_text(
            rgba,
            net,
            cx,
            cy,
            angle,
            font,
            fill=tcol,
            pill_bg=(14, 19, 27, 205),
        )
        occupied.append(box)
        net_label_counts[net] = net_label_counts.get(net, 0) + 1

    # 3. Via net labels (only for non-GND vias that are large enough & unobstructed)
    for v in meta["vias"]:
        net = _short_net(v["net"])
        if not net or net == "GND":
            continue
        if not (x0 <= v["x"] <= x1 and y0 <= v["y"] <= y1):
            continue
        r_px = (v["size"] * 0.5) * px_per_mm
        if r_px < 10:
            continue
        cx, cy = mm_to_px(v["x"], v["y"], bbox_mm, px_per_mm, mirror_x, y_offset)
        fsize = max(9, min(13, int(round(r_px * 0.7))))
        font = get_font(fsize)
        est_w = len(net) * fsize * 0.62 + 8
        est_h = fsize + 6
        box = (cx - est_w * 0.5, cy - r_px - est_h - 2, cx + est_w * 0.5, cy - r_px - 2)
        if overlaps(box):
            continue
        _draw_rotated_text(
            rgba,
            net,
            cx,
            cy - r_px - est_h * 0.5 - 2,
            0.0,
            font,
            fill=(245, 235, 190, 245),
            pill_bg=(16, 20, 28, 200),
        )
        occupied.append(box)

    img.paste(rgba.convert("RGB"))


def draw_backside_tp_callouts(
    img: Image.Image,
    meta: dict[str, Any],
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    y_offset: int,
) -> None:
    """Draw crisp refdes + net callout badges for all backside footprints/test points."""
    rgba = img.convert("RGBA")
    draw = ImageDraw.Draw(rgba)
    font = load_font(max(22, int(round(px_per_mm * 0.62))), bold=True, mono=True)

    # Map footprint ref -> primary pad net
    ref_net: dict[str, str] = {}
    for p in meta["pads"]:
        if p["net"] and p["ref"] not in ref_net:
            ref_net[p["ref"]] = _short_net(p["net"])

    back_fps = [fp for fp in meta["footprints"] if fp["layer"] == "B.Cu"]
    back_fps.sort(key=lambda fp: (fp["y"], fp["x"]))

    placed_boxes: list[tuple[float, float, float, float]] = []

    def hits(box: tuple[float, float, float, float]) -> bool:
        ax0, ay0, ax1, ay1 = box
        for bx0, by0, bx1, by1 in placed_boxes:
            if ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0:
                return True
        return False

    for fp in back_fps:
        cx, cy = mm_to_px(fp["x"], fp["y"], bbox_mm, px_per_mm, mirror_x, y_offset)
        net = ref_net.get(fp["ref"], fp["value"])
        label = f"{fp['ref']}:{net}" if net and net != fp["ref"] else fp["ref"]
        tb = draw.textbbox((0, 0), label, font=font)
        tw = tb[2] - tb[0] + 10
        th = tb[3] - tb[1] + 6

        # Highlight ring around the TP
        r = max(12, int(round(px_per_mm * 0.65)))
        is_gnd = net == "GND"
        ring_col = (148, 163, 184, 230) if is_gnd else (56, 189, 248, 250)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ring_col, width=3)

        # Try candidate offsets around the TP to avoid overlap
        offsets = [
            (r + 8, -th * 0.5),
            (-r - 8 - tw, -th * 0.5),
            (-tw * 0.5, -r - 8 - th),
            (-tw * 0.5, r + 8),
            (r + 12, -r - th),
            (r + 12, r + 4),
            (-r - 12 - tw, -r - th),
            (-r - 12 - tw, r + 4),
            (r + 24, -th * 1.6),
            (r + 24, th * 0.6),
            (-r - 24 - tw, -th * 1.6),
            (-r - 24 - tw, th * 0.6),
        ]
        chosen = None
        for ox, oy in offsets:
            bx0 = cx + ox
            by0 = cy + oy
            bx1 = bx0 + tw
            by1 = by0 + th
            if bx0 < 8 or bx1 > img.width - 8 or by0 < y_offset + 8 or by1 > img.height - 8:
                continue
            if not hits((bx0 - 2, by0 - 2, bx1 + 2, by1 + 2)):
                chosen = (bx0, by0, bx1, by1)
                break
        if chosen is None:
            bx0 = min(max(8, cx + r + 6), img.width - tw - 8)
            by0 = min(max(y_offset + 8, cy - th * 0.5), img.height - th - 8)
            chosen = (bx0, by0, bx0 + tw, by0 + th)

        bx0, by0, bx1, by1 = chosen
        placed_boxes.append(chosen)

        # Leader line
        lx = bx0 if bx0 > cx else (bx1 if bx1 < cx else cx)
        ly = 0.5 * (by0 + by1)
        draw.line([(cx, cy), (lx, ly)], fill=ring_col, width=2)

        bg_col = (22, 28, 38, 230) if is_gnd else (15, 32, 52, 240)
        txt_col = (203, 213, 225, 250) if is_gnd else (240, 249, 255, 255)
        draw.rounded_rectangle([bx0, by0, bx1, by1], radius=4, fill=bg_col, outline=ring_col, width=2)
        draw.text((bx0 + 5 - tb[0], by0 + 3 - tb[1]), label, font=font, fill=txt_col)

    img.paste(rgba.convert("RGB"))


def rasterize_tracks_mask(
    meta: dict[str, Any],
    layer: str,
    bbox_mm: tuple[float, float, float, float],
    target_w: int,
    target_h: int,
    mirror_x: bool = False,
) -> np.ndarray | None:
    """Render PCB_TRACK and PCB_ARC segments via PyMuPDF vector engine (exact anti-aliased round caps/joins)."""
    x0, y0, x1, y1 = bbox_mm
    margin = 4.0

    layer_tracks = [
        tr for tr in meta.get("tracks", [])
        if tr["layer"] == layer
        and max(tr["x1"], tr["x2"]) >= x0 - margin
        and min(tr["x1"], tr["x2"]) <= x1 + margin
        and max(tr["y1"], tr["y2"]) >= y0 - margin
        and min(tr["y1"], tr["y2"]) <= y1 + margin
    ]
    layer_arcs = [arc for arc in meta.get("arcs", []) if arc["layer"] == layer and arc.get("pts")]
    if not layer_tracks and not layer_arcs:
        return None

    clip = fitz.Rect(x0 * PT_PER_MM, y0 * PT_PER_MM, x1 * PT_PER_MM, y1 * PT_PER_MM)
    doc = fitz.open()
    try:
        # Page sized to cover full board coordinate space (A4 landscape = 297x210 mm, or larger if needed)
        page_w = max(842.0, (x1 + 10.0) * PT_PER_MM)
        page_h = max(596.0, (y1 + 10.0) * PT_PER_MM)
        page = doc.new_page(width=page_w, height=page_h)
        shape = page.new_shape()

        for tr in layer_tracks:
            p1 = fitz.Point(tr["x1"] * PT_PER_MM, tr["y1"] * PT_PER_MM)
            p2 = fitz.Point(tr["x2"] * PT_PER_MM, tr["y2"] * PT_PER_MM)
            shape.draw_line(p1, p2)
            shape.finish(
                color=(0, 0, 0),
                width=max(0.05, tr["w"] * PT_PER_MM),
                lineCap=1,   # Round cap — exact KiCad track endpoint
                lineJoin=1,  # Round join — smooth corners, zero knobs
            )

        for arc in layer_arcs:
            pts = [fitz.Point(px * PT_PER_MM, py * PT_PER_MM) for px, py in arc["pts"]]
            if len(pts) < 2:
                continue
            shape.draw_polyline(pts)
            shape.finish(
                color=(0, 0, 0),
                width=max(0.05, arc["w"] * PT_PER_MM),
                lineCap=1,
                lineJoin=1,
            )

        shape.commit()

        scale_x = target_w / clip.width
        scale_y = target_h / clip.height
        mat = fitz.Matrix(scale_x, scale_y)
        pix = page.get_pixmap(matrix=mat, clip=clip, colorspace=fitz.csGRAY, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    finally:
        doc.close()

    if arr.shape != (target_h, target_w):
        pil_tmp = Image.fromarray(arr, mode="L").resize((target_w, target_h), Image.Resampling.BILINEAR)
        arr = np.asarray(pil_tmp, dtype=np.uint8)

    if mirror_x:
        arr = np.fliplr(arr)

    return (255.0 - arr.astype(np.float32)) * (1.0 / 255.0)


def _classify_important_net(net: str) -> str | None:
    """Classify critical nets for full-board annotation: 'clock_rf', 'high_speed', 'power', or None."""
    u = net.upper()
    if not u or u in ("GND", "NC") or u.startswith("NET-("):
        return None
    if any(k in u for k in ("CLK", "10M", "25M", "50M", "RF_", "VCXO", "1PPS", "BNC_", "SAMP", "TRIG")):
        return "clock_rf"
    if any(k in u for k in ("ETH_TD", "ETH_RD", "ETH_TX", "ETH_RX", "ETH_CRS", "ETH_MD", "USB_D", "CAN_P", "CAN_N", "CAN_TX", "CAN_RX", "SWCLK", "SWDIO", "GNSS_TXD", "GNSS_RXD")):
        return "high_speed"
    if any(k in u for k in ("+5V", "+3V3", "+1V8", "VDD", "VBUS", "OR_5V", "OR_USB", "OR_CAN", "VCAP", "V_ANT", "DAC_VOUT")):
        return "power"
    return None


def draw_full_board_annotations(
    img: Image.Image,
    meta: dict[str, Any],
    bbox_mm: tuple[float, float, float, float],
    px_per_mm: float,
    mirror_x: bool,
    y_offset: int,
    active_layers: set[str],
) -> None:
    """Annotate a 6K full-board view with color-coded clocks/RF, high-speed buses, and VDD/power rails + pad nets."""
    rgba = img.convert("RGBA")
    x0, y0, x1, y1 = bbox_mm
    font_cache: dict[int, ImageFont.FreeTypeFont] = {}

    def get_font(sz: int) -> ImageFont.FreeTypeFont:
        sz = max(9, min(32, sz))
        if sz not in font_cache:
            font_cache[sz] = load_font(sz, bold=True, mono=True)
        return font_cache[sz]

    occupied: list[tuple[float, float, float, float]] = []

    def overlaps(box: tuple[float, float, float, float]) -> bool:
        ax0, ay0, ax1, ay1 = box
        for bx0, by0, bx1, by1 in occupied:
            if ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0:
                return True
        return False

    # Color styles per category: (text_rgba, pill_bg_rgba, border_rgba)
    cat_styles = {
        "clock_rf":   ((224, 248, 255, 255), (10, 32, 46, 228), (34, 211, 238, 245)),
        "high_speed": ((230, 255, 244, 255), (10, 36, 28, 228), (52, 211, 153, 245)),
        "power":      ((255, 246, 214, 255), (44, 28, 8, 228),  (251, 191, 36, 245)),
    }

    # 1. Pad net labels on pads large enough to be crisp at 6K
    for p in meta["pads"]:
        net = _short_net(p["net"])
        if not net:
            continue
        if not (x0 <= p["x"] <= x1 and y0 <= p["y"] <= y1):
            continue
        if not p["is_pth"]:
            if p["on_f"] and "F.Cu" not in active_layers:
                continue
            if p["on_b"] and "B.Cu" not in active_layers:
                continue
        cx, cy = mm_to_px(p["x"], p["y"], bbox_mm, px_per_mm, mirror_x, y_offset)
        pw_px = p["w"] * px_per_mm
        ph_px = p["h"] * px_per_mm
        rot = abs(p["rot"]) % 180.0
        if 45.0 <= rot <= 135.0:
            pw_px, ph_px = ph_px, pw_px
        vertical = ph_px > pw_px * 1.35
        long_px = ph_px if vertical else pw_px
        short_px = pw_px if vertical else ph_px
        if long_px < 22 or short_px < 10:
            continue
        label = net
        max_chars = max(3, int(long_px / 6.0))
        if len(label) > max_chars:
            label = label[: max_chars - 1] + "…"
        fsize = max(9, min(int(short_px * 0.54), int((long_px * 0.88) / max(1, len(label) * 0.62)), 18))
        if fsize < 9:
            continue
        font = get_font(fsize)
        _draw_rotated_text(
            rgba,
            label,
            cx,
            cy,
            90.0 if vertical else 0.0,
            font,
            fill=(255, 255, 255, 240),
            halo=(8, 12, 18, 225),
        )

    # 2. Priority track labels for clocks, RF, high-speed buses, and power/VDD rails
    cat_priority = {"clock_rf": 0, "high_speed": 1, "power": 2}
    cand_tracks = []
    for tr in meta["tracks"]:
        if tr["layer"] not in active_layers:
            continue
        net = _short_net(tr["net"])
        cat = _classify_important_net(net)
        if cat is None:
            continue
        mx = 0.5 * (tr["x1"] + tr["x2"])
        my = 0.5 * (tr["y1"] + tr["y2"])
        if not (x0 + 1.0 <= mx <= x1 - 1.0 and y0 + 1.0 <= my <= y1 - 1.0):
            continue
        length = math.hypot(tr["x2"] - tr["x1"], tr["y2"] - tr["y1"])
        if length * px_per_mm < 42:
            continue
        cand_tracks.append((cat_priority[cat], -length, cat, tr, net))

    cand_tracks.sort(key=lambda item: (item[0], item[1]))
    net_counts: dict[str, int] = {}
    pill_fsize = max(14, min(20, int(round(px_per_mm * 0.30))))
    pill_font = get_font(pill_fsize)

    for _, _, cat, tr, net in cand_tracks:
        max_per_net = 2 if cat == "power" else 2
        if net_counts.get(net, 0) >= max_per_net:
            continue
        p1x, p1y = mm_to_px(tr["x1"], tr["y1"], bbox_mm, px_per_mm, mirror_x, y_offset)
        p2x, p2y = mm_to_px(tr["x2"], tr["y2"], bbox_mm, px_per_mm, mirror_x, y_offset)
        cx = 0.5 * (p1x + p2x)
        cy = 0.5 * (p1y + p2y)
        dx = p2x - p1x
        dy = p2y - p1y
        angle = -math.degrees(math.atan2(dy, dx))
        if angle > 90.0:
            angle -= 180.0
        elif angle <= -90.0:
            angle += 180.0

        est_w = len(net) * pill_fsize * 0.64 + 14
        est_h = pill_fsize + 10
        rad = math.radians(abs(angle))
        bw = est_w * math.cos(rad) + est_h * math.sin(rad)
        bh = est_w * math.sin(rad) + est_h * math.cos(rad)
        box = (cx - bw * 0.5 - 3, cy - bh * 0.5 - 3, cx + bw * 0.5 + 3, cy + bh * 0.5 + 3)
        if overlaps(box):
            continue

        txt_col, bg_col, brd_col = cat_styles[cat]
        # Draw bordered pill badge rotated along the trace
        dummy = ImageDraw.Draw(rgba)
        tb = dummy.textbbox((0, 0), net, font=pill_font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad = 5
        tile_w, tile_h = tw + pad * 2 + 4, th + pad * 2 + 4
        tile = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        td.rounded_rectangle(
            [1, 1, tile_w - 2, tile_h - 2],
            radius=max(3, tile_h // 4),
            fill=bg_col,
            outline=brd_col,
            width=2,
        )
        td.text((pad + 2 - tb[0], pad + 2 - tb[1]), net, font=pill_font, fill=txt_col)
        if abs(angle) > 1.0:
            tile = tile.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        rgba.alpha_composite(tile, dest=(int(round(cx - tile.width / 2)), int(round(cy - tile.height / 2))))
        occupied.append(box)
        net_counts[net] = net_counts.get(net, 0) + 1

    img.paste(rgba.convert("RGB"))


def draw_header_bar(
    img: Image.Image,
    header_h: int,
    shot: ShotSpec,
    px_per_mm: float,
    bbox_mm: tuple[float, float, float, float],
) -> None:
    """Draw the dark viewport title bar, layer color legend, and calibrated mm scale bar."""
    draw = ImageDraw.Draw(img)
    w = img.width

    draw.rectangle([0, 0, w, header_h], fill=HEADER_BG)
    draw.line([(0, header_h - 1), (w, header_h - 1)], fill=HEADER_BORDER, width=2)

    title_font = load_font(max(24, int(header_h * 0.27)), bold=True)
    sub_font = load_font(max(16, int(header_h * 0.17)), bold=False, mono=True)
    legend_font = load_font(max(16, int(header_h * 0.17)), bold=True)

    pad_x = max(24, int(w * 0.012))
    draw.text((pad_x, int(header_h * 0.12)), shot.title, font=title_font, fill=(241, 245, 249))

    x0, y0, x1, y1 = bbox_mm
    coord_info = f"{shot.subtitle}   |   Region: X [{x0:.1f}..{x1:.1f}] mm, Y [{y0:.1f}..{y1:.1f}] mm ({x1-x0:.1f} x {y1-y0:.1f} mm)"
    draw.text((pad_x, int(header_h * 0.45)), coord_info, font=sub_font, fill=(148, 163, 184))

    # Layer color legend strip along bottom of header
    lx = pad_x
    ly = int(header_h * 0.72)
    swatch_h = max(14, int(header_h * 0.15))
    swatch_w = int(swatch_h * 1.4)

    legend_items: list[tuple[tuple[int, int, int], str]] = []
    for ls in shot.layers:
        col = ls.color or LAYER_COLORS[ls.name]
        lbl = ls.legend_label or ls.name
        if shot.highlight_tracks and ls.name in ("F.Cu", "B.Cu"):
            legend_items.append((col, f"{ls.name} Zone"))
            legend_items.append((TRACK_COLORS[ls.name], f"{ls.name} Tracks"))
        else:
            legend_items.append((col, lbl))
    if shot.draw_pth_rings:
        legend_items.append((PTH_GOLD, "PTH"))
    if shot.draw_via_rings:
        legend_items.append((VIA_RING, "Via"))
    if shot.full_board_annotations:
        legend_items.append(((34, 211, 238), "Clocks / RF"))
        legend_items.append(((52, 211, 153), "High-Speed I/O"))
        legend_items.append(((251, 191, 36), "Power / VDD"))

    for col, lbl in legend_items:
        draw.rounded_rectangle(
            [lx, ly, lx + swatch_w, ly + swatch_h],
            radius=3,
            fill=col,
            outline=(226, 232, 240),
            width=1,
        )
        lx += swatch_w + 8
        draw.text((lx, ly - 2), lbl, font=legend_font, fill=(226, 232, 240))
        tb = draw.textbbox((0, 0), lbl, font=legend_font)
        lx += (tb[2] - tb[0]) + 22

    # Calibrated millimeter scale bar on the right
    # Pick a clean round length (1, 2, 5, 10, 20 mm) that spans ~10–18% of image width
    target_bar_px = w * 0.13
    best_mm = 10.0
    for cand in (1.0, 2.0, 5.0, 10.0, 20.0, 25.0):
        if cand * px_per_mm <= w * 0.20:
            best_mm = cand
            if cand * px_per_mm >= target_bar_px * 0.7:
                break
    bar_px = int(round(best_mm * px_per_mm))
    bx1 = w - pad_x
    bx0 = bx1 - bar_px
    by = int(header_h * 0.56)
    tick_h = max(8, int(header_h * 0.08))

    # Alternating black/white ticks or sleek bright cyan-white bar
    draw.rectangle([bx0, by - 3, bx1, by + 3], fill=(244, 211, 94))
    draw.line([(bx0, by - tick_h), (bx0, by + tick_h)], fill=(244, 211, 94), width=3)
    draw.line([(bx1, by - tick_h), (bx1, by + tick_h)], fill=(244, 211, 94), width=3)
    mid_x = (bx0 + bx1) // 2
    draw.line([(mid_x, by - tick_h // 2), (mid_x, by + tick_h // 2)], fill=(244, 211, 94), width=2)

    scale_lbl = f"{best_mm:g} mm"
    stb = draw.textbbox((0, 0), scale_lbl, font=legend_font)
    st_w = stb[2] - stb[0]
    draw.text((bx0 + (bar_px - st_w) // 2, by - tick_h - (stb[3] - stb[1]) - 6), scale_lbl, font=legend_font, fill=(244, 211, 94))

    dpi_lbl = f"{px_per_mm * 25.4:.0f} DPI"
    dtb = draw.textbbox((0, 0), dpi_lbl, font=sub_font)
    draw.text((bx1 - (dtb[2] - dtb[0]), by + tick_h + 4), dpi_lbl, font=sub_font, fill=(148, 163, 184))


def render_shot(
    shot: ShotSpec,
    pdf_map: dict[str, Path],
    meta: dict[str, Any],
    out_path: Path,
    include_header: bool = False,
) -> None:
    if shot.bbox_mm is None:
        fx0, fy0, fx1, fy1 = meta["full_bbox"]
        pad = 3.5
        bbox_mm = (fx0 - pad, fy0 - pad, fx1 + pad, fy1 + pad)
    else:
        bbox_mm = shot.bbox_mm

    w_mm = bbox_mm[2] - bbox_mm[0]
    h_mm = bbox_mm[3] - bbox_mm[1]
    target_w = shot.width_px
    px_per_mm = target_w / w_mm
    board_h = int(round(h_mm * px_per_mm))
    header_h = max(130, int(round(target_w * 0.036))) if include_header else 0

    canvas = np.empty((board_h, target_w, 3), dtype=np.float32)
    canvas[:, :, 0] = BG_COLOR[0]
    canvas[:, :, 1] = BG_COLOR[1]
    canvas[:, :, 2] = BG_COLOR[2]

    draw_grid(canvas, bbox_mm, px_per_mm, shot.mirror_x, shot.grid_minor_mm, shot.grid_major_mm)

    # Composite copper layers (zone+pads base), then vector-rendered brighter tracks right on top
    # of each layer so tracks stay strictly in layer z-order (B.Cu tracks under F.Cu!) and under silkscreen.
    copper_specs = [ls for ls in shot.layers if ls.name.endswith(".Cu")]
    overlay_specs = [ls for ls in shot.layers if not ls.name.endswith(".Cu")]

    for ls in copper_specs:
        pdf_path = pdf_map.get(ls.name)
        if pdf_path is None:
            continue
        mask = rasterize_pdf_mask(pdf_path, bbox_mm, target_w, board_h, mirror_x=shot.mirror_x)
        col = ls.color or LAYER_COLORS[ls.name]
        alpha_blend_layer(canvas, mask, col, ls.alpha)

        if shot.highlight_tracks and ls.name in TRACK_COLORS:
            tr_mask = rasterize_tracks_mask(meta, ls.name, bbox_mm, target_w, board_h, mirror_x=shot.mirror_x)
            if tr_mask is not None:
                # Clip tracks cleanly against the layer's copper mask (respects pad/drill cutouts)
                tr_mask *= mask
                alpha_blend_layer(canvas, tr_mask, TRACK_COLORS[ls.name], min(0.96, ls.alpha + 0.28))

    for ls in overlay_specs:
        pdf_path = pdf_map.get(ls.name)
        if pdf_path is None:
            continue
        mask = rasterize_pdf_mask(pdf_path, bbox_mm, target_w, board_h, mirror_x=shot.mirror_x)
        col = ls.color or LAYER_COLORS[ls.name]
        alpha_blend_layer(canvas, mask, col, ls.alpha)

    board_img = Image.fromarray(np.clip(canvas + 0.5, 0, 255).astype(np.uint8), mode="RGB")

    if include_header:
        full_img = Image.new("RGB", (target_w, header_h + board_h), BG_COLOR)
        full_img.paste(board_img, (0, header_h))
    else:
        full_img = board_img

    if shot.draw_holes or shot.draw_pth_rings or shot.draw_via_rings:
        draw_pth_and_vias(
            full_img,
            meta,
            bbox_mm,
            px_per_mm,
            shot.mirror_x,
            header_h,
            draw_pth_rings=shot.draw_pth_rings,
            draw_via_rings=shot.draw_via_rings,
            draw_holes=shot.draw_holes,
        )

    if shot.full_board_annotations:
        draw_full_board_annotations(
            full_img,
            meta,
            bbox_mm,
            px_per_mm,
            shot.mirror_x,
            header_h,
            shot.net_label_layers,
        )
    elif shot.show_net_labels:
        draw_net_labels(
            full_img,
            meta,
            bbox_mm,
            px_per_mm,
            shot.mirror_x,
            header_h,
            shot.net_label_layers,
        )

    if shot.annotate_backside_tps:
        draw_backside_tp_callouts(
            full_img,
            meta,
            bbox_mm,
            px_per_mm,
            shot.mirror_x,
            header_h,
        )

    if include_header:
        draw_header_bar(full_img, header_h, shot, px_per_mm, bbox_mm)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    full_img.save(str(out_path), format="PNG", compress_level=6)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"  -> {out_path.name:34s} {full_img.width}x{full_img.height} ({size_mb:.2f} MB)")


def export_3d_renders(kicad_cli: str, pcb_path: Path, out_dir: Path, size: int = 3200) -> None:
    with stage_kicad_project(pcb_path, prefix="vp_3d_") as (staged_pcb, stage_dir):
        # Rewrite ${KIPRJMOD} inside staged PCB copy so relative 3D models resolve cleanly
        raw = staged_pcb.read_text(encoding="utf-8", errors="replace")
        if "${KIPRJMOD}" in raw:
            staged_pcb.write_text(raw.replace("${KIPRJMOD}", pcb_path.resolve().parent.as_posix()), encoding="utf-8")
        for side, fname in (("top", "07_3d_top_ortho.png"), ("bottom", "08_3d_bottom_ortho.png")):
            out_file = out_dir / fname
            cmd_args = [
                "pcb",
                "render",
                "--quality",
                "high",
                "--side",
                side,
                "--width",
                str(size),
                "--height",
                str(size),
                "--background",
                "opaque",
                "--zoom",
                "0.95",
                "-o",
                str(out_file),
                str(staged_pcb),
            ]
            print(f"[kicad-cli] Rendering 3D {side} orthographic ({size}x{size})...")
            res = run_kicad_cli(cmd_args, kicad_cli=kicad_cli, timeout=180, cwd=stage_dir)
            if res.returncode != 0:
                print(f"[warn] 3D render ({side}) failed: {res.stderr.strip()}")
            else:
                size_mb = out_file.stat().st_size / (1024 * 1024)
                print(f"  -> {fname:34s} ({size_mb:.2f} MB)")


def load_preset_shots(preset_path: Path, board_name: str, width_px: int = 4096) -> list[ShotSpec]:
    """Load reusable shot specifications from a JSON preset file."""
    data = json.loads(preset_path.read_text(encoding="utf-8"))
    raw_shots = data.get("shots", data) if isinstance(data, dict) else data
    shots: list[ShotSpec] = []
    for item in raw_shots:
        layers = [
            LayerSpec(
                name=ls["name"],
                alpha=float(ls.get("alpha", 0.85)),
                color=tuple(ls["color"]) if ls.get("color") else None,
                legend_label=ls.get("legend_label"),
            )
            for ls in item["layers"]
        ]
        bb = item.get("bbox_mm")
        bbox_tuple = tuple(float(v) for v in bb) if bb else None
        shot_w = int(item.get("width_px") or width_px)
        shots.append(
            ShotSpec(
                filename=item["filename"],
                title=item.get("title", item["filename"]).format(board_name=board_name),
                subtitle=item.get("subtitle", "").format(board_name=board_name),
                layers=layers,
                bbox_mm=bbox_tuple,
                width_px=shot_w,
                mirror_x=bool(item.get("mirror_x", False)),
                draw_holes=bool(item.get("draw_holes", True)),
                draw_pth_rings=bool(item.get("draw_pth_rings", True)),
                draw_via_rings=bool(item.get("draw_via_rings", True)),
                highlight_tracks=bool(item.get("highlight_tracks", True)),
                show_net_labels=bool(item.get("show_net_labels", False)),
                full_board_annotations=bool(item.get("full_board_annotations", False)),
                net_label_layers=set(item.get("net_label_layers", ["F.Cu", "B.Cu"])),
                annotate_backside_tps=bool(item.get("annotate_backside_tps", False)),
                grid_minor_mm=float(item.get("grid_minor_mm", 5.0)),
                grid_major_mm=float(item.get("grid_major_mm", 10.0)),
            )
        )
    return shots


def build_default_shots(
    board_name: str,
    width_px: int = 4096,
    copper_layers: list[str] | None = None,
) -> list[ShotSpec]:
    """Build project-agnostic viewport shots suitable for any KiCad 10 PCB (2L/4L+)."""
    cu = copper_layers or ["F.Cu", "B.Cu"]
    inner = [l for l in cu if l not in ("F.Cu", "B.Cu")]

    composite_layers: list[LayerSpec] = []
    for lyr in inner:
        composite_layers.append(LayerSpec(lyr, alpha=0.14, legend_label=lyr))
    if "B.Cu" in cu:
        composite_layers.append(LayerSpec("B.Cu", alpha=0.52, legend_label="B.Cu"))
    if "F.Cu" in cu:
        composite_layers.append(LayerSpec("F.Cu", alpha=0.60, legend_label="F.Cu"))
    composite_layers.extend([
        LayerSpec("F.SilkS", alpha=0.88, legend_label="F.SilkS"),
        LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
    ])

    shots: list[ShotSpec] = [
        ShotSpec(
            filename="00_full_board_annotated.png",
            title=f"{board_name}  |  00 Full-Board Annotated (F.Cu + B.Cu)",
            subtitle="Top-Down Viewport | Distinct Zone vs Track Shading + Annotated Critical Nets",
            layers=[
                LayerSpec("B.Cu", alpha=0.45, legend_label="B.Cu"),
                LayerSpec("F.Cu", alpha=0.52, legend_label="F.Cu"),
                LayerSpec("F.SilkS", alpha=0.88, legend_label="F.SilkS"),
                LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
            ],
            width_px=max(4096, width_px),
            highlight_tracks=True,
            full_board_annotations=True,
            grid_minor_mm=2.0,
            grid_major_mm=10.0,
        ),
        ShotSpec(
            filename="01_all_copper_composite.png",
            title=f"{board_name}  |  01 All-Copper Composite ({len(cu)}-Layer Translucent)",
            subtitle=f"Top-Down Viewport | Stackup: {' / '.join(cu)}",
            layers=composite_layers,
            width_px=width_px,
        ),
        ShotSpec(
            filename="02_F_Cu_top.png",
            title=f"{board_name}  |  02 Top Copper (F.Cu) + Silkscreen",
            subtitle="Top View | F.Cu Copper + F.SilkS + Edge.Cuts + PTH/Vias",
            layers=[
                LayerSpec("F.Cu", alpha=0.92, legend_label="F.Cu"),
                LayerSpec("F.SilkS", alpha=0.92, legend_label="F.SilkS"),
                LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
            ],
            width_px=width_px,
        ),
    ]

    for idx, lyr in enumerate(inner, start=3):
        safe = lyr.replace(".", "_")
        shots.append(
            ShotSpec(
                filename=f"{idx:02d}_{safe}.png",
                title=f"{board_name}  |  {idx:02d} Inner Layer ({lyr})",
                subtitle=f"Top-Down View | {lyr} Continuity, Antipads & Clearances",
                layers=[
                    LayerSpec(lyr, alpha=0.92, legend_label=lyr),
                    LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
                ],
                width_px=width_px,
                draw_pth_rings=False,
                draw_via_rings=False,
                draw_holes=True,
                highlight_tracks=False,
            )
        )

    next_idx = 3 + len(inner)
    shots.extend([
        ShotSpec(
            filename=f"{next_idx:02d}_B_Cu_bottom.png",
            title=f"{board_name}  |  {next_idx:02d} Bottom Copper (B.Cu) + B.SilkS [MIRRORED]",
            subtitle="Bottom View (Flipped Horizontally) | B.Cu + B.SilkS + Edge.Cuts",
            layers=[
                LayerSpec("B.Cu", alpha=0.92, legend_label="B.Cu"),
                LayerSpec("B.SilkS", alpha=0.95, legend_label="B.SilkS"),
                LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
            ],
            width_px=width_px,
            mirror_x=True,
        ),
        ShotSpec(
            filename=f"{next_idx + 1:02d}_silkscreen_fab_check.png",
            title=f"{board_name}  |  {next_idx + 1:02d} Silkscreen, Pad Mask & Courtyard Check",
            subtitle="Top View | Spot Silkscreen-on-Pad or Courtyard Collisions",
            layers=[
                LayerSpec("F.Mask", alpha=0.72, color=(239, 90, 90), legend_label="F.Mask (Pads)"),
                LayerSpec("F.CrtYd", alpha=0.88, color=(56, 189, 248), legend_label="F.CrtYd"),
                LayerSpec("F.SilkS", alpha=0.98, color=(250, 204, 21), legend_label="F.SilkS"),
                LayerSpec("Edge.Cuts", alpha=1.00, legend_label="Edge.Cuts"),
            ],
            width_px=width_px,
            draw_pth_rings=False,
            draw_via_rings=False,
            draw_holes=True,
        ),
    ])
    return shots


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Export high-resolution KiCad PCB Editor viewport-style screenshots (strictly read-only)."
    )
    p.add_argument("--pcb", required=True, help="Path to .kicad_pcb file (read-only)")
    p.add_argument("--out", required=True, help="Output directory for PNG screenshots")
    p.add_argument("--preset", type=Path, default=None, help="Optional JSON preset file defining custom shots/crops")
    p.add_argument("--width", type=int, default=4096, help="Full-board output width in pixels (default: 4096)")
    p.add_argument("--kicad-cli", default=DEFAULT_KICAD_CLI, help="Path to kicad-cli executable")
    p.add_argument("--kicad-python", default=DEFAULT_KICAD_PYTHON, help="Path to KiCad bundled python executable")
    p.add_argument("--check-zones", action="store_true", help="Pass --check-zones to kicad-cli (slower, refills zones in memory)")
    p.add_argument("--skip-3d", action="store_true", help="Skip bonus orthographic 3D top/bottom renders")
    p.add_argument("--size-3d", type=int, default=3200, help="3D orthographic render width/height (default: 3200)")
    p.add_argument("--only", nargs="*", help="Only render shots whose filename contains one of these substrings")
    p.add_argument("--scratch-dir", default="", help="Optional scratch directory for intermediate PDFs/JSON (outside repo)")
    p.add_argument("--reuse-scratch", action="store_true", help="Reuse existing PDFs and metadata JSON in --scratch-dir if present")
    p.add_argument("--header", action="store_true", help="Include top title/legend/scale header bar (off by default: board only)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    pcb_path = Path(args.pcb).resolve()
    out_dir = Path(args.out).resolve()
    if not pcb_path.exists():
        print(f"ERROR: PCB file not found: {pcb_path}", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    cleanup_scratch = False
    if args.scratch_dir:
        scratch = Path(args.scratch_dir).resolve()
        scratch.mkdir(parents=True, exist_ok=True)
    else:
        scratch = Path(tempfile.mkdtemp(prefix="kicad_viewport_"))
        cleanup_scratch = True

    try:
        pdf_dir = scratch / "pdfs"
        meta_json = scratch / "board_meta.json"

        # 1. Extract or reuse pcbnew metadata first so generic shots know the board's exact copper stackup
        if args.reuse_scratch and meta_json.exists():
            with open(meta_json, "r", encoding="utf-8") as f:
                meta = json.load(f)
            print(f"[pcbnew] Reused cached metadata ({len(meta['pads'])} pads, {len(meta['vias'])} vias)")
        else:
            meta = extract_board_metadata(args.kicad_python, pcb_path, meta_json)

        if args.preset is not None:
            if not args.preset.is_file():
                print(f"ERROR: Preset JSON not found: {args.preset}", file=sys.stderr)
                return 1
            shots = load_preset_shots(args.preset, pcb_path.stem, width_px=args.width)
        else:
            shots = build_default_shots(
                pcb_path.stem,
                width_px=args.width,
                copper_layers=meta.get("copper_layers"),
            )

        if args.only:
            shots = [s for s in shots if any(tok in s.filename for tok in args.only)]
            if not shots:
                print(f"ERROR: No shots matched --only {args.only}", file=sys.stderr)
                return 1

        # Collect all unique layers needed
        needed_layers: list[str] = []
        for s in shots:
            for ls in s.layers:
                if ls.name not in needed_layers:
                    needed_layers.append(ls.name)

        # 2. Export or reuse PDFs
        pdf_map: dict[str, Path] = {}
        if args.reuse_scratch and pdf_dir.exists():
            stem = pcb_path.stem
            for layer in needed_layers:
                suffix = PDF_LAYER_SUFFIX.get(layer, layer.replace(".", "_"))
                cand = pdf_dir / f"{stem}-{suffix}.pdf"
                if cand.exists():
                    pdf_map[layer] = cand
        missing = [l for l in needed_layers if l not in pdf_map]
        if missing:
            exported = export_pdfs(
                args.kicad_cli,
                pcb_path,
                pdf_dir,
                missing,
                check_zones=args.check_zones,
            )
            pdf_map.update(exported)

        # 3. Render all requested viewport shots
        print(f"[render] Rendering {len(shots)} high-resolution viewport PNGs...")
        for shot in shots:
            render_shot(shot, pdf_map, meta, out_dir / shot.filename, include_header=args.header)

        # 4. Bonus orthographic 3D renders
        if not args.skip_3d and not args.only:
            export_3d_renders(args.kicad_cli, pcb_path, out_dir, size=args.size_3d)

        print(f"Done! Outputs saved to: {out_dir}")
        return 0
    finally:
        if cleanup_scratch and scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

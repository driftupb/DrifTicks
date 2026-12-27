"""High-resolution KiCad PCB viewport compositing, 3D raytracing, and group-boundary diagram tools.

All functions are strictly READ-ONLY on `.kicad_pcb` and project files:
- Intermediate PDFs, metadata snapshots, and staged board copies live strictly in `%TEMP%`
  and are cleaned up automatically so `kicad-cli` never creates `.lck` files in the workspace.
- Redirects stdout around CLI helpers so MCP stdio JSON-RPC streams remain clean.
"""

from __future__ import annotations

import contextlib
import io
import math
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from tools.kicad import export_viewport_shots as _vp

from .geometry import extract_group_boundaries, list_groups
from .kicad_env import (
    find_kicad_cli,
    find_kicad_python,
    get_scratch_dir,
    resolve_pcb_path,
    run_kicad_cli,
    stage_kicad_project,
)

# ---------------------------------------------------------------------------
# Tuned 3D raytraced lighting presets (harvested from tools/kicad/render_pcb_kicad.py)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LightingPreset:
    top: str
    bottom: str
    side: str
    camera: str
    side_elevation: str


LIGHTING_3D_STUDIO = LightingPreset(
    top="0.18,0.20,0.24",
    bottom="0.10,0.11,0.13",
    side="0.88,0.80,0.68",
    camera="0.30,0.32,0.36",
    side_elevation="24",
)

LIGHTING_ORTHO = LightingPreset(
    top="0.32,0.34,0.36",
    bottom="0.38,0.40,0.42",
    side="0.68,0.64,0.58",
    camera="0.34,0.35,0.36",
    side_elevation="32",
)

# Default viewport layer opacities for crisp translucent multi-layer compositing
_DEFAULT_LAYER_ALPHA: dict[str, float] = {
    "In1.Cu": 0.14,
    "In2.Cu": 0.14,
    "In3.Cu": 0.14,
    "In4.Cu": 0.14,
    "B.Cu": 0.52,
    "F.Cu": 0.68,
    "F.SilkS": 0.90,
    "B.SilkS": 0.90,
    "F.CrtYd": 0.45,
    "B.CrtYd": 0.45,
    "F.Mask": 0.70,
    "B.Mask": 0.70,
    "Edge.Cuts": 1.00,
}

# Colorblind-friendly signal role palette (harvested from render_diagrams.py)
_ROLE_COLORS: dict[str, tuple[str, str]] = {
    "USB":       ("#D9480F", "#FFF4E6"),
    "SWD":       ("#6741D9", "#F3F0FF"),
    "CLK":       ("#C92A2A", "#FFF5F5"),
    "ETH":       ("#1971C2", "#E7F5FF"),
    "ANALOG":    ("#A61E4D", "#FFF0F6"),
    "CAN":       ("#2B8A3E", "#EBFBEE"),
    "I2C":       ("#0B7285", "#E3FAFC"),
    "SPI":       ("#087F5B", "#E6FCF5"),
    "UART":      ("#E67700", "#FFF9DB"),
    "TIM":       ("#5C940D", "#F4FCE3"),
    "RF_GNSS":   ("#862E9C", "#F8F0FC"),
    "GPIO":      ("#495057", "#F1F3F5"),
}


def _classify_signal_role(net_name: str) -> str:
    leaf = net_name.rsplit("/", 1)[-1].upper()
    if any(k in leaf for k in ("USB", "DP", "DM", "VBUS_SENSE", "CC1", "CC2")):
        return "USB"
    if any(k in leaf for k in ("SWD", "SWCLK", "SWDIO", "SWO", "JTAG", "NRST", "BOOT")):
        return "SWD"
    if any(k in leaf for k in ("CLK", "OSC", "HSE", "LSE", "10M", "25M", "50M", "VCXO", "1PPS", "MCO")):
        return "CLK"
    if any(k in leaf for k in ("ETH", "RMII", "MII", "MDIO", "MDC", "CRS_DV", "TXD", "RXD", "MDI")):
        return "ETH"
    if any(k in leaf for k in ("DAC", "ADC", "AIN", "VREF", "SENSE", "ISNS", "VSNS")):
        return "ANALOG"
    if any(k in leaf for k in ("CAN", "FDCAN")):
        return "CAN"
    if any(k in leaf for k in ("I2C", "SCL", "SDA", "SMBUS")):
        return "I2C"
    if any(k in leaf for k in ("SPI", "MOSI", "MISO", "SCK", "NSS", "CS_")):
        return "SPI"
    if any(k in leaf for k in ("UART", "USART", "TX", "RX", "GNSS_TXD", "GNSS_RXD")):
        return "UART"
    if any(k in leaf for k in ("TIM", "PWM", "TRIG", "SAMP", "BNC")):
        return "TIM"
    if any(k in leaf for k in ("GNSS", "GPS", "ANT", "RF_", "EXTINT")):
        return "RF_GNSS"
    return "GPIO"


def _short_net(net: str) -> str:
    if not net:
        return ""
    return net.rsplit("/", 1)[-1]


def render_viewport_shot(
    pcb_path: str,
    layers: str | list[str] = "F.Cu,B.Cu,F.SilkS,Edge.Cuts",
    bbox: list[float] | None = None,
    width_px: int = 2400,
    annotate_nets: bool = True,
    show_vias: bool = True,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a crisp dark-viewport KiCad PCB composite shot (strictly read-only).

    Uses per-layer vector PDF rasterization + exact `pcbnew` track/pad/via geometry
    for anti-aliased copper zones, distinct bright tracks, gold PTH rings, silver via
    rings, drill cutouts, and optional net-name overlays.
    """
    resolved = resolve_pcb_path(pcb_path)
    kicad_cli = find_kicad_cli()
    if not kicad_cli:
        raise RuntimeError("`kicad-cli` not found. Install KiCad 10 or set KICAD_CLI_PATH.")
    kicad_py = find_kicad_python()
    if not kicad_py:
        raise RuntimeError("KiCad bundled Python (`pcbnew`) not found. Install KiCad 10 or set KICAD_PYTHON_PATH.")

    if width_px < 320 or width_px > 12000:
        raise ValueError("width_px must be between 320 and 12000.")

    if isinstance(layers, list):
        layer_list = [str(l).strip() for l in layers if str(l).strip()]
    else:
        layer_list = [s.strip() for s in str(layers).split(",") if s.strip()]
    if not layer_list:
        raise ValueError("At least one layer must be specified (e.g. 'F.Cu,B.Cu,F.SilkS,Edge.Cuts').")

    bbox_tuple: tuple[float, float, float, float] | None = None
    if bbox is not None:
        if len(bbox) != 4:
            raise ValueError("bbox must be [xmin, ymin, xmax, ymax] in mm.")
        x0, y0, x1, y1 = [float(v) for v in bbox]
        if x1 <= x0 or y1 <= y0:
            raise ValueError("bbox must satisfy xmax > xmin and ymax > ymin.")
        bbox_tuple = (x0, y0, x1, y1)

    scratch = get_scratch_dir("viewport")
    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        safe_layers = "_".join(layer_list[:4]).replace(".", "")
        png_path = scratch / f"vp_{resolved.stem}_{safe_layers}_{width_px}px_{uuid.uuid4().hex[:6]}.png"

    # Single copper layer gets higher opacity so it stands out cleanly
    cu_layers = [l for l in layer_list if l.endswith(".Cu")]
    single_cu = len(cu_layers) == 1
    layer_specs = []
    for lyr in layer_list:
        alpha = 0.92 if (single_cu and lyr.endswith(".Cu")) else _DEFAULT_LAYER_ALPHA.get(lyr, 0.85)
        col = _vp.LAYER_COLORS.get(lyr, (180, 190, 205))
        layer_specs.append(_vp.LayerSpec(name=lyr, alpha=alpha, color=col, legend_label=lyr))

    mirror_x = ("B.Cu" in layer_list or "B.SilkS" in layer_list) and ("F.Cu" not in layer_list)
    active_cu = set(cu_layers) or {"F.Cu", "B.Cu"}

    shot = _vp.ShotSpec(
        filename=png_path.name,
        title=f"{resolved.stem} | Viewport ({', '.join(layer_list)})",
        subtitle="KiCad Dark Viewport Composite",
        layers=layer_specs,
        bbox_mm=bbox_tuple,
        width_px=width_px,
        mirror_x=mirror_x,
        draw_holes=True,
        draw_pth_rings=show_vias,
        draw_via_rings=show_vias,
        highlight_tracks=bool(cu_layers),
        show_net_labels=bool(annotate_nets and bbox_tuple is not None),
        full_board_annotations=bool(annotate_nets and bbox_tuple is None),
        net_label_layers=active_cu,
        grid_minor_mm=1.0 if bbox_tuple is not None else 5.0,
        grid_major_mm=5.0 if bbox_tuple is not None else 10.0,
    )

    with tempfile.TemporaryDirectory(dir=scratch, prefix="vp_work_") as td:
        work = Path(td)
        pdf_dir = work / "pdfs"
        meta_json = work / "board_meta.json"
        # Suppress CLI progress prints so MCP stdio stream stays spotless
        with contextlib.redirect_stdout(io.StringIO()):
            pdf_map = _vp.export_pdfs(kicad_cli, resolved, pdf_dir, layer_list, check_zones=False)
            meta = _vp.extract_board_metadata(kicad_py, resolved, meta_json)
            _vp.render_shot(shot, pdf_map, meta, png_path, include_header=False)

    with Image.open(png_path) as im:
        out_w, out_h = im.size

    used_bbox = (
        list(bbox_tuple)
        if bbox_tuple is not None
        else [round(v, 3) for v in meta.get("full_bbox", meta.get("board_bbox", []))]
    )

    return {
        "file": str(resolved),
        "png_path": str(png_path),
        "layers": layer_list,
        "bbox_mm": used_bbox,
        "width_px": out_w,
        "height_px": out_h,
        "annotate_nets": annotate_nets,
        "show_vias": show_vias,
        "mirror_x": mirror_x,
    }


def render_pcb_3d(
    pcb_path: str,
    preset: str = "studio_3q",
    side: str = "top",
    rotate: str | None = None,
    zoom: float = 1.0,
    width: int = 1600,
    height: int = 900,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a raytraced 3D PNG of a KiCad board via `kicad-cli pcb render` (strictly read-only).

    Stages the PCB and project files into `%TEMP%` (rewriting `${KIPRJMOD}` inside the
    ephemeral copy so project-local 3D STEP/WRL models load cleanly without ever touching
    the live workspace or leaving `.lck` files).

    Presets:
      - `"studio_3q"`: Sculpted studio lighting, perspective, floor shadow, default 3/4 rotation.
      - `"studio_3q_transparent"`: Same as `studio_3q` with transparent background.
      - `"ortho"` / `"top_ortho"` / `"bottom_ortho"`: Balanced orthographic lighting, flat top/bottom.
    """
    resolved = resolve_pcb_path(pcb_path)
    kicad_cli = find_kicad_cli()
    if not kicad_cli:
        raise RuntimeError("`kicad-cli` not found. Install KiCad 10 or set KICAD_CLI_PATH.")

    if width < 160 or width > 8192 or height < 160 or height > 8192:
        raise ValueError("width and height must be between 160 and 8192 pixels.")
    if zoom <= 0.05 or zoom > 20.0:
        raise ValueError("zoom must be in (0.05, 20.0].")

    preset_key = preset.strip().lower()
    side_key = side.strip().lower()
    if side_key not in ("top", "bottom", "left", "right", "front", "back"):
        raise ValueError("side must be one of: top, bottom, left, right, front, back.")

    background = "opaque"
    perspective = True
    floor = True
    lighting = LIGHTING_3D_STUDIO
    eff_rotate = rotate
    eff_side: str | None = None

    if preset_key in ("studio_3q", "studio", "3q"):
        lighting = LIGHTING_3D_STUDIO
        perspective = True
        floor = True
        if eff_rotate is None:
            eff_rotate = "-50,0,28" if side_key == "top" else "-50,0,152"
            if side_key not in ("top", "bottom"):
                eff_side = side_key
                eff_rotate = None
    elif preset_key in ("studio_3q_transparent", "studio_transparent"):
        lighting = LIGHTING_3D_STUDIO
        background = "transparent"
        perspective = True
        floor = True
        if eff_rotate is None:
            eff_rotate = "-50,0,28" if side_key == "top" else "-50,0,152"
    elif preset_key in ("ortho", "top_ortho", "bottom_ortho"):
        lighting = LIGHTING_ORTHO
        perspective = False
        floor = False
        if preset_key == "top_ortho":
            eff_side = "top"
        elif preset_key == "bottom_ortho":
            eff_side = "bottom"
        else:
            eff_side = side_key
    else:
        raise ValueError(
            "preset must be one of: 'studio_3q', 'studio_3q_transparent', 'ortho', 'top_ortho', 'bottom_ortho'."
        )

    scratch = get_scratch_dir("renders_3d")
    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        png_path = scratch / f"3d_{resolved.stem}_{preset_key}_{side_key}_{width}x{height}_{uuid.uuid4().hex[:6]}.png"

    with stage_kicad_project(resolved, temp_parent=scratch, prefix="stage_3d_") as (staged_pcb, stage_dir):
        # Rewrite ${KIPRJMOD} inside the temporary staged copy so project 3D models resolve cleanly
        raw_pcb = staged_pcb.read_text(encoding="utf-8", errors="replace")
        if "${KIPRJMOD}" in raw_pcb:
            staged_pcb.write_text(
                raw_pcb.replace("${KIPRJMOD}", resolved.parent.as_posix()),
                encoding="utf-8",
            )

        cmd_args = [
            "pcb",
            "render",
            "--output",
            str(png_path),
            "--width",
            str(width),
            "--height",
            str(height),
            "--quality",
            "high",
            "--use-board-stackup-colors",
            "--background",
            background,
            "--zoom",
            f"{zoom:.2f}",
            "--light-top",
            lighting.top,
            "--light-bottom",
            lighting.bottom,
            "--light-side",
            lighting.side,
            "--light-camera",
            lighting.camera,
            "--light-side-elevation",
            lighting.side_elevation,
        ]
        if perspective:
            cmd_args.append("--perspective")
        if floor:
            cmd_args.append("--floor")
        if eff_side:
            cmd_args.extend(["--side", eff_side])
        if eff_rotate:
            cmd_args.extend(["--rotate", eff_rotate])
        cmd_args.append(str(staged_pcb))

        proc = run_kicad_cli(cmd_args, kicad_cli=kicad_cli, timeout=240, cwd=stage_dir)
        if proc.returncode != 0 or not png_path.is_file():
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"kicad-cli pcb render failed (exit {proc.returncode}): {err}")

    with Image.open(png_path) as im:
        out_w, out_h = im.size

    return {
        "file": str(resolved),
        "png_path": str(png_path),
        "preset": preset_key,
        "side": eff_side or side_key,
        "rotate": eff_rotate,
        "zoom": zoom,
        "width_px": out_w,
        "height_px": out_h,
        "size_bytes": png_path.stat().st_size,
    }


def _draw_boundary_card(ax: Any, card: dict[str, Any]) -> None:
    """Draw a 4-sided group-boundary card with ordered exit pins and unwrapped 1D footer."""
    from matplotlib.patches import FancyBboxPatch

    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    ax.axis("off")

    is_anchor = bool(card.get("is_anchor"))
    border_col = "#C92A2A" if is_anchor else "#1971C2"
    bg_col = "#FFFDFB" if is_anchor else "#FBFDFF"

    ax.add_patch(
        FancyBboxPatch(
            (0.15, 0.15), 9.7, 9.7,
            boxstyle="round,pad=0.12,rounding_size=0.35",
            facecolor=bg_col, edgecolor=border_col, linewidth=1.8,
        )
    )
    ax.add_patch(
        FancyBboxPatch(
            (0.22, 8.55), 9.56, 1.22,
            boxstyle="round,pad=0.05,rounding_size=0.25",
            facecolor=border_col, edgecolor="none",
        )
    )

    badge = "ANCHOR IC" if is_anchor else f"{card['exit_count']} EXIT(S)"
    ax.text(0.45, 9.35, card["title"][:34], color="white", fontsize=9.2, fontweight="bold", va="center", ha="left")
    ax.text(9.55, 9.35, badge, color="#FFF3BF" if is_anchor else "#E7F5FF", fontsize=7.4, fontweight="bold", va="center", ha="right")
    ax.text(0.45, 8.82, card["subtitle"][:52], color="#F1F3F5", fontsize=7.0, va="center", ha="left")

    bx0, by0, bw, bh = 2.65, 3.45, 4.70, 3.75
    bx1, by1 = bx0 + bw, by0 + bh
    ax.add_patch(
        FancyBboxPatch(
            (bx0, by0), bw, bh,
            boxstyle="round,pad=0.04,rounding_size=0.2",
            facecolor="#F8F9FA", edgecolor="#343A40", linewidth=1.4,
        )
    )
    ax.text(
        0.5 * (bx0 + bx1), 0.5 * (by0 + by1) + 0.25,
        card["short_tag"][:16], color="#212529", fontsize=10.5, fontweight="bold", ha="center", va="center",
    )
    ax.text(
        0.5 * (bx0 + bx1), 0.5 * (by0 + by1) - 0.35,
        f"{card['exit_count']} signal(s)", color="#495057", fontsize=7.5, ha="center", va="center",
    )

    seq = card["sequence"]
    idx_map = {(e["net"], e["pad"], e["edge"]): i for i, e in enumerate(seq, 1)}

    def draw_pin_chip(px: float, py: float, tx: float, ty: float, ha: str, va: str, idx_num: int, ex: dict[str, Any], vertical: bool = False) -> None:
        role = _classify_signal_role(ex["net"])
        fg, bg = _ROLE_COLORS.get(role, ("#495057", "#F1F3F5"))
        ax.plot([px, tx], [py, ty], color=fg, lw=1.2, zorder=3)
        ax.scatter([px], [py], s=40, facecolor=fg, edgecolor="white", linewidth=0.8, zorder=5)
        ax.text(px, py, str(idx_num), color="white", fontsize=5.5, fontweight="bold", ha="center", va="center", zorder=6)

        lbl = _short_net(ex["net"])
        if len(lbl) > 16:
            lbl = lbl[:15] + "…"
        if vertical:
            ax.text(
                tx, ty, lbl, fontsize=5.8, fontweight="bold", color=fg,
                ha=ha, va=va, rotation=38 if va == "top" else 35,
                bbox=dict(boxstyle="round,pad=0.13", facecolor=bg, edgecolor=fg, lw=0.75),
                zorder=7,
            )
        else:
            ax.text(
                tx, ty, f"{lbl} [{ex['pad']}]", fontsize=5.6, fontweight="bold", color=fg,
                ha=ha, va=va,
                bbox=dict(boxstyle="round,pad=0.13", facecolor=bg, edgecolor=fg, lw=0.75),
                zorder=7,
            )

    edges = card["edges"]
    # N (Top, L -> R)
    top_ex = edges.get("N", [])[:10]
    for i, ex in enumerate(top_ex):
        n = len(top_ex)
        frac = 0.5 if n == 1 else (0.14 + 0.72 * i / (n - 1))
        px, py = bx0 + frac * bw, by1
        idx_num = idx_map.get((ex["net"], ex["pad"], "N"), i + 1)
        draw_pin_chip(px, py, px, py + 0.38, "left" if n >= 4 else "center", "bottom", idx_num, ex, vertical=(n >= 4))

    # S (Bottom, CW is R -> L, display spatially L -> R along bottom)
    bot_ex = list(reversed(edges.get("S", [])[:10]))
    for i, ex in enumerate(bot_ex):
        n = len(bot_ex)
        frac = 0.5 if n == 1 else (0.14 + 0.72 * i / (n - 1))
        px, py = bx0 + frac * bw, by0
        idx_num = idx_map.get((ex["net"], ex["pad"], "S"), i + 1)
        if n >= 4:
            draw_pin_chip(px, py, px, py - 0.32, "right", "top", idx_num, ex, vertical=True)
        else:
            y_off = 0.42 if (i % 2 == 0 or n <= 2) else 0.82
            draw_pin_chip(px, py, px, py - y_off, "center", "top", idx_num, ex, vertical=False)

    # E (Right, T -> B)
    right_ex = edges.get("E", [])[:10]
    for i, ex in enumerate(right_ex):
        n = len(right_ex)
        frac = 0.5 if n == 1 else (0.86 - 0.72 * i / (n - 1))
        px, py = bx1, by0 + frac * bh
        idx_num = idx_map.get((ex["net"], ex["pad"], "E"), i + 1)
        draw_pin_chip(px, py, px + 0.22, py, "left", "center", idx_num, ex, vertical=False)

    # W (Left, CW is B -> T, display spatially T -> B)
    left_ex = list(reversed(edges.get("W", [])[:10]))
    for i, ex in enumerate(left_ex):
        n = len(left_ex)
        frac = 0.5 if n == 1 else (0.86 - 0.72 * i / (n - 1))
        px, py = bx0, by0 + frac * bh
        idx_num = idx_map.get((ex["net"], ex["pad"], "W"), i + 1)
        draw_pin_chip(px, py, px - 0.22, py, "right", "center", idx_num, ex, vertical=False)

    # Footer unwrapped 1D CW sequence
    ax.add_patch(
        FancyBboxPatch(
            (0.30, 0.30), 9.40, 1.42,
            boxstyle="round,pad=0.06,rounding_size=0.18",
            facecolor="#F1F3F5", edgecolor="#CED4DA", linewidth=0.9,
        )
    )
    ax.text(0.48, 1.44, "Unwrapped 1D CW sequence (N → E → S → W):", color="#495057", fontsize=6.6, fontweight="bold", va="center", ha="left")
    seq_items = [f"{i}:{_short_net(e['net'])}" for i, e in enumerate(seq[:16], 1)]
    if len(seq) > 16:
        seq_items.append(f"…(+{len(seq) - 16})")
    seq_txt = " → ".join(seq_items)
    if len(seq_txt) > 62:
        mid = (len(seq_items) + 1) // 2
        l1 = " → ".join(seq_items[:mid]) + " →"
        l2 = " → ".join(seq_items[mid:])
        ax.text(0.48, 1.00, l1[:78], color="#212529", fontsize=6.2, family="monospace", va="center", ha="left")
        ax.text(0.48, 0.58, l2[:78], color="#212529", fontsize=6.2, family="monospace", va="center", ha="left")
    else:
        ax.text(0.48, 0.84, seq_txt, color="#212529", fontsize=6.5, family="monospace", va="center", ha="left")


def render_group_boundaries_png(
    pcb_path: str,
    anchor_ref: str = "U1",
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a 4-sided group-boundary card & unwrapped CW exit sequence PNG for any KiCad board.

    Strictly read-only; calls `extract_group_boundaries()` and renders the anchor IC card
    plus one card per connected `PCB_GROUP`.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    resolved = resolve_pcb_path(pcb_path)
    bnd = extract_group_boundaries(str(resolved), anchor_ref=anchor_ref, exclude_power=True)
    grp_meta_all = list_groups(str(resolved))
    meta_by_idx = {g["index"]: g for g in grp_meta_all.get("groups", [])}

    cards: list[dict[str, Any]] = []

    # 1. Anchor card
    anc = bnd["anchor"]
    abb = anc.get("bbox_mm") or [0, 0, 0, 0]
    aw, ah = abs(abb[2] - abb[0]), abs(abb[3] - abb[1])
    anc_seq = [
        {"net": e["net"], "pad": e["pad"], "edge": e["edge"]}
        for e in anc.get("unwrapped_sequence", [])
    ]
    anc_edges = {
        side: [{"net": e["net"], "pad": e["pad"], "edge": side} for e in anc.get("edges", {}).get(side, [])]
        for side in ("N", "E", "S", "W")
    }
    cards.append(
        {
            "is_anchor": True,
            "title": f"Anchor: {anc['ref']} ({anc.get('value') or ''})",
            "subtitle": f"Size: {aw:.1f}×{ah:.1f} mm  |  {anc['signal_net_count']} signal net(s)",
            "short_tag": anc["ref"],
            "exit_count": len(anc_seq),
            "edges": anc_edges,
            "sequence": anc_seq,
        }
    )

    # 2. Connected group cards
    for g in bnd.get("groups", []):
        gidx = g["group_index"]
        gm = meta_by_idx.get(gidx, {})
        gbb = g.get("bbox_mm") or [0, 0, 0, 0]
        gw, gh = abs(gbb[2] - gbb[0]), abs(gbb[3] - gbb[1])
        main_str = ", ".join(
            f"{c['ref']}({c['value'][:12]})" for c in gm.get("main_components", [])[:2]
        ) or g["label"]
        seq = [
            {"net": e["net"], "pad": e["exit_pad"], "edge": e["edge"]}
            for e in g.get("unwrapped_sequence", [])
        ]
        edges = {
            side: [{"net": e["net"], "pad": e["exit_pad"], "edge": side} for e in g.get("edges", {}).get(side, [])]
            for side in ("N", "E", "S", "W")
        }
        cards.append(
            {
                "is_anchor": False,
                "title": g["label"],
                "subtitle": f"{main_str}  |  {gw:.1f}×{gh:.1f} mm",
                "short_tag": g.get("group_name") or f"G{gidx}",
                "exit_count": len(seq),
                "edges": edges,
                "sequence": seq,
            }
        )

    n_cards = len(cards)
    ncols = min(4, max(1, n_cards))
    nrows = max(1, math.ceil(n_cards / ncols))

    fig, axes = plt.subplots(nrows, ncols, figsize=(5.8 * ncols, 5.4 * nrows + 1.2), dpi=160, squeeze=False)
    fig.patch.set_facecolor("#FFFFFF")
    fig.suptitle(
        f"{resolved.stem} — PCB Group Boundary Overview (Anchor: {anc['ref']})",
        fontsize=15, fontweight="bold", color="#1A1A1A", y=0.985,
    )

    for idx in range(nrows * ncols):
        r, c = divmod(idx, ncols)
        ax = axes[r][c]
        if idx < n_cards:
            _draw_boundary_card(ax, cards[idx])
        else:
            ax.axis("off")

    # Color role legend along bottom
    legend_items = list(_ROLE_COLORS.items())
    n_leg = len(legend_items)
    for idx_l, (role, (fg, bg)) in enumerate(legend_items):
        lx = 0.03 + idx_l * (0.94 / n_leg)
        fig.text(
            lx, 0.015, f" {role} ", fontsize=7.2, fontweight="bold", color=fg, va="center", ha="left",
            bbox=dict(boxstyle="round,pad=0.18", facecolor=bg, edgecolor=fg, lw=0.9),
        )

    plt.subplots_adjust(left=0.02, right=0.98, top=0.935, bottom=0.045, wspace=0.06, hspace=0.08)

    scratch = get_scratch_dir("boundaries")
    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        png_path = scratch / f"boundaries_{resolved.stem}_{anc['ref']}_{uuid.uuid4().hex[:6]}.png"

    fig.savefig(str(png_path), dpi=160)
    plt.close(fig)

    with Image.open(png_path) as im:
        out_w, out_h = im.size

    return {
        "file": str(resolved),
        "anchor_ref": anc["ref"],
        "png_path": str(png_path),
        "connected_group_count": bnd["connected_group_count"],
        "card_count": n_cards,
        "width_px": out_w,
        "height_px": out_h,
    }

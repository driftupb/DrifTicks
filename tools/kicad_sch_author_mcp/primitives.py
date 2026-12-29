"""Enhanced KiCad 10 schematic authoring primitives built on top of `tools/kicad/compact_sch.py`.

Adds Rev 1.1 production-grade primitives:
- Native vector tables (`add_table`) with header fills, auto-sized columns, and crisp grid lines
- Titled functional section frames (`add_section_frame`)
- Hierarchical `(sheet ...)` blocks with typed `(pin ...)` ports (`sheet_block_with_pins`)
- Native vector block/flowchart diagram primitives (`add_diagram_box`, `add_arrow`)
- Reusable sheet branding template (`apply_template`)
- Lock-safe `.kicad_pro` `net_settings` writer (`set_netclasses`)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from tools.kicad.compact_sch import CompactSchBuilder, fmt, q, uid

PAPER_DIMS: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
}

# Standard KiCad 10 sheet-pin orientation angles:
# left edge -> 180 (pin points left), right edge -> 0, top edge -> 90, bottom edge -> 270
_EDGE_ROT = {"left": 180, "right": 0, "top": 90, "bottom": 270}
_EDGE_JUST = {"left": "left", "right": "right", "top": "left", "bottom": "left"}


def snap_grid(val: float, grid: float = 1.27) -> float:
    return round(round(val / grid) * grid, 4)


class EnhancedSchBuilder(CompactSchBuilder):
    """Extends `CompactSchBuilder` with tables, section frames, hierarchical sheet pins, and diagrams."""

    def add_section_frame(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        subtitle: str = "",
        border_rgb: tuple[int, int, int] = (140, 150, 160),
        fill_rgb: tuple[int, int, int] | None = None,
        header_fill_rgb: tuple[int, int, int] | None = None,
        title_rgb: tuple[int, int, int] = (32, 52, 68),
        title_size: float = 1.8,
        stroke_w: float = 0.25,
    ) -> dict[str, float]:
        """Draw a clean titled functional zone frame (like DrifTicks Rev 1.1 power/BNC/MCU zones)."""
        fill_rgba = (*fill_rgb, 1.0) if fill_rgb is not None else None
        self.rect(x, y, x + w, y + h, stroke_w=stroke_w, stroke_rgb=border_rgb, fill_rgba=fill_rgba)
        header_h = 6.35 if not subtitle else 9.525
        if header_fill_rgb is not None:
            self.rect(x, y, x + w, y + header_h, stroke_w=stroke_w, stroke_rgb=border_rgb, fill_rgba=(*header_fill_rgb, 1.0))
        else:
            self.polyline([(x, y + header_h), (x + w, y + header_h)], stroke_w=0.18, stroke_rgb=border_rgb)
        self.text_ex(title, x + 2.54, y + 3.175, size=title_size, bold=True, rgb=title_rgb, justify="left")
        if subtitle:
            self.text_ex(subtitle, x + 2.54, y + 6.985, size=1.1, bold=False, rgb=(95, 105, 115), justify="left")
        return {"x": x, "y": y, "w": w, "h": h, "content_y": round(y + header_h, 4)}

    def add_table(
        self,
        x: float,
        y: float,
        headers: list[str],
        rows: list[list[str]],
        col_widths: list[float] | None = None,
        title: str = "",
        row_h: float = 5.08,
        header_h: float = 5.715,
        font_size: float = 1.15,
        header_rgb: tuple[int, int, int] = (238, 242, 246),
        stripe_rgb: tuple[int, int, int] = (250, 251, 252),
        border_rgb: tuple[int, int, int] = (150, 160, 170),
        text_rgb: tuple[int, int, int] = (25, 32, 40),
    ) -> dict[str, float]:
        """Draw a crisp KiCad 10 vector table with auto-sized columns, header row, and row dividers."""
        ncols = len(headers)
        if ncols == 0:
            raise ValueError("add_table requires at least one column header")
        if col_widths is None:
            col_widths = []
            for ci in range(ncols):
                max_len = max([len(str(headers[ci]))] + [len(str(r[ci])) if ci < len(r) else 0 for r in rows])
                col_widths.append(round(max(15.24, max_len * font_size * 0.95 + 5.08), 4))
        total_w = round(sum(col_widths), 4)
        cy = y
        if title:
            self.text_ex(title, x, cy - 2.0, size=1.5, bold=True, rgb=(32, 52, 68), justify="left")

        total_h = round(header_h + len(rows) * row_h, 4)
        # Outer box
        self.rect(x, cy, x + total_w, cy + total_h, stroke_w=0.25, stroke_rgb=border_rgb, fill_rgba=(255, 255, 255, 1.0))
        # Header fill
        self.rect(x, cy, x + total_w, cy + header_h, stroke_w=0.25, stroke_rgb=border_rgb, fill_rgba=(*header_rgb, 1.0))
        # Header text
        cx = x
        for ci, h_txt in enumerate(headers):
            self.text_ex(str(h_txt), cx + 1.905, cy + header_h * 0.5, size=font_size, bold=True, rgb=text_rgb, justify="left")
            cx += col_widths[ci]

        # Data rows
        ry = cy + header_h
        for ri, row in enumerate(rows):
            if ri % 2 == 1:
                self.rect(x, ry, x + total_w, ry + row_h, stroke_w=0.0, stroke_rgb=border_rgb, fill_rgba=(*stripe_rgb, 1.0))
            if ri > 0:
                self.polyline([(x, ry), (x + total_w, ry)], stroke_w=0.15, stroke_rgb=(205, 212, 218))
            cx = x
            for ci in range(ncols):
                cell = str(row[ci]) if ci < len(row) else ""
                self.text_ex(cell, cx + 1.905, ry + row_h * 0.5, size=font_size, bold=False, rgb=text_rgb, justify="left")
                cx += col_widths[ci]
            ry += row_h

        # Vertical column separators
        cx = x
        for cw in col_widths[:-1]:
            cx += cw
            self.polyline([(cx, cy), (cx, cy + total_h)], stroke_w=0.15, stroke_rgb=(205, 212, 218))

        return {"x": x, "y": y, "w": total_w, "h": total_h}

    def add_diagram_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        lines: list[str] | None = None,
        border_rgb: tuple[int, int, int] = (40, 90, 140),
        fill_rgb: tuple[int, int, int] = (244, 248, 252),
        title_rgb: tuple[int, int, int] | None = None,
        title_size: float = 1.8,
        body_size: float = 1.2,
    ) -> dict[str, Any]:
        """Draw a crisp native vector block-diagram box and return anchor points on all 4 edges."""
        self.rect(x, y, x + w, y + h, stroke_w=0.35, stroke_rgb=border_rgb, fill_rgba=(*fill_rgb, 1.0))
        t_col = title_rgb or border_rgb
        self.text_ex(title, x + 2.54, y + 3.81, size=title_size, bold=True, rgb=t_col, justify="left")
        for idx, line in enumerate(lines or []):
            self.text_ex(line, x + 2.54, y + 7.62 + idx * 3.175, size=body_size, rgb=(45, 52, 60), justify="left")
        return {
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "left": (round(x, 4), round(y + h / 2.0, 4)),
            "right": (round(x + w, 4), round(y + h / 2.0, 4)),
            "top": (round(x + w / 2.0, 4), round(y, 4)),
            "bottom": (round(x + w / 2.0, 4), round(y + h, 4)),
        }

    def add_arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str = "",
        color_rgb: tuple[int, int, int] = (55, 75, 95),
        stroke_w: float = 0.35,
        head_len: float = 2.0,
        bidirectional: bool = False,
    ) -> None:
        """Draw a native vector arrow (orthogonal or angled) with optional label."""
        self.polyline([(x1, y1), (x2, y2)], stroke_w=stroke_w, stroke_rgb=color_rgb)
        ang = math.atan2(y2 - y1, x2 - x1)
        spread = math.radians(26.0)

        def _head(tip_x: float, tip_y: float, back_ang: float) -> None:
            p1 = (round(tip_x + head_len * math.cos(back_ang + spread), 4), round(tip_y + head_len * math.sin(back_ang + spread), 4))
            p2 = (round(tip_x + head_len * math.cos(back_ang - spread), 4), round(tip_y + head_len * math.sin(back_ang - spread), 4))
            self.polyline([p1, (tip_x, tip_y), p2], stroke_w=stroke_w, stroke_rgb=color_rgb)

        _head(x2, y2, ang + math.pi)
        if bidirectional:
            _head(x1, y1, ang)
        if label:
            mx, my = round((x1 + x2) / 2.0, 4), round((y1 + y2) / 2.0 - 1.905, 4)
            self.text_ex(label, mx, my, size=1.15, bold=True, rgb=color_rgb, justify="center")

    def sheet_block_with_pins(
        self,
        name: str,
        filename: str,
        x: float,
        y: float,
        w: float,
        h: float,
        page_num: str,
        sheet_uuid: str,
        pins: list[dict[str, Any]] | None = None,
        fill_rgb: tuple[int, int, int] = (244, 248, 252),
        border_rgb: tuple[int, int, int] = (60, 100, 140),
        parent_path: str | None = None,
    ) -> dict[str, tuple[float, float]]:
        """Place a KiCad 10 hierarchical `(sheet ...)` block with real typed `(pin ...)` ports.

        Each item in `pins` is:
            {"name": "I2C_SCL", "shape": "bidirectional", "edge": "right", "offset": 5.08}
        Returns `{pin_name: (abs_x, abs_y)}` snapped to 1.27 mm grid so callers can wire directly to them.
        """
        x = snap_grid(x)
        y = snap_grid(y)
        w = snap_grid(w)
        h = snap_grid(h)
        ppath = parent_path or self.instance_path or f"/{self.root_uuid}"

        pin_lines: list[str] = []
        pin_coords: dict[str, tuple[float, float]] = {}
        for p in pins or []:
            pname = str(p["name"])
            shape = str(p.get("shape", "bidirectional"))
            edge = str(p.get("edge", "right")).lower()
            offset = snap_grid(float(p.get("offset", 5.08)))
            if edge == "left":
                px, py = x, snap_grid(y + offset)
            elif edge == "right":
                px, py = round(x + w, 4), snap_grid(y + offset)
            elif edge == "top":
                px, py = snap_grid(x + offset), y
            elif edge == "bottom":
                px, py = snap_grid(x + offset), round(y + h, 4)
            else:
                raise ValueError(f"Unsupported sheet pin edge: {edge}")
            rot = _EDGE_ROT[edge]
            just = _EDGE_JUST[edge]
            pin_coords[pname] = (px, py)
            pin_lines.append(
                f'\t\t(pin {q(pname)} {shape} (at {fmt(px)} {fmt(py)} {rot})\n'
                f'\t\t\t(effects (font (size 1.27 1.27)) (justify {just}))\n'
                f'\t\t\t(uuid "{uid()}")\n'
                f'\t\t)'
            )

        pins_block = ("\n" + "\n".join(pin_lines)) if pin_lines else ""
        self.elements.append(
            f'\t(sheet (at {fmt(x)} {fmt(y)}) (size {fmt(w)} {fmt(h)})\n'
            f'\t\t(fields_autoplaced yes)\n'
            f'\t\t(stroke (width 0.35) (type solid) (color {border_rgb[0]} {border_rgb[1]} {border_rgb[2]} 1))\n'
            f'\t\t(fill (color {fill_rgb[0]} {fill_rgb[1]} {fill_rgb[2]} 1))\n'
            f'\t\t(uuid "{sheet_uuid}")\n'
            f'\t\t(property "Sheetname" {q(name)} (at {fmt(x)} {fmt(y - 1.27)} 0)\n'
            f'\t\t\t(effects (font (size 1.65 1.65) (bold yes) (color {border_rgb[0]} {border_rgb[1]} {border_rgb[2]} 1)) (justify left bottom))\n'
            f'\t\t)\n'
            f'\t\t(property "Sheetfile" {q(filename)} (at {fmt(x)} {fmt(y + h + 1.27)} 0)\n'
            f'\t\t\t(effects (font (size 1.0 1.0) (color 85 95 105 1)) (justify left top))\n'
            f'\t\t){pins_block}\n'
            f'\t\t(instances (project {q(self.project_name)} (path {q(ppath)} (page {q(str(page_num))}))))\n'
            f'\t)'
        )
        return pin_coords

    def apply_template(
        self,
        title: str,
        page_num: int,
        paper: str = "A3",
        accent_rgb: tuple[int, int, int] = (204, 255, 0),
        logos: list[dict[str, Any]] | None = None,
    ) -> None:
        """Apply consistent Rev 1.1 page frame, accent header, and optional footer logos."""
        self.page_frame(title, page_num, paper=paper)
        for logo in logos or []:
            path = Path(logo["path"])
            if path.is_file():
                self.image(path, float(logo["x"]), float(logo["y"]), scale=float(logo.get("scale", 0.25)))


def set_netclasses(
    pro_path: Path,
    classes: list[dict[str, Any]],
    patterns: list[dict[str, str]],
    check_lock: bool = True,
) -> dict[str, Any]:
    """Safely update `.kicad_pro` `net_settings` (`classes` & `netclass_patterns`).

    Refuses to write if a KiCad `.lck` file is present next to `pro_path` (when `check_lock=True`).
    """
    pro_path = Path(pro_path).resolve()
    if check_lock:
        lock_file = pro_path.parent / f"~{pro_path.name}.lck"
        if lock_file.exists():
            raise RuntimeError(
                f"KiCad lock file detected ({lock_file.name}). Close KiCad GUI before modifying {pro_path.name}."
            )

    if pro_path.is_file():
        data = json.loads(pro_path.read_text(encoding="utf-8"))
    else:
        data = {"meta": {"filename": pro_path.name, "version": 1}}

    ns = data.setdefault("net_settings", {})
    existing_classes = {c.get("name"): c for c in ns.get("classes", []) if isinstance(c, dict) and c.get("name")}
    if "Default" not in existing_classes:
        existing_classes["Default"] = {
            "name": "Default",
            "bus_width": 12,
            "clearance": 0.2,
            "diff_pair_gap": 0.25,
            "diff_pair_via_gap": 0.25,
            "diff_pair_width": 0.2,
            "line_style": 0,
            "microvia_diameter": 0.3,
            "microvia_drill": 0.1,
            "pcb_color": "rgba(0, 0, 0, 0.000)",
            "schematic_color": "rgba(0, 0, 0, 0.000)",
            "track_width": 0.25,
            "via_diameter": 0.6,
            "via_drill": 0.3,
            "wire_width": 6,
        }

    for cls in classes:
        name = str(cls["name"])
        base = dict(existing_classes.get(name, existing_classes["Default"]))
        base.update(cls)
        base["name"] = name
        existing_classes[name] = base

    ns["classes"] = list(existing_classes.values())
    ns["netclass_patterns"] = [
        {"netclass": str(p["netclass"]), "pattern": str(p["pattern"])}
        for p in patterns
    ]
    pro_path.parent.mkdir(parents=True, exist_ok=True)
    pro_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {
        "pro_path": str(pro_path),
        "class_count": len(ns["classes"]),
        "pattern_count": len(ns["netclass_patterns"]),
        "classes": [c["name"] for c in ns["classes"]],
    }

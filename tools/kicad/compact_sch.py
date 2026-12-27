"""Reusable compact KiCad 10 schematic layout engine & quality auditor.

Key layout principles encoded:
1. Pin-order co-design: custom IC pins ordered monotonically with external blocks (0 crossings).
2. Relative pin-abutment placement (`place_by_pin`): place components by exact pin contact or
   fixed small grid gaps instead of arbitrary absolute coordinates.
3. Parallel decoupling bank packing (`pack_decoupling_bank`): 6.35 mm pitch beside power pins.
4. Crossing-free vertical channel routing (`route_channel`): assigns X-lanes by Y-order.
5. Automated layout quality audit (`audit_schematic`): measures bbox area, total wire length,
   non-junction wire crossings, ERC violations, and BOM/package constraints.
"""
from __future__ import annotations

import copy
import base64
import json
import math
import re
import subprocess
import sys
import uuid
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.kicad_common.kicad_env import (
    DEFAULT_KICAD_ROOT,
    find_kicad_cli,
    find_kicad_share_dir,
    run_kicad_cli,
    stage_kicad_project,
)
from tools.kicad_common.sexp import children, dump, parse, quoted, value

KICAD_SYM_DEFAULT = find_kicad_share_dir("symbols", "KICAD10_SYMBOL_DIR")
KICAD_FP_DEFAULT = find_kicad_share_dir("footprints", "KICAD10_FOOTPRINT_DIR")
KICAD_CLI_DEFAULT = Path(find_kicad_cli() or str(DEFAULT_KICAD_ROOT / "bin" / "kicad-cli.exe"))


def fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


def uid() -> str:
    return str(uuid.uuid4())


def q(s: str) -> str:
    return quoted(s)


# ---------------------------------------------------------------------------
# Library symbol loader & flattener (resolves `extends` inheritance)
# ---------------------------------------------------------------------------
_LIB_CACHE: dict[Path, dict[str, list]] = {}


def load_lib(lib_path: Path) -> dict[str, list]:
    if lib_path not in _LIB_CACHE:
        tree = parse(lib_path.read_text(encoding="utf-8"))
        _LIB_CACHE[lib_path] = {value(s[1]): s for s in children(tree, "symbol")}
    return _LIB_CACHE[lib_path]


def clear_lib_cache() -> None:
    _LIB_CACHE.clear()


def extract_embedded_symbol(
    lib_name: str, sym_name: str, lib_path: Path
) -> tuple[list, dict[tuple[int, str], tuple[float, float]]]:
    syms = load_lib(lib_path)
    raw = copy.deepcopy(syms[sym_name])
    ext_nodes = children(raw, "extends")
    if ext_nodes:
        base_name = value(ext_nodes[0][1])
        base = copy.deepcopy(syms[base_name])
        raw_props = {value(p[1]): p for p in children(raw, "property")}
        merged = ["symbol", q(f"{lib_name}:{sym_name}")]
        for item in base[2:]:
            if not isinstance(item, list):
                continue
            tag = item[0]
            if tag == "property":
                pname = value(item[1])
                merged.append(raw_props.pop(pname, item))
            elif tag == "symbol":
                sub = copy.deepcopy(item)
                old_sub = value(sub[1])
                if old_sub.startswith(base_name + "_"):
                    sub[1] = q(sym_name + old_sub[len(base_name):])
                merged.append(sub)
            else:
                merged.append(item)
        for p in raw_props.values():
            merged.append(p)
        node = merged
    else:
        raw[1] = q(f"{lib_name}:{sym_name}")
        node = raw

    pin_map: dict[tuple[int, str], tuple[float, float]] = {}
    for sub in children(node, "symbol"):
        sub_name = value(sub[1])
        parts = sub_name.rsplit("_", 2)
        unit_idx = int(parts[1]) if len(parts) >= 3 and parts[1].isdigit() else 1
        for p in children(sub, "pin"):
            at = [float(x) for x in children(p, "at")[0][1:3]]
            num = value(children(p, "number")[0][1])
            pin_map[(unit_idx, num)] = (at[0], at[1])
    return node, pin_map


def sym_to_sch_delta(
    lx: float, ly: float, rot: int = 0, mirror: str | None = None
) -> tuple[float, float]:
    """Return (dx, dy) from symbol origin to pin in schematic (Y-down) coordinates."""
    x, y = lx, ly
    if mirror == "x":
        y = -y
    elif mirror == "y":
        x = -x
    r = rot % 360
    if r == 0:
        rx, ry = x, y
    elif r == 90:
        rx, ry = -y, x
    elif r == 180:
        rx, ry = -x, -y
    elif r == 270:
        rx, ry = y, -x
    else:
        rad = math.radians(r)
        rx = x * math.cos(rad) - y * math.sin(rad)
        ry = x * math.sin(rad) + y * math.cos(rad)
    return round(rx, 4), round(-ry, 4)


# ---------------------------------------------------------------------------
# Compact Schematic Builder
# ---------------------------------------------------------------------------
class CompactSchBuilder:
    def __init__(
        self,
        project_name: str,
        root_uuid: str,
        paper: str = "A4",
        title: str = "",
        rev: str = "1.0",
        company: str = "",
        date: str = "",
        comments: list[str] | None = None,
        kicad_sym_dir: Path = KICAD_SYM_DEFAULT,
        instance_path: str | None = None,
        page_num: str = "1",
    ):
        self.project_name = project_name
        self.root_uuid = root_uuid
        self.instance_path = instance_path or f"/{root_uuid}"
        self.page_num = page_num
        self.paper = paper
        self.title = title
        self.rev = rev
        self.company = company
        self.date = date
        self.comments = comments or []
        self.kicad_sym_dir = kicad_sym_dir
        self.lib_nodes: dict[str, list] = {}
        self.pin_maps: dict[str, dict[tuple[int, str], tuple[float, float]]] = {}
        self.elements: list[str] = []
        self.pwr_counter = 1

    def register(self, lib_name: str, sym_name: str, lib_path: Path | None = None) -> None:
        key = f"{lib_name}:{sym_name}"
        if key in self.lib_nodes:
            return
        lp = lib_path or (self.kicad_sym_dir / f"{lib_name}.kicad_sym")
        node, pmap = extract_embedded_symbol(lib_name, sym_name, lp)
        self.lib_nodes[key] = node
        self.pin_maps[key] = pmap

    def pin_delta(
        self, key: str, pin_num: str, rot: int = 0, mirror: str | None = None, unit: int = 1
    ) -> tuple[float, float]:
        pmap = self.pin_maps[key]
        if (unit, pin_num) in pmap:
            lx, ly = pmap[(unit, pin_num)]
        elif (0, pin_num) in pmap:
            lx, ly = pmap[(0, pin_num)]
        else:
            raise KeyError(f"Pin {pin_num} (unit {unit}) not in {key}")
        return sym_to_sch_delta(lx, ly, rot, mirror)

    def place(
        self,
        key: str,
        ref: str,
        val: str,
        x: float,
        y: float,
        rot: int = 0,
        mirror: str | None = None,
        unit: int = 1,
        footprint: str = "",
        mpn: str = "",
        datasheet: str = "",
        desc: str = "",
        ref_offset: tuple[float, float, str] = (2.54, -1.27, "left"),
        val_offset: tuple[float, float, str] = (2.54, 1.27, "left"),
        in_bom: bool = True,
        on_board: bool = True,
        dnp: bool = False,
        hide_ref: bool = False,
        hide_val: bool = False,
    ) -> dict[str, tuple[float, float]]:
        if dnp:
            in_bom = False
        rx, ry, rj = x + ref_offset[0], y + ref_offset[1], ref_offset[2]
        vx, vy, vj = x + val_offset[0], y + val_offset[1], val_offset[2]
        mirror_str = f"\n\t\t(mirror {mirror})" if mirror else ""

        def prop_block(
            name: str, pval: str, px: float, py: float, justify: str = "left", hide: bool = False, angle: int = 0
        ) -> str:
            h = "\n\t\t\t\t(hide yes)" if hide else ""
            j = f"\n\t\t\t\t(justify {justify})" if justify else ""
            return (
                f'\t\t(property {q(name)} {q(pval)}\n'
                f'\t\t\t(at {fmt(px)} {fmt(py)} {angle})\n'
                f'\t\t\t(effects\n'
                f'\t\t\t\t(font\n'
                f'\t\t\t\t\t(size 1.15 1.15)\n'
                f'\t\t\t\t){j}{h}\n'
                f'\t\t\t)\n'
                f'\t\t)'
            )

        p_ang = 90 if rot in (90, 270) else 0
        props = [
            prop_block("Reference", ref, rx, ry, rj, hide=hide_ref, angle=p_ang),
            prop_block("Value", val, vx, vy, vj, hide=hide_val, angle=p_ang),
            prop_block("Footprint", footprint, x, y, "left", hide=True),
            prop_block("Datasheet", datasheet, x, y, "left", hide=True),
            prop_block("Description", desc, x, y, "left", hide=True),
        ]
        if mpn:
            props.append(prop_block("MPN", mpn, x, y, "left", hide=True))

        pin_lines = []
        pin_coords: dict[str, tuple[float, float]] = {}
        for (u, pnum), (lx, ly) in self.pin_maps[key].items():
            if u == unit or u == 0:
                pin_lines.append(f'\t\t(pin {q(pnum)}\n\t\t\t(uuid "{uid()}")\n\t\t)')
                dx, dy = sym_to_sch_delta(lx, ly, rot, mirror)
                pin_coords[pnum] = (round(x + dx, 4), round(y + dy, 4))

        sym_sexp = (
            f'\t(symbol\n'
            f'\t\t(lib_id {q(key)})\n'
            f'\t\t(at {fmt(x)} {fmt(y)} {rot}){mirror_str}\n'
            f'\t\t(unit {unit})\n'
            f'\t\t(exclude_from_sim no)\n'
            f'\t\t(in_bom {"yes" if in_bom else "no"})\n'
            f'\t\t(on_board {"yes" if on_board else "no"})\n'
            f'\t\t(dnp {"yes" if dnp else "no"})\n'
            f'\t\t(fields_autoplaced no)\n'
            f'\t\t(uuid "{uid()}")\n'
            + "\n".join(props) + "\n"
            + "\n".join(pin_lines) + "\n"
            f'\t\t(instances\n'
            f'\t\t\t(project {q(self.project_name)}\n'
            f'\t\t\t\t(path {q(self.instance_path)}\n'
            f'\t\t\t\t\t(reference {q(ref)})\n'
            f'\t\t\t\t\t(unit {unit})\n'
            f'\t\t\t\t)\n'
            f'\t\t\t)\n'
            f'\t\t)\n'
            f'\t)'
        )
        self.elements.append(sym_sexp)
        return pin_coords

    def place_by_pin(
        self,
        key: str,
        ref: str,
        val: str,
        anchor_pin: str,
        target_xy: tuple[float, float],
        rot: int = 0,
        mirror: str | None = None,
        unit: int = 1,
        **kwargs,
    ) -> dict[str, tuple[float, float]]:
        """Place a component so that `anchor_pin` lands on `target_xy` (pin-abutment primitive)."""
        dx, dy = self.pin_delta(key, anchor_pin, rot=rot, mirror=mirror, unit=unit)
        sx = round(target_xy[0] - dx, 4)
        sy = round(target_xy[1] - dy, 4)
        return self.place(key, ref, val, sx, sy, rot=rot, mirror=mirror, unit=unit, **kwargs)

    def pack_decoupling_bank(
        self,
        caps: list[tuple[str, str, dict]],
        rail_y: float,
        start_x: float,
        pitch: float = 6.35,
        cap_drop: float = 6.35,
    ) -> list[dict[str, tuple[float, float]]]:
        """Pack N decoupling capacitors side-by-side at tight `pitch` sharing a single rail & GND."""
        placed = []
        xs = []
        for idx, (ref, val, meta) in enumerate(caps):
            cx = round(start_x + idx * pitch, 4)
            xs.append(cx)
            if idx == 0:
                off, voff = (-2.54, -1.27, "right"), (-2.54, 1.27, "right")
            elif idx == len(caps) - 1:
                off, voff = (2.54, -1.27, "left"), (2.54, 1.27, "left")
            else:
                # Middle caps: stack compact labels cleanly above the power rail
                off, voff = (0.0, -9.525, ""), (0.0, -7.62, "")
            p = self.place_by_pin(
                "Device:C", ref, val, "1", (cx, round(rail_y + 2.54, 4)),
                ref_offset=off, val_offset=voff, **meta
            )
            self.wire(cx, rail_y, p["1"][0], p["1"][1])
            placed.append(p)
        gnd_y = round(placed[0]["2"][1] + 1.27, 4)
        for p in placed:
            self.wire(p["2"][0], p["2"][1], p["2"][0], gnd_y)
        if len(xs) > 1:
            self.wire(xs[0], rail_y, xs[-1], rail_y)
            self.wire(xs[0], gnd_y, xs[-1], gnd_y)
            for cx in xs[1:-1]:
                self.junction(cx, rail_y)
                self.junction(cx, gnd_y)
        mid_x = xs[-1]
        self.power("GND", mid_x, gnd_y)
        return placed

    def gnd_on_pin(self, pin_xy: tuple[float, float], drop: float = 0.0) -> None:
        """Place GND directly on a pin (default drop=0) or at most one grid step below."""
        gx, gy = pin_xy[0], round(pin_xy[1] + drop, 4)
        if drop > 1e-4:
            self.wire(pin_xy[0], pin_xy[1], gx, gy)
        self.power("GND", gx, gy)

    def route_channel(
        self,
        connections: list[tuple[tuple[float, float], tuple[float, float], str | None, str]],
        channel_x_start: float,
        pitch: float = 5.08,
        direction: int = 1,
    ) -> None:
        """Route a vertical bundle of (src_xy, dst_xy, label, label_side) with monotone lane assignment."""
        for idx, (src, dst, lbl, lside) in enumerate(connections):
            if abs(src[1] - dst[1]) < 1e-3:
                self.wire(src[0], src[1], dst[0], dst[1])
                if lbl:
                    use_left = (lside in ("left", "src") and dst[0] >= src[0]) or (lside == "dst" and dst[0] < src[0])
                    lx = min(src[0], dst[0]) + 2.54 if use_left else max(src[0], dst[0]) - 2.54
                    self.label(lbl, lx, src[1], justify=("left bottom" if use_left else "right bottom"))
            else:
                lane_x = round(channel_x_start + direction * idx * pitch, 4)
                self.poly([src, (lane_x, src[1]), (lane_x, dst[1]), dst])
                if lbl:
                    if lside == "src":
                        self.label(lbl, src[0] + (2.54 if lane_x > src[0] else -2.54), src[1],
                                   justify=("left bottom" if lane_x > src[0] else "right bottom"))
                    else:
                        self.label(lbl, dst[0] + (-2.54 if lane_x < dst[0] else 2.54), dst[1],
                                   justify=("right bottom" if lane_x < dst[0] else "left bottom"))

    def power(self, name: str, x: float, y: float, rot: int = 0):
        key = f"power:{name}"
        ref = f"#PWR{self.pwr_counter:02d}"
        self.pwr_counter += 1
        vo = (0, 3.81, "") if name == "GND" else (0, -3.302, "")
        return self.place(
            key, ref, name, x, y, rot=rot,
            ref_offset=(0, 0, "left"), val_offset=vo,
            in_bom=False, on_board=False, hide_ref=True, hide_val=(name == "GND")
        )

    def pwr_flag(self, x: float, y: float, rot: int = 0):
        ref = f"#FLG{self.pwr_counter:02d}"
        self.pwr_counter += 1
        vo = (0, -2.54, "") if rot == 0 else (0, 2.54, "")
        return self.place(
            "power:PWR_FLAG", ref, "PWR_FLAG", x, y, rot=rot,
            ref_offset=(0, 0, "left"), val_offset=vo,
            in_bom=False, on_board=False, hide_ref=True, hide_val=True
        )

    def wire(self, x1: float, y1: float, x2: float, y2: float) -> None:
        if abs(x1 - x2) < 1e-4 and abs(y1 - y2) < 1e-4:
            return
        self.elements.append(
            f'\t(wire\n\t\t(pts\n\t\t\t(xy {fmt(x1)} {fmt(y1)}) (xy {fmt(x2)} {fmt(y2)})\n\t\t)\n'
            f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def poly(self, pts: list[tuple[float, float]]) -> None:
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self.wire(x1, y1, x2, y2)

    def junction(self, x: float, y: float) -> None:
        self.elements.append(
            f'\t(junction\n\t\t(at {fmt(x)} {fmt(y)})\n\t\t(diameter 0)\n'
            f'\t\t(color 0 0 0 0)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def no_connect(self, x: float, y: float) -> None:
        self.elements.append(f'\t(no_connect\n\t\t(at {fmt(x)} {fmt(y)})\n\t\t(uuid "{uid()}")\n\t)')

    def label(self, text: str, x: float, y: float, rot: int = 0, justify: str = "left bottom") -> None:
        self.elements.append(
            f'\t(label {q(text)}\n\t\t(at {fmt(x)} {fmt(y)} {rot})\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.15 1.15)\n\t\t\t)\n'
            f'\t\t\t(justify {justify})\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def heading(self, text: str, x: float, y: float, rgb: tuple[int, int, int] = (40, 80, 140)) -> None:
        r, g, b = rgb
        self.elements.append(
            f'\t(text {q(text)}\n\t\t(exclude_from_sim no)\n\t\t(at {fmt(x)} {fmt(y)} 0)\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.4 1.4)\n\t\t\t\t(bold yes)\n'
            f'\t\t\t\t(color {r} {g} {b} 1)\n\t\t\t)\n\t\t\t(justify left)\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def note(self, text: str, x: float, y: float, size: float = 1.0, rgb: tuple[int, int, int] = (30, 50, 95)) -> None:
        r, g, b = rgb
        self.elements.append(
            f'\t(text {q(text)}\n\t\t(exclude_from_sim no)\n\t\t(at {fmt(x)} {fmt(y)} 0)\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size {size} {size})\n\t\t\t\t(color {r} {g} {b} 1)\n'
            f'\t\t\t)\n\t\t\t(justify left top)\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def text_ex(
        self,
        text: str,
        x: float,
        y: float,
        size: float = 1.5,
        bold: bool = False,
        rgb: tuple[int, int, int] = (10, 10, 12),
        justify: str = "left",
        rot: int = 0,
    ) -> None:
        r, g, b = rgb
        b_str = "\n\t\t\t\t(bold yes)" if bold else ""
        j_str = f"\n\t\t\t(justify {justify})" if justify and justify != "center" else ""
        self.elements.append(
            f'\t(text {q(text)}\n\t\t(exclude_from_sim no)\n\t\t(at {fmt(x)} {fmt(y)} {rot})\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size {fmt(size)} {fmt(size)}){b_str}\n\t\t\t\t(color {r} {g} {b} 1)\n'
            f'\t\t\t){j_str}\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def rect(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        stroke_rgb: tuple[int, int, int] = (180, 180, 180),
        stroke_w: float = 0.35,
        stroke_type: str = "solid",
        fill_rgba: tuple[int, int, int, float] | None = None,
    ) -> None:
        r, g, b = stroke_rgb
        if fill_rgba is not None:
            fr, fg, fb, fa = fill_rgba
            fill_str = f'\t\t(fill\n\t\t\t(type color)\n\t\t\t(color {fr} {fg} {fb} {fa})\n\t\t)\n'
        else:
            fill_str = '\t\t(fill\n\t\t\t(type none)\n\t\t)\n'
        self.elements.append(
            f'\t(rectangle\n\t\t(start {fmt(x1)} {fmt(y1)})\n\t\t(end {fmt(x2)} {fmt(y2)})\n'
            f'\t\t(stroke\n\t\t\t(width {fmt(stroke_w)})\n\t\t\t(type {stroke_type})\n\t\t\t(color {r} {g} {b} 1)\n\t\t)\n'
            f'{fill_str}\t\t(uuid "{uid()}")\n\t)'
        )

    def polyline(
        self,
        pts: list[tuple[float, float]],
        stroke_rgb: tuple[int, int, int] = (71, 71, 73),
        stroke_w: float = 0.25,
        stroke_type: str = "solid",
    ) -> None:
        r, g, b = stroke_rgb
        pts_str = " ".join(f'(xy {fmt(x)} {fmt(y)})' for x, y in pts)
        self.elements.append(
            f'\t(polyline\n\t\t(pts {pts_str})\n'
            f'\t\t(stroke\n\t\t\t(width {fmt(stroke_w)})\n\t\t\t(type {stroke_type})\n\t\t\t(color {r} {g} {b} 1)\n\t\t)\n'
            f'\t\t(uuid "{uid()}")\n\t)'
        )

    def note_box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        kind: str,
        title: str,
        lines: list[str],
        size: float = 1.15,
        line_step: float = 2.6,
    ) -> None:
        """Amulet-style 5-color Design Note box + DRIFT Onyx/Chartreuse variant."""
        styles = {
            "info":     ((150, 150, 155), (250, 250, 250, 1.0), (50, 50, 55)),
            "debug":    ((230, 126,  34), (254, 249, 240, 1.0), (160, 75, 10)),
            "caution":  ((212, 172,  13), (254, 252, 235, 1.0), (130, 100, 0)),
            "critical": ((192,  57,  43), (253, 242, 242, 1.0), (165, 25, 25)),
            "layout":   (( 31,  97, 141), (240, 247, 252, 1.0), ( 20, 75, 120)),
            "drift":    (( 10,  10,  12), (247, 255, 214, 1.0), ( 10, 10,  12)),
        }
        stroke_rgb, fill_rgba, title_rgb = styles.get(kind, styles["info"])
        self.rect(x, y, round(x + w, 4), round(y + h, 4), stroke_rgb=stroke_rgb, stroke_w=0.6, fill_rgba=fill_rgba)
        self.text_ex(title, round(x + 2.0, 4), round(y + 2.6, 4), size=size + 0.1, bold=True, rgb=title_rgb, justify="left")
        for i, ln in enumerate(lines):
            self.text_ex(ln, round(x + 2.0, 4), round(y + 5.6 + i * line_step, 4), size=size, bold=False, rgb=(30, 30, 35), justify="left")

    def page_frame(self, title: str, page_num: int, paper: str = "A4") -> None:
        """Amulet/DRIFT sheet banner: centered title + Chartreuse accent bar + subtle frame."""
        w = 420.0 if paper == "A3" else 297.0
        h = 297.0 if paper == "A3" else 210.0
        cx = round(w / 2.0, 4)
        self.text_ex(f"[{page_num}] {title}", cx, 16.51, size=3.4 if paper == "A3" else 2.8, bold=True, rgb=(10, 10, 12), justify="center")
        bar_hw = 58.0 if paper == "A3" else 42.0
        self.rect(round(cx - bar_hw, 4), 19.6, round(cx + bar_hw, 4), 20.6, stroke_rgb=(204, 255, 0), stroke_w=0.1, fill_rgba=(204, 255, 0, 1.0))
        self.rect(15.24, 22.86, round(w - 15.24, 4), round(h - 43.18 if paper == "A4" else h - 38.10, 4), stroke_rgb=(200, 200, 205), stroke_w=0.35)

    def image(self, png_path: Path, x: float, y: float, scale: float = 1.0) -> None:
        b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
        chunks = [f'"{b64[i:i+76]}"' for i in range(0, len(b64), 76)]
        data_str = "\n\t\t\t".join(chunks)
        self.elements.append(
            f'\t(image\n\t\t(at {fmt(x)} {fmt(y)})\n\t\t(scale {fmt(scale)})\n\t\t(uuid "{uid()}")\n'
            f'\t\t(data\n\t\t\t{data_str}\n\t\t)\n\t)'
        )

    def hlabel(
        self,
        name: str,
        x: float,
        y: float,
        shape: str = "bidirectional",
        rot: int = 0,
        justify: str = "left",
    ) -> None:
        self.elements.append(
            f'\t(hierarchical_label {q(name)}\n\t\t(shape {shape})\n'
            f'\t\t(at {fmt(x)} {fmt(y)} {rot})\n\t\t(fields_autoplaced yes)\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n'
            f'\t\t\t(justify {justify})\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def glabel(
        self,
        name: str,
        x: float,
        y: float,
        shape: str = "bidirectional",
        rot: int = 0,
        justify: str = "left",
    ) -> None:
        self.elements.append(
            f'\t(global_label {q(name)}\n\t\t(shape {shape})\n'
            f'\t\t(at {fmt(x)} {fmt(y)} {rot})\n\t\t(fields_autoplaced yes)\n'
            f'\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n'
            f'\t\t\t(justify {justify})\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
        )

    def sheet_block(
        self,
        name: str,
        filename: str,
        x: float,
        y: float,
        w: float,
        h: float,
        fill_rgba: tuple[int, int, int, float],
        stroke_rgb: tuple[int, int, int],
        pins: list[tuple[str, str, str, float]],
        sheet_uuid: str,
        page_num: str,
    ) -> dict[str, tuple[float, float]]:
        """Place a KiCad 10 hierarchical (sheet ...) block.
        `pins` is a list of `(pin_name, shape, side, y_offset)` where `side` is 'L' or 'R'.
        Returns `{pin_name: (px, py)}` for wiring on the parent sheet!
        """
        sr, sg, sb = stroke_rgb
        fr, fg, fb, fa = fill_rgba
        pin_coords: dict[str, tuple[float, float]] = {}
        pin_blocks: list[str] = []
        for pname, pshape, side, dy in pins:
            px = x if side == "L" else round(x + w, 4)
            py = round(y + dy, 4)
            rot = 180 if side == "L" else 0
            just = "left" if side == "L" else "right"
            pin_coords[pname] = (px, py)
            pin_blocks.append(
                f'\t\t(pin {q(pname)} {pshape}\n'
                f'\t\t\t(at {fmt(px)} {fmt(py)} {rot})\n'
                f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.143 1.143)\n\t\t\t\t)\n'
                f'\t\t\t\t(justify {just})\n\t\t\t)\n\t\t\t(uuid "{uid()}")\n\t\t)'
            )
        pins_str = ("\n" + "\n".join(pin_blocks)) if pin_blocks else ""
        block = (
            f'\t(sheet\n\t\t(at {fmt(x)} {fmt(y)})\n\t\t(size {fmt(w)} {fmt(h)})\n'
            f'\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(dnp no)\n'
            f'\t\t(fields_autoplaced no)\n'
            f'\t\t(stroke\n\t\t\t(width 0.35)\n\t\t\t(type solid)\n\t\t\t(color {sr} {sg} {sb} 1)\n\t\t)\n'
            f'\t\t(fill\n\t\t\t(color {fr} {fg} {fb} {fa})\n\t\t)\n'
            f'\t\t(uuid "{sheet_uuid}")\n'
            f'\t\t(property "Sheetname" {q(name)}\n\t\t\t(at {fmt(x)} {fmt(round(y - 1.27, 4))} 0)\n'
            f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.4 1.4)\n\t\t\t\t\t(bold yes)\n\t\t\t\t\t(color {sr} {sg} {sb} 1)\n\t\t\t\t)\n'
            f'\t\t\t\t(justify left bottom)\n\t\t\t)\n\t\t)\n'
            f'\t\t(property "Sheetfile" {q(filename)}\n\t\t\t(at {fmt(x)} {fmt(round(y + h + 1.27, 4))} 0)\n'
            f'\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.0 1.0)\n\t\t\t\t\t(color 90 90 95 1)\n\t\t\t\t)\n'
            f'\t\t\t\t(justify left top)\n\t\t\t)\n\t\t){pins_str}\n'
            f'\t\t(instances\n\t\t\t(project {q(self.project_name)}\n'
            f'\t\t\t\t(path "/{self.root_uuid}"\n\t\t\t\t\t(page {q(page_num)})\n\t\t\t\t)\n'
            f'\t\t\t)\n\t\t)\n'
            f'\t)'
        )
        self.elements.append(block)
        return pin_coords

    def _split_wires_at_junctions(self) -> list[str]:
        """Split every horizontal/vertical wire at any (junction) strictly inside it
        so KiCad GUI and netlister always treat 4-way & T-junctions as connected endpoints."""
        jpts: list[tuple[float, float]] = []
        j_seen: set[tuple[float, float]] = set()
        for el in self.elements:
            if el.lstrip().startswith("(junction"):
                m = re.search(r"\(at\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)", el)
                if m:
                    pt = (round(float(m.group(1)), 4), round(float(m.group(2)), 4))
                    if pt not in j_seen:
                        j_seen.add(pt)
                        jpts.append(pt)

        out: list[str] = []
        w_seen: set[tuple[float, float, float, float]] = set()
        j_emitted: set[tuple[float, float]] = set()
        eps = 1e-3

        for el in self.elements:
            s = el.lstrip()
            if s.startswith("(junction"):
                m = re.search(r"\(at\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)", el)
                if m:
                    pt = (round(float(m.group(1)), 4), round(float(m.group(2)), 4))
                    if pt in j_emitted:
                        continue
                    j_emitted.add(pt)
                out.append(el)
            elif s.startswith("(wire"):
                pts = re.findall(r"\(xy\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\)", el)
                if len(pts) != 2:
                    out.append(el)
                    continue
                x1, y1 = round(float(pts[0][0]), 4), round(float(pts[0][1]), 4)
                x2, y2 = round(float(pts[1][0]), 4), round(float(pts[1][1]), 4)
                splits: list[tuple[float, float]] = [(x1, y1), (x2, y2)]
                if abs(y1 - y2) < eps:
                    xmin, xmax = min(x1, x2), max(x1, x2)
                    for jx, jy in jpts:
                        if abs(jy - y1) < eps and (xmin + eps < jx < xmax - eps):
                            splits.append((jx, y1))
                    splits = sorted(set(splits), key=lambda p: p[0])
                elif abs(x1 - x2) < eps:
                    ymin, ymax = min(y1, y2), max(y1, y2)
                    for jx, jy in jpts:
                        if abs(jx - x1) < eps and (ymin + eps < jy < ymax - eps):
                            splits.append((x1, jy))
                    splits = sorted(set(splits), key=lambda p: p[1])
                for a, b in zip(splits, splits[1:]):
                    if abs(a[0] - b[0]) < 1e-4 and abs(a[1] - b[1]) < 1e-4:
                        continue
                    key = (a[0], a[1], b[0], b[1]) if a < b else (b[0], b[1], a[0], a[1])
                    if key in w_seen:
                        continue
                    w_seen.add(key)
                    out.append(
                        f'\t(wire\n\t\t(pts\n\t\t\t(xy {fmt(a[0])} {fmt(a[1])}) (xy {fmt(b[0])} {fmt(b[1])})\n\t\t)\n'
                        f'\t\t(stroke\n\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n\t\t(uuid "{uid()}")\n\t)'
                    )
            else:
                out.append(el)
        return out

    def write(self, path: Path) -> None:
        lib_str = "\n".join(dump(node, level=2) for node in self.lib_nodes.values())
        elems_str = "\n".join(self._split_wires_at_junctions())
        cmt_lines = "\n".join(f'\t\t(comment {i+1} {q(c)})' for i, c in enumerate(self.comments))
        content = (
            f'(kicad_sch\n'
            f'\t(version 20260306)\n'
            f'\t(generator "eeschema")\n'
            f'\t(generator_version "10.0")\n'
            f'\t(uuid "{self.root_uuid}")\n'
            f'\t(paper {q(self.paper)})\n'
            f'\t(title_block\n'
            f'\t\t(title {q(self.title)})\n'
            f'\t\t(date {q(self.date)})\n'
            f'\t\t(rev {q(self.rev)})\n'
            f'\t\t(company {q(self.company)})\n'
            f'{cmt_lines}\n'
            f'\t)\n'
            f'\t(lib_symbols\n{lib_str}\n\t)\n'
            f'{elems_str}\n'
            f'\t(sheet_instances\n\t\t(path "/"\n\t\t\t(page {q(self.page_num)})\n\t\t)\n\t)\n'
            f'\t(embedded_fonts no)\n)\n'
        )
        path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Automated Layout Quality & Constraint Auditor
# ---------------------------------------------------------------------------
def _seg_cross(a, b, c, d):
    (x1, y1), (x2, y2) = a, b
    (x3, y3), (x4, y4) = c, d
    if abs(y1 - y2) < 1e-3 and abs(x3 - x4) < 1e-3:
        hx1, hx2 = min(x1, x2), max(x1, x2)
        vy1, vy2 = min(y3, y4), max(y3, y4)
        if (hx1 + 1e-3 < x3 < hx2 - 1e-3) and (vy1 + 1e-3 < y1 < vy2 - 1e-3):
            return (round(x3, 2), round(y1, 2))
    elif abs(x1 - x2) < 1e-3 and abs(y3 - y4) < 1e-3:
        return _seg_cross(c, d, a, b)
    return None


def _xform_pt(px: float, py: float, cx: float, cy: float, rot: int, mirror: str | None) -> tuple[float, float]:
    # Library Y-up -> schematic Y-down, matching CompactSchBuilder.place()
    x, y = px, py
    if mirror == "x":
        y = -y
    elif mirror == "y":
        x = -x
    rad = math.radians(rot)
    c, s = math.cos(rad), math.sin(rad)
    rx = x * c - y * s
    ry = x * s + y * c
    return (round(cx + rx, 4), round(cy - ry, 4))


def _lib_sym_graphics_bbox(lib_node) -> tuple[float, float, float, float] | None:
    """Return (xmin, ymin, xmax, ymax) in library coords of graphical shapes (excluding pin lines)."""
    gxs, gys = [], []
    for sub in children(lib_node, "symbol"):
        for rect in children(sub, "rectangle"):
            st = children(rect, "start")[0]; en = children(rect, "end")[0]
            gxs.extend([float(st[1]), float(en[1])]); gys.extend([float(st[2]), float(en[2])])
        for circ in children(sub, "circle"):
            ct = children(circ, "center")[0]; r = float(children(circ, "radius")[0][1])
            cx, cy = float(ct[1]), float(ct[2])
            gxs.extend([cx - r, cx + r]); gys.extend([cy - r, cy + r])
        for pl in children(sub, "polyline"):
            for xy in children(children(pl, "pts")[0], "xy"):
                gxs.append(float(xy[1])); gys.append(float(xy[2]))
        for arc in children(sub, "arc"):
            for tag in ("start", "mid", "end"):
                p = children(arc, tag)[0]
                gxs.append(float(p[1])); gys.append(float(p[2]))
    if not gxs:
        return None
    return (min(gxs), min(gys), max(gxs), max(gys))


def _seg_hits_box(x1, y1, x2, y2, bx1, by1, bx2, by2) -> bool:
    eps = 1e-3
    if abs(y1 - y2) < eps:
        if by1 <= y1 <= by2:
            return max(x1, x2) >= bx1 and min(x1, x2) <= bx2
    elif abs(x1 - x2) < eps:
        if bx1 <= x1 <= bx2:
            return max(y1, y2) >= by1 and min(y1, y2) <= by2
    return False


def audit_schematic(
    sch_path: Path,
    proj_fp_dir: Path | None = None,
    erc_json_out: Path | None = None,
    allowed_lga_refs: set[str] | None = None,
    netlist_out: Path | None = None,
) -> dict:
    tree = parse(sch_path.read_text(encoding="utf-8"))
    syms = children(tree, "symbol")
    wires = children(tree, "wire")
    juncs = children(tree, "junction")

    xs, ys = [], []
    seen_refs = {}
    constraint_violations = []
    allowed_lga = allowed_lga_refs or {"U1"}

    for s in syms:
        at = children(s, "at")[0]
        xs.append(float(at[1])); ys.append(float(at[2]))
        props = {value(p[1]): value(p[2]) for p in children(s, "property")}
        ref = props.get("Reference", "")
        if ref.startswith("#") or ref in seen_refs:
            continue
        seen_refs[ref] = props
        for k in ("Reference", "Value", "Footprint", "MPN", "Datasheet"):
            if not props.get(k) or props.get(k) == "~":
                constraint_violations.append(f"{ref}: missing {k}")
        fp = props.get("Footprint", "")
        if ":" in fp:
            flib, fname = fp.split(":", 1)
            fp_path = (proj_fp_dir / f"{fname}.kicad_mod") if (proj_fp_dir and flib == proj_fp_dir.stem) else (KICAD_FP_DEFAULT / f"{flib}.pretty" / f"{fname}.kicad_mod")
            if not fp_path.exists():
                constraint_violations.append(f"{ref}: footprint missing on disk: {fp}")
        val_str = props.get("Value", "").strip()
        is_zero_ohm = bool(re.match(r"^0R(\b|\s|$)", val_str, re.IGNORECASE))
        if re.search(r"\b(0201|01005|0603Metric)\b", fp):
            constraint_violations.append(f"{ref}: passive < 0402: {fp}")
        elif not is_zero_ohm and re.search(r"\b(0402|1005Metric)\b", fp):
            constraint_violations.append(f"{ref}: non-0R passive < 0603: {fp}")
        if ref not in allowed_lga and re.search(r"(BGA|LGA|DFN|QFN|WLCSP|CSP)", fp, re.IGNORECASE):
            constraint_violations.append(f"{ref}: prohibited package: {fp}")

    segs = []
    total_len = 0.0
    for w in wires:
        pts = children(children(w, "pts")[0], "xy")
        p1 = (float(pts[0][1]), float(pts[0][2]))
        p2 = (float(pts[1][1]), float(pts[1][2]))
        segs.append((p1, p2))
        total_len += math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        xs.extend([p1[0], p2[0]]); ys.extend([p1[1], p2[1]])

    jset = {(round(float(children(j, "at")[0][1]), 2), round(float(children(j, "at")[0][2]), 2)) for j in juncs}
    crossings = 0
    for i in range(len(segs)):
        for k in range(i + 1, len(segs)):
            pt = _seg_cross(segs[i][0], segs[i][1], segs[k][0], segs[k][1])
            if pt and pt not in jset:
                crossings += 1

    erc_errors, erc_warnings = -1, -1
    cli_exe = find_kicad_cli() or (str(KICAD_CLI_DEFAULT) if KICAD_CLI_DEFAULT.exists() else None)
    if erc_json_out is not None and cli_exe:
        with stage_kicad_project(sch_path, prefix="compact_erc_") as (staged_sch, stage_dir):
            run_kicad_cli(
                ["sch", "erc", "--format", "json", "--severity-all", "--output", str(erc_json_out), str(staged_sch)],
                kicad_cli=cli_exe,
                timeout=120,
                cwd=stage_dir,
            )
        if erc_json_out.exists():
            d = json.loads(erc_json_out.read_text(encoding="utf-8"))
            vs = [v for sh in d.get("sheets", []) for v in sh.get("violations", [])]
            erc_errors = sum(1 for v in vs if v.get("severity") == "error")
            erc_warnings = sum(1 for v in vs if v.get("severity") == "warning")

    # Check symbol-body / TP-circle / GND-triangle clearance against unrelated wires!
    lib_syms_node = children(tree, "lib_symbols")
    lib_map = {}
    if lib_syms_node:
        for ls in children(lib_syms_node[0], "symbol"):
            lib_map[value(ls[1])] = ls

    gnd_wire_collisions = 0
    symbol_wire_collisions = []
    for s in syms:
        lib_id = value(children(s, "lib_id")[0][1])
        at = children(s, "at")[0]
        cx, cy = float(at[1]), float(at[2])
        rot = int(float(at[3])) if len(at) > 3 else 0
        mir_nodes = children(s, "mirror")
        mirror = value(mir_nodes[0][1]) if mir_nodes else None
        props = {value(p[1]): value(p[2]) for p in children(s, "property")}
        ref = props.get("Reference", "")
        val = props.get("Value", "")

        # Gather all world pin positions for this symbol so wires connected to its own pins are allowed
        ls = lib_map.get(lib_id)
        if not ls:
            continue
        pin_pts = []
        for sub in children(ls, "symbol"):
            for p in children(sub, "pin"):
                pat = children(p, "at")[0]
                pin_pts.append(_xform_pt(float(pat[1]), float(pat[2]), cx, cy, rot, mirror))

        if val == "GND":
            for (x1, y1), (x2, y2) in segs:
                if (abs(x1 - cx) < 1e-3 and abs(y1 - cy) < 1e-3) or (abs(x2 - cx) < 1e-3 and abs(y2 - cy) < 1e-3):
                    continue
                if abs(y1 - y2) < 1e-3 and (cy + 0.05 <= y1 <= cy + 2.60):
                    if min(x1, x2) <= cx + 1.30 and max(x1, x2) >= cx - 1.30:
                        gnd_wire_collisions += 1
            continue

        if ref.startswith("#") and lib_id != "power:PWR_FLAG":
            continue

        gb = _lib_sym_graphics_bbox(ls)
        if not gb:
            continue
        corners = [
            _xform_pt(gb[0], gb[1], cx, cy, rot, mirror),
            _xform_pt(gb[0], gb[3], cx, cy, rot, mirror),
            _xform_pt(gb[2], gb[1], cx, cy, rot, mirror),
            _xform_pt(gb[2], gb[3], cx, cy, rot, mirror),
        ]
        bx1 = min(p[0] for p in corners) + 0.08
        bx2 = max(p[0] for p in corners) - 0.08
        by1 = min(p[1] for p in corners) + 0.08
        by2 = max(p[1] for p in corners) - 0.08
        if bx1 >= bx2 or by1 >= by2:
            continue

        for (x1, y1), (x2, y2) in segs:
            # Allow wires that terminate at one of this symbol's pins
            if any((abs(x1 - px) < 1e-2 and abs(y1 - py) < 1e-2) or (abs(x2 - px) < 1e-2 and abs(y2 - py) < 1e-2) for px, py in pin_pts):
                continue
            if _seg_hits_box(x1, y1, x2, y2, bx1, by1, bx2, by2):
                symbol_wire_collisions.append(f"{ref}({val}) hit by wire ({x1},{y1})->({x2},{y2})")

    # Check symbol-to-symbol graphic bounding box collisions (including GND triangles hitting IC bodies!)
    sym_boxes = []
    for s in syms:
        lib_id = value(children(s, "lib_id")[0][1])
        at = children(s, "at")[0]
        cx, cy = float(at[1]), float(at[2])
        rot = int(float(at[3])) if len(at) > 3 else 0
        mir_nodes = children(s, "mirror")
        mirror = value(mir_nodes[0][1]) if mir_nodes else None
        props = {value(p[1]): value(p[2]) for p in children(s, "property")}
        ref = props.get("Reference", "")
        val = props.get("Value", "")
        if val == "GND":
            sym_boxes.append((f"{ref}(GND)", cx - 1.20, cy + 1.20, cx + 1.20, cy + 2.50))
            continue
        if ref.startswith("#") and lib_id != "power:PWR_FLAG":
            continue
        ls = lib_map.get(lib_id)
        if not ls:
            continue
        gb = _lib_sym_graphics_bbox(ls)
        if not gb:
            continue
        corners = [
            _xform_pt(gb[0], gb[1], cx, cy, rot, mirror),
            _xform_pt(gb[0], gb[3], cx, cy, rot, mirror),
            _xform_pt(gb[2], gb[1], cx, cy, rot, mirror),
            _xform_pt(gb[2], gb[3], cx, cy, rot, mirror),
        ]
        bx1 = min(p[0] for p in corners) + 0.10
        bx2 = max(p[0] for p in corners) - 0.10
        by1 = min(p[1] for p in corners) + 0.10
        by2 = max(p[1] for p in corners) - 0.10
        if bx1 < bx2 and by1 < by2:
            sym_boxes.append((f"{ref}({val})", bx1, by1, bx2, by2))

    symbol_symbol_collisions = []
    for i in range(len(sym_boxes)):
        n1, a1, b1, a2, b2 = sym_boxes[i]
        for k in range(i + 1, len(sym_boxes)):
            n2, c1, d1, c2, d2 = sym_boxes[k]
            if a1 < c2 and a2 > c1 and b1 < d2 and b2 > d1:
                symbol_symbol_collisions.append(f"{n1} overlaps {n2}")

    # Export and parse netlist if requested
    nets = {}
    if netlist_out is not None and cli_exe:
        with stage_kicad_project(sch_path, prefix="compact_net_") as (staged_sch, stage_dir):
            run_kicad_cli(
                ["sch", "export", "netlist", "--output", str(netlist_out), str(staged_sch)],
                kicad_cli=cli_exe,
                timeout=120,
                cwd=stage_dir,
            )
        if netlist_out.exists():
            ntxt = netlist_out.read_text(encoding="utf-8")
            if "(nets" in ntxt:
                ni = ntxt.index("(nets")
                for m in re.finditer(r'\(net\s+\(code "(\d+)"\)\s+\(name "([^"]+)"\)([\s\S]*?)(?=\n\s*\(net\s+\(code|\Z)', ntxt[ni:]):
                    nname = m.group(2)
                    nodes = re.findall(r'\(node\s+\(ref "([^"]+)"\)\s+\(pin "([^"]+)"', m.group(3))
                    nets[nname] = nodes

    bw = round(max(xs) - min(xs), 1)
    bh = round(max(ys) - min(ys), 1)
    return {
        "bbox_w": bw,
        "bbox_h": bh,
        "bbox_area": round(bw * bh),
        "wires": len(wires),
        "wire_len_mm": round(total_len, 1),
        "crossings": crossings,
        "gnd_wire_collisions": gnd_wire_collisions,
        "symbol_wire_collisions": symbol_wire_collisions,
        "symbol_symbol_collisions": symbol_symbol_collisions,
        "junctions": len(juncs),
        "bom_parts": len(seen_refs),
        "constraint_violations": constraint_violations,
        "erc_errors": erc_errors,
        "erc_warnings": erc_warnings,
        "nets": nets,
    }

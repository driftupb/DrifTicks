"""Lightweight read-only S-expression parser for KiCad `.kicad_pcb` headers, stackup, layers, and nets."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tools.kicad_common.sexp import (
    extract_top_level_blocks as _shared_extract_top_level_blocks,
    find_child as _find_child,
    find_children as _find_children,
    parse_unquoted as _parse_sexp_unquoted,
)

_NET_RE = re.compile(r'\(net\s+(?:(\d+)\s+)?"((?:\\.|[^"\\])*)"\)')
_PCB_BODY_TAGS = frozenset(
    {"footprint", "segment", "arc", "via", "zone", "gr_line", "gr_rect", "gr_poly", "gr_arc", "group"}
)


def _extract_top_level_blocks(pcb_text: str, wanted_tags: set[str]) -> list[list[Any]]:
    """Extract only top-level S-expression children of `(kicad_pcb ...)` whose tag is in `wanted_tags`."""
    return _shared_extract_top_level_blocks(
        pcb_text,
        "kicad_pcb",
        wanted_tags,
        stop_tags=_PCB_BODY_TAGS,
        preserve_quotes=False,
    )


def _as_float(val: Any) -> float | None:
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def parse_pcb_header(pcb_path: str | Path) -> dict[str, Any]:
    """Read-only parse of `.kicad_pcb` general info, layers, physical stackup, and net list."""
    p = Path(pcb_path)
    text = p.read_text(encoding="utf-8", errors="replace")
    blocks = _extract_top_level_blocks(text, {"version", "generator", "generator_version", "general", "layers", "setup", "net"})

    kicad_version: str | None = None
    generator_version: str | None = None
    board_thickness_mm: float | None = None
    copper_layers: list[dict[str, Any]] = []
    all_layers: list[dict[str, Any]] = []
    stackup_layers: list[dict[str, Any]] = []
    stackup_meta: dict[str, Any] = {}
    nets: dict[int, str] = {}

    for blk in blocks:
        tag = blk[0]
        if tag == "version" and len(blk) >= 2:
            kicad_version = str(blk[1])
        elif tag == "generator_version" and len(blk) >= 2:
            generator_version = str(blk[1])
        elif tag == "general":
            thick = _find_child(blk, "thickness")
            if thick and len(thick) >= 2:
                board_thickness_mm = _as_float(thick[1])
        elif tag == "layers":
            for lyr in blk[1:]:
                if isinstance(lyr, list) and len(lyr) >= 3:
                    lid = int(lyr[0]) if str(lyr[0]).isdigit() else lyr[0]
                    name = str(lyr[1])
                    ltype = str(lyr[2])
                    alias = str(lyr[3]) if len(lyr) >= 4 else None
                    entry = {"id": lid, "name": name, "type": ltype}
                    if alias:
                        entry["alias"] = alias
                    all_layers.append(entry)
                    if name.endswith(".Cu"):
                        copper_layers.append(entry)
        elif tag == "setup":
            st = _find_child(blk, "stackup")
            if st:
                for child in st[1:]:
                    if not isinstance(child, list) or not child:
                        continue
                    ctag = child[0]
                    if ctag == "layer" and len(child) >= 2:
                        lname = str(child[1])
                        ltype_n = _find_child(child, "type")
                        thick_n = _find_child(child, "thickness")
                        mat_n = _find_child(child, "material")
                        eps_n = _find_child(child, "epsilon_r")
                        lt_n = _find_child(child, "loss_tangent")
                        col_n = _find_child(child, "color")

                        ltype_str = str(ltype_n[1]) if ltype_n and len(ltype_n) >= 2 else ""
                        thick_mm = _as_float(thick_n[1]) if thick_n and len(thick_n) >= 2 else None
                        er = _as_float(eps_n[1]) if eps_n and len(eps_n) >= 2 else None
                        loss_tan = _as_float(lt_n[1]) if lt_n and len(lt_n) >= 2 else None

                        # Handle sublayers (KiCad multi-ply prepreg)
                        sublayers: list[dict[str, Any]] = []
                        if thick_mm is None:
                            for sub in _find_children(child, "addsublayer"):
                                sth = _find_child(sub, "thickness")
                                smat = _find_child(sub, "material")
                                seps = _find_child(sub, "epsilon_r")
                                slt = _find_child(sub, "loss_tangent")
                                sublayers.append(
                                    {
                                        "thickness_mm": _as_float(sth[1]) if sth and len(sth) >= 2 else None,
                                        "material": str(smat[1]) if smat and len(smat) >= 2 else None,
                                        "epsilon_r": _as_float(seps[1]) if seps and len(seps) >= 2 else None,
                                        "loss_tangent": _as_float(slt[1]) if slt and len(slt) >= 2 else None,
                                    }
                                )
                            if sublayers:
                                vals = [s["thickness_mm"] for s in sublayers if s["thickness_mm"] is not None]
                                if vals:
                                    thick_mm = round(sum(vals), 5)

                        layer_rec: dict[str, Any] = {
                            "name": lname,
                            "type": ltype_str,
                        }
                        if thick_mm is not None:
                            layer_rec["thickness_mm"] = round(thick_mm, 5)
                            if ltype_str.lower() == "copper":
                                layer_rec["copper_oz"] = round(thick_mm / 0.035, 2)
                        if mat_n and len(mat_n) >= 2:
                            layer_rec["material"] = str(mat_n[1])
                        if er is not None:
                            layer_rec["epsilon_r"] = er
                        if loss_tan is not None:
                            layer_rec["loss_tangent"] = loss_tan
                        if col_n and len(col_n) >= 2:
                            layer_rec["color"] = str(col_n[1])
                        if sublayers:
                            layer_rec["sublayers"] = sublayers

                        stackup_layers.append(layer_rec)
                    elif len(child) >= 2:
                        stackup_meta[ctag] = str(child[1])
        elif tag == "net" and len(blk) >= 3:
            try:
                nets[int(blk[1])] = str(blk[2])
            except ValueError:
                pass

    # KiCad 10 (format 20260206+) omits top-level `(net ...)` headers and embeds
    # `(net "<name>")` (or KiCad 6-9 `(net <id> "<name>")`) on pads/segments/vias.
    if not nets:
        seen_names: set[str] = set()
        next_id = 1
        for m in _NET_RE.finditer(text):
            name = m.group(2).replace('\\"', '"')
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            nid = int(m.group(1)) if m.group(1) is not None else next_id
            while nid in nets:
                nid = next_id
                next_id += 1
            nets[nid] = name
            next_id = max(next_id, nid + 1)

    # Extract concise solder mask summary
    solder_mask: dict[str, Any] = {}
    for lyr in stackup_layers:
        if "mask" in lyr.get("type", "").lower() or lyr["name"] in ("F.Mask", "B.Mask"):
            solder_mask[lyr["name"]] = {
                k: lyr[k] for k in ("thickness_mm", "color", "material", "epsilon_r") if k in lyr
            }

    return {
        "file": str(p),
        "format_version": kicad_version,
        "generator_version": generator_version,
        "board_thickness_mm": board_thickness_mm,
        "copper_layers": [c["name"] for c in copper_layers],
        "stackup": {
            "layers": stackup_layers,
            "solder_mask": solder_mask,
            "copper_finish": stackup_meta.get("copper_finish"),
            "dielectric_constraints": stackup_meta.get("dielectric_constraints"),
        },
        "nets": nets,
    }

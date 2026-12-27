#!/usr/bin/env python3
"""Inspect and recolor monochromatic or washed-out vendor STEP (`.step` / `.stp`) 3D models.

Harvested from `inspect_step_colors.py` and `apply_model_fixes.py`.
Supports:
  1. `--inspect <file_or_dir ...>`: lists all `COLOUR_RGB` definitions and checks whether
     an AP214 `MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION` style block exists.
  2. `--recolor <file>`: remaps matching `COLOUR_RGB` entries (`--map`) and/or injects a
     clean AP214 presentation style (`--style-solid`) for unstyled monochromatic STEP solids.
     Dry-run by default unless `--out <file>` or `--in-place` is supplied.

Usage:
  python tools/kicad/step_color_patch.py --inspect path/to/3dmodels/
  python tools/kicad/step_color_patch.py --recolor shield.stp --map "0.792,0.820,0.933=0.48,0.50,0.53" --out shield_fixed.stp
  python tools/kicad/step_color_patch.py --recolor bnc.stp --style-solid machined_nickel --out bnc_fixed.stp
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

COLOUR_RGB_RE = re.compile(
    r"COLOUR_RGB\s*\(\s*'([^']*)'\s*,\s*([0-9.eE+-]+)\s*,\s*([0-9.eE+-]+)\s*,\s*([0-9.eE+-]+)\s*\)"
)
ENTITY_ID_RE = re.compile(r"(?m)^#(\d+)\s*=")
ADV_BREP_RE = re.compile(
    r"ADVANCED_BREP_SHAPE_REPRESENTATION\s*\(\s*'[^']*'\s*,\s*\(\s*([^)]+?)\s*\)\s*,\s*(#\d+)\s*\)"
)

# Built-in physical material presets (linear 0..1 RGB tuned for KiCad 10 raytracer)
MATERIAL_PRESETS: dict[str, tuple[str, tuple[float, float, float]]] = {
    "brushed_steel":   ("BrushedSteel",   (0.50, 0.52, 0.55)),
    "machined_nickel": ("MachinedNickel", (0.54, 0.55, 0.56)),
    "matte_black":     ("MatteBlack",     (0.12, 0.12, 0.13)),
    "dark_epoxy":      ("DarkEpoxy",      (0.14, 0.14, 0.15)),
    "gold_brass":      ("GoldBrass",      (0.83, 0.67, 0.24)),
    "tinned_lead":     ("TinnedLead",     (0.72, 0.74, 0.76)),
    "ceramic_tan":     ("CeramicTan",     (0.68, 0.54, 0.36)),
}


def inspect_step_file(step_path: Path) -> dict[str, Any]:
    """Inspect a STEP file for `COLOUR_RGB` entries and AP214 presentation style blocks."""
    txt = step_path.read_text(encoding="utf-8", errors="ignore")
    cols = COLOUR_RGB_RE.findall(txt)
    counts = Counter(
        (name, round(float(r), 3), round(float(g), 3), round(float(b), 3))
        for name, r, g, b in cols
    )
    has_pres = "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION" in txt
    brep_m = ADV_BREP_RE.search(txt)
    return {
        "file": str(step_path),
        "name": step_path.name,
        "has_presentation_style": has_pres,
        "has_advanced_brep": brep_m is not None,
        "total_colour_rgb": len(cols),
        "unique_colors": [
            {"name": k[0], "rgb": [k[1], k[2], k[3]], "count": cnt}
            for k, cnt in counts.most_common()
        ],
    }


def _parse_rgb_triplet(raw: str) -> tuple[float, float, float]:
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 3:
        raise ValueError(f"Expected 'R,G,B' floats in [0, 1], got {raw!r}")
    vals = tuple(float(p) for p in parts)
    if any(v < 0.0 or v > 1.0 for v in vals):
        raise ValueError(f"RGB components must be in [0.0, 1.0], got {vals}")
    return vals  # type: ignore[return-value]


def parse_color_map_spec(spec: str) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Parse `'r1,g1,b1=r2,g2,b2'` or `'r1,g1,b1=preset_name'`."""
    if "=" not in spec:
        raise ValueError(f"Color map must be 'R,G,B=R2,G2,B2' or 'R,G,B=preset', got {spec!r}")
    lhs, rhs = spec.split("=", 1)
    src = _parse_rgb_triplet(lhs)
    rhs_k = rhs.strip().lower()
    if rhs_k in MATERIAL_PRESETS:
        dst = MATERIAL_PRESETS[rhs_k][1]
    else:
        dst = _parse_rgb_triplet(rhs)
    return src, dst


def parse_style_solid_spec(spec: str) -> tuple[str, tuple[float, float, float]]:
    """Parse a material preset name or `'MaterialName=R,G,B'`."""
    key = spec.strip().lower()
    if key in MATERIAL_PRESETS:
        return MATERIAL_PRESETS[key]
    if "=" in spec:
        name, rgb_s = spec.split("=", 1)
        return name.strip() or "StyledSolid", _parse_rgb_triplet(rgb_s)
    return "StyledSolid", _parse_rgb_triplet(spec)


def patch_step_colors(
    step_text: str,
    *,
    color_maps: list[tuple[tuple[float, float, float], tuple[float, float, float]]] | None = None,
    tolerance: float = 0.02,
    style_solid: tuple[str, tuple[float, float, float]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Apply `COLOUR_RGB` remapping and/or AP214 solid style injection in memory."""
    out_text = step_text
    remapped_count = 0

    if color_maps:
        def _repl(m: re.Match[str]) -> str:
            nonlocal remapped_count
            name, r, g, b = m.group(1), float(m.group(2)), float(m.group(3)), float(m.group(4))
            for (sr, sg, sb), (dr, dg, db) in color_maps:
                if abs(r - sr) <= tolerance and abs(g - sg) <= tolerance and abs(b - sb) <= tolerance:
                    remapped_count += 1
                    return f"COLOUR_RGB('{name}',{dr:.4g},{dg:.4g},{db:.4g})"
            return m.group(0)

        out_text = COLOUR_RGB_RE.sub(_repl, out_text)

    injected_style = False
    if style_solid is not None:
        if "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION" not in out_text:
            m_brep = ADV_BREP_RE.search(out_text)
            if not m_brep:
                raise RuntimeError("Could not find ADVANCED_BREP_SHAPE_REPRESENTATION in STEP file.")
            items_raw = [tok.strip() for tok in m_brep.group(1).split(",") if tok.strip().startswith("#")]
            if not items_raw:
                raise RuntimeError("No solid entity reference found inside ADVANCED_BREP_SHAPE_REPRESENTATION.")
            solid_ids = items_raw
            ctx_id = m_brep.group(2)

            existing_ids = [int(x) for x in ENTITY_ID_RE.findall(out_text)]
            base_id = max(existing_ids, default=1000) + 100
            mat_name, (dr, dg, db) = style_solid

            lines = [
                f"#{base_id}=COLOUR_RGB('{mat_name}',{dr:.4g},{dg:.4g},{db:.4g});",
                f"#{base_id + 1}=FILL_AREA_STYLE_COLOUR('',#{base_id});",
                f"#{base_id + 2}=FILL_AREA_STYLE('',(#{base_id + 1}));",
                f"#{base_id + 3}=SURFACE_STYLE_FILL_AREA(#{base_id + 2});",
                f"#{base_id + 4}=SURFACE_SIDE_STYLE('',(#{base_id + 3}));",
                f"#{base_id + 5}=SURFACE_STYLE_USAGE(.BOTH.,#{base_id + 4});",
                f"#{base_id + 6}=PRESENTATION_STYLE_ASSIGNMENT((#{base_id + 5}));",
            ]
            styled_refs: list[str] = []
            for idx, sid in enumerate(solid_ids):
                eid = base_id + 7 + idx
                lines.append(f"#{eid}=STYLED_ITEM('',(#{base_id + 6}),{sid});")
                styled_refs.append(f"#{eid}")
            pres_id = base_id + 7 + len(solid_ids)
            lines.append(
                f"#{pres_id}=MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({','.join(styled_refs)}),{ctx_id});"
            )
            style_block = "\n".join(lines) + "\nENDSEC;\n"
            new_text, n_end = re.subn(
                r"ENDSEC;\s*END-ISO-10303-21;",
                style_block + "END-ISO-10303-21;",
                out_text,
                count=1,
            )
            if n_end != 1:
                raise RuntimeError("Could not find 'ENDSEC; END-ISO-10303-21;' terminator in STEP file.")
            out_text = new_text
            injected_style = True

    return out_text, {"remapped_count": remapped_count, "injected_style": injected_style}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Inspect and recolor vendor STEP (.step/.stp) 3D models (dry-run by default)."
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", nargs="+", type=Path, help="STEP file(s) or directory to inspect")
    mode.add_argument("--recolor", type=Path, help="STEP file to recolor/style")

    p.add_argument(
        "--map",
        action="append",
        default=[],
        help="Color replacement rule 'R,G,B=R2,G2,B2' or 'R,G,B=<preset>' (repeatable)",
    )
    p.add_argument(
        "--tolerance",
        type=float,
        default=0.02,
        help="Per-channel RGB match tolerance for --map (default: 0.02)",
    )
    p.add_argument(
        "--style-solid",
        default=None,
        help=(
            "Inject AP214 solid style into unstyled STEP files: 'Name=R,G,B' or preset "
            f"({', '.join(sorted(MATERIAL_PRESETS))})"
        ),
    )
    p.add_argument("--out", type=Path, default=None, help="Output STEP path for --recolor")
    p.add_argument("--in-place", action="store_true", help="Overwrite --recolor input file atomically")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.inspect:
        files: list[Path] = []
        for target in args.inspect:
            if target.is_dir():
                files.extend(sorted(p for p in target.iterdir() if p.suffix.lower() in (".step", ".stp")))
            elif target.is_file():
                files.append(target)
            else:
                print(f"ERROR: Not found: {target}", file=sys.stderr)
                return 1
        for fp in files:
            info = inspect_step_file(fp)
            pres = "YES" if info["has_presentation_style"] else "NO (unstyled)"
            print(f"\n=== {info['name']} ({info['total_colour_rgb']} COLOUR_RGB | AP214 style: {pres}) ===")
            for entry in info["unique_colors"][:15]:
                r, g, b = entry["rgb"]
                print(f"  {entry['count']:5d}x | name={entry['name']!r:20s} | rgb=({r:.3f}, {g:.3f}, {b:.3f})")
        return 0

    src = args.recolor
    if not src.is_file():
        print(f"ERROR: STEP file not found: {src}", file=sys.stderr)
        return 1
    if not args.map and not args.style_solid:
        print("ERROR: --recolor requires at least one --map rule or --style-solid.", file=sys.stderr)
        return 2

    cmaps = [parse_color_map_spec(spec) for spec in args.map]
    solid_spec = parse_style_solid_spec(args.style_solid) if args.style_solid else None

    orig = src.read_text(encoding="utf-8", errors="ignore")
    patched, stats = patch_step_colors(
        orig,
        color_maps=cmaps,
        tolerance=args.tolerance,
        style_solid=solid_spec,
    )

    dst = src if args.in_place else args.out
    mode = "WRITE" if dst else "DRY-RUN"
    print(
        f"[{mode}] {src.name}: remapped={stats['remapped_count']} COLOUR_RGB, "
        f"injected_ap214_style={stats['injected_style']}"
    )
    if dst is not None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".step-tmp")
        try:
            tmp.write_text(patched, encoding="utf-8")
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)
        print(f"Saved: {dst}")
    else:
        print("Dry-run complete (pass --out <path> or --in-place to write).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

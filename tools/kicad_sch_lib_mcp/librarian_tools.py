"""KiCad 10 Librarian Tools: STEP 3D inspection/repair, library linting, 3D validation board, and read-only stock cloning.

All file writes strictly use UTF-8 without BOM so `kicad-cli` and KiCad 10 parse them cleanly.
KiCad installation stock libraries are strictly read-only.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from tools.kicad_common.kicad_env import find_kicad_cli, run_kicad_cli
from tools.kicad_common.sexp import children, dump, parse, quoted, value

from .config import (
    get_builtin_3dmodels_dir,
    get_builtin_footprints_dir,
    get_builtin_symbols_dir,
    infer_kiprjmod,
    resolve_model_path,
)

STANDARD_SYM_PROPS = {
    "Reference",
    "Value",
    "Footprint",
    "Datasheet",
    "Description",
    "ki_keywords",
    "ki_fp_filters",
}

UP_POWER_NAMES = {"VDD", "VCC", "AVDD", "DVDD", "+VS", "VIN", "VIO", "V+"}
DOWN_POWER_NAMES = {"GND", "AGND", "DGND", "VSS", "-VS", "REFGND", "V-"}


def _write_utf8_nobom(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _has_utf8_bom(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(3) == b"\xef\xbb\xbf"


# ---------------------------------------------------------------------------
# 1. inspect_step_3d
# ---------------------------------------------------------------------------

def inspect_step_3d(
    step_path: str,
    kicad_mod_path: str | None = None,
) -> dict[str, Any]:
    """Inspect a STEP 3D model for bounding box (mm), units, material/STYLED_ITEM health, and optional pad-span fit."""
    sp = Path(step_path).resolve()
    if not sp.is_file():
        return {"ok": False, "error": f"STEP file not found: {sp}"}

    txt = sp.read_text(encoding="latin1", errors="ignore")
    is_inch = bool(re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'INCH'", txt, re.I))
    scale_to_mm = 25.4 if is_inch else 1.0

    pts = re.findall(
        r"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*\)",
        txt,
    )
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for x, y, z in pts:
        fx, fy, fz = float(x) * scale_to_mm, float(y) * scale_to_mm, float(z) * scale_to_mm
        if abs(fx) < 1000.0 and abs(fy) < 1000.0 and abs(fz) < 1000.0:
            xs.append(fx)
            ys.append(fy)
            zs.append(fz)

    colors = re.findall(
        r"COLOUR_RGB\s*\(\s*'[^']*'\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*\)",
        txt,
    )
    palette = sorted({(round(float(r), 2), round(float(g), 2), round(float(b), 2)) for r, g, b in colors})

    solids = len(re.findall(r"\bMANIFOLD_SOLID_BREP\b", txt))
    faces = len(re.findall(r"\bADVANCED_FACE\b", txt))
    styled_items = len(re.findall(r"\bSTYLED_ITEM\b", txt))
    mdgpr = len(re.findall(r"\bMECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION\b", txt))

    bbox_mm: dict[str, list[float]] | None = None
    warnings: list[str] = []
    if xs:
        bbox_mm = {
            "x": [round(min(xs), 3), round(max(xs), 3), round(max(xs) - min(xs), 3)],
            "y": [round(min(ys), 3), round(max(ys), 3), round(max(ys) - min(ys), 3)],
            "z": [round(min(zs), 3), round(max(zs), 3), round(max(zs) - min(zs), 3)],
        }
        if bbox_mm["z"][0] < -0.25 and bbox_mm["z"][1] < 6.0:
            warnings.append(f"z_below_board_or_rotated: z_min={bbox_mm['z'][0]}mm")
        if max(bbox_mm["x"][2], bbox_mm["y"][2], bbox_mm["z"][2]) < 0.4:
            warnings.append("tiny_geometry_possible_unit_scale_error")
    else:
        warnings.append("no_cartesian_points_found")

    if styled_items == 0 or mdgpr == 0:
        warnings.append(f"uncolored_step: styled_items={styled_items}, mdgpr={mdgpr}")
    if len(palette) > 15:
        warnings.append(f"excessive_colors: {len(palette)} distinct COLOUR_RGB entries (possible internal CAD die colors)")

    pad_check: dict[str, Any] | None = None
    if kicad_mod_path:
        mp = Path(kicad_mod_path).resolve()
        if mp.is_file():
            tree = parse(mp.read_text(encoding="utf-8-sig"))
            pxs, pys = [], []
            is_tht = False
            for pad in children(tree, "pad"):
                if len(pad) > 2 and value(pad[2]) in ("thru_hole", "np_thru_hole"):
                    is_tht = True
                at = children(pad, "at")
                sz = children(pad, "size")
                if at and sz:
                    px, py = float(value(at[0][1])), float(value(at[0][2]))
                    sx, sy = float(value(sz[0][1])), float(value(sz[0][2]))
                    pxs.extend([px - sx / 2.0, px + sx / 2.0])
                    pys.extend([py - sy / 2.0, py + sy / 2.0])
            if pxs and bbox_mm:
                pad_span_x = round(max(pxs) - min(pxs), 3)
                pad_span_y = round(max(pys) - min(pys), 3)
                pad_check = {
                    "pad_span_mm": [pad_span_x, pad_span_y],
                    "step_xy_mm": [bbox_mm["x"][2], bbox_mm["y"][2]],
                    "is_tht": is_tht,
                }
                if is_tht:
                    warnings = [w for w in warnings if not w.startswith("z_below_board")]

    return {
        "ok": True,
        "step_path": str(sp),
        "units": "inch" if is_inch else "mm",
        "bbox_mm": bbox_mm,
        "counts": {
            "solids": solids,
            "faces": faces,
            "styled_items": styled_items,
            "mdgpr": mdgpr,
            "colors": len(palette),
        },
        "palette_rgb": [list(c) for c in palette[:16]],
        "pad_check": pad_check,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 2. repair_step_materials
# ---------------------------------------------------------------------------

def repair_step_materials(
    step_path: str,
    out_path: str | None = None,
    recolor_map: dict[str, list[float]] | None = None,
    inject_ap214_rules: list[dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Recolor existing COLOUR_RGB entries or inject AP214 per-face STYLED_ITEM materials into an uncolored STEP."""
    sp = Path(step_path).resolve()
    if not sp.is_file():
        return {"ok": False, "error": f"STEP file not found: {sp}"}

    dst = Path(out_path).resolve() if out_path else sp
    txt = sp.read_text(encoding="latin1")
    changes: dict[str, Any] = {"recolored_count": 0, "injected_faces": {}}

    if recolor_map:
        parsed_map: list[tuple[tuple[float, float, float], tuple[float, float, float]]] = []
        for k, new_rgb in recolor_map.items():
            parts = [float(x.strip()) for x in k.split(",")]
            if len(parts) != 3 or len(new_rgb) != 3:
                return {"ok": False, "error": f"Invalid RGB mapping: {k} -> {new_rgb}"}
            parsed_map.append(((parts[0], parts[1], parts[2]), (float(new_rgb[0]), float(new_rgb[1]), float(new_rgb[2]))))

        def _repl_rgb(m: re.Match[str]) -> str:
            r, g, b = float(m.group(2)), float(m.group(3)), float(m.group(4))
            for old_rgb, new_rgb in parsed_map:
                if all(abs(a - b_) < 0.03 for a, b_ in zip((r, g, b), old_rgb)):
                    changes["recolored_count"] += 1
                    return f"COLOUR_RGB('{m.group(1)}',{new_rgb[0]},{new_rgb[1]},{new_rgb[2]})"
            return m.group(0)

        txt = re.sub(
            r"COLOUR_RGB\s*\(\s*'([^']*)'\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*\)",
            _repl_rgb,
            txt,
        )

    if inject_ap214_rules:
        is_inch = bool(re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'INCH'", txt, re.I))
        scale_to_mm = 25.4 if is_inch else 1.0
        ents: dict[int, tuple[str, str]] = {}
        max_id = 0
        for m in re.finditer(r"#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*?)\)\s*;", txt, re.S):
            eid = int(m.group(1))
            if eid > max_id:
                max_id = eid
            ents[eid] = (m.group(2), m.group(3))

        ctx_id: int | None = None
        for eid, (et, body) in ents.items():
            if "GEOMETRIC_REPRESENTATION_CONTEXT" in et or "GEOMETRIC_REPRESENTATION_CONTEXT" in body:
                ctx_id = eid
                break
        if ctx_id is None:
            m_ctx = re.search(r"ADVANCED_BREP_SHAPE_REPRESENTATION\s*\([^;]*,\s*#(\d+)\s*\)\s*;", txt, re.S)
            if m_ctx:
                ctx_id = int(m_ctx.group(1))
        if ctx_id is None:
            return {"ok": False, "error": "Could not locate GEOMETRIC_REPRESENTATION_CONTEXT in STEP"}

        def _get_pts(eid: int, depth: int = 0, seen: set[int] | None = None) -> list[tuple[float, float, float]]:
            if seen is None:
                seen = set()
            if eid in seen or depth > 6 or eid not in ents:
                return []
            seen.add(eid)
            et, body = ents[eid]
            if et == "CARTESIAN_POINT":
                pm = re.search(r"\(\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*,\s*([-0-9.eE+]+)\s*\)", body)
                if pm:
                    return [(float(pm.group(1)) * scale_to_mm, float(pm.group(2)) * scale_to_mm, float(pm.group(3)) * scale_to_mm)]
                return []
            if et in ("DIRECTION", "AXIS2_PLACEMENT_3D", "PLANE", "CYLINDRICAL_SURFACE", "VECTOR"):
                return []
            out_pts: list[tuple[float, float, float]] = []
            for ref in re.findall(r"#(\d+)", body):
                out_pts.extend(_get_pts(int(ref), depth + 1, seen))
            return out_pts

        def _matches_rule(pts: list[tuple[float, float, float]], rule: dict[str, Any]) -> bool:
            if rule.get("default"):
                return True
            if not pts:
                return False
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            zs = [p[2] for p in pts]
            xabs = max(abs(min(xs)), abs(max(xs)))
            zabs = max(abs(min(zs)), abs(max(zs)))
            checks = [
                ("x_abs_gt", xabs > rule["x_abs_gt"]) if "x_abs_gt" in rule else None,
                ("z_abs_gt", zabs > rule["z_abs_gt"]) if "z_abs_gt" in rule else None,
                ("z_abs_lt", zabs < rule["z_abs_lt"]) if "z_abs_lt" in rule else None,
                ("y_max_gt", max(ys) > rule["y_max_gt"]) if "y_max_gt" in rule else None,
                ("y_max_lt", max(ys) < rule["y_max_lt"]) if "y_max_lt" in rule else None,
                ("y_min_gt", min(ys) > rule["y_min_gt"]) if "y_min_gt" in rule else None,
                ("z_max_gt", max(zs) > rule["z_max_gt"]) if "z_max_gt" in rule else None,
                ("z_max_lt", max(zs) < rule["z_max_lt"]) if "z_max_lt" in rule else None,
            ]
            active = [c[1] for c in checks if c is not None]
            return bool(active) and all(active)

        nid = max_id + 10

        def _alloc() -> int:
            nonlocal nid
            v = nid
            nid += 1
            return v

        new_lines: list[str] = []
        rule_psa: list[tuple[str, int, dict[str, Any]]] = []
        for idx_r, rule in enumerate(inject_ap214_rules):
            name = str(rule.get("name", f"mat_{idx_r}"))
            rgb = rule["rgb"]
            cid, fas_c, fas, ssf, ssu, usage, psa = (_alloc() for _ in range(7))
            new_lines.extend([
                f"#{cid}=COLOUR_RGB('{name}',{float(rgb[0])},{float(rgb[1])},{float(rgb[2])});",
                f"#{fas_c}=FILL_AREA_STYLE_COLOUR('',#{cid});",
                f"#{fas}=FILL_AREA_STYLE('',(#{fas_c}));",
                f"#{ssf}=SURFACE_STYLE_FILL_AREA(#{fas});",
                f"#{ssu}=SURFACE_SIDE_STYLE('',(#{ssf}));",
                f"#{usage}=SURFACE_STYLE_USAGE(.BOTH.,#{ssu});",
                f"#{psa}=PRESENTATION_STYLE_ASSIGNMENT((#{usage}));",
            ])
            rule_psa.append((name, psa, rule))
            changes["injected_faces"][name] = 0

        styled_refs: list[str] = []
        for fid, (et, _) in sorted(ents.items()):
            if et != "ADVANCED_FACE":
                continue
            pts = _get_pts(fid)
            chosen_name, chosen_psa = rule_psa[-1][0], rule_psa[-1][1]
            for rname, psa, rule in rule_psa:
                if _matches_rule(pts, rule):
                    chosen_name, chosen_psa = rname, psa
                    break
            sid = _alloc()
            new_lines.append(f"#{sid}=STYLED_ITEM('',(#{chosen_psa}),#{fid});")
            styled_refs.append(f"#{sid}")
            changes["injected_faces"][chosen_name] += 1

        mdgpr_id = _alloc()
        new_lines.append(
            f"#{mdgpr_id}=MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',({','.join(styled_refs)}),#{ctx_id});"
        )
        endsec = txt.rfind("ENDSEC;")
        if endsec == -1:
            return {"ok": False, "error": "Malformed STEP: missing ENDSEC;"}
        txt = txt[:endsec] + "\n".join(new_lines) + "\n" + txt[endsec:]

    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(txt, encoding="latin1")

    return {
        "ok": True,
        "dry_run": dry_run,
        "output_path": str(dst),
        "changes": changes,
    }


# ---------------------------------------------------------------------------
# 3. lint_symbol_library
# ---------------------------------------------------------------------------

def lint_symbol_library(
    sym_path: str,
    pretty_dir: str | None = None,
    bom_csv: str | None = None,
    kiprjmod_dir: str | None = None,
    allowed_extra_props: list[str] | None = None,
    check_kicad_cli: bool = True,
    max_path_len: int = 255,
) -> dict[str, Any]:
    """Lint a `.kicad_sym` library (and optional `.pretty` + BOM CSV) using AST S-expression parsing."""
    sp = Path(sym_path).resolve()
    if not sp.is_file():
        return {"ok": False, "error": f"Symbol library not found: {sp}"}

    allowed_props = set(STANDARD_SYM_PROPS) | set(allowed_extra_props if allowed_extra_props is not None else ["MPN"])
    errors: list[str] = []
    warnings: list[str] = []

    if _has_utf8_bom(sp):
        errors.append(f"UTF-8 BOM detected in {sp.name} (KiCad 10 parser rejects BOM)")
    if len(str(sp)) > max_path_len:
        warnings.append(f"Path exceeds {max_path_len} chars: {sp}")

    tree = parse(sp.read_text(encoding="utf-8-sig"))
    sym_nodes = children(tree, "symbol")

    # Optional footprint pre-load
    fp_pads: dict[str, set[str]] = {}
    broken_3d: list[dict[str, str]] = []
    pdir = Path(pretty_dir).resolve() if pretty_dir else None
    kprj = Path(kiprjmod_dir).resolve() if kiprjmod_dir else (infer_kiprjmod(pdir) if pdir else None)

    if pdir and pdir.is_dir():
        for mod_file in sorted(pdir.glob("*.kicad_mod")):
            if _has_utf8_bom(mod_file):
                errors.append(f"UTF-8 BOM detected in {mod_file.name}")
            if len(str(mod_file)) > max_path_len:
                warnings.append(f"Footprint path exceeds {max_path_len} chars ({len(str(mod_file))}): {mod_file.name}")
            ftree = parse(mod_file.read_text(encoding="utf-8-sig"))
            fp_name = mod_file.stem
            fp_pads[fp_name] = {value(p[1]) for p in children(ftree, "pad") if len(p) > 1 and value(p[1]) != ""}
            models = children(ftree, "model")
            if not models:
                broken_3d.append({"footprint": fp_name, "reason": "no_model"})
            for mnode in models:
                raw_m = value(mnode[1])
                resolved, exists, is_abs = resolve_model_path(raw_m, kprj)
                if not exists or is_abs:
                    broken_3d.append({"footprint": fp_name, "model": raw_m, "resolved": resolved, "abs": str(is_abs)})

    sym_mpns: set[str] = set()
    ic_audit: list[dict[str, Any]] = []

    for sym in sym_nodes:
        sname = value(sym[1])
        props = {value(p[1]): value(p[2]) for p in children(sym, "property") if len(p) >= 3}
        extra = set(props.keys()) - allowed_props
        if extra:
            errors.append(f"{sname}: disallowed properties {sorted(extra)}")
        if "MPN" in props and props["MPN"]:
            sym_mpns.add(props["MPN"].strip())

        # Collect pins across all sub-symbols
        pins: list[dict[str, Any]] = []
        for sub in children(sym, "symbol"):
            for pnode in children(sub, "pin"):
                etype = value(pnode[1]) if len(pnode) > 1 else ""
                at = children(pnode, "at")
                px = float(value(at[0][1])) if at else 0.0
                py = float(value(at[0][2])) if at else 0.0
                ang = int(round(float(value(at[0][3])))) if at and len(at[0]) > 3 else 0
                hidden = any(
                    isinstance(x, list) and len(x) >= 1 and value(x[0]) == "hide" and (len(x) == 1 or value(x[1]) == "yes")
                    for x in pnode[1:]
                )
                nm_n = children(pnode, "name")
                num_n = children(pnode, "number")
                alts = [value(a[1]) for a in children(pnode, "alternate") if len(a) > 1]
                pins.append({
                    "num": value(num_n[0][1]) if num_n else "?",
                    "name": value(nm_n[0][1]) if nm_n else "",
                    "type": etype,
                    "x": px,
                    "y": py,
                    "ang": ang,
                    "hidden": hidden,
                    "alts": alts,
                })

        # Pin-to-pad check
        fp_val = props.get("Footprint", "")
        if pdir and fp_val:
            fp_key = fp_val.split(":", 1)[-1]
            if fp_key in fp_pads:
                pin_nums = {p["num"] for p in pins}
                missing_pads = pin_nums - fp_pads[fp_key]
                if missing_pads:
                    errors.append(f"{sname}: pin(s) {sorted(missing_pads)} missing in footprint {fp_key}")
            elif ":" in fp_val:
                warnings.append(f"{sname}: footprint '{fp_val}' not found in {pdir.name}")

        # IC power orientation + stack audit
        if props.get("Reference") == "U":
            by_xy: dict[tuple[float, float], list[dict[str, Any]]] = {}
            for p in pins:
                if p["name"] in UP_POWER_NAMES and p["type"] == "power_in" and p["ang"] != 270:
                    errors.append(f"{sname}: power pin {p['num']}/{p['name']} angle={p['ang']} (expected 270 UP)")
                if p["name"] in DOWN_POWER_NAMES and p["type"] == "power_in" and p["ang"] != 90:
                    errors.append(f"{sname}: ground/-V pin {p['num']}/{p['name']} angle={p['ang']} (expected 90 DOWN)")
                by_xy.setdefault((p["x"], p["y"]), []).append(p)
            stacks: list[str] = []
            for xy, grp in by_xy.items():
                if len(grp) > 1:
                    vis = [g for g in grp if not g["hidden"]]
                    hid = [g for g in grp if g["hidden"]]
                    if len(vis) != 1:
                        errors.append(f"{sname}: stacked pins at {xy} have {len(vis)} visible pins (expected 1)")
                    for h in hid:
                        if h["type"] != "passive":
                            errors.append(f"{sname}: hidden stacked pin {h['num']} has type {h['type']} (expected passive)")
                    if vis:
                        stacks.append(f"{vis[0]['name']}({len(grp)}x)")
            ic_audit.append({
                "symbol": sname,
                "pins": len(pins),
                "stacks": stacks,
                "pins_with_alternates": sum(1 for p in pins if p["alts"]),
            })

    # Optional BOM CSV MPN coverage
    bom_missing: list[str] = []
    if bom_csv:
        bp = Path(bom_csv).resolve()
        if bp.is_file():
            with open(bp, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    fb = (row.get("functional_block") or "").strip()
                    if fb.upper().startswith("TOTAL"):
                        continue
                    mpn = (row.get("mpn") or row.get("MPN") or "").strip()
                    if mpn and mpn not in sym_mpns:
                        bom_missing.append(mpn)
            if bom_missing:
                errors.append(f"BOM MPNs missing from symbol library: {bom_missing}")

    # Optional kicad-cli native parse validation
    cli_checks: dict[str, Any] = {}
    if check_kicad_cli and find_kicad_cli() is not None:
        with tempfile.TemporaryDirectory(prefix="kc_lint_") as td:
            sym_out = Path(td) / "sym_svg"
            sym_out.mkdir()
            proc1 = run_kicad_cli(["sym", "export", "svg", "--output", str(sym_out), str(sp)])
            cli_checks["sym_export_svg"] = {"rc": proc1.returncode, "svg_count": len(list(sym_out.glob("*.svg")))}
            if proc1.returncode != 0:
                errors.append(f"kicad-cli sym export svg failed (rc={proc1.returncode}): {(proc1.stdout + proc1.stderr).strip()[:200]}")
            if pdir and pdir.is_dir():
                fp_out = Path(td) / "fp_svg"
                fp_out.mkdir()
                proc2 = run_kicad_cli(["fp", "export", "svg", "--output", str(fp_out), str(pdir)])
                cli_checks["fp_export_svg"] = {"rc": proc2.returncode, "svg_count": len(list(fp_out.glob("*.svg")))}
                if proc2.returncode != 0:
                    errors.append(f"kicad-cli fp export svg failed (rc={proc2.returncode}): {(proc2.stdout + proc2.stderr).strip()[:200]}")

    if broken_3d:
        errors.append(f"{len(broken_3d)} broken or unportable 3D model link(s)")

    return {
        "ok": len(errors) == 0,
        "symbol_count": len(sym_nodes),
        "footprint_count": len(fp_pads),
        "broken_3d_count": len(broken_3d),
        "broken_3d": broken_3d,
        "ic_audit": ic_audit,
        "cli_checks": cli_checks,
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 4. build_3d_validation_board
# ---------------------------------------------------------------------------

def build_3d_validation_board(
    pretty_dir: str,
    out_pcb: str,
    kiprjmod_dir: str | None = None,
    cols: int = 5,
    pitch_x: float = 24.0,
    pitch_y: float = 22.0,
    title: str | None = None,
) -> dict[str, Any]:
    """Generate a labeled grid `.kicad_pcb` placing every `.kicad_mod` in `pretty_dir` for 3D visual verification."""
    pdir = Path(pretty_dir).resolve()
    if not pdir.is_dir():
        return {"ok": False, "error": f"Pretty directory not found: {pdir}"}

    out_path = Path(out_pcb).resolve()
    out_dir = out_path.parent
    kprj = Path(kiprjmod_dir).resolve() if kiprjmod_dir else infer_kiprjmod(pdir)
    mod_files = sorted(pdir.glob("*.kicad_mod"))
    if not mod_files:
        return {"ok": False, "error": f"No .kicad_mod files in {pdir}"}

    rows = (len(mod_files) + cols - 1) // cols
    org_x, org_y = 16.0, 16.0
    width = org_x * 2 + (min(cols, len(mod_files)) - 1) * pitch_x
    height = org_y * 2 + (rows - 1) * pitch_y + 8.0

    placed_sexps: list[str] = []
    labels: list[str] = []
    board_title = title or f"3D & FOOTPRINT VALIDATION BOARD ({len(mod_files)} FOOTPRINTS)"
    labels.append(
        f'\t(gr_text {quoted(board_title)}\n'
        f'\t\t(at {width / 2:.2f} 4.5 0)\n'
        f'\t\t(layer "F.SilkS")\n'
        f'\t\t(uuid "{uuid.uuid4()}")\n'
        f'\t\t(effects (font (size 1.4 1.4) (thickness 0.2)))\n'
        f'\t)'
    )

    unresolved_models: list[str] = []
    for idx, mf in enumerate(mod_files):
        r, c = divmod(idx, cols)
        cx, cy = org_x + c * pitch_x, org_y + r * pitch_y
        ftree = parse(mf.read_text(encoding="utf-8-sig"))
        # Strip top-level file-only metadata (version, generator, generator_version)
        cleaned = [ftree[0], quoted(f"{pdir.stem}:{mf.stem}")]
        inserted_at = False
        for item in ftree[2:]:
            if isinstance(item, list) and item and value(item[0]) in ("version", "generator", "generator_version"):
                continue
            if isinstance(item, list) and item and value(item[0]) == "model" and len(item) >= 2:
                raw_m = value(item[1])
                resolved, exists, _ = resolve_model_path(raw_m, kprj)
                if exists:
                    try:
                        rel = os.path.relpath(resolved, out_dir).replace("\\", "/")
                        item[1] = quoted(f"${{KIPRJMOD}}/{rel}")
                    except ValueError:
                        item[1] = quoted(resolved.replace("\\", "/"))
                else:
                    unresolved_models.append(f"{mf.stem}: {raw_m}")
            cleaned.append(item)
            if not inserted_at and isinstance(item, list) and item and value(item[0]) == "layer":
                cleaned.append(["uuid", quoted(str(uuid.uuid4()))])
                cleaned.append(["at", f"{cx:.3f}", f"{cy:.3f}"])
                inserted_at = True
        if not inserted_at:
            cleaned.insert(2, ["at", f"{cx:.3f}", f"{cy:.3f}"])
        placed_sexps.append("\t" + dump(cleaned))
        labels.append(
            f'\t(gr_text {quoted(mf.stem)}\n'
            f'\t\t(at {cx:.2f} {cy + 9.2:.2f} 0)\n'
            f'\t\t(layer "F.SilkS")\n'
            f'\t\t(uuid "{uuid.uuid4()}")\n'
            f'\t\t(effects (font (size 0.8 0.8) (thickness 0.14)))\n'
            f'\t)'
        )

    pcb_txt = (
        '(kicad_pcb\n'
        '\t(version 20260206)\n'
        '\t(generator "kicad_sch_lib_mcp")\n'
        '\t(generator_version "10.0")\n'
        '\t(general (thickness 1.6) (legacy_teardrops no))\n'
        '\t(paper "A4")\n'
        '\t(layers\n'
        '\t\t(0 "F.Cu" signal) (2 "B.Cu" signal)\n'
        '\t\t(9 "F.Adhes" user "F.Adhesive") (11 "B.Adhes" user "B.Adhesive")\n'
        '\t\t(13 "F.Paste" user) (15 "B.Paste" user)\n'
        '\t\t(5 "F.SilkS" user "F.Silkscreen") (7 "B.SilkS" user "B.Silkscreen")\n'
        '\t\t(1 "F.Mask" user) (3 "B.Mask" user)\n'
        '\t\t(17 "Dwgs.User" user "User.Drawings") (19 "Cmts.User" user "User.Comments")\n'
        '\t\t(25 "Edge.Cuts" user) (27 "Margin" user)\n'
        '\t\t(31 "B.CrtYd" user "B.Courtyard") (29 "F.CrtYd" user "F.Courtyard")\n'
        '\t\t(35 "B.Fab" user) (33 "F.Fab" user)\n'
        '\t)\n'
        '\t(setup (pad_to_mask_clearance 0.05) (allow_soldermask_bridges_in_footprints no))\n'
        '\t(net 0 "")\n'
        f'\t(gr_rect (start 0 0) (end {width:.2f} {height:.2f}) '
        f'(stroke (width 0.15) (type solid)) (fill no) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))\n'
        + "\n".join(labels)
        + "\n"
        + "\n".join(placed_sexps)
        + "\n)\n"
    )
    _write_utf8_nobom(out_path, pcb_txt)
    return {
        "ok": True,
        "out_pcb": str(out_path),
        "footprint_count": len(mod_files),
        "board_mm": [round(width, 2), round(height, 2)],
        "unresolved_models": unresolved_models,
    }


# ---------------------------------------------------------------------------
# 5. clone_kicad_stock_part
# ---------------------------------------------------------------------------

def clone_kicad_stock_part(
    target_lib_dir: str,
    symbol_ref: str | None = None,
    footprint_ref: str | None = None,
    new_symbol_name: str | None = None,
    new_footprint_name: str | None = None,
    sym_lib_name: str = "project",
    step_subdir: str = "step",
    model_prefix: str = "${KIPRJMOD}/../libraries/step",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read-only clone of KiCad 10 stock symbol/footprint/3D STEP into a local project library, with stock STEP existence check."""
    tdir = Path(target_lib_dir).resolve()
    result: dict[str, Any] = {"ok": True, "dry_run": dry_run, "cloned": {}, "warnings": []}

    # Clone footprint + STEP
    cloned_fp_full: str | None = None
    if footprint_ref:
        if ":" not in footprint_ref:
            return {"ok": False, "error": "footprint_ref must be 'Library:FootprintName'"}
        fp_lib, fp_name = footprint_ref.split(":", 1)
        src_fp = get_builtin_footprints_dir() / f"{fp_lib}.pretty" / f"{fp_name}.kicad_mod"
        if not src_fp.is_file():
            return {"ok": False, "error": f"Stock footprint not found: {src_fp}"}

        dst_fp_name = new_footprint_name or fp_name
        dst_fp = tdir / f"{sym_lib_name}.pretty" / f"{dst_fp_name}.kicad_mod"
        ftree = parse(src_fp.read_text(encoding="utf-8-sig"))
        ftree[1] = quoted(dst_fp_name)

        copied_steps: list[str] = []
        for mnode in children(ftree, "model"):
            if len(mnode) < 2:
                continue
            raw_m = value(mnode[1])
            resolved, exists, _ = resolve_model_path(raw_m, None)
            if not exists:
                result["warnings"].append(f"stock_step_missing_on_disk: {raw_m} (resolved={resolved})")
            else:
                step_src = Path(resolved)
                step_dst = tdir / step_subdir / step_src.name
                mnode[1] = quoted(f"{model_prefix.rstrip('/')}/{step_src.name}")
                copied_steps.append(str(step_dst))
                if not dry_run:
                    step_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(step_src, step_dst)

        if not dry_run:
            _write_utf8_nobom(dst_fp, dump(ftree) + "\n")
        cloned_fp_full = f"{sym_lib_name}:{dst_fp_name}"
        result["cloned"]["footprint"] = str(dst_fp)
        result["cloned"]["steps"] = copied_steps

    # Clone symbol
    if symbol_ref:
        if ":" not in symbol_ref:
            return {"ok": False, "error": "symbol_ref must be 'Library:SymbolName'"}
        s_lib, s_name = symbol_ref.split(":", 1)
        src_sym_file = get_builtin_symbols_dir() / f"{s_lib}.kicad_sym"
        if not src_sym_file.is_file():
            return {"ok": False, "error": f"Stock symbol library not found: {src_sym_file}"}

        src_tree = parse(src_sym_file.read_text(encoding="utf-8-sig"))
        target_sym = None
        for sym in children(src_tree, "symbol"):
            if value(sym[1]) == s_name:
                target_sym = sym
                break
        if target_sym is None:
            return {"ok": False, "error": f"Symbol '{s_name}' not found in {src_sym_file.name}"}

        dst_sym_name = new_symbol_name or s_name
        target_sym[1] = quoted(dst_sym_name)
        for sub in children(target_sym, "symbol"):
            old_sub = value(sub[1])
            if old_sub.startswith(s_name):
                sub[1] = quoted(dst_sym_name + old_sub[len(s_name):])
        if cloned_fp_full:
            for prop in children(target_sym, "property"):
                if len(prop) >= 3 and value(prop[1]) == "Footprint":
                    prop[2] = quoted(cloned_fp_full)

        dst_sym_file = tdir / f"{sym_lib_name}.kicad_sym"
        if not dry_run:
            if dst_sym_file.is_file():
                dst_tree = parse(dst_sym_file.read_text(encoding="utf-8-sig"))
                # Replace if already exists, else append
                dst_tree = [
                    node for node in dst_tree
                    if not (isinstance(node, list) and node and value(node[0]) == "symbol" and len(node) > 1 and value(node[1]) == dst_sym_name)
                ]
                dst_tree.append(target_sym)
            else:
                dst_tree = [
                    "kicad_symbol_lib",
                    ["version", "20251024"],
                    ["generator", quoted("kicad_sch_lib_mcp")],
                    ["generator_version", quoted("10.0")],
                    target_sym,
                ]
            _write_utf8_nobom(dst_sym_file, dump(dst_tree) + "\n")
        result["cloned"]["symbol"] = f"{sym_lib_name}:{dst_sym_name}"
        result["cloned"]["sym_lib_path"] = str(dst_sym_file)

    return result

"""Footprint land-pattern specification auditing and millimeter-scaled overlay plotting.

Harvested and generalized from `compare_land_patterns.py` and `plot_overlays.py`.
Strictly read-only on `.kicad_mod` library files; rendered PNGs are saved to
`%TEMP%/kicad_sch_lib_mcp/overlays` or a caller-specified `out_png` path.
"""

from __future__ import annotations

import statistics
import uuid
from pathlib import Path
from typing import Any

from .config import children, get_mcp_temp_dir, parse, value
from .lib_inspect import inspect_footprint_pads


def _effective_size(pad: dict[str, Any]) -> tuple[float, float]:
    """Return axis-aligned `(eff_w, eff_h)` in mm after accounting for 90/270-degree pad rotation."""
    w, h = float(pad["w"]), float(pad["h"])
    rot = abs(float(pad.get("rot", 0.0))) % 180.0
    if 45.0 <= rot <= 135.0:
        return h, w
    return w, h


def _cluster_coords(vals: list[float], tol: float = 0.08) -> list[list[float]]:
    """Group sorted 1D coordinates within `tol` mm into clusters."""
    if not vals:
        return []
    sv = sorted(vals)
    clusters: list[list[float]] = [[sv[0]]]
    for v in sv[1:]:
        if abs(v - clusters[-1][-1]) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return clusters


def _extract_pad_metrics(fp_info: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized pad geometry, pitch, spans, EP dims, and courtyard clearances."""
    all_pads = fp_info.get("pads") or []
    copper_pads: list[dict[str, Any]] = []
    paste_only_pads: list[dict[str, Any]] = []
    npth_pads: list[dict[str, Any]] = []

    for pad in all_pads:
        layers = pad.get("layers") or []
        eff_w, eff_h = _effective_size(pad)
        rec = {
            **pad,
            "eff_w": eff_w,
            "eff_h": eff_h,
            "area": eff_w * eff_h,
        }
        if pad.get("type") == "np_thru_hole":
            npth_pads.append(rec)
        elif layers and all(l.endswith(".Paste") for l in layers):
            paste_only_pads.append(rec)
        else:
            copper_pads.append(rec)

    if not copper_pads:
        return {
            "total_pads": len(all_pads),
            "copper_pad_count": 0,
            "signal_pad_count": 0,
            "paste_aperture_count": len(paste_only_pads),
            "npth_count": len(npth_pads),
        }

    # Separate exposed thermal pad(s) from perimeter signal pads
    areas = [p["area"] for p in copper_pads]
    med_area = statistics.median(areas)
    all_xs = [p["x"] for p in copper_pads]
    all_ys = [p["y"] for p in copper_pads]
    cx_mid = 0.5 * (min(all_xs) + max(all_xs))
    cy_mid = 0.5 * (min(all_ys) + max(all_ys))
    span_x_all = max(all_xs) - min(all_xs)
    span_y_all = max(all_ys) - min(all_ys)

    ep_pads: list[dict[str, Any]] = []
    sig_pads: list[dict[str, Any]] = []
    for p in copper_pads:
        near_center = (
            abs(p["x"] - cx_mid) <= max(0.35 * span_x_all, 0.4)
            and abs(p["y"] - cy_mid) <= max(0.35 * span_y_all, 0.4)
        )
        is_large_ep = len(copper_pads) >= 4 and near_center and p["area"] >= 2.2 * med_area
        if is_large_ep:
            ep_pads.append(p)
        else:
            sig_pads.append(p)

    # Also treat multi-instance central thermal pads (e.g. TI PowerPAD segmented pad "9") as EP
    if not ep_pads and len(copper_pads) >= 5:
        from collections import Counter

        num_counts = Counter(p["number"] for p in copper_pads if p["number"])
        for num, cnt in num_counts.items():
            if cnt >= 2:
                group = [p for p in sig_pads if p["number"] == num]
                if group and all(
                    abs(p["x"] - cx_mid) < 0.4 * max(span_x_all, 1.0)
                    and abs(p["y"] - cy_mid) < 0.4 * max(span_y_all, 1.0)
                    for p in group
                ):
                    ep_pads.extend(group)
                    sig_pads = [p for p in sig_pads if p["number"] != num]

    if not sig_pads:
        sig_pads = copper_pads

    # Cluster signal pads into X-columns and Y-rows
    x_clusters = _cluster_coords([p["x"] for p in sig_pads], tol=0.08)
    y_clusters = _cluster_coords([p["y"] for p in sig_pads], tol=0.08)

    col_centers = [statistics.mean(c) for c in x_clusters]
    row_centers = [statistics.mean(c) for c in y_clusters]

    # Classify pads into left/right vertical columns vs top/bottom horizontal rows
    left_x = min(col_centers)
    right_x = max(col_centers)
    top_y = min(row_centers)
    bot_y = max(row_centers)

    left_col = [p for p in sig_pads if abs(p["x"] - left_x) <= 0.08]
    right_col = [p for p in sig_pads if abs(p["x"] - right_x) <= 0.08]
    top_row = [p for p in sig_pads if abs(p["y"] - top_y) <= 0.08]
    bot_row = [p for p in sig_pads if abs(p["y"] - bot_y) <= 0.08]

    # Determine dominant pitch from adjacent spacing within outer rows/columns
    pitches: list[float] = []
    for col in (left_col, right_col):
        ys_u = sorted({round(p["y"], 4) for p in col})
        if len(ys_u) >= 2:
            for a, b in zip(ys_u, ys_u[1:]):
                d = round(b - a, 4)
                if d > 0.05:
                    pitches.append(d)
    for row in (top_row, bot_row):
        xs_u = sorted({round(p["x"], 4) for p in row})
        if len(xs_u) >= 2:
            for a, b in zip(xs_u, xs_u[1:]):
                d = round(b - a, 4)
                if d > 0.05:
                    pitches.append(d)

    pitch_mm: float | None = None
    if pitches:
        # Use mode of rounded pitches (resistant to missing-pin gaps like SOT-23-5)
        rounded_p = [round(d, 3) for d in pitches]
        pitch_mm = min(set(rounded_p), key=lambda v: (-rounded_p.count(v), v))
        # If there is a smaller frequent pitch (e.g. gap=2*pitch), prefer the fundamental pitch
        min_p = min(rounded_p)
        if min_p < pitch_mm and rounded_p.count(min_p) >= 2:
            pitch_mm = min_p

    # Determine lead-oriented pad width (across pitch) and pad length (along lead)
    # Detect whether package is dual-vertical (left/right columns), dual-horizontal (top/bottom rows), or quad
    is_left_right = len(left_col) >= 2 and len(right_col) >= 2 and abs(right_x - left_x) > 0.1
    is_top_bot = len(top_row) >= 2 and len(bot_row) >= 2 and abs(bot_y - top_y) > 0.1

    lead_widths: list[float] = []
    lead_lengths: list[float] = []
    for p in sig_pads:
        on_lr = (abs(p["x"] - left_x) <= 0.08 or abs(p["x"] - right_x) <= 0.08) and abs(right_x - left_x) > 0.1
        on_tb = (abs(p["y"] - top_y) <= 0.08 or abs(p["y"] - bot_y) <= 0.08) and abs(bot_y - top_y) > 0.1
        if on_lr and not on_tb:
            lead_widths.append(p["eff_h"])
            lead_lengths.append(p["eff_w"])
        elif on_tb and not on_lr:
            lead_widths.append(p["eff_w"])
            lead_lengths.append(p["eff_h"])
        elif is_left_right and not is_top_bot:
            lead_widths.append(p["eff_h"])
            lead_lengths.append(p["eff_w"])
        elif is_top_bot and not is_left_right:
            lead_widths.append(p["eff_w"])
            lead_lengths.append(p["eff_h"])
        else:
            lead_widths.append(min(p["eff_w"], p["eff_h"]))
            lead_lengths.append(max(p["eff_w"], p["eff_h"]))

    pad_w_mm = round(statistics.median(lead_widths), 4)
    pad_h_mm = round(statistics.median(lead_lengths), 4)

    # Center, inner (heel-to-heel), and outer (toe-to-toe) spans
    span_x = round(right_x - left_x, 4) if len(col_centers) >= 2 else 0.0
    span_y = round(bot_y - top_y, 4) if len(row_centers) >= 2 else 0.0

    sig_xmin = min(p["x"] - p["eff_w"] / 2.0 for p in sig_pads)
    sig_xmax = max(p["x"] + p["eff_w"] / 2.0 for p in sig_pads)
    sig_ymin = min(p["y"] - p["eff_h"] / 2.0 for p in sig_pads)
    sig_ymax = max(p["y"] + p["eff_h"] / 2.0 for p in sig_pads)

    outer_span_x = round(sig_xmax - sig_xmin, 4)
    outer_span_y = round(sig_ymax - sig_ymin, 4)

    inner_span_x: float | None = None
    if len(col_centers) >= 2 and left_col and right_col:
        left_inner = max(p["x"] + p["eff_w"] / 2.0 for p in left_col)
        right_inner = min(p["x"] - p["eff_w"] / 2.0 for p in right_col)
        if right_inner >= left_inner - 1e-4:
            inner_span_x = round(right_inner - left_inner, 4)

    inner_span_y: float | None = None
    if len(row_centers) >= 2 and top_row and bot_row:
        top_inner = max(p["y"] + p["eff_h"] / 2.0 for p in top_row)
        bot_inner = min(p["y"] - p["eff_h"] / 2.0 for p in bot_row)
        if bot_inner >= top_inner - 1e-4:
            inner_span_y = round(bot_inner - top_inner, 4)

    # Exposed thermal pad metrics + paste coverage
    ep_w: float | None = None
    ep_h: float | None = None
    ep_center: list[float] | None = None
    ep_paste_pct: float | None = None
    if ep_pads:
        ex0 = min(p["x"] - p["eff_w"] / 2.0 for p in ep_pads)
        ex1 = max(p["x"] + p["eff_w"] / 2.0 for p in ep_pads)
        ey0 = min(p["y"] - p["eff_h"] / 2.0 for p in ep_pads)
        ey1 = max(p["y"] + p["eff_h"] / 2.0 for p in ep_pads)
        ep_w = round(ex1 - ex0, 4)
        ep_h = round(ey1 - ey0, 4)
        ep_center = [round(0.5 * (ex0 + ex1), 4), round(0.5 * (ey0 + ey1), 4)]
        ep_area = ep_w * ep_h
        if ep_area > 0 and paste_only_pads:
            paste_area = sum(
                p["area"]
                for p in paste_only_pads
                if ex0 - 0.1 <= p["x"] <= ex1 + 0.1 and ey0 - 0.1 <= p["y"] <= ey1 + 0.1
            )
            if paste_area > 0:
                ep_paste_pct = round(100.0 * paste_area / ep_area, 1)

    # Courtyard clearance relative to full copper envelope
    cu_xmin = min(p["x"] - p["eff_w"] / 2.0 for p in copper_pads)
    cu_xmax = max(p["x"] + p["eff_w"] / 2.0 for p in copper_pads)
    cu_ymin = min(p["y"] - p["eff_h"] / 2.0 for p in copper_pads)
    cu_ymax = max(p["y"] + p["eff_h"] / 2.0 for p in copper_pads)

    cy = fp_info.get("courtyard_bbox")
    cy_clearances: dict[str, float] | None = None
    min_cy_clearance: float | None = None
    if cy:
        cy_clearances = {
            "left_mm": round(cu_xmin - cy["xmin"], 4),
            "right_mm": round(cy["xmax"] - cu_xmax, 4),
            "top_mm": round(cu_ymin - cy["ymin"], 4),
            "bottom_mm": round(cy["ymax"] - cu_ymax, 4),
        }
        min_cy_clearance = min(cy_clearances.values())

    fab = fp_info.get("fab_bbox")

    return {
        "total_pads": len(all_pads),
        "copper_pad_count": len(copper_pads),
        "signal_pad_count": len(sig_pads),
        "ep_pad_count": len(ep_pads),
        "paste_aperture_count": len(paste_only_pads),
        "npth_count": len(npth_pads),
        "pitch_mm": pitch_mm,
        "pad_w_mm": pad_w_mm,
        "pad_h_mm": pad_h_mm,
        "span_x_mm": span_x,
        "inner_span_x_mm": inner_span_x,
        "outer_span_x_mm": outer_span_x,
        "span_y_mm": span_y,
        "inner_span_y_mm": inner_span_y,
        "outer_span_y_mm": outer_span_y,
        "ep_w_mm": ep_w,
        "ep_h_mm": ep_h,
        "ep_center_mm": ep_center,
        "ep_paste_coverage_pct": ep_paste_pct,
        "fab_w_mm": fab["w"] if fab else None,
        "fab_h_mm": fab["h"] if fab else None,
        "courtyard_clearances_mm": cy_clearances,
        "min_courtyard_clearance_mm": min_cy_clearance,
        "_layout": {
            "is_left_right": is_left_right,
            "is_top_bot": is_top_bot,
            "left_col": left_col,
            "right_col": right_col,
            "top_row": top_row,
            "bot_row": bot_row,
            "center_x": round(0.5 * (sig_xmin + sig_xmax), 4),
            "center_y": round(0.5 * (sig_ymin + sig_ymax), 4),
        },
    }


def audit_land_pattern_spec(
    kicad_mod_path: str,
    expected_spec: dict[str, Any],
) -> dict[str, Any]:
    """Audit a KiCad `.kicad_mod` footprint against nominal datasheet land-pattern specs.

    Supported `expected_spec` keys (all in mm, optional):
      - `pitch`: nominal lead pitch
      - `pad_w`: nominal pad width (narrow dimension across pitch)
      - `pad_h`: nominal pad length (long dimension along lead)
      - `span_x`, `inner_span_x`, `outer_span_x`: horizontal pad spans
      - `span_y`, `inner_span_y`, `outer_span_y`: vertical pad spans
      - `body_w`, `body_h`: nominal package body dimensions (checked vs `F.Fab` if present)
      - `ep_w`, `ep_h`: exposed thermal pad width & height
      - `min_courtyard_clearance`: minimum expected copper-to-courtyard margin (default 0.20 mm)
      - `tol_pass_mm`: pass tolerance (default 0.05 mm)
      - `tol_warn_mm`: warn tolerance (default 0.15 mm; larger delta -> fail)
    """
    fp_info = inspect_footprint_pads(kicad_mod_path)
    measured = _extract_pad_metrics(fp_info)
    measured_public = {k: v for k, v in measured.items() if not k.startswith("_")}

    spec = dict(expected_spec or {})
    tol_pass = float(spec.get("tol_pass_mm", 0.05))
    tol_warn = float(spec.get("tol_warn_mm", 0.15))

    checks: list[dict[str, Any]] = []

    def add_dim_check(metric: str, actual: float | None, expected_key: str, note: str = "") -> None:
        if expected_key not in spec or spec[expected_key] is None:
            return
        exp = float(spec[expected_key])
        if actual is None:
            checks.append(
                {
                    "metric": metric,
                    "actual_mm": None,
                    "expected_mm": round(exp, 4),
                    "delta_mm": None,
                    "status": "fail",
                    "note": note or f"Could not measure {metric} on footprint",
                }
            )
            return
        delta = round(actual - exp, 4)
        ad = abs(delta)
        status = "pass" if ad <= tol_pass else ("warn" if ad <= tol_warn else "fail")
        checks.append(
            {
                "metric": metric,
                "actual_mm": round(actual, 4),
                "expected_mm": round(exp, 4),
                "delta_mm": delta,
                "status": status,
                "note": note,
            }
        )

    add_dim_check("pitch", measured.get("pitch_mm"), "pitch")
    add_dim_check("pad_w", measured.get("pad_w_mm"), "pad_w", "Pad width across lead pitch")
    add_dim_check("pad_h", measured.get("pad_h_mm"), "pad_h", "Pad length along lead")
    add_dim_check("span_x", measured.get("span_x_mm"), "span_x", "Center-to-center X span")
    add_dim_check("inner_span_x", measured.get("inner_span_x_mm"), "inner_span_x", "Heel-to-heel inner X span")
    add_dim_check("outer_span_x", measured.get("outer_span_x_mm"), "outer_span_x", "Toe-to-toe outer X span")
    add_dim_check("span_y", measured.get("span_y_mm"), "span_y", "Center-to-center Y span")
    add_dim_check("inner_span_y", measured.get("inner_span_y_mm"), "inner_span_y", "Heel-to-heel inner Y span")
    add_dim_check("outer_span_y", measured.get("outer_span_y_mm"), "outer_span_y", "Toe-to-toe outer Y span")
    add_dim_check("ep_w", measured.get("ep_w_mm"), "ep_w", "Exposed thermal pad width")
    add_dim_check("ep_h", measured.get("ep_h_mm"), "ep_h", "Exposed thermal pad height")
    add_dim_check("body_w", measured.get("fab_w_mm"), "body_w", "F.Fab body width")
    add_dim_check("body_h", measured.get("fab_h_mm"), "body_h", "F.Fab body height")

    # Courtyard clearance check (always evaluated)
    min_cy_req = float(spec.get("min_courtyard_clearance", 0.20))
    min_cy_act = measured.get("min_courtyard_clearance_mm")
    if min_cy_act is None:
        checks.append(
            {
                "metric": "courtyard_clearance",
                "actual_mm": None,
                "expected_mm": round(min_cy_req, 4),
                "delta_mm": None,
                "status": "warn",
                "note": "No F.CrtYd courtyard primitives found",
            }
        )
    else:
        cy_delta = round(min_cy_act - min_cy_req, 4)
        if min_cy_act < 0.0:
            cy_status = "fail"
            cy_note = "Copper pads extend outside F.CrtYd courtyard!"
        elif min_cy_act < min_cy_req - 0.02:
            cy_status = "warn"
            cy_note = f"Courtyard clearance {min_cy_act:.3f} mm < target {min_cy_req:.3f} mm"
        else:
            cy_status = "pass"
            cy_note = "All 4 sides clear copper pads"
        checks.append(
            {
                "metric": "courtyard_clearance",
                "actual_mm": round(min_cy_act, 4),
                "expected_mm": round(min_cy_req, 4),
                "delta_mm": cy_delta,
                "status": cy_status,
                "note": cy_note,
            }
        )

    counts = {
        "pass": sum(1 for c in checks if c["status"] == "pass"),
        "warn": sum(1 for c in checks if c["status"] == "warn"),
        "fail": sum(1 for c in checks if c["status"] == "fail"),
    }
    overall = "fail" if counts["fail"] > 0 else ("warn" if counts["warn"] > 0 else "pass")

    return {
        "footprint": fp_info["name"],
        "path": fp_info["path"],
        "overall_status": overall,
        "tolerances_mm": {"pass": tol_pass, "warn": tol_warn},
        "counts": counts,
        "measured": measured_public,
        "checks": checks,
    }


def _build_expected_overlay_boxes(
    measured: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[list[tuple[float, float, float, float]], tuple[float, float, float, float] | None]:
    """Generate nominal datasheet pad boxes `(cx, cy, w, h)` and optional body box from `spec`."""
    layout = measured.get("_layout") or {}
    cx0 = float(layout.get("center_x", 0.0))
    cy0 = float(layout.get("center_y", 0.0))

    ds_boxes: list[tuple[float, float, float, float]] = []

    # Expected exposed thermal pad
    if spec.get("ep_w") and spec.get("ep_h"):
        ep_c = measured.get("ep_center_mm") or [cx0, cy0]
        ds_boxes.append((float(ep_c[0]), float(ep_c[1]), float(spec["ep_w"]), float(spec["ep_h"])))

    pw = float(spec["pad_w"]) if spec.get("pad_w") else measured.get("pad_w_mm")
    ph = float(spec["pad_h"]) if spec.get("pad_h") else measured.get("pad_h_mm")
    pitch = float(spec["pitch"]) if spec.get("pitch") else measured.get("pitch_mm")

    # Left/right columns (horizontal pads: width along X = ph, height along Y = pw)
    span_x = float(spec["span_x"]) if spec.get("span_x") else (
        measured.get("span_x_mm") if layout.get("is_left_right") else None
    )
    if span_x and span_x > 0 and pw and ph and layout.get("is_left_right"):
        left_col = layout.get("left_col") or []
        right_col = layout.get("right_col") or []
        n_side = max(len(left_col), len(right_col))
        if n_side >= 1 and pitch:
            y_start = cy0 - 0.5 * (n_side - 1) * pitch
            for i in range(n_side):
                yy = y_start + i * pitch
                ds_boxes.append((cx0 - 0.5 * span_x, yy, ph, pw))
                ds_boxes.append((cx0 + 0.5 * span_x, yy, ph, pw))

    # Top/bottom rows (vertical pads: width along X = pw, height along Y = ph)
    span_y = float(spec["span_y"]) if spec.get("span_y") else (
        measured.get("span_y_mm") if layout.get("is_top_bot") else None
    )
    if span_y and span_y > 0 and pw and ph and layout.get("is_top_bot"):
        top_row = layout.get("top_row") or []
        bot_row = layout.get("bot_row") or []
        n_row = max(len(top_row), len(bot_row))
        if n_row >= 1 and pitch:
            x_start = cx0 - 0.5 * (n_row - 1) * pitch
            for i in range(n_row):
                xx = x_start + i * pitch
                ds_boxes.append((xx, cy0 - 0.5 * span_y, pw, ph))
                ds_boxes.append((xx, cy0 + 0.5 * span_y, pw, ph))

    body_box = None
    if spec.get("body_w") and spec.get("body_h"):
        body_box = (cx0, cy0, float(spec["body_w"]), float(spec["body_h"]))

    return ds_boxes, body_box


def plot_footprint_overlay(
    kicad_mod_path: str,
    expected_spec: dict[str, Any] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a millimeter-scaled matplotlib overlay of a `.kicad_mod` footprint.

    Draws actual copper pads (red), segmented `F.Paste` apertures (amber), `F.SilkS` (slate),
    `F.Fab` (blue), and `F.CrtYd` (purple dashed). When `expected_spec` is provided, overlays
    nominal datasheet pad/body/EP outlines in green and prints pass/warn/fail deltas.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.patches as patches
    import matplotlib.pyplot as plt
    from PIL import Image

    p = Path(kicad_mod_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Footprint file not found: {kicad_mod_path}")

    fp_info = inspect_footprint_pads(str(p))
    tree = parse(p.read_text(encoding="utf-8-sig"))
    measured = _extract_pad_metrics(fp_info)
    audit = audit_land_pattern_spec(str(p), expected_spec) if expected_spec else None

    fig, ax = plt.subplots(figsize=(8.2, 7.6), dpi=160)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_aspect("equal")
    ax.invert_yaxis()  # KiCad Y-down coordinate system
    ax.grid(True, linestyle=":", linewidth=0.55, alpha=0.45, color="#94A3B8")
    ax.set_xlabel("X (mm)")
    ax.set_ylabel("Y (mm, KiCad +Y down)")

    # 1. Draw F.SilkS, F.Fab, and F.CrtYd primitives
    layer_styles = {
        "F.SilkS": ("#0F766E", "-", 1.0, 2),
        "F.Fab":   ("#2563EB", "-", 1.1, 3),
        "F.CrtYd": ("#9333EA", "--", 1.1, 3),
    }
    for tag in ("fp_line", "fp_rect", "fp_circle", "fp_poly"):
        for node in children(tree, tag):
            ln = children(node, "layer")
            if not ln:
                continue
            lay = value(ln[0][1])
            if lay not in layer_styles:
                continue
            col, ls, lw, z = layer_styles[lay]
            if tag == "fp_line":
                st = children(node, "start")[0]
                en = children(node, "end")[0]
                ax.plot([float(st[1]), float(en[1])], [float(st[2]), float(en[2])], color=col, linestyle=ls, lw=lw, zorder=z)
            elif tag == "fp_rect":
                st = children(node, "start")[0]
                en = children(node, "end")[0]
                x1, y1, x2, y2 = float(st[1]), float(st[2]), float(en[1]), float(en[2])
                ax.add_patch(
                    patches.Rectangle(
                        (min(x1, x2), min(y1, y2)), abs(x2 - x1), abs(y2 - y1),
                        fill=False, edgecolor=col, linestyle=ls, lw=lw, zorder=z,
                    )
                )
            elif tag == "fp_circle":
                ct = children(node, "center")[0]
                en = children(node, "end")[0]
                cx, cy = float(ct[1]), float(ct[2])
                r = ((float(en[1]) - cx) ** 2 + (float(en[2]) - cy) ** 2) ** 0.5
                ax.add_patch(patches.Circle((cx, cy), r, fill=False, edgecolor=col, linestyle=ls, lw=lw, zorder=z))
            elif tag == "fp_poly":
                pts_nodes = children(node, "pts")
                if pts_nodes:
                    pts = [(float(xy[1]), float(xy[2])) for xy in children(pts_nodes[0], "xy")]
                    if len(pts) >= 2:
                        ax.add_patch(patches.Polygon(pts, closed=True, fill=False, edgecolor=col, linestyle=ls, lw=lw, zorder=z))

    # 2. Draw pads (copper, segmented paste, PTH drills, NPTH)
    total_pads = len(fp_info["pads"])
    for idx, pad in enumerate(fp_info["pads"]):
        pnum = pad["number"]
        ptype = pad["type"]
        pshape = pad["shape"]
        x, y = float(pad["x"]), float(pad["y"])
        w, h = _effective_size(pad)
        layers = pad.get("layers") or []

        if layers and all(l.endswith(".Paste") for l in layers):
            ax.add_patch(
                patches.Rectangle(
                    (x - w / 2.0, y - h / 2.0), w, h,
                    facecolor="#F59E0B", edgecolor="#B45309", alpha=0.58, lw=0.85, zorder=5,
                )
            )
            continue

        if ptype == "np_thru_hole":
            ax.add_patch(
                patches.Circle((x, y), max(w, h) / 2.0, facecolor="#E5E7EB", edgecolor="#374151", lw=1.0, zorder=4)
            )
        elif pshape == "circle":
            ax.add_patch(
                patches.Circle((x, y), w / 2.0, facecolor="#EF4444", edgecolor="#7F1D1D", alpha=0.55, lw=0.9, zorder=4)
            )
        elif pshape == "oval":
            ax.add_patch(
                patches.FancyBboxPatch(
                    (x - w / 2.0, y - h / 2.0), w, h,
                    boxstyle=f"round,pad=0,rounding_size={min(w, h) * 0.45}",
                    facecolor="#EF4444", edgecolor="#7F1D1D", alpha=0.55, lw=0.9, zorder=4,
                )
            )
        else:
            ax.add_patch(
                patches.Rectangle(
                    (x - w / 2.0, y - h / 2.0), w, h,
                    facecolor="#EF4444", edgecolor="#7F1D1D", alpha=0.55, lw=0.9, zorder=4,
                )
            )

        drill = pad.get("drill")
        if isinstance(drill, (int, float)) and drill > 0:
            ax.add_patch(
                patches.Circle((x, y), float(drill) / 2.0, facecolor="#FFFFFF", edgecolor="#111827", lw=0.75, zorder=6)
            )

        # Label all pads for small footprints, or key corner/index pads on high-pin-count ICs
        show_lbl = total_pads <= 28 or pnum in ("1", "2") or idx in (0, total_pads - 1) or (pnum.isdigit() and int(pnum) % 10 == 0)
        if pnum and show_lbl:
            ax.text(x, y, pnum, fontsize=6.5 if total_pads <= 28 else 5.2, ha="center", va="center", color="#111827", fontweight="bold", zorder=7)

    # 3. Overlay nominal datasheet spec boxes (green) when provided
    if expected_spec:
        ds_boxes, body_box = _build_expected_overlay_boxes(measured, expected_spec)
        for bx, by, bw, bh in ds_boxes:
            ax.add_patch(
                patches.Rectangle(
                    (bx - bw / 2.0, by - bh / 2.0), bw, bh,
                    fill=False, edgecolor="#16A34A", linestyle="-", lw=1.35, zorder=8,
                )
            )
        if body_box:
            bx, by, bw, bh = body_box
            ax.add_patch(
                patches.Rectangle(
                    (bx - bw / 2.0, by - bh / 2.0), bw, bh,
                    fill=False, edgecolor="#15803D", linestyle="--", lw=1.3, zorder=8,
                )
            )

    ax.autoscale_view()
    # Add 10% visual breathing room around footprint
    x0, x1 = ax.get_xlim()
    y_bot, y_top = ax.get_ylim()  # inverted Y: y_bot > y_top
    dx = max(0.5, (x1 - x0) * 0.12)
    dy = max(0.5, abs(y_bot - y_top) * 0.12)
    ax.set_xlim(x0 - dx, x1 + dx)
    ax.set_ylim(y_bot + dy, y_top - dy)

    title_lines = [f"{fp_info['name']}  ({measured['copper_pad_count']} Cu pads)"]
    sub_parts = []
    if measured.get("pitch_mm"):
        sub_parts.append(f"pitch={measured['pitch_mm']:.3f}mm")
    if measured.get("pad_w_mm") and measured.get("pad_h_mm"):
        sub_parts.append(f"pad={measured['pad_w_mm']:.2f}×{measured['pad_h_mm']:.2f}mm")
    if measured.get("span_x_mm"):
        sub_parts.append(f"spanX={measured['span_x_mm']:.2f}mm")
    if measured.get("span_y_mm"):
        sub_parts.append(f"spanY={measured['span_y_mm']:.2f}mm")
    if measured.get("ep_w_mm") and measured.get("ep_h_mm"):
        ep_s = f"EP={measured['ep_w_mm']:.2f}×{measured['ep_h_mm']:.2f}mm"
        if measured.get("ep_paste_coverage_pct") is not None:
            ep_s += f" (paste {measured['ep_paste_coverage_pct']:.0f}%)"
        sub_parts.append(ep_s)
    if sub_parts:
        title_lines.append(" | ".join(sub_parts))
    ax.set_title("\n".join(title_lines), fontsize=10, fontweight="bold", pad=10)

    # Compact legend & audit summary box
    legend_handles = [
        patches.Patch(facecolor="#EF4444", edgecolor="#7F1D1D", alpha=0.6, label="Copper Pads"),
        patches.Patch(facecolor="#F59E0B", edgecolor="#B45309", alpha=0.6, label="F.Paste"),
        patches.Patch(facecolor="none", edgecolor="#2563EB", lw=1.2, label="F.Fab"),
        patches.Patch(facecolor="none", edgecolor="#9333EA", ls="--", lw=1.2, label="F.CrtYd"),
        patches.Patch(facecolor="none", edgecolor="#0F766E", lw=1.2, label="F.SilkS"),
    ]
    if expected_spec:
        legend_handles.append(
            patches.Patch(facecolor="none", edgecolor="#16A34A", lw=1.4, label="Datasheet Spec")
        )
    ax.legend(handles=legend_handles, loc="upper right", fontsize=7.5, framealpha=0.92)

    if audit and audit["checks"]:
        status_colors = {"pass": "#15803D", "warn": "#B45309", "fail": "#B91C1C"}
        lines = [f"Spec Audit: {audit['overall_status'].upper()}"]
        for chk in audit["checks"][:8]:
            d_str = f"{chk['delta_mm']:+.3f}" if chk["delta_mm"] is not None else "N/A"
            lines.append(f"[{chk['status'].upper():4s}] {chk['metric']}: Δ={d_str}mm")
        ax.text(
            0.015, 0.015, "\n".join(lines),
            transform=ax.transAxes, fontsize=7.2, family="monospace",
            va="bottom", ha="left",
            color=status_colors.get(audit["overall_status"], "#111827"),
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#F8FAFC", edgecolor=status_colors.get(audit["overall_status"], "#64748B"), lw=1.1, alpha=0.94),
            zorder=10,
        )

    fig.tight_layout()

    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        overlay_dir = get_mcp_temp_dir() / "overlays"
        overlay_dir.mkdir(parents=True, exist_ok=True)
        safe_name = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in fp_info["name"])
        png_path = overlay_dir / f"overlay_{safe_name}_{uuid.uuid4().hex[:6]}.png"

    fig.savefig(str(png_path), dpi=160)
    plt.close(fig)

    with Image.open(png_path) as im:
        w_px, h_px = im.size

    res: dict[str, Any] = {
        "footprint": fp_info["name"],
        "path": str(p),
        "png_path": str(png_path),
        "width_px": w_px,
        "height_px": h_px,
        "measured": {k: v for k, v in measured.items() if not k.startswith("_")},
    }
    if audit is not None:
        res["audit"] = audit
    return res

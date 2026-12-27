"""Layer-coded STM32 pin-ring diagram renderer (L1 solid planar vs. dashed via-hopped traces).

Harvested and generalized from `round3_validate_and_render.py` and `stage3_render_pngs.py`.
Keeps `matplotlib` as an optional dependency so the rest of `cubemx2_mcp` continues to work
seamlessly when matplotlib is not installed.
"""

from __future__ import annotations

import math
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .pinring_optimizer import edge_normal, pin_cw_t, square_point

# High-contrast colorblind-friendly palette assigned dynamically to arbitrary group names
_PALETTE: tuple[str, ...] = (
    "#E67E22",  # Orange
    "#2980B9",  # Strong Blue
    "#27AE60",  # Green
    "#8E44AD",  # Purple
    "#C0392B",  # Crimson
    "#16A085",  # Teal
    "#D35400",  # Rust/Amber
    "#2C3E50",  # Navy
    "#1ABC9C",  # Turquoise
    "#B83280",  # Magenta
    "#2E86C1",  # Sky Blue
    "#6C7A89",  # Slate Gray
    "#A04000",  # Burnt Sienna
    "#117A65",  # Deep Teal
    "#7D3C98",  # Violet
    "#34495E",  # Charcoal
)


def _get_render_temp_dir() -> Path:
    base = Path(os.environ.get("CUBEMX2_MCP_TEMP_DIR") or (Path(tempfile.gettempdir()) / "cubemx2_mcp")) / "pinring"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _build_group_color_map(results: list[dict[str, Any]]) -> dict[str, str]:
    groups: list[str] = []
    for res in results:
        for info in (res.get("pin_assignments") or {}).values():
            g = str(info.get("group") or "Ungrouped")
            if g not in groups:
                groups.append(g)
    return {g: _PALETTE[i % len(_PALETTE)] for i, g in enumerate(groups)}


def _draw_pinring_panel(
    ax: Any,
    result: dict[str, Any],
    group_colors: dict[str, str],
    *,
    panel_title: str | None = None,
    detailed: bool = True,
) -> None:
    from matplotlib.patches import Circle, FancyBboxPatch

    ax.set_aspect("equal")
    lim_x = 1.54 if detailed else 1.48
    ax.set_xlim(-lim_x, lim_x)
    ax.set_ylim(-1.46 if detailed else -1.42, 1.72 if detailed else 1.68)
    ax.axis("off")

    R_OUT = 1.00
    R_IN = 0.44

    mcu = str(result.get("mcu") or "STM32")
    pkg = str(result.get("package") or "")
    total_pins = int(result.get("total_pins") or 64)
    rot_deg = int(result.get("rotation_deg") or 0)
    metrics = result.get("metrics") or {}
    asgn = result.get("pin_assignments") or {}
    obj = str(result.get("objective") or "min_via_hops")

    # Outer PCB boundary frame
    ax.add_patch(
        FancyBboxPatch(
            (-R_OUT, -R_OUT), 2.0 * R_OUT, 2.0 * R_OUT,
            boxstyle="round,pad=0.01,rounding_size=0.04",
            facecolor="#FAFAFC", edgecolor="#CBD5E1", linewidth=1.4, linestyle="--", zorder=1,
        )
    )
    # Inner MCU body
    ax.add_patch(
        FancyBboxPatch(
            (-R_IN, -R_IN), 2.0 * R_IN, 2.0 * R_IN,
            boxstyle="round,pad=0.0,rounding_size=0.03",
            facecolor="#1E293B", edgecolor="#0F172A", linewidth=2.0, zorder=4,
        )
    )

    # Pin 1 indicator dot on MCU body
    t_pin1 = pin_cw_t(1, total_pins, rot_deg)
    p1x, p1y = square_point(t_pin1, R_IN * 0.80)
    ax.add_patch(Circle((p1x, p1y), 0.035, facecolor="#F8FAFC", edgecolor="#94A3B8", linewidth=1.0, zorder=6))
    ax.text(p1x, p1y, "1", ha="center", va="center", fontsize=6.5 if detailed else 5.5, fontweight="bold", color="#0F172A", zorder=7)

    # Subtle physical pin ticks around MCU perimeter
    if total_pins <= 256:
        for p in range(1, total_pins + 1):
            tp = pin_cw_t(p, total_pins, rot_deg)
            x0, y0 = square_point(tp, R_IN)
            nx, ny = edge_normal(tp)
            ax.plot([x0, x0 + nx * 0.024], [y0, y0 + ny * 0.024], color="#64748B", linewidth=0.45, alpha=0.55, zorder=3)

    # Center metrics block inside MCU body
    n_tot = int(metrics.get("total_nets", len(asgn)))
    l1_cnt = int(metrics.get("l1_planar_count", 0))
    hop_cnt = int(metrics.get("hop_count", 0))
    hop_w = metrics.get("hop_weight", 0)
    xinv = int(metrics.get("planar_crossings", 0))
    x2d = int(metrics.get("chord_crossings_2d", 0))

    pkg_label = f"{mcu}\n{pkg}" if pkg else mcu
    ax.text(0, 0.17, pkg_label, ha="center", va="center", fontsize=10.5 if detailed else 8.5, fontweight="bold", color="#F8FAFC", zorder=6)
    ax.text(0, 0.02, f"Rot: {rot_deg}°  |  L1 Planar: {l1_cnt}/{n_tot}", ha="center", va="center", fontsize=8.0 if detailed else 6.8, color="#CBD5E1", zorder=6)

    badge_col = "#059669" if hop_cnt == 0 or xinv == 0 else "#0284C7"
    if obj == "min_via_hops":
        badge_txt = f"HopW: {hop_w}  |  {hop_cnt} Hops ({2 * hop_cnt} vias)"
        sub_metric = f"Planar X: {xinv}  |  2D X: {x2d}  |  WL: {metrics.get('wirelength', 0):.1f}"
    else:
        badge_txt = f"Planar X: {xinv}  |  2D X: {x2d}"
        sub_metric = f"HopW: {hop_w}  |  {hop_cnt} Hops ({2 * hop_cnt} vias)"

    ax.text(
        0, -0.12, badge_txt,
        ha="center", va="center", fontsize=7.8 if detailed else 6.6, fontweight="bold",
        color="#FFFFFF", bbox=dict(boxstyle="round,pad=0.24", facecolor=badge_col, edgecolor="none"), zorder=6,
    )
    ax.text(0, -0.26, sub_metric, ha="center", va="center", fontsize=7.0 if detailed else 6.0, color="#93C5FD", fontweight="bold", zorder=6)

    # Panel title & subtitle
    hdr_title = panel_title or f"{mcu} ({pkg}) — Pin-Ring Optimization ({obj})"
    grp_names = [g["name"] for g in (result.get("group_order") or [])]
    hdr_sub = "CW Order: " + " → ".join(grp_names[:8]) + (" → …" if len(grp_names) > 8 else "")
    ax.text(0, 1.63 if detailed else 1.59, hdr_title, ha="center", va="center", fontsize=11.5 if detailed else 9.5, fontweight="bold", color="#0F172A")
    ax.text(0, 1.53 if detailed else 1.50, hdr_sub, ha="center", va="center", fontsize=8.0 if detailed else 6.8, color="#475569")

    # Draw traces, nodes, via markers, and outer labels
    items = sorted(asgn.items(), key=lambda kv: kv[1].get("outer_t", 0.0))
    for net, info in items:
        grp = str(info.get("group") or "Ungrouped")
        col = group_colors.get(grp, "#334155")
        is_hop = info.get("layer") == "L4_HOP"
        weight = float(info.get("weight", 10.0))
        t_out = float(info.get("outer_t", 0.0))
        t_in = float(info.get("inner_t", 0.0))
        ox, oy = square_point(t_out, R_OUT)
        ix, iy = square_point(t_in, R_IN)

        if not is_hop:
            lw = (2.2 if weight >= 80 else 1.55) if detailed else (1.75 if weight >= 80 else 1.2)
            ax.plot([ox, ix], [oy, iy], color=col, linewidth=lw, linestyle="-", alpha=0.92, zorder=3)
        else:
            ax.plot([ox, ix], [oy, iy], color=col, linewidth=1.2 if detailed else 0.95, linestyle=(0, (4, 3)), alpha=0.68, zorder=2)
            for frac in (0.22, 0.78):
                vx = ix + frac * (ox - ix)
                vy = iy + frac * (oy - iy)
                ax.scatter(
                    [vx], [vy],
                    s=24 if detailed else 15,
                    facecolor="#FFFFFF", edgecolor=col, linewidth=1.25 if detailed else 0.95, zorder=5,
                )

        ax.scatter([ox], [oy], s=28 if detailed else 18, color=col, edgecolor="#FFFFFF", linewidth=0.6, zorder=5)
        ax.scatter([ix], [iy], s=24 if detailed else 16, color=col, edgecolor="#0F172A", linewidth=0.6, zorder=5)

        nx, ny = edge_normal(t_out)
        lx, ly = ox + nx * 0.045, oy + ny * 0.045
        short_lbl = net if len(net) <= 18 else (net[:17] + "…")
        hop_tag = " [VIA]" if is_hop else ""
        pos_tag = info.get("position") or str(info.get("pin", ""))
        pin_tag = f"P{pos_tag}:{info.get('short_name', '')}"
        lbl = f"{short_lbl} ({pin_tag}){hop_tag}" if detailed else f"{short_lbl} [{info.get('short_name', '')}]{hop_tag}"
        fs = 6.3 if detailed else 4.9
        fw = "normal" if is_hop else "bold"

        if t_out < 0.25:
            ax.text(lx, ly, lbl, ha="left", va="center", rotation=72, rotation_mode="anchor", fontsize=fs, color=col, fontweight=fw, zorder=7)
        elif t_out < 0.50:
            ax.text(lx, ly, lbl, ha="left", va="center", fontsize=fs, color=col, fontweight=fw, zorder=7)
        elif t_out < 0.75:
            ax.text(lx, ly, lbl, ha="right", va="center", rotation=72, rotation_mode="anchor", fontsize=fs, color=col, fontweight=fw, zorder=7)
        else:
            ax.text(lx, ly, lbl, ha="right", va="center", fontsize=fs, color=col, fontweight=fw, zorder=7)


def render_pinring_png(
    optimization_result: dict[str, Any],
    out_png: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Render a layer-coded pin-ring PNG from an `optimize_pinout_crossings` result.

    Supports both single-MCU results (renders a high-res single panel) and multi-MCU
    ranking results (renders up to the top 4 feasible MCUs in a clean comparison grid).
    Returns a structured error if optional `matplotlib` is not installed.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.lines import Line2D
    except ImportError:
        return {
            "ok": False,
            "error": "Optional dependency `matplotlib` is required for render_pinring_png. Install with: pip install matplotlib",
        }

    if not isinstance(optimization_result, dict) or not optimization_result.get("ok"):
        return {
            "ok": False,
            "error": "optimization_result must be a successful output dict from optimize_pinout_crossings().",
        }

    if optimization_result.get("mode") == "multi_mcu_ranking":
        panels = list((optimization_result.get("all_feasible") or [])[:4])
        if not panels and optimization_result.get("best"):
            panels = [optimization_result["best"]]
    else:
        panels = [optimization_result]

    if not panels:
        return {"ok": False, "error": "No feasible pinout results available to render."}

    group_colors = _build_group_color_map(panels)
    n_panels = len(panels)

    if n_panels == 1:
        fig, ax = plt.subplots(figsize=(12.2, 12.6), dpi=170)
        fig.patch.set_facecolor("#FFFFFF")
        _draw_pinring_panel(ax, panels[0], group_colors, panel_title=title, detailed=True)
        bottom_margin = 0.095
        top_margin = 0.95
    else:
        ncols = 2
        nrows = math.ceil(n_panels / ncols)
        fig, axes = plt.subplots(nrows, ncols, figsize=(19.0, 9.8 * nrows + 1.0), dpi=160, squeeze=False)
        fig.patch.set_facecolor("#FFFFFF")
        fig.suptitle(
            title or f"STM32 Pin-Ring Comparison (Top {n_panels}) — SOLID = L1 Planar (0 vias) | DASHED ○ = Layer Hop",
            fontsize=14.5, fontweight="bold", color="#0F172A", y=0.985,
        )
        for idx in range(nrows * ncols):
            r, c = divmod(idx, ncols)
            ax = axes[r][c]
            if idx < n_panels:
                res = panels[idx]
                _draw_pinring_panel(
                    ax, res, group_colors,
                    panel_title=f"#{idx + 1}: {res['mcu']} ({res.get('package', '')})",
                    detailed=False,
                )
            else:
                ax.axis("off")
        bottom_margin = 0.07
        top_margin = 0.935

    handles = [Line2D([0], [0], color=col, lw=3, label=grp) for grp, col in group_colors.items()]
    handles.append(Line2D([0], [0], color="#0F172A", lw=2.4, ls="-", label="SOLID = L1 Top (0 vias)"))
    handles.append(Line2D([0], [0], color="#0F172A", lw=1.4, ls="--", marker="o", mfc="#FFFFFF", label="DASHED ○ = Via-Hop (2 vias)"))
    fig.legend(
        handles=handles,
        loc="lower center",
        ncol=min(6, max(2, len(handles))),
        frameon=True,
        fontsize=8.2,
        bbox_to_anchor=(0.5, 0.008),
    )
    plt.subplots_adjust(left=0.03, right=0.97, top=top_margin, bottom=bottom_margin, wspace=0.08, hspace=0.10)

    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        stem = str(panels[0].get("mcu") or "stm32").replace(" ", "_")
        png_path = _get_render_temp_dir() / f"pinring_{stem}_{uuid.uuid4().hex[:6]}.png"

    fig.savefig(str(png_path), dpi=170 if n_panels == 1 else 160)
    plt.close(fig)

    width_px, height_px = None, None
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            width_px, height_px = im.size
    except Exception:
        pass

    return {
        "ok": True,
        "png_path": str(png_path),
        "panels_rendered": n_panels,
        "mcus": [p.get("mcu") for p in panels],
        "width_px": width_px,
        "height_px": height_px,
        "size_bytes": png_path.stat().st_size,
    }

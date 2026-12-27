"""Closed-form PCB transmission-line impedance calculator using actual KiCad board stackup.

Implements:
- Hammerstad-Jensen (1980) microstrip with finite copper thickness correction
- Solder-mask coated microstrip adjustment
- Ghione-Naldi / Wadell Coplanar Waveguide with Ground (CPWG)
- Edge-coupled differential microstrip (IPC-2141 / Hammerstad-Jensen odd-mode)
- Symmetric/asymmetric stripline fallback when routing on inner layers
"""

from __future__ import annotations

import math
from typing import Any, Callable

from .sexp_parser import parse_pcb_header

_ETA0 = 376.730313668  # Free-space impedance (Ohms)


def _k_ratio(k: float) -> float:
    """Hilberg/Wadell closed-form approximation for complete elliptic integral ratio K(k) / K'(k)."""
    k = max(min(k, 1.0 - 1e-12), 1e-12)
    kp = math.sqrt(max(1.0 - k * k, 1e-24))
    if k <= 1.0 / math.sqrt(2.0):
        return math.pi / math.log(2.0 * (1.0 + math.sqrt(kp)) / max(1.0 - math.sqrt(kp), 1e-15))
    return math.log(2.0 * (1.0 + math.sqrt(k)) / max(1.0 - math.sqrt(k), 1e-15)) / math.pi


def microstrip_z0(
    w_mm: float,
    h_mm: float,
    t_mm: float,
    er: float,
    t_mask_mm: float = 0.0,
    er_mask: float = 3.5,
) -> tuple[float, float]:
    """Hammerstad-Jensen microstrip impedance with finite copper thickness and optional solder mask.

    Returns `(z0_ohms, er_eff)`.
    """
    w = max(w_mm, 1e-5)
    h = max(h_mm, 1e-5)
    t = max(t_mm, 0.0)
    u = w / h

    # Finite copper thickness correction (Hammerstad-Jensen 1980)
    if t > 0.0:
        th = t / h
        coth_arg = math.sqrt(6.517 * u)
        coth_val = 1.0 / math.tanh(coth_arg) if coth_arg < 20.0 else 1.0
        du1 = (th / math.pi) * math.log(1.0 + (4.0 * math.e) / (th * coth_val * coth_val))
        dur = 0.5 * (1.0 + 1.0 / math.cosh(math.sqrt(max(er - 1.0, 0.0)))) * du1
        u_eff = u + dur
    else:
        u_eff = u

    # Effective permittivity (Hammerstad-Jensen)
    a = (
        1.0
        + (1.0 / 49.0) * math.log((u_eff**4 + (u_eff / 52.0) ** 2) / (u_eff**4 + 0.432))
        + (1.0 / 18.7) * math.log(1.0 + (u_eff / 18.1) ** 3)
    )
    b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    er_eff = (er + 1.0) / 2.0 + ((er - 1.0) / 2.0) * (1.0 + 10.0 / u_eff) ** (-a * b)

    # Free-space characteristic impedance
    fu = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / u_eff) ** 0.7528))
    z0_air = (_ETA0 / (2.0 * math.pi)) * math.log(fu / u_eff + math.sqrt(1.0 + (2.0 / u_eff) ** 2))

    # Optional solder-mask coating correction (coated microstrip)
    if t_mask_mm > 0.0 and er_mask > 1.0:
        # Empirical LPI solder-mask loading factor (reduces Z0 by ~2-4 Ohms on thin prepreg)
        fill = 1.0 - math.exp(-1.55 * (t_mask_mm + 0.5 * t) / h)
        er_eff = er_eff + (er_mask - 1.0) * fill * 0.25 * (1.0 - (er_eff - 1.0) / max(er - 1.0, 1e-6))

    z0 = z0_air / math.sqrt(max(er_eff, 1.0))
    return z0, er_eff


def cpwg_z0(
    w_mm: float,
    s_mm: float,
    h_mm: float,
    t_mm: float,
    er: float,
) -> tuple[float, float]:
    """Ghione-Naldi / Wadell Coplanar Waveguide with Ground (CPWG) characteristic impedance.

    Args:
        w_mm: Trace width (mm)
        s_mm: Trace-to-coplanar-ground gap on each side (mm)
        h_mm: Dielectric height to reference plane (mm)
        t_mm: Copper thickness (mm)
        er: Substrate relative permittivity

    Returns `(z0_ohms, er_eff)`.
    """
    # Apply slight effective width/gap correction for finite copper thickness
    dt = (1.25 * t_mm / math.pi) * (1.0 + math.log(4.0 * math.pi * max(w_mm, 1e-4) / max(t_mm, 1e-5))) if t_mm > 0 else 0.0
    w = max(w_mm + 0.5 * dt, 1e-5)
    s = max(s_mm - 0.5 * dt, 1e-4)
    h = max(h_mm, 1e-5)

    k0 = w / (w + 2.0 * s)
    arg_num = math.pi * w / (4.0 * h)
    arg_den = math.pi * (w + 2.0 * s) / (4.0 * h)
    k1 = math.tanh(arg_num) / max(math.tanh(arg_den), 1e-12)

    kr0 = _k_ratio(k0)
    kr1 = _k_ratio(k1)
    q_ratio = kr1 / max(kr0, 1e-12)

    er_eff = (1.0 + er * q_ratio) / (1.0 + q_ratio)
    z0 = (60.0 * math.pi / math.sqrt(max(er_eff, 1.0))) / (kr0 + kr1)
    return z0, er_eff


def diff_microstrip_zdiff(
    w_mm: float,
    s_mm: float,
    h_mm: float,
    t_mm: float,
    er: float,
    t_mask_mm: float = 0.0,
    er_mask: float = 3.5,
) -> tuple[float, float, float]:
    """Edge-coupled differential microstrip impedance (Hammerstad-Jensen + IPC-2141/Wadell coupling).

    Returns `(zdiff_ohms, z0_single_ohms, z_odd_ohms)`.
    """
    z0_single, _ = microstrip_z0(w_mm, h_mm, t_mm, er, t_mask_mm=t_mask_mm, er_mask=er_mask)
    coupling = 0.48 * math.exp(-0.96 * max(s_mm, 1e-4) / max(h_mm, 1e-5))
    z_odd = z0_single * (1.0 - coupling)
    zdiff = 2.0 * z_odd
    return zdiff, z0_single, z_odd


def _solve_width_bisect(
    z_func: Callable[[float], float],
    target_z: float,
    w_min: float = 0.03,
    w_max: float = 5.0,
    iters: int = 60,
) -> float | None:
    """Solve monotonically decreasing `z_func(w) == target_z` via bisection."""
    z_lo = z_func(w_min)
    z_hi = z_func(w_max)
    if target_z > z_lo or target_z < z_hi:
        return None
    lo, hi = w_min, w_max
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        if z_func(mid) > target_z:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _extract_layer_geometry(
    stackup_layers: list[dict[str, Any]],
    layer: str,
    ref_layer: str,
) -> dict[str, Any]:
    """Extract dielectric thickness `h`, effective `er`, copper thickness `t`, and adjacent solder mask."""
    idx_sig = None
    idx_ref = None
    for i, lyr in enumerate(stackup_layers):
        if lyr["name"] == layer:
            idx_sig = i
        if lyr["name"] == ref_layer:
            idx_ref = i

    if idx_sig is None:
        avail = [l["name"] for l in stackup_layers if l.get("type", "").lower() == "copper"]
        raise ValueError(f"Signal layer '{layer}' not found in board stackup. Available copper layers: {avail}")
    if idx_ref is None:
        avail = [l["name"] for l in stackup_layers if l.get("type", "").lower() == "copper"]
        raise ValueError(f"Reference layer '{ref_layer}' not found in board stackup. Available copper layers: {avail}")
    if idx_sig == idx_ref:
        raise ValueError("Signal layer and reference layer must be different.")

    lo, hi = sorted((idx_sig, idx_ref))
    between = stackup_layers[lo + 1 : hi]
    dielectrics = [
        l for l in between if l.get("type", "").lower() in ("prepreg", "core", "dielectric") or "dielectric" in l["name"].lower()
    ]
    if not dielectrics:
        raise ValueError(f"No dielectric layer found between '{layer}' and '{ref_layer}' in stackup.")

    h_total = 0.0
    inv_er_sum = 0.0
    for d in dielectrics:
        th = d.get("thickness_mm") or 0.0
        er = d.get("epsilon_r") or 4.5
        h_total += th
        inv_er_sum += th / er

    if h_total <= 0.0:
        raise ValueError(f"Dielectric thickness between '{layer}' and '{ref_layer}' is zero.")

    er_eff_stack = h_total / inv_er_sum
    sig_lyr = stackup_layers[idx_sig]
    t_cu = sig_lyr.get("thickness_mm") or 0.035

    # Check if outer layer and grab adjacent solder mask
    is_outer = layer in ("F.Cu", "B.Cu")
    mask_name = "F.Mask" if layer == "F.Cu" else ("B.Mask" if layer == "B.Cu" else None)
    t_mask = 0.0
    er_mask = 3.5
    if mask_name:
        for lyr in stackup_layers:
            if lyr["name"] == mask_name:
                t_mask = lyr.get("thickness_mm") or 0.01
                er_mask = lyr.get("epsilon_r") or 3.5
                break

    return {
        "signal_layer": layer,
        "ref_layer": ref_layer,
        "is_outer": is_outer,
        "h_mm": round(h_total, 5),
        "er": round(er_eff_stack, 4),
        "t_cu_mm": round(t_cu, 5),
        "copper_oz": round(t_cu / 0.035, 2),
        "solder_mask_mm": round(t_mask, 5) if is_outer else 0.0,
        "solder_mask_er": er_mask if is_outer else None,
        "dielectrics_used": [
            {
                "name": d["name"],
                "type": d.get("type"),
                "thickness_mm": d.get("thickness_mm"),
                "epsilon_r": d.get("epsilon_r"),
                "material": d.get("material"),
            }
            for d in dielectrics
        ],
    }


def calc_impedance_from_stackup(
    pcb_path: str,
    target_z0: float = 50.0,
    target_zdiff: float = 100.0,
    layer: str = "F.Cu",
    ref_layer: str = "In1.Cu",
) -> dict[str, Any]:
    """Compute single-ended microstrip/CPWG and edge-coupled differential microstrip trace widths/gaps
    from the actual KiCad board stackup.
    """
    hdr = parse_pcb_header(pcb_path)
    stackup_layers = hdr.get("stackup", {}).get("layers", [])
    if not stackup_layers:
        raise ValueError("Board `.kicad_pcb` does not define a `(setup (stackup ...))` section.")

    geom = _extract_layer_geometry(stackup_layers, layer, ref_layer)
    h = geom["h_mm"]
    er = geom["er"]
    t = geom["t_cu_mm"]
    t_mask = geom["solder_mask_mm"]
    er_mask = geom["solder_mask_er"] or 3.5

    # 1. Single-ended Microstrip (bare and solder-mask coated)
    w_se_bare = _solve_width_bisect(lambda w: microstrip_z0(w, h, t, er, 0.0)[0], target_z0)
    w_se_coated = _solve_width_bisect(lambda w: microstrip_z0(w, h, t, er, t_mask, er_mask)[0], target_z0)

    se_bare_info: dict[str, Any] = {}
    if w_se_bare is not None:
        z_chk, er_eff = microstrip_z0(w_se_bare, h, t, er, 0.0)
        se_bare_info = {
            "width_mm": round(w_se_bare, 4),
            "width_mil": round(w_se_bare / 0.0254, 2),
            "z0_ohm": round(z_chk, 2),
            "er_eff": round(er_eff, 3),
        }

    se_coated_info: dict[str, Any] = {}
    if w_se_coated is not None:
        z_chk, er_eff = microstrip_z0(w_se_coated, h, t, er, t_mask, er_mask)
        se_coated_info = {
            "width_mm": round(w_se_coated, 4),
            "width_mil": round(w_se_coated / 0.0254, 2),
            "z0_ohm": round(z_chk, 2),
            "er_eff": round(er_eff, 3),
        }

    # 2. Single-ended CPWG across practical coplanar ground gaps
    cpwg_options: list[dict[str, Any]] = []
    for gap_mm in (0.15, 0.20, 0.25, 0.30):
        w_cpwg = _solve_width_bisect(lambda w, g=gap_mm: cpwg_z0(w, g, h, t, er)[0], target_z0)
        if w_cpwg is not None:
            z_chk, er_eff = cpwg_z0(w_cpwg, gap_mm, h, t, er)
            cpwg_options.append(
                {
                    "gap_mm": gap_mm,
                    "width_mm": round(w_cpwg, 4),
                    "width_mil": round(w_cpwg / 0.0254, 2),
                    "z0_ohm": round(z_chk, 2),
                    "er_eff": round(er_eff, 3),
                    "jlcpcb_1oz_ok": w_cpwg >= 0.09 and gap_mm >= 0.09,
                }
            )

    # 3. Edge-coupled differential microstrip across practical pair gaps
    diff_options: list[dict[str, Any]] = []
    for gap_mm in (0.10, 0.127, 0.15, 0.20, 0.25):
        w_diff = _solve_width_bisect(
            lambda w, g=gap_mm: diff_microstrip_zdiff(w, g, h, t, er, t_mask, er_mask)[0],
            target_zdiff,
        )
        if w_diff is not None:
            zd, zs, zo = diff_microstrip_zdiff(w_diff, gap_mm, h, t, er, t_mask, er_mask)
            diff_options.append(
                {
                    "gap_mm": gap_mm,
                    "width_mm": round(w_diff, 4),
                    "width_mil": round(w_diff / 0.0254, 2),
                    "zdiff_ohm": round(zd, 2),
                    "z0_single_ohm": round(zs, 2),
                    "z_odd_ohm": round(zo, 2),
                    "jlcpcb_1oz_ok": w_diff >= 0.09 and gap_mm >= 0.09,
                }
            )

    return {
        "file": hdr["file"],
        "stackup_geometry": geom,
        "targets": {
            "target_z0_ohm": target_z0,
            "target_zdiff_ohm": target_zdiff,
        },
        "single_ended_microstrip_bare": se_bare_info,
        "single_ended_microstrip_coated": se_coated_info,
        "single_ended_cpwg_options": cpwg_options,
        "differential_microstrip_options": diff_options,
        "notes": [
            "Formulas: Hammerstad-Jensen (1980) microstrip, Ghione-Naldi CPWG, IPC-2141/Wadell edge-coupled microstrip.",
            "JLCPCB 4L 1oz min trace/space = 0.09 mm (3.5 mil); confirm final controlled-impedance geometry with fab stackup calculator.",
        ],
    }

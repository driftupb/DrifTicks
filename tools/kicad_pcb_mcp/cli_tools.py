"""Read-only `kicad-cli` wrappers for DRC auditing and layer PNG rendering."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from .kicad_env import (
    find_kicad_cli,
    get_scratch_dir,
    resolve_pcb_path,
    run_kicad_cli,
    stage_kicad_project,
)
from .pcbnew_bridge import load_board_snapshot

_MM_TO_PT = 72.0 / 25.4


def run_drc_summary(
    pcb_path: str,
    severity: str = "all",
    max_violations: int = 50,
    max_unconnected: int = 25,
) -> dict[str, Any]:
    """Run `kicad-cli pcb drc --format json --severity-all` into a temp file and return a compact summary.

    Strictly read-only on `.kicad_pcb` (never uses `--save-board`).
    """
    resolved = resolve_pcb_path(pcb_path)
    kicad_cli = find_kicad_cli()
    if not kicad_cli:
        raise RuntimeError("`kicad-cli` not found. Install KiCad 10 or set KICAD_CLI_PATH.")

    sev_filter = severity.strip().lower()
    if sev_filter not in ("all", "error", "warning"):
        raise ValueError("severity must be one of: 'all', 'error', 'warning'")

    scratch = get_scratch_dir("drc")

    with stage_kicad_project(resolved, temp_parent=scratch, prefix="stage_drc_") as (staged_pcb, stage_dir):
        out_json = stage_dir / f"drc_{resolved.stem}_{uuid.uuid4().hex[:8]}.json"
        proc = run_kicad_cli(
            [
                "pcb",
                "drc",
                "--format",
                "json",
                "--severity-all",
                "--units",
                "mm",
                "-o",
                str(out_json),
                str(staged_pcb),
            ],
            kicad_cli=kicad_cli,
            timeout=120,
            cwd=stage_dir,
        )
        if proc.returncode != 0 or not out_json.is_file():
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"kicad-cli pcb drc failed (exit {proc.returncode}): {err}")

        report = json.loads(out_json.read_text(encoding="utf-8"))

    raw_violations = report.get("violations") or []
    raw_unconnected = report.get("unconnected_items") or []
    raw_exclusions = report.get("exclusions") or []

    # Tally severities and rule IDs across all violations
    sev_counts: Counter[str] = Counter()
    rule_counts: Counter[str] = Counter()
    rule_meta: dict[str, dict[str, Any]] = {}

    filtered_violations: list[dict[str, Any]] = []
    for v in raw_violations:
        v_sev = (v.get("severity") or "error").lower()
        v_type = v.get("type") or "unknown"
        sev_counts[v_sev] += 1

        if sev_filter != "all" and v_sev != sev_filter:
            continue

        rule_counts[v_type] += 1
        if v_type not in rule_meta:
            rule_meta[v_type] = {
                "severity": v_sev,
                "sample_description": v.get("description") or "",
            }

        if len(filtered_violations) < max_violations:
            items_compact = []
            for it in (v.get("items") or [])[:4]:
                pos = it.get("pos") or {}
                items_compact.append(
                    {
                        "description": it.get("description") or "",
                        "x_mm": round(float(pos["x"]), 3) if "x" in pos else None,
                        "y_mm": round(float(pos["y"]), 3) if "y" in pos else None,
                    }
                )
            filtered_violations.append(
                {
                    "rule_id": v_type,
                    "severity": v_sev,
                    "description": v.get("description") or "",
                    "items": items_compact,
                }
            )

    by_rule = [
        {
            "rule_id": rid,
            "count": cnt,
            "severity": rule_meta[rid]["severity"],
            "sample_description": rule_meta[rid]["sample_description"],
        }
        for rid, cnt in rule_counts.most_common()
    ]

    unconnected_compact: list[dict[str, Any]] = []
    for u in raw_unconnected[:max_unconnected]:
        items_compact = []
        for it in (u.get("items") or [])[:2]:
            pos = it.get("pos") or {}
            items_compact.append(
                {
                    "description": it.get("description") or "",
                    "x_mm": round(float(pos["x"]), 3) if "x" in pos else None,
                    "y_mm": round(float(pos["y"]), 3) if "y" in pos else None,
                }
            )
        unconnected_compact.append(
            {
                "description": u.get("description") or "",
                "items": items_compact,
            }
        )

    return {
        "file": str(resolved),
        "kicad_version": report.get("kicad_version"),
        "severity_filter": sev_filter,
        "summary": {
            "total_violations": len(raw_violations),
            "error_count": sev_counts.get("error", 0),
            "warning_count": sev_counts.get("warning", 0),
            "exclusion_count": len(raw_exclusions),
            "unconnected_count": len(raw_unconnected),
        },
        "by_rule": by_rule,
        "violations_returned": len(filtered_violations),
        "violations_truncated": sum(rule_counts.values()) > len(filtered_violations),
        "violations": filtered_violations,
        "unconnected_returned": len(unconnected_compact),
        "unconnected_truncated": len(raw_unconnected) > len(unconnected_compact),
        "unconnected_items": unconnected_compact,
    }


def export_layer_png(
    pcb_path: str,
    layers: str | list[str],
    bbox: list[float] | None = None,
    dpi: int = 150,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Export selected PCB layers via `kicad-cli pcb export pdf` and render a crisp PNG via PyMuPDF (`fitz`).

    Args:
        pcb_path: Path to `.kicad_pcb` (strictly read-only).
        layers: Comma-separated layer string (e.g. `"F.Cu,Edge.Cuts"`) or list of layer names.
        bbox: Optional crop box `[xmin, ymin, xmax, ymax]` in mm (KiCad PCB coordinates).
              When omitted, automatically crops to the board outline bbox with a 3 mm margin.
        dpi: Render resolution in DPI (default 150).
        out_png: Optional destination PNG path; defaults to a file in the scratch/temp directory.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError("PyMuPDF (`fitz`) is required for PNG rendering. Install `PyMuPDF>=1.24.0`.") from exc

    resolved = resolve_pcb_path(pcb_path)
    kicad_cli = find_kicad_cli()
    if not kicad_cli:
        raise RuntimeError("`kicad-cli` not found. Install KiCad 10 or set KICAD_CLI_PATH.")

    if isinstance(layers, list):
        layer_list = [str(l).strip() for l in layers if str(l).strip()]
    else:
        layer_list = [s.strip() for s in str(layers).split(",") if s.strip()]
    if not layer_list:
        raise ValueError("At least one layer must be specified (e.g. 'F.Cu,Edge.Cuts').")
    layers_arg = ",".join(layer_list)

    if dpi < 36 or dpi > 1200:
        raise ValueError("dpi must be between 36 and 1200.")

    scratch = get_scratch_dir("renders")

    if out_png:
        png_path = Path(out_png).expanduser().resolve()
        png_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        safe_layers = "_".join(layer_list[:4]).replace(".", "")
        png_path = scratch / f"{resolved.stem}_{safe_layers}_{dpi}dpi_{uuid.uuid4().hex[:6]}.png"

    with stage_kicad_project(resolved, temp_parent=scratch, prefix="stage_pdf_") as (staged_pcb, stage_dir):
        temp_pdf = stage_dir / f"export_{resolved.stem}_{uuid.uuid4().hex[:8]}.pdf"
        proc = run_kicad_cli(
            [
                "pcb",
                "export",
                "pdf",
                "--mode-single",
                "--scale",
                "1",
                "--no-property-popups",
                "--layers",
                layers_arg,
                "-o",
                str(temp_pdf),
                str(staged_pcb),
            ],
            kicad_cli=kicad_cli,
            timeout=120,
            cwd=stage_dir,
        )
        if proc.returncode != 0 or not temp_pdf.is_file():
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"kicad-cli pcb export pdf failed (exit {proc.returncode}): {err}")

        doc = fitz.open(str(temp_pdf))
        try:
            page = doc[0]
            page_rect = page.rect
            crop_mm: list[float] | None = None

            if bbox is not None:
                if len(bbox) != 4:
                    raise ValueError("bbox must be [xmin, ymin, xmax, ymax] in mm.")
                x0, y0, x1, y1 = [float(v) for v in bbox]
                if x1 <= x0 or y1 <= y0:
                    raise ValueError("bbox must satisfy xmax > xmin and ymax > ymin.")
                crop_mm = [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)]
                clip = fitz.Rect(x0 * _MM_TO_PT, y0 * _MM_TO_PT, x1 * _MM_TO_PT, y1 * _MM_TO_PT) & page_rect
            else:
                # Auto-crop to board outline bbox + 3 mm margin when available
                try:
                    snap = load_board_snapshot(str(resolved))
                    bb = snap.get("board_bbox_mm")
                except Exception:
                    bb = None
                if bb:
                    margin = 3.0
                    x0, y0, x1, y1 = bb[0] - margin, bb[1] - margin, bb[2] + margin, bb[3] + margin
                    crop_mm = [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)]
                    clip = fitz.Rect(x0 * _MM_TO_PT, y0 * _MM_TO_PT, x1 * _MM_TO_PT, y1 * _MM_TO_PT) & page_rect
                else:
                    clip = page_rect

            if clip.is_empty:
                clip = page_rect

            pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
            pix.save(str(png_path))
            width_px, height_px = pix.width, pix.height
            page_w_mm = round(page_rect.width / _MM_TO_PT, 2)
            page_h_mm = round(page_rect.height / _MM_TO_PT, 2)
        finally:
            doc.close()

    return {
        "file": str(resolved),
        "png_path": str(png_path),
        "layers": layer_list,
        "dpi": dpi,
        "width_px": width_px,
        "height_px": height_px,
        "crop_bbox_mm": crop_mm,
        "page_size_mm": [page_w_mm, page_h_mm],
    }

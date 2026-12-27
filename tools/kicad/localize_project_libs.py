#!/usr/bin/env python3
"""Localize used built-in KiCad footprints & 3D models into a self-contained project library.

Dry-run by default: reports planned footprint copies, 3D model copies, rewritten
`${KIPRJMOD}` model links, and missing/broken built-in models without touching disk.
Pass `--apply` to execute the planned copies and writes atomically.

Usage:
  python tools/kicad/localize_project_libs.py \\
      --pcb path/to/board.kicad_pcb \\
      --dest-pretty path/to/libraries/MyProject.pretty \\
      --dest-3d-dir path/to/libraries/3dmodels \\
      --library-name MyProject
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from tools.kicad_common.kicad_env import find_kicad_share_dir
from tools.kicad_common.sexp import dump, parse, quoted, value

_PCB_FP_RE = re.compile(r'\(footprint\s+"([^":]+:[^"]+)"')
_SCH_FP_RE = re.compile(r'\(property\s+"Footprint"\s+"([^":]+:[^"]+)"')
_3D_VAR_RE = re.compile(r"\$\{KICAD\d+_3DMODEL_DIR\}")


def discover_used_footprints(
    pcb_paths: list[Path],
    sch_paths: list[Path],
    explicit_ids: list[str],
) -> set[str]:
    """Collect unique `Lib:Footprint` identifiers referenced across PCB/schematic inputs."""
    found: set[str] = {fp.strip() for fp in explicit_ids if ":" in fp}
    for p in pcb_paths:
        txt = p.read_text(encoding="utf-8", errors="replace")
        found.update(m.group(1) for m in _PCB_FP_RE.finditer(txt))
    for s in sch_paths:
        if s.is_dir():
            files = sorted(s.glob("*.kicad_sch"))
        else:
            files = [s]
        for sf in files:
            txt = sf.read_text(encoding="utf-8", errors="replace")
            found.update(m.group(1) for m in _SCH_FP_RE.finditer(txt))
    return found


def plan_localization(
    fp_ids: set[str],
    *,
    library_name: str,
    dest_pretty: Path,
    dest_3d_dir: Path,
    model_prefix: str,
    kicad_fp_dir: Path,
    kicad_3d_dir: Path,
    overwrite: bool = False,
    drop_broken_models: bool = False,
) -> dict[str, Any]:
    """Plan all footprint and 3D model copies in memory without modifying disk."""
    fp_remap: dict[str, str] = {}
    planned_fps: list[dict[str, Any]] = []
    planned_models: dict[str, Path] = {}
    missing_fps: list[str] = []
    missing_models: list[dict[str, str]] = []
    skipped_local: list[str] = []

    for fp_id in sorted(fp_ids):
        lib, name = fp_id.split(":", 1)
        if lib == library_name:
            fp_remap[fp_id] = fp_id
            skipped_local.append(fp_id)
            continue

        src_fp = kicad_fp_dir / f"{lib}.pretty" / f"{name}.kicad_mod"
        if not src_fp.is_file():
            missing_fps.append(fp_id)
            continue

        dst_fp = dest_pretty / f"{name}.kicad_mod"
        tree = parse(src_fp.read_text(encoding="utf-8-sig"))
        new_children: list[Any] = []
        rewritten_models: list[str] = []

        for node in tree:
            if isinstance(node, list) and node and node[0] == "model":
                raw_mpath = value(node[1])
                resolved_str = _3D_VAR_RE.sub(str(kicad_3d_dir), raw_mpath)
                src_m = Path(resolved_str)
                if not src_m.is_file() and src_m.suffix.lower() == ".wrl":
                    step_alt = src_m.with_suffix(".step")
                    if step_alt.is_file():
                        src_m = step_alt
                if src_m.is_file():
                    planned_models.setdefault(src_m.name, src_m)
                    new_uri = f"{model_prefix.rstrip('/')}/{src_m.name}"
                    node[1] = quoted(new_uri)
                    rewritten_models.append(new_uri)
                    new_children.append(node)
                else:
                    missing_models.append({"footprint": fp_id, "raw_model": raw_mpath})
                    if not drop_broken_models:
                        new_children.append(node)
            else:
                new_children.append(node)

        tree[:] = new_children
        content = dump(tree) + "\n"
        exists = dst_fp.is_file()
        status = "overwrite" if (exists and overwrite) else ("exists_skip" if exists else "copy")
        planned_fps.append(
            {
                "fp_id": fp_id,
                "name": name,
                "src": str(src_fp),
                "dst": str(dst_fp),
                "status": status,
                "models": rewritten_models,
                "_content": content,
            }
        )
        fp_remap[fp_id] = f"{library_name}:{name}"

    model_plan: list[dict[str, str]] = []
    for mname, src_m in sorted(planned_models.items()):
        dst_m = dest_3d_dir / mname
        exists = dst_m.is_file()
        status = "overwrite" if (exists and overwrite) else ("exists_skip" if exists else "copy")
        model_plan.append({"name": mname, "src": str(src_m), "dst": str(dst_m), "status": status})

    return {
        "library_name": library_name,
        "dest_pretty": str(dest_pretty),
        "dest_3d_dir": str(dest_3d_dir),
        "model_prefix": model_prefix,
        "total_input_footprints": len(fp_ids),
        "skipped_already_local": skipped_local,
        "planned_footprints": planned_fps,
        "planned_models": model_plan,
        "missing_footprints": missing_fps,
        "missing_models": missing_models,
        "fp_remap": fp_remap,
    }


def apply_localization(plan: dict[str, Any]) -> tuple[int, int]:
    """Execute planned copies atomically and return `(footprints_written, models_copied)`."""
    dest_pretty = Path(plan["dest_pretty"])
    dest_3d = Path(plan["dest_3d_dir"])
    dest_pretty.mkdir(parents=True, exist_ok=True)
    dest_3d.mkdir(parents=True, exist_ok=True)

    fp_written = 0
    for item in plan["planned_footprints"]:
        if item["status"] == "exists_skip":
            continue
        dst = Path(item["dst"])
        tmp = dst.with_name(dst.name + ".localize-tmp")
        try:
            tmp.write_text(item["_content"], encoding="utf-8")
            os.replace(tmp, dst)
            fp_written += 1
        finally:
            tmp.unlink(missing_ok=True)

    models_copied = 0
    for item in plan["planned_models"]:
        if item["status"] == "exists_skip":
            continue
        shutil.copy2(item["src"], item["dst"])
        models_copied += 1

    return fp_written, models_copied


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Localize used built-in KiCad footprints & 3D models into a self-contained project library (dry-run by default)."
    )
    p.add_argument("--pcb", type=Path, action="append", default=[], help="Source .kicad_pcb file(s) to scan (read-only)")
    p.add_argument("--sch", type=Path, action="append", default=[], help="Source .kicad_sch file(s) or schematic folder(s) to scan (read-only)")
    p.add_argument("--footprint", action="append", default=[], help="Explicit Lib:Footprint ID(s) to localize")
    p.add_argument("--dest-pretty", type=Path, required=True, help="Destination project .pretty directory")
    p.add_argument("--dest-3d-dir", type=Path, required=True, help="Destination project 3dmodels directory")
    p.add_argument("--library-name", default=None, help="Project library nickname (default: inferred from --dest-pretty stem)")
    p.add_argument(
        "--model-prefix",
        default="${KIPRJMOD}/../libraries/kicad/3dmodels",
        help="Portable KiCad 3D model path prefix (default: ${KIPRJMOD}/../libraries/kicad/3dmodels)",
    )
    p.add_argument("--kicad-fp-dir", type=Path, default=None, help="Override KiCad built-in footprints directory")
    p.add_argument("--kicad-3d-dir", type=Path, default=None, help="Override KiCad built-in 3dmodels directory")
    p.add_argument("--remap-json", type=Path, default=None, help="Optional JSON path to write old->new footprint remap table")
    p.add_argument("--drop-broken-models", action="store_true", help="Remove broken built-in (model ...) links when copying")
    p.add_argument("--overwrite", action="store_true", help="Overwrite existing footprints/models in destination")
    p.add_argument("--apply", action="store_true", help="Actually write files (omit for dry-run preview)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not (args.pcb or args.sch or args.footprint):
        print("ERROR: Specify at least one --pcb, --sch, or --footprint source.", file=sys.stderr)
        return 2

    lib_name = args.library_name or args.dest_pretty.stem
    kicad_fp_dir = args.kicad_fp_dir or find_kicad_share_dir("footprints", "KICAD10_FOOTPRINT_DIR")
    kicad_3d_dir = args.kicad_3d_dir or find_kicad_share_dir("3dmodels", "KICAD10_3DMODEL_DIR")

    fp_ids = discover_used_footprints(args.pcb, args.sch, args.footprint)
    plan = plan_localization(
        fp_ids,
        library_name=lib_name,
        dest_pretty=args.dest_pretty.resolve(),
        dest_3d_dir=args.dest_3d_dir.resolve(),
        model_prefix=args.model_prefix,
        kicad_fp_dir=kicad_fp_dir,
        kicad_3d_dir=kicad_3d_dir,
        overwrite=args.overwrite,
        drop_broken_models=args.drop_broken_models,
    )

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] Library: {lib_name} | Scanned {plan['total_input_footprints']} unique footprint(s)")
    print(f"  Already local:    {len(plan['skipped_already_local'])}")
    print(f"  To localize:      {len(plan['planned_footprints'])} footprint(s), {len(plan['planned_models'])} 3D model(s)")
    if plan["missing_footprints"]:
        print(f"  Missing built-in: {len(plan['missing_footprints'])} -> {plan['missing_footprints'][:8]}")
    if plan["missing_models"]:
        print(f"  Broken 3D links:  {len(plan['missing_models'])}")

    if args.apply:
        fp_n, m_n = apply_localization(plan)
        print(f"Written {fp_n} footprint(s) and copied {m_n} 3D model(s).")
        if args.remap_json:
            args.remap_json.parent.mkdir(parents=True, exist_ok=True)
            args.remap_json.write_text(json.dumps(plan["fp_remap"], indent=2) + "\n", encoding="utf-8")
            print(f"Saved remap JSON: {args.remap_json}")
    else:
        print("Dry-run complete (no files written). Re-run with --apply to write.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

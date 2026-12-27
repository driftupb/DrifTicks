"""Dry-run vendor LIB_*.zip import planner reusing organize_kicad_libs.py."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZipFile

from tools.kicad import organize_kicad_libs as _okl


def _infer_library_name(target_lib_dir: Path) -> str:
    """Infer a project library nickname from `target_lib_dir`, falling back to `'project'`."""
    if target_lib_dir.is_dir():
        sym_files = sorted(target_lib_dir.glob("*.kicad_sym"))
        if len(sym_files) == 1:
            return sym_files[0].stem
        pretty_dirs = sorted(p for p in target_lib_dir.glob("*.pretty") if p.is_dir())
        if len(pretty_dirs) == 1:
            return pretty_dirs[0].stem
    for ancestor in (target_lib_dir, *target_lib_dir.parents[:3]):
        if ancestor.is_dir():
            pros = sorted(ancestor.glob("*.kicad_pro"))
            if len(pros) == 1:
                return pros[0].stem
    return "project"


def plan_vendor_zip_import(
    zip_path: str,
    target_lib_dir: str,
    library_name: str | None = None,
    model_prefix: str = "${KIPRJMOD}/../libraries/kicad/3dmodels",
) -> dict[str, Any]:
    """Strictly read-only dry-run preview of a SamacSys/Mouser `LIB_*.zip` (or dir of ZIPs).

    Inspects symbols, footprints, and 3D models inside the archive(s), applies
    `organize_kicad_libs` normalization in memory, and checks for conflicts against
    `target_lib_dir` without writing any files.

    When `library_name` is None or empty, automatically infers the library name from
    an existing `.kicad_sym` / `.pretty` in `target_lib_dir` (or falls back to `"project"`).
    """
    src = Path(zip_path)
    if not src.exists():
        raise FileNotFoundError(f"ZIP path not found: {zip_path}")
    tdir = Path(target_lib_dir)
    resolved_lib_name = (library_name or "").strip() or _infer_library_name(tdir)
    archives = [src] if src.is_file() else sorted(src.glob("LIB_*.zip"))
    if not archives:
        return {
            "dry_run": True,
            "source": str(src.resolve()),
            "target_lib_dir": str(tdir.resolve()),
            "library_name": resolved_lib_name,
            "archive_count": 0,
            "archives": [],
        }

    sym_lib_path = tdir / f"{resolved_lib_name}.kicad_sym"
    pretty_dir = tdir / f"{resolved_lib_name}.pretty"
    models_dir = tdir / "3dmodels"

    existing_syms: set[str] = set()
    if sym_lib_path.is_file():
        stree = _okl.parse(sym_lib_path.read_text(encoding="utf-8-sig"))
        existing_syms = {_okl.value(s[1]) for s in _okl.children(stree, "symbol")}

    archive_reports: list[dict[str, Any]] = []
    for ap in archives:
        symbols_out: list[dict[str, Any]] = []
        footprints_out: list[dict[str, Any]] = []
        models_out: list[dict[str, Any]] = []
        conflicts: list[str] = []

        with ZipFile(ap) as zf:
            assets: dict[str, bytes] = {}
            for info in zf.infolist():
                pp = PurePosixPath(info.filename.replace("\\", "/"))
                if pp.is_absolute() or ".." in pp.parts or any(":" in part for part in pp.parts):
                    conflicts.append(f"Unsafe ZIP member skipped: {info.filename}")
                    continue
                if info.is_dir():
                    continue
                folders = {part.casefold() for part in pp.parts[:-1]}
                suf = pp.suffix.lower()
                if ("kicad" in folders and suf in {".kicad_sym", ".kicad_mod"}) or (
                    "3d" in folders and suf in {".stp", ".step", ".wrl"}
                ):
                    assets[info.filename] = zf.read(info)

        model_names: dict[str, str] = {}
        for name, data in assets.items():
            pp = PurePosixPath(name.replace("\\", "/"))
            if pp.suffix.lower() in {".stp", ".step", ".wrl"}:
                model_names[pp.name.casefold()] = pp.name
                dst = models_dir / pp.name
                status = "exists_identical" if (dst.is_file() and dst.read_bytes() == data) else (
                    "conflict_differs" if dst.is_file() else "new"
                )
                if status == "conflict_differs":
                    conflicts.append(f"3D model differs on disk: {dst}")
                models_out.append({"filename": pp.name, "bytes": len(data), "status": status})

        fp_names: set[str] = set()
        for name, data in assets.items():
            pp = PurePosixPath(name.replace("\\", "/"))
            if pp.suffix.lower() == ".kicad_mod":
                mod = _okl.parse(data.decode("utf-8-sig"))
                fp_name = _okl.value(mod[1])
                fp_names.add(fp_name)
                _okl.normalize_footprint(mod, model_names, model_prefix)
                dst = pretty_dir / f"{fp_name}.kicad_mod"
                status = "conflict_exists" if dst.is_file() else "new"
                if status == "conflict_exists":
                    conflicts.append(f"Footprint already exists: {dst}")
                pads = _okl.children(mod, "pad")
                m_links = [_okl.value(m[1]) for m in _okl.children(mod, "model")]
                footprints_out.append(
                    {
                        "name": fp_name,
                        "pad_count": len(pads),
                        "models": m_links,
                        "status": status,
                    }
                )

        for name, data in assets.items():
            pp = PurePosixPath(name.replace("\\", "/"))
            if pp.suffix.lower() == ".kicad_sym":
                lib = _okl.parse(data.decode("utf-8-sig"))
                for sym in _okl.children(lib, "symbol"):
                    sname = _okl.value(sym[1])
                    if fp_names:
                        try:
                            _okl.normalize_symbol(sym, fp_names, resolved_lib_name)
                        except ValueError as exc:
                            conflicts.append(str(exc))
                    props = {_okl.value(p[1]): _okl.value(p[2]) for p in _okl.children(sym, "property")}
                    pin_count = sum(1 for n in _okl.walk(sym) if isinstance(n, list) and n and n[0] == "pin")
                    status = "conflict_exists" if sname in existing_syms else "new"
                    if status == "conflict_exists":
                        conflicts.append(f"Symbol already exists in {sym_lib_path.name}: {sname}")
                    symbols_out.append(
                        {
                            "name": sname,
                            "pin_count": pin_count,
                            "footprint": props.get("Footprint", ""),
                            "mpn": props.get("MPN", ""),
                            "status": status,
                        }
                    )

        archive_reports.append(
            {
                "archive": ap.name,
                "symbols": symbols_out,
                "footprints": footprints_out,
                "models": models_out,
                "conflicts": conflicts,
            }
        )

    return {
        "dry_run": True,
        "source": str(src.resolve()),
        "target_lib_dir": str(tdir.resolve()),
        "library_name": resolved_lib_name,
        "model_prefix": model_prefix,
        "archive_count": len(archive_reports),
        "archives": archive_reports,
    }

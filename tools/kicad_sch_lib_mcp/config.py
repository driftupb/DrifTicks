"""KiCad 10 path discovery, S-expression helper imports, and temp-dir management."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from tools.kicad_common.kicad_env import (
    DEFAULT_KICAD_ROOT,
    find_kicad_share_dir,
    require_kicad_cli as find_kicad_cli,
    run_kicad_cli,
    stage_kicad_project,
)
from tools.kicad_common.sexp import children, dump, parse, quoted, value, walk


def get_builtin_symbols_dir() -> Path:
    return find_kicad_share_dir("symbols", "KICAD10_SYMBOL_DIR")


def get_builtin_footprints_dir() -> Path:
    return find_kicad_share_dir("footprints", "KICAD10_FOOTPRINT_DIR")


def get_builtin_3dmodels_dir() -> Path:
    return find_kicad_share_dir("3dmodels", "KICAD10_3DMODEL_DIR")


def get_mcp_temp_dir() -> Path:
    base = Path(os.environ.get("KICAD_MCP_TEMP_DIR") or (Path(tempfile.gettempdir()) / "kicad_sch_lib_mcp"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def infer_kiprjmod(pretty_dir: Path) -> Path | None:
    """Best-effort inference of ${KIPRJMOD} from a project .pretty directory."""
    pretty_dir = pretty_dir.resolve()
    # Walk up up to 4 levels looking for a directory containing fp-lib-table or .kicad_pro
    for parent in [pretty_dir.parent, *pretty_dir.parents[:3]]:
        if (parent / "fp-lib-table").exists() or any(parent.glob("*.kicad_pro")):
            return parent
        # Also check sibling directories under hardware/ (e.g. hardware/DriftTicks-REV1 vs hardware/libraries/kicad/DrifTicks.pretty)
        if parent.is_dir():
            for child in parent.iterdir():
                if child.is_dir() and ((child / "fp-lib-table").exists() or any(child.glob("*.kicad_pro"))):
                    return child
    return None


def resolve_model_path(raw_path: str, kiprjmod_dir: Path | None = None) -> tuple[str, bool, bool]:
    """Resolve KiCad 3D model path variables.

    Returns (resolved_path_str, exists_on_disk, is_absolute_unportable).
    """
    uses_var = "${" in raw_path
    is_abs = (not uses_var) and (
        raw_path.startswith("/")
        or (len(raw_path) >= 2 and raw_path[1] == ":")
        or raw_path.startswith("\\\\")
    )
    resolved = raw_path
    if kiprjmod_dir is not None:
        resolved = resolved.replace("${KIPRJMOD}", str(kiprjmod_dir.resolve()))
    builtin_3d = str(get_builtin_3dmodels_dir())
    for var in (
        "${KICAD10_3DMODEL_DIR}",
        "${KICAD9_3DMODEL_DIR}",
        "${KICAD8_3DMODEL_DIR}",
        "${KICAD7_3DMODEL_DIR}",
        "${KICAD6_3DMODEL_DIR}",
    ):
        resolved = resolved.replace(var, builtin_3d)
    p = Path(resolved)
    exists = ("${" not in resolved) and p.is_file()
    return str(p), exists, is_abs

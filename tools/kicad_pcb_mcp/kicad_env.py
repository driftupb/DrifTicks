"""KiCad 10 environment discovery, read-only path validation, and scratch directory helpers."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from tools.kicad_common.kicad_env import (
    KICAD_VERSIONS as _KICAD_VERSIONS,
    find_kicad_cli,
    find_kicad_python,
    run_kicad_cli,
    stage_kicad_project,
)


def resolve_pcb_path(pcb_path: str) -> Path:
    """Resolve and validate a `.kicad_pcb` path (strictly read-only)."""
    p = Path(pcb_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"KiCad PCB file not found: {p}")
    if p.suffix.lower() != ".kicad_pcb":
        raise ValueError(f"Expected a .kicad_pcb file, got: {p.name}")
    return p


def resolve_pro_and_pcb(path_str: str) -> tuple[Path | None, Path | None]:
    """Accept either `.kicad_pcb` or `.kicad_pro` and return `(pro_path, pcb_path)`."""
    p = Path(path_str).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"KiCad file not found: {p}")

    suffix = p.suffix.lower()
    if suffix == ".kicad_pro":
        pcb = p.with_suffix(".kicad_pcb")
        return p, (pcb if pcb.is_file() else None)
    if suffix == ".kicad_pcb":
        pro = p.with_suffix(".kicad_pro")
        return (pro if pro.is_file() else None), p

    raise ValueError(f"Expected a .kicad_pcb or .kicad_pro file, got: {p.name}")


def get_scratch_dir(subdir: str = "") -> Path:
    """Return a writable temporary/scratch directory for intermediate CLI outputs."""
    base = Path(os.environ.get("KICAD_PCB_MCP_TEMP_DIR") or (Path(tempfile.gettempdir()) / "kicad_pcb_mcp"))
    target = base / subdir if subdir else base
    target.mkdir(parents=True, exist_ok=True)
    return target

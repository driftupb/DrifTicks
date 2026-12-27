"""Subprocess bridge to KiCad 10's bundled Python (`pcbnew`) with mtime-based read-only caching."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .kicad_env import find_kicad_python, resolve_pcb_path

_WORKER_SCRIPT = Path(__file__).resolve().parent / "pcbnew_worker.py"

# Cache keyed by (resolved_path_str, mtime_ns, size_bytes)
_BOARD_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def load_board_snapshot(pcb_path: str, *, use_cache: bool = True) -> dict[str, Any]:
    """Load a full read-only board geometry snapshot via KiCad's bundled Python `pcbnew`."""
    resolved = resolve_pcb_path(pcb_path)
    st = resolved.stat()
    cache_key = (str(resolved), st.st_mtime_ns, st.st_size)

    if use_cache and cache_key in _BOARD_CACHE:
        return _BOARD_CACHE[cache_key]

    kicad_py = find_kicad_python()
    if not kicad_py:
        raise RuntimeError(
            "KiCad bundled Python (`pcbnew`) not found. Install KiCad 10 or set KICAD_PYTHON_PATH."
        )

    proc = subprocess.run(
        [kicad_py, str(_WORKER_SCRIPT), str(resolved)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"KiCad pcbnew worker failed (exit {proc.returncode}): {err}")

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from pcbnew worker: {exc}") from exc

    # Keep cache bounded
    if len(_BOARD_CACHE) >= 8:
        _BOARD_CACHE.clear()
    _BOARD_CACHE[cache_key] = data
    return data

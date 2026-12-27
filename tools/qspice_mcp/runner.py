"""QSPICE64 executable discovery, `.cir` listing, and headless simulation runner.

Reuses the exact QSPICE executable discovery and CLI invocation flags from
`hardware/sim/qspice/run_qspice_sims.py` while keeping all generated artifacts
(`.qraw`, `.log`, temp `.cir` copies) isolated in a scratch/output directory
so original `.cir` netlists and source directories are never silently modified.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any

from .qraw import load_qraw

_ANALYSIS_RE = re.compile(
    r"^\s*\.(tran|ac|dc|op|step|noise|tf)\b(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_PARAM_RE = re.compile(r"^\s*\.param\s+(.+)$", re.IGNORECASE | re.MULTILINE)

_ERROR_PATTERNS = re.compile(
    r"(fatal|error|timestep too small|singular matrix|did not converge|convergence|"
    r"unknown subcircuit|can't find|cannot open|syntax error|abort)",
    re.IGNORECASE,
)
_WARNING_PATTERNS = re.compile(r"(warning|ignored|floating node|trouble)", re.IGNORECASE)
_ELAPSED_RE = re.compile(r"Total elapsed time:\s*([0-9.eE+-]+\s*\S*)", re.IGNORECASE)


def find_qspice_exe() -> Path | None:
    """Locate `QSPICE64.exe` (or `QSPICE80.exe`) via env override, PATH, or standard install paths."""
    for env_var in ("QSPICE_EXE", "QSPICE64_PATH"):
        val = os.environ.get(env_var)
        if val:
            p = Path(val).expanduser()
            if p.is_file():
                return p.resolve()

    for cmd in ("QSPICE64.exe", "QSPICE64", "QSPICE80.exe", "QSPICE80"):
        found = shutil.which(cmd)
        if found:
            return Path(found).resolve()

    candidates = [
        Path(r"C:\Program Files\QSpice\QSPICE64.exe"),
        Path(r"C:\Program Files\QSpice\QSPICE80.exe"),
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "QSpice" / "QSPICE64.exe")

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    return None


def default_sim_dir() -> Path:
    """Return the default simulation directory (`hardware/sim/qspice` if present, else CWD)."""
    env_dir = os.environ.get("QSPICE_SIM_DIR")
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        if p.is_dir():
            return p

    # Repo layout: <repo>/tools/qspice_mcp/runner.py -> <repo>/hardware/sim/qspice
    repo_root = Path(__file__).resolve().parents[2]
    repo_sim = repo_root / "hardware" / "sim" / "qspice"
    if repo_sim.is_dir():
        return repo_sim

    return Path.cwd()


def resolve_out_dir(out_dir: str | Path | None = None) -> Path:
    """Resolve and create the scratch/output directory for QSPICE runs and plots."""
    if out_dir is not None:
        target = Path(out_dir).expanduser().resolve()
    elif os.environ.get("QSPICE_MCP_OUT_DIR"):
        target = Path(os.environ["QSPICE_MCP_OUT_DIR"]).expanduser().resolve()
    else:
        target = Path(tempfile.gettempdir()) / "qspice_mcp"
    target.mkdir(parents=True, exist_ok=True)
    return target


def parse_cir_metadata(cir_path: Path) -> dict[str, Any]:
    """Extract compact metadata (title, analysis types, directives, params) from a `.cir` file."""
    text = cir_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    title = ""
    for line in lines:
        stripped = line.strip()
        if stripped:
            title = stripped.lstrip("*").strip()
            break

    analyses: list[str] = []
    directives: list[str] = []
    for m in _ANALYSIS_RE.finditer(text):
        kind = f".{m.group(1).lower()}"
        if kind not in analyses:
            analyses.append(kind)
        directives.append(f"{kind}{m.group(2).rstrip()}")

    params: list[str] = []
    for m in _PARAM_RE.finditer(text):
        params.append(m.group(1).strip())

    return {
        "file": cir_path.name,
        "path": str(cir_path.resolve()),
        "title": title,
        "analyses": analyses,
        "directives": directives,
        "params": params,
    }


def list_cir_files(sim_dir: str | Path | None = None) -> dict[str, Any]:
    """List available `.cir` netlists in `sim_dir` with titles and analysis types."""
    target = Path(sim_dir).expanduser().resolve() if sim_dir else default_sim_dir()
    if not target.is_dir():
        return {
            "ok": False,
            "sim_dir": str(target),
            "error": f"Simulation directory not found: {target}",
            "sims": [],
        }

    sims = [parse_cir_metadata(p) for p in sorted(target.glob("*.cir"))]
    exe = find_qspice_exe()
    return {
        "ok": True,
        "sim_dir": str(target),
        "qspice_exe": str(exe) if exe else None,
        "count": len(sims),
        "sims": sims,
    }


def summarize_log(log_text: str, max_items: int = 12) -> dict[str, Any]:
    """Extract a compact summary of errors, warnings, and timing from a QSPICE log."""
    lines = [ln.strip() for ln in log_text.splitlines() if ln.strip()]
    errors: list[str] = []
    warnings: list[str] = []
    elapsed: str | None = None

    for ln in lines:
        em = _ELAPSED_RE.search(ln)
        if em:
            elapsed = em.group(1)
        if _ERROR_PATTERNS.search(ln):
            if len(errors) < max_items:
                errors.append(ln)
        elif _WARNING_PATTERNS.search(ln):
            if len(warnings) < max_items:
                warnings.append(ln)

    return {
        "line_count": len(lines),
        "elapsed": elapsed,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "tail": lines[-5:] if lines else [],
    }


def run_qspice_sim(
    cir_path: str | Path,
    timeout_s: int = 60,
    out_dir: str | Path | None = None,
    *,
    copy_to_out_dir: bool = True,
) -> dict[str, Any]:
    """Run QSPICE64 headlessly on a `.cir` netlist and return compact execution results.

    Copies the `.cir` into the scratch/output directory by default so QSPICE writes
    `.qraw` and `.log` into `out_dir` without ever modifying or cluttering the source folder.
    """
    exe = find_qspice_exe()
    if exe is None:
        return {
            "ok": False,
            "runtime_s": 0.0,
            "cir_path": str(cir_path),
            "qraw_path": None,
            "log_summary": None,
            "signals": [],
            "error": (
                "QSPICE64.exe not found. Install QSPICE or set the QSPICE_EXE environment variable "
                "to the full path of QSPICE64.exe."
            ),
        }

    src_cir = Path(cir_path).expanduser()
    if not src_cir.is_absolute() and not src_cir.is_file():
        candidate = default_sim_dir() / src_cir
        if candidate.is_file():
            src_cir = candidate
    src_cir = src_cir.resolve()

    if not src_cir.is_file():
        return {
            "ok": False,
            "runtime_s": 0.0,
            "cir_path": str(src_cir),
            "qraw_path": None,
            "log_summary": None,
            "signals": [],
            "error": f"Netlist file not found: {src_cir}",
        }

    target_dir = resolve_out_dir(out_dir)
    if copy_to_out_dir and src_cir.parent != target_dir:
        run_cir = target_dir / src_cir.name
        shutil.copy2(src_cir, run_cir)
    else:
        run_cir = src_cir

    log_path = target_dir / f"{run_cir.stem}.log"
    qraw_path = run_cir.with_suffix(".qraw")
    # Remove stale qraw/log before running so a failed run never returns stale data
    for stale in (qraw_path, log_path):
        if stale.exists():
            try:
                stale.unlink()
            except OSError:
                pass

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [str(exe), "-o", str(log_path), str(run_cir)],
            cwd=str(src_cir.parent),
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_s)),
        )
    except subprocess.TimeoutExpired:
        runtime_s = round(time.perf_counter() - t0, 3)
        log_txt = log_path.read_text(encoding="latin1", errors="replace") if log_path.is_file() else ""
        return {
            "ok": False,
            "runtime_s": runtime_s,
            "cir_path": str(src_cir),
            "qraw_path": None,
            "log_path": str(log_path) if log_path.is_file() else None,
            "log_summary": summarize_log(log_txt),
            "signals": [],
            "error": f"QSPICE timed out after {timeout_s} s on {src_cir.name}",
        }
    except OSError as exc:
        runtime_s = round(time.perf_counter() - t0, 3)
        return {
            "ok": False,
            "runtime_s": runtime_s,
            "cir_path": str(src_cir),
            "qraw_path": None,
            "log_summary": None,
            "signals": [],
            "error": f"Failed to launch QSPICE ({exe}): {exc}",
        }

    runtime_s = round(time.perf_counter() - t0, 3)
    log_txt = log_path.read_text(encoding="latin1", errors="replace") if log_path.is_file() else ""
    if proc.stderr:
        log_txt = f"{log_txt}\n{proc.stderr}".strip()
    log_summary = summarize_log(log_txt)

    if proc.returncode != 0 or not qraw_path.is_file():
        err_msg = (
            "; ".join(log_summary["errors"][:3])
            if log_summary["errors"]
            else f"QSPICE exited with code {proc.returncode} and produced no .qraw output"
        )
        return {
            "ok": False,
            "runtime_s": runtime_s,
            "returncode": proc.returncode,
            "cir_path": str(src_cir),
            "qraw_path": None,
            "log_path": str(log_path) if log_path.is_file() else None,
            "log_summary": log_summary,
            "signals": [],
            "error": err_msg,
        }

    try:
        qraw = load_qraw(qraw_path)
    except Exception as exc:
        return {
            "ok": False,
            "runtime_s": runtime_s,
            "cir_path": str(src_cir),
            "qraw_path": str(qraw_path),
            "log_path": str(log_path) if log_path.is_file() else None,
            "log_summary": log_summary,
            "signals": [],
            "error": f"Simulation completed but .qraw parsing failed: {exc}",
        }

    return {
        "ok": True,
        "runtime_s": runtime_s,
        "cir_path": str(src_cir),
        "qraw_path": str(qraw_path),
        "log_path": str(log_path) if log_path.is_file() else None,
        "analysis_type": qraw.analysis_type,
        "num_points": qraw.n_pts,
        "is_complex": qraw.is_complex,
        "x_axis": qraw.x_name,
        "log_summary": log_summary,
        "signals": qraw.var_names,
    }

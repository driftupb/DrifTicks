"""Unified KiCad executable discovery, share-dir lookup, and lock-safe TEMP project staging.

Consolidates `find_kicad_cli()` / `find_kicad_python()` previously duplicated across:
- `tools/cubemx2_mcp/kicad_compare.py`
- `tools/kicad_pcb_mcp/kicad_env.py`
- `tools/kicad_sch_lib_mcp/config.py`

Also provides `stage_kicad_project()` + `run_kicad_cli()` so `kicad-cli` ALWAYS runs
against an ephemeral copy in `%TEMP%` with `stdin=subprocess.DEVNULL` and clean timeouts,
guaranteeing it can NEVER leave `~*.kicad_pro.lck` files in a live repository or hang on
OneDrive sync locks.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Iterator

KICAD_VERSIONS: tuple[str, ...] = ("10.0", "10", "9.0", "9", "8.0", "8")
DEFAULT_KICAD_ROOT = Path(r"C:\Program Files\KiCad\10.0")

_SHEETFILE_RE = re.compile(r'\(property\s+"Sheetfile"\s+"([^"]+)"')


def find_kicad_cli() -> str | None:
    """Locate `kicad-cli` executable via `KICAD_CLI_PATH`, `PATH`, or standard install paths."""
    env_path = os.environ.get("KICAD_CLI_PATH")
    if env_path and Path(env_path).is_file():
        return str(Path(env_path))

    found = shutil.which("kicad-cli")
    if found:
        return found

    candidates: list[Path] = []
    if os.name == "nt":
        for prog in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if not prog:
                continue
            for ver in KICAD_VERSIONS:
                candidates.append(Path(prog) / "KiCad" / ver / "bin" / "kicad-cli.exe")
                candidates.append(Path(prog) / "Programs" / "KiCad" / ver / "bin" / "kicad-cli.exe")
    else:
        candidates.extend(
            [
                Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"),
                Path("/usr/bin/kicad-cli"),
                Path("/usr/local/bin/kicad-cli"),
            ]
        )

    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def require_kicad_cli() -> Path:
    """Return `kicad-cli` as a `Path` or raise `FileNotFoundError`."""
    found = find_kicad_cli()
    if not found:
        raise FileNotFoundError("kicad-cli not found. Install KiCad 10 or set KICAD_CLI_PATH.")
    return Path(found)


def find_kicad_python() -> str | None:
    """Locate KiCad's bundled Python interpreter that provides `pcbnew`."""
    env_path = os.environ.get("KICAD_PYTHON_PATH")
    if env_path and Path(env_path).is_file():
        return str(Path(env_path))

    candidates: list[Path] = []
    if os.name == "nt":
        for prog in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if not prog:
                continue
            for ver in KICAD_VERSIONS:
                candidates.append(Path(prog) / "KiCad" / ver / "bin" / "python.exe")
                candidates.append(Path(prog) / "Programs" / "KiCad" / ver / "bin" / "python.exe")
    else:
        candidates.extend(
            [
                Path("/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"),
                Path("/usr/bin/python3"),
            ]
        )

    for cand in candidates:
        if cand.is_file():
            return str(cand)

    try:
        import pcbnew  # noqa: F401

        return sys.executable
    except Exception:
        return None


def find_kicad_share_dir(subdir: str, env_var: str) -> Path:
    """Locate a KiCad built-in share subdirectory (`symbols`, `footprints`, `3dmodels`)."""
    env = os.environ.get(env_var)
    if env:
        p = Path(env)
        if p.exists():
            return p

    roots: list[Path] = []
    if os.name == "nt":
        prog = os.environ.get("ProgramFiles", r"C:\Program Files")
        for ver in KICAD_VERSIONS:
            roots.append(Path(prog) / "KiCad" / ver / "share" / "kicad")
    roots.extend(
        [
            DEFAULT_KICAD_ROOT / "share" / "kicad",
            Path("/usr/share/kicad"),
            Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport"),
        ]
    )
    for root in roots:
        cand = root / subdir
        if cand.exists():
            return cand
    return DEFAULT_KICAD_ROOT / "share" / "kicad" / subdir


def _copy_lib_table_rewriting_kiprjmod(src_table: Path, dst_table: Path, orig_prj_dir: Path) -> None:
    """Copy a `sym-lib-table` or `fp-lib-table`, rewriting `${KIPRJMOD}` to `orig_prj_dir`."""
    orig_posix = orig_prj_dir.resolve().as_posix()
    text = src_table.read_text(encoding="utf-8", errors="replace")
    rewritten = text.replace("${KIPRJMOD}", orig_posix)
    dst_table.write_text(rewritten, encoding="utf-8")


def _collect_relative_subsheets(root_sch: Path, src_dir: Path) -> set[Path]:
    """Recursively discover referenced hierarchical `.kicad_sch` files inside `src_dir`."""
    collected: set[Path] = set()
    queue: list[Path] = [root_sch]
    src_dir_resolved = src_dir.resolve()

    while queue:
        cur = queue.pop()
        if cur in collected or not cur.is_file():
            continue
        collected.add(cur)
        try:
            txt = cur.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _SHEETFILE_RE.finditer(txt):
            rel = match.group(1)
            cand = (cur.parent / rel).resolve()
            try:
                cand.relative_to(src_dir_resolved)
            except ValueError:
                continue
            if cand.is_file() and cand not in collected:
                queue.append(cand)
    return collected


@contextmanager
def stage_kicad_project(
    target_file: str | Path,
    *,
    temp_parent: str | Path | None = None,
    prefix: str = "kicad_stage_",
) -> Iterator[tuple[Path, Path]]:
    """Stage a lightweight read-only copy of a KiCad schematic or PCB project in `%TEMP%`.

    Copies the target `.kicad_sch` (plus sibling/hierarchical `.kicad_sch` sheets) or
    `.kicad_pcb`, along with `.kicad_pro`, `.kicad_dru`, `.kicad_wks`, and rewritten
    `sym-lib-table` / `fp-lib-table` (resolving `${KIPRJMOD}` back to the original
    project directory) into an ephemeral temp directory.

    Yields `(staged_target_path, stage_dir)` and removes `stage_dir` on exit so
    `kicad-cli` can never create `~*.kicad_pro.lck` files in the live workspace or
    hang on OneDrive sync.
    """
    src = Path(target_file).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"KiCad file not found: {src}")

    src_dir = src.parent
    parent_dir = Path(temp_parent).expanduser().resolve() if temp_parent else Path(tempfile.gettempdir())
    parent_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent_dir)))

    try:
        suffix = src.suffix.lower()
        if suffix == ".kicad_sch":
            # Copy all top-level sibling .kicad_sch files plus any nested subsheets under src_dir
            sch_files = set(src_dir.glob("*.kicad_sch"))
            sch_files.update(_collect_relative_subsheets(src, src_dir))
            for sf in sch_files:
                if not sf.is_file():
                    continue
                rel = sf.resolve().relative_to(src_dir)
                dst = stage_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sf, dst)
        else:
            shutil.copy2(src, stage_dir / src.name)

        # Stage matching .kicad_pro / .kicad_dru (and fallback to single sibling .kicad_pro)
        for ext in (".kicad_pro", ".kicad_dru"):
            exact = src.with_suffix(ext)
            if exact.is_file():
                shutil.copy2(exact, stage_dir / exact.name)
            elif ext == ".kicad_pro":
                pros = list(src_dir.glob("*.kicad_pro"))
                if len(pros) == 1 and pros[0].is_file():
                    shutil.copy2(pros[0], stage_dir / pros[0].name)

        # Stage optional custom drawing sheets (.kicad_wks)
        for wks in src_dir.glob("*.kicad_wks"):
            if wks.is_file():
                shutil.copy2(wks, stage_dir / wks.name)

        # Stage sym-lib-table / fp-lib-table with ${KIPRJMOD} rewritten to orig project dir
        for tbl_name in ("sym-lib-table", "fp-lib-table"):
            tbl_src = src_dir / tbl_name
            if tbl_src.is_file():
                _copy_lib_table_rewriting_kiprjmod(tbl_src, stage_dir / tbl_name, src_dir)

        yield stage_dir / src.name, stage_dir
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def run_kicad_cli(
    args: list[str],
    *,
    kicad_cli: str | Path | None = None,
    timeout: int = 120,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke `kicad-cli` safely with `stdin=subprocess.DEVNULL` and an explicit timeout."""
    cli_path = str(kicad_cli) if kicad_cli is not None else str(require_kicad_cli())
    return subprocess.run(
        [cli_path, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(cwd) if cwd is not None else None,
        check=False,
    )

"""Managed bridge to the official STM32CubeMX2 CLI (`cube mx`).

Design highlights:
- Auto-discovers `cube.exe` / `cube` from PATH, env `CUBE_CLI_PATH`, or default ST install locations.
- Reuses an already-running MX backend port (via `cube mx list-running-instances`) so
  repeated CLI commands take ~1.7s instead of paying ~45s cold startup on every tool call.
- Cleanly extracts JSON responses even when `cube mx` emits leading warning lines
  (e.g. stale backend metadata notices).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def find_cube_cli() -> str | None:
    """Locate the `cube` CLI wrapper executable."""
    env_override = os.environ.get("CUBE_CLI_PATH")
    if env_override and Path(env_override).is_file():
        return env_override

    on_path = shutil.which("cube")
    if on_path:
        return on_path

    candidates = [
        Path.home() / ".local" / "stm32cube" / "bin" / "cube.exe",
        Path.home() / ".local" / "stm32cube" / "bin" / "cube",
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        st_dir = Path(local_app) / "STMicroelectronics"
        if st_dir.is_dir():
            for d in sorted(st_dir.glob("STM32CubeMX2*"), reverse=True):
                candidates.append(d / ".bin" / "cube.exe")

    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def _parse_json_from_stdout(stdout: str) -> Any:
    """Extract the last/main JSON object or array from CLI stdout (ignoring banner/warning lines)."""
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Scan for JSON object/array starts
    dec = json.JSONDecoder()
    objs: list[Any] = []
    idx = 0
    while idx < len(text):
        next_brace = text.find("{", idx)
        next_brack = text.find("[", idx)
        starts = [x for x in (next_brace, next_brack) if x >= 0]
        if not starts:
            break
        pos = min(starts)
        try:
            obj, end = dec.raw_decode(text, pos)
            objs.append(obj)
            idx = end
        except json.JSONDecodeError:
            idx = pos + 1

    if len(objs) == 1:
        return objs[0]
    if len(objs) > 1:
        return objs[-1]
    return {"raw_stdout": text}


class CubeMX2CLI:
    """Wrapper around `cube mx` subcommands."""

    def __init__(self, cube_exe: str | None = None, default_timeout: int = 120):
        self.cube_exe = cube_exe or find_cube_cli()
        self.default_timeout = default_timeout
        self._cached_port: int | None = None

    @property
    def available(self) -> bool:
        return self.cube_exe is not None

    def _run_raw(self, args: list[str], timeout: int | None = None) -> dict[str, Any]:
        if not self.cube_exe:
            return {
                "ok": False,
                "error": "STM32CubeMX2 CLI (`cube`) not found on PATH or standard ST directories.",
            }
        cmd = [self.cube_exe, "mx", *args]
        # Use temp files instead of PIPE so that on Windows, when `cube mx` spawns a
        # long-lived background MX backend process that inherits stdout/stderr handles,
        # Popen.wait() returns immediately when `cube.exe` exits instead of blocking on pipe EOF.
        out_fd, out_path = tempfile.mkstemp(prefix="cubemx2_out_", suffix=".txt")
        err_fd, err_path = tempfile.mkstemp(prefix="cubemx2_err_", suffix=".txt")
        try:
            with os.fdopen(out_fd, "w", encoding="utf-8") as out_f, os.fdopen(
                err_fd, "w", encoding="utf-8"
            ) as err_f:
                proc = subprocess.Popen(
                    cmd,
                    stdout=out_f,
                    stderr=err_f,
                    stdin=subprocess.DEVNULL,
                )
                try:
                    returncode = proc.wait(timeout=timeout or self.default_timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                    return {
                        "ok": False,
                        "command": cmd,
                        "error": f"Command timed out after {timeout or self.default_timeout}s",
                    }
            stdout_text = Path(out_path).read_text(encoding="utf-8", errors="replace")
            stderr_text = Path(err_path).read_text(encoding="utf-8", errors="replace")
        finally:
            for p in (out_path, err_path):
                try:
                    os.unlink(p)
                except OSError:
                    pass

        parsed = _parse_json_from_stdout(stdout_text)
        status_ok = returncode == 0
        if isinstance(parsed, dict) and parsed.get("status") == "error":
            status_ok = False
        return {
            "ok": status_ok,
            "returncode": returncode,
            "data": parsed,
            "stderr": stderr_text.strip() if stderr_text else "",
        }

    def list_running_instances(self) -> list[dict[str, Any]]:
        res = self._run_raw(["list-running-instances"], timeout=20)
        if res.get("ok") and isinstance(res.get("data"), dict):
            data = res["data"].get("data")
            if isinstance(data, list):
                if data and isinstance(data[0], dict) and "port" in data[0]:
                    self._cached_port = int(data[0]["port"])
                return data
        return []

    def get_version(self) -> str | None:
        res = self._run_raw(["--version"], timeout=15)
        if res.get("returncode") == 0:
            d = res.get("data")
            if isinstance(d, dict) and "raw_stdout" in d:
                return d["raw_stdout"].splitlines()[0].strip()
            return str(d)
        return None

    def run_project_cmd(
        self,
        subcommand: list[str],
        project_path: str | Path,
        extra_args: list[str] | None = None,
        *,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Run a `cube mx <subcommand> -p <project_path> [extra_args...]` command."""
        p = str(Path(project_path).resolve())
        args = [*subcommand, "-p", p]
        if extra_args:
            args.extend(extra_args)
        return self._run_raw(args, timeout=timeout)

    def get_sw_project_name(self, project_path: str | Path) -> str:
        """Query the software project name inside an .ioc2 (falls back to filename stem)."""
        res = self.run_project_cmd(["project", "get-sw-project-list"], project_path)
        if res.get("ok") and isinstance(res.get("data"), dict):
            items = res["data"].get("data")
            if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("name"):
                return str(items[0]["name"])
        return Path(project_path).stem

    def save_project(self, project_path: str | Path) -> dict[str, Any]:
        return self.run_project_cmd(["project", "save"], project_path)

    def close_project(self, project_path: str | Path) -> dict[str, Any]:
        return self.run_project_cmd(["project", "close"], project_path)

    def shutdown_instances(self) -> dict[str, Any]:
        self._cached_port = None
        return self._run_raw(["shutdown"], timeout=30)

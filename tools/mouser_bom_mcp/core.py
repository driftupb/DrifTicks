"""Shared helpers, safe API key discovery, and external cache management.

Reuses the non-GUI business logic from ``tools/kicad/bom_consolidator.py``
without modifying it, and adds MCP-safe defaults (cache outside git, secret
redaction, and never returning or logging ``MOUSER_API_KEY``).
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
KICAD_TOOLS_DIR = REPO_ROOT / "tools" / "kicad"
BOM_CONSOLIDATOR_PATH = KICAD_TOOLS_DIR / "bom_consolidator.py"


def _load_bom_consolidator():
    """Import ``tools/kicad/bom_consolidator.py`` safely without opening any GUI."""
    mod_name = "_drifticks_bom_consolidator"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(mod_name, BOM_CONSOLIDATOR_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load bom_consolidator from {BOM_CONSOLIDATOR_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


bc = _load_bom_consolidator()

# Re-export non-GUI helpers from bom_consolidator.py
MouserCache = bc.MouserCache
MouserClient = bc.MouserClient
MouserError = bc.MouserError
Workspace = bc.Workspace
atomic_write_text = bc.atomic_write_text
clean = bc.clean
compatible_footprints = bc.compatible_footprints
csv_text = bc.csv_text
discover_mouser_key_raw = bc.discover_mouser_key
footprint_key = bc.footprint_key
integer = bc.integer
is_passive = bc.is_passive
lifecycle_problem = bc.lifecycle_problem
looks_like_mpn = bc.looks_like_mpn
matches_mouser_part = bc.matches_mouser_part
money_text = bc.money_text
new_row = bc.new_row
norm = bc.norm
normalize_mouser_part = bc.normalize_mouser_part
order_quantities = bc.order_quantities
parse_price = bc.parse_price
positive_int = bc.positive_int
price_schedule = bc.price_schedule
read_csv_rows = bc.read_csv_rows
required_quantity = bc.required_quantity
select_mouser_variant = bc.select_mouser_variant
stock_quantity = bc.stock_quantity
timestamp = bc.timestamp
totals_text = bc.totals_text
unit_price = bc.unit_price
utc_now = bc.utc_now
vendor_key = bc.vendor_key


def default_cache_path() -> Path:
    """Return a cache file path outside git-tracked directories.

    Honors ``MOUSER_CACHE_PATH`` if set; otherwise uses the OS user cache dir
    (``%LOCALAPPDATA%\\mouser_bom_mcp\\mouser_cache.json`` on Windows or
    ``~/.cache/mouser_bom_mcp/mouser_cache.json`` on Unix).
    """
    override = os.environ.get("MOUSER_CACHE_PATH", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return root / "mouser_bom_mcp" / "mouser_cache.json"


def default_cache_ttl_hours() -> float:
    raw = os.environ.get("MOUSER_CACHE_TTL_HOURS", "24").strip()
    try:
        val = float(raw)
        return val if val > 0 else 24.0
    except ValueError:
        return 24.0


def load_cache(path: Path | None = None, ttl_hours: float | None = None) -> Any:
    """Load (or initialize) a ``MouserCache`` outside the git tree."""
    cache_path = Path(path) if path is not None else default_cache_path()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    ttl = default_cache_ttl_hours() if ttl_hours is None else ttl_hours
    cache = MouserCache(path=cache_path, ttl_hours=ttl)
    if cache_path.exists():
        try:
            cache.load()
        except Exception:
            # Corrupt or incompatible cache file; start fresh rather than crashing.
            cache = MouserCache(path=cache_path, ttl_hours=ttl)
    return cache


def discover_api_key() -> tuple[str, str]:
    """Discover ``MOUSER_API_KEY`` using env -> Windows registry -> ``.env``.

    Checks ``MOUSER_ENV_DIR`` (if set), repo root, and ``tools/kicad/`` for ``.env``.
    NEVER print, log, or return the key value in MCP responses.
    """
    search_dirs: list[Path] = []
    env_dir = os.environ.get("MOUSER_ENV_DIR", "").strip()
    if env_dir:
        search_dirs.append(Path(env_dir).expanduser())
    search_dirs.extend([REPO_ROOT, KICAD_TOOLS_DIR])

    last_source = "Not found"
    for directory in search_dirs:
        key, source = discover_mouser_key_raw(base_dir=directory)
        if key:
            return key, source
        last_source = source
    return "", last_source


def get_key_status() -> dict[str, Any]:
    """Return API key availability and discovery source — NEVER the key value."""
    key, source = discover_api_key()
    return {
        "status": "configured" if bool(key) else "missing",
        "source": source if key else "none",
        "checked_locations": [
            "Process environment (MOUSER_API_KEY)",
            "Windows Registry (HKCU/HKLM Environment)" if sys.platform == "win32" else "OS environment",
            ".env in MOUSER_ENV_DIR / repo root / tools/kicad",
        ],
    }


def redact_secrets(text: str, api_key: str = "") -> str:
    """Scrub any accidental occurrence of the API key from error strings."""
    result = str(text or "")
    if api_key:
        result = result.replace(api_key, "[REDACTED]")
    env_key = os.environ.get("MOUSER_API_KEY", "").strip()
    if env_key:
        result = result.replace(env_key, "[REDACTED]")
    return result


def get_cache_status(cache: Any | None = None) -> dict[str, Any]:
    """Return compact cache statistics (count, age, rate-limit budget)."""
    c = cache if cache is not None else load_cache()
    now = utc_now()
    records = getattr(c, "records", {}) or {}
    found_count = sum(1 for r in records.values() if r.get("found"))
    not_found_count = len(records) - found_count

    ages_sec: list[float] = []
    fresh_count = 0
    ttl_sec = float(getattr(c, "ttl_hours", 24)) * 3600.0
    for rec in records.values():
        try:
            age = (now - timestamp(rec["fetched_at"])).total_seconds()
            ages_sec.append(max(0.0, age))
            if -300.0 <= age <= ttl_sec:
                fresh_count += 1
        except Exception:
            continue

    recent_minute = 0
    for ts in getattr(c, "request_times", []) or []:
        try:
            if (now - timestamp(ts)).total_seconds() < 60.0:
                recent_minute += 1
        except Exception:
            continue

    today = now.date().isoformat()
    daily_used = c.daily_count if getattr(c, "daily_date", "") == today else 0

    return {
        "cache_path": str(c.path),
        "exists": c.path.exists(),
        "ttl_hours": c.ttl_hours,
        "total_records": len(records),
        "found_records": found_count,
        "negative_records": not_found_count,
        "fresh_records": fresh_count,
        "alias_count": len(getattr(c, "aliases", {}) or {}),
        "oldest_record_age_hours": round(max(ages_sec) / 3600.0, 2) if ages_sec else None,
        "newest_record_age_hours": round(min(ages_sec) / 3600.0, 2) if ages_sec else None,
        "rate_limit": {
            "calls_last_60s": recent_minute,
            "per_minute_limit": 25,
            "calls_today_utc": daily_used,
            "daily_utc_limit": 1000,
        },
    }

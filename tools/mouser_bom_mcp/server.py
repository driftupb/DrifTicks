"""Mouser Search API Sourcing & BOM Consolidation MCP Server.

Exposes compact, agent-friendly MCP tools for:
1. Searching Mouser by keyword or MPN with normalized compact outputs.
2. Exact/best-variant part lookup with rate-limited external caching.
3. Finding active, in-stock alternative/drop-in parts with package & price constraints.
4. Checking BOM stock, lifecycle (NRND/EOL/Obsolete), MOQ/multiple issues, and missing MPNs.
5. Consolidating & deduplicating multiple BOMs with strict per-currency cost summaries.
6. Inspecting cache status and API key configuration source (never exposing the key).

Run over stdio:
    python -m tools.mouser_bom_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .alternatives import find_alternatives_impl
from .bom_tools import check_bom_stock_impl, consolidate_bom_impl
from .core import (
    MouserError,
    get_cache_status,
    get_key_status,
    redact_secrets,
)
from .mouser_api import get_part_impl, search_parts_impl

mcp = FastMCP("mouser_bom")


def _safe_error(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": redact_secrets(str(exc))}


@mcp.tool()
def search_parts(
    query: str,
    max_results: int = 10,
    in_stock_only: bool = False,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Search Mouser by keyword or MPN and return compact normalized rows.

    Optional ``filters`` keys: ``manufacturer``, ``category``, ``package``,
    ``rohs_only`` (bool), ``active_only`` (bool), ``min_stock`` (int),
    ``max_unit_price`` (number), ``price_qty`` (int, default 1).
    """
    try:
        return search_parts_impl(
            query=query,
            max_results=max_results,
            in_stock_only=in_stock_only,
            filters=filters,
        )
    except (MouserError, ValueError, OSError) as exc:
        return _safe_error(exc)


@mcp.tool()
def get_part(mpn: str, fresh: bool = False) -> dict[str, Any]:
    """Exact/best-variant Mouser lookup for an MPN or Mouser PN with local caching.

    Set ``fresh=True`` to bypass the TTL cache and re-query the Mouser API.
    """
    try:
        return get_part_impl(mpn=mpn, fresh=fresh)
    except (MouserError, ValueError, OSError) as exc:
        return _safe_error(exc)


@mcp.tool()
def find_alternatives(
    mpn: str,
    min_stock: int = 100,
    max_results: int = 5,
    constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Find active, in-stock alternative or equivalent candidates for ``mpn``.

    Optional ``constraints`` keys:
      - ``min_smd_package``: e.g. ``"0603"`` (rejects smaller SMD sizes like 0402/0201)
      - ``exclude_packages``: e.g. ``["BGA", "LGA", "WLCSP"]``
      - ``require_packages`` / ``package``: e.g. ``["0603"]`` or ``"LQFP-100"``
      - ``rohs_only``: bool
      - ``max_unit_price`` / ``price_qty``
      - ``manufacturers`` / ``exclude_manufacturers``
      - ``keyword_override``: custom Mouser keyword search string
    """
    try:
        return find_alternatives_impl(
            mpn=mpn,
            min_stock=min_stock,
            max_results=max_results,
            constraints=constraints,
        )
    except (MouserError, ValueError, OSError) as exc:
        return _safe_error(exc)


@mcp.tool()
def check_bom_stock(
    bom_path: str,
    qty_builds: int = 1,
    attrition: float = 0,
    rounding: bool = False,
    fresh: bool = False,
) -> dict[str, Any]:
    """Audit a BOM (CSV, TSV, KiCad XML, or KiCad .net) against Mouser stock & lifecycle.

    Flags missing MPNs, not-found parts, out-of-stock, low-stock, NRND/EOL/obsolete
    lifecycle issues, and MOQ/multiple over-ordering, with per-currency cost totals.
    """
    try:
        return check_bom_stock_impl(
            bom_path=bom_path,
            qty_builds=qty_builds,
            attrition=attrition,
            rounding=rounding,
            fresh=fresh,
        )
    except (MouserError, ValueError, OSError) as exc:
        return _safe_error(exc)


@mcp.tool()
def consolidate_bom(
    input_paths: list[str | dict[str, Any]],
    output_csv: str | None = None,
    attrition: float = 0,
    rounding: bool | None = None,
    qty_builds: int = 1,
    fetch_pricing: bool = True,
) -> dict[str, Any]:
    """Merge & deduplicate multiple BOMs and summarize order & per-build cost by currency.

    ``input_paths`` accepts file paths (strings) or ``{"path": "...", "multiplier": 2, "name": "..."}``
    objects. Never sums unlike currencies; optionally writes a consolidated CSV to ``output_csv``.
    """
    try:
        return consolidate_bom_impl(
            input_paths=input_paths,
            output_csv=output_csv,
            attrition=attrition,
            rounding=rounding,
            qty_builds=qty_builds,
            fetch_pricing=fetch_pricing,
        )
    except (MouserError, ValueError, OSError) as exc:
        return _safe_error(exc)


@mcp.tool()
def cache_status() -> dict[str, Any]:
    """Report local Mouser cache location, entry counts, record age, and rate-limit budget."""
    try:
        return {"ok": True, **get_cache_status()}
    except OSError as exc:
        return _safe_error(exc)


@mcp.tool()
def key_status() -> dict[str, Any]:
    """Report whether MOUSER_API_KEY is configured and its discovery source (never the key value)."""
    try:
        return {"ok": True, **get_key_status()}
    except OSError as exc:
        return _safe_error(exc)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

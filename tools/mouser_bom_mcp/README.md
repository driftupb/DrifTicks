# Mouser Search API & BOM Consolidation MCP Server (`mouser_bom_mcp`)

A lightweight, reusable **Model Context Protocol (MCP)** server for **Mouser Search API** part sourcing, alternative/drop-in part discovery, BOM stock/lifecycle auditing, and multi-BOM consolidation with strict per-currency cost accounting.

## Architecture

| Layer | Module | What It Does |
| --- | --- | --- |
| **Shared Core & Security** | `core.py` | Reuses non-GUI math, normalization, caching, and `Workspace` consolidation directly from `tools/kicad/bom_consolidator.py` (without modifying it). Discovers `MOUSER_API_KEY` (`env` → Windows Registry → `.env`), redacts secrets from errors, and stores cache files outside git-tracked directories. |
| **Mouser Search Client** | `mouser_api.py` | Wraps Mouser Part Number Search (`/api/v1/search/partnumber`) and Keyword Search (`/api/v1/search/keyword`, `/api/v2/search/keywordandmanufacturer`) with persisted rate limiting (25 calls/min, 1,000 calls/UTC-day) and compact normalized JSON output (never dumps raw payloads), flattening `unit_price`, `currency`, and `unit_price_qty` from `price_breaks[0]`. |
| **Alternative Finder** | `alternatives.py` | Finds active, in-stock drop-in or equivalent candidates via `SuggestedReplacement` and attribute-driven keyword search, enforcing device-category matching via `is_same_device_category()` (preventing cross-family false matches such as SOT-723 digital transistors matching ESD/TVS diodes) and package constraints (e.g. `min_smd_package: "0603"`, `exclude_packages: ["BGA", "LGA"]`), then ranking by package match, unit price, and stock. |
| **BOM Auditor & Consolidator** | `bom_tools.py` | Parses CSV/TSV, KiCad XML BOM (`.xml`), and KiCad S-expression netlist (`.net`) files. Flags missing MPNs, not-found parts, out-of-stock, low-stock, NRND/EOL/obsolete lifecycle issues, and MOQ/multiple over-ordering. Consolidates multiple BOMs via `Workspace` and summarizes totals strictly by currency (never summing unlike currencies). |
| **FastMCP Server** | `server.py` | Exposes 7 compact stdio MCP tools via `FastMCP("mouser_bom")`. |

## Prerequisites

- **Python 3.11+** with `mcp>=1.0.0` (`pip install -r tools/mouser_bom_mcp/requirements.txt`)
- **Mouser Search API Key** configured in one of (checked in order):
  1. Process environment variable `MOUSER_API_KEY`
  2. Windows Registry (`HKCU\Environment` or `HKLM\...\Environment`)
  3. `.env` file (`MOUSER_API_KEY=...`) in `MOUSER_ENV_DIR`, repo root, or `tools/kicad/`

> **Security:** `MOUSER_API_KEY` is never printed, logged, returned by any tool, or committed. The local cache defaults to `%LOCALAPPDATA%\mouser_bom_mcp\mouser_cache.json` on Windows (`~/.cache/mouser_bom_mcp/mouser_cache.json` on Linux/macOS), strictly outside the git repository.

## Available MCP Tools (7)

| Tool | Purpose |
| --- | --- |
| `search_parts(query, max_results=10, in_stock_only=False, filters=None)` | Keyword or MPN search returning compact normalized rows (`mpn`, `mouser_pn`, `manufacturer`, `description`, `category`, `stock`, `unit_price`, `currency`, `unit_price_qty`, `price_breaks`, `lifecycle`, `rohs`, `package`, `attributes`, `datasheet_url`). Supports `filters` (`manufacturer`, `category`, `package`, `rohs_only`, `active_only`, `min_stock`, `max_unit_price`, `price_qty`). |
| `get_part(mpn, fresh=False)` | Exact/best-variant lookup for an MPN or Mouser PN with local TTL caching (`MouserCache`), returning flattened `unit_price`, `currency`, and `unit_price_qty` alongside `price_breaks`. Set `fresh=True` to force a live API refresh. |
| `find_alternatives(mpn, min_stock=100, max_results=5, constraints=None)` | Finds active, in-stock alternative/equivalent parts filtered to the same device family via `is_same_device_category()` (pass `allow_different_category: True` in `constraints` to relax). Each candidate includes flattened `unit_price`, `currency`, and `unit_price_qty` (evaluated at `price_qty`, default `1`). Supports `constraints` such as `min_smd_package` (`"0603"`), `exclude_packages` (`["BGA", "LGA", "WLCSP"]`), `require_packages`, `rohs_only`, `max_unit_price`, `price_qty`, `manufacturers`, `exclude_manufacturers`, `allow_different_category`, and `keyword_override`. |
| `check_bom_stock(bom_path, qty_builds=1, attrition=0, rounding=False, fresh=False)` | Audits a CSV, TSV, KiCad XML (`.xml`), or KiCad netlist (`.net`) BOM against Mouser. Flags missing MPNs, not-found parts, out-of-stock, low-stock, NRND/EOL/obsolete lifecycle issues, and MOQ/multiple over-ordering, with per-currency totals. |
| `consolidate_bom(input_paths, output_csv=None, attrition=0, rounding=None, qty_builds=1, fetch_pricing=True)` | Merges and deduplicates multiple BOM files (strings or `{"path", "multiplier", "name"}` dicts), summarizes total order and per-build cost strictly grouped by currency, and optionally writes a consolidated CSV atomically. |
| `cache_status()` | Reports cache file path, record counts (found/negative/fresh), oldest/newest record age in hours, and remaining per-minute / daily UTC rate-limit budget. |
| `key_status()` | Reports whether `MOUSER_API_KEY` is `"configured"` or `"missing"` and its discovery source — **never** the key value. |

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "mouser_bom": {
      "command": "python",
      "args": ["-m", "tools.mouser_bom_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.mouser_bom]
command = "python"
args = ["-m", "tools.mouser_bom_mcp.server"]
startup_timeout_sec = 30

[mcp_servers.mouser_bom.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `MOUSER_API_KEY`: Mouser Search API key (if not already stored in Windows Registry or `.env`)
- `MOUSER_CACHE_PATH`: override path for `mouser_cache.json` (defaults to OS user cache directory outside git)
- `MOUSER_CACHE_TTL_HOURS`: cache freshness TTL in hours (default `24`)
- `MOUSER_ENV_DIR`: optional directory to check first for `.env`

## Running Manually & Verification

```powershell
# Start MCP server over stdio
python -m tools.mouser_bom_mcp.server

# Run unit + live end-to-end verification tests
python -m tools.mouser_bom_mcp.test_mcp
```

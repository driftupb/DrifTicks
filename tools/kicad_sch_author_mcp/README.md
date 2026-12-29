# KiCad 10 Schematic Authoring & Validation MCP Server (`kicad_sch_author_mcp`)

A stateful, batched, pin-anchored **Model Context Protocol (MCP)** server for **creating**, **reflowing**, and **validating** clean, multi-sheet **KiCad 10** schematics (`.kicad_sch` + `.kicad_pro`).

## Why This Exists
While `kicad_sch_lib_mcp` is strictly read-only inspection/verification, `kicad_sch_author_mcp` provides the **authoring + geometry-audit engine** so agents can build publication-grade schematics (like DrifTicks Rev 1.1) without hand-editing raw S-expressions or guessing coordinates:

- **Pin-anchored batched authoring (`apply_block_ops`)**: Snap resistors, caps, buffers, and connectors directly onto upstream pins (`"target": "U1.4", "dx": -5.08`) on the `1.27 mm` / `2.54 mm` grid.
- **Auto-split 4-way/T wire junctions**: Eliminates silent KiCad unconnected-wire bugs automatically on `write_project`.
- **Multi-unit & custom symbol prep (`customize_symbol`)**: Flatten `(extends ...)`, reorder pins by signal flow, stack hidden `passive` duplicate power/GND pins, or split large ICs across units (`U5A`/`U5B`/`U5C`).
- **Rev 1.1 documentation primitives**: Native vector tables (`table`), titled functional frames (`section_frame`), hierarchical sheet blocks with typed `(pin ...)` ports (`add_subsheet`), native vector block diagrams (`diagram_box`, `arrow`), reusable templates (`apply_sheet_template`), and automatic `"From Sh. XX"` / `"To Sh. XX"` cross-sheet annotations (`annotate_sheet_xrefs`).
- **Deep geometric + electrical validation**: Catches symbol/wire/GND/text collisions, off-grid pins/wires, unsplit T/4-way crossings, overly long GND stems, horizontal pull-ups, ERC violations, BOM/package rule violations, and netlist drift (`zero_electrical_drift`), plus `focus_refs` zoomed PNG renders.

## Available MCP Tools (15)

| Category | Tools |
| --- | --- |
| **Project & Hierarchy** | `create_project_session`, `apply_sheet_template`, `set_netclasses`, `create_sheet`, `add_subsheet` |
| **Symbol Prep** | `customize_symbol` (flatten, pin reorder, hidden stacked power pins, multi-unit split) |
| **Batched Authoring** | `apply_block_ops`, `move_block`, `annotate_sheet_xrefs`, `write_project` |
| **Geometry & Validation** | `query_sheet_layout`, `audit_geometry`, `run_erc_and_bom_audit`, `diff_netlists`, `render_sheet_crop` |

## Prerequisites

- Python 3.11+ (`pip install -r tools/kicad_sch_author_mcp/requirements.txt`)
- KiCad 10 (`kicad-cli`)

## MCP Client Registration

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "kicad_sch_author": {
      "command": "python",
      "args": ["-m", "tools.kicad_sch_author_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.kicad_sch_author]
command = "python"
args = ["-m", "tools.kicad_sch_author_mcp.server"]
startup_timeout_sec = 60

[mcp_servers.kicad_sch_author.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

## Running Tests

```powershell
python -m tools.kicad_sch_author_mcp.test_mcp
```

# STM32CubeMX 1 & 2 MCP Server (`cubemx2_mcp`)

A lightweight, reusable **Model Context Protocol (MCP)** server for inspecting, validating, planning, configuring, and cross-checking **STM32CubeMX 2 (`.ioc2`)** and **STM32CubeMX 1 (`.ioc`)** projects against ST's local MCU databases (CMSIS DFP JSON descriptors + CubeMX 1 `db/mcu/*.xml`) and KiCad schematics/netlists.

## Architecture (Dual CubeMX 1 + CubeMX 2)

| Layer | Coverage | Latency | What It Does |
| --- | --- | --- | --- |
| **Pure-Python `.ioc2` / `.ioc` Parser + ST DBs** | CubeMX 2 (STM32C5, etc.) + CubeMX 1 (~3,000 parts: H5, H7, F4, G4, U5, L4, …) | ~10–150 ms | Parses `.ioc2` embedded JSON stores and `.ioc` Java properties, queries ST DFP JSON & CubeMX 1 XML pinout/AF/clock databases, runs constraint pinout solving, product finding, and electrical pin audits with zero backend startup delay. |
| **Official `cube mx` CLI Bridge (CubeMX 2)** | CubeMX 2 (`.ioc2`) | ~1.7–3 s warm (~45 s cold) | Executes authoritative peripheral enabling, `sw-config` updates, pin assignments/locks, clock-tree validation, `.ioc2` creation, and CMake/EWARM code generation. |
| **CubeMX 1 `.ioc` Mutator & CLI Runner** | CubeMX 1 (`.ioc`) | ~30 ms (`.ioc`) / ~20 s (codegen) | Creates and atomically mutates `.ioc` files (validated against CubeMX 1 XML pinout DB) and invokes `STM32CubeMX.exe -q` for code generation. |
| **KiCad Netlist / Schematic Cross-Checker** | Both `.ioc2` & `.ioc` | ~75 ms (`.net`) / ~10 s (`.kicad_sch`) | Strictly **read-only** on KiCad files; exports `.kicad_sch` via `kicad-cli` to a temp directory, traces 2-pin series resistors, checks symbol pinout vs. ST DB, and diffs against `.ioc2`/`.ioc`. |

## Prerequisites

- **Python 3.11+** with `mcp>=1.0.0` (`pip install -r tools/cubemx2_mcp/requirements.txt`)
- **STM32CubeMX2** (`cube` CLI on `PATH`, override `CUBE_CLI_PATH`) & CMSIS DFP packs (`%LOCALAPPDATA%\stm32cube\packs`, override `CMSIS_PACK_ROOT`) — for CubeMX 2 / `.ioc2` workflows
- **STM32CubeMX 1** (`C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeMX`, override `CUBEMX1_DIR`) — for CubeMX 1 / `.ioc` & full 3,000-part product finder workflows
- *(Optional, for `.kicad_sch` input)* **KiCad CLI** (`kicad-cli` on `PATH` or `C:\Program Files\KiCad\10.0\bin\kicad-cli.exe`, override `KICAD_CLI_PATH`)

## Available MCP Tools (16)

| Tool | Speed | Purpose |
| --- | --- | --- |
| `inspect_ioc2(path)` | ~50 ms | Compact JSON summary of MCU part, package, DFP pack, embedded stores, clock tree, enabled peripherals, assigned pins, labels, and conflicts. |
| `list_available_af(mcu_or_ioc2, filter_signal, filter_peripheral, filter_pin, include_gpio)` | ~10 ms | Query all legal alternate functions, analog, and additional signals with AF numbers, package pin numbers, and QFP edge sides. |
| `get_pin_status(path, pins_or_nets)` | ~30 ms | Inspect current assignments, labels, possible signals, and conflicts by pin name (`PA1`), pin number (`15`), label (`LED_1_RED`), or signal (`ETH1_RMII_REF_CLK`). |
| `find_stm32_parts(required_peripherals, package_style, ...)` | ~5–750 ms | Product finder across local CubeMX2 DFP packs + CubeMX1 `families.xml` (~3,000+ parts). Filter by peripherals (`USB_FS`, `ETH`, `FDCAN`, `DAC`, `TIM32`, etc.), package style (`leaded`/`qfn`/`bga`/`wlcsp`), pin count, Flash/RAM, clock, family. |
| `plan_pinout(mcu_or_ioc2, required_signals, fixed_pins, excluded_pins, prefer_sides, gpio_count)` | ~30 ms | Constraint-based pinout feasibility solver over ST's DFP DB. Supports signal bundles (`ETH1_RMII`, `USB_FS`, `SWD_SWO`, `HSE_BYPASS`, `I2C1`, `FDCAN1`, `USART3`, etc.), QFP side biasing, and spare GPIO accounting. |
| `optimize_pinout_crossings(mcu_or_ioc, boundary_groups, flexible_groups, fixed_pins, excluded_pins, objective, try_rotations)` | ~50–500 ms | Package- & board-agnostic cyclic crossing & weighted minimum-via-hop (exact L1 planar DP) pinout optimizer across CubeMX 1 & 2 DBs. Supports instance-agnostic flexible peripherals (`TIM32`, `TIM`, `FDCAN|CAN`, `I2C`, `USART|UART`, `USB`, `ETH`, `DAC`), multi-MCU ranking, optimal 0/90/180/270° rotation, and outputs ready-to-apply `assign_pins` mappings. |
| `render_pinring_png(optimization_result, out_png, title)` | ~250 ms | Renders layer-coded pin-ring comparison/detail PNGs (solid bold L1 non-crossing planar traces vs. dashed via-hopped traces with via markers, color-coded peripheral groups, and metrics card). Uses optional `matplotlib`. |
| `validate_clock_constraints(path, overrides)` | ~30 ms | Evaluates ST's official DFP `*_clock.json` `min`/`max`, `oneOf`, conditional silicon `actions` (e.g. STM32C593 HSE frequency rules vs PSI), and USB 48 MHz checks. Supports instant what-if `overrides`. |
| `audit_pin_electricals(ioc2_path, kicad_netlist_or_sch, mcu_ref)` | ~100 ms | Audits 5 V tolerance (`FT` vs `TT`), I2C Fast-Mode Plus (`FT_f`), analog capability (`FT_a`), repurposed reset-state JTAG/SWD/BOOT0 pins, ETH RMII PHY-strap caveats, and HSE bypass pin sharing. |
| `compare_kicad_to_ioc2(kicad_netlist_or_sch, ioc2_path, mcu_ref)` | ~75 ms | Cross-checks every STM32 pin in a KiCad netlist/schematic against ST's DFP package pinout and the `.ioc2` project (strictly read-only on KiCad files). |
| `assign_pins(path, assignments, output_path, pin_signals, save)` | CLI | Pre-validates against ST DFP, safely copies `path` → `output_path` (with `.bak` backup and fresh `workingAreaId`), applies signals/labels via `cube mx pinout`, and saves cleanly. |
| `configure_project(path, output_path, enable_peripherals, sw_config, clock_settings, pin_assignments, assign_pins_first, save)` | CLI | High-level safe mutation pipeline for pins (pinned first by default), peripherals, `sw-config`, and clocks on an `.ioc2` copy. |
| `validate_project(path, use_cli)` | ~50 ms / CLI | Runs structural, conflict, ST DFP AF-legality, and ST DFP clock-rule checks plus optional `cube mx` CLI clock-tree and project-load validation. |
| `create_ioc2_project(mcu, project_name, project_location, ...)` | CLI | Bootstraps a new `.ioc2` project headlessly via `cube mx project create-from-mcu`. |
| `generate_code(ioc2_path, destination, format, source, ...)` | CLI | Generates CMake / EWARM / Open-CMSIS firmware projects headlessly via `cube mx ide-project generate`. |
| `query_cubemx_cli(path, domain, command, extra_args)` | CLI | Read-only allowlisted bridge into `cube mx` (`clock`, `peripherals`, `sw-config`, `pinout`, `exti`, `nvic`, `hw-platform`). |

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "stm32cubemx2": {
      "command": "python",
      "args": ["-m", "tools.cubemx2_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.stm32cubemx2]
command = "python"
args = ["-m", "tools.cubemx2_mcp.server"]
startup_timeout_sec = 60

[mcp_servers.stm32cubemx2.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `CUBE_CLI_PATH`: explicit path to `cube.exe` / `cube` if not on `PATH`
- `CMSIS_PACK_ROOT`: explicit path to CMSIS packs root if not in the default ST location
- `KICAD_CLI_PATH`: explicit path to `kicad-cli.exe` / `kicad-cli`
- `CUBEMX2_MCP_AUTO_SHUTDOWN`: set to `"1"` to shut down running MX2 backend instances on server exit (default `"0"` so open CubeMX2 GUI windows are not closed)

## Running Manually (Smoke Test)

```powershell
python -m tools.cubemx2_mcp.server
```

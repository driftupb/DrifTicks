"""Shared KiCad S-expression parser, environment discovery, and lock-safe staging helpers."""

from __future__ import annotations

from .kicad_env import (
    KICAD_VERSIONS,
    find_kicad_cli,
    find_kicad_python,
    find_kicad_share_dir,
    require_kicad_cli,
    run_kicad_cli,
    stage_kicad_project,
)
from .sexp import (
    TOKEN,
    children,
    dump,
    dump_sexp,
    extract_top_level_blocks,
    find_child,
    find_children,
    get_val,
    parse,
    parse_all_unquoted,
    parse_sexp,
    parse_unquoted,
    quoted,
    unquote,
    value,
    walk,
)

__all__ = [
    "KICAD_VERSIONS",
    "TOKEN",
    "children",
    "dump",
    "dump_sexp",
    "extract_top_level_blocks",
    "find_child",
    "find_children",
    "find_kicad_cli",
    "find_kicad_python",
    "find_kicad_share_dir",
    "get_val",
    "parse",
    "parse_all_unquoted",
    "parse_sexp",
    "parse_unquoted",
    "quoted",
    "require_kicad_cli",
    "run_kicad_cli",
    "stage_kicad_project",
    "unquote",
    "value",
    "walk",
]

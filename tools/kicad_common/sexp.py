"""Unified KiCad S-expression parser, serializer, and AST traversal helpers.

Consolidates the S-expression parsers previously duplicated across:
- `tools/kicad/organize_kicad_libs.py`
- `tools/cubemx2_mcp/kicad_compare.py`
- `tools/kicad_pcb_mcp/sexp_parser.py`
- `tools/mouser_bom_mcp/bom_tools.py`

Supports both quote-preserving ASTs (for lossless round-tripping with `dump`)
and unquoted ASTs (for concise read-only inspection).
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

TOKEN = re.compile(r'\s+|;[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()";]+')


def quoted(val: str) -> str:
    """Serialize a Python string into a KiCad double-quoted S-expression atom."""
    return json.dumps(val, ensure_ascii=False)


def unquote(atom: str) -> str:
    """Decode a KiCad S-expression atom, unquoting double-quoted strings."""
    if not isinstance(atom, str):
        return str(atom)
    if len(atom) >= 2 and atom[0] == '"' and atom[-1] == '"':
        try:
            return json.loads(atom)
        except json.JSONDecodeError:
            return atom[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return atom


value = unquote


def parse_sexp(
    text: str,
    *,
    preserve_quotes: bool = True,
    allow_multiple: bool = False,
) -> list[Any]:
    """Parse KiCad S-expression text into nested Python lists.

    Args:
        text: S-expression source text (optional UTF-8 BOM is stripped).
        preserve_quotes: When True (default), string atoms keep their surrounding
            double quotes so `dump()` round-trips faithfully and callers decode
            them with `value(atom)`. When False, string atoms are unquoted
            directly in the returned AST.
        allow_multiple: When True, returns a list of all top-level S-expression
            nodes (or `[]` for empty input). When False (default), requires
            exactly one balanced top-level S-expression and returns that node.
    """
    cleaned = text.lstrip("\ufeff")
    stack: list[list[Any]] = []
    roots: list[Any] = []
    position = 0
    for match in TOKEN.finditer(cleaned):
        if match.start() != position:
            raise ValueError(f"Invalid S-expression token at offset {position}")
        position = match.end()
        token = match.group()
        if token.isspace() or token.startswith(";"):
            continue
        if token == "(":
            node: list[Any] = []
            (stack[-1] if stack else roots).append(node)
            stack.append(node)
        elif token == ")":
            if not stack:
                raise ValueError("Unbalanced closing parenthesis")
            stack.pop()
        else:
            if not stack:
                raise ValueError("Atom outside S-expression")
            atom = token if preserve_quotes else unquote(token)
            stack[-1].append(atom)

    if stack or position != len(cleaned):
        raise ValueError("Expected balanced S-expression")
    if allow_multiple:
        return roots
    if len(roots) != 1:
        raise ValueError("Expected one balanced S-expression")
    return roots[0]


def parse(text: str) -> list[Any]:
    """Parse a single balanced KiCad S-expression preserving quotes on string atoms."""
    return parse_sexp(text, preserve_quotes=True, allow_multiple=False)


def parse_unquoted(text: str) -> list[Any]:
    """Parse a single balanced KiCad S-expression with string atoms already unquoted."""
    if not text or not text.lstrip("\ufeff").strip():
        return []
    return parse_sexp(text, preserve_quotes=False, allow_multiple=False)


def parse_all_unquoted(text: str) -> list[Any]:
    """Parse zero or more top-level KiCad S-expressions with string atoms unquoted."""
    if not text or not text.lstrip("\ufeff").strip():
        return []
    return parse_sexp(text, preserve_quotes=False, allow_multiple=True)


def dump(node: list[Any], level: int = 0) -> str:
    """Serialize a quote-preserving S-expression AST back to formatted KiCad text."""
    head: list[str] = []
    child_lines: list[str] = []
    for item in node:
        if isinstance(item, list):
            child_lines.append(dump(item, level + 1))
        elif child_lines:
            child_lines.append("  " * (level + 1) + str(item))
        else:
            head.append(str(item))
    if not child_lines:
        return "  " * level + "(" + " ".join(head) + ")"
    return (
        "  " * level
        + "("
        + " ".join(head)
        + "\n"
        + "\n".join(child_lines)
        + "\n"
        + "  " * level
        + ")"
    )


dump_sexp = dump


def children(node: list[Any], tag: str) -> list[list[Any]]:
    """Return direct child list nodes matching `tag`."""
    return [x for x in node if isinstance(x, list) and x and x[0] == tag]


def find_children(node: list[Any], tag: str) -> list[list[Any]]:
    """Return direct child list nodes (excluding `node[0]`) matching `tag`."""
    return [x for x in node[1:] if isinstance(x, list) and x and x[0] == tag]


def find_child(node: list[Any], tag: str) -> list[Any] | None:
    """Return the first direct child list node (excluding `node[0]`) matching `tag`."""
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def get_val(node: list[Any], tag: str, default: str | None = None) -> str | None:
    """Return the unquoted scalar value of the first child `(tag <val>)`, or `default`."""
    child = find_child(node, tag)
    if child is not None and len(child) > 1:
        return unquote(str(child[1]))
    return default


def walk(node: list[Any]) -> Iterator[list[Any]]:
    """Depth-first iterator yielding `node` and all nested list nodes."""
    yield node
    for item in node:
        if isinstance(item, list):
            yield from walk(item)


def extract_top_level_blocks(
    text: str,
    root_tag: str,
    wanted_tags: set[str],
    stop_tags: set[str] | None = None,
    *,
    preserve_quotes: bool = False,
) -> list[list[Any]]:
    """Fast scanner extracting only selected top-level children of `(<root_tag> ...)`.

    Optionally stops scanning once a child tag in `stop_tags` is encountered, avoiding
    full-file parsing on large `.kicad_pcb` files when only header sections are needed.
    """
    blocks: list[list[Any]] = []
    n = len(text)
    marker = f"({root_tag}"
    start = text.find(marker)
    if start < 0:
        return blocks
    i = start + len(marker)

    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == ")":
            break
        if c != "(":
            while i < n and text[i] not in " \t\r\n()":
                i += 1
            continue

        j = i + 1
        while j < n and text[j] not in " \t\r\n()":
            j += 1
        tag = text[i + 1 : j]

        depth = 0
        k = i
        in_str = False
        while k < n:
            ch = text[k]
            if in_str:
                if ch == "\\" and k + 1 < n:
                    k += 2
                    continue
                if ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        k += 1
                        break
            k += 1

        if tag in wanted_tags:
            raw_block = text[i:k]
            node = parse_sexp(raw_block, preserve_quotes=preserve_quotes, allow_multiple=False)
            if isinstance(node, list):
                blocks.append(node)
        elif stop_tags and tag in stop_tags:
            break

        i = k

    return blocks

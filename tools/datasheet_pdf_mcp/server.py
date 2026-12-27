"""Datasheet & Engineering PDF Extraction MCP Server.

Exposes clean, compact, read-only MCP tools for inspecting engineering datasheets,
reference manuals, and application notes via PyMuPDF (`fitz`) without dumping raw
PDFs into agent context.

Run over stdio:
    python -m tools.datasheet_pdf_mcp.server
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .pdf_engine import (
    list_datasheets as _list_datasheets,
    pdf_extract_pages as _pdf_extract_pages,
    pdf_extract_tables as _pdf_extract_tables,
    pdf_render_page as _pdf_render_page,
    pdf_search as _pdf_search,
    pdf_toc as _pdf_toc,
)

mcp = FastMCP("datasheet_pdf")


@mcp.tool()
def list_datasheets(
    directory: str | None = None,
    pattern: str = "*.pdf",
) -> dict[str, Any]:
    """List PDFs in a datasheet folder (default: `docs/datasheets/`) with size, page count, and title metadata.

    Args:
        directory: Optional directory path to scan. Defaults to `DATASHEET_PDF_DIR` or `docs/datasheets/`.
        pattern: Glob pattern to match files (default: `"*.pdf"`).
    """
    return _list_datasheets(directory=directory, pattern=pattern)


@mcp.tool()
def pdf_toc(path: str) -> dict[str, Any]:
    """Return the table of contents / bookmarks (`level`, `title`, `page`) and page count for a PDF.

    Args:
        path: Absolute PDF path, repo-relative path, or filename inside `docs/datasheets/`.
    """
    return _pdf_toc(path=path)


@mcp.tool()
def pdf_search(
    path: str,
    query: str,
    regex: bool = False,
    max_hits: int = 20,
    context_chars: int = 120,
) -> dict[str, Any]:
    """Fast case-insensitive keyword or regex search returning compact `{page, match, snippet}` hits.

    Args:
        path: Absolute PDF path, repo-relative path, or filename inside `docs/datasheets/`.
        query: Keyword phrase or regular expression to search for.
        regex: Treat `query` as a Python regular expression when True (default False).
        max_hits: Maximum number of matches to return (default 20).
        context_chars: Approximate total surrounding context characters per snippet (default 120).
    """
    return _pdf_search(
        path=path,
        query=query,
        regex=regex,
        max_hits=max_hits,
        context_chars=context_chars,
    )


@mcp.tool()
def pdf_extract_pages(
    path: str,
    pages: str | int | list[int],
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Extract clean text from specific 1-indexed page numbers or ranges (e.g., `"12,15-18"`).

    Truncates cleanly at `max_chars` with a total-character notice if output is large.

    Args:
        path: Absolute PDF path, repo-relative path, or filename inside `docs/datasheets/`.
        pages: 1-indexed page spec such as `"12,15-18"`, `"5"`, `5`, or `[12, 15, 16]`.
        max_chars: Maximum total characters returned across all requested pages (default 12000).
    """
    return _pdf_extract_pages(path=path, pages=pages, max_chars=max_chars)


@mcp.tool()
def pdf_extract_tables(path: str, page: int) -> dict[str, Any]:
    """Extract structured tables from a single 1-indexed PDF page.

    Uses PyMuPDF `find_tables()` (with optional `pdfplumber` fallback).

    Args:
        path: Absolute PDF path, repo-relative path, or filename inside `docs/datasheets/`.
        page: 1-indexed page number.
    """
    return _pdf_extract_tables(path=path, page=page)


@mcp.tool()
def pdf_render_page(
    path: str,
    page: int,
    dpi: int = 150,
    crop_bbox: list[float] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a single 1-indexed PDF page (or normalized `[x0, y0, x1, y1]` crop) to PNG.

    Useful for visually inspecting pinouts, land patterns, block diagrams, and reference schematics.
    Saves to a temp/scratch directory unless `out_png` is specified.

    Args:
        path: Absolute PDF path, repo-relative path, or filename inside `docs/datasheets/`.
        page: 1-indexed page number.
        dpi: Render resolution in DPI (36–600, default 150).
        crop_bbox: Optional normalized `[x0, y0, x1, y1]` crop rectangle in `[0.0, 1.0]`.
        out_png: Optional explicit output PNG path. Defaults to temp/scratch dir.
    """
    return _pdf_render_page(
        path=path,
        page=page,
        dpi=dpi,
        crop_bbox=crop_bbox,
        out_png=out_png,
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

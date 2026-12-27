# Datasheet & Engineering PDF Extraction MCP Server (`datasheet_pdf_mcp`)

A lightweight, reusable, strictly **read-only** **Model Context Protocol (MCP)** server for fast, targeted inspection of engineering datasheets, hardware integration manuals, reference manuals, and application notes via **PyMuPDF (`fitz`)**.

Designed to eliminate dumping raw PDFs into agent context by providing sub-second TOC lookup, regex/keyword search with compact snippets, bounded page-range text extraction, structured table extraction, and single-page or cropped PNG rendering for pinouts, land patterns, and schematics.

## Architecture

| Capability | Engine | Latency | What It Does |
| --- | --- | --- | --- |
| **Datasheet Inventory & TOC** | PyMuPDF (`fitz`) | ~5–150 ms | Lists PDFs in `docs/datasheets/` (or any directory) with size, page count, and title metadata; returns hierarchical bookmark TOCs (`level`, `title`, `page`). |
| **Targeted Search & Text Extraction** | PyMuPDF (`fitz`) | ~15–200 ms | Case-insensitive keyword/regex search across line-wrapped text returning compact `{page, match, snippet}` hits; extracts 1-indexed page ranges (`"12,15-18"`) with clean `max_chars` truncation. |
| **Structured Table Extraction** | PyMuPDF `find_tables()` (fallback: `pdfplumber`) | ~50–300 ms | Extracts structured `headers` + `rows` and bounding boxes from a single page with a clean fallback notice if neither table engine is available. |
| **Figure / Pinout PNG Rendering** | PyMuPDF `get_pixmap()` | ~50–250 ms | Renders a single page (or normalized `[x0, y0, x1, y1]` crop) to PNG in a temp/scratch directory (or caller-specified `out_png`) without touching the source PDF. |

## Prerequisites

- **Python 3.11+** with `mcp>=1.0.0` and `pymupdf>=1.24.0` (`pip install -r tools/datasheet_pdf_mcp/requirements.txt`)
- *(Optional)* `pdfplumber` as a fallback table extraction engine if using an older PyMuPDF release without `find_tables()`

## Available MCP Tools (6)

| Tool | Speed | Purpose |
| --- | --- | --- |
| `list_datasheets(directory, pattern)` | ~10–150 ms | List PDFs in `directory` (defaults to `docs/datasheets/`) with filename, resolved path, size, page count, and title metadata. |
| `pdf_toc(path)` | ~5–20 ms | Return table of contents / bookmarks (`level`, `title`, `page`), document title, and total page count. |
| `pdf_search(path, query, regex, max_hits, context_chars)` | ~20–200 ms | Fast case-insensitive keyword or regex search returning compact `{page, match, snippet}` hits without dumping full pages. |
| `pdf_extract_pages(path, pages, max_chars)` | ~10–50 ms | Extract clean text from 1-indexed page numbers/ranges (e.g. `"12,15-18"`), cleanly truncated at `max_chars` with a total-character notice if exceeded. |
| `pdf_extract_tables(path, page)` | ~50–300 ms | Extract structured tables (`headers`, `rows`, `bbox`) from a single 1-indexed page using PyMuPDF `find_tables()` (or `pdfplumber` fallback). |
| `pdf_render_page(path, page, dpi, crop_bbox, out_png)` | ~50–250 ms | Render a single page or normalized `[x0, y0, x1, y1]` crop (`0.0..1.0`) to PNG in temp/scratch (or `out_png`) and return its path and pixel dimensions. |

> **Path resolution:** Every `path` parameter accepts an absolute PDF path, a repo-relative path (e.g. `docs/datasheets/MAX-M10M-20B_IntegrationManual_UBXDOC-963802114-13064.pdf`), or a bare filename inside `docs/datasheets/`. All PDF accesses are strictly read-only.

## MCP Client Registration Snippets

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "datasheet_pdf": {
      "command": "python",
      "args": ["-m", "tools.datasheet_pdf_mcp.server"],
      "env": {
        "PYTHONPATH": "<ABSOLUTE_PATH_TO_REPO_ROOT>"
      }
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.datasheet_pdf]
command = "python"
args = ["-m", "tools.datasheet_pdf_mcp.server"]
startup_timeout_sec = 30

[mcp_servers.datasheet_pdf.env]
PYTHONPATH = "<ABSOLUTE_PATH_TO_REPO_ROOT>"
```

Optional environment variables:
- `DATASHEET_PDF_DIR`: override the default datasheet directory (defaults to `<repo_root>/docs/datasheets`)
- `DATASHEET_PDF_RENDER_DIR`: override the temp/scratch directory used for rendered PNGs (defaults to `<tempdir>/datasheet_pdf_mcp`)

## Running Manually (Smoke Test)

```powershell
python -m tools.datasheet_pdf_mcp.server
```

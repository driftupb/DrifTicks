"""Core read-only PDF extraction engine for engineering datasheets and manuals.

Powered by PyMuPDF (`fitz`) with optional `pdfplumber` fallback for table extraction.
All PDF operations are strictly read-only; rendered PNGs are written only to a
temp/scratch directory or an explicit caller-supplied `out_png` path.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF

# Prevent MuPDF from printing C-level warnings to stdout/stderr and corrupting MCP stdio
try:
    fitz.TOOLS.mupdf_display_warnings(False)
except Exception:
    pass

# Default datasheet folder: <repo_root>/docs/datasheets (overridable via env var)
_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASHEET_DIR = _REPO_ROOT / "docs" / "datasheets"


def get_default_datasheet_dir() -> Path:
    """Return the configured default datasheet directory."""
    env_dir = os.environ.get("DATASHEET_PDF_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if DEFAULT_DATASHEET_DIR.exists():
        return DEFAULT_DATASHEET_DIR.resolve()
    cwd_candidate = Path.cwd() / "docs" / "datasheets"
    if cwd_candidate.exists():
        return cwd_candidate.resolve()
    return DEFAULT_DATASHEET_DIR.resolve()


def get_render_scratch_dir() -> Path:
    """Return the temp/scratch directory used for rendered PNGs."""
    env_dir = os.environ.get("DATASHEET_PDF_RENDER_DIR")
    if env_dir:
        out = Path(env_dir).expanduser().resolve()
    else:
        out = Path(tempfile.gettempdir()) / "datasheet_pdf_mcp"
    out.mkdir(parents=True, exist_ok=True)
    return out


def resolve_pdf_path(path: str) -> Path:
    """Resolve an absolute, relative, or datasheet-folder-relative PDF path.

    Raises FileNotFoundError if the file does not exist or is not a regular file.
    """
    raw = Path(path).expanduser()
    candidates: list[Path] = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        candidates.append(Path.cwd() / raw)
        candidates.append(_REPO_ROOT / raw)
        candidates.append(get_default_datasheet_dir() / raw)

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    raise FileNotFoundError(
        f"PDF not found: '{path}'. Checked: "
        + ", ".join(str(c) for c in candidates)
    )


def parse_page_spec(pages: str | int | list[int], page_count: int) -> list[int]:
    """Parse 1-indexed page specifications such as '12,15-18', 5, or [12, 15].

    Preserves order while deduplicating. Validates all page numbers are within
    [1, page_count].
    """
    if page_count < 1:
        raise ValueError("PDF has no pages.")

    result: list[int] = []
    seen: set[int] = set()

    def _add(p: int) -> None:
        if p < 1 or p > page_count:
            raise ValueError(
                f"Page {p} is out of range (valid: 1..{page_count})."
            )
        if p not in seen:
            seen.add(p)
            result.append(p)

    if isinstance(pages, int):
        _add(pages)
        return result

    if isinstance(pages, list):
        for item in pages:
            _add(int(item))
        if not result:
            raise ValueError("Page list must not be empty.")
        return result

    spec = str(pages).strip()
    if not spec:
        raise ValueError("Page specification must not be empty.")

    for token in re.split(r"[,\s;]+", spec):
        if not token:
            continue
        if "-" in token:
            parts = token.split("-")
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                raise ValueError(f"Invalid page range token: '{token}'.")
            start, end = int(parts[0]), int(parts[1])
            if start > end:
                raise ValueError(
                    f"Invalid descending page range '{token}' ({start} > {end})."
                )
            for p in range(start, end + 1):
                _add(p)
        else:
            if not token.isdigit():
                raise ValueError(f"Invalid page number token: '{token}'.")
            _add(int(token))

    if not result:
        raise ValueError(f"No valid pages parsed from '{pages}'.")
    return result


def _normalize_unicode(text: str) -> str:
    """Expand PDF ligatures (fi, fl, ff) and normalize compatibility spaces."""
    return unicodedata.normalize("NFKC", text)


def _clean_page_text(text: str) -> str:
    """Normalize extracted PDF text while preserving paragraph structure."""
    text = _normalize_unicode(text)
    lines = [line.rstrip() for line in text.splitlines()]
    joined = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", joined)


def _clean_cell(val: Any) -> str:
    """Normalize a table cell value to a compact single-line string."""
    if val is None:
        return ""
    return re.sub(r"\s+", " ", _normalize_unicode(str(val))).strip()


def list_datasheets(
    directory: str | None = None,
    pattern: str = "*.pdf",
) -> dict[str, Any]:
    """List PDFs in `directory` (defaults to `docs/datasheets/`) with metadata."""
    base_dir = (
        Path(directory).expanduser().resolve()
        if directory
        else get_default_datasheet_dir()
    )
    if not base_dir.exists() or not base_dir.is_dir():
        return {
            "directory": str(base_dir),
            "pattern": pattern,
            "count": 0,
            "files": [],
            "error": f"Directory not found: {base_dir}",
        }

    entries: list[dict[str, Any]] = []
    for pdf_path in sorted(base_dir.glob(pattern)):
        if not pdf_path.is_file():
            continue
        size_bytes = pdf_path.stat().st_size
        entry: dict[str, Any] = {
            "filename": pdf_path.name,
            "path": str(pdf_path.resolve()),
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 2),
        }
        try:
            with fitz.open(pdf_path) as doc:
                meta = doc.metadata or {}
                entry["page_count"] = doc.page_count
                entry["title"] = (meta.get("title") or "").strip() or None
        except Exception as exc:
            entry["page_count"] = None
            entry["title"] = None
            entry["error"] = str(exc)
        entries.append(entry)

    return {
        "directory": str(base_dir),
        "pattern": pattern,
        "count": len(entries),
        "files": entries,
    }


def pdf_toc(path: str) -> dict[str, Any]:
    """Return table of contents / bookmarks (`level`, `title`, `page`) and page count."""
    pdf_path = resolve_pdf_path(path)
    with fitz.open(pdf_path) as doc:
        raw_toc = doc.get_toc(simple=True)
        meta = doc.metadata or {}
        toc = [
            {"level": int(level), "title": str(title).strip(), "page": int(page)}
            for level, title, page in raw_toc
        ]
        return {
            "path": str(pdf_path),
            "filename": pdf_path.name,
            "page_count": doc.page_count,
            "title": (meta.get("title") or "").strip() or None,
            "toc_count": len(toc),
            "toc": toc,
        }


def pdf_search(
    path: str,
    query: str,
    regex: bool = False,
    max_hits: int = 20,
    context_chars: int = 120,
) -> dict[str, Any]:
    """Fast case-insensitive keyword or regex search returning compact `{page, match, snippet}` hits."""
    if not query:
        raise ValueError("Search query must not be empty.")
    if max_hits < 1:
        raise ValueError("max_hits must be >= 1.")
    if context_chars < 0:
        raise ValueError("context_chars must be >= 0.")

    pattern_str = query if regex else re.escape(query)
    try:
        rx = re.compile(pattern_str, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Invalid regex pattern '{query}': {exc}") from exc

    pdf_path = resolve_pdf_path(path)
    half_ctx = context_chars // 2
    hits: list[dict[str, Any]] = []
    truncated = False

    with fitz.open(pdf_path) as doc:
        page_count = doc.page_count
        for page_idx in range(page_count):
            raw_text = doc.load_page(page_idx).get_text("text")
            if not raw_text:
                continue
            # Normalize ligatures and whitespace so wrapped phrases & ligatures match cleanly
            norm_text = re.sub(r"\s+", " ", _normalize_unicode(raw_text)).strip()
            for m in rx.finditer(norm_text):
                if len(hits) >= max_hits:
                    truncated = True
                    break
                start, end = m.span()
                ctx_start = max(0, start - half_ctx)
                ctx_end = min(len(norm_text), end + half_ctx)
                snippet = norm_text[ctx_start:ctx_end].strip()
                if ctx_start > 0:
                    snippet = "..." + snippet
                if ctx_end < len(norm_text):
                    snippet = snippet + "..."
                hits.append(
                    {
                        "page": page_idx + 1,
                        "match": m.group(0),
                        "snippet": snippet,
                    }
                )
            if truncated:
                break

    return {
        "path": str(pdf_path),
        "filename": pdf_path.name,
        "page_count": page_count,
        "query": query,
        "regex": regex,
        "hit_count": len(hits),
        "truncated": truncated,
        "hits": hits,
    }


def pdf_extract_pages(
    path: str,
    pages: str | int | list[int],
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Extract clean text from specific 1-indexed pages/ranges, truncating cleanly at `max_chars`."""
    if max_chars < 100:
        raise ValueError("max_chars must be >= 100.")

    pdf_path = resolve_pdf_path(path)
    with fitz.open(pdf_path) as doc:
        page_count = doc.page_count
        page_nums = parse_page_spec(pages, page_count)

        raw_pages: list[tuple[int, str]] = []
        total_chars = 0
        for pno in page_nums:
            text = _clean_page_text(doc.load_page(pno - 1).get_text("text"))
            raw_pages.append((pno, text))
            total_chars += len(text)

    remaining = max_chars
    returned_chars = 0
    truncated = False
    extracted: list[dict[str, Any]] = []

    for pno, text in raw_pages:
        if remaining <= 0:
            truncated = True
            break
        if len(text) <= remaining:
            extracted.append({"page": pno, "char_count": len(text), "text": text})
            returned_chars += len(text)
            remaining -= len(text)
        else:
            # Truncate cleanly at a newline or word boundary when possible
            cut = text[:remaining]
            last_nl = cut.rfind("\n")
            last_sp = cut.rfind(" ")
            if last_nl > remaining * 0.7:
                cut = cut[:last_nl]
            elif last_sp > remaining * 0.7:
                cut = cut[:last_sp]
            cut = cut.rstrip()
            extracted.append(
                {
                    "page": pno,
                    "char_count": len(cut),
                    "full_page_chars": len(text),
                    "truncated": True,
                    "text": cut,
                }
            )
            returned_chars += len(cut)
            remaining = 0
            truncated = True

    result: dict[str, Any] = {
        "path": str(pdf_path),
        "filename": pdf_path.name,
        "page_count": page_count,
        "requested_pages": page_nums,
        "total_chars": total_chars,
        "returned_chars": returned_chars,
        "truncated": truncated,
        "pages": extracted,
    }
    if truncated:
        result["truncation_notice"] = (
            f"Output truncated to {returned_chars} of {total_chars} total chars "
            f"(max_chars={max_chars}). Request fewer pages or increase max_chars."
        )
    return result


def pdf_extract_tables(path: str, page: int) -> dict[str, Any]:
    """Extract structured tables from a single 1-indexed page.

    Uses PyMuPDF's `page.find_tables()` when available, falling back to `pdfplumber`
    if installed, or returning a clean notice if neither table engine is available.
    """
    pdf_path = resolve_pdf_path(path)
    with fitz.open(pdf_path) as doc:
        page_count = doc.page_count
        if page < 1 or page > page_count:
            raise ValueError(f"Page {page} is out of range (valid: 1..{page_count}).")
        fitz_page = doc.load_page(page - 1)

        if hasattr(fitz_page, "find_tables"):
            # Suppress PyMuPDF's one-time stdout advisory about pymupdf_layout
            # so the MCP stdio JSON-RPC stream is never corrupted.
            strategy = "lines"
            with contextlib.redirect_stdout(io.StringIO()):
                finder = fitz_page.find_tables()
                if not finder.tables:
                    # Many engineering datasheets (u-blox, TI, ST, ADI) use horizontal rules
                    # without vertical grid lines; fall back to text-aligned columns.
                    finder = fitz_page.find_tables(
                        vertical_strategy="text",
                        horizontal_strategy="lines",
                    )
                    strategy = "lines+text"
            tables_out: list[dict[str, Any]] = []
            for idx, tbl in enumerate(finder.tables):
                raw_rows = tbl.extract() or []
                cleaned_rows = [
                    [_clean_cell(c) for c in row] for row in raw_rows
                ]
                # Drop completely empty rows
                cleaned_rows = [r for r in cleaned_rows if any(r)]
                headers = cleaned_rows[0] if cleaned_rows else []
                data_rows = cleaned_rows[1:] if len(cleaned_rows) > 1 else []
                bbox = [round(float(v), 2) for v in tbl.bbox] if tbl.bbox else None
                tables_out.append(
                    {
                        "index": idx,
                        "bbox": bbox,
                        "row_count": len(data_rows),
                        "col_count": len(headers) if headers else (len(cleaned_rows[0]) if cleaned_rows else 0),
                        "headers": headers,
                        "rows": data_rows,
                    }
                )
            return {
                "path": str(pdf_path),
                "filename": pdf_path.name,
                "page": page,
                "page_count": page_count,
                "engine": f"pymupdf ({strategy})",
                "table_count": len(tables_out),
                "tables": tables_out,
            }

    # Optional fallback to pdfplumber
    try:
        import pdfplumber  # type: ignore[import-not-found]
    except ImportError:
        return {
            "path": str(pdf_path),
            "filename": pdf_path.name,
            "page": page,
            "page_count": page_count,
            "engine": "unavailable",
            "table_count": 0,
            "tables": [],
            "notice": (
                "No table extraction engine available. Upgrade PyMuPDF (>=1.23) "
                "or install optional `pdfplumber`."
            ),
        }

    with pdfplumber.open(pdf_path) as pdoc:
        ppage = pdoc.pages[page - 1]
        raw_tables = ppage.extract_tables() or []
        tables_out = []
        for idx, raw_rows in enumerate(raw_tables):
            cleaned_rows = [[_clean_cell(c) for c in row] for row in raw_rows]
            cleaned_rows = [r for r in cleaned_rows if any(r)]
            headers = cleaned_rows[0] if cleaned_rows else []
            data_rows = cleaned_rows[1:] if len(cleaned_rows) > 1 else []
            tables_out.append(
                {
                    "index": idx,
                    "bbox": None,
                    "row_count": len(data_rows),
                    "col_count": len(headers),
                    "headers": headers,
                    "rows": data_rows,
                }
            )
        return {
            "path": str(pdf_path),
            "filename": pdf_path.name,
            "page": page,
            "page_count": page_count,
            "engine": "pdfplumber",
            "table_count": len(tables_out),
            "tables": tables_out,
        }


def pdf_render_page(
    path: str,
    page: int,
    dpi: int = 150,
    crop_bbox: list[float] | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Render a single 1-indexed page (or normalized `[x0, y0, x1, y1]` crop) to PNG.

    Strictly read-only on the source PDF. Saves PNG to temp/scratch dir unless `out_png` is given.
    """
    if dpi < 36 or dpi > 600:
        raise ValueError("dpi must be between 36 and 600.")

    norm_crop: list[float] | None = None
    if crop_bbox is not None:
        if len(crop_bbox) != 4:
            raise ValueError("crop_bbox must be a 4-element list [x0, y0, x1, y1].")
        x0, y0, x1, y1 = (float(v) for v in crop_bbox)
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError(
                "crop_bbox values must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1."
            )
        norm_crop = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]

    pdf_path = resolve_pdf_path(path)
    with fitz.open(pdf_path) as doc:
        page_count = doc.page_count
        if page < 1 or page > page_count:
            raise ValueError(f"Page {page} is out of range (valid: 1..{page_count}).")
        fitz_page = doc.load_page(page - 1)
        rect = fitz_page.rect

        clip: fitz.Rect | None = None
        if norm_crop is not None:
            x0, y0, x1, y1 = norm_crop
            clip = fitz.Rect(
                rect.x0 + x0 * rect.width,
                rect.y0 + y0 * rect.height,
                rect.x0 + x1 * rect.width,
                rect.y0 + y1 * rect.height,
            )

        scale = dpi / 72.0
        matrix = fitz.Matrix(scale, scale)
        pix = fitz_page.get_pixmap(matrix=matrix, clip=clip, alpha=False)

        if out_png:
            target = Path(out_png).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            scratch = get_render_scratch_dir()
            path_hash = hashlib.sha1(str(pdf_path).encode("utf-8")).hexdigest()[:8]
            safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", pdf_path.stem)[:48]
            crop_tag = ""
            if norm_crop is not None:
                crop_tag = (
                    f"_crop_{int(norm_crop[0]*100):02d}_{int(norm_crop[1]*100):02d}_"
                    f"{int(norm_crop[2]*100):02d}_{int(norm_crop[3]*100):02d}"
                )
            target = (
                scratch
                / f"{safe_stem}_{path_hash}_p{page}_{dpi}dpi{crop_tag}.png"
            )

        pix.save(str(target))
        width_px = pix.width
        height_px = pix.height

    size_bytes = target.stat().st_size
    return {
        "path": str(pdf_path),
        "filename": pdf_path.name,
        "page": page,
        "page_count": page_count,
        "dpi": dpi,
        "crop_bbox": norm_crop,
        "out_png": str(target),
        "width_px": width_px,
        "height_px": height_px,
        "size_bytes": size_bytes,
    }

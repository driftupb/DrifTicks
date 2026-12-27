"""Mouser Search API client (part-number + keyword search) with compact normalization.

Builds directly on ``MouserClient``, ``MouserCache``, ``normalize_mouser_part``,
and ``select_mouser_variant`` from ``tools/kicad/bom_consolidator.py`` so rate
limiting (25/min, 1000/day UTC), caching, and variant selection stay consistent.
"""

from __future__ import annotations

from decimal import Decimal
import json
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .core import (
    MouserClient,
    MouserError,
    clean,
    discover_api_key,
    lifecycle_problem,
    load_cache,
    looks_like_mpn,
    norm,
    normalize_mouser_part,
    positive_int,
    price_schedule,
    redact_secrets,
    select_mouser_variant,
    unit_price,
    utc_now,
)

KEYWORD_ENDPOINT = "https://api.mouser.com/api/v1/search/keyword"
KEYWORD_MFR_ENDPOINT = "https://api.mouser.com/api/v2/search/keywordandmanufacturer"

# Important Mouser ProductAttributes keys worth surfacing in compact outputs
_PRIORITY_ATTR_PATTERNS = (
    "package / case",
    "case code - in",
    "case code",
    "mounting style",
    "packaging",
    "capacitance",
    "resistance",
    "inductance",
    "voltage rating",
    "tolerance",
    "dielectric",
    "temperature coefficient",
    "power rating",
    "current rating",
    "output current",
    "supply voltage",
    "core",
    "program memory size",
    "data ram size",
    "maximum clock frequency",
    "number of i/os",
    "interface type",
    "frequency",
)

_PACKAGE_RE = re.compile(
    r"\b(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512"
    r"|LQFP-?\d+|TQFP-?\d+|QFP-?\d+|QFN-?\d+|UFQFPN-?\d+|VQFN-?\d+|DFN-?\d+"
    r"|SOIC-?\d+|SOP-?\d+|SSOP-?\d+|TSSOP-?\d+|MSOP-?\d+|SOT-?\d+(?:-\d+)?"
    r"|SC-?\d+|TO-?\d+(?:-\d+)?|BGA-?\d+|TFBGA-?\d+|UFBGA-?\d+|LFBGA-?\d+"
    r"|WLCSP-?\d+|LGA-?\d+|DIP-?\d+|PDIP-?\d+|DO-?\d+|SMA|SMB|SMC|SOD-?\d+)\b",
    re.IGNORECASE,
)


def extract_attributes(raw_part: dict[str, Any], max_attrs: int = 10) -> tuple[str, dict[str, str]]:
    """Extract a concise package string and up to ``max_attrs`` key attributes."""
    attrs_raw = raw_part.get("ProductAttributes") or []
    parsed: dict[str, str] = {}
    package = ""

    if isinstance(attrs_raw, list):
        for item in attrs_raw:
            if not isinstance(item, dict):
                continue
            name = clean(item.get("AttributeName") or "")
            val = clean(item.get("AttributeValue") or "")
            if not name or not val:
                continue
            parsed[name] = val
            lname = name.casefold()
            if not package and lname in ("package / case", "case code - in", "case code"):
                package = val

    # Fallback: infer package token from description
    if not package:
        desc = clean(raw_part.get("Description") or "")
        m = _PACKAGE_RE.search(desc)
        if m:
            package = m.group(1).upper()

    # Keep only priority attributes first, then fill up to max_attrs
    compact: dict[str, str] = {}
    for pat in _PRIORITY_ATTR_PATTERNS:
        for k, v in parsed.items():
            if pat in k.casefold() and k not in compact:
                compact[k] = v
                if len(compact) >= max_attrs:
                    break
        if len(compact) >= max_attrs:
            break
    if len(compact) < max_attrs:
        for k, v in parsed.items():
            if k not in compact:
                compact[k] = v
                if len(compact) >= max_attrs:
                    break

    return package, compact


def normalize_rich_part(raw_part: dict[str, Any] | None, query: str = "", now=None) -> dict[str, Any]:
    """Normalize a raw Mouser API part dict into our cache-compatible enriched dict."""
    entry = normalize_mouser_part(raw_part, query, now=now)
    if raw_part:
        package, attributes = extract_attributes(raw_part)
        entry["rohs"] = clean(raw_part.get("ROHSStatus") or "")
        entry["lead_time"] = clean(raw_part.get("LeadTime") or "")
        entry["package"] = package
        entry["attributes"] = attributes
    else:
        entry.setdefault("rohs", "")
        entry.setdefault("lead_time", "")
        entry.setdefault("package", "")
        entry.setdefault("attributes", {})
    return entry


def to_compact_part(entry: dict[str, Any], cached: bool = False) -> dict[str, Any]:
    """Format an internal normalized/cached entry into a compact agent-facing dict."""
    if not entry or not entry.get("found"):
        return {
            "found": False,
            "queried_mpn": entry.get("queried_mpn", "") if entry else "",
            "cached": cached,
        }

    # Trim price_breaks to compact list and flatten first break for direct access
    breaks = [
        {"qty": pb["qty"], "unit_price": pb["unit_price"], "currency": pb["currency"]}
        for pb in (entry.get("price_breaks") or [])[:8]
    ]
    first_break = breaks[0] if breaks else None
    package = entry.get("package") or ""
    if not package:
        m = _PACKAGE_RE.search(entry.get("description") or "")
        if m:
            package = m.group(1).upper()

    out: dict[str, Any] = {
        "found": True,
        "mpn": entry.get("mfr_pn") or entry.get("queried_mpn") or "",
        "mouser_pn": entry.get("mouser_pn") or "",
        "manufacturer": entry.get("manufacturer") or "",
        "description": entry.get("description") or "",
        "category": entry.get("category") or "",
        "stock": entry.get("stock", 0),
        "min_qty": entry.get("min_qty", 1),
        "mult_qty": entry.get("mult_qty", 1),
        "unit_price": first_break["unit_price"] if first_break else None,
        "currency": first_break["currency"] if first_break else None,
        "unit_price_qty": first_break["qty"] if first_break else None,
        "price_breaks": breaks,
        "lifecycle": entry.get("lifecycle") or ("Discontinued" if entry.get("discontinued") else "Active"),
        "lifecycle_problem": lifecycle_problem(entry),
        "rohs": entry.get("rohs") or "",
        "package": package,
        "datasheet_url": entry.get("datasheet_url") or "",
    }
    if entry.get("suggested_replacement"):
        out["suggested_replacement"] = entry["suggested_replacement"]
    if entry.get("lead_time"):
        out["lead_time"] = entry["lead_time"]
    if entry.get("attributes"):
        out["attributes"] = entry["attributes"]
    if cached:
        out["cached"] = True
        out["fetched_at"] = entry.get("fetched_at", "")
    return out


class ExtendedMouserClient(MouserClient):
    """MouserClient extended with keyword search and enriched caching."""

    def request_keyword(
        self,
        keyword: str,
        records: int = 25,
        starting_record: int = 0,
        in_stock_only: bool = False,
        rohs_only: bool = False,
        manufacturer: str = "",
    ) -> tuple[list[dict[str, Any]], int]:
        """Call Mouser Search API keyword (or keyword+manufacturer) endpoint."""
        if not self.api_key:
            raise MouserError("MOUSER_API_KEY is not configured. Set it in env, Windows registry, or .env.")
        kw = clean(keyword)
        if not kw:
            raise MouserError("Search query cannot be empty.")

        self.rate_limit()

        if in_stock_only and rohs_only:
            search_options = "RohsAndInStock"
        elif in_stock_only:
            search_options = "InStock"
        elif rohs_only:
            search_options = "Rohs"
        else:
            search_options = "None"

        capped_records = max(1, min(int(records), 50))
        start_idx = max(0, int(starting_record))

        if clean(manufacturer):
            endpoint = KEYWORD_MFR_ENDPOINT
            payload: dict[str, Any] = {
                "SearchByKeywordMfrNameRequest": {
                    "manufacturerName": clean(manufacturer),
                    "keyword": kw,
                    "records": capped_records,
                    "pageNumber": (start_idx // capped_records) + 1,
                    "searchOptions": search_options,
                    "searchWithYourSignUpLanguage": "en",
                }
            }
        else:
            endpoint = KEYWORD_ENDPOINT
            payload = {
                "SearchByKeywordRequest": {
                    "keyword": kw,
                    "records": capped_records,
                    "startingRecord": start_idx,
                    "searchOptions": search_options,
                    "searchWithYourSignUpLanguage": "en",
                }
            }

        url = endpoint + "?" + urllib.parse.urlencode({"apiKey": self.api_key})
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self.opener(req, timeout=25) as response:
                data = json.loads(response.read().decode("utf-8-sig"))
        except urllib.error.HTTPError as exc:
            advice = (
                " Check your Search API key."
                if exc.code in (401, 403)
                else " Try again later."
                if exc.code == 429
                else ""
            )
            raise MouserError(f"Mouser returned HTTP {exc.code}.{advice}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise MouserError(
                redact_secrets(
                    f"Mouser keyword search failed: {type(exc).__name__}. Check connectivity and retry.",
                    self.api_key,
                )
            ) from None

        if not isinstance(data, dict) or data.get("Errors"):
            errs = data.get("Errors") if isinstance(data, dict) else None
            msg = "; ".join(
                clean(e.get("Message") or e.get("Code") or str(e))
                for e in (errs or [])
                if isinstance(e, dict)
            )
            raise MouserError(
                redact_secrets(f"Mouser API error: {msg or 'Unknown error'}.", self.api_key)
            )

        results = data.get("SearchResults")
        if not isinstance(results, dict) or not isinstance(results.get("Parts"), list):
            raise MouserError("Mouser returned an incomplete search response.")
        parts = [p for p in results["Parts"] if isinstance(p, dict) and clean(p.get("MouserPartNumber") or "")]
        total = positive_int(results.get("NumberOfResult"), len(parts))
        return parts, total

    def get_part_enriched(self, mpn: str, fresh: bool = False) -> tuple[dict[str, Any], bool]:
        """Look up a single MPN (or Mouser PN) with cache support and enriched attributes."""
        query = clean(mpn)
        if not query:
            raise MouserError("MPN cannot be empty.")

        if not fresh:
            cached = self.cache.lookup(query, fresh=True, now=self.now())
            if cached is not None:
                return cached, True

        parts, _ = self.request_parts([query])
        selected = select_mouser_variant(parts, query)
        entry = normalize_rich_part(selected, query, now=self.now())
        self.cache.put(entry)
        self.cache.save()
        return entry, False


def make_client(cache=None) -> tuple[ExtendedMouserClient, Any]:
    """Instantiate an ``ExtendedMouserClient`` backed by the external cache."""
    c = cache if cache is not None else load_cache()
    key, _ = discover_api_key()
    return ExtendedMouserClient(api_key=key, cache=c), c


def _matches_filters(entry: dict[str, Any], filters: dict[str, Any] | None) -> bool:
    if not filters:
        return True
    mfr = clean(filters.get("manufacturer") or "")
    if mfr and mfr.casefold() not in (entry.get("manufacturer") or "").casefold():
        return False
    category = clean(filters.get("category") or "")
    if category and category.casefold() not in (entry.get("category") or "").casefold():
        return False
    pkg = clean(filters.get("package") or "")
    if pkg:
        haystack = f"{entry.get('package', '')} {entry.get('description', '')}".casefold()
        if pkg.casefold() not in haystack:
            return False
    if filters.get("active_only") and lifecycle_problem(entry):
        return False
    min_stock = filters.get("min_stock")
    if min_stock is not None:
        try:
            if entry.get("stock", 0) < int(min_stock):
                return False
        except (TypeError, ValueError):
            pass
    max_price = filters.get("max_unit_price")
    if max_price is not None:
        try:
            limit = Decimal(str(max_price))
            qty = int(filters.get("price_qty", 1))
            price, _ = unit_price(qty, entry)
            if price is None or price > limit:
                return False
        except Exception:
            pass
    return True


def search_parts_impl(
    query: str,
    max_results: int = 10,
    in_stock_only: bool = False,
    filters: dict[str, Any] | None = None,
    cache=None,
) -> dict[str, Any]:
    """Search Mouser by MPN or keyword and return compact normalized rows."""
    q = clean(query)
    if not q:
        return {"ok": False, "error": "Query cannot be empty."}
    max_n = max(1, min(int(max_results), 50))
    filters = filters or {}
    rohs_only = bool(filters.get("rohs_only", False))
    manufacturer = clean(filters.get("manufacturer") or "")

    client, c = make_client(cache)

    # Decide whether to try part-number search first (single MPN-like token without spaces)
    use_partnumber = (
        " " not in q
        and "|" not in q
        and not manufacturer
        and not in_stock_only
        and not rohs_only
        and looks_like_mpn(q)
    )

    raw_parts: list[dict[str, Any]] = []
    total_reported = 0
    mode = "keyword"

    if use_partnumber:
        try:
            raw_parts, total_reported = client.request_parts([q])
            mode = "partnumber"
        except MouserError:
            raw_parts = []
        if not raw_parts:
            raw_parts, total_reported = client.request_keyword(
                q,
                records=min(50, max(max_n * 2, 15)),
                in_stock_only=in_stock_only,
                rohs_only=rohs_only,
                manufacturer=manufacturer,
            )
            mode = "keyword"
    else:
        raw_parts, total_reported = client.request_keyword(
            q,
            records=min(50, max(max_n * 2, 20)),
            in_stock_only=in_stock_only,
            rohs_only=rohs_only,
            manufacturer=manufacturer,
        )
        mode = "keyword"

    now = utc_now()
    rows: list[dict[str, Any]] = []
    seen_mouser_pn: set[str] = set()
    for part in raw_parts:
        entry = normalize_rich_part(part, query=part.get("ManufacturerPartNumber") or q, now=now)
        mpn_key = norm(entry.get("mouser_pn") or "")
        if not mpn_key or mpn_key in seen_mouser_pn:
            continue
        if in_stock_only and entry.get("stock", 0) <= 0:
            continue
        if not _matches_filters(entry, filters):
            continue
        seen_mouser_pn.add(mpn_key)
        rows.append(to_compact_part(entry, cached=False))
        if len(rows) >= max_n:
            break

    return {
        "ok": True,
        "query": q,
        "search_mode": mode,
        "in_stock_only": in_stock_only,
        "total_reported": total_reported,
        "returned": len(rows),
        "parts": rows,
    }


def get_part_impl(mpn: str, fresh: bool = False, cache=None) -> dict[str, Any]:
    """Exact/best-variant MPN lookup with MouserCache caching."""
    q = clean(mpn)
    if not q:
        return {"ok": False, "error": "MPN cannot be empty."}
    client, _ = make_client(cache)
    entry, was_cached = client.get_part_enriched(q, fresh=fresh)
    result = to_compact_part(entry, cached=was_cached)
    result["ok"] = True
    return result

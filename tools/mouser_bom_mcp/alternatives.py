"""Alternative / drop-in part finder with package & electrical constraints."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Any

from .core import (
    clean,
    footprint_key,
    lifecycle_problem,
    norm,
    price_schedule,
    select_mouser_variant,
    unit_price,
    utc_now,
)
from .mouser_api import (
    make_client,
    normalize_rich_part,
    to_compact_part,
)

# Imperial SMD chip package size order (smallest -> largest)
SMD_PACKAGE_ORDER: tuple[str, ...] = (
    "01005",
    "0201",
    "0402",
    "0603",
    "0805",
    "1206",
    "1210",
    "1808",
    "1812",
    "2010",
    "2220",
    "2512",
)
_SMD_RANK: dict[str, int] = {code: idx for idx, code in enumerate(SMD_PACKAGE_ORDER)}
_SMD_CODE_RE = re.compile(r"\b(01005|0201|0402|0603|0805|1206|1210|1808|1812|2010|2220|2512)\b")

# Ordered device-family classifiers (more specific families first, e.g. ESD/TVS before generic diode)
_DEVICE_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("esd_tvs", ("esd", "tvs", "transient voltage", "varistor", "surge suppressor")),
    ("capacitor", ("capacitor", "mlcc", "tantalum", "electrolytic", "supercapacitor")),
    ("resistor", ("resistor", "potentiometer", "thermistor", "current sense")),
    ("inductor", ("inductor", "ferrite", "choke", "bead", "transformer")),
    ("mosfet", ("mosfet", "sic fet", "gan fet")),
    ("transistor_bjt", ("transistor", "bipolar", "pre-biased", "darlington", "igbt", "jfet")),
    ("diode", ("diode", "rectifier", "schottky", "zener")),
    ("mcu", ("microcontroller", "mcu", "microprocessor", "fpga", "dsp")),
    ("regulator", ("regulator", "ldo", "dc-dc", "switching controller", "buck", "boost", "pmic", "power management")),
    ("opamp", ("amplifier", "op amp", "comparator", "instrumentation")),
    ("crystal_osc", ("crystal", "oscillator", "resonator", "clock generator")),
    ("led", ("led", "light emitting")),
    ("optocoupler", ("optocoupler", "isolator", "photocoupler")),
    ("connector", ("connector", "header", "receptacle", "terminal block", "usb")),
    ("switch_relay", ("switch", "relay", "pushbutton")),
    ("fuse", ("fuse", "ptc")),
    ("sensor", ("sensor", "accelerometer", "gyroscope", "imu", "magnetometer")),
    ("rf_gnss", ("gnss", "gps", "antenna", "bluetooth", "wifi", "transceiver", "lora")),
)

_CATEGORY_STOPWORDS = frozenset(
    {"smd", "smt", "surface", "mount", "through", "hole", "general", "purpose", "standard", "series", "ic", "ics", "and", "the", "for", "with"}
)
_QUERY_NOISE_WORDS = frozenset({"pbfree", "pb-free", "rohs", "lead-free", "leadfree", "smd/smt", "smd", "smt"})

_FAMILY_SEARCH_PREFIX: dict[str, str] = {
    "esd_tvs": "ESD TVS Diode",
    "capacitor": "MLCC",
    "resistor": "Resistor",
    "inductor": "Inductor",
    "mosfet": "MOSFET",
    "transistor_bjt": "Transistor",
    "diode": "Diode",
    "regulator": "Voltage Regulator",
    "opamp": "Op Amp",
    "crystal_osc": "Crystal Oscillator",
    "mcu": "MCU",
}


def classify_device_family(category: str, description: str = "") -> str:
    """Map a Mouser category (falling back to description) to a canonical device family."""
    cat_lower = clean(category).casefold()
    if cat_lower:
        for family, keywords in _DEVICE_FAMILIES:
            if any(kw in cat_lower for kw in keywords):
                return family
        return ""
    desc_lower = clean(description).casefold()
    if desc_lower:
        for family, keywords in _DEVICE_FAMILIES:
            if any(kw in desc_lower for kw in keywords):
                return family
    return ""


def _category_tokens(category: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", clean(category).casefold())
    return {t for t in tokens if len(t) >= 2 and t not in _CATEGORY_STOPWORDS}


def is_same_device_category(source_entry: dict[str, Any], cand_entry: dict[str, Any]) -> bool:
    """Return True if candidate belongs to the same device category/family as source."""
    src_cat = clean(source_entry.get("category") or "")
    cand_cat = clean(cand_entry.get("category") or "")
    if src_cat and cand_cat and src_cat.casefold() == cand_cat.casefold():
        return True

    src_fam = classify_device_family(src_cat, source_entry.get("description") or "")
    cand_fam = classify_device_family(cand_cat, cand_entry.get("description") or "")
    if src_fam or cand_fam:
        return bool(src_fam and cand_fam and src_fam == cand_fam)

    # Neither mapped to a known family: require category token overlap when both have categories
    if src_cat and cand_cat:
        return bool(_category_tokens(src_cat) & _category_tokens(cand_cat))
    return True


def _extract_smd_code(text: str) -> str:
    m = _SMD_CODE_RE.search(text or "")
    return m.group(1) if m else ""


def _package_text(entry: dict[str, Any]) -> str:
    attrs = entry.get("attributes") or {}
    attr_pkg = " ".join(
        str(v)
        for k, v in attrs.items()
        if any(tok in k.casefold() for tok in ("package", "case", "mounting"))
    )
    return f"{entry.get('package', '')} {attr_pkg} {entry.get('description', '')}".strip()


def check_constraints(entry: dict[str, Any], constraints: dict[str, Any] | None) -> tuple[bool, str]:
    """Return ``(passes, reason)`` for a candidate part against optional constraints."""
    if not constraints:
        return True, ""

    pkg_text = _package_text(entry)
    pkg_upper = pkg_text.upper()

    # 1. Minimum SMD package size (e.g. min_smd_package="0603" rejects 0402, 0201, 01005)
    min_smd = clean(constraints.get("min_smd_package") or "")
    if min_smd:
        min_smd_code = _extract_smd_code(min_smd)
        if min_smd_code in _SMD_RANK:
            cand_code = _extract_smd_code(pkg_text)
            if cand_code and _SMD_RANK[cand_code] < _SMD_RANK[min_smd_code]:
                return False, f"SMD package {cand_code} < {min_smd_code}"

    # 2. Excluded package families (e.g. ["BGA", "LGA", "WLCSP"])
    exclude_pkgs = constraints.get("exclude_packages") or []
    if isinstance(exclude_pkgs, str):
        exclude_pkgs = [exclude_pkgs]
    for banned in exclude_pkgs:
        token = clean(banned).upper()
        if token and re.search(rf"(?<![A-Z0-9]){re.escape(token)}|{re.escape(token)}", pkg_upper):
            return False, f"Excluded package: {token}"

    # 3. Required package(s)
    req_pkgs = constraints.get("require_packages") or constraints.get("package") or []
    if isinstance(req_pkgs, str):
        req_pkgs = [req_pkgs] if clean(req_pkgs) else []
    if req_pkgs:
        if not any(clean(rp).upper() in pkg_upper for rp in req_pkgs if clean(rp)):
            return False, f"Package does not match required {req_pkgs}"

    # 4. RoHS only
    if constraints.get("rohs_only"):
        rohs = (entry.get("rohs") or "").casefold()
        if rohs and "non-rohs" in rohs:
            return False, "Non-RoHS"
        if rohs and "compliant" not in rohs and "exempt" not in rohs:
            return False, f"RoHS status: {entry.get('rohs')}"

    # 5. Manufacturer allow/deny lists
    mfr_lower = (entry.get("manufacturer") or "").casefold()
    allow_mfrs = constraints.get("manufacturers") or []
    if isinstance(allow_mfrs, str):
        allow_mfrs = [allow_mfrs] if clean(allow_mfrs) else []
    if allow_mfrs and not any(clean(m).casefold() in mfr_lower for m in allow_mfrs if clean(m)):
        return False, "Manufacturer not in allowlist"

    deny_mfrs = constraints.get("exclude_manufacturers") or []
    if isinstance(deny_mfrs, str):
        deny_mfrs = [deny_mfrs] if clean(deny_mfrs) else []
    if deny_mfrs and any(clean(m).casefold() in mfr_lower for m in deny_mfrs if clean(m)):
        return False, "Manufacturer excluded"

    # 6. Max unit price
    max_price = constraints.get("max_unit_price")
    if max_price is not None:
        try:
            limit = Decimal(str(max_price))
            qty = int(constraints.get("price_qty", 1))
            price, _ = unit_price(qty, entry)
            if price is None or price > limit:
                return False, f"Unit price exceeds {limit}"
        except Exception:
            pass

    return True, ""


def _build_search_query(source_entry: dict[str, Any], constraints: dict[str, Any]) -> str:
    override = clean(constraints.get("keyword_override") or "")
    if override:
        return override

    attrs = source_entry.get("attributes") or {}
    category = clean(source_entry.get("category") or "")
    desc = clean(source_entry.get("description") or "")
    pkg = clean(source_entry.get("package") or "")

    # Strip repeated category prefix that Mouser prepends to Description
    spec_text = desc
    if category and spec_text.casefold().startswith(category.casefold()):
        spec_text = spec_text[len(category):].strip(" -:,")

    # Join space-separated value+unit pairs (e.g. "2.2 uF" -> "2.2uF", "35 VDC" -> "35V")
    spec_text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s+(pF|nF|uF|mF|Ohm|kOhm|MOhm|uH|nH|mH|MHz|kHz|GHz)\b",
        r"\1\2",
        spec_text,
        flags=re.IGNORECASE,
    )
    spec_text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s+(?:VDC|VAC|volts?|V)\b",
        r"\1V",
        spec_text,
        flags=re.IGNORECASE,
    )

    # Try attribute-driven query if Mouser returned parametric ProductAttributes
    tokens: list[str] = []
    cat_lower = category.casefold()
    if "capacitor" in cat_lower or "mlcc" in cat_lower:
        tokens.append("MLCC")
        for key in ("Capacitance", "Voltage Rating DC", "Voltage Rating", "Dielectric", "Tolerance"):
            for k, v in attrs.items():
                if key.casefold() in k.casefold() and v not in tokens:
                    tokens.append(v)
                    break
        if pkg:
            tokens.append(pkg)
    elif "resistor" in cat_lower:
        tokens.append("Resistor")
        for key in ("Resistance", "Tolerance", "Power Rating"):
            for k, v in attrs.items():
                if key.casefold() in k.casefold() and v not in tokens:
                    tokens.append(v)
                    break
        if pkg:
            tokens.append(pkg)
    elif "inductor" in cat_lower:
        tokens.append("Inductor")
        for key in ("Inductance", "Maximum DC Current", "Current Rating"):
            for k, v in attrs.items():
                if key.casefold() in k.casefold() and v not in tokens:
                    tokens.append(v)
                    break
        if pkg:
            tokens.append(pkg)

    if len(tokens) >= 4:
        return " ".join(tokens[:6])

    # Build concise spec query from stripped description + category hint
    if spec_text:
        mfr_tokens = {w.casefold() for w in (source_entry.get("manufacturer") or "").split()}
        words = [w.strip(",;") for w in spec_text.split() if len(w.strip(",;")) >= 2]
        filtered = [
            w for w in words
            if w.casefold() not in mfr_tokens and w.casefold() not in _QUERY_NOISE_WORDS
        ]
        family = classify_device_family(category, desc)
        prefix = _FAMILY_SEARCH_PREFIX.get(family, "")
        parts = (prefix.split() if prefix else []) + filtered[:7]
        # Deduplicate case-insensitively while preserving order
        seen_toks: set[str] = set()
        deduped: list[str] = []
        for tok in parts:
            tl = tok.casefold()
            if tl not in seen_toks:
                seen_toks.add(tl)
                deduped.append(tok)
        query = " ".join(deduped[:8])
        if query:
            return query

    return clean(source_entry.get("mfr_pn") or source_entry.get("queried_mpn") or "")


def find_alternatives_impl(
    mpn: str,
    min_stock: int = 100,
    max_results: int = 5,
    constraints: dict[str, Any] | None = None,
    cache=None,
) -> dict[str, Any]:
    """Find active, in-stock alternative/equivalent parts for ``mpn``."""
    q = clean(mpn)
    if not q:
        return {"ok": False, "error": "MPN cannot be empty."}
    max_n = max(1, min(int(max_results), 25))
    min_stk = max(0, int(min_stock))
    constraints = dict(constraints or {})
    price_qty = int(constraints.get("price_qty", 1))

    client, _ = make_client(cache)
    source_entry, was_cached = client.get_part_enriched(q, fresh=False)

    if not source_entry.get("found"):
        return {
            "ok": False,
            "error": f"Reference MPN '{q}' was not found on Mouser; provide a valid MPN or use search_parts().",
            "queried_mpn": q,
        }

    src_mpn_norm = norm(source_entry.get("mfr_pn") or q)
    src_mouser_norm = norm(source_entry.get("mouser_pn") or "")
    src_pkg_key = footprint_key(source_entry.get("package") or "")
    src_price, src_currency = unit_price(price_qty, source_entry)

    candidates_raw: list[tuple[dict[str, Any], bool]] = []  # (entry, is_suggested_replacement)
    seen_keys: set[str] = {src_mouser_norm, src_mpn_norm}
    now = utc_now()

    # 1. Check Mouser's SuggestedReplacement first if present
    suggested_rep = clean(source_entry.get("suggested_replacement") or "")
    if suggested_rep:
        try:
            rep_parts, _ = client.request_parts([suggested_rep])
            best_rep = select_mouser_variant(rep_parts, suggested_rep)
            if best_rep:
                rep_entry = normalize_rich_part(best_rep, query=suggested_rep, now=now)
                candidates_raw.append((rep_entry, True))
        except Exception:
            pass

    # 2. Keyword search for equivalents in stock
    search_query = _build_search_query(source_entry, constraints)
    raw_parts, total_reported = client.request_keyword(
        search_query,
        records=50,
        in_stock_only=min_stk > 0,
        rohs_only=bool(constraints.get("rohs_only", False)),
    )
    for part in raw_parts:
        entry = normalize_rich_part(part, query=part.get("ManufacturerPartNumber") or search_query, now=now)
        candidates_raw.append((entry, False))

    accepted: list[tuple[tuple, dict[str, Any]]] = []
    rejected_count = 0

    allow_diff_cat = bool(constraints.get("allow_different_category", False))

    for entry, is_suggested in candidates_raw:
        if not entry.get("found"):
            continue
        m_key = norm(entry.get("mouser_pn") or "")
        mpn_key = norm(entry.get("mfr_pn") or "")
        if not m_key or m_key in seen_keys or (mpn_key and mpn_key in seen_keys):
            continue
        if not allow_diff_cat and not is_suggested and not is_same_device_category(source_entry, entry):
            rejected_count += 1
            continue
        if lifecycle_problem(entry):
            rejected_count += 1
            continue
        if entry.get("stock", 0) < min_stk:
            rejected_count += 1
            continue
        ok, _reason = check_constraints(entry, constraints)
        if not ok:
            rejected_count += 1
            continue

        seen_keys.add(m_key)
        if mpn_key:
            seen_keys.add(mpn_key)

        cand_price, cand_currency = unit_price(price_qty, entry)
        same_pkg = bool(src_pkg_key and footprint_key(entry.get("package") or "") == src_pkg_key)

        # Rank: suggested replacement first, then same package, then lower price (when same currency), then higher stock
        comparable_price = (
            cand_price
            if (cand_price is not None and (not src_currency or cand_currency == src_currency))
            else Decimal("Infinity")
        )
        rank_key = (
            not is_suggested,
            not same_pkg,
            comparable_price,
            -entry.get("stock", 0),
            entry.get("min_qty", 1),
            m_key,
        )

        compact = to_compact_part(entry, cached=False)
        if cand_price is not None and price_qty != 1:
            compact["unit_price"] = str(cand_price)
            compact["currency"] = cand_currency or compact.get("currency")
            compact["unit_price_qty"] = price_qty
        compact["is_suggested_replacement"] = is_suggested
        compact["same_package"] = same_pkg
        if src_price is not None and cand_price is not None and cand_currency == src_currency:
            delta = cand_price - src_price
            compact["unit_price_delta"] = f"{delta:+.4f} {cand_currency}"
        accepted.append((rank_key, compact))

    accepted.sort(key=lambda item: item[0])
    top = [item[1] for item in accepted[:max_n]]

    return {
        "ok": True,
        "source_part": to_compact_part(source_entry, cached=was_cached),
        "search_query": search_query,
        "min_stock": min_stk,
        "constraints": constraints,
        "total_candidates_scanned": len(candidates_raw),
        "rejected_by_filters": rejected_count,
        "returned": len(top),
        "alternatives": top,
    }

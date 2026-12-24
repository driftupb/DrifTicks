"""KiCad and manual BOM consolidator. Run with Python 3.10+; no dependencies.

The Workspace and CSV functions are independent of Tk so validation and order
math can also be used from scripts. Importing this module does not open a window.
"""

import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

if sys.platform == "win32":
    import winreg
else:
    winreg = None


BASE_DIR = Path(__file__).resolve().parent
TIERS = (10, 25, 50, 100, 150, 200, 500)
CSV_COLUMNS = ("Reference", "Qty", "Value", "Footprint", "MPN")
SESSION_VERSION = 1


def clean(value):
    return str(value).strip()


def norm(value):
    return " ".join(clean(value).casefold().split())


def footprint_key(value):
    """Ignore KiCad library nicknames, but retain package names and pin counts."""
    return tuple(sorted({norm(part.rsplit(":", 1)[-1])
                         for part in clean(value).split(",") if part.strip()}))


def compatible_footprints(left, right):
    return not left or not right or left == right


def vendor_key(mpn):
    return re.sub(r"^\d{3}-", "", clean(mpn)).casefold()


def is_passive(reference, footprint):
    first = re.split(r"[,;\s]+", clean(reference))[0]
    return bool(re.match(r"^(?:FB|R|C|L|F)\d", first, re.I) or
                any(token in footprint.casefold() for token in
                    ("resistor", "capacitor", "inductor", "r_0", "c_0", "c_1", "ind")))


def integer(value, label="Quantity", minimum=1):
    if isinstance(value, bool) or not re.fullmatch(r"\+?\d+", str(value).strip()):
        raise ValueError(f"{label} must be a whole number, at least {minimum}.")
    result = int(value)
    if result < minimum:
        raise ValueError(f"{label} must be at least {minimum}.")
    return result


def attrition_number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError("Attrition must be a finite, non-negative percentage.") from None
    if isinstance(value, bool) or not math.isfinite(result) or result < 0 or result > 10000:
        raise ValueError("Attrition must be between 0 and 10000 percent.")
    return result


def required_quantity(quantity, entry=None):
    entry = entry or {}
    minimum = positive_int(entry.get("min_qty"), 1)
    multiple = positive_int(entry.get("mult_qty"), 1)
    return ((max(quantity, minimum) + multiple - 1) // multiple) * multiple


def price_schedule(entry):
    """Use one currency per quote; never compare or sum unlike currencies."""
    prices, currency = {}, ""
    for price in (entry or {}).get("price_breaks", []):
        try:
            amount = Decimal(price["unit_price"])
            qty = integer(price["qty"])
            code = clean(price["currency"]).upper()
            if not amount.is_finite() or amount <= 0 or not code:
                continue
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
        if not currency:
            currency = code
        if code == currency:
            prices[qty] = min(prices.get(qty, amount), amount)
    return sorted(prices.items()), currency


def unit_price(quantity, entry):
    schedule, currency = price_schedule(entry)
    if not schedule:
        return None, ""
    price = schedule[0][1]
    for qty, amount in schedule:
        if qty > quantity:
            break
        price = amount
    return price, currency


def money_text(amount, currency):
    return f"{amount:.4f} {currency}" if amount is not None else ""


def totals_text(totals):
    return ", ".join(f"{amount:.2f} {currency}" for currency, amount in sorted(totals.items())) or "No quoted prices"


def order_quantities(raw, passive, attrition, rounding, mouser=None):
    # Decimal percentage ratios avoid floating-point ceil errors at exact integers.
    rate = attrition_number(attrition)
    numerator, denominator = Decimal(str(rate)).as_integer_ratio()
    after = ((raw * (100 * denominator + numerator) + 100 * denominator - 1)
             // (100 * denominator)) if passive and rate > 0 else raw
    entry = mouser if mouser and mouser.get("found", True) else None
    final = required_quantity(after, entry)
    schedule, _ = price_schedule(entry)
    if rounding and schedule:
        baseline = final
        candidates = sorted({required_quantity(qty, entry) for qty in
                             (*TIERS, *(qty for qty, _ in schedule))
                             if required_quantity(qty, entry) > baseline})
        base_ext = baseline * unit_price(baseline, entry)[0]
        eligible = [baseline] + [qty for qty in candidates if qty * unit_price(qty, entry)[0] <= base_ext]
        final = min(eligible, key=lambda qty: (qty * unit_price(qty, entry)[0], -qty))
        next_tier = next((qty for qty in candidates if qty > final), None)
        if (next_tier and final * 5 >= next_tier * 4 and
                unit_price(next_tier, entry)[0] * 5 <= unit_price(final, entry)[0] * 4):
            final = next_tier
        return after, final
    if rounding:
        for tier in TIERS:
            if after < tier and after * 5 >= tier * 4:
                final = required_quantity(tier, entry)
                break
    return after, final


def new_row(reference="", qty=1, value="", footprint="", mpn="", passive=None,
            included=True, skip_reason=""):
    reference, value, footprint, mpn = map(clean, (reference, value, footprint, mpn))
    return {"id": "", "reference": reference, "qty": integer(qty), "value": value,
            "footprint": footprint, "mpn": mpn,
            "passive": is_passive(reference, footprint) if passive is None else passive,
            "included": included, "skip_reason": skip_reason}


def read_csv_rows(path):
    """Parse an entire file before mutating the workspace, with line diagnostics."""
    path = Path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        content = path.read_text(encoding="cp1252")
    if not content.strip():
        raise ValueError(f"{path.name}: the file is empty.")
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(content, newline=""), dialect, strict=True)
    rows = []
    try:
        headers = [norm(h.lstrip("\ufeff")) for h in next(reader)]
        if len(headers) != len(set(headers)):
            raise ValueError("duplicate column headers")
        if not {"qty", "value"}.issubset(headers):
            raise ValueError('required columns are "Qty" and "Value"')
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(headers):
                raise ValueError(f"expected {len(headers)} fields, found {len(cells)}")
            fields = dict(zip(headers, map(clean, cells)))
            excluded = bool(fields.get("dnp") or fields.get("exclude from bom"))
            rows.append(new_row(fields.get("reference", ""), fields["qty"],
                                fields["value"], fields.get("footprint", ""),
                                fields.get("mpn", ""), included=not excluded,
                                skip_reason="DNP / Exclude from BOM" if excluded else ""))
    except (csv.Error, ValueError, StopIteration) as exc:
        raise ValueError(f"{path.name}, line {reader.line_num}: {exc}") from exc
    return rows


def csv_text(items, delimiter=","):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=delimiter, quoting=csv.QUOTE_ALL,
                        lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for item in items:
        writer.writerow((item["reference"], item["final"], item["value"],
                         item["footprint"], item["mpn"]))
    return stream.getvalue()


def atomic_write_text(path, content, encoding="utf-8"):
    """Replace only after a complete write; preserve the old file on failure."""
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding=encoding, newline="", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_json(path, data):
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def validate_rules(data):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("rules"), list):
        raise ValueError("Rules file must contain version 1 and a rules list.")
    result = []
    for index, entry in enumerate(data["rules"], 1):
        if not isinstance(entry, dict):
            raise ValueError(f"Rule {index} must be an object.")
        rule = {}
        for key in ("scope", "value", "footprint", "match_mpn", "action", "mpn"):
            if not isinstance(entry.get(key, ""), str):
                raise ValueError(f"Rule {index}: {key} must be text.")
            rule[key] = clean(entry.get(key, ""))
        if rule["scope"] not in ("pair", "value", "mpn") or rule["action"] not in ("skip", "assign"):
            raise ValueError(f"Rule {index}: invalid scope or action.")
        if (rule["scope"] in ("pair", "value") and not rule["value"]) or (
                rule["scope"] == "mpn" and not rule["match_mpn"]):
            raise ValueError(f"Rule {index}: a match value is required.")
        if rule["action"] == "assign" and not rule["mpn"]:
            raise ValueError(f"Rule {index}: assignment needs an MPN.")
        result.append(rule)
    return result


def rule_matches(rule, row):
    if rule["scope"] == "mpn":
        return row["mpn"] == rule["match_mpn"]
    return norm(row["value"]) == norm(rule["value"]) and (
        rule["scope"] == "value" or footprint_key(row["footprint"]) == footprint_key(rule["footprint"]))


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Cache timestamps must be ISO-8601 text.")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Cache timestamps must include a UTC offset.")
    return parsed.astimezone(timezone.utc)


def positive_int(value, default=1):
    try:
        if isinstance(value, str) and re.fullmatch(r"\d{1,3}(?:[,\s]\d{3})+", value.strip()):
            value = re.sub(r"\D", "", value)
        return integer(value)
    except (TypeError, ValueError):
        return default


def stock_quantity(value):
    text = clean(value or "")
    if re.search(r"\b(?:no|none|not|on order|backorder|expected)\b", text, re.I):
        return 0
    if not (re.fullmatch(r"[\d,.\s\u00a0]+", text) or re.search(r"\bin stock\b", text, re.I)):
        return 0
    match = re.search(r"\d[\d,.\s\u00a0]*", text)
    return int(re.sub(r"\D", "", match[0])) if match else 0


def parse_price(value, currency=""):
    text = re.sub(r"[^\d.,+\-]", "", clean(value or ""))
    if "," in text and "." in text:
        decimal_mark = "," if text.rfind(",") > text.rfind(".") else "."
        grouping = "." if decimal_mark == "," else ","
        text = text.replace(grouping, "").replace(decimal_mark, ".")
    elif "," in text:
        # USD '$1,234' is a grouped integer; EUR '0,123' is a decimal.
        grouped = text.count(",") > 1 or (currency.upper() in ("USD", "CAD", "AUD", "GBP") and
                                         bool(re.fullmatch(r"\d{1,3},\d{3}", text)) and not text.startswith("0,"))
        text = text.replace(",", "" if grouped else ".")
    try:
        result = Decimal(text)
    except InvalidOperation:
        return None
    return result if result.is_finite() and result > 0 else None


def lifecycle_problem(entry):
    status = norm(entry.get("lifecycle", ""))
    return bool(entry.get("discontinued") or any(token in status for token in
                ("obsolete", "end of life", "end-of-life", "not recommended", "nrfnd", "nrnd", "discontinued")))


def normalize_mouser_part(part, query, now=None):
    part = part or {}
    text_keys = {"mouser_pn": "MouserPartNumber", "mfr_pn": "ManufacturerPartNumber",
                 "manufacturer": "Manufacturer", "description": "Description", "category": "Category",
                 "availability_text": "Availability", "lifecycle": "LifecycleStatus",
                 "suggested_replacement": "SuggestedReplacement", "datasheet_url": "DataSheetUrl",
                 "product_url": "ProductDetailUrl"}
    entry = {key: clean(part.get(api_key) or "") for key, api_key in text_keys.items()}
    entry.update(queried_mpn=clean(query), found=bool(part), fetched_at=(now or utc_now()).isoformat(),
                 stock=stock_quantity(part.get("AvailabilityInStock") if part.get("AvailabilityInStock") not in (None, "")
                                      else part.get("Availability", "")),
                 discontinued=part.get("IsDiscontinued") is True or norm(part.get("IsDiscontinued", "")) in ("true", "1", "yes"),
                 min_qty=positive_int(part.get("Min")), mult_qty=positive_int(part.get("Mult")), price_breaks=[])
    for price in part.get("PriceBreaks") or []:
        if not isinstance(price, dict):
            continue
        currency = clean(price.get("Currency") or "").upper()
        amount = parse_price(price.get("Price"), currency)
        qty = positive_int(price.get("Quantity"), 0)
        if amount is not None and qty and currency:
            entry["price_breaks"].append({"qty": qty, "unit_price": str(amount), "currency": currency})
    entry["price_breaks"].sort(key=lambda price: (price["currency"], price["qty"]))
    return entry


def matches_mouser_part(part, query):
    return (norm(part.get("ManufacturerPartNumber") or "") == norm(query) or
            norm(part.get("MouserPartNumber") or "") == norm(query) or
            vendor_key(part.get("MouserPartNumber") or "") == vendor_key(query))


def select_mouser_variant(parts, query):
    candidates = [part for part in parts if isinstance(part, dict) and matches_mouser_part(part, query)]
    explicit_vendor = bool(re.match(r"^\d{3}-", query))

    def priority(part):
        entry = normalize_mouser_part(part, query)
        schedule, _ = price_schedule(entry)
        price = schedule[0][1] if schedule else Decimal("Infinity")
        return (not (explicit_vendor and norm(entry["mouser_pn"]) == norm(query)),
                lifecycle_problem(entry), entry["stock"] <= 0, entry["min_qty"], entry["mult_qty"],
                -entry["stock"], price, norm(entry["mouser_pn"]))

    return min(candidates, key=priority) if candidates else None


def discover_mouser_key(base_dir=None):
    """Return key and source without displaying or logging the key."""
    value = os.environ.get("MOUSER_API_KEY", "").strip()
    if value:
        return value, "Process environment"
    if sys.platform == "win32" and winreg is not None:
        for root, subkey, label in ((winreg.HKEY_CURRENT_USER, "Environment", "Windows User environment"),
                                   (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", "Windows System environment")):
            try:
                with winreg.OpenKey(root, subkey) as handle:
                    value = winreg.QueryValueEx(handle, "MOUSER_API_KEY")[0]
                if isinstance(value, str) and value.strip():
                    return value.strip(), label
            except OSError:
                pass
    path = Path(base_dir or BASE_DIR) / ".env"
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"\s*(?:export\s+)?MOUSER_API_KEY\s*=\s*(.*?)\s*$", line)
            if match:
                value = match[1]
                if value.startswith('"'):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        value = value.strip('"')
                elif value.startswith("'") and value.endswith("'"):
                    value = value[1:-1]
                else:
                    value = value.split(" #", 1)[0]
                if isinstance(value, str) and value.strip():
                    return value.strip(), ".env beside application"
    except OSError:
        pass
    return "", "No key configured"


class MouserCache:
    def __init__(self, path=None, ttl_hours=24):
        self.path = Path(path or BASE_DIR / "mouser_cache.json")
        self.ttl_hours = ttl_hours
        self.records, self.aliases = {}, {}
        self.request_times = []
        self.daily_date, self.daily_count = "", 0

    def lookup(self, mpn, fresh=False, now=None):
        key = norm(mpn)
        entry = self.records.get(key) or self.records.get(self.aliases.get(key, ""))
        if entry is None:
            alias = self.records.get(self.aliases.get(vendor_key(mpn), ""))
            # A failed manufacturer search does not prove an explicit catalog
            # number is absent. Only confirmed positive entries imply aliases.
            entry = alias if alias and alias["found"] else None
        if entry is not None and fresh:
            age = ((now or utc_now()) - timestamp(entry["fetched_at"])).total_seconds()
            if age < -300 or age > self.ttl_hours * 3600:
                return None
        return entry

    def put(self, entry):
        key = norm(entry["mouser_pn"] if entry["found"] else entry["queried_mpn"])
        self.records[key] = entry
        if entry["found"]:
            for alias in (norm(entry["mfr_pn"]), norm(entry["mouser_pn"]), vendor_key(entry["mouser_pn"])):
                if alias:
                    if alias in self.records and not self.records[alias]["found"]:
                        del self.records[alias]
                    if self.aliases.get(alias) not in self.records:
                        self.aliases[alias] = key
                    if norm(entry["queried_mpn"]) == norm(entry["mfr_pn"]):
                        self.aliases[alias] = key
        self.aliases[norm(entry["queried_mpn"])] = key
        return entry

    def to_dict(self):
        return {"version": 1, "records": self.records, "aliases": self.aliases,
                "request_times": self.request_times, "daily_date": self.daily_date, "daily_count": self.daily_count}

    def load_dict(self, data):
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("Unsupported Mouser cache version.")
        records, aliases = data.get("records"), data.get("aliases")
        if not isinstance(records, dict) or not isinstance(aliases, dict):
            raise ValueError("Mouser cache requires records and aliases objects.")
        text_fields = ("queried_mpn", "fetched_at", "mouser_pn", "mfr_pn", "manufacturer", "description", "category",
                       "availability_text", "lifecycle", "suggested_replacement", "datasheet_url", "product_url")
        for key, entry in records.items():
            if not isinstance(entry, dict) or not key or any(not isinstance(entry.get(field), str) for field in text_fields):
                raise ValueError("Invalid Mouser cache record.")
            timestamp(entry["fetched_at"])
            if any(not isinstance(entry.get(field), bool) for field in ("found", "discontinued")):
                raise ValueError("Invalid Mouser cache boolean.")
            integer(entry.get("stock"), "Cached stock", 0)
            entry["stock"] = integer(entry["stock"], "Cached stock", 0)
            for field in ("min_qty", "mult_qty"):
                entry[field] = integer(entry.get(field), field)
            if not isinstance(entry.get("price_breaks"), list):
                raise ValueError("Invalid cached price breaks.")
            for price in entry["price_breaks"]:
                if not isinstance(price, dict) or not isinstance(price.get("unit_price"), str) or not isinstance(price.get("currency"), str):
                    raise ValueError("Invalid cached price break.")
                price["qty"] = integer(price.get("qty"), "Price break quantity")
                if parse_price(price["unit_price"]) is None:
                    raise ValueError("Invalid cached unit price.")
        if any(not isinstance(alias, str) or not isinstance(key, str) or key not in records for alias, key in aliases.items()):
            raise ValueError("Invalid Mouser cache aliases.")
        times = data.get("request_times", [])
        if not isinstance(times, list):
            raise ValueError("Invalid API rate history.")
        for value in times:
            timestamp(value)
        count = integer(data.get("daily_count", 0), "Daily API calls", 0)
        day = data.get("daily_date", "")
        if not isinstance(day, str):
            raise ValueError("Invalid API quota date.")
        self.records, self.aliases = records, aliases
        self.request_times, self.daily_date, self.daily_count = times, day, count
        return self

    def load(self):
        if self.path.exists():
            self.load_dict(json.loads(self.path.read_text(encoding="utf-8-sig")))
        return self

    def save(self):
        write_json(self.path, self.to_dict())


class MouserError(Exception):
    pass


class VerificationCancelled(MouserError):
    pass


def looks_like_mpn(value, mpn=""):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./+\-]{4,}", value) and
                re.search(r"[A-Za-z]", value) and re.search(r"\d", value) and norm(value) != vendor_key(mpn))


class MouserClient:
    ENDPOINT = "https://api.mouser.com/api/v1/search/partnumber"

    def __init__(self, api_key, cache, cancel=None, progress=None, opener=None, now=None):
        self.api_key, self.cache = api_key.strip(), cache
        self.cancel = cancel or threading.Event()
        self.progress = progress or (lambda message: None)
        self.opener = opener or urllib.request.urlopen
        self.now = now or utc_now

    def rate_limit(self):
        while True:
            if self.cancel.is_set():
                raise VerificationCancelled("Verification cancelled. Completed lookups remain cached.")
            now = self.now()
            day = now.date().isoformat()
            if self.cache.daily_date != day:
                self.cache.daily_date, self.cache.daily_count = day, 0
            if self.cache.daily_count >= 1000:
                raise MouserError("The local 1,000-call UTC daily limit has been reached. Cached data remains available.")
            recent = [value for value in self.cache.request_times if (now - timestamp(value)).total_seconds() < 60]
            self.cache.request_times = recent
            if len(recent) < 25:
                self.cache.request_times.append(now.isoformat())
                self.cache.daily_count += 1
                self.cache.save()  # Count attempted calls, including failed HTTP requests.
                return
            delay = max(0.1, 60 - (now - min(timestamp(value) for value in recent)).total_seconds())
            self.progress(f"Rate limit: waiting {math.ceil(delay)} seconds (25 calls per minute).")
            if self.cancel.wait(delay):
                raise VerificationCancelled("Verification cancelled while waiting for the rate limit.")

    def request_parts(self, queries):
        if not self.api_key:
            raise MouserError("Set a Mouser Search API key to verify uncached MPNs.")
        if not 1 <= len(queries) <= 10 or any("|" in query for query in queries):
            raise MouserError("Mouser requests require 1 to 10 MPNs without embedded pipe characters.")
        self.rate_limit()
        payload = {"SearchByPartRequest": {"mouserPartNumber": "|".join(queries), "partSearchOptions": ""}}
        url = self.ENDPOINT + "?" + urllib.parse.urlencode({"apiKey": self.api_key})
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener(request, timeout=25) as response:
                data = json.loads(response.read().decode("utf-8-sig"))
        except urllib.error.HTTPError as exc:
            advice = " Check your Search API key." if exc.code in (401, 403) else " Try again later." if exc.code == 429 else ""
            raise MouserError(f"Mouser returned HTTP {exc.code}.{advice} No negative lookup was cached.") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise MouserError("Mouser request failed or returned invalid JSON. Check connectivity and retry; no negative lookup was cached.") from None
        if not isinstance(data, dict) or data.get("Errors"):
            raise MouserError("Mouser reported an API error. Check the Search API key and quota; no negative lookup was cached.")
        results = data.get("SearchResults")
        if not isinstance(results, dict) or not isinstance(results.get("Parts"), list):
            raise MouserError("Mouser returned an incomplete search response. No negative lookup was cached.")
        if any(not isinstance(part, dict) or not clean(part.get("MouserPartNumber") or "") for part in results["Parts"]):
            raise MouserError("Mouser returned an incomplete catalog record. No negative lookup was cached.")
        return results["Parts"], positive_int(results.get("NumberOfResult"), len(results["Parts"]))

    def verify(self, requests, force=False):
        """requests maps original MPNs to possible BOM Value fallback searches."""
        checked, calls = set(), 0

        def fetch(queries, force_lookup=False):
            nonlocal calls
            pending = []
            for query in dict.fromkeys(clean(query) for query in queries if clean(query)):
                if norm(query) in checked:
                    continue
                if not force_lookup and self.cache.lookup(query, fresh=True, now=self.now()) is not None:
                    checked.add(norm(query))
                    self.progress(f"Cache hit: {query}")
                else:
                    pending.append(query)
            for start in range(0, len(pending), 10):
                batch = pending[start:start + 10]
                self.progress(f"Mouser lookup: {start + 1}..{start + len(batch)} of {len(pending)} pending MPNs")
                parts, count = self.request_parts(batch)
                calls += 1
                for query in batch:
                    part = select_mouser_variant(parts, query)
                    # A crowded batch may truncate another query's results. Retry
                    # that query alone before recording a negative cache entry.
                    if part is None and len(batch) > 1 and (len(parts) >= 50 or count > len(parts)):
                        individual, _ = self.request_parts([query])
                        calls += 1
                        part = select_mouser_variant(individual, query)
                    self.cache.put(normalize_mouser_part(part, query, self.now()))
                    checked.add(norm(query))
                self.cache.save()
                self.progress(f"Checked {len(checked)} MPN(s); {calls} API call(s).")

        fetch(requests, force)
        fallbacks = []
        for mpn, values in requests.items():
            entry = self.cache.lookup(mpn)
            if entry is not None and not entry["found"]:
                fallbacks.extend(value for value in values if looks_like_mpn(value, mpn))
        fetch(fallbacks, force)
        return {"checked": len(checked), "calls": calls}


class Workspace:
    def __init__(self):
        self.sources = []
        self.attrition = 5.0
        self.rounding = True
        self.accepted = set()
        self.overrides = {}
        self.next_id = 1
        self.mouser_cache = MouserCache()
        self.mouser_accepted = set()

    def ident(self):
        result = str(self.next_id)
        self.next_id += 1
        return result

    def add_source(self, name, rows=(), path="", manual=False):
        source = {"id": self.ident(), "name": clean(name) or "Manual Request",
                  "multiplier": 1, "path": str(path), "manual": manual, "rows": []}
        self.sources.append(source)
        self.add_rows(source, rows)
        return source

    def add_rows(self, source, rows):
        for original in rows:
            row = dict(original)
            row["id"] = self.ident()
            source["rows"].append(row)

    def entries(self, included_only=True):
        return [(source, row) for source in self.sources for row in source["rows"]
                if row["included"] or not included_only]

    def apply_rules(self, rules, entries=None):
        changed = 0
        for _, row in self.entries(False) if entries is None else entries:
            before = dict(row)
            for rule in rules:
                if rule_matches(rule, row):
                    if rule["action"] == "skip":
                        row.update(included=False, skip_reason="Lab stock")
                    else:
                        row["mpn"] = rule["mpn"]
            changed += row != before
        return changed

    @staticmethod
    def signature(kind, entries):
        evidence = sorted((row["id"], norm(row["value"]), footprint_key(row["footprint"]),
                           row["mpn"]) for _, row in entries)
        return json.dumps([kind, evidence], ensure_ascii=False, separators=(",", ":"))

    def suggestions(self, row):
        candidates = [(other, other["mpn"]) for _, other in self.entries()
                      if other["mpn"] and norm(other["value"]) == norm(row["value"])
                      and norm(row["value"])]
        exact = sorted({mpn for other, mpn in candidates
                        if footprint_key(other["footprint"]) == footprint_key(row["footprint"])})
        if exact:
            return exact, "Value + Footprint"
        return sorted({mpn for _, mpn in candidates}), "Value only: check package compatibility"

    def _source_issues(self):
        entries = self.entries()
        issues = []

        def append(kind, members, detail):
            signature = self.signature(kind, members)
            if signature not in self.accepted or kind == "Missing MPN":
                issue = {"kind": kind, "entries": members, "detail": detail, "signature": signature}
                issues.append(issue)
                return issue
            return None

        for source, row in entries:
            if not row["mpn"]:
                append("Missing MPN", [(source, row)], row["value"] or "(blank value)")
        by_mpn, by_value, by_alias = {}, {}, {}
        for entry in entries:
            row = entry[1]
            if not row["mpn"]:
                continue
            by_mpn.setdefault(row["mpn"], []).append(entry)
            if norm(row["value"]):
                by_value.setdefault(norm(row["value"]), []).append(entry)
            by_alias.setdefault(vendor_key(row["mpn"]), []).append(entry)
        for mpn, members in by_mpn.items():
            values = {norm(row["value"]) for _, row in members}
            footprints = {footprint_key(row["footprint"]) for _, row in members
                          if footprint_key(row["footprint"])}
            if len(values) > 1 or len(footprints) > 1:
                append("Same MPN / different metadata", members, mpn)
        for alias, members in by_alias.items():
            if len({row["mpn"] for _, row in members}) > 1:
                issue = append("Vendor prefix alias", members, alias)
                cached = [self.mouser_cache.lookup(row["mpn"]) for _, row in members]
                if issue and all(entry and entry["found"] for entry in cached):
                    catalog = {entry["mouser_pn"] for entry in cached}
                    if len(catalog) == 1:
                        issue["verified_mouser_pn"] = next(iter(catalog))
                        issue["detail"] = f'Verified Same Mouser Part ({next(iter(catalog))})'
        for value, members in by_value.items():
            # Connected components join compatible blank-footprint requests to PCB rows.
            adjacency = {i: set() for i in range(len(members))}
            for i, (_, left) in enumerate(members):
                for j in range(i + 1, len(members)):
                    right = members[j][1]
                    if (left["mpn"] != right["mpn"] and
                            vendor_key(left["mpn"]) != vendor_key(right["mpn"]) and
                            compatible_footprints(footprint_key(left["footprint"]),
                                                  footprint_key(right["footprint"]))):
                        adjacency[i].add(j)
                        adjacency[j].add(i)
            visited = set()
            for i in adjacency:
                if i in visited or not adjacency[i]:
                    continue
                pending, component = [i], set()
                while pending:
                    current = pending.pop()
                    if current in component:
                        continue
                    component.add(current)
                    pending.extend(adjacency[current] - component)
                visited.update(component)
                append("Same value / different MPN", [members[j] for j in sorted(component)], value)
        return issues

    def mouser_suggestions(self, entries):
        suggestions = set()
        for _, row in entries:
            if looks_like_mpn(row["value"], row["mpn"]):
                entry = self.mouser_cache.lookup(row["value"])
                if entry and entry["found"]:
                    suggestions.add(entry["mouser_pn"])
        return sorted(suggestions)

    def tab_cost(self, source, multiplier=None):
        """Price only this tab's included quantities, without changing the order.

        Repeated exact MPNs share their aggregate tab quantity's price tier. Costs
        use raw component consumption, without attrition, MOQ, or order rounding.
        """
        multiplier = integer(source["multiplier"] if multiplier is None else multiplier, "Board multiplier")
        groups, rows, totals = {}, {}, {}
        included, unpriced, stale = 0, 0, 0
        for row in source["rows"]:
            rows[row["id"]] = {"qty": row["qty"] * multiplier, "unit_price": None,
                               "ext_price": None, "currency": "", "included": row["included"]}
            if row["included"]:
                included += 1
                groups.setdefault(row["mpn"], []).append(row)
        parts = []
        for mpn, members in groups.items():
            unit_qty = sum(row["qty"] for row in members)
            quantity = unit_qty * multiplier
            entry = self.mouser_cache.lookup(mpn) if mpn else None
            price, currency = unit_price(quantity, entry) if entry and entry["found"] else (None, "")
            is_stale = entry is not None and self.mouser_cache.lookup(mpn, fresh=True) is None
            stale += len(members) if is_stale else 0
            if price is None:
                unpriced += len(members)
            else:
                totals[currency] = totals.get(currency, Decimal(0)) + quantity * price
            for row in members:
                rows[row["id"]].update(unit_price=price, currency=currency,
                                        ext_price=row["qty"] * multiplier * price if price is not None else None)
            # Missing-MPN rows cannot be assumed to describe the same part.
            display_groups = [members] if mpn else [[row] for row in members]
            for display_members in display_groups:
                per_board_qty = sum(row["qty"] for row in display_members)
                parts.append({"id": display_members[0]["id"], "mpn": mpn,
                              "value": " / ".join(dict.fromkeys(row["value"] for row in display_members if row["value"])),
                              "unit_qty": per_board_qty, "qty": per_board_qty * multiplier,
                              "unit_price": price, "currency": currency,
                              "ext_price": per_board_qty * multiplier * price if price is not None else None})
        return {"multiplier": multiplier, "rows": rows, "parts": parts, "totals": totals,
                "per_board": {currency: total / multiplier for currency, total in totals.items()},
                "included_rows": included, "unpriced_rows": unpriced, "stale_rows": stale}

    def analyze(self):
        items = self.consolidate(False)
        issues = self._source_issues()
        groups = {}
        for source, row in self.entries():
            groups.setdefault(row["mpn"], []).append((source, row))
        totals = {}
        for item in items:
            mpn = item["mpn"]
            members = groups[mpn]
            entry = self.mouser_cache.lookup(mpn)
            item.update(mouser_pn="", stock="", unit_price=None, ext_price=None, currency="", mouser_status="Unchecked")
            if entry is None:
                continue
            item["mouser_pn"], item["stock"] = entry["mouser_pn"], entry["stock"] if entry["found"] else ""
            item["mouser_stale"] = self.mouser_cache.lookup(mpn, fresh=True) is None
            pending, acknowledged = [], []

            def add(kind, affected, detail, evidence):
                signature = json.dumps([self.signature(kind, affected), evidence], sort_keys=True, ensure_ascii=False)
                issue = {"kind": kind, "entries": affected, "detail": detail,
                         "signature": signature, "mouser_entry": entry, "mpn": mpn}
                if kind == "mouser_not_found":
                    issue["suggested_mpns"] = self.mouser_suggestions(affected)
                if signature in self.mouser_accepted:
                    acknowledged.append(issue)
                else:
                    pending.append(issue)
                    issues.append(issue)

            if not entry["found"]:
                add("mouser_not_found", members, f"{mpn}: no exact Mouser match", [mpn, False])
            else:
                if entry["stock"] < item["final"] or lifecycle_problem(entry):
                    replacement = entry["suggested_replacement"]
                    detail = f'{mpn}: {entry["stock"]} in stock / {item["final"]} required; {entry["lifecycle"] or "lifecycle unspecified"}'
                    if entry["discontinued"]:
                        detail += "; discontinued"
                    if replacement:
                        detail += f"; replacement: {replacement}"
                    add("mouser_stock", members, detail,
                        [item["final"], entry["stock"], entry["mouser_pn"], entry["lifecycle"], entry["discontinued"], replacement])
                description_codes = package_codes(entry["description"])
                mismatches = [(source, row) for source, row in members
                              if package_codes(row["value"] + " " + row["footprint"]) and description_codes and
                              not package_codes(row["value"] + " " + row["footprint"]).issubset(description_codes)]
                if mismatches:
                    add("mouser_spec_mismatch", mismatches,
                        f'{mpn}: BOM package differs from Mouser description ({", ".join(sorted(description_codes))})',
                        [entry["mouser_pn"], entry["description"]])
                price, currency = unit_price(item["final"], entry)
                if price is not None:
                    item.update(unit_price=price, ext_price=item["final"] * price, currency=currency)
                    totals[currency] = totals.get(currency, Decimal(0)) + item["ext_price"]
            labels = {"mouser_not_found": "Not Found", "mouser_stock": "Low Stock", "mouser_spec_mismatch": "Spec Mismatch"}
            if pending:
                item["mouser_status"] = " / ".join(dict.fromkeys(labels[issue["kind"]] for issue in pending))
            else:
                item["mouser_status"] = "Acknowledged" if acknowledged else "Verified OK"
        return {"items": items, "issues": issues, "totals": totals}

    def issues(self):
        return self.analyze()["issues"]

    def consolidate(self, require_resolved=True):
        if require_resolved and self.issues():
            raise ValueError("Resolve every missing MPN, conflict, and checked Mouser issue before export.")
        grouped = {}
        for source, row in self.entries():
            if not row["mpn"]:
                continue
            group = grouped.setdefault(row["mpn"], [])
            group.append((source, row))
        result = []
        for mpn, members in sorted(grouped.items(), key=lambda item: item[0].casefold()):
            sources = {}
            for source, row in members:
                qty = row["qty"] * source["multiplier"]
                if source["id"] not in sources:
                    sources[source["id"]] = [source["name"], 0]
                sources[source["id"]][1] += qty
            raw = sum(qty for _, qty in sources.values())
            passive_flags = {row["passive"] for _, row in members}
            passive = any(passive_flags)
            mouser = self.mouser_cache.lookup(mpn)
            quote = mouser if mouser and mouser["found"] else None
            after, calculated = order_quantities(raw, passive, self.attrition, self.rounding, quote)
            basis = json.dumps([raw, passive, self.attrition, self.rounding,
                                sorted((source["id"], row["id"], row["qty"],
                                        source["multiplier"], row["passive"])
                                       for source, row in members),
                                [quote["min_qty"], quote["mult_qty"], quote["price_breaks"]] if quote else None])
            override = self.overrides.get(mpn)
            if override and override["basis"] != basis:
                del self.overrides[mpn]
                override = None
            result.append({"mpn": mpn, "reference": ", ".join(f"{name}({qty})" for name, qty in sources.values()),
                           "raw": raw, "after": after, "calculated": calculated,
                           "final": required_quantity(override["quantity"], quote) if override else calculated,
                           "override": bool(override), "basis": basis, "passive": passive,
                           "mixed_passive": len(passive_flags) > 1,
                           "value": " / ".join(dict.fromkeys(row["value"] for _, row in members if row["value"])),
                           "footprint": " / ".join(dict.fromkeys(row["footprint"] for _, row in members if row["footprint"]))})
        return result

    def to_dict(self):
        return {"version": SESSION_VERSION, "sources": self.sources, "attrition": self.attrition,
                "rounding": self.rounding, "accepted": sorted(self.accepted),
                "overrides": self.overrides, "next_id": self.next_id,
                "mouser_accepted": sorted(self.mouser_accepted), "mouser_ttl_hours": self.mouser_cache.ttl_hours}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("version") != SESSION_VERSION:
            raise ValueError("Unsupported or missing session version.")
        workspace = cls()
        workspace.attrition = attrition_number(data.get("attrition", 5.0))
        if not isinstance(data.get("rounding"), bool) or not isinstance(data.get("sources"), list):
            raise ValueError("Session requires a rounding boolean and a sources list.")
        workspace.rounding = data["rounding"]
        seen = set()

        def text_field(obj, key, default=""):
            value = obj.get(key, default)
            if not isinstance(value, str):
                raise ValueError(f"Session field {key} must be text.")
            return clean(value)

        def identity(obj):
            value = text_field(obj, "id")
            integer(value, "Session ID")
            if value in seen:
                raise ValueError(f"Duplicate session ID: {value}")
            seen.add(value)
            return value

        for original in data["sources"]:
            if not isinstance(original, dict) or not isinstance(original.get("rows"), list):
                raise ValueError("Each session source requires a rows list.")
            name = text_field(original, "name")
            if not name or not isinstance(original.get("manual"), bool):
                raise ValueError("Each source requires a name and a manual boolean.")
            source = {"id": identity(original), "name": name,
                      "multiplier": integer(original.get("multiplier"), "Board multiplier"),
                      "path": text_field(original, "path"), "manual": original["manual"], "rows": []}
            for entry in original["rows"]:
                if not isinstance(entry, dict) or any(not isinstance(entry.get(k), bool)
                                                     for k in ("passive", "included")):
                    raise ValueError("Each row requires passive and included booleans.")
                row = new_row(text_field(entry, "reference"), entry.get("qty"),
                              text_field(entry, "value"), text_field(entry, "footprint"),
                              text_field(entry, "mpn"), entry["passive"], entry["included"],
                              text_field(entry, "skip_reason"))
                row["id"] = identity(entry)
                source["rows"].append(row)
            workspace.sources.append(source)
        accepted = data.get("accepted", [])
        if not isinstance(accepted, list) or any(not isinstance(value, str) for value in accepted):
            raise ValueError("Session conflict resolutions must be a list of strings.")
        workspace.accepted = set(accepted)
        acknowledgements = data.get("mouser_accepted", [])
        if not isinstance(acknowledgements, list) or any(not isinstance(value, str) for value in acknowledgements):
            raise ValueError("Session Mouser acknowledgements must be a list of strings.")
        workspace.mouser_accepted = set(acknowledgements)
        ttl = attrition_number(data.get("mouser_ttl_hours", 24))
        if ttl <= 0:
            raise ValueError("Mouser cache TTL must be greater than zero hours.")
        workspace.mouser_cache.ttl_hours = ttl
        overrides = data.get("overrides", {})
        if not isinstance(overrides, dict):
            raise ValueError("Session overrides must be an object.")
        for mpn, entry in overrides.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("basis"), str) or not clean(mpn):
                raise ValueError("Invalid quantity override in session.")
            workspace.overrides[clean(mpn)] = {"quantity": integer(entry.get("quantity")), "basis": entry["basis"]}
        workspace.next_id = max([int(value) for value in seen] + [0]) + 1
        return workspace


def package_codes(text):
    return set(re.findall(r"(?<!\d)(?:0402|0603|0805|1206|1210|2512)(?!\d)", text))


def make_table(parent, columns, widths, height=12):
    frame = ttk.Frame(parent)
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    tree = ttk.Treeview(frame, columns=columns, show="headings", height=height, selectmode="extended")
    for column, width in zip(columns, widths):
        tree.heading(column, text=column, command=lambda c=column: sort_table(tree, c))
        tree.column(column, width=width, minwidth=55, stretch=column not in ("Include", "Passive", "Unit Qty", "Tab Qty"))
    tree.grid(row=0, column=0, sticky="nsew")
    ttk.Scrollbar(frame, orient="vertical", command=tree.yview).grid(row=0, column=1, sticky="ns")
    ttk.Scrollbar(frame, orient="horizontal", command=tree.xview).grid(row=1, column=0, sticky="ew")
    tree.configure(yscrollcommand=frame.grid_slaves(row=0, column=1)[0].set,
                   xscrollcommand=frame.grid_slaves(row=1, column=0)[0].set)
    tree.tag_configure("missing", background="#fff0d1", foreground="#292000")
    tree.tag_configure("conflict", background="#ffe0dc", foreground="#45160e")
    tree.tag_configure("skipped", foreground="#777777")
    tree.tag_configure("override", background="#e0f1ff", foreground="#123047")
    return frame, tree


def sort_table(tree, column):
    descending = getattr(tree, "sort_column", None) == column and not getattr(tree, "sort_descending", False)
    values = [(tree.set(iid, column), iid) for iid in tree.get_children()]
    numeric = column in ("Qty", "Unit Qty", "Tab Qty", "Raw Qty", "After Attrition", "Final Order Qty")
    values.sort(key=lambda pair: int(pair[0]) if numeric else pair[0].casefold(), reverse=descending)
    for index, (_, iid) in enumerate(values):
        tree.move(iid, "", index)
    tree.sort_column, tree.sort_descending = column, descending


def fill_table(tree, rows):
    selected, focus, scroll, horizontal = tree.selection(), tree.focus(), tree.yview(), tree.xview()
    tree.delete(*tree.get_children())
    for iid, values, tags in rows:
        tree.insert("", "end", iid=iid, values=values, tags=tags)
    tree.selection_set([iid for iid in selected if tree.exists(iid)])
    if tree.exists(focus):
        tree.focus(focus)
    if scroll:
        tree.yview_moveto(scroll[0])
    if horizontal:
        tree.xview_moveto(horizontal[0])
    column = getattr(tree, "sort_column", None)
    if column:
        tree.sort_descending = not tree.sort_descending
        sort_table(tree, column)


class RowDialog(tk.Toplevel):
    def __init__(self, parent, row=None):
        super().__init__(parent)
        self.title("Edit BOM row" if row else "Add BOM row")
        self.transient(parent.winfo_toplevel())
        self.resizable(True, False)
        self.result = None
        self.variables = {}
        row = row or new_row()
        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        for index, (key, label) in enumerate((("reference", "Original reference"), ("qty", "Unit quantity"),
                                              ("value", "Value / description"), ("footprint", "Footprint (optional)"), ("mpn", "MPN"))):
            ttk.Label(body, text=label).grid(row=index, column=0, sticky="w", padx=(0, 12), pady=5)
            variable = tk.StringVar(value=str(row[key]))
            entry = ttk.Entry(body, textvariable=variable, width=65)
            entry.grid(row=index, column=1, sticky="ew", pady=5)
            self.variables[key] = variable
            if key == "mpn":
                entry.focus_set()
        self.passive = tk.BooleanVar(value=row["passive"])
        self.included = tk.BooleanVar(value=row["included"])
        ttk.Checkbutton(body, text="Include in order", variable=self.included).grid(row=5, column=1, sticky="w", pady=5)
        ttk.Checkbutton(body, text="Is Passive (apply attrition)", variable=self.passive).grid(row=6, column=1, sticky="w", pady=5)
        ttk.Button(body, text="Detect passive from reference / footprint", command=self.detect).grid(row=7, column=1, sticky="w", pady=5)
        self.error = ttk.Label(body, foreground="#b02020", wraplength=500)
        self.error.grid(row=8, column=0, columnspan=2, sticky="w", pady=5)
        buttons = ttk.Frame(body)
        buttons.grid(row=9, column=1, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="left", padx=5)
        ttk.Button(buttons, text="Save row", command=self.save).pack(side="left")
        self.bind("<Return>", lambda event: self.save())
        self.bind("<Escape>", lambda event: self.destroy())
        self.grab_set()
        self.wait_window()

    def detect(self):
        self.passive.set(is_passive(self.variables["reference"].get(), self.variables["footprint"].get()))

    def save(self):
        try:
            self.result = new_row(**{key: variable.get() for key, variable in self.variables.items()},
                                  passive=self.passive.get(), included=self.included.get(),
                                  skip_reason="" if self.included.get() else "Excluded")
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        self.destroy()


class SourceTab(ttk.Frame):
    COLUMNS = ("Include", "Orig Ref", "Unit Qty", "Tab Qty", "Unit Price", "Ext. Price", "Value", "Footprint", "MPN", "Passive", "Status")

    def __init__(self, app, source):
        super().__init__(app.notebook, padding=8)
        self.app, self.source = app, source
        self.cost_dialog = None
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="Source / reference name").pack(side="left")
        self.name = tk.StringVar(value=source["name"])
        ttk.Entry(bar, textvariable=self.name, width=35).pack(side="left", padx=8)
        ttk.Label(bar, text="Board multiplier").pack(side="left", padx=(12, 4))
        self.multiplier = tk.StringVar(value=str(source["multiplier"]))
        ttk.Spinbox(bar, from_=1, to=1000000, textvariable=self.multiplier, width=8).pack(side="left")
        ttk.Button(bar, text="Remove tab", command=self.remove).pack(side="right")
        self.info = ttk.Label(self)
        self.info.pack(fill="x", pady=(0, 5))
        self.cost_summary = ttk.Label(self, font=("Segoe UI", 10, "bold"))
        self.cost_summary.pack(fill="x", pady=(0, 4))
        ttk.Label(self, text="Tab prices use only included Tab Qty, grouping repeated MPNs for price tiers. "
                  "Totals exclude unpriced rows, shipping, and tax.", foreground="#666666").pack(fill="x", pady=(0, 8))
        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(0, 8))
        for label, command in (("Add row", self.add), ("Edit row", self.edit),
                               ("Delete selected", self.delete), ("Include / exclude", self.toggle),
                               ("Paste rows", self.paste), ("Board costs (1 / 5 / 10)", self.show_costs)):
            ttk.Button(actions, text=label, command=command).pack(side="left", padx=(0, 6))
        frame, self.tree = make_table(self, self.COLUMNS, (65, 120, 75, 75, 115, 125, 160, 260, 210, 70, 155))
        frame.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self.double_click)
        self.tree.bind("<Return>", lambda event: self.edit())
        self.tree.bind("<Delete>", lambda event: self.delete())
        self.tree.bind("<Control-v>", lambda event: self.paste())
        self.name.trace_add("write", self.header_changed)
        self.multiplier.trace_add("write", self.header_changed)

    def header_changed(self, *_):
        self.app.notebook.tab(self, text=self.name.get().strip() or "(unnamed)")
        self.app.changed()

    def sync(self):
        name = self.name.get().strip()
        if not name:
            raise ValueError("Every source tab needs a non-empty name.")
        self.source["name"] = name
        self.source["multiplier"] = integer(self.multiplier.get(), f"{name}: board multiplier")

    def selected_rows(self):
        selected = set(self.tree.selection())
        return [row for row in self.source["rows"] if row["id"] in selected]

    def refresh(self, conflicts):
        source = self.source
        cost = self.app.workspace.tab_cost(source)
        self.cost_summary.configure(text=f'Tab cost at ×{cost["multiplier"]}: {totals_text(cost["totals"])} | '
                                    f'Per board / unit: {totals_text(cost["per_board"])}\n'
                                    f'{cost["included_rows"] - cost["unpriced_rows"]}/{cost["included_rows"]} included rows priced | '
                                    f'{cost["unpriced_rows"]} unpriced | {cost["stale_rows"]} with stale Mouser data')
        self.info.configure(text=f'{len(source["rows"])} rows | {source["path"] or "Manual request"}')
        rows = []
        for row in source["rows"]:
            if not row["included"]:
                status = "Skipped / Lab Stock" if row["skip_reason"] == "Lab stock" else "Skipped / " + (row["skip_reason"] or "Excluded")
                tags = ("skipped",)
            elif not row["mpn"]:
                status, tags = "Missing MPN", ("missing",)
            elif row["id"] in conflicts:
                status, tags = "Conflict", ("conflict",)
            else:
                status, tags = "OK", ()
            rows.append((row["id"], ("Yes" if row["included"] else "No", row["reference"], row["qty"],
                         row["qty"] * source["multiplier"],
                         f'{cost["rows"][row["id"]]["unit_price"]} {cost["rows"][row["id"]]["currency"]}'
                         if cost["rows"][row["id"]]["unit_price"] is not None else "",
                         money_text(cost["rows"][row["id"]]["ext_price"], cost["rows"][row["id"]]["currency"]),
                         row["value"], row["footprint"], row["mpn"],
                         "Yes" if row["passive"] else "No", status), tags))
        fill_table(self.tree, rows)
        if self.cost_dialog is not None and self.cost_dialog.winfo_exists():
            self.cost_dialog.refresh()

    def show_costs(self):
        if not self.app.sync_inputs():
            return None
        if self.cost_dialog is not None and self.cost_dialog.winfo_exists():
            self.cost_dialog.refresh()
            self.cost_dialog.lift()
        else:
            self.cost_dialog = TabCostDialog(self)
        return self.cost_dialog

    def add(self):
        dialog = RowDialog(self)
        if dialog.result:
            self.app.add_source_rows(self.source, [dialog.result])
            self.app.changed(immediate=True)

    def edit(self):
        rows = self.selected_rows()
        if len(rows) != 1:
            messagebox.showinfo("Edit row", "Select one row to edit.", parent=self)
            return
        self.app.edit_row(self.source, rows[0])

    def delete(self):
        ids = set(self.tree.selection())
        if ids and messagebox.askyesno("Delete rows", f"Delete {len(ids)} selected row(s)?", parent=self):
            self.source["rows"] = [row for row in self.source["rows"] if row["id"] not in ids]
            self.app.changed(immediate=True)

    def toggle(self):
        rows = self.selected_rows()
        include = any(not row["included"] for row in rows)
        for row in rows:
            row.update(included=include, skip_reason="" if include else "Excluded")
        if rows:
            self.app.changed(immediate=True)

    def double_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        column = self.tree.identify_column(event.x)
        if not column or column == "#0":
            return
        column = self.tree["columns"][int(column[1:]) - 1]
        row = self.selected_rows()[0]
        if column == "Include":
            self.toggle()
        elif column == "Passive":
            row["passive"] = not row["passive"]
            self.app.changed(immediate=True)
        else:
            self.edit()

    def remove(self):
        if self.source["rows"] and not messagebox.askyesno("Remove tab", f'Remove "{self.source["name"]}" and its rows?', parent=self):
            return
        self.app.workspace.sources.remove(self.source)
        self.app.source_tabs.remove(self)
        self.app.notebook.forget(self)
        self.destroy()
        self.app.changed(immediate=True)

    def paste(self):
        dialog = tk.Toplevel(self)
        dialog.title("Paste manual rows")
        dialog.transient(self.app)
        dialog.geometry("820x440")
        ttk.Label(dialog, text="Paste TSV or CSV: MPN, Qty, Value, Footprint, Passive (last two optional).\n"
                  "An optional header can use MPN, Qty, Value / Description, Footprint, Is Passive.", padding=10).pack(fill="x")
        text = tk.Text(dialog, wrap="none", undo=True)
        text.pack(fill="both", expand=True, padx=10)
        try:
            text.insert("1.0", self.app.clipboard_get())
        except tk.TclError:
            pass
        error = ttk.Label(dialog, foreground="#b02020", wraplength=780, padding=10)
        error.pack(fill="x")

        def insert():
            try:
                rows = parse_manual_text(text.get("1.0", "end-1c"))
            except ValueError as exc:
                error.configure(text=str(exc))
                return
            self.app.add_source_rows(self.source, rows)
            self.app.changed(immediate=True)
            dialog.destroy()

        ttk.Button(dialog, text="Add pasted rows", command=insert).pack(side="right", padx=10, pady=10)
        ttk.Button(dialog, text="Cancel", command=dialog.destroy).pack(side="right", pady=10)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.grab_set()
        text.focus_set()


def parse_manual_text(content):
    if not content.strip():
        raise ValueError("Paste at least one row.")
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters="\t,;")
    except csv.Error:
        dialect = csv.excel_tab if "\t" in content else csv.excel
    reader = csv.reader(io.StringIO(content), dialect, strict=True)
    rows, headers = [], None
    aliases = {"description": "value", "value/description": "value", "value / description": "value",
               "is passive": "passive", "quantity": "qty"}
    try:
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            cells = list(map(clean, cells))
            if not rows and headers is None and "mpn" in [norm(cell) for cell in cells] and any(
                    norm(cell) in ("qty", "quantity") for cell in cells):
                headers = [aliases.get(norm(cell), norm(cell)) for cell in cells]
                if len(headers) != len(set(headers)) or any(h not in ("mpn", "qty", "value", "footprint", "passive") for h in headers):
                    raise ValueError("Unrecognized or duplicate paste header.")
                continue
            if headers:
                if len(cells) != len(headers):
                    raise ValueError("Row field count differs from header.")
                fields = dict(zip(headers, cells))
            else:
                if not 2 <= len(cells) <= 5:
                    raise ValueError("Use 2 to 5 columns: MPN, Qty, Value, Footprint, Passive.")
                fields = dict(zip(("mpn", "qty", "value", "footprint", "passive"), cells))
            passive = norm(fields.get("passive", ""))
            if passive not in ("", "yes", "no", "true", "false", "1", "0"):
                raise ValueError("Passive must be Yes/No, True/False, 1/0, or blank for auto.")
            rows.append(new_row(qty=fields.get("qty", ""), value=fields.get("value", ""),
                                footprint=fields.get("footprint", ""), mpn=fields.get("mpn", ""),
                                passive=None if not passive else passive in ("yes", "true", "1")))
    except (ValueError, csv.Error) as exc:
        raise ValueError(f"Paste line {reader.line_num}: {exc}") from exc
    if not rows:
        raise ValueError("The paste contains a header but no part rows.")
    return rows


class TabCostDialog(tk.Toplevel):
    """Live, cache-only comparison; opening it never changes any board multiplier."""
    MULTIPLIERS = (1, 5, 10)

    def __init__(self, source_tab):
        super().__init__(source_tab)
        self.source_tab = source_tab
        self.title("Board cost comparison")
        self.transient(source_tab.app)
        self.geometry("1220x650")
        self.minsize(800, 450)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        self.heading = ttk.Label(body, font=("Segoe UI", 11, "bold"))
        self.heading.pack(fill="x", pady=(0, 6))
        ttk.Label(body, text="Cached price estimates for this tab at 1, 5, and 10 board / request units. "
                  "Only included raw component quantities contribute.\n"
                  "Price tiers use each scenario's component totals within this tab. Attrition, order rounding, MOQ, and Master overrides apply to the Master order.",
                  wraplength=1150).pack(fill="x", pady=(0, 10))
        frame, self.summary_tree = make_table(body, ("Boards / Units", "Tab Cost", "Per Board / Unit", "Priced Rows", "Unpriced Rows", "Stale Rows"),
                                             (110, 300, 300, 100, 100, 100), height=3)
        frame.pack(fill="x", pady=(0, 12))
        columns, widths = ["MPN", "Value", "Qty / Board"], [200, 200, 100]
        for multiplier in self.MULTIPLIERS:
            columns.extend((f"Qty ×{multiplier}", f"Unit Price ×{multiplier}", f"Ext. Price ×{multiplier}"))
            widths.extend((85, 130, 140))
        frame, self.tree = make_table(body, tuple(columns), tuple(widths), height=9)
        frame.pack(fill="both", expand=True)
        ttk.Label(body, text="Currencies are totalled separately. Unpriced components are omitted from totals. "
                  "Stale quotes remain estimates until refreshed. Costs exclude shipping and tax.",
                  wraplength=1150, foreground="#666666").pack(fill="x", pady=10)
        ttk.Button(body, text="Close", command=self.destroy).pack(anchor="e")
        self.bind("<Escape>", lambda event: self.destroy())
        self.refresh()

    def refresh(self):
        tab = self.source_tab
        self.heading.configure(text=f'{tab.source["name"]}: board cost comparison')
        self.scenarios = {multiplier: tab.app.workspace.tab_cost(tab.source, multiplier) for multiplier in self.MULTIPLIERS}
        fill_table(self.summary_tree, [(str(multiplier), (multiplier, totals_text(cost["totals"]), totals_text(cost["per_board"]),
                                                         cost["included_rows"] - cost["unpriced_rows"], cost["unpriced_rows"], cost["stale_rows"]), ())
                                      for multiplier, cost in self.scenarios.items()])
        by_multiplier = {multiplier: {part["id"]: part for part in cost["parts"]} for multiplier, cost in self.scenarios.items()}
        rows = []
        for part in self.scenarios[1]["parts"]:
            values = [part["mpn"] or "(Missing MPN)", part["value"], part["unit_qty"]]
            for multiplier in self.MULTIPLIERS:
                item = by_multiplier[multiplier][part["id"]]
                values.extend((item["qty"], f'{item["unit_price"]} {item["currency"]}' if item["unit_price"] is not None else "",
                               money_text(item["ext_price"], item["currency"])))
            rows.append((part["id"], values, ("missing",) if part["unit_price"] is None else ()))
        fill_table(self.tree, rows)


class MouserKeyDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Mouser API Key")
        self.transient(app)
        self.resizable(False, False)
        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"Current key source: {app.mouser_key_source}\nPaste a Mouser Search API key for this application session.").pack(anchor="w", pady=(0, 10))
        self.key = tk.StringVar()
        self.entry = ttk.Entry(body, textvariable=self.key, show="*", width=62)
        self.entry.pack(fill="x")
        self.reveal = tk.BooleanVar()
        ttk.Checkbutton(body, text="Show key", variable=self.reveal,
                         command=lambda: self.entry.configure(show="" if self.reveal.get() else "*")).pack(anchor="w", pady=6)
        self.destination = tk.StringVar(value="session")
        for label, value in (("Use for this session only", "session"), ("Also save to .env beside the application", "env"),
                             ("Also save to Windows User environment", "registry")):
            button = ttk.Radiobutton(body, text=label, value=value, variable=self.destination)
            button.pack(anchor="w", pady=3)
            if value == "registry" and winreg is None:
                button.configure(state="disabled")
        ttk.Label(body, text="The key is never stored in BOM sessions or the Mouser cache.", foreground="#666666").pack(anchor="w", pady=8)
        self.error = ttk.Label(body, foreground="#b02020", wraplength=500)
        self.error.pack(fill="x")
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Use key", command=self.save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=7)
        self.bind("<Return>", lambda event: self.save())
        self.bind("<Escape>", lambda event: self.destroy())
        self.entry.focus_set()
        self.grab_set()

    def save(self):
        key = self.key.get().strip()
        if not key or any(char in key for char in "\r\n"):
            self.error.configure(text="Enter a non-empty API key on a single line.")
            return
        try:
            destination = self.destination.get()
            if destination == "env":
                path = BASE_DIR / ".env"
                lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
                lines = [line for line in lines if not re.match(r"\s*(?:export\s+)?MOUSER_API_KEY\s*=", line)]
                lines.append("MOUSER_API_KEY=" + json.dumps(key))
                atomic_write_text(path, "\n".join(lines) + "\n")
            elif destination == "registry" and winreg is not None:
                with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as handle:
                    winreg.SetValueEx(handle, "MOUSER_API_KEY", 0, winreg.REG_SZ, key)
        except OSError:
            self.error.configure(text="Could not save the key to the selected location. Choose session only or check write access.")
            return
        self.app.session_mouser_key = key
        self.app.mouser_key_source = "Current application session"
        self.app.status.set("Mouser Search API key configured for this session.")
        self.key.set("")
        self.destroy()


class RulesDialog(tk.Toplevel):
    """Edit a local draft; save atomically before updating the running app."""
    SCOPES = {"Value + Footprint": "pair", "Value (any footprint)": "value", "Exact MPN": "mpn"}
    ACTIONS = {"In Lab Stock - Always Skip": "skip", "Assign MPN": "assign"}

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.rules = [dict(rule) for rule in app.rules]
        self.title("Lab stock / saved rules")
        self.geometry("1040x580")
        self.minsize(850, 480)
        self.transient(app)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Rules run in listed order. Later assignments win. Skip rules exclude matching rows.\n"
                  "Deleting a rule stops future applications; it does not undo earlier edits or exclusions.").pack(fill="x", pady=(0, 10))
        frame, self.tree = make_table(body, ("Scope", "Value", "Footprint / Match MPN", "Action", "Assigned MPN"),
                                      (160, 140, 310, 190, 180), height=8)
        frame.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        form = ttk.Frame(body)
        form.pack(fill="x", pady=12)
        self.variables = {}
        for index, (key, label) in enumerate((("scope", "Match scope"), ("value", "Value"),
                                              ("footprint", "Footprint"), ("match_mpn", "Exact match MPN"),
                                              ("action", "Action"), ("mpn", "Assigned MPN"))):
            column, row = (index % 3) * 2, index // 3
            ttk.Label(form, text=label).grid(row=row, column=column, sticky="w", padx=(0, 6), pady=5)
            variable = tk.StringVar()
            self.variables[key] = variable
            if key in ("scope", "action"):
                widget = ttk.Combobox(form, textvariable=variable,
                                      values=list(self.SCOPES if key == "scope" else self.ACTIONS), state="readonly", width=25)
            else:
                widget = ttk.Entry(form, textvariable=variable, width=25)
            widget.grid(row=row, column=column + 1, sticky="ew", padx=(0, 10), pady=5)
            form.columnconfigure(column + 1, weight=1)
        self.variables["scope"].set("Value + Footprint")
        self.variables["action"].set("In Lab Stock - Always Skip")
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        for label, command in (("Add rule", lambda: self.store(False)), ("Update selected", lambda: self.store(True)),
                               ("Delete selected", self.delete), ("Move up", lambda: self.move(-1)),
                               ("Move down", lambda: self.move(1))):
            ttk.Button(bar, text=label, command=command).pack(side="left", padx=(0, 6))
        self.error = ttk.Label(body, foreground="#b02020", wraplength=950)
        self.error.pack(fill="x", pady=8)
        self.apply_now = tk.BooleanVar(value=True)
        ttk.Checkbutton(body, text="Apply saved rules to all open tabs now", variable=self.apply_now).pack(anchor="w")
        ttk.Label(body, text=str(app.rules_path), foreground="#666666").pack(anchor="w", pady=5)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Save rules", command=self.save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=8)
        self.bind("<Escape>", lambda event: self.destroy())
        self.refresh()
        self.grab_set()

    def refresh(self, select=None):
        fill_table(self.tree, [(str(i), (next(label for label, scope in self.SCOPES.items() if scope == rule["scope"]),
                                        rule["value"], rule["match_mpn"] if rule["scope"] == "mpn" else rule["footprint"],
                                        next(label for label, action in self.ACTIONS.items() if action == rule["action"]), rule["mpn"]), ())
                              for i, rule in enumerate(self.rules)])
        if select is not None:
            self.tree.selection_set(str(select))
            self.tree.see(str(select))

    def select(self, _=None):
        selected = self.tree.selection()
        if not selected:
            return
        rule = self.rules[int(selected[0])]
        for key, variable in self.variables.items():
            value = rule[key]
            if key in ("scope", "action"):
                value = next(label for label, code in (self.SCOPES if key == "scope" else self.ACTIONS).items() if code == value)
            variable.set(value)

    def store(self, update):
        selected = self.tree.selection()
        if update and len(selected) != 1:
            self.error.configure(text="Select one rule to update.")
            return
        rule = {key: variable.get().strip() for key, variable in self.variables.items()}
        rule["scope"], rule["action"] = self.SCOPES[rule["scope"]], self.ACTIONS[rule["action"]]
        try:
            rule = validate_rules({"version": 1, "rules": [rule]})[0]
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        index = int(selected[0]) if update else len(self.rules)
        if update:
            self.rules[index] = rule
        else:
            self.rules.append(rule)
        self.error.configure(text="")
        self.refresh(index)

    def delete(self):
        for index in sorted((int(iid) for iid in self.tree.selection()), reverse=True):
            del self.rules[index]
        self.refresh()

    def move(self, direction):
        selected = self.tree.selection()
        if len(selected) != 1:
            return
        index, target = int(selected[0]), int(selected[0]) + direction
        if 0 <= target < len(self.rules):
            self.rules[index], self.rules[target] = self.rules[target], self.rules[index]
            self.refresh(target)

    def save(self):
        try:
            write_json(self.app.rules_path, {"version": 1, "rules": self.rules})
        except OSError as exc:
            self.error.configure(text=f"Could not save rules: {exc}")
            return
        self.app.rules = self.rules
        changed = self.app.workspace.apply_rules(self.rules) if self.apply_now.get() else 0
        if changed:
            self.app.changed(immediate=True)
        self.app.status.set(f"Saved {len(self.rules)} rules. Updated {changed} open row(s).")
        self.destroy()


class MasterTab(ttk.Frame):
    def __init__(self, app):
        super().__init__(app.notebook, padding=8)
        self.app = app
        self.issues = []
        self.items = []
        self.current = None
        self.detail_entries = {}
        self.summary = ttk.Label(self, font=("Segoe UI", 10, "bold"))
        self.summary.pack(fill="x", pady=(0, 6))
        pane = ttk.Panedwindow(self, orient="vertical")
        pane.pack(fill="both", expand=True)
        resolution = ttk.Frame(pane)
        pane.add(resolution, weight=3)
        split = ttk.Panedwindow(resolution, orient="horizontal")
        split.pack(fill="both", expand=True)
        left = ttk.LabelFrame(split, text="Conflicts & missing MPNs", padding=5)
        right = ttk.LabelFrame(split, text="Selected issue: inspect and resolve", padding=7)
        split.add(left, weight=2)
        split.add(right, weight=5)
        frame, self.issue_tree = make_table(left, ("Issue", "Part / Value", "Rows"), (210, 170, 55), height=7)
        frame.pack(fill="both", expand=True)
        self.issue_tree.bind("<<TreeviewSelect>>", self.select_issue)
        self.explanation = ttk.Label(right, wraplength=750)
        self.explanation.pack(fill="x", pady=(0, 6))
        frame, self.details = make_table(right, ("Source", "Orig Ref", "Unit Qty", "Value", "Footprint", "MPN"),
                                         (150, 90, 70, 110, 200, 180), height=5)
        frame.pack(fill="both", expand=True)
        self.details.bind("<<TreeviewSelect>>", self.select_detail)
        self.details.bind("<Double-1>", lambda event: self.edit_detail())
        row_actions = ttk.Frame(right)
        row_actions.pack(fill="x", pady=5)
        ttk.Button(row_actions, text="Edit selected row", command=self.edit_detail).pack(side="left", padx=(0, 5))
        ttk.Button(row_actions, text="Go to source", command=self.go_source).pack(side="left", padx=(0, 5))
        ttk.Button(row_actions, text="Skip selected rows", command=self.skip_detail).pack(side="left", padx=(0, 5))
        suggestion_bar = ttk.Frame(right)
        suggestion_bar.pack(fill="x", pady=3)
        ttk.Label(suggestion_bar, text="MPN").pack(side="left", padx=(0, 5))
        self.mpn = tk.StringVar()
        self.suggestion = ttk.Combobox(suggestion_bar, textvariable=self.mpn, width=30)
        self.suggestion.pack(side="left", fill="x", expand=True)
        self.suggest_button = ttk.Button(suggestion_bar, text="Apply Suggested MPN", command=self.apply_suggestion)
        self.suggest_button.pack(side="left", padx=5)
        ttk.Button(suggestion_bar, text="Set on selected rows", command=self.assign_detail).pack(side="left")
        self.suggestion_info = ttk.Label(right, foreground="#666666", wraplength=750)
        self.suggestion_info.pack(fill="x", pady=2)
        conflict_bar = ttk.Frame(right)
        conflict_bar.pack(fill="x", pady=3)
        self.unify_button = ttk.Button(conflict_bar, text="Unify issue under chosen MPN", command=self.unify)
        self.unify_button.pack(side="left", padx=(0, 5))
        self.accept_button = ttk.Button(conflict_bar, text="Keep both as separate items", command=self.accept)
        self.accept_button.pack(side="left")
        bulk = ttk.Frame(right)
        bulk.pack(fill="x", pady=(5, 2))
        ttk.Label(bulk, text="Across all tabs, match").pack(side="left", padx=(0, 5))
        self.scope = tk.StringVar(value="Value + Footprint")
        ttk.Combobox(bulk, textvariable=self.scope, values=list(RulesDialog.SCOPES), state="readonly", width=24).pack(side="left")
        self.remember = tk.BooleanVar(value=False)
        ttk.Checkbutton(bulk, text="Remember rule", variable=self.remember).pack(side="left", padx=5)
        ttk.Button(bulk, text="Assign MPN", command=lambda: self.bulk("assign")).pack(side="left", padx=5)
        ttk.Button(bulk, text="Skip - In Lab Stock", command=lambda: self.bulk("skip")).pack(side="left")
        ttk.Label(right, text="Bulk matching uses the first selected detail row. Assignments preserve existing exclusions.",
                  foreground="#666666").pack(fill="x", pady=(2, 0))
        preview = ttk.LabelFrame(pane, text="Master BOM preview", padding=5)
        pane.add(preview, weight=2)
        actions = ttk.Frame(preview)
        actions.pack(fill="x", pady=(0, 5))
        ttk.Button(actions, text="Revalidate", command=app.refresh).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="Override final quantity", command=self.override).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="Reset selected override", command=self.reset_override).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="Review accepted conflicts", command=self.review_accepted).pack(side="left")
        self.export_button = ttk.Button(actions, text="Export Master BOM CSV", command=app.export_csv)
        self.export_button.pack(side="right")
        self.copy_button = ttk.Button(actions, text="Copy to clipboard", command=app.copy_master)
        self.copy_button.pack(side="right", padx=5)
        self.copy_format = tk.StringVar(value="TSV")
        ttk.Combobox(actions, textvariable=self.copy_format, values=("TSV", "CSV"), state="readonly", width=5).pack(side="right")
        frame, self.tree = make_table(preview, ("Reference", "Raw Qty", "After Attrition", "Final Order Qty", "Unit Price", "Ext. Price",
                                              "Value", "Footprint", "MPN", "Passive", "Override", "Mouser PN", "Stock", "Mouser Status"),
                                      (300, 80, 100, 110, 120, 130, 120, 220, 200, 90, 70, 190, 100, 180), height=6)
        frame.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda event: self.override())
        ttk.Label(preview, text="Preview omits rows with no MPN. Unresolved issues block export and clipboard. "
                  "Mixed Passive flags use attrition; final quantity overrides are highlighted.", foreground="#666666").pack(fill="x", pady=(5, 0))

    def refresh(self, issues, valid, analysis=None):
        old_signature = self.current["signature"] if self.current else None
        self.issues = issues
        analysis = analysis or self.app.workspace.analyze()
        self.items = analysis["items"]
        missing = sum(issue["kind"] == "Missing MPN" for issue in issues)
        included = len(self.app.workspace.entries())
        totals = totals_text(analysis["totals"])
        unpriced = sum(item["unit_price"] is None for item in self.items)
        self.summary.configure(text=f"{included} included rows | {len(self.items)} MPNs | {missing} missing MPNs | "
                               f"{len(issues) - missing} conflicts / verification issues | " + ("Ready to export" if valid and not issues and self.items else "Export blocked")
                               + f"\nTotal Est. Cost: {totals} | {unpriced} unpriced items | Excludes shipping and tax")
        labels = {"mouser_not_found": "Mouser: Not Found", "mouser_stock": "Mouser: Stock / Lifecycle", "mouser_spec_mismatch": "Mouser: Spec Mismatch"}
        fill_table(self.issue_tree, [(str(i), (labels.get(issue["kind"], issue["kind"]), issue["detail"], len(issue["entries"])),
                                      ("missing" if issue["kind"] == "Missing MPN" else "conflict",))
                                    for i, issue in enumerate(issues)])
        selected_index = next((i for i, issue in enumerate(issues) if issue["signature"] == old_signature), 0)
        if issues:
            self.issue_tree.selection_set(str(selected_index))
            self.issue_tree.focus(str(selected_index))
        else:
            self.current = None
            self.detail_entries = {}
            self.details.delete(*self.details.get_children())
            self.explanation.configure(text="No unresolved issues. Review quantities below before export.")
            self.mpn.set("")
            self.suggestion.configure(values=())
            self.suggestion_info.configure(text="")
            for button in (self.suggest_button, self.unify_button, self.accept_button):
                button.configure(state="disabled")
        fill_table(self.tree, [(item["mpn"], (item["reference"], item["raw"], item["after"], item["final"],
                                             f'{item["unit_price"]} {item["currency"]}' if item["unit_price"] is not None else "",
                                             money_text(item["ext_price"], item["currency"]),
                                             item["value"], item["footprint"], item["mpn"],
                                             "Yes (mixed)" if item["mixed_passive"] else "Yes" if item["passive"] else "No",
                                             "Yes" if item["override"] else "", item["mouser_pn"],
                                             "0 (Backorder)" if item["stock"] == 0 and item["mouser_status"] != "Not Found" else item["stock"],
                                             item["mouser_status"] + (" (stale)" if item.get("mouser_stale") else "")), ("override",) if item["override"] else ())
                              for item in self.items])
        state = "normal" if valid and not issues and self.items else "disabled"
        self.export_button.configure(state=state)
        self.copy_button.configure(state=state)
        self.select_issue()

    def select_issue(self, _=None):
        selected = self.issue_tree.selection()
        if not selected or int(selected[0]) >= len(self.issues):
            return
        self.current = self.issues[int(selected[0])]
        entries = self.current["entries"]
        self.detail_entries = {row["id"]: (source, row) for source, row in entries}
        fill_table(self.details, [(row["id"], (source["name"], row["reference"], row["qty"],
                                             row["value"], row["footprint"], row["mpn"]), ())
                                 for source, row in entries])
        if not self.details.selection() and entries:
            self.details.selection_set(entries[0][1]["id"])
        kind = self.current["kind"]
        descriptions = {
            "Missing MPN": "Assign an MPN or skip this row. Suggestions are evidence from included rows, not verified part substitutions.",
            "Same MPN / different metadata": "One MPN has different values or packages. Edit the offending rows, or acknowledge the metadata and merge the quantities.",
            "Vendor prefix alias": "These MPNs differ by a three-digit vendor prefix or letter case. Choose one spelling, or keep them as separate order items.",
            "Same value / different MPN": "Compatible value / footprint matches use different MPNs. Choose one MPN, or keep them as separate order items.",
            "mouser_not_found": "Mouser found no exact match. Fix the MPN, use a verified BOM Value suggestion, skip the rows, or acknowledge and keep the MPN.",
            "mouser_stock": "Insufficient Mouser stock or a lifecycle concern. Replace the MPN, skip rows, adjust the quantity, or explicitly acknowledge this order quantity.",
            "mouser_spec_mismatch": "The BOM package and an explicit SMD package in Mouser's description differ. Fix the MPN / footprint, or acknowledge the mismatch."}
        description = descriptions[kind]
        if kind.startswith("mouser_"):
            description += "\n" + self.current["detail"]
            if self.current["mouser_entry"]["description"]:
                description += "\nMouser: " + self.current["mouser_entry"]["description"]
        if self.current.get("verified_mouser_pn"):
            description = self.current["detail"] + "\n" + description
        self.explanation.configure(text=description)
        self.unify_button.configure(state="normal" if kind in ("Same value / different MPN", "Vendor prefix alias") else "disabled")
        self.unify_button.configure(text="Unify to verified Mouser PN" if self.current.get("verified_mouser_pn") else "Unify issue under chosen MPN")
        accept_text = {"Same MPN / different metadata": "Acknowledge & Merge Anyway", "mouser_not_found": "Acknowledge & Keep MPN",
                       "mouser_stock": "Acknowledge Stock/Lifecycle Issue", "mouser_spec_mismatch": "Acknowledge Mouser Issue"}
        self.accept_button.configure(state="disabled" if kind == "Missing MPN" else "normal",
                                     text=accept_text.get(kind, "Keep Both as Separate Items"))
        self.suggest_button.configure(state="normal" if kind == "Missing MPN" else "disabled")
        self.select_detail()

    def selected_entries(self):
        return [self.detail_entries[iid] for iid in self.details.selection() if iid in self.detail_entries]

    def select_detail(self, _=None):
        entries = self.selected_entries()
        if not entries:
            return
        row = entries[0][1]
        if self.current["kind"] == "mouser_not_found":
            suggestions = self.current.get("suggested_mpns", [])
            self.suggestion.configure(values=suggestions)
            self.mpn.set(suggestions[0] if len(suggestions) == 1 else "")
            self.suggest_button.configure(text="Replace MPN with Suggested Mouser Part", state="normal" if suggestions else "disabled")
            self.suggestion_info.configure(text="Mouser matches for BOM Value: " + (", ".join(suggestions) or "none cached; verify MPNs to search likely part-number Values."))
            return
        self.suggest_button.configure(text="Apply Suggested MPN")
        if not row["mpn"]:
            suggestions, basis = self.app.workspace.suggestions(row)
            self.suggestion.configure(values=suggestions)
            self.mpn.set(suggestions[0] if len(suggestions) == 1 else "")
            self.suggestion_info.configure(text=f"{len(suggestions)} suggestion(s): {basis}. "
                                           + ("Select an MPN from the list." if len(suggestions) > 1 else ""))
            self.suggest_button.configure(state="normal" if suggestions else "disabled")
        else:
            self.suggestion.configure(values=sorted({other["mpn"] for _, other in self.current["entries"] if other["mpn"]}))
            self.mpn.set(row["mpn"])
            self.suggestion_info.configure(text="Choose an existing MPN from the list, or type a corrected one.")
            self.suggest_button.configure(state="disabled")

    def edit_detail(self):
        entries = self.selected_entries()
        if len(entries) != 1:
            messagebox.showinfo("Edit row", "Select one detail row to edit.", parent=self)
            return
        self.app.edit_row(*entries[0])

    def go_source(self):
        entries = self.selected_entries()
        if entries:
            source, row = entries[0]
            tab = next(tab for tab in self.app.source_tabs if tab.source is source)
            self.app.notebook.select(tab)
            tab.tree.selection_set(row["id"])
            tab.tree.see(row["id"])

    def skip_detail(self):
        entries = self.selected_entries()
        for _, row in entries:
            row.update(included=False, skip_reason="Excluded")
        if entries:
            self.app.changed(immediate=True)

    def chosen_mpn(self):
        mpn = self.mpn.get().strip()
        if not mpn:
            messagebox.showinfo("MPN required", "Enter or select an MPN first.", parent=self)
        return mpn

    def assign_detail(self):
        entries = self.selected_entries()
        if not entries:
            return
        mpn = self.chosen_mpn()
        if mpn:
            for _, row in entries:
                row["mpn"] = mpn
            self.app.changed(immediate=True)

    def apply_suggestion(self):
        entries = self.selected_entries()
        mpn = self.chosen_mpn()
        if not entries or not mpn:
            return
        if self.current and self.current["kind"] == "mouser_not_found":
            if mpn not in self.current.get("suggested_mpns", []):
                messagebox.showinfo("Mouser suggestion", "Choose a verified suggestion or use Set on selected rows for a typed MPN.", parent=self)
                return
            for _, row in self.current["entries"]:
                row["mpn"] = mpn
            self.app.changed(immediate=True)
            return
        candidates, _ = self.app.workspace.suggestions(entries[0][1])
        if mpn not in candidates:
            messagebox.showinfo("Suggestion", "Choose a suggested MPN, or use Set on selected rows for a typed MPN.", parent=self)
            return
        self.assign_detail()

    def unify(self):
        if not self.current or self.current["kind"] not in ("Same value / different MPN", "Vendor prefix alias"):
            return
        mpn = self.current.get("verified_mouser_pn") or self.chosen_mpn()
        if mpn:
            for _, row in self.current["entries"]:
                row["mpn"] = mpn
            self.app.changed(immediate=True)

    def accept(self):
        if self.current and self.current["kind"] != "Missing MPN":
            acknowledgements = self.app.workspace.mouser_accepted if self.current["kind"].startswith("mouser_") else self.app.workspace.accepted
            acknowledgements.add(self.current["signature"])
            self.app.changed(immediate=True)

    def bulk(self, action):
        entries = self.selected_entries()
        if not entries:
            return
        row = entries[0][1]
        scope = RulesDialog.SCOPES[self.scope.get()]
        mpn = self.chosen_mpn() if action == "assign" else ""
        if action == "assign" and not mpn:
            return
        rule = {"scope": scope, "value": row["value"], "footprint": row["footprint"],
                "match_mpn": row["mpn"], "action": action, "mpn": mpn}
        try:
            rule = validate_rules({"version": 1, "rules": [rule]})[0]
            if self.remember.get():
                proposed = self.app.rules + [rule]
                write_json(self.app.rules_path, {"version": 1, "rules": proposed})
                self.app.rules = proposed
        except (OSError, ValueError) as exc:
            messagebox.showerror("Bulk rule", str(exc), parent=self)
            return
        count = self.app.workspace.apply_rules([rule])
        self.app.changed(immediate=True)
        self.app.status.set(f"Bulk action updated {count} row(s)." + (" Rule saved." if self.remember.get() else ""))

    def selected_item(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Quantity override", "Select one Master BOM item.", parent=self)
            return None
        return next((item for item in self.items if item["mpn"] == selected[0]), None)

    def override(self):
        if not self.app.sync_inputs():
            return
        # Sync can change quantities even before a debounced refresh has run.
        self.app.refresh()
        item = self.selected_item()
        if not item:
            return
        quantity = simpledialog.askinteger("Final order quantity", f'{item["mpn"]}\nRaw: {item["raw"]}, after attrition: {item["after"]}, '
                                           f'calculated: {item["calculated"]}\nEnter a final quantity (use source exclusions to remove a part):',
                                           initialvalue=item["final"], minvalue=1, parent=self)
        if quantity is not None:
            self.app.workspace.overrides[item["mpn"]] = {"quantity": quantity, "basis": item["basis"]}
            self.app.changed(immediate=True)

    def reset_override(self):
        changed = False
        for mpn in self.tree.selection():
            changed |= self.app.workspace.overrides.pop(mpn, None) is not None
        if changed:
            self.app.changed(immediate=True)

    def review_accepted(self):
        if not (self.app.workspace.accepted or self.app.workspace.mouser_accepted):
            messagebox.showinfo("Accepted conflicts", "No conflict acknowledgements have been saved.", parent=self)
            return
        if messagebox.askyesno("Review accepted conflicts", "Reopen all accepted conflicts for review? Missing MPNs always require assignment or exclusion.", parent=self):
            self.app.workspace.accepted.clear()
            self.app.workspace.mouser_accepted.clear()
            self.app.changed(immediate=True)


class BOMConsolidator(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("DRIFT BOM Consolidator")
        self.geometry("1540x960")
        self.minsize(1120, 780)
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Treeview", rowheight=25)
        style.configure("TButton", padding=(8, 5))
        self.workspace = Workspace()
        self.mouser_cache = self.workspace.mouser_cache
        self.mouser_key, self.mouser_key_source = discover_mouser_key()
        self.session_mouser_key = ""
        self.verification_running = False
        self.verification_cancel = threading.Event()
        self.verification_queue = queue.Queue()
        self.verification_poll = None
        self.source_tabs = []
        self.rules_path = BASE_DIR / "lab_stock_rules.json"
        self.rules = []
        self.session_path = None
        self.dirty = False
        self.pending_refresh = None
        self.loading = False
        self.status = tk.StringVar(value="Load KiCad CSVs or add a manual request tab.")
        self.attrition = tk.StringVar(value="5.0")
        self.rounding = tk.BooleanVar(value=True)
        toolbar = ttk.Frame(self, padding=(10, 8))
        toolbar.pack(fill="x")
        for label, command in (("Load KiCad CSV(s)", self.load_files), ("Load Folder", self.load_folder),
                               ("Add Manual Tab", self.add_manual), ("Lab Stock / Saved Rules", lambda: RulesDialog(self)),
                               ("Save Session", self.save_session), ("Load Session", self.load_session)):
            ttk.Button(toolbar, text=label, command=command).pack(side="left", padx=(0, 7))
        settings = ttk.Frame(self, padding=(10, 0, 10, 8))
        settings.pack(fill="x")
        ttk.Label(settings, text="Global attrition % (passives only)").pack(side="left", padx=(0, 6))
        ttk.Spinbox(settings, from_=0, to=10000, increment=0.5, textvariable=self.attrition, width=8).pack(side="left")
        ttk.Checkbutton(settings, text="Optimize price breaks (Mouser prices when available)", variable=self.rounding,
                         command=self.changed).pack(side="left", padx=16)
        ttk.Label(settings, text="Tiers: 10, 25, 50, 100, 150, 200, 500", foreground="#666666").pack(side="left")
        ttk.Button(settings, text="Help", command=self.help).pack(side="right")
        mouser_bar = ttk.Frame(self, padding=(10, 0, 10, 8))
        mouser_bar.pack(fill="x")
        ttk.Button(mouser_bar, text="Mouser API Key...", command=lambda: MouserKeyDialog(self)).pack(side="left", padx=(0, 7))
        self.verify_button = ttk.Button(mouser_bar, text="Verify MPNs (Use Cache)", command=self.verify_mouser)
        self.verify_button.pack(side="left", padx=(0, 7))
        self.force_verify_button = ttk.Button(mouser_bar, text="Force Refresh from Mouser API", command=lambda: self.verify_mouser(True))
        self.force_verify_button.pack(side="left", padx=(0, 7))
        ttk.Label(mouser_bar, text="Cache TTL (hours)").pack(side="left", padx=(5, 4))
        self.cache_ttl = tk.StringVar(value="24")
        ttk.Spinbox(mouser_bar, from_=0.1, to=10000, increment=1, width=6, textvariable=self.cache_ttl).pack(side="left")
        self.cancel_verify_button = ttk.Button(mouser_bar, text="Cancel", state="disabled", command=self.cancel_verification)
        self.cancel_verify_button.pack(side="left", padx=7)
        self.verify_progress = ttk.Progressbar(mouser_bar, mode="indeterminate", length=100)
        self.verify_progress.pack(side="left", padx=5)
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        self.master_tab = MasterTab(self)
        self.notebook.add(self.master_tab, text="Master BOM & Conflicts")
        self.notebook.bind("<<NotebookTabChanged>>", self.tab_changed)
        self.error = ttk.Label(self, foreground="#b02020", padding=(10, 2))
        self.error.pack(fill="x")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w", padding=(10, 5)).pack(fill="x")
        self.attrition.trace_add("write", lambda *_: self.changed())
        self.cache_ttl.trace_add("write", lambda *_: self.changed())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Control-s>", lambda event: self.save_session())
        self.bind("<Control-o>", lambda event: self.load_files())
        self.bind("<Control-Shift-S>", lambda event: self.save_session(save_as=True))
        try:
            if self.rules_path.exists():
                self.rules = validate_rules(json.loads(self.rules_path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError) as exc:
            self.after_idle(lambda error=str(exc): messagebox.showerror("Rules file could not be loaded", error, parent=self))
        try:
            self.mouser_cache.load()
        except (OSError, ValueError, TypeError, KeyError):
            self.after_idle(lambda: messagebox.showerror("Mouser cache could not be loaded", "The Mouser cache is unreadable or malformed. Verification will rebuild it; existing BOM rows are unchanged.", parent=self))
        self.refresh()

    def verify_mouser(self, force=False):
        if self.verification_running or not self.sync_inputs():
            return
        requests = {}
        for _, row in self.workspace.entries():
            if row["mpn"]:
                requests.setdefault(row["mpn"], set()).add(row["value"])
        if not requests:
            messagebox.showinfo("Verify MPNs", "Include at least one row with an MPN to verify.", parent=self)
            return
        if self.session_mouser_key:
            key = self.session_mouser_key
        else:
            key, self.mouser_key_source = discover_mouser_key()
        # Cache-only operation remains useful without credentials. Missing entries
        # will produce an actionable error without blocking the Tk event loop.
        snapshot = MouserCache(self.mouser_cache.path, self.mouser_cache.ttl_hours)
        snapshot.load_dict(json.loads(json.dumps(self.mouser_cache.to_dict())))
        self.verification_cancel = threading.Event()
        self.verification_running = True
        for button in (self.verify_button, self.force_verify_button):
            button.configure(state="disabled")
        self.cancel_verify_button.configure(state="normal")
        self.verify_progress.start(12)
        self.status.set("Verifying included MPNs against Mouser...")
        self.refresh()

        def worker():
            result, error = None, ""
            try:
                client = MouserClient(key, snapshot, cancel=self.verification_cancel,
                                      progress=lambda text: self.verification_queue.put(("progress", text)))
                result = client.verify(requests, force)
            except (MouserError, OSError, ValueError) as exc:
                error = str(exc).replace(key, "[key]") if key else str(exc)
            except Exception:
                error = "Verification encountered an unexpected response. Completed lookups remain cached; retry or check the API service."
            self.verification_queue.put(("done", snapshot, result, error))

        threading.Thread(target=worker, name="Mouser verification", daemon=True).start()
        self.verification_poll = self.after(100, self.poll_verification)

    def poll_verification(self):
        self.verification_poll = None
        while True:
            try:
                event = self.verification_queue.get_nowait()
            except queue.Empty:
                break
            if event[0] == "progress":
                self.status.set(event[1])
                continue
            _, cache, result, error = event
            cache.ttl_hours = self.mouser_cache.ttl_hours
            self.mouser_cache = cache
            self.workspace.mouser_cache = cache
            self.verification_running = False
            self.verify_progress.stop()
            self.verify_button.configure(state="normal")
            self.force_verify_button.configure(state="normal")
            self.cancel_verify_button.configure(state="disabled")
            self.changed(immediate=True)
            self.notebook.select(self.master_tab)
            if error:
                self.status.set(error)
                if not self.verification_cancel.is_set():
                    messagebox.showerror("Mouser verification", error, parent=self)
            else:
                self.status.set(f'Mouser verification complete: {result["checked"]} lookup(s), {result["calls"]} API call(s). Review any blocking issues.')
        if self.verification_running:
            self.verification_poll = self.after(100, self.poll_verification)

    def cancel_verification(self):
        self.verification_cancel.set()
        self.status.set("Cancelling verification after the current request (up to 25 seconds)...")

    def changed(self, immediate=False):
        if self.loading:
            return
        self.dirty = True
        self.update_title()
        if self.pending_refresh:
            self.after_cancel(self.pending_refresh)
            self.pending_refresh = None
        if immediate:
            self.refresh()
        else:
            self.pending_refresh = self.after(250, self.refresh)

    def update_title(self):
        name = self.session_path.name if self.session_path else "Untitled session"
        self.title(f'{"* " if self.dirty else ""}{name} - DRIFT BOM Consolidator')

    def sync_inputs(self, notify=True):
        try:
            rate = attrition_number(self.attrition.get())
            ttl = attrition_number(self.cache_ttl.get())
            if ttl <= 0:
                raise ValueError("Mouser cache TTL must be greater than zero hours.")
            # Validate all fields first so a malformed entry cannot partially commit.
            names, multipliers = [], []
            for tab in self.source_tabs:
                name = tab.name.get().strip()
                if not name:
                    raise ValueError("Every source tab needs a non-empty name.")
                names.append(name)
                multipliers.append(integer(tab.multiplier.get(), f"{name}: board multiplier"))
            if len({norm(name) for name in names}) != len(names):
                raise ValueError("Source names must be unique so the exported quantity breakdown is unambiguous.")
            for tab, name, multiplier in zip(self.source_tabs, names, multipliers):
                tab.source.update(name=name, multiplier=multiplier)
            self.workspace.attrition = rate
            self.workspace.rounding = self.rounding.get()
            self.mouser_cache.ttl_hours = ttl
        except ValueError as exc:
            self.error.configure(text=str(exc))
            if notify:
                messagebox.showerror("Check workspace settings", str(exc), parent=self)
            return False
        self.error.configure(text="")
        return True

    def refresh(self):
        if self.pending_refresh:
            self.after_cancel(self.pending_refresh)
            self.pending_refresh = None
        valid = self.sync_inputs(notify=False)
        analysis = self.workspace.analyze()
        issues = analysis["issues"]
        conflict_ids = {row["id"] for issue in issues if issue["kind"] != "Missing MPN" for _, row in issue["entries"]}
        for tab in self.source_tabs:
            tab.refresh(conflict_ids)
        self.master_tab.refresh(issues, valid and not self.verification_running, analysis)

    def tab_changed(self, _=None):
        if not self.loading and self.notebook.select() == str(self.master_tab):
            self.refresh()

    def unique_name(self, name):
        existing = {norm(source["name"]) for source in self.workspace.sources}
        candidate, number = name, 2
        while norm(candidate) in existing:
            candidate, number = f"{name} ({number})", number + 1
        return candidate

    def show_source(self, source):
        tab = SourceTab(self, source)
        self.source_tabs.append(tab)
        self.notebook.insert(self.master_tab, tab, text=source["name"])
        self.notebook.select(tab)
        return tab

    def add_source_rows(self, source, rows):
        start = len(source["rows"])
        self.workspace.add_rows(source, rows)
        self.workspace.apply_rules(self.rules, [(source, row) for row in source["rows"][start:]])

    def load_files(self):
        paths = filedialog.askopenfilenames(parent=self, title="Load KiCad BOM CSVs", initialdir=BASE_DIR / "Orders",
                                           filetypes=(("CSV files", "*.csv"), ("All files", "*.*")))
        if paths:
            self.import_paths(paths)

    def load_folder(self):
        folder = filedialog.askdirectory(parent=self, title="Load all CSV files in a folder", initialdir=BASE_DIR / "Orders")
        if folder:
            paths = sorted((path for path in Path(folder).iterdir() if path.is_file() and path.suffix.casefold() == ".csv"), key=lambda path: path.name.casefold())
            if not paths:
                messagebox.showinfo("No CSVs", "This folder contains no CSV files. Select the dated order folder, if applicable.", parent=self)
            else:
                self.import_paths(paths)

    def import_paths(self, paths):
        loaded, duplicate, errors = 0, 0, []
        existing = {str(Path(source["path"]).resolve()).casefold() for source in self.workspace.sources if source["path"]}
        for filename in paths:
            path = Path(filename).resolve()
            if str(path).casefold() in existing:
                duplicate += 1
                continue
            try:
                rows = read_csv_rows(path)
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
                continue
            source = self.workspace.add_source(self.unique_name(path.stem), rows, str(path))
            self.workspace.apply_rules(self.rules, [(source, row) for row in source["rows"]])
            self.show_source(source)
            existing.add(str(path).casefold())
            loaded += 1
        if loaded:
            self.changed(immediate=True)
        self.status.set(f"Loaded {loaded} source(s). Skipped {duplicate} already-open file(s). {len(errors)} file error(s).")
        if errors:
            messagebox.showerror("Some CSVs could not be loaded", "\n\n".join(errors), parent=self)

    def add_manual(self):
        name = simpledialog.askstring("Manual request", "Source / requester name:", initialvalue="Manual Request", parent=self)
        if name is not None:
            source = self.workspace.add_source(self.unique_name(name.strip() or "Manual Request"), manual=True)
            self.show_source(source)
            self.changed(immediate=True)

    def edit_row(self, source, row):
        dialog = RowDialog(self, row)
        if dialog.result:
            row.update({key: value for key, value in dialog.result.items() if key != "id"})
            self.changed(immediate=True)

    def maybe_save(self):
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel("Unsaved session", "Save the current session before continuing?", parent=self)
        if answer is None:
            return False
        return self.save_session() if answer else True

    def save_session(self, save_as=False):
        if not self.sync_inputs():
            return False
        path = self.session_path
        if path is None or save_as:
            filename = filedialog.asksaveasfilename(parent=self, title="Save BOM session", initialdir=BASE_DIR / "Orders",
                                                  defaultextension=".json", filetypes=(("BOM session", "*.json"),))
            if not filename:
                return False
            path = Path(filename)
        protected = {Path(source["path"]).resolve() for source in self.workspace.sources if source["path"]}
        protected.update((self.rules_path.resolve(), self.mouser_cache.path.resolve(), (BASE_DIR / ".env").resolve()))
        if path.resolve() in protected:
            messagebox.showerror("Session path", "Choose a session filename separate from source CSVs, rules, cache, and .env.", parent=self)
            return False
        try:
            # Remove stale overrides before persisting.
            self.workspace.consolidate(False)
            write_json(path, self.workspace.to_dict())
        except (OSError, ValueError) as exc:
            messagebox.showerror("Could not save session", str(exc), parent=self)
            return False
        self.session_path, self.dirty = path, False
        self.update_title()
        self.status.set(f"Session saved: {path}")
        return True

    def load_session(self):
        filename = filedialog.askopenfilename(parent=self, title="Load BOM session", initialdir=BASE_DIR / "Orders",
                                             filetypes=(("BOM session", "*.json"),))
        if not filename:
            return
        try:
            candidate = Workspace.from_dict(json.loads(Path(filename).read_text(encoding="utf-8-sig")))
            names = [norm(source["name"]) for source in candidate.sources]
            if len(names) != len(set(names)):
                raise ValueError("Source names must be unique in a session.")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Could not load session", str(exc), parent=self)
            return
        if not self.maybe_save():
            return
        self.loading = True
        if self.pending_refresh:
            self.after_cancel(self.pending_refresh)
            self.pending_refresh = None
        for tab in self.source_tabs:
            self.notebook.forget(tab)
            tab.destroy()
        self.source_tabs = []
        self.workspace = candidate
        self.mouser_cache.ttl_hours = candidate.mouser_cache.ttl_hours
        self.workspace.mouser_cache = self.mouser_cache
        self.attrition.set(str(candidate.attrition))
        self.cache_ttl.set(str(self.mouser_cache.ttl_hours))
        self.rounding.set(candidate.rounding)
        for source in candidate.sources:
            self.show_source(source)
        self.loading = False
        self.session_path, self.dirty = Path(filename), False
        self.update_title()
        self.notebook.select(self.master_tab)
        self.refresh()
        self.status.set(f"Loaded session: {filename}. Saved rules are not reapplied to restored sessions.")

    def export_items(self):
        if self.verification_running:
            messagebox.showerror("Verification in progress", "Wait for Mouser verification to finish or cancel it before exporting.", parent=self)
            return None
        if not self.sync_inputs():
            return None
        self.refresh()
        if self.workspace.issues():
            self.notebook.select(self.master_tab)
            messagebox.showerror("Export blocked", "Resolve or acknowledge all missing MPNs, conflicts, and checked Mouser issues in Master BOM & Conflicts.", parent=self)
            return None
        items = self.workspace.consolidate()
        if not items:
            messagebox.showinfo("Empty order", "Include at least one row with an MPN before exporting.", parent=self)
            return None
        return items

    def export_csv(self):
        items = self.export_items()
        if items is None:
            return
        filename = filedialog.asksaveasfilename(parent=self, title="Export Master BOM CSV", initialdir=BASE_DIR / "Orders",
                                              initialfile="Master-BOM.csv", defaultextension=".csv", filetypes=(("CSV files", "*.csv"),))
        if not filename:
            return
        path = Path(filename).resolve()
        protected = {Path(source["path"]).resolve() for source in self.workspace.sources if source["path"]}
        protected.update((self.rules_path.resolve(), self.mouser_cache.path.resolve(), (BASE_DIR / ".env").resolve()))
        if path in protected or (self.session_path and path == self.session_path.resolve()):
            messagebox.showerror("Export path", "Choose a new output file. Loaded source files, the session, and rules are protected.", parent=self)
            return
        try:
            atomic_write_text(path, csv_text(items), encoding="utf-8-sig")
        except OSError as exc:
            messagebox.showerror("Could not export CSV", str(exc), parent=self)
            return
        self.status.set(f"Exported {len(items)} items: {path}")

    def copy_master(self):
        items = self.export_items()
        if items is None:
            return
        self.clipboard_clear()
        self.clipboard_append(csv_text(items, "\t" if self.master_tab.copy_format.get() == "TSV" else ","))
        self.status.set(f"Copied {len(items)} items as {self.master_tab.copy_format.get()} with Reference, Qty, Value, Footprint, MPN headers.")

    def help(self):
        messagebox.showinfo("BOM Consolidator help", "1. Load CSVs or add a manual request. Set each source name and board multiplier.\n\n"
                            "2. Double-click a source cell to edit its row. Include and Passive cells toggle directly. Paste supports TSV and CSV. "
                            "Each tab shows its own quantity-based Unit / Ext. prices, tab total, and per-board cost. "
                            "Board costs (1 / 5 / 10) compares cached estimates at those multipliers.\n\n"
                            "3. In Master BOM & Conflicts, select an issue and detail rows. Assign, skip, unify, or acknowledge. "
                            "Bulk actions can remember Value + Footprint, Value, or exact MPN rules. No stock assumptions are preloaded.\n\n"
                            "4. Review Raw, After Attrition, and Final quantities. Double-click a Master item to override. "
                            "Overrides reset when contributing rows, quantities, Passive flags, or global settings change.\n\n"
                            "5. Verify MPNs using the local cache (default TTL 24 hours), or force a Mouser refresh. "
                            "Checked not-found, stock/lifecycle, and package issues block export until fixed or acknowledged. "
                            "Unchecked parts remain exportable. Verification runs in the background.\n\n"
                            "6. Mouser quotes enforce MOQ and order multiples. Optimization uses real quoted price breaks, "
                            "or the 80% tier rule when prices are unavailable. Costs exclude shipping/tax and unpriced items.\n\n"
                            "Sessions embed source rows, acknowledgements, and overrides. Rules are a separate local file. "
                            "Ctrl+S saves, Ctrl+Shift+S saves as, Ctrl+O loads CSVs.", parent=self)

    def close(self):
        if self.maybe_save():
            self.verification_cancel.set()
            if self.verification_poll:
                self.after_cancel(self.verification_poll)
            self.destroy()


def main():
    app = BOMConsolidator()
    app.mainloop()


if __name__ == "__main__":
    main()

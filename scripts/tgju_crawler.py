#!/usr/bin/env python3
"""TGJU -> BahaBar JSON bridge.

The output deliberately matches the JSON shape already consumed by BahaBar's
BahaApiClient, so the current APK can be tested by pasting the raw GitHub URL
into Settings -> HTTPS API. No Android source change is required for this test.

Values exposed to BahaBar are normalized to TOMAN. TGJU's domestic tables are
published in IRR (rial), therefore they are divided by 10. Ounce and crypto
USD-only fallbacks are converted using the scraped USD/IRR rate.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from urllib.parse import urlsplit
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple
from urllib.parse import quote

from bs4 import BeautifulSoup

HOME_URL = "https://www.tgju.org/"
PARSIAN_URL = "https://www.tgju.org/" + quote("قیمت-سکه-پارسیان")
MAX_HTML_BYTES = 4_000_000
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36 "
    "BahaBar-TGJU-Bridge/1.0"
)

# API key -> TGJU row slug. All except the parsian variants are on the homepage.
MARKETS = {
    "gold": {
        "GOLD18K": ("geram18", "irr"),
        "GOLD24K": ("geram24", "irr"),
        "OUNCE": ("ons", "usd"),
        "MAZANEH": ("mesghal", "irr"),
        "SEKE_BAHAR": ("sekeb", "irr"),
        "SEKE_EMAMI": ("sekee", "irr"),
        "SEKE_NIM": ("nim", "irr"),
        "SEKE_ROB": ("rob", "irr"),
        "SEKE_1G": ("gerami", "irr"),
    },
    "currency": {
        "USD": ("price_dollar_rl", "irr"),
        "EUR": ("price_eur", "irr"),
        "GBP": ("price_gbp", "irr"),
        "AED": ("price_aed", "irr"),
        "TRY": ("price_try", "irr"),
    },
    "crypto": {
        "BTC": ("crypto-bitcoin", "crypto_irr"),
        "ETH": ("crypto-ethereum", "crypto_irr"),
        "USDT": ("crypto-tether", "crypto_irr"),
        "XRP": ("crypto-ripple", "crypto_irr"),
    },
}


# Additional BahaBar currencies actually present in the supplied TGJU HTML.
# IQD and AMD are quoted per ONE unit on TGJU but per 100 in BahaBar.
# TGJU's JPY table price already represents 100 JPY (confirmed by USD/JPY scale).
# USD_IST does not appear on the supplied page; never invent its value.
EXTRA_CURRENCIES = {
    "CNY": ("price_cny", 1.0),
    "CAD": ("price_cad", 1.0),
    "AUD": ("price_aud", 1.0),
    "RUB": ("price_rub", 1.0),
    "AFN": ("price_afn", 1.0),
    "CHF": ("price_chf", 1.0),
    "SAR": ("price_sar", 1.0),
    "OMR": ("price_omr", 1.0),
    "INR": ("price_inr", 1.0),
    "JPY100": ("price_jpy", 1.0),
    "IQD100": ("price_iqd", 100.0),
    "MYR": ("price_myr", 1.0),
    "GEL": ("price_gel", 1.0),
    "AZN": ("price_azn", 1.0),
    "AMD100": ("price_amd", 100.0),
    "THB": ("price_thb", 1.0),
}

PARSIAN_MARKETS = {
    "SEKE_PRS100": "0/100",
    "SEKE_PRS200": "0/200",
    "SEKE_PRS400": "0/400",
    "SEKE_PRS500": "0/500",
    "SEKE_PRS700": "0/700",
}

# Do not discard a valid 30-market feed because one optional TGJU row is absent.
# These five are the minimum needed to give BahaBar a coherent market snapshot;
# a wider coverage floor and cross-market ratios are checked separately.
CORE_KEYS = {"GOLD18K", "SEKE_EMAMI", "USD", "BTC", "USDT"}
TRACKED_DOMESTIC = {"USD", "EUR", "GOLD18K", "SEKE_EMAMI", "SEKE_NIM", "SEKE_ROB"}
MIN_MARKETS = 12
EXPECTED_KEYS = {key for group in MARKETS.values() for key in group} | set(EXTRA_CURRENCIES)

PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
IRAN_TIMEZONE = timezone(timedelta(hours=3, minutes=30))
JALALI_MONTHS = {
    "فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4, "مرداد": 5,
    "شهریور": 6, "مهر": 7, "آبان": 8, "آذر": 9, "دی": 10,
    "بهمن": 11, "اسفند": 12,
}


@dataclass(frozen=True)
class RawQuote:
    value: float
    source_value: float
    source_unit: str
    label: str = ""
    observed_label: str = ""
    app_unit_multiplier: float = 1.0


def normalize_digits(text: str) -> str:
    return text.translate(PERSIAN_DIGITS).translate(ARABIC_DIGITS)


def jalali_to_gregorian(year: int, month: int, day: int) -> date:
    """Convert a TGJU Persian market-day label without a network/calendar service."""
    if not 1 <= month <= 12 or not 1 <= day <= (31 if month <= 6 else 30):
        raise ValueError("Invalid Jalali date")
    jy = year + 1595
    days = -355668 + 365 * jy + (jy // 33) * 8 + ((jy % 33) + 3) // 4 + day
    days += (month - 1) * 31 if month <= 6 else 186 + (month - 7) * 30
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    leap = gy % 4 == 0 and (gy % 100 != 0 or gy % 400 == 0)
    month_days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    for gm, count in enumerate(month_days, 1):
        if days < count:
            return date(gy, gm, days + 1)
        days -= count
    raise ValueError("Invalid Jalali day")


def observed_trade_date(label: str, now_ms: int) -> Optional[date]:
    """TGJU often shows e.g. '۲۰ آبان', not a timestamp. Never label it now."""
    normalized = normalize_digits(label).replace("ي", "ی").replace("ك", "ک")
    match = re.search(r"(?<!\d)(\d{1,2})\s+(" + "|".join(JALALI_MONTHS) + r")(?=$|[\s،,])", normalized)
    if not match:
        return None
    day = int(match.group(1))
    month = JALALI_MONTHS[match.group(2)]
    today = datetime.fromtimestamp(now_ms / 1000, IRAN_TIMEZONE).date()
    # At Nowruz the label can still refer to the previous Jalali year.
    possible = []
    for year in (today.year - 623, today.year - 622, today.year - 621, today.year - 620):
        try:
            candidate = jalali_to_gregorian(year, month, day)
            if timedelta(days=0) <= today - candidate <= timedelta(days=370):
                possible.append(candidate)
        except ValueError:
            continue
    return max(possible) if possible else None


def observed_clock(label: str, now_ms: int) -> Optional[datetime]:
    """Time-only labels: most recent Tehran occurrence, not a verified trade."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", normalize_digits(label).strip())
    if not m:
        return None
    try:
        now = datetime.fromtimestamp(now_ms / 1000, IRAN_TIMEZONE)
        value = now.replace(hour=int(m[1]), minute=int(m[2]), second=int(m[3] or 0), microsecond=0)
        if value > now + timedelta(minutes=2):
            value -= timedelta(days=1)
        return value.astimezone(timezone.utc) if value <= now else None
    except ValueError:
        return None


def observation_flags(quotes: Dict[str, RawQuote], state: dict, now_ms: int) -> dict:
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    today = now.astimezone(IRAN_TIMEZONE).date()
    flags = {}
    for key, q in quotes.items():
        day = observed_trade_date(q.observed_label, now_ms)
        clock = observed_clock(q.observed_label, now_ms)
        change = state.get("last_changes", {}).get(key)
        if key == "BTC" and isinstance(change, list) and len(change) == 2 and isinstance(change[0], int) and now_ms - change[0] > 90 * 60_000:
            flags[key] = "frozen"
        elif (day and day < today) or (clock and now - clock > timedelta(minutes=30)):
            flags[key] = "old"
        elif clock:
            flags[key] = "clock_label"
        else:
            flags[key] = "day_only" if day else "sample_time_only"
    for key, q in quotes.items():
        if q.source_unit != "USD" or flags[key] in {"old", "frozen"}:
            continue
        usd_flag = flags.get("USD")
        if usd_flag in {"old", "frozen"}:
            flags[key] = "old"
        elif usd_flag != "clock_label" and flags[key] == "clock_label":
            flags[key] = "sample_time_only"
    return flags


def number(text: object) -> Optional[float]:
    if text is None:
        return None
    if isinstance(text, (int, float)):
        value = float(text)
        return value if math.isfinite(value) else None
    s = normalize_digits(str(text))
    s = s.replace("٬", "").replace(",", "").replace(" ", "")
    s = s.replace("٫", ".").replace("−", "-")
    # Keep only the first numeric token; this avoids percentages/timestamps.
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        value = float(m.group(0))
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def text_of(node) -> str:
    return " ".join(node.stripped_strings) if node else ""


def candidate_rows(soup: BeautifulSoup, slug: str):
    """A slug appears in multiple widgets AND tables; never treat data-price as current."""
    return [row for row in soup.select(f'[data-market-row="{slug}"]') if not hidden(row)]


def hidden(node) -> bool:
    """Skip inline-hidden historical/template rows, including hidden ancestors."""
    while node is not None and getattr(node, "name", None):
        attrs = node.attrs
        if ("hidden" in attrs or str(attrs.get("aria-hidden", "")).lower() == "true"
                or re.search(r"(?:^|;)\s*display\s*:\s*none\b", str(attrs.get("style", "")), re.I)
                or re.search(r"(?:^|;)\s*visibility\s*:\s*hidden\b", str(attrs.get("style", "")), re.I)
                or {"d-none", "display-none"}.intersection(attrs.get("class", []))):
            return True
        node = node.parent
    return False


def visible_cells(row):
    """Only directly rendered table cells represent TGJU's current quotation."""
    return [cell for cell in row.find_all("td", recursive=False) if not hidden(cell)] if row.name == "tr" else []


def quote_time(row, cells) -> str:
    node = next((item for item in row.select(".market-time") if not hidden(item)), None)
    if node is not None:
        return text_of(node)
    if len(cells) >= 5:
        return text_of(cells[4])
    return ""


def visible_quote(soup: BeautifulSoup, slug: str, *, crypto: bool = False) -> Optional[Tuple[float, str, str, str]]:
    """Read *visible* prices, with an explicit unit. Never read data-price.

    TGJU's data-price attribute is used by chart/transition code and can be the
    previous value. For example the Nov-12 snapshot shows 2,599,000 in that
    attribute for USD, while the visible market-price is 2,640,700 IRR.

    Crypto tables have TWO independent prices: IRR in .market-price-irr and
    USD in .market-price. Picking td[0] from the USD-only row is an error.
    """
    candidates = []
    for row in candidate_rows(soup, slug):
        cells = visible_cells(row)
        label = text_of(row.find("th")) or text_of(row.select_one(".summary-widget-title"))
        if crypto:
            if cells:
                irr_node = next((item for item in row.select("td.market-price-irr") if not hidden(item)), None)
                if irr_node is not None:
                    raw = number(text_of(irr_node))
                    if raw and raw > 0:
                        candidates.append((100, raw, "IRR", label, quote_time(row, cells)))
                        continue
                # Older TGJU tables may have unlabeled, enriched rows. Distinguish
                # these by empty data-price and the presence of >=6 columns, not
                # by arbitrary magnitude thresholds (which fail for cheap crypto).
                if len(cells) >= 6 and not str(row.get("data-price") or "").strip():
                    raw = number(text_of(cells[0]))
                    if raw and raw > 0:
                        candidates.append((90, raw, "IRR", label, quote_time(row, cells)))
                        continue
                usd_node = next((item for item in row.select('td[data-market-name="p"], td.market-price') if not hidden(item)), None)
                if usd_node is None and cells:
                    usd_node = cells[0]
                raw = number(text_of(usd_node)) if usd_node else None
                if raw and raw > 0:
                    candidates.append((10, raw, "USD", label, quote_time(row, cells)))
            continue

        if cells:
            # A table's .market-price is preferred; other tables put the
            # displayed current price in their first TD (often class="nf").
            node = next((item for item in row.select('td[data-market-name="p"], td.market-price') if not hidden(item)), None) or cells[0]
            raw = number(text_of(node))
            if raw and raw > 0:
                candidates.append((100, raw, "USD" if slug == "ons" else "IRR", label, quote_time(row, cells)))
        else:
            # Summary cards may be the only representation of a market.
            node = next((item for item in row.select('[data-market-name="p"], .summary-widget-price') if not hidden(item)), None)
            raw = number(text_of(node)) if node else None
            if raw and raw > 0:
                candidates.append((20, raw, "USD" if slug == "ons" else "IRR", label, ""))

    if not candidates:
        return None
    # Prefer the precise market table over summary cards, irrespective of DOM
    # order. Ambiguous rows at equal priority must agree within 2%.
    priority = max(x[0] for x in candidates)
    best = [x for x in candidates if x[0] == priority]
    if len({x[2] for x in best}) != 1:
        raise ValueError(f"Mixed price units in visible TGJU rows for {slug}")
    low, high = min(x[1] for x in best), max(x[1] for x in best)
    if high / low > 1.02:
        raise ValueError(f"Conflicting visible TGJU quotes for {slug}: {low} .. {high}")
    first = best[0]
    same_price = [x for x in best if x[1] == first[1]]
    # A duplicate table can carry a calendar label while another shows a
    # clock for exactly the same amount/unit. Never attach another amount's clock.
    def has_clock(candidate):
        return bool(re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", normalize_digits(candidate[4]).strip()))
    _, raw, unit, label, observed = next((x for x in same_price if has_clock(x)), first)
    return raw, unit, label, observed


def parse_domestic_irr(soup: BeautifulSoup, slug: str) -> Optional[Tuple[float, str]]:
    quote = visible_quote(soup, slug)
    if quote is None:
        return None
    value, unit, label, _ = quote
    if unit != "IRR":
        raise ValueError(f"{slug} must be IRR, got {unit}")
    return value, label


def parse_usd_value(soup: BeautifulSoup, slug: str) -> Optional[Tuple[float, str]]:
    quote = visible_quote(soup, slug)
    if quote is None:
        return None
    value, unit, label, _ = quote
    if unit != "USD":
        raise ValueError(f"{slug} must be USD, got {unit}")
    return value, label


def parse_crypto_irr(soup: BeautifulSoup, slug: str) -> Optional[Tuple[float, str]]:
    """Compatibility wrapper; main parser uses explicit currency tagging."""
    quote = visible_quote(soup, slug, crypto=True)
    return (quote[0], quote[2]) if quote else None


def parse_parsian_page(html: str) -> Dict[str, RawQuote]:
    soup = BeautifulSoup(html, "html.parser")
    result: Dict[str, RawQuote] = {}
    targets = {k: normalize_digits(v) for k, v in PARSIAN_MARKETS.items()}

    for row in soup.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        label = normalize_digits(text_of(cells[0])).replace("۰", "0")
        compact = re.sub(r"\s+", "", label)
        if "پارسیان" not in label:
            continue
        current = number(text_of(cells[1]))
        if not current or current <= 0:
            continue
        for api_key, target in targets.items():
            if target in compact and api_key not in result:
                result[api_key] = RawQuote(
                    value=current / 10.0,
                    source_value=current,
                    source_unit="IRR",
                    label=text_of(cells[0]),
                )
    return result


def parse_homepage(html: str, rejected: Optional[dict] = None) -> Dict[str, RawQuote]:
    """Strict by default; production isolates invalid rows with explicit diagnostics."""
    soup = BeautifulSoup(html, "html.parser")
    def parse(key, slug, mode, multiplier=1.0, usd_toman=None):
        try:
            parsed = visible_quote(soup, slug, crypto=mode == "crypto_irr")
            if parsed is None:
                raise ValueError("visible price missing")
            raw, unit, label, observed = parsed
            if mode in {"irr", "usd"} and unit != mode.upper():
                raise ValueError("unexpected source unit")
            if unit == "USD" and usd_toman is None:
                raise ValueError("USD conversion dependency missing")
            value = (raw / 10.0 if unit == "IRR" else raw * usd_toman) * multiplier
            if not math.isfinite(value) or value <= 0 or (key == "USD" and not 10_000 < value < 10_000_000):
                raise ValueError("invalid normalized price")
            return RawQuote(value, raw, unit, label, observed, multiplier)
        except ValueError as exc:
            if rejected is None:
                if str(exc) == "visible price missing" and key != "USD":
                    return None
                raise
            rejected[key] = str(exc)[:160]
            return None
    result = {}
    usd = parse("USD", "price_dollar_rl", "irr")
    if usd is not None:
        result["USD"] = usd
    for entries in MARKETS.values():
        for key, (slug, mode) in entries.items():
            if key == "USD":
                continue
            q = parse(key, slug, mode, usd_toman=usd.value if usd else None)
            if q is not None:
                result[key] = q
    for key, (slug, multiplier) in EXTRA_CURRENCIES.items():
        q = parse(key, slug, "irr", multiplier)
        if q is not None:
            result[key] = q
    return result


def quarantine_prices(quotes: Dict[str, RawQuote], rejected: dict) -> Dict[str, RawQuote]:
    """Isolate ambiguous pairs; never publish a derived USD quote without its rate."""
    bad = {}
    for key, q in quotes.items():
        if not all(math.isfinite(v) and v > 0 for v in (q.value, q.source_value, q.app_unit_multiplier)):
            bad[key] = "invalid normalized price"
            continue
        usd = quotes.get("USD")
        expected = (q.source_value / 10 if q.source_unit == "IRR" else q.source_value * usd.value if q.source_unit == "USD" and usd else 0) * q.app_unit_multiplier
        if abs(expected - q.value) > max(.01, expected * 1e-10):
            bad[key] = "unit normalization mismatch or conversion dependency missing"
    pairs = (("USDT", "USD", .5, 1.5), ("SEKE_EMAMI", "GOLD18K", 5, 40),
             ("BTC", "USD", 1000, 1000000), ("GOLD24K", "GOLD18K", 1.15, 1.5),
             ("OUNCE", "USD", 100, 20000))
    for a, b, low, high in pairs:
        if a in quotes and b in quotes and a not in bad and b not in bad:
            if not low <= quotes[a].value / quotes[b].value <= high:
                # No independent reference identifies which side is wrong.
                bad[a] = bad[b] = f"conflicting {a}/{b} ratio"
    if "USD" not in quotes or "USD" in bad:
        for key, q in quotes.items():
            if q.source_unit == "USD":
                bad[key] = "USD conversion dependency rejected"
    rejected.update(bad)
    return {k: q for k, q in quotes.items() if k not in bad}


def validate_prices(quotes: Dict[str, RawQuote], *, allow_partial: bool = False) -> None:
    """Reject silent unit mistakes and incomplete anti-bot/partially loaded pages."""
    missing = CORE_KEYS - quotes.keys()
    if missing and not allow_partial:
        raise ValueError(f"Missing core markets: {', '.join(sorted(missing))}")
    minimum = 1 if allow_partial else MIN_MARKETS
    if len(quotes) < minimum:
        raise ValueError(f"Only {len(quotes)} markets; expected at least {minimum}")
    values = {key: quote.value for key, quote in quotes.items()}
    if any(not math.isfinite(value) or value <= 0 for value in values.values()):
        raise ValueError("Non-positive or non-finite TGJU quotation")
    usd = values.get("USD")
    if usd is not None and not 10_000 < usd < 10_000_000:
        raise ValueError("USD is outside the safe Toman unit range")
    ratios = (
        ("USDT", "USD", 0.5, 1.5),
        ("SEKE_EMAMI", "GOLD18K", 5, 40),
        ("BTC", "USD", 1_000, 1_000_000),
        ("GOLD24K", "GOLD18K", 1.15, 1.5),
        ("OUNCE", "USD", 100, 20_000),
    )
    for left, right, low, high in ratios:
        if left in values and right in values and not low <= values[left] / values[right] <= high:
            raise ValueError(f"Unreliable {left}/{right} ratio; possible price/unit extraction error")



def load_state(path: Optional[Path]) -> dict:
    if not path or not path.exists():
        return {"version": 1, "samples": {}}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, dict) or not isinstance(obj.get("samples"), dict):
            raise ValueError("bad state")
        return obj
    except Exception:
        return {"version": 1, "samples": {}}


def update_state(state: dict, quotes: Dict[str, RawQuote], now_ms: int) -> dict:
    cutoff = now_ms - 60 * 60 * 1000
    change_cutoff = now_ms - 14 * 24 * 60 * 60 * 1000
    # Validate every key, including temporarily absent markets. Corrupt state
    # must not abort publication of otherwise valid prices.
    raw_samples = state.get("samples")
    samples = {}
    if isinstance(raw_samples, dict):
        for key, series in raw_samples.items():
            if key not in EXPECTED_KEYS | set(PARSIAN_MARKETS) or not isinstance(series, list):
                continue
            kept = {}
            for item in series:
                try:
                    if not isinstance(item, (list, tuple)) or len(item) != 2:
                        continue
                    ts, val = int(item[0]), float(item[1])
                    if cutoff <= ts <= now_ms and math.isfinite(val) and val > 0:
                        kept[ts] = val
                except (TypeError, ValueError, OverflowError):
                    continue
            if kept:
                samples[key] = [[ts, kept[ts]] for ts in sorted(kept)[-20:]]
    last_changes = {}
    raw_changes = state.get("last_changes")
    if isinstance(raw_changes, dict):
        for key, change in raw_changes.items():
            if key not in EXPECTED_KEYS | set(PARSIAN_MARKETS):
                continue
            if (isinstance(change, list) and len(change) == 2 and type(change[0]) is int
                    and change_cutoff <= change[0] <= now_ms and type(change[1]) in (int, float)
                    and math.isfinite(change[1]) and change[1] > 0):
                last_changes[key] = change
    for key, quote in quotes.items():
        previous = last_changes.get(key)
        if previous is None or previous[1] != quote.value:
            last_changes[key] = [now_ms, quote.value]
        kept = samples.setdefault(key, [])
        if kept and kept[-1][0] == now_ms:
            kept[-1] = [now_ms, quote.value]
        elif not kept or now_ms - kept[-1][0] >= 30_000 or kept[-1][1] != quote.value:
            kept.append([now_ms, quote.value])
        samples[key] = kept[-20:]
    state["samples"] = samples
    # Preserve change evidence across temporary missing rows, within a bounded TTL.
    state["last_changes"] = last_changes
    state["updated_at"] = datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat()
    return state


def rolling_range(state: dict, key: str, current: float) -> Tuple[float, float]:
    vals = []
    for item in state.get("samples", {}).get(key, []):
        try:
            v = float(item[1])
            if math.isfinite(v) and v > 0:
                vals.append(v)
        except Exception:
            pass
    vals.append(current)
    return min(vals), max(vals)


def build_payload(quotes: Dict[str, RawQuote], state: dict, now_ms: int, *, allow_partial: bool = False) -> dict:
    validate_prices(quotes, allow_partial=allow_partial)
    api_group_for_key = {}
    for group, entries in MARKETS.items():
        for key in entries:
            api_group_for_key[key] = group
    for key in PARSIAN_MARKETS:
        api_group_for_key[key] = "gold"
    for key in EXTRA_CURRENCIES:
        api_group_for_key[key] = "currency"

    data = {"date": datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(),
            "gold": {}, "currency": {}, "crypto": {}}

    flags = observation_flags(quotes, state, now_ms)
    for key, q in sorted(quotes.items()):
        group = api_group_for_key.get(key)
        if not group:
            continue
        low, high = rolling_range(state, key, q.value)
        observed = observed_trade_date(q.observed_label, now_ms)
        clock = observed_clock(q.observed_label, now_ms)
        # A converted price cannot be newer than either of its inputs.
        if q.source_unit == "USD":
            usd = quotes.get("USD")
            usd_clock = observed_clock(usd.observed_label, now_ms) if usd else None
            clock = min(clock, usd_clock) if clock and usd_clock else None
        change_record = state.get("last_changes", {}).get(key)
        change_at = (datetime.fromtimestamp(change_record[0] / 1000, timezone.utc).isoformat()
                     if isinstance(change_record, list) and len(change_record) == 2 and
                     isinstance(change_record[0], int) else None)
        data[group][key] = {
            "current": round(q.value, 8),
            "min": {"1hour": round(low, 8)},
            "max": {"1hour": round(high, 8)},
            "source": {
                "provider": "tgju.org",
                "raw_value": round(q.source_value, 8),
                "raw_unit": q.source_unit,
                "label": q.label,
                "observed_label": q.observed_label or None,
                "observed_on": observed.isoformat() if observed else None,
                "observed_at": clock.isoformat() if clock else None,
                "observation_quality": flags[key],
                "last_price_change_at": change_at,
                "price_basis": "visible_market_price",
                "app_unit_multiplier": q.app_unit_multiplier,
            },
        }

    found = {k for group in ("gold", "currency", "crypto") for k in data[group]}
    missing_core = sorted(CORE_KEYS - found)
    if missing_core and not allow_partial:
        raise ValueError("Missing core markets: " + ", ".join(missing_core))

    return {
        "ok": True,
        "schema": "bahabar-market-v1",
        "generated_at": data["date"],
        "source": {
            "name": "TGJU",
            "url": HOME_URL,
            "attribution": "Prices scraped from public TGJU pages",
            "extractor_version": 8,
            "price_basis": "visible_market_price",
            "unit": "TOMAN",
            "sampled_at": data["date"],
            # Fetch time is NOT the TGJU trade time. Rows often have only a
            # Jalali day label, especially when the market is closed.
            "market_time_verified": False,
            "missing_markets": sorted(EXPECTED_KEYS - found),
            "observation_quality": "degraded" if missing_core or TRACKED_DOMESTIC - found or any(x in {"old", "frozen"} for x in flags.values()) or len(found) < MIN_MARKETS else "sampled",
            "missing_core_markets": missing_core,
            "missing_domestic_markets": sorted(TRACKED_DOMESTIC - found),
            "old_markets": sorted(k for k, v in flags.items() if v == "old"),
            "frozen_markets": sorted(k for k, v in flags.items() if v == "frozen"),
        },
        "market_count": len(found),
        "data": data,
    }


def validate_live_observations(quotes: Dict[str, RawQuote], state: dict, now_ms: int) -> None:
    """Fail closed if the web page is old despite a new HTTP response."""
    today = datetime.fromtimestamp(now_ms / 1000, IRAN_TIMEZONE).date()
    dated = {key: observed_trade_date(quotes[key].observed_label, now_ms)
             for key in CORE_KEYS if key in quotes}
    old = {key: value for key, value in dated.items()
           if value is not None and (today - value).days > 3}
    if old:
        raise ValueError("TGJU visible market rows are outdated: " +
                         ", ".join(f"{key} ({value})" for key, value in sorted(old.items())))

    # Crypto trades 24/7. Exactly the same BTC quote across 90 minutes of
    # independent GitHub crawls is suspicious; do not publish it as live.
    btc_change = state.get("last_changes", {}).get("BTC")
    if isinstance(btc_change, list) and len(btc_change) == 2 and isinstance(btc_change[0], int):
        if now_ms - btc_change[0] > 90 * 60_000:
            raise ValueError("TGJU Bitcoin quote has not changed for 90 minutes; refusing a fake-fresh snapshot")


def allowed_final_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and parsed.hostname in {"www.tgju.org", "tgju.org"} and not parsed.username and not parsed.password
    except ValueError:
        return False


def fetch_html(url: str, timeout: int = 25) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.7,en;q=0.6",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "DNT": "1",
    }
    errors = []

    def expected_page(body: str) -> bool:
        return len(body) > 10_000 and (url != HOME_URL or ("data-market-row" in body and "price_dollar_rl" in body))

    # Fast/normal path.
    try:
        import requests
        with requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, stream=True) as r:
            size = 0
            chunks = []
            if r.status_code == 200 and allowed_final_url(r.url):
                for chunk in r.iter_content(chunk_size=64 * 1024):
                    size += len(chunk)
                    if size > MAX_HTML_BYTES:
                        raise ValueError(f"TGJU HTML too large: {size} bytes")
                    chunks.append(chunk)
                body = b"".join(chunks).decode(r.encoding or "utf-8", errors="replace")
                if expected_page(body):
                    return body
            errors.append(f"requests HTTP {r.status_code}, {size} bytes, URL={r.url}")
    except Exception as exc:
        errors.append(f"requests: {exc}")

    # Browser-TLS fallback for anti-bot/CDN differences seen from datacenter IPs.
    try:
        from curl_cffi import requests as cffi_requests
        for attempt in range(3):
            try:
                r = cffi_requests.get(
                    url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=True,
                    impersonate="chrome",
                )
                if r.status_code == 200 and allowed_final_url(r.url) and len(r.content) <= MAX_HTML_BYTES and expected_page(r.text):
                    return r.text
                errors.append(f"curl_cffi HTTP {r.status_code}, {len(r.content)} bytes")
            except Exception as exc:
                errors.append(f"curl_cffi attempt {attempt + 1}: {exc}")
            time.sleep(2 ** attempt)
    except Exception as exc:
        errors.append(f"curl_cffi import/use: {exc}")

    raise RuntimeError(f"Failed to fetch {url}: " + " | ".join(errors))


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, default=Path("build/latest.json"))
    ap.add_argument("--health", type=Path, default=Path("build/health.json"))
    ap.add_argument("--state-in", type=Path)
    ap.add_argument("--state-out", type=Path, default=Path("build/history.json"))
    ap.add_argument("--home-fixture", type=Path, help="Parse a saved TGJU homepage instead of the network")
    ap.add_argument("--parsian-fixture", type=Path, help="Optional saved Parsian page")
    ap.add_argument("--skip-parsian", action="store_true")
    args = ap.parse_args()
    if args.parsian_fixture and not args.home_fixture:
        ap.error("--parsian-fixture requires --home-fixture (no mixed network/fixture mode)")

    now_ms = int(time.time() * 1000)
    started = time.monotonic()
    timings = {"crawler_started_at": datetime.now(timezone.utc).isoformat()}
    try:
        pipeline_file = Path("/tmp/baha-pipeline-start.json")
        if pipeline_file.exists() and not args.home_fixture:
            timings.update(json.loads(pipeline_file.read_text()))
    except (OSError, ValueError):
        pass

    try:
        stage_start = time.monotonic()
        if args.home_fixture:
            home_html = args.home_fixture.read_text(encoding="utf-8", errors="ignore")
        else:
            home_html = fetch_html(HOME_URL)

        timings["home_download_ms"] = round((time.monotonic() - stage_start)*1000)
        stage_start = time.monotonic()
        rejected = {}
        quotes = parse_homepage(home_html, rejected)
        timings["home_parse_ms"] = round((time.monotonic() - stage_start)*1000)
        stage_start = time.monotonic()
        parsian_error = None
        if not args.skip_parsian:
            try:
                if args.parsian_fixture:
                    parsian_html = args.parsian_fixture.read_text(encoding="utf-8", errors="ignore")
                elif args.home_fixture:
                    # Offline fixture mode: don't unexpectedly access network.
                    parsian_html = ""
                else:
                    parsian_html = fetch_html(PARSIAN_URL)
                if parsian_html:
                    quotes.update(parse_parsian_page(parsian_html))
            except Exception as exc:
                # Parsian coins are useful but not allowed to take down the primary feed.
                parsian_error = str(exc)

        timings["optional_source_ms"] = round((time.monotonic() - stage_start)*1000)
        stage_start = time.monotonic()
        now_ms = int(time.time() * 1000)  # snapshot generation; per-row clock remains independent
        quotes = quarantine_prices(quotes, rejected)
        state = update_state(load_state(args.state_in), quotes, now_ms)
        # Publish a structurally valid partial-fresh snapshot with per-row age evidence.
        # A frozen BTC row must not stop fresh domestic prices being published.
        # The validator rejects wrong units; Android excludes stale rows from live coverage.
        payload = build_payload(quotes, state, now_ms, allow_partial=True)
        timings["state_and_build_ms"] = round((time.monotonic() - stage_start)*1000)
        timings["generated_at"] = payload["generated_at"]
        payload["pipeline"] = timings
        payload["source"]["input_mode"] = "fixture" if args.home_fixture or args.parsian_fixture else "network"
        payload["source"]["rejected_markets"] = rejected
        write_json(args.output, payload)
        write_json(args.state_out, state)

        health = {
            "ok": True,
            "generated_at": payload["generated_at"],
            "duration_ms": int((time.monotonic() - started) * 1000),
            "pipeline": timings,
            "market_count": payload["market_count"],
            "expected_market_count": len(EXPECTED_KEYS),
            "parsian_error": parsian_error,
            "input_mode": "fixture" if args.home_fixture or args.parsian_fixture else "network",
            "source": HOME_URL,
            "extractor_version": 8,
            "price_basis": "visible_market_price",
            "market_time_verified": False,
            "missing_markets": payload["source"]["missing_markets"],
            "rejected_markets": rejected,
            "observation_quality": payload["source"]["observation_quality"],
            "old_markets": payload["source"]["old_markets"],
            "frozen_markets": payload["source"]["frozen_markets"],
        }
        write_json(args.health, health)

        data = payload["data"]
        print(f"OK: {payload['market_count']} markets")
        usd_item = data["currency"].get("USD")
        print(f"USD: {usd_item['current']:,.0f} toman" if usd_item else "USD: missing")
        for group, key in (("gold", "GOLD18K"), ("gold", "SEKE_EMAMI"), ("crypto", "BTC")):
            item = data[group].get(key)
            print(f"{key}: {item['current']:,.0f} toman" if item else f"{key}: missing")
        if parsian_error:
            print(f"WARNING: Parsian page unavailable: {parsian_error}", file=sys.stderr)
        return 0
    except Exception as exc:
        write_json(args.health, {
            "ok": False,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": str(exc),
            "source": HOME_URL,
        })
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

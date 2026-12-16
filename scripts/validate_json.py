#!/usr/bin/env python3
"""Fail closed before publishing a TGJU snapshot with wrong units/old extraction."""
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if not __debug__:
    raise SystemExit("Validation requires Python assertions enabled; do not use -O")

p = Path(sys.argv[1] if len(sys.argv) > 1 else "build/latest.json")
obj = json.loads(p.read_text(encoding="utf-8"))
assert obj.get("ok") is True
assert obj.get("schema") == "bahabar-market-v1"
source = obj["source"]
assert source.get("name") == "TGJU"
assert source.get("extractor_version", 0) >= 4, "Old TGJU extractor does not track market-day freshness"
assert source.get("price_basis") == "visible_market_price"
assert source.get("unit") == "TOMAN"
assert source.get("market_time_verified") is False, "Crawl timestamp is not a confirmed trade timestamp"
assert datetime.fromisoformat(obj["generated_at"].replace("Z", "+00:00")).tzinfo is not None
generated = datetime.fromisoformat(obj["generated_at"].replace("Z", "+00:00"))

data = obj["data"]
required = {"gold": ["GOLD18K", "SEKE_EMAMI"], "currency": ["USD"], "crypto": ["BTC", "USDT"]}
keys = [key for group in ("gold", "currency", "crypto") for key in data[group]]
found = set(keys)
assert len(keys) == len(found), "Duplicate market key across groups"
assert len(found) == obj["market_count"], (len(found), obj["market_count"])
missing_core = {key for group, keys in required.items() for key in keys if key not in data[group]}
assert set(source.get("missing_core_markets", [])) == missing_core
assert len(found) >= (1 if source.get("extractor_version", 0) >= 8 else 12), f"Empty feed: {len(found)} markets"
missing_domestic = {"USD", "EUR", "GOLD18K", "SEKE_EMAMI", "SEKE_NIM", "SEKE_ROB"} - found
if source.get("extractor_version", 0) >= 8:
    assert set(source.get("missing_domestic_markets", [])) == missing_domestic
if "USD" in data["currency"]:
    assert type(data["currency"]["USD"]["current"]) in (int, float), ("USD", "non-numeric price")
usd = float(data["currency"]["USD"]["current"]) if "USD" in data["currency"] else None
assert usd is None or 10_000 < usd < 10_000_000, usd

for group in ("gold", "currency", "crypto"):
    for key, item in data[group].items():
        assert type(item["current"]) in (int, float), (key, "non-numeric price")
        assert type(item["min"]["1hour"]) in (int, float) and type(item["max"]["1hour"]) in (int, float), (key, "non-numeric range")
        current = float(item["current"])
        low = float(item["min"]["1hour"])
        high = float(item["max"]["1hour"])
        assert all(math.isfinite(x) and x > 0 for x in (current, low, high)), key
        assert low <= current <= high, (key, low, current, high)
        raw = item["source"]
        assert raw["provider"] == "tgju.org"
        assert raw["price_basis"] == "visible_market_price", key
        observed = raw.get("observed_on")
        if observed:
            day = datetime.fromisoformat(observed).date()
            assert day <= (generated + timedelta(days=1)).date(), (key, observed, "future market day")
        assert raw["raw_unit"] in {"IRR", "USD"}
        raw_num = float(raw["raw_value"])
        assert math.isfinite(raw_num) and raw_num > 0
        # Compare ALL assets, including optional currencies with app conventions
        # per 100 units, against the untouched source value.
        multiplier = float(raw.get("app_unit_multiplier", 1.0))
        assert math.isfinite(multiplier) and multiplier > 0
        assert raw["raw_unit"] != "USD" or usd is not None, (key, "missing conversion rate")
        expected = (raw_num / 10 if raw["raw_unit"] == "IRR" else raw_num * usd) * multiplier
        assert abs(expected - current) <= max(0.01, expected * 1e-10), (key, raw_num, expected, current)
        if group == "currency" or key in {"GOLD18K", "GOLD24K", "MAZANEH", "SEKE_BAHAR", "SEKE_EMAMI", "SEKE_NIM", "SEKE_ROB", "SEKE_1G"}:
            assert raw["raw_unit"] == "IRR", key
        if key == "OUNCE":
            assert raw["raw_unit"] == "USD", key


ratio = lambda a, b: float(a) / float(b)
if usd is not None and "USDT" in data["crypto"]:
    assert 0.5 <= ratio(data["crypto"]["USDT"]["current"], usd) <= 1.5
if "GOLD24K" in data["gold"] and "GOLD18K" in data["gold"]:
    assert 1.15 <= ratio(data["gold"]["GOLD24K"]["current"], data["gold"]["GOLD18K"]["current"]) <= 1.50
if "SEKE_EMAMI" in data["gold"] and "GOLD18K" in data["gold"]:
    assert 5 <= ratio(data["gold"]["SEKE_EMAMI"]["current"], data["gold"]["GOLD18K"]["current"]) <= 40
if usd is not None and "OUNCE" in data["gold"]:
    assert 100 <= ratio(data["gold"]["OUNCE"]["current"], usd) <= 20_000
if usd is not None and "BTC" in data["crypto"]:
    assert 1_000 <= ratio(data["crypto"]["BTC"]["current"], usd) <= 1_000_000
if "--require-live" in sys.argv:
    assert source.get("input_mode") == "network", "Fixture snapshots or unknown input mode must never be published as live"
    assert -timedelta(minutes=2) <= datetime.now(timezone.utc) - generated <= timedelta(minutes=30), "Snapshot generation time is stale or in the future"
    # Old/frozen observations are explicitly marked, never treated as new trades.
    # Allow v5 snapshots to publish valid unaffected symbols, rather than freeze all markets.
    iran_today = generated.astimezone(timezone(timedelta(hours=3, minutes=30))).date()
    flagged_old, flagged_frozen = set(), set()
    for group in ("gold", "currency", "crypto"):
        for key, item in data[group].items():
            raw = item["source"]
            quality = raw.get("observation_quality")
            assert quality in {"old", "frozen", "clock_label", "day_only", "sample_time_only"}, (key, quality)
            day = raw.get("observed_on")
            clock = raw.get("observed_at")
            if day and datetime.fromisoformat(day).date() < iran_today:
                assert quality in {"old", "frozen"}, (key, "stale day not flagged")
            if clock:
                dt = datetime.fromisoformat(clock.replace("Z", "+00:00"))
                assert dt.tzinfo is not None and dt <= generated
                if generated - dt > timedelta(minutes=30):
                    assert quality in {"old", "frozen"}, (key, "stale clock not flagged")
            if quality == "old": flagged_old.add(key)
            if quality == "frozen": flagged_frozen.add(key)
    assert set(source.get("old_markets", [])) == flagged_old
    assert set(source.get("frozen_markets", [])) == flagged_frozen
    btc_last_change = data["crypto"].get("BTC", {}).get("source", {}).get("last_price_change_at")
    if btc_last_change:
        btc_change_at = datetime.fromisoformat(btc_last_change.replace("Z", "+00:00"))
        assert btc_change_at <= generated
        if generated - btc_change_at > timedelta(minutes=90):
            assert "BTC" in flagged_frozen, "Unflagged frozen BTC"
    assert source.get("observation_quality") == ("degraded" if missing_core or flagged_old or flagged_frozen or (source.get("extractor_version", 0) >= 8 and (missing_domestic or len(found) < 12)) else "sampled")
print(f"VALIDATED: {len(found)} TGJU markets; visible prices, units, provenance and cross-ratios OK")

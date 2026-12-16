import sys
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import tgju_crawler as crawler


def test_persian_market_day_is_not_mistaken_for_scrape_time():
    timestamp = int(datetime(2026, 11, 29, tzinfo=timezone.utc).timestamp() * 1000)
    assert crawler.jalali_to_gregorian(1405, 9, 8).isoformat() == "2026-11-29"
    assert crawler.observed_trade_date("۲۰ آبان", timestamp).isoformat() == "2026-11-11"
    assert crawler.observed_trade_date("۸ آذر", timestamp).isoformat() == "2026-11-29"
    assert crawler.observed_trade_date("12:10", timestamp) is None


def test_reject_outdated_market_row_even_with_fresh_scrape_timestamp():
    import pytest
    timestamp = int(datetime(2026, 11, 29, tzinfo=timezone.utc).timestamp() * 1000)
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    quotes = crawler.parse_homepage(home)
    state = crawler.update_state({"samples": {}}, quotes, timestamp)
    with pytest.raises(ValueError, match="outdated"):
        crawler.validate_live_observations(quotes, state, timestamp)


def test_frozen_bitcoin_quote_is_not_republished_as_live():
    import pytest
    timestamp = int(datetime(2026, 11, 29, tzinfo=timezone.utc).timestamp() * 1000)
    q = {"BTC": crawler.RawQuote(10_000_000, 100_000_000, "IRR")}
    state = crawler.update_state({"samples": {}}, q, timestamp - 91 * 60_000)
    state = crawler.update_state(state, q, timestamp)
    with pytest.raises(ValueError, match="Bitcoin quote"):
        crawler.validate_live_observations(q, state, timestamp)


def test_fixture_parsing():
    home = (ROOT / "tests/fixtures/home-mini.html").read_text(encoding="utf-8")
    parsian = (ROOT / "tests/fixtures/parsian-mini.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    q.update(crawler.parse_parsian_page(parsian))
    assert q["USD"].value == 221_060
    assert q["GOLD18K"].value == 23_518_800
    assert q["SEKE_EMAMI"].value == 234_010_000
    assert q["BTC"].value == 16_894_505_300
    assert q["ETH"].value == 523_990_140
    assert q["USDT"].value == 219_670
    assert q["SEKE_PRS100"].value == 2_105_000
    assert len(q) == 23


def test_payload_matches_bahabar_shape():
    home = (ROOT / "tests/fixtures/home-mini.html").read_text(encoding="utf-8")
    parsian = (ROOT / "tests/fixtures/parsian-mini.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    q.update(crawler.parse_parsian_page(parsian))
    state = crawler.update_state({"version": 1, "samples": {}}, q, 1_800_000_000_000)
    payload = crawler.build_payload(q, state, 1_800_000_000_000)
    assert payload["data"]["gold"]["GOLD18K"]["current"] == 23_518_800
    assert payload["data"]["currency"]["USD"]["current"] == 221_060
    assert payload["data"]["crypto"]["BTC"]["current"] == 16_894_505_300
    assert payload["market_count"] == 23


# Regression of the exact market cells extracted from the browser-saved TGJU
# page supplied on 2026-11-12. The data-price attributes are demonstrably old.
def test_real_20261112_snapshot_prefers_displayed_price():
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    quotes = crawler.parse_homepage(home)
    assert len(quotes) == 34
    assert quotes["GOLD18K"].value == 25_178_700
    assert quotes["GOLD24K"].value == 33_571_200
    assert quotes["USD"].value == 264_070
    assert quotes["EUR"].value == 293_630
    assert quotes["SEKE_EMAMI"].value == 254_365_000
    assert quotes["SEKE_BAHAR"].value == 247_275_000
    assert quotes["OUNCE"].source_value == 3_986.62
    assert quotes["OUNCE"].value == 3_986.62 * 264_070
    assert quotes["BTC"].value == 19_712_096_400
    assert quotes["ETH"].value == 549_322_320
    assert quotes["USDT"].value == 264_479
    assert quotes["XRP"].value == 280_350
    assert quotes["USD"].observed_label == "۲۰ آبان"
    assert quotes["RUB"].value == 3_197  # The HTML also contains 3,122 in a commented old-day table.
    assert quotes["IQD100"].value == 16_840
    assert quotes["AMD100"].value == 73_300
    assert quotes["JPY100"].value == 165_478
    assert quotes["GOLD18K"].source_value != 249_310_000
    assert quotes["USD"].source_value != 2_599_000


def test_no_data_price_fallback_that_can_publish_old_values():
    html = '<tr data-market-row="price_dollar_rl" data-price="2599000"><th>دلار</th></tr>'
    soup = crawler.BeautifulSoup(html, "html.parser")
    assert crawler.visible_quote(soup, "price_dollar_rl") is None


def test_visible_table_beats_old_attribute_and_summary():
    html = """<div data-market-row="geram18"><div class="summary-widget-price">235,000,000</div></div>
    <tr data-market-row="geram18" data-price="249,310,000"><th>طلا ۱۸</th>
    <td class="nf">251,787,000</td><td>(0%) 0</td><td>249,328,000</td>
    <td>252,678,000</td><td>۲۰ آبان</td></tr>"""
    q = crawler.visible_quote(crawler.BeautifulSoup(html, "html.parser"), "geram18")
    assert q == (251_787_000, "IRR", "طلا ۱۸", "۲۰ آبان")


def test_crypto_usd_only_fallback_is_explicitly_converted():
    html = """<tr data-market-row="price_dollar_rl"><th>دلار</th><td>2,640,700</td></tr>
    <tr data-market-row="crypto-bitcoin" data-price="73500"><th>بیت کوین</th>
    <td class="market-price">74531.52</td><td>0%</td></tr>"""
    quotes = crawler.parse_homepage(html)
    assert quotes["BTC"].source_unit == "USD"
    assert quotes["BTC"].value == 74531.52 * 264_070


def test_refuse_two_inconsistent_visible_market_prices():
    html = """<tr data-market-row="price_dollar_rl"><th>دلار</th><td>2,640,700</td></tr>
    <tr data-market-row="price_dollar_rl"><th>دلار</th><td>3,640,700</td></tr>"""
    import pytest
    with pytest.raises(ValueError, match="Conflicting visible"):
        crawler.parse_homepage(html)


def test_provenance_marks_visible_price_basis():
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    state = crawler.update_state({"version": 1, "samples": {}}, q, 1_800_000_000_000)
    payload = crawler.build_payload(q, state, 1_800_000_000_000)
    assert payload["source"]["extractor_version"] == 8
    assert payload["source"]["unit"] == "TOMAN"
    assert payload["source"]["market_time_verified"] is False
    assert payload["data"]["currency"]["USD"]["source"]["observed_label"] == "۲۰ آبان"


def test_hidden_market_rows_are_not_used_as_fresh_prices():
    soup = crawler.BeautifulSoup('''
      <table style="display:none"><tr data-market-row="price_dollar_rl"><td>9,999,999</td></tr></table>
      <tr data-market-row="price_dollar_rl" hidden><td>9,999,998</td></tr>
      <tr data-market-row="price_dollar_rl"><td style="display:none">9,999,997</td>
        <td class="market-price">2,640,700</td></tr>
    ''', "html.parser")
    assert crawler.visible_quote(soup, "price_dollar_rl")[0] == 2_640_700


def test_partial_feed_keeps_core_markets_but_fails_on_wrong_units():
    html = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    quotes = crawler.parse_homepage(html)
    # A missing optional quote should not kill an otherwise useful feed.
    quotes.pop("AUD")
    crawler.validate_prices(quotes)
    assert "AUD" in crawler.EXPECTED_KEYS - quotes.keys()
    # A unit error in a core asset must never be published even when optional
    # markets remain available.
    from dataclasses import replace
    quotes["USDT"] = replace(quotes["USDT"], value=quotes["USDT"].value * 10)
    import pytest
    with pytest.raises(ValueError, match="USDT/USD"):
        crawler.build_payload(quotes, {"samples": {}}, 1_800_000_000_000)


def test_redirect_host_validation():
    assert crawler.allowed_final_url("https://www.tgju.org/")
    assert crawler.allowed_final_url("https://tgju.org/")
    assert not crawler.allowed_final_url("https://tgju.org.example.com/")
    assert not crawler.allowed_final_url("http://tgju.org/")
    assert not crawler.allowed_final_url("https://user:secret@tgju.org/")


def test_rolling_history_rejects_future_samples():
    home = (ROOT / "tests/fixtures/home-mini.html").read_text(encoding="utf-8")
    quotes = crawler.parse_homepage(home)
    now = 1_800_000_000_000
    state = crawler.update_state({"version": 1, "samples": {"USD": [[now + 9_000_000, 1e12]]}}, quotes, now)
    assert all(ts <= now for ts, _ in state["samples"]["USD"])
    assert crawler.rolling_range(state, "USD", quotes["USD"].value)[1] < 1e12


def test_partial_freshness_flags_and_clock():
    now = int(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc).timestamp()*1000)
    clock = crawler.observed_clock("۰۱:۱۷:۱۸", now)
    assert clock is not None and clock < datetime.fromtimestamp(now/1000, timezone.utc)
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    state = crawler.update_state({"samples": {}}, q, now-91*60_000)
    state = crawler.update_state(state, q, now)
    result = crawler.build_payload(q, state, now)
    assert result["source"]["observation_quality"] == "degraded"
    assert "BTC" in result["source"]["frozen_markets"]
    assert result["data"]["crypto"]["BTC"]["source"]["observed_at"] is not None
    assert result["data"]["currency"]["USD"]["current"] == 264070


def test_missing_btc_allows_explicit_partial_publication():
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    q.pop("BTC")
    now = int(datetime(2026, 11, 12, tzinfo=timezone.utc).timestamp()*1000)
    payload = crawler.build_payload(q, crawler.update_state({"samples":{}}, q, now), now, allow_partial=True)
    assert payload["source"]["missing_core_markets"] == ["BTC"]
    assert payload["source"]["observation_quality"] == "degraded"
    assert "BTC" not in payload["data"]["crypto"]


def test_conflicting_row_does_not_block_independent_markets():
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    rejected = {}
    q = crawler.parse_homepage(home + '<tr data-market-row="price_dollar_rl"><th>دلار</th><td>3,640,700</td></tr>', rejected)
    assert "USD" not in q and "USD" in rejected
    assert "OUNCE" not in q and "OUNCE" in rejected
    assert q["GOLD18K"].value == 25178700
    now = int(datetime(2026, 11, 12, tzinfo=timezone.utc).timestamp()*1000)
    result = crawler.build_payload(q, crawler.update_state({"samples":{}},q,now),now,allow_partial=True)
    assert "USD" in result["source"]["missing_core_markets"]


def test_derived_usd_price_cannot_inherit_missing_base_clock():
    now = int(datetime(2026,11,12,0,0,tzinfo=timezone.utc).timestamp()*1000)
    q = {"USD": crawler.RawQuote(264070,2640700,"IRR", "USD", ""), "OUNCE": crawler.RawQuote(1000000000,3786.87,"USD","gold","03:29:00")}
    assert crawler.observation_flags(q,{},now)["OUNCE"] == "sample_time_only"


def test_same_amount_duplicate_prefers_explicit_clock_without_borrowing_other_amount():
    from bs4 import BeautifulSoup
    row = lambda amount, stamp: f'<tr data-market-row="price_dollar_rl"><td class="market-price">{amount}</td><td>0</td><td>0</td><td>0</td><td class="market-time">{stamp}</td></tr>'
    def read(second):
        soup = BeautifulSoup('<table>'+row('2,885,000','۲۲ آذر')+second+'</table>', 'html.parser')
        return crawler.visible_quote(soup,'price_dollar_rl')
    assert read(row('2,885,000','۱۹:۵۹:۵۷'))[3] == '۱۹:۵۹:۵۷'
    assert read(row('2,886,000','۱۹:۵۹:۵۷'))[3] == '۲۲ آذر'


def test_quarantine_does_not_block_independent_rows():
    from dataclasses import replace
    home = (ROOT / "tests/fixtures/tgju-20261112-visible-rows.html").read_text(encoding="utf-8")
    q = crawler.parse_homepage(home)
    q["USDT"] = replace(q["USDT"], value=q["USDT"].value * 10)
    rejected = {}
    clean = crawler.quarantine_prices(q, rejected)
    assert "USDT" not in clean and "USDT" in rejected
    assert "USD" in clean and "GOLD18K" in clean and "EUR" in clean
    now = int(datetime(2026,11,12,tzinfo=timezone.utc).timestamp()*1000)
    partial = {"EUR": clean["EUR"]}
    result = crawler.build_payload(partial, crawler.update_state({"samples":{}},partial,now), now,allow_partial=True)
    assert result["market_count"] == 1 and result["source"]["observation_quality"] == "degraded"
    assert "USD" in result["source"]["missing_domestic_markets"]


def test_no_valid_quotes_fail_closed():
    import pytest
    with pytest.raises(ValueError):
        crawler.build_payload({}, {"samples": {}}, 1_800_000_000_000, allow_partial=True)

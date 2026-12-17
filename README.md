> **2026-11-29 price freshness correction:** v4 reads visible Persian trading dates, rejects publication of outdated core rows and frozen Bitcoin quotes, and supplies per-symbol observation metadata to Android 4.9.2. See [RELEASE_2026-11-29.md](RELEASE_2026-11-29.md).

> **2026-11-23 crawler reliability update:** v3 rejects hidden historical rows, checks core price relationships before saving, accepts safe partial feeds (five essential symbols and at least 12 total markets), and marks **crawl time as different from verified market-trade time**. See [RELEASE_2026-11-23.md](RELEASE_2026-11-23.md).

> **2026-11-12 data accuracy update:** The old extractor read stale `data-price` HTML attributes. See [PRICE_ACCURACY_2026-11-12.md](PRICE_ACCURACY_2026-11-12.md) for the corrected visible-table parser, source units, regression tests, and deployment instructions.

# BahaBar TGJU crawler — test bridge

This repository/workflow is intentionally **separate from the Android changes**. It lets you prove the TGJU feed first, then point the already-built BahaBar APK at it from **Settings → HTTPS API**.

## What it does

- Crawls `https://www.tgju.org/` twice daily, at 09:17 and 21:17 Asia/Tehran.
- Also crawls TGJU's Parsian-coin page for the 100/200/400/500/700 sot entries.
- Parses the exact `data-market-row` / `summary-widget` structures found in the saved HTML supplied with BahaBar.
- Uses normal HTTP first and `curl_cffi` Chrome TLS impersonation as a fallback for CDN/anti-bot differences on GitHub-hosted runners.
- Normalizes Iranian prices from **rial → toman**.
- Converts ounce to toman with the scraped USD rate.
- Uses TGJU's IRR crypto column so BTC/ETH/USDT/XRP are also stored in toman, which matches BahaBar's existing formatter.
- Maintains the existing rolling 1-hour sample schema. At 12-hour intervals there is normally only one sample per window; min/max are usually equal to current, not the actual market hourly range.
- Preserves v8 partial-feed behavior: nonempty validated snapshots can publish with missing keys explicitly reported; invalid price rows are quarantined.
- Filters inline-hidden historical/template rows, not only HTML comments.
- Distinguishes `generated_at` (the time GitHub fetched the webpage) from the page's market-trade timestamp, which may be unknown or from the previous trading day.
- On a bad TGJU response, the previous good `market-data` branch stays untouched.
- Publishes to a force-updated `market-data` branch with only one snapshot commit, avoiding hundreds of permanent commits per day.

## Output schema

The important part is that `data/latest.json` matches the JSON shape the current BahaBar `BahaApiClient` already expects:

```json
{
  "data": {
    "gold": {
      "GOLD18K": {
        "current": 23518800,
        "min": { "1hour": 23518800 },
        "max": { "1hour": 23518800 }
      }
    },
    "currency": {
      "USD": {
        "current": 221060,
        "min": { "1hour": 221060 },
        "max": { "1hour": 221060 }
      }
    },
    "crypto": {
      "BTC": {
        "current": 16894505300,
        "min": { "1hour": 16894505300 },
        "max": { "1hour": 16894505300 }
      }
    }
  }
}
```

Extra metadata is present but ignored safely by the current Android parser.

## GitHub setup

1. Copy these files into a **public GitHub repository** (a dedicated small repo is ideal for the test).
2. Push to the default branch.
3. Inspect **Actions → Update TGJU market data**; there is no manual trigger. The next scheduled slot is the first opportunity to run.
4. After it succeeds, a `market-data` branch is created automatically.
5. Your feed becomes:

```text
https://raw.githubusercontent.com/OWNER/REPOSITORY/market-data/data/latest.json
```

6. In the already-built BahaBar app, go to **Settings → HTTPS API**, paste that URL, then press **Save & test**.

No Android rebuild is needed for this first test.

> GitHub Actions scheduling is best effort. The workflow admits starts within 60 minutes of the original Tehran slot, skips late starts and reruns, and does not catch up. There is no manual, push, or pull-request trigger.

## Local fixture test

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
pytest -q
python scripts/tgju_crawler.py \
  --home-fixture tests/fixtures/home-mini.html \
  --parsian-fixture tests/fixtures/parsian-mini.html \
  --output build/latest.json \
  --state-out build/history.json \
  --health build/health.json
python scripts/validate_json.py build/latest.json
```

To test against your browser-saved TGJU homepage, replace `--home-fixture` with the path to the saved `.html` file.

## Failure behavior

If TGJU returns 403/429/503, a Cloudflare challenge, or the page layout changes enough that core values cannot be parsed:

- the workflow fails;
- diagnostics stay in the run log and job summary; no failure artifact or failure-health push is made;
- **the last good `market-data/data/latest.json`, health and history remain unchanged**;
- the app keeps reading the last valid snapshot instead of a broken/empty response.

This is deliberate fail-safe behavior.

## Prices v10: local market inspection and CircleCI

Generate an offline RTL dashboard from a saved snapshot (the shipped example is historical, not live):

```bash
python scripts/market_dashboard.py data/latest.example.json --output build/dashboard.html
```

Open the HTML in a browser; load a local JSON file, filter markets, inspect observation provenance and export filtered CSV. Optional local browser smoke: install Playwright and Chromium, then `CHROMIUM_PATH=/usr/bin/chromium python scripts/ci/browser_smoke.py`.

CircleCI verifies and packages this Python project only; it never refreshes the market-data branch. Configure the existing `aasoft-delivery` context and use `deliver=false` for a test without successful delivery. For terminal failure log retrieval, the optional CircleCI read token `CIRCLECI_API_TOKEN` is needed. See [RELEASE_V10.md](RELEASE_V10.md) for delivery behavior, limits and verification status.

## Prices v11: Watchlist, snapshot comparison and CI reliability

The offline dashboard now supports a local watchlist (browser storage when available), comparison with another user-selected JSON snapshot, and view-time aging of timestamped observations after 30 minutes. Comparisons are changes between two files, not a live market return. Source/format/units and invalid timestamps are checked before replacing the displayed snapshot. Existing example data and feed URL are unchanged.

CircleCI: `deliver=false` suppresses successful uploads; `browser_smoke=true` enables the optional Playwright Chromium check before delivery. Failure diagnostics still go to Serv00. The GitHub Actions workflow remains byte-for-byte unchanged. See [RELEASE_V11.md](RELEASE_V11.md).

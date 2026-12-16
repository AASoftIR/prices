#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ ${CI_BROWSER_SMOKE:-false} != true ]]; then
  echo 'Browser smoke skipped (set browser_smoke=true to enable).'
  exit 0
fi
mkdir -p build/ci-logs
run_browser() (
  set -euo pipefail
  python -m pip install 'playwright>=1.50,<2'
  python -m playwright install --with-deps chromium
  python scripts/ci/browser_smoke.py
)
run_browser 2>&1 | tee build/ci-logs/browser.log

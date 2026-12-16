#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p build/ci-logs
run_build() (
set -euo pipefail
set -x
python --version
python -m pip install --disable-pip-version-check -r requirements.txt -r requirements-dev.txt
python -m pip list --format=json > build/ci-logs/dependencies.json
python -m compileall -q scripts
python -m pytest -q --junitxml=build/ci-logs/tests.xml
# Local examples only. No live network crawl, branch publication or scheduler.
python scripts/market_dashboard.py data/latest.example.json --output build/dashboard.html
python scripts/ci/package.py
(cd build/ci-dist && sha256sum -c SHA256SUMS.txt)
)
# Pipeline waits for tee to flush; pipefail preserves the build exit status.
run_build 2>&1 | tee build/ci-logs/build.log

# Prices v9 — schedule-only update (extractor v8 retained)

Base: AASoftIR-prices-v8-Complete-Source.zip. Scope: prices only; no Android changes.
The local v8 workflow Git blob SHA matched the read-only GitHub default-branch listing:
849c1786ad3146eb4e306c7829ea3202f3f98484. No remote mutations or workflow execution.

## Schedule and publication
- Exactly one workflow in the archive: `.github/workflows/update-tgju-prices.yml`.
- Only `schedule`, cron `17 9,21 * * *`, IANA timezone `Asia/Tehran`. In 2026 the slots are 05:47 and 17:47 UTC.
- No workflow_dispatch, push, pull_request, workflow_run, workflow_call, or other automatic entry point in this archive. The former in-workflow fixture crawler invocation was removed. Offline tests remain runnable locally.
- Static concurrency `tgju-market-data`, no cancellation of active runs. Scheduled first attempts only; queued starts outside the same 60-minute slot are skipped. No catch-up loop. GitHub may delay/drop schedules, and exposes no exact intended event time to this guard; it uses run creation and runner start times. A delayed event created within a later valid window cannot be distinguished from that window's normal event by this guard alone.
- Job timeout 8 min; crawler timeout 240s plus kill grace 10s. Existing internal HTTP fallback attempts retained, not additional scheduled crawls.
- One live crawler invocation; independent feed, health and history checks gate the only publication. No failure-health push; the complete previous branch is preserved if fetch or validation fails. Failure details remain in workflow logs/summary. Remote fetch failure is not treated as absent branch. Publication uses a parentless snapshot commit and explicit expected-tip lease. No retry on publication failure. An ambiguous network disconnect during push cannot prove whether the remote accepted the validated commit.
- URL, paths, schema and extractor_version=8 unchanged. No fabricated data and no new timestamps applied to prior snapshots. Existing partial-valid policy retained. Twice-daily samples do not provide a real hourly high/low; most intervals contain a single sample. Android's freshness checks are unchanged, so between updates the feed will often be classified as stale.
- Job summary separates fetch, validation, publication (and admission). Hard job cancellation or runner loss can prevent summary creation.

## Local checks
`python -m pip install -r requirements.txt -r requirements-dev.txt` then `pytest -q`.
33 passed: 22 existing parser tests, 11 additional cases including YAML/cron and shell syntax, six admission-window cases, and four fixture publication scenarios. Success prepares a real parentless Git commit locally, intercepting the push in a shell function. Invalid price, empty and missing fixture cases do not publish; the old ref and byte contents are checked. Historical fixture values are never deployed. No live HTTP crawler, real remote push, Actions execution, or server-side workflow validation was performed. The `actionlint` binary is not available; YAML parsing and bash syntax checks are local. No billing or repository settings changed.

Deployment note: this ZIP does not change GitHub. Historical manual-trigger instructions are superseded. If the owner later applies the files to the default branch, GitHub may automatically reactivate a disabled schedule when its cron changes; review before doing so.

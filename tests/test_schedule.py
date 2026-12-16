"""Offline regression: no GitHub workflow, live fetch, or actual git push."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/update-tgju-prices.yml'
WF = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
STEPS = {s.get('id', s['name']): s for s in WF['jobs']['crawl']['steps']}
FIXTURE = ROOT / 'tests/fixtures/tgju-20261112-visible-rows.html'


def test_only_schedule_and_one_crawler_publication():
    assert list((ROOT / '.github/workflows').iterdir()) == [WORKFLOW]
    assert WF['on'] == {'schedule': [{'cron': '17 9,21 * * *', 'timezone': 'Asia/Tehran'}]}
    assert WF['concurrency'] == {'group': 'tgju-market-data', 'cancel-in-progress': 'false'}
    assert WF['jobs']['crawl']['if'] == "github.event_name == 'schedule' && github.run_attempt == 1"
    assert list(WF['jobs']) == ['crawl']
    assert int(WF['jobs']['crawl']['timeout-minutes']) == 8
    runs = [s['run'] for s in STEPS.values() if 'run' in s]
    assert sum(s.count('python scripts/tgju_crawler.py') for s in runs) == 1
    assert sum(s.count('git push ') for s in runs) == 1
    assert all(not s.get('continue-on-error') for s in STEPS.values())
    assert STEPS['publish']['if'] == "steps.slot.outputs.admitted == 'true' && steps.fetch.outcome == 'success' && steps.validate.outcome == 'success'"
    for script in runs:
        subprocess.run(['bash', '-n'], input=script, text=True, check=True)
    # Verify both daily slots and their current UTC offsets.
    tz = ZoneInfo(WF['on']['schedule'][0]['timezone'])
    minute, hours, *_ = WF['on']['schedule'][0]['cron'].split()
    for month in (1, 7, 12):
        times = [datetime(2026, month, 16, int(h), int(minute), tzinfo=tz) for h in hours.split(',')]
        assert [t.strftime('%H:%M') for t in times] == ['09:17', '21:17']
        assert [t.astimezone(timezone.utc).strftime('%H:%M') for t in times] == ['05:47', '17:47']
        assert times[1] - times[0] == timedelta(hours=12)


@pytest.mark.parametrize('created,runner,expected', [
    ('05:47', '05:47', True), ('17:47', '18:46', True),
    ('05:47', '06:47', False), ('05:47', '17:48', False),
    ('05:46', '05:48', False), ('17:47', '17:46', False),
])
def test_slot_gate(tmp_path, created, runner, expected):
    # Execute the exact embedded Python with synthetic GitHub run metadata.
    script = STEPS['slot']['run'].split("<<'PYQUEUE'\n", 1)[1].split('\nPYQUEUE', 1)[0]
    script = script.replace('/tmp/baha-', str(tmp_path / 'baha-'))
    (tmp_path / 'baha-run.json').write_text(json.dumps({'created_at': f'2026-12-16T{created}:00Z', 'run_started_at': f'2026-12-16T{runner}:00Z'}))
    (tmp_path / 'baha-runner-start').write_text(f'2026-12-16T{runner}:00Z')
    out = tmp_path / 'output'
    subprocess.run([sys.executable, '-c', script], env={**os.environ, 'GITHUB_OUTPUT': str(out), 'GITHUB_RUN_ID': 'fixture'}, check=True)
    assert out.read_text().strip() == f'admitted={str(expected).lower()}'


def git(cwd, *args):
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


def run_step(key, cwd, env=None, prefix=''):
    return subprocess.run(['bash', '-c', prefix + STEPS[key]['run']], cwd=cwd,
                          env={**os.environ, **(env or {})}, capture_output=True, text=True)


@pytest.mark.parametrize('case', ['success', 'empty', 'corrupt', 'fetch_failure'])
def test_snapshot_transaction(tmp_path, case):
    # Local repository only. The shell's git push is intercepted; no remote exists.
    git(tmp_path, 'init', '-q')
    (tmp_path / 'scripts').symlink_to(ROOT / 'scripts', target_is_directory=True)
    (tmp_path / 'build').mkdir()
    old = b'{"generated_at":"2026-11-11T06:00:00Z","data":{"old":true}}\n'
    (tmp_path / 'old.json').write_bytes(old)
    git(tmp_path, 'add', 'old.json')
    git(tmp_path, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'last known snapshot')
    old_commit = git(tmp_path, 'rev-parse', 'HEAD')
    git(tmp_path, 'update-ref', 'refs/heads/market-data', old_commit)
    fixture = FIXTURE
    if case == 'empty':
        fixture = tmp_path / 'empty.html'
        fixture.write_text('<html>no quotations</html>')
    if case == 'fetch_failure':
        fixture = tmp_path / 'missing.html'
    # Fixture mode cannot access the network; simulate input failures via missing/empty HTML.
    fetch = subprocess.run([sys.executable, 'scripts/tgju_crawler.py', '--home-fixture', str(fixture), '--skip-parsian'], cwd=tmp_path, capture_output=True, text=True)
    if fetch.returncode == 0:
        # Model the live-input branch locally; fixture snapshots themselves are rejected.
        p = tmp_path / 'build/latest.json'
        d = json.loads(p.read_text()); d['source']['input_mode'] = 'network'
        p.write_text(json.dumps(d))
        if case == 'corrupt':
            d['data']['currency']['USD']['current'] *= 10
            p.write_text(json.dumps(d))
    validation = run_step('validate', tmp_path) if fetch.returncode == 0 else None
    should_publish = fetch.returncode == 0 and validation.returncode == 0
    assert should_publish == (case == 'success'), (fetch.stderr, validation.stderr if validation else '')
    capture = tmp_path / 'captured-commit'
    summary = tmp_path / 'summary'
    if should_publish:
        before = json.loads((tmp_path / 'build/latest.json').read_text())
        # Verify actual git commit preparation and expected lease, but intercept
        # push before git sees it. The old ref must stay untouched in this test.
        prefix = '''git() {
          if [ "$1" = push ]; then
            [ "$2" = "--force-with-lease=refs/heads/market-data:$EXPECTED" ] || return 1
            [ "$3" = origin ] || return 1
            printf '%s' "${4%%:*}" > "$CAPTURE"
          else command git "$@"; fi
        }
        '''
        result = run_step('publish', tmp_path, {'EXPECTED': old_commit, 'REPOSITORY': 'AASoftIR/prices', 'GITHUB_STEP_SUMMARY': str(summary), 'CAPTURE': str(capture)}, prefix)
        assert result.returncode == 0, result.stderr
        commit = capture.read_text()
        assert git(tmp_path, 'rev-list', '--count', commit) == '1'
        assert git(tmp_path, 'ls-tree', '-r', '--name-only', commit).splitlines() == ['README.md', 'data/health.json', 'data/latest.json', 'state/history.json']
        candidate = json.loads(git(tmp_path, 'show', f'{commit}:data/latest.json'))
        assert candidate['generated_at'] == before['generated_at']
        assert candidate['data'] == before['data']
        assert candidate['schema'] == 'bahabar-market-v1'
    else:
        assert not capture.exists()
    assert git(tmp_path, 'rev-parse', 'refs/heads/market-data') == old_commit
    assert subprocess.check_output(['git', 'show', 'market-data:old.json'], cwd=tmp_path) == old
    outcome = 'success' if should_publish else 'skipped'
    report = run_step('Report fetch, validation and publication separately', tmp_path, {
        'ADMITTED': 'true', 'FETCH': 'success' if fetch.returncode == 0 else 'failure',
        'VALIDATE': ('success' if validation.returncode == 0 else 'failure') if validation else 'skipped',
        'PUBLISH': outcome, 'GITHUB_STEP_SUMMARY': str(summary), 'GITHUB_REPOSITORY': 'AASoftIR/prices', 'GITHUB_RUN_ID': 'fixture'})
    assert report.returncode == 0
    assert f'Publication: {outcome}' in summary.read_text()

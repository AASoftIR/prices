"""Separate terminal-failure job: retrieve provider-exposed metadata and logs.
Requires optional CIRCLECI_API_TOKEN with read access to this CircleCI project.
No CircleCI/GitHub artifact storage and no live market crawl.
"""
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from delivery import NoRedirect, send_failure, redact

HOST = 'https://circleci.com'


def fetch(url, token=None):
    u = urlsplit(url)
    if u.scheme != 'https' or not u.hostname or u.username or u.password:
        raise ValueError('Invalid API/log URL')
    if token and u.netloc != 'circleci.com':
        raise ValueError('CircleCI token only allowed on CircleCI API host')
    headers = {'Accept':'application/json','User-Agent':'Prices-failure-collector'}
    if token:
        headers['Circle-Token'] = token
    with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=60) as r:
        return r.read()


def collect(root, token, workflow):
    gaps = []
    root = Path(root)
    def get(path, url, auth=True):
        try:
            print(f"Collecting {path.relative_to(root)}", flush=True)
            data = fetch(url, token if auth else None)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(redact(data))
            return data
        except Exception as exc:
            gaps.append(f'{path.relative_to(root)} unavailable: {type(exc).__name__} {getattr(exc,"code", "")}')
            return None
    if not token or not workflow:
        return ['CIRCLECI_API_TOKEN or workflow ID unavailable: setup/checkout/provider console output cannot be fetched.']
    get(root/'workflow.json', f'{HOST}/api/v2/workflow/{workflow}')
    pipeline = os.environ.get('CIRCLE_PIPELINE_ID')
    if pipeline:
        get(root/'pipeline.json', f'{HOST}/api/v2/pipeline/{pipeline}')
    page = None
    jobs = []
    seen = set()
    while True:
        query = '?' + urlencode({'page-token':page}) if page else ''
        raw = get(root/f'jobs-page-{len(seen)}.json', f'{HOST}/api/v2/workflow/{workflow}/job{query}')
        if not raw:
            break
        try:
            obj = json.loads(raw)
            jobs.extend(obj['items'])
            page = obj.get('next_page_token')
        except (ValueError, KeyError, TypeError):
            gaps.append('Invalid job list response')
            break
        if not page:
            break
        if page in seen:
            gaps.append('Repeated pagination token')
            break
        seen.add(page)
    for job in jobs:
        # Build only; collector is itself still running and cannot collect its own terminal logs.
        if job.get('name') != 'build':
            continue
        num = job.get('job_number')
        if not isinstance(num, int):
            gaps.append('Build job has no job number; likely did not acquire a runner')
            continue
        folder = root/f'job-{num}'
        folder.mkdir(exist_ok=True)
        (folder/'job-info.json').write_bytes(redact(json.dumps(job, indent=2).encode()))
        get(folder/'v2-job.json', f'{HOST}/api/v2/project/gh/AASoftIR/prices/job/{num}')
        raw = get(folder/'v1.1-build.json', f'{HOST}/api/v1.1/project/github/AASoftIR/prices/{num}')
        if raw is None:
            continue
        try:
            steps = json.loads(raw).get('steps', [])
        except (ValueError, AttributeError):
            gaps.append(f'Job {num}: invalid build detail response')
            continue
        if not steps:
            gaps.append(f'Job {num}: CircleCI exposed no steps')
        for i, step in enumerate(steps):
            for j, action in enumerate(step.get('actions', [])):
                url = action.get('output_url')
                name = f'step-{i:03d}-action-{j:03d}'
                if not url:
                    gaps.append(f'Job {num} {name}: no output_url exposed (has_output={action.get("has_output")})')
                    continue
                raw_output = get(folder/(name+'.json'), url, auth=False)
                if raw_output is not None:
                    try:
                        messages = json.loads(raw_output)
                        (folder/(name+'.log')).write_bytes(redact(''.join(str(x.get('message','')) for x in messages).encode()))
                    except (ValueError, TypeError, AttributeError):
                        gaps.append(f'Job {num} {name}: raw output saved, text decoding unavailable')
                if action.get('truncated') or action.get('output_truncated'):
                    gaps.append(f'Job {num} {name}: provider reports truncated logs')
    if not any(j.get('name')=='build' for j in jobs):
        gaps.append('No build job exposed in workflow job list')
    gaps.append('CircleCI infrastructure/internal logs, expired or masked console output, failures before workflow creation, and collector own failures are not recoverable from this workflow.')
    return gaps


def main():
    with tempfile.TemporaryDirectory() as tmp:
        token = os.environ.get('CIRCLECI_API_TOKEN') or os.environ.get('CIRCLE_TOKEN')
        try:
            gaps = collect(tmp, token, os.environ.get('CIRCLE_WORKFLOW_ID'))
        except Exception as exc:
            gaps = ['Collector interrupted: '+type(exc).__name__]
        for gap in gaps:
            print(gap)
        if not send_failure(tmp, 'api', {'limitations': gaps}):
            raise SystemExit(1)

if __name__ == '__main__':
    main()

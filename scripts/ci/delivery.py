"""Independent successful-package delivery; failures go only to Serv00.
No live-feed writes. Never print auth headers, environment dumps or signed URLs.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[2]
REPO = 'AASoftIR/prices'
DIST = ROOT / 'build/ci-dist'
META_KEYS = ('CIRCLE_BUILD_NUM', 'CIRCLE_BUILD_URL', 'CIRCLE_WORKFLOW_ID', 'CIRCLE_WORKFLOW_JOB_ID', 'CIRCLE_PIPELINE_ID', 'CIRCLE_PIPELINE_NUMBER', 'CIRCLE_SHA1', 'CIRCLE_BRANCH', 'CIRCLE_TAG', 'CIRCLE_JOB', 'CIRCLE_PROJECT_USERNAME', 'CIRCLE_PROJECT_REPONAME', 'CIRCLE_NODE_INDEX', 'CIRCLE_NODE_TOTAL')
SECRET_KEYS = ('SERV00_UPLOAD_TOKEN', 'CI_RELEASE_GITHUB_TOKEN', 'CIRCLECI_API_TOKEN', 'CIRCLE_TOKEN')


def metadata():
    return {k: os.environ[k] for k in META_KEYS if k in os.environ}


def redact(data: bytes) -> bytes:
    # Preserve all available output except actual credential values. CircleCI
    # may already mask secrets and omit/truncate provider-owned console data.
    for name in SECRET_KEYS:
        value = os.environ.get(name)
        if value:
            data = data.replace(value.encode(), b'[REDACTED]')
    return data


def clean_id(value):
    return re.sub(r'[^a-zA-Z0-9._-]', '_', value)[:100] or 'local'


def run_id():
    return clean_id(os.environ.get('CIRCLE_WORKFLOW_ID', 'local')) + '-' + clean_id(os.environ.get('CIRCLE_BUILD_NUM', '0'))


def tag():
    return 'prices-v11-ci-' + run_id()


def endpoint(value):
    u = urlsplit(value)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.fragment:
        raise ValueError('SERV00_UPLOAD_URL must be authenticated HTTPS endpoint without embedded credentials')
    query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != 'api']
    query.append(('api', 'upload'))
    return urlunsplit((u.scheme, u.netloc, u.path or '/ci.php', urlencode(query), ''))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def upload_serv00(path, *, failure=False):
    url = endpoint(os.environ['SERV00_UPLOAD_URL'])
    token = os.environ['SERV00_UPLOAD_TOKEN']
    if not token or any(c in token for c in '\r\n"\\'):
        raise ValueError('Invalid Serv00 token configuration')
    fields = {'repository': REPO, 'branch': os.environ.get('CIRCLE_BRANCH',''), 'commit': os.environ.get('CIRCLE_SHA1',''), 'run_id': run_id(), 'run_number': os.environ.get('CIRCLE_BUILD_NUM',''), 'workflow': 'verify-and-deliver', 'job': os.environ.get('CIRCLE_JOB',''), 'tag': ('failed-' if failure else '') + tag(), 'sha256': digest(path)}
    args = ['curl','--silent','--show-error','--connect-timeout','15','--max-time','180','--proto','=https','--config','-', '--form', f'file=@{path}']
    for key, value in fields.items():
        args.extend(['--form-string', f'{key}={value}'])
    args.extend(['--write-out','\n%{http_code}', url])
    # Header through stdin rather than process arguments, no redirect.
    result = subprocess.run(args, input=f'header = "Authorization: Bearer {token}"\n', text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f'Serv00 transport error {result.returncode}')
    body, _, status = result.stdout.rpartition('\n')
    if not status.startswith('2'):
        raise RuntimeError(f'Serv00 HTTP {status}')
    receipt = json.loads(body)
    if receipt.get('ok') is not True:
        raise RuntimeError('Serv00 rejected upload')
    artifact = receipt.get('artifact') or {}
    reported = artifact.get('sha256')
    if reported and reported.lower() != fields['sha256']:
        raise RuntimeError('Serv00 receipt checksum mismatch')
    print(f'Serv00 accepted {path.name}' + (' (SHA-256 verified)' if reported else ' (receipt has no checksum)'))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github_request(url, method='GET', data=None, content_type='application/json'):
    u = urlsplit(url)
    if u.scheme != 'https' or u.netloc not in {'api.github.com', 'uploads.github.com'}:
        raise ValueError('Unexpected GitHub API host')
    token = os.environ['CI_RELEASE_GITHUB_TOKEN']
    if not token:
        raise ValueError('Missing GitHub release token')
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version':'2022-11-28', 'Content-Type':content_type, 'User-Agent':'Prices-CircleCI'}
    with build_opener(NoRedirect()).open(Request(url, method=method, data=data, headers=headers), timeout=90) as response:
        return json.load(response)


def upload_github(paths):
    base = f'https://api.github.com/repos/{REPO}/releases'
    sha = os.environ.get('CIRCLE_SHA1', '')
    if not re.fullmatch('[0-9a-fA-F]{40}', sha):
        raise ValueError('Missing or invalid commit SHA')
    # Draft until all assets have arrived. Never modify another release.
    info = github_request(base, 'POST', json.dumps({'tag_name':tag(),'target_commitish':sha,'name':tag(),'body':'Validated Python source and offline example dashboard. Not a live market-data snapshot.','draft':True,'prerelease':True}).encode())
    upload_url = info['upload_url'].split('{',1)[0]
    errors = []
    for path in paths:
        try:
            asset = github_request(upload_url + '?name=' + quote(path.name, safe=''), 'POST', path.read_bytes(), 'application/octet-stream')
            if asset.get('state') != 'uploaded' or asset.get('size') != path.stat().st_size:
                raise RuntimeError('GitHub receipt mismatch')
            if asset.get('digest') and asset['digest'] != 'sha256:' + digest(path):
                raise RuntimeError('GitHub asset checksum mismatch')
            print('GitHub accepted', path.name)
        except Exception as exc:
            print('GitHub asset failed:', path.name, type(exc).__name__, getattr(exc, 'code', ''))
            errors.append(path.name)
    if errors:
        raise RuntimeError('Incomplete draft; not published')
    github_request(base + '/' + str(int(info['id'])), 'PATCH', b'{"draft":false}')


def verified_outputs():
    manifest = DIST / 'SHA256SUMS.txt'
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError('Missing or unsafe checksum manifest')
    paths = []
    for line in manifest.read_text().splitlines():
        expected, name = line.split('  ', 1)
        if name != Path(name).name or name == manifest.name or not re.fullmatch('[0-9a-f]{64}', expected):
            raise ValueError('Invalid manifest')
        p = DIST / name
        if not p.is_file() or p.is_symlink() or digest(p) != expected or p in paths:
            raise ValueError('Artifact checksum mismatch')
        paths.append(p)
    if {p.name for p in paths} != {'AASoftIR-prices-v11-Complete-Source.zip','prices-v11-offline-dashboard-example.html'}:
        raise ValueError('Missing/unexpected build output')
    return paths + [manifest]


def deliver_success():
    if os.environ.get('CI_DELIVER','false').lower() != 'true' or os.environ.get('CIRCLE_BRANCH') != 'main':
        print('Delivery disabled (test mode or non-main branch).')
        return
    if (os.environ.get('CIRCLE_PROJECT_USERNAME','').lower(), os.environ.get('CIRCLE_PROJECT_REPONAME','').lower()) != ('aasoftir','prices'):
        print('Delivery skipped: unexpected repository identity.')
        return
    try:
        paths = verified_outputs()
    except Exception as exc:
        print('Delivery skipped: invalid build manifest', type(exc).__name__)
        return
    def serv00():
        ok = True
        for path in paths:
            try:
                upload_serv00(path)
            except Exception as exc:
                ok = False
                print('Serv00 failed:', path.name, type(exc).__name__, str(exc) if isinstance(exc, RuntimeError) else '', flush=True)
        return ok

    def github():
        try:
            upload_github(paths)
            return True
        except Exception as exc:
            print('GitHub delivery failed:', type(exc).__name__, getattr(exc,'code',''), flush=True)
            return False

    # Start both destinations immediately. Each is isolated even when the other
    # has an HTTP failure or waits for its own bounded network timeout.
    with ThreadPoolExecutor(max_workers=2) as pool:
        serv = pool.submit(serv00)
        gh = pool.submit(github)
        serv_ok, gh_ok = serv.result(), gh.result()
    print('Delivery outcome:', 'BOTH' if serv_ok and gh_ok else 'SERV00_ONLY' if serv_ok else 'GITHUB_ONLY' if gh_ok else 'NEITHER')


def bundle_failure(directory, suffix, extra=None):
    out = Path(tempfile.mkdtemp()) / f'prices-failure-{run_id()}-{suffix}.zip'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('run-metadata.json', redact(json.dumps(metadata(), indent=2).encode()))
        if extra is not None:
            z.writestr('collection-status.json', redact(json.dumps(extra, indent=2).encode()))
        for p in sorted(Path(directory).rglob('*')):
            if p.is_file() and not p.is_symlink():
                z.writestr(p.relative_to(directory).as_posix(), redact(p.read_bytes()))
    return out


def send_failure(directory, suffix, extra=None):
    archive = bundle_failure(directory, suffix, extra)
    try:
        upload_serv00(archive, failure=True)
        return True
    except Exception as exc:
        print('Failure diagnostics upload failed:', type(exc).__name__, str(exc) if isinstance(exc, RuntimeError) else '')
        return False
    finally:
        archive.unlink(missing_ok=True)
        archive.parent.rmdir()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {'success','failure'}:
        raise SystemExit('Usage: delivery.py success|failure')
    if sys.argv[1] == 'success':
        try:
            deliver_success()
        except Exception as exc:
            # Delivery failure does not change the successful build result.
            print('Delivery could not complete:', type(exc).__name__)
    else:
        ok = send_failure(ROOT / 'build/ci-logs', 'runner', {'limitations':['Only local build step output/files are available inside runner; separate API collector handles CircleCI setup/checkout/step console output.']})
        if not ok:
            raise SystemExit(1)

if __name__ == '__main__':
    main()

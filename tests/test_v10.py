import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'scripts/ci')]
import tgju_crawler as c
import delivery as d
import collect
import market_dashboard

NOW = 1_800_000_000_000


def test_corrupt_history_missing_market_does_not_abort():
    state = {'samples': {'USD': None, 'EUR': [['broken'], [NOW+1, 42], [NOW-1000, 4], [NOW-1000, 5], [NOW-2000, 3]], 'BTC': 'broken'}, 'last_changes': []}
    state = c.update_state(state, {'USD': c.RawQuote(200000, 2000000, 'IRR')}, NOW)
    assert state['samples']['EUR'] == [[NOW-2000,3.0],[NOW-1000,5.0]]
    assert 'BTC' not in state['samples']
    assert state['samples']['USD'] == [[NOW,200000]]


def test_btc_change_evidence_survives_missing_quote():
    q = {'BTC':c.RawQuote(10_000_000, 100_000_000, 'IRR')}
    state = c.update_state({'samples':{}}, q, NOW-100*60_000)
    state = c.update_state(state, {}, NOW-30*60_000)
    assert 'BTC' not in state['samples']
    state = c.update_state(state, q, NOW)
    assert c.observation_flags(q, state, NOW)['BTC'] == 'frozen'


def test_fixture_never_publishes_and_duplicate_key_rejected(tmp_path):
    subprocess.run([sys.executable,str(ROOT/'scripts/tgju_crawler.py'),'--home-fixture',str(ROOT/'tests/fixtures/home-mini.html'),'--skip-parsian','--output',str(tmp_path/'feed.json'),'--state-out',str(tmp_path/'state.json'),'--health',str(tmp_path/'health.json')],check=True)
    p = tmp_path/'feed.json'
    cmd = [sys.executable,str(ROOT/'scripts/validate_json.py'),str(p)]
    assert subprocess.run(cmd,capture_output=True).returncode == 0
    failed = subprocess.run(cmd+['--require-live'],capture_output=True)
    assert failed.returncode and b'Fixture snapshots' in failed.stderr
    obj=json.loads(p.read_text()); obj['data']['crypto']['USD']=obj['data']['currency']['USD'];p.write_text(json.dumps(obj))
    assert b'Duplicate market key' in subprocess.run(cmd,capture_output=True).stderr
    assert subprocess.run([sys.executable,'-O',*cmd[1:]],capture_output=True).returncode != 0


def test_dashboard_escapes_input(tmp_path):
    obj=json.loads((ROOT/'data/latest.example.json').read_text());obj['source']['malicious']='</script><script>alert(1)</script>'
    p=tmp_path/'in.json';p.write_text(json.dumps(obj));out=tmp_path/'dashboard.html';market_dashboard.render(p,out)
    text=out.read_text();assert '</script><script>alert(1)' not in text and '\\u003c/script' in text


def test_circleci_config_has_no_live_crawl_or_artifacts():
    config=yaml.safe_load((ROOT/'.circleci/config.yml').read_text()); assert config['version']==2.1
    jobs=config['workflows']['verify-and-deliver']['jobs']; assert jobs[0]['build']['context']=='aasoft-delivery'
    assert jobs[1]['collect-failure']['requires']==[{'build':['failed','canceled','unauthorized','not_run']}]
    raw=(ROOT/'.circleci/config.yml').read_text(); assert 'store_artifacts' not in raw and 'tgju_crawler.py' not in raw
    assert 'tgju_crawler.py' not in (ROOT/'scripts/ci/build.sh').read_text()
    assert 'when: on_fail' in raw


@pytest.mark.parametrize('serv_fail,gh_fail,outcome',[(False,False,'BOTH'),(True,False,'GITHUB_ONLY'),(False,True,'SERV00_ONLY'),(True,True,'NEITHER')])
def test_independent_delivery(monkeypatch,tmp_path,capsys,serv_fail,gh_fail,outcome):
    for key,val in {'CI_DELIVER':'true','CIRCLE_BRANCH':'main','CIRCLE_PROJECT_USERNAME':'AASoftIR','CIRCLE_PROJECT_REPONAME':'prices'}.items():monkeypatch.setenv(key,val)
    files=[tmp_path/'source.zip',tmp_path/'dashboard.html',tmp_path/'SHA256SUMS.txt']; calls=[]
    monkeypatch.setattr(d,'verified_outputs',lambda:files)
    def serv(p):
        calls.append(('serv',p));
        if serv_fail:raise RuntimeError('HTTP 507')
    def gh(p):
        calls.append(('gh',p));
        if gh_fail:raise RuntimeError('HTTP 403')
    monkeypatch.setattr(d,'upload_serv00',serv);monkeypatch.setattr(d,'upload_github',gh)
    d.deliver_success();assert 'Delivery outcome: '+outcome in capsys.readouterr().out
    assert [p for dest,p in calls if dest=='serv']==files
    assert [p for dest,p in calls if dest=='gh']==[files]


def test_success_test_mode_never_delivers(monkeypatch):
    monkeypatch.setenv('CI_DELIVER','false');monkeypatch.setattr(d,'verified_outputs',lambda:pytest.fail('should not access delivery files'))
    d.deliver_success()


def test_serv00_contract_and_checksum(monkeypatch,tmp_path):
    monkeypatch.setenv('SERV00_UPLOAD_URL','https://example.invalid/ci.php?api=upload');monkeypatch.setenv('SERV00_UPLOAD_TOKEN','secret-value')
    file=tmp_path/'build.zip';file.write_bytes(b'abc')
    def fake(args,**kwargs):
        assert 'secret-value' not in ' '.join(args);assert 'Bearer secret-value' in kwargs['input'];assert args[-1]=='https://example.invalid/ci.php?api=upload'
        assert 'repository=AASoftIR/prices' in args and 'sha256='+d.digest(file) in args
        return subprocess.CompletedProcess(args,0,json.dumps({'ok':True,'artifact':{'sha256':d.digest(file)}})+'\n201','')
    monkeypatch.setattr(d.subprocess,'run',fake);d.upload_serv00(file)
    with pytest.raises(ValueError):d.endpoint('http://example.invalid/ci.php')


def test_failure_bundle_serv00_only_and_preserves_full_log(monkeypatch,tmp_path):
    monkeypatch.setenv('SERV00_UPLOAD_TOKEN','secret-value');(tmp_path/'build.log').write_text('start\nsecret-value\nend\n')
    def fake(p,*,failure):
        assert failure
        with zipfile.ZipFile(p) as z:
            assert z.read('build.log')==b'start\n[REDACTED]\nend\n';assert 'run-metadata.json' in z.namelist()
    monkeypatch.setattr(d,'upload_serv00',fake);monkeypatch.setattr(d,'upload_github',lambda _:pytest.fail('failure reached GitHub'))
    assert d.send_failure(tmp_path,'runner')


def test_collector_saves_raw_steps_and_reports_gaps(monkeypatch,tmp_path):
    calls=[]
    def fake(url,token):
        calls.append((url,token))
        if url.endswith('/job'):return json.dumps({'items':[{'name':'build','job_number':12}]}).encode()
        if '/api/v1.1/' in url:return json.dumps({'steps':[{'actions':[{'output_url':'https://logs.example.invalid/step'},{'has_output':True}]}]}).encode()
        if 'logs.example.invalid' in url:
            assert token is None
            return b'[{"message":"setup\\n"},{"message":"failure\\n"}]'
        return b'{}'
    monkeypatch.setattr(collect,'fetch',fake)
    gaps=collect.collect(tmp_path,'api-token','workflow-id')
    assert (tmp_path/'job-12/step-000-action-000.log').read_text()=='setup\nfailure\n'
    assert any('no output_url' in x for x in gaps)
    assert collect.collect(tmp_path,None,'workflow-id')[0].startswith('CIRCLECI_API_TOKEN')


def test_github_draft_only_published_when_all_assets_succeed(monkeypatch,tmp_path):
    monkeypatch.setenv('CIRCLE_SHA1','a'*40);p=tmp_path/'source.zip';p.write_bytes(b'zip'); calls=[]
    def fake(url,method='GET',data=None,content_type=None):
        calls.append(method)
        if url.endswith('/releases'):return {'id':42,'upload_url':'https://uploads.github.com/x{?name,label}'}
        if method=='POST':return {'state':'uploaded','size':3,'digest':'sha256:'+d.digest(p)}
        return {}
    monkeypatch.setattr(d,'github_request',fake);d.upload_github([p]);assert calls==['POST','POST','PATCH']

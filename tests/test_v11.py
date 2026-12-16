import json
import subprocess
import sys
from pathlib import Path
import zipfile
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'scripts/ci')]
import delivery
import collect
import package

@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path/'snapshot.json'
    subprocess.run([sys.executable, str(ROOT/'scripts/tgju_crawler.py'), '--home-fixture', str(ROOT/'tests/fixtures/home-mini.html'), '--skip-parsian', '--output', str(path), '--state-out', str(tmp_path/'history.json'), '--health', str(tmp_path/'health.json')], check=True)
    return path

@pytest.mark.parametrize('value', [True, '200000'])
def test_validator_rejects_non_numeric_price(snapshot,value):
    obj=json.loads(snapshot.read_text()); obj['data']['currency']['USD']['current']=value
    snapshot.write_text(json.dumps(obj))
    result=subprocess.run([sys.executable,str(ROOT/'scripts/validate_json.py'),str(snapshot)],capture_output=True)
    assert result.returncode != 0 and b'non-numeric price' in result.stderr

def test_unknown_input_mode_not_live(snapshot):
    obj=json.loads(snapshot.read_text());obj['source'].pop('input_mode');snapshot.write_text(json.dumps(obj))
    result=subprocess.run([sys.executable,str(ROOT/'scripts/validate_json.py'),str(snapshot),'--require-live'],capture_output=True)
    assert result.returncode != 0 and b'unknown input mode' in result.stderr

def test_optional_fixture_cannot_trigger_live_home(tmp_path):
    result=subprocess.run([sys.executable,str(ROOT/'scripts/tgju_crawler.py'),'--parsian-fixture',str(tmp_path/'fixture.html')],capture_output=True,timeout=5)
    assert result.returncode==2 and b'no mixed network/fixture mode' in result.stderr

def test_package_excludes_local_market_data_and_keeps_original_assets(monkeypatch,tmp_path):
    for name in ['data/latest.example.json','data/latest.json','data/private.json','scripts/tool.py','dashboard/template.html','.github/workflows/update.yml','build/dashboard.html']:
        p=tmp_path/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(name)
    monkeypatch.setattr(package,'ROOT',tmp_path);monkeypatch.setattr(package,'DIST',tmp_path/'build/ci-dist');package.package()
    with zipfile.ZipFile(package.DIST/'AASoftIR-prices-v11-Complete-Source.zip') as z:
        assert set(z.namelist())=={'data/latest.example.json','scripts/tool.py','dashboard/template.html','.github/workflows/update.yml'}
    monkeypatch.setattr(delivery,'DIST',package.DIST);assert len(delivery.verified_outputs())==3
    manifest=package.DIST/'SHA256SUMS.txt';other=tmp_path/'manifest';manifest.rename(other);manifest.symlink_to(other)
    with pytest.raises(ValueError,match='unsafe checksum'):delivery.verified_outputs()

def test_collector_upload_failure_is_visible(monkeypatch):
    monkeypatch.setattr(collect,'collect',lambda *a: ['no runner output available'])
    monkeypatch.setattr(collect,'send_failure',lambda *a:False)
    with pytest.raises(SystemExit) as e:collect.main()
    assert e.value.code==1

def test_pipeline_metadata_and_delivery_timeout():
    cfg=yaml.safe_load((ROOT/'.circleci/config.yml').read_text())
    for job in cfg['jobs'].values():
        assert job['environment']['CIRCLE_PIPELINE_ID']=='<< pipeline.id >>'
        assert job['environment']['CIRCLE_PIPELINE_NUMBER']=='<< pipeline.number >>'
    assert any(s.get('run',{}).get('no_output_timeout')=='15m' for s in cfg['jobs']['build']['steps'] if isinstance(s,dict))

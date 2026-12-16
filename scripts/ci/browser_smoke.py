"""Optional local browser smoke test; requires Playwright and Chromium."""
from pathlib import Path
import os
import json
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH') or None, headless=True, args=['--no-sandbox'])
    page = browser.new_page(viewport={'width':360,'height':800}, accept_downloads=True)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.set_content((ROOT/'build/dashboard.html').read_text())
    assert page.locator('#rows tr').count() == 23
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#search').fill('دلار')
    page.wait_for_function("document.querySelectorAll('#rows tr').length === 1")
    assert page.locator('#rows tr').count() == 1
    with page.expect_download() as download:
        page.locator('#csv').click()
    assert 'USD' in Path(download.value.path()).read_text(encoding='utf-8-sig')
    page.locator('#search').fill('')
    page.wait_for_function("document.querySelectorAll('#rows tr').length === 23")
    page.locator('#file').set_input_files({'name':'bad.json','mimeType':'application/json','buffer':b'{}'})
    page.wait_for_function("document.getElementById('error').textContent.includes('حفظ')")
    assert page.locator('#rows tr').count() == 23
    page.locator('#file').set_input_files(str(ROOT/'data/latest.example.json'))
    page.wait_for_function("document.getElementById('error').textContent === ''")
    page.set_viewport_size({'width':1280,'height':900})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    # Watchlist and baseline compare use the same local snapshot, not live quotes.
    page.get_by_role('button', name='دیده‌بان USD', exact=True).click()
    page.locator('#only-watch').click()
    assert page.locator('#rows tr').count() == 1
    page.locator('#reset').click()
    assert page.locator('#rows tr').count() == 23
    obj = json.loads((ROOT/'data/latest.example.json').read_text())
    obj['data']['currency']['USD']['current'] /= 2
    page.locator('#baseline').set_input_files({'name':'baseline.json','mimeType':'application/json','buffer':json.dumps(obj).encode()})
    page.wait_for_function("document.querySelector('#compare-status').textContent.includes('مرجع')")
    page.locator('#search').fill('USD')
    page.locator('#group').select_option('currency')
    page.wait_for_function("document.querySelectorAll('#rows tr').length === 1")
    assert '۱۰۰' in page.locator('.delta').inner_text()
    page.locator('#clear-baseline').click()
    assert page.locator('.delta').count() == 0
    obj = json.loads((ROOT/'data/latest.example.json').read_text())
    now = datetime.now(timezone.utc)
    obj['generated_at'] = now.isoformat()
    obj['data']['currency']['USD']['source'].update(observed_at=(now-timedelta(minutes=31)).isoformat(),observation_quality='clock_label')
    page.locator('#file').set_input_files({'name':'aged.json','mimeType':'application/json','buffer':json.dumps(obj).encode()})
    page.wait_for_function("document.querySelector('#rows').textContent.includes('قدیمی')")
    page.locator('#quality').select_option('stale')
    page.wait_for_function("document.querySelectorAll('#rows tr').length === 1")
    obj['generated_at']='broken'
    page.locator('#file').set_input_files({'name':'bad-time.json','mimeType':'application/json','buffer':json.dumps(obj).encode()})
    page.wait_for_function("document.querySelector('#error').textContent.includes('حفظ')")
    assert page.locator('#rows tr').count()==1
    assert not errors, errors
    browser.close()
print('PASS: mobile/desktop layout, search, CSV, invalid file preservation, recovery, watchlist, baseline, age, timestamp')

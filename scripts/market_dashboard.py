"""Generate a portable, offline, RTL dashboard from a local JSON snapshot."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render(snapshot, output):
    obj = json.loads(Path(snapshot).read_text(encoding='utf-8'))
    if obj.get('ok') is not True or obj.get('schema') != 'bahabar-market-v1':
        raise ValueError('Not a successful BahaBar snapshot')
    # Script tag context: neutralize all markup before embedding arbitrary data.
    safe = json.dumps(obj, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    html = (ROOT / 'dashboard/template.html').read_text(encoding='utf-8').replace('__SNAPSHOT__', safe, 1)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding='utf-8')

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('snapshot', type=Path)
    p.add_argument('--output', type=Path, default=Path('build/dashboard.html'))
    args = p.parse_args()
    render(args.snapshot, args.output)

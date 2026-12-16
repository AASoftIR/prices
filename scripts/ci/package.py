"""Package actual Python source, not a fabricated market snapshot."""
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / 'build/ci-dist'


def package():
    DIST.mkdir(parents=True, exist_ok=True)
    for p in DIST.iterdir():
        if p.is_file():
            p.unlink()
    archive = DIST / 'AASoftIR-prices-v11-Complete-Source.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as z:
        for p in sorted(ROOT.rglob('*')):
            rel = p.relative_to(ROOT)
            if not p.is_file() or p.is_symlink() or any(part in {'.git', 'build', '__pycache__', '.pytest_cache', '.venv', 'venv', '.env'} for part in rel.parts):
                continue
            # Only tracked project source categories, never local credentials or logs.
            if (rel.parts[0] == 'data' and len(rel.parts) == 2 and p.name in {'latest.example.json','health.example.json','history.example.json'}) or (rel.parts[0] in {'.circleci', '.github', 'scripts', 'tests', 'dashboard'} and p.suffix in {'.py','.sh','.yml','.yaml','.html','.md'}) or (len(rel.parts) == 1 and (p.suffix == '.md' or p.name in {'.gitignore', 'requirements.txt', 'requirements-dev.txt'})):
                z.write(p, rel.as_posix())
    demo = DIST / 'prices-v11-offline-dashboard-example.html'
    demo.write_bytes((ROOT / 'build/dashboard.html').read_bytes())
    files = [archive, demo]
    (DIST / 'SHA256SUMS.txt').write_text(''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in files))

if __name__ == '__main__':
    package()

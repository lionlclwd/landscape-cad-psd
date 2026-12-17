"""Install verified full-size files for the plan collection from GitHub Releases."""
import argparse
import hashlib
import json
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'assets' / 'plan-collection'
RELEASE = 'https://github.com/lionlclwd/landscape-cad-psd/releases/download/plan-collection-v1/'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def install(package, local_dir):
    name = package['name']
    print(f'Checking {name}', flush=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        staging = Path(folder)
        if local_dir:
            archive = local_dir / name
        else:
            archive = staging / name
            with urllib.request.urlopen(RELEASE + name, timeout=120) as response, archive.open('wb') as out:
                shutil.copyfileobj(response, out, length=1024 * 1024)
        if archive.stat().st_size != package['bytes'] or digest(archive) != package['sha256']:
            raise ValueError(f'Archive verification failed for {name}')
        with zipfile.ZipFile(archive) as bundle:
            for entry in bundle.infolist():
                target = ROOT / entry.filename
                if not any(target.resolve().is_relative_to(ROOT / group) for group in ('plans', 'supply')):
                    raise ValueError(f'Invalid collection path in {name}')
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = staging / 'item.tmp'
                with bundle.open(entry) as source, temporary.open('wb') as out:
                    shutil.copyfileobj(source, out, length=1024 * 1024)
                temporary.replace(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-dir', type=Path, help='Read downloaded release ZIPs from this directory')
    args = parser.parse_args()
    for package in json.loads((ROOT / 'packages.json').read_text('utf-8')):
        install(package, args.from_dir)
    count = 0
    for index in ('layers.json', 'supply.json'):
        for item in json.loads((ROOT / index).read_text('utf-8')):
            if digest(ROOT / item['path']) != item['sha256']:
                raise ValueError(f"File verification failed for {item['path']}")
            count += 1
    print(f"Verified {count} items. Open {ROOT / 'index.html'}")


if __name__ == '__main__':
    main()

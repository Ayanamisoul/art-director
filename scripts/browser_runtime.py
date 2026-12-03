"""Prepare the self-hosted browser runtime and its pinned Python wheels."""
import hashlib
import json
from pathlib import Path
from shutil import copyfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'node_modules/@bentopdf/pymupdf-wasm/assets'
OUTPUT = ROOT / 'data/browser'
VENDOR = OUTPUT / 'python'


def download(url, path, digest=None):
    if path.is_file() and (digest is None or hashlib.sha256(path.read_bytes()).hexdigest() == digest):
        return
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if digest and hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'Checksum mismatch: {path.name}')
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_bytes(data)
    temporary.replace(path)


def main():
    lock = json.loads((RUNTIME / 'pyodide-lock.json').read_text(encoding='utf-8'))
    cdn = f"https://cdn.jsdelivr.net/pyodide/v{lock['info']['version']}/full/"
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name in ('pyodide.asm.wasm', 'pyodide-lock.json'):
        copyfile(RUNTIME / name, VENDOR / name)
    for name in ('pyodide.js', 'pyodide.asm.js', 'python_stdlib.zip'):
        download(cdn + name, VENDOR / name)
    packages = {}

    def add(name):
        if name in packages:
            return
        package = lock['packages'][name]
        for dependency in package['depends']:
            add(dependency.lower().replace("_", "-"))
        filename = package['file_name']
        if (RUNTIME / filename).is_file():
            copyfile(RUNTIME / filename, VENDOR / filename)
        else:
            download(cdn + filename, VENDOR / filename, package['sha256'])
        packages[name] = name

    for name in ('pillow', 'lxml', 'fonttools', 'pydantic', 'anyio'):
        add(name)
    pymupdf, = RUNTIME.glob('pymupdf-*.whl')
    copyfile(pymupdf, VENDOR / pymupdf.name)
    packages['pymupdf'] = pymupdf.name
    for name, version in {'fastapi': '0.115.12', 'starlette': '0.46.2',
                          'python-multipart': '0.0.26', 'python-pptx': '1.0.2',
                          'XlsxWriter': '3.2.9'}.items():
        with urlopen(f'https://pypi.org/pypi/{name}/{version}/json', timeout=60) as response:
            release = json.load(response)
        wheel = next(item for item in release['urls'] if item['filename'].endswith('-none-any.whl'))
        filename = wheel['filename']
        download(wheel['url'], VENDOR / filename, wheel['digests']['sha256'])
        packages[name] = filename
    (OUTPUT / 'packages.json').write_text(json.dumps(list(packages.values())), encoding='utf-8')


if __name__ == '__main__':
    main()

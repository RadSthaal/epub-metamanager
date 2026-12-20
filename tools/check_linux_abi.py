"""Inspect a trusted extracted Linux app tree with binutils. Never load its code."""
import argparse
import re
import subprocess
from pathlib import Path


def check(directory, maximum=(2, 35)):
    inspected = {}
    bundled_libstdcpp = []
    for path in sorted(directory.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name == 'libstdc++.so.6' or path.name.startswith('libstdc++.so.6.'):
            bundled_libstdcpp.append(str(path.relative_to(directory)))
        with path.open('rb') as binary:
            if binary.read(4) != b'\x7fELF':
                continue
        versions = subprocess.run(
            ['readelf', '--version-info', str(path.resolve())],
            capture_output=True, check=True, text=True,
        ).stdout
        requirements = [tuple(map(int, pair)) for pair in re.findall(r'GLIBC_(\d+)\.(\d+)', versions)]
        inspected[path.relative_to(directory)] = max(requirements, default=(0, 0))

    if not inspected or max(inspected.values()) == (0, 0):
        raise ValueError('No versioned Linux ELF files found')
    failures = [f'{p} requires GLIBC_{v[0]}.{v[1]}' for p, v in inspected.items() if v > maximum]
    if bundled_libstdcpp:
        failures.extend(f'{p} bundles libstdc++.so.6 (should use system C++ runtime)' for p in bundled_libstdcpp)
    if failures:
        raise ValueError('\n'.join(failures))
    return len(inspected), max(inspected.values())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    count, highest = check(parser.parse_args().directory)
    print(f'{count} ELF files inspected. Highest GLIBC requirement {highest[0]}.{highest[1]}.')

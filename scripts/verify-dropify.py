#!/usr/bin/env python3
"""Validate the cumulative Dropify archive offline without installing it."""
import argparse
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUITES = ('test-dropify-hardening.php', 'test-dropify-dispatch.php', 'test-dropify-hpos.php')


def verify_offset(root, php):
    source = (root / 'clasess/tables/Product_List.php').read_text()
    block = re.search(
        r'\$startData\s*=\s*0\s*;\s*'
        r'if\s*\(\s*\$current_page\s*>\s*1\s*\)\s*'
        r'\{\s*\$startData\s*=\s*'
        r'\(\(\$current_page - 1\) \* \$per_page\);\s*\}',
        source)
    if not block:
        raise RuntimeError('Unexpected offset calculation')
    test = """
    foreach ([[1,10,0],[2,10,10],[3,10,20],[100,10,990],
              [1000,10,9990],[2,20,20],[3,20,40]] as $case) {
        [$current_page,$per_page,$expected] = $case;
    """ + block.group(0) + """
        if ($startData !== $expected) { exit(1); }
    }
    echo "7 offset cases passed\\n";
    """
    subprocess.run([php, '-r', test], check=True, timeout=10)


def verify(original, php, catalog_only=False, zero_based_offset=False):
    with tempfile.TemporaryDirectory(prefix='bakata-dropify-') as temp:
        work = Path(temp)
        patched = work / 'patched.zip'
        subprocess.run([sys.executable, str(REPO / 'scripts/harden-dropify.py'), str(original.resolve()), str(patched)] + (['--catalog-only'] if catalog_only else []) + (['--zero-based-offset'] if zero_based_offset else []), check=True)
        with zipfile.ZipFile(patched) as archive:
            # Output is generated from the exact hash-pinned input archive.
            archive.extractall(work / 'source')
        root = work / 'source/wc-dropi-integration'
        files = sorted(root.rglob('*.php'))
        if len(files) != 35:
            raise RuntimeError('Unexpected PHP file count')
        for path in files:
            subprocess.run([php, '-l', str(path)], check=True, stdout=subprocess.DEVNULL)
        print(f'{len(files)} PHP files linted', flush=True)
        for suite in SUITES + (('test-dropify-catalog-bridge.php',) if catalog_only else ()):
            subprocess.run([php, str(REPO / 'scripts' / suite), str(root)], check=True)
        if zero_based_offset:
            verify_offset(root, php)
        if catalog_only:
            for scenario in ('ok','page2','production','get','denied','nonce','expired','scope','host','missing',
                             'db-failure','transport','403','429','302','malformed','oversized','cardinality'):
                subprocess.run([php, str(REPO / 'scripts/test-dropify-catalog-operational.php'), str(root), scenario],
                               check=True, timeout=10)
    print('Cumulative offline validation passed; no plugin installed.', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('original', type=Path)
    parser.add_argument('--php', default='php')
    parser.add_argument('--catalog-only', action='store_true')
    parser.add_argument('--zero-based-offset', action='store_true')
    args = parser.parse_args()
    verify(args.original, args.php, args.catalog_only, args.zero_based_offset)

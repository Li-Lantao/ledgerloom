#!/usr/bin/env python3
"""Deterministically install a LedgerLoom Package directory or zip into a version root.

Works both from the source repo (scripts/install-package.py, implementation
loaded from domain-extensions/) and from an installed/deployed core artifact
(install-package.py + bootstrap/ledgerloom_package_tools/).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _add_impl_path() -> None:
    candidates = [
        HERE.parent / 'domain-extensions' / 'ledgerloom-package-tools' / 'src',  # repo scripts/
        HERE / 'bootstrap',  # core artifact root
    ]
    for cand in candidates:
        if (cand / 'ledgerloom_package_tools' / 'package_tools.py').is_file():
            sys.path.insert(0, str(cand))
            return
    raise SystemExit('找不到 ledgerloom_package_tools 实现（仓库源码或制品 bootstrap/）')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--prefix', default=str(Path.home() / '.local/share/ledgerloom'))
    ap.add_argument('--package', required=True, help='LedgerLoom Package directory or zip')
    ap.add_argument('--root', default='')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    _add_impl_path()
    from ledgerloom_package_tools.package_tools import run
    root = a.root or str(Path(a.prefix) / 'current')
    return run(['install', a.package, '--root', root] + (['--dry-run'] if a.dry_run else []))


if __name__ == '__main__':
    raise SystemExit(main())

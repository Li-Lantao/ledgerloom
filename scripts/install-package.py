#!/usr/bin/env python3
"""Deterministically install a LedgerLoom Package zip into the current version root."""
from __future__ import annotations
import argparse, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'domain-extensions/ledgerloom-package-tools/src'))
from ledgerloom_package_tools.package_tools import run
def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--prefix',default=str(Path.home()/'.local/share/ledgerloom')); ap.add_argument('--package',required=True); ap.add_argument('--root',default=''); ap.add_argument('--dry-run',action='store_true'); a=ap.parse_args()
 root=a.root or str(Path(a.prefix)/'current')
 return run(['install',a.package,'--root',root]+(['--dry-run'] if a.dry_run else []))
if __name__=='__main__': raise SystemExit(main())

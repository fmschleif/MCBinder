#!/usr/bin/python3
"""Remove disposable bytecode/build output; retain all logs and test data."""
from pathlib import Path
import shutil
ROOT=Path(__file__).resolve().parents[1]
for p in ROOT.rglob('__pycache__'):
    if '.git' not in p.parts and '.venv' not in p.parts:shutil.rmtree(p)
# Wine prefixes contain diagnostics and may belong to a running test: retain them.
build=ROOT/'build'
if build.exists():
    for p in build.iterdir():
        if p.is_file():p.unlink()
print('Removed disposable build files/bytecode; logs, images and Wine state retained.')

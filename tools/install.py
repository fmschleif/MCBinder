#!/usr/bin/python3
"""Install a user launcher only; no root, USB changes or printing."""
import argparse
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--bin-dir',type=Path,default=Path.home()/'.local/bin');p.add_argument('--install',action='store_true');a=p.parse_args()
link=a.bin_dir/'mcbinder'
print(str(link)+' -> '+str(ROOT/'mcbinder'))
if a.install:
    a.bin_dir.mkdir(parents=True,exist_ok=True)
    if link.is_symlink() and link.resolve()==ROOT/'mcbinder':pass
    elif link.exists() or link.is_symlink():raise SystemExit('Existing launcher differs; kept unchanged')
    else:link.symlink_to(ROOT/'mcbinder')
    print('Installed. Keep the project folder in place. No device was opened.')

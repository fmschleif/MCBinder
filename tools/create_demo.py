#!/usr/bin/python3
"""Create a fresh, writable test ATR without hardware access."""
from pathlib import Path
import argparse
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from demo import DemoDisk
from disk_image import encode_atr
p=argparse.ArgumentParser();p.add_argument('path',type=Path);p.add_argument('--density',choices=['sd','ed'],default='sd');a=p.parse_args()
disk=DemoDisk(enhanced=a.density=='ed')
with a.path.open('xb') as f:f.write(encode_atr(b''.join(disk.sectors.get(n,bytes(128)) for n in range(1,721 if a.density=='sd' else 1041))))

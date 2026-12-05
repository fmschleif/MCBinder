#!/usr/bin/python3
"""Exercise the direct filesystem client with real Altirra OS/SIO, no USB."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from altirra_backend import AltirraHost,DEFAULT_EXE
from lotharek.client import DiskClient
from disk_image import encode_atr,quick_format
from demo import DemoDisk
from adaptive import AdaptiveDiskFS


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--altirra',type=Path,default=DEFAULT_EXE);p.add_argument('--format-only',action='store_true');p.add_argument('--density',choices=['sd','ed'],default='sd');p.add_argument('--output',type=Path,default=None);a=p.parse_args()
    root=Path(__file__).resolve().parents[1]
    if a.output is None:a.output=root/'reports'/('altirra-'+a.density+'.json')
    state=root/'build'/('altirra-'+a.density);state.mkdir(parents=True,exist_ok=True)
    disk=DemoDisk(enhanced=a.density=='ed')
    image=state/'disk.atr';image.write_bytes(encode_atr(b''.join(disk.sectors.get(n,bytes(128)) for n in range(1,721 if a.density=='sd' else 1041))))
    host=AltirraHost(image,state,a.altirra);cases=[]
    try:
        client=DiskClient(host,True)
        status=client.read_drive_status(1);cases.append(dict(case='status',hex=status.hex()))
        print('PASS: Altirra disk status '+status.hex(),flush=True)
        if not a.format_only:
            assert client.read_sector(1,360)==disk.sectors[360];cases.append(dict(case='sector360',passed=True))
            fs=AdaptiveDiskFS(client,1,state/'journals');fs.check_media(force=True)
            h=fs.open('/HELLO.TXT',os.O_RDONLY);assert fs.read('/HELLO.TXT',100,0,h)==b'JoyMC FUSE demo disk.\n';fs.release('/HELLO.TXT',h)
            cases.append(dict(case='directory-and-file-read',passed=True));print('PASS: Altirra directory and file read',flush=True)
            payload=bytes(range(251))*2
            h=fs.create('/PROBE.BIN',0o644);fs.write('/PROBE.BIN',payload,0,h);fs.flush('/PROBE.BIN',h);fs.release('/PROBE.BIN',h)
            h=fs.open('/PROBE.BIN',os.O_RDONLY);assert fs.read('/PROBE.BIN',1000,0,h)==payload;fs.release('/PROBE.BIN',h)
            cases.append(dict(case='create-write-readback',bytes=len(payload),passed=True));print('PASS: Altirra file write and readback',flush=True)
            fs.rename('/PROBE.BIN','/RENAMED.BIN');fs.unlink('/RENAMED.BIN');assert 'RENAMED.BIN' not in fs.readdir('/',0)
            cases.append(dict(case='rename-delete',passed=True));print('PASS: Altirra rename/delete',flush=True)
            client.write_raw_sectors_verified(1,720 if a.density=='sd' else 1040,[b'Z'*128]);cases.append(dict(case='last-physical-sector-write-readback',passed=True))
        client.format_disk(1,a.density);cases.append(dict(case='physical-format-command',passed=True));print('PASS: Altirra format command',flush=True)
        quick_format(client,1,a.density);cases.append(dict(case='quick-format-metadata-write-and-readback',passed=True))
    finally:
        error=sys.exc_info()[1]
        a.output.parent.mkdir(parents=True,exist_ok=True)
        a.output.write_text(json.dumps(dict(density=a.density,cases=cases,transactions=host.number,hardware=False,passed=error is None,error=str(error) if error else None,scope='Altirra OS/DCB semantics, not FTDI USB timing'),indent=2)+'\n')
        host.close()
if __name__=='__main__':main()

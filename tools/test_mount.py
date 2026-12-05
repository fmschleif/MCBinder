#!/usr/bin/python3
"""Real FUSE over the direct SIO image model, never opens USB."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import os
ROOT=Path(__file__).resolve().parents[1]

def main():
    for density in ('sd','ed'):
        for writable in (False,True):
            with tempfile.TemporaryDirectory(prefix='mcbinder-fuse-') as td:
                base=Path(td);point=base/'mnt';point.mkdir();image=base/'disk.atr'
                subprocess.run([sys.executable,str(ROOT/'tools/create_demo.py'),str(image),'--density',density],check=True)
                original=image.read_bytes()
                with (base/'mount.log').open('w+') as log:
                    args=[sys.executable,str(ROOT/'mcbinder.py'),'mount',str(point),'--image',str(image),'--journal-dir',str(base/'journals')]
                    if writable:args+=['--write']
                    proc=subprocess.Popen(args,cwd=ROOT,stdout=log,stderr=log)
                    try:
                        for _ in range(150):
                            if os.path.ismount(point):break
                            if proc.poll() is not None:log.seek(0);raise RuntimeError(log.read())
                            time.sleep(.1)
                        assert os.path.ismount(point)
                        assert (point/'HELLO.TXT').read_bytes()==b'JoyMC FUSE demo disk.\n'
                        if writable:
                            data=bytes(range(256))*40
                            (point/'NEW.BIN').write_bytes(data)
                            assert (point/'NEW.BIN').read_bytes()==data
                            (point/'NEW.BIN').rename(point/'RENAMED.BIN')
                            (point/'RENAMED.BIN').unlink()
                        else:
                            try:(point/'BAD.TXT').write_bytes(b'wrong')
                            except OSError:pass
                            else:raise AssertionError('Read-only mount accepted a write')
                    finally:
                        if os.path.ismount(point):subprocess.run(['fusermount','-u',str(point)],check=True)
                        if proc.poll() is None:proc.terminate()
                        proc.wait(timeout=10)
                if not writable:assert image.read_bytes()==original
                print(f'PASS: direct SIO/{density} real FUSE '+('write/readback/rename/delete' if writable else 'read-only and unchanged image'),flush=True)
if __name__=='__main__':main()

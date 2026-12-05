#!/usr/bin/python3
"""Start real MC in an isolated PTY and exit via F10; image disk only."""
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
ROOT=Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory(prefix='mcbinder-mc-') as td:
        base=Path(td);point=base/'mnt';point.mkdir();image=base/'disk.atr'
        subprocess.run([sys.executable,str(ROOT/'tools/create_demo.py'),str(image)],check=True)
        master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',30,120,0,0))
        env=dict(os.environ,TERM='xterm-256color',XDG_CONFIG_HOME=str(base/'config'),XDG_CACHE_HOME=str(base/'cache'),XDG_DATA_HOME=str(base/'data'))
        proc=subprocess.Popen([sys.executable,str(ROOT/'mcbinder.py'),'mc',str(point),'--image',str(image)],stdin=slave,stdout=slave,stderr=slave,env=env,start_new_session=True)
        os.close(slave);output=bytearray()
        try:
            until=time.monotonic()+35
            while time.monotonic()<until:
                if select.select([master],[],[],.1)[0]:output.extend(os.read(master,65536))
                if b'HELLO.TXT' in output:break
                if proc.poll() is not None:raise RuntimeError('MC exited before listing: '+output.decode(errors='replace'))
            else:raise TimeoutError('MC did not display HELLO.TXT')
            assert os.path.ismount(point)
            os.write(master,b'\x1b[21~')
            for _ in range(100):
                if proc.poll() is not None:break
                if select.select([master],[],[],.1)[0]:
                    try:output.extend(os.read(master,65536))
                    except OSError:pass
            proc.wait(timeout=5)
            assert proc.returncode==0,proc.returncode
            assert not os.path.ismount(point),'Launcher left a mount behind'
            result=dict(passed=True,hardware=False,case='real MC lists HELLO.TXT; F10 exits and unmounts own FUSE session')
            (ROOT/'reports').mkdir(exist_ok=True)
            (ROOT/'reports/mc.json').write_text(json.dumps(result,indent=2)+'\n')
            print('PASS: '+result['case'],flush=True)
        finally:
            if proc.poll() is None:os.killpg(proc.pid,signal.SIGTERM);proc.wait(timeout=5)
            if os.path.ismount(point):subprocess.run(['fusermount','-u',str(point)],check=True)
            os.close(master)
if __name__=='__main__':main()

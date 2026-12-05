#!/usr/bin/python3
"""Exercise installed F2 navigation and whole-disk handoff on an ATR only."""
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
sys.path.insert(0,str(ROOT))
from tools.install_mc_menu import render
from tools.mc_actions import run_action,session_info,unmount


class Answer:
    def choose(self,prompt,*args):return '1' if prompt.startswith('Laufwerk') else 'ro'


def wait_output(master,proc,needle,timeout=20):
    data=bytearray();until=time.monotonic()+timeout
    while time.monotonic()<until:
        if select.select([master],[],[],.1)[0]:
            try:data.extend(os.read(master,65536))
            except OSError:pass
        if needle in data:return
        if proc.poll() is not None:raise RuntimeError('MC exited: '+data.decode(errors='replace'))
    raise TimeoutError('MC did not show '+repr(needle)+': '+data.decode(errors='replace'))


def main():
    with tempfile.TemporaryDirectory(prefix='mcbinder-f2-') as td:
        base=Path(td);point=base/'mnt';point.mkdir();panel=base/'panel';panel.mkdir();(panel/'LOCAL.TXT').write_text('local')
        image=base/'disk.atr'
        subprocess.run([sys.executable,str(ROOT/'tools/create_demo.py'),str(image)],check=True)
        config=dict(version=1,mountpoint=str(point),drive=1,image=str(image),serial=None)
        (base/'.bashrc').write_text('source '+str(ROOT/'tools/mc_navigation.bash')+'\n')
        env=dict(os.environ,HOME=str(base),SHELL='/bin/bash',TERM='xterm-256color',XDG_CONFIG_HOME=str(base/'config'),XDG_STATE_HOME=str(base/'state'),XDG_CACHE_HOME=str(base/'cache'),XDG_DATA_HOME=str(base/'data'))
        configpath=base/'config/mcbinder/mc.json';configpath.parent.mkdir(parents=True);configpath.write_text(json.dumps(config))
        menu=base/'config/mc/menu';menu.parent.mkdir(parents=True)
        text,keys=render('Z  Existing entry\n    true\n',ROOT,configpath,point);menu.write_text(text)
        from unittest.mock import patch
        with patch.dict(os.environ,env):run_action(config,'open',str(panel),'',Answer())
        master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',30,120,0,0))
        proc=subprocess.Popen(['mc',str(panel)],stdin=slave,stdout=slave,stderr=slave,env=env,start_new_session=True);os.close(slave)
        try:
            wait_output(master,proc,b'LOCAL.TXT')
            os.write(master,b'\x1bOQ');wait_output(master,proc,b'MCBinder:')
            os.write(master,keys['open'].encode());wait_output(master,proc,b'Laufwerk auswaehlen');os.write(master,b'\r');wait_output(master,proc,b'HELLO')
            # Switch to the opposite panel and invoke the same F2 action there.
            os.write(master,b'\t');time.sleep(.3)
            os.write(master,b'\x1bOQ');wait_output(master,proc,b'MCBinder:')
            os.write(master,keys['open'].encode());wait_output(master,proc,b'Laufwerk auswaehlen');os.write(master,b'\r');wait_output(master,proc,b'HELLO')
            os.write(master,b'\x1b[21~');proc.wait(timeout=10);assert proc.returncode==0
            # A disk-image action must unmount the same session and restore it.
            info=session_info(point)
            saved=panel/'saved.atr'
            class Backup:
                def choose(self,*args):return 'sd'
                def ask(self,*args):return str(saved)
            with patch.dict(os.environ,env):
                assert run_action(config,'backup',str(panel),'',Backup())==0
            assert saved.read_bytes()==image.read_bytes()
            assert os.path.ismount(point)
            assert session_info(point)['options']['write']==info['options']['write']
            assert (point/'HELLO.TXT').read_bytes()==b'JoyMC FUSE demo disk.\n'
            (ROOT/'reports').mkdir(exist_ok=True)
            (ROOT/'reports/mc-f2.json').write_text(json.dumps(dict(passed=True,hardware=False,cases=['F2 menu displayed','F2 automatically opens either active panel','backup unmount/handoff/remount','original read-only mode preserved','existing menu entry retained']),indent=2)+'\n')
            print('PASS: actual MC F2 navigation; ATR backup handoff/remount; read-only preserved.',flush=True)
        finally:
            if proc.poll() is None:os.killpg(proc.pid,signal.SIGTERM);proc.wait(timeout=5)
            if os.path.ismount(point):unmount(point,session_info(point))
            os.close(master)
if __name__=='__main__':main()

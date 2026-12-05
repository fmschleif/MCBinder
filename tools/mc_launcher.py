"""Own one mount for an interactive MC session; never reuse an unknown mount."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]


def launch(a):
    if not shutil.which('mc'):raise RuntimeError('Install midnight commander: sudo apt install mc')
    point=a.path.resolve()
    if not point.is_dir() or any(point.iterdir()) or os.path.ismount(point):raise ValueError('Use an existing empty, unmounted directory')
    args=[sys.executable,str(ROOT/'mcbinder.py'),'mount',str(point),'--drive',str(a.drive)]
    for name in ('image','serial','device','log','journal_dir'):
        value=getattr(a,name,None)
        if value is not None:args+=['--'+name.replace('_','-'),str(value)]
    for name in ('execute','write','early_inverted_rts'):
        if getattr(a,name,False):args+=['--'+name.replace('_','-')]
    logdir=ROOT/'logs';logdir.mkdir(exist_ok=True,mode=0o700)
    logfile=logdir/f'mount-{time.time_ns()}.log'
    with logfile.open('xb') as log:proc=subprocess.Popen(args,cwd=ROOT,stdout=log,stderr=log)
    try:
        until=time.monotonic()+120
        while time.monotonic()<until:
            if os.path.ismount(point):break
            if proc.poll() is not None:raise RuntimeError('Mount failed; see '+str(logfile))
            time.sleep(.1)
        else:raise TimeoutError('Mount startup timed out; see '+str(logfile))
        return subprocess.run(['mc',str(point)],cwd=ROOT).returncode
    finally:
        if os.path.ismount(point):
            result=subprocess.run(['fusermount','-u',str(point)],capture_output=True,text=True)
            if result.returncode:
                print('Mount remains active; close editors/copies, then fusermount -u '+str(point),file=sys.stderr)
                # Do not terminate an active filesystem while it has open files.
                raise RuntimeError(result.stderr.strip())
        if proc.poll() is None:proc.terminate()
        proc.wait(timeout=10)

"""Exclusive hardware or image sessions; hardware access is always explicit."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import json
import os
import subprocess
import time
from .client import DiskClient
from .sio import SIOHost

ROOT=Path(__file__).resolve().parents[1]


class Journal:
    def __init__(self,path):
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.stream=os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w')
    def __call__(self,**value):
        self.stream.write(json.dumps(dict(time=time.time(),**value))+'\n');self.stream.flush();os.fsync(self.stream.fileno())
    def close(self):self.stream.close()


@contextmanager
def session(*, image=None, writable=False, execute=False, serial=None, device=None, early=False, log=None):
    with ExitStack() as stack:
        report=Journal(log) if log else lambda **kw:None
        if log:stack.callback(report.close)
        if image:
            from .image import ImageWire
            wire=ImageWire(image,writable)
        else:
            if not execute:raise ValueError('Hardware requires --execute; use --image for offline tests')
            active=subprocess.run(['systemctl','is-active','--quiet','atari1029pd-ipp'],capture_output=True)
            if active.returncode==0:raise RuntimeError('Stop atari1029pd-ipp before using the shared Lotharek adapter')
            from .devices import discover, select_adapter, rediscover
            from .transport import device_lock, switch_mode, SerialWire
            adapter=select_adapter(discover(),serial=serial,port=device)
            stack.enter_context(device_lock(adapter.serial))
            switch_mode(ROOT,adapter,'1050',report)
            wire=SerialWire(rediscover(adapter.serial),report,early=early)
        stack.callback(wire.close)
        host=SIOHost(wire,report,**({'sleep':lambda _:None} if image else {}))
        yield DiskClient(host,writable)

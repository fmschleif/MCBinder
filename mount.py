#!/usr/bin/python3
"""FUSE adapter shared by image simulation and direct Lotharek sessions."""
import argparse
from contextlib import contextmanager
import errno
import logging
import os
from pathlib import Path
import sys
import threading
import time
from adaptive import AdaptiveDiskFS
from readonly import ReadOnlyDiskFS
from media_info import MediaNotReady
from lotharek.session import session
from copy_control import CopyControl


def prepare_media(fs):
    try:fs.check_media(force=True)
    except MediaNotReady:
        logging.warning('Mount will remain active; insert supported disk and refresh after media-check interval')


def run_mount(a):
    point=Path(a.path)
    if not point.is_dir() or any(point.iterdir()):raise ValueError('Mountpoint must exist and be empty')
    if not Path('/dev/fuse').exists():raise RuntimeError('/dev/fuse unavailable')
    sys.path.insert(0,str(Path(__file__).parent/'vendor'))
    from fuse import FUSE,Operations,FuseOSError,_libfuse
    import ctypes
    _libfuse.fuse_interrupted.restype=ctypes.c_int
    _libfuse.fuse_interrupted.argtypes=[]
    lock=threading.RLock()
    fsclass=AdaptiveDiskFS if a.write else ReadOnlyDiskFS
    @contextmanager
    def client_session():
        if getattr(a,'demo',False):
            from demo import DemoDisk
            kwargs={}
            if getattr(a,'demo_mydos',False):kwargs['mydos']=True
            if getattr(a,'demo_ed',False):kwargs['enhanced']=True
            disk=DemoDisk(**kwargs)
            disk.write_protected=getattr(a,'demo_write_protected',False)
            yield disk
        else:
            with session(image=a.image,writable=a.write,execute=a.execute,serial=a.serial,device=a.device,early=a.early_inverted_rts,log=a.log) as disk:yield disk
    with client_session() as client:
        if getattr(a,'timing',False):
            from profiling import TimedClient
            client=TimedClient(client)
        class MountedFS(fsclass,Operations):
            def __call__(self,operation,*values):
                with lock:
                    cancellable=operation in ('open','read','flush','fsync','truncate')
                    if cancellable:control.begin()
                    try:return Operations.__call__(self,operation,*values)
                    except OSError as exc:raise FuseOSError(exc.errno or errno.EIO)
                    except Exception:
                        logging.exception('Filesystem operation failed: %s',operation)
                        raise FuseOSError(errno.EIO)
                    finally:
                        if cancellable:control.end()
        journals=Path(getattr(a,'journal_dir',None) or Path.home()/'.local/state/mcbinder/journals')
        fs=MountedFS(client,a.drive,journals,media_interval=getattr(a,'media_check_interval',5),exact_sizes=False)
        info=dict(version=1,pid=os.getpid(),mountpoint=str(point.resolve()),options={k:str(v) if isinstance(v,Path) else v for k,v in vars(a).items()})
        control=CopyControl(str(point.resolve()),info=info)
        fs.cancel_requested=lambda:control.event.is_set() or bool(_libfuse.fuse_interrupted())
        try:
            prepare_media(fs)
            print('MCBinder mount: '+str(point.resolve())+(' (read/write)' if a.write else ' (read-only)'),flush=True)
            FUSE(fs,str(point.resolve()),foreground=True,nothreads=False,attr_timeout=0,entry_timeout=0,negative_timeout=0,direct_io=True,max_read=4096,fsname='mcbinder',auto_unmount=True,ro=not a.write)
        finally:control.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('path',type=Path);p.add_argument('--image',type=Path)
    p.add_argument('--execute',action='store_true');p.add_argument('--serial');p.add_argument('--device');p.add_argument('--early-inverted-rts',action='store_true')
    p.add_argument('--drive',type=int,default=1,choices=range(1,9))
    p.add_argument('--write',action='store_true');p.add_argument('--read-only',action='store_true')
    p.add_argument('--demo',action='store_true');p.add_argument('--demo-mydos',action='store_true');p.add_argument('--demo-ed',action='store_true');p.add_argument('--demo-write-protected',action='store_true')
    p.add_argument('--journal-dir',type=Path);p.add_argument('--media-check-interval',type=float,default=5)
    p.add_argument('--log',type=Path);p.add_argument('--timing',action='store_true')
    a=p.parse_args();a.demo=a.demo or a.demo_mydos or a.demo_ed
    # Demo smoke tests exercise writable FUSE without USB. Real sessions opt in.
    a.write=(a.write or a.demo) and not a.read_only
    if not a.demo and not a.image and not a.execute:p.error('Hardware requires --execute')
    logging.basicConfig(level=logging.INFO)
    return run_mount(a)

if __name__=='__main__':main()

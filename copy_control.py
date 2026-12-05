"""Owner-only local cancellation channel, independent of blocked MC keyboard input."""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import threading


def endpoint(mountpoint):
    folder = Path('/tmp') / f'joymc-control-{os.getuid()}'
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f'unsafe control directory: {folder}')
    absolute = os.path.abspath(mountpoint)
    # Resolve the host-side parent only; cancellation must not stat the busy mount.
    canonical = os.path.join(os.path.realpath(os.path.dirname(absolute)), os.path.basename(absolute))
    key = hashlib.sha256(canonical.encode()).hexdigest()[:24]
    return folder / (key + '.sock')


class CopyControl:
    def __init__(self, mountpoint, info=None):
        self.info = info
        self.path = endpoint(mountpoint)
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.active = False
        self.stopping = threading.Event()
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # Serialize startup and hold ownership until the endpoint is removed.
        self.owner_lock = self.path.with_suffix('.lock').open('a')
        try:
            fcntl.flock(self.owner_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.path.exists():
                if not stat.S_ISSOCK(self.path.lstat().st_mode):
                    raise RuntimeError('Invalid mount control endpoint')
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1)
                    try: probe.connect(str(self.path))
                    except OSError as exc:
                        if exc.errno not in (errno.ECONNREFUSED, errno.ENOENT): raise
                    else: raise RuntimeError('Mount control session is still active')
                if os.path.ismount(mountpoint):
                    raise RuntimeError('Mount is still active; unmount before recovery')
                self.path.unlink(missing_ok=True)
            self.socket.bind(str(self.path))
        except BaseException:
            self.socket.close(); self.owner_lock.close()
            raise
        self.socket.listen(4)
        self.socket.settimeout(.2)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def begin(self):
        with self.lock:
            self.event.clear()
            self.active = True

    def end(self):
        with self.lock:
            self.active = False
            self.event.clear()

    def serve(self):
        while not self.stopping.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(1)
                try:
                    request = conn.recv(32)
                    if request == b'info\n' and self.info is not None:
                        conn.sendall(json.dumps(self.info).encode() + b'\n')
                        continue
                    if request != b'cancel\n':
                        conn.sendall(b'Invalid request\n')
                        continue
                    with self.lock:
                        if self.active:
                            self.event.set()
                            reply = b'Cancellation requested; current command finishes first. A metadata commit already started will finish.\n'
                        else:
                            reply = b'No active copy to cancel.\n'
                    conn.sendall(reply)
                except OSError:
                    pass

    def close(self):
        self.stopping.set()
        self.socket.close()
        self.thread.join(timeout=2)
        self.path.unlink(missing_ok=True)
        self.owner_lock.close()

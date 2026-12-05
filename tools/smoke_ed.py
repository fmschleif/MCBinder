"""Real FUSE DOS 2.5 writes and physical-protection fallback on volatile disks."""
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
for protected in (False, True):
    with tempfile.TemporaryDirectory(prefix='joymc-ed-smoke-') as folder:
        base = Path(folder)
        mount = base/'mnt'; mount.mkdir()
        with (base/'mount.log').open('w+') as log:
            args = [sys.executable, str(root/'mount.py'), str(mount), '--demo-ed',
                    '--journal-dir', str(base/'journals')]
            if protected: args.append('--demo-write-protected')
            process = subprocess.Popen(args, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    if os.path.ismount(mount): break
                    if process.poll() is not None:
                        log.seek(0); raise RuntimeError(log.read())
                    time.sleep(.1)
                if not os.path.ismount(mount):
                    log.seek(0)
                    raise AssertionError('mount timed out: '+log.read(6000))
                assert (mount/'HELLO.TXT').read_bytes() == b'JoyMC FUSE demo disk.\n'
                if protected:
                    try:
                        (mount/'HELLO.TXT').unlink()
                        raise AssertionError('write-protected delete succeeded')
                    except OSError as exc:
                        assert exc.errno == errno.EROFS, exc
                    assert (mount/'HELLO.TXT').read_bytes() == b'JoyMC FUSE demo disk.\n'
                    assert not list((base/'journals').glob('*.jsonl'))
                    print('PASS: physically protected ED disk auto-falls back to readable EROFS mount.')
                else:
                    data = b'E' * (708*125)
                    (mount/'RAIN_MAN.HLP').write_bytes(data)
                    assert (mount/'RAIN_MAN.HLP').read_bytes() == data
                    (mount/'RAIN_MAN.HLP').write_bytes(b'edited')
                    (mount/'RAIN_MAN.HLP').rename(mount/'NEW.HLP')
                    assert (mount/'NEW.HLP').read_bytes() == b'edited'
                    (mount/'NEW.HLP').unlink()
                    assert os.statvfs(mount).f_bfree == 1009
                    print('PASS: ED boundary-crossing create/read/overwrite/rename/delete and free counts through real FUSE.')
            finally:
                if os.path.ismount(mount): subprocess.run(['fusermount', '-u', str(mount)], check=True)
                if process.poll() is None: process.terminate()
                process.wait(timeout=10)
                if process.returncode not in (0, -15):
                    log.seek(0); print(log.read())

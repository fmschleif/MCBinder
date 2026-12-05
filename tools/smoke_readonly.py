"""Real read-only FUSE mount of a volatile demo; never opens serial hardware."""
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='joymc-readonly-smoke-') as folder:
    base = Path(folder)
    mount = base/'mnt'
    mount.mkdir()
    with (base/'mount.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, str(root/'mount.py'), str(mount),
                                    '--demo', '--read-only', '--journal-dir', str(base/'journals')],
                                   stdout=log, stderr=log)
        try:
            for _ in range(100):
                if os.path.ismount(mount):
                    break
                if process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                time.sleep(.1)
            assert os.path.ismount(mount), 'mount timed out'
            source = mount/'HELLO.TXT'
            assert source.read_bytes() == b'JoyMC FUSE demo disk.\n'
            subprocess.run(['cp', str(source), str(base/'copied.txt')], check=True)
            assert (base/'copied.txt').read_bytes() == source.read_bytes()
            for action in (lambda: source.write_bytes(b'wrong'), lambda: source.unlink(),
                           lambda: source.rename(mount/'NEW.TXT'), lambda: (mount/'DIR').mkdir()):
                try:
                    action()
                    raise AssertionError('write operation accepted')
                except OSError as exc:
                    assert exc.errno == errno.EROFS, exc
            assert not (base/'journals').exists()
            print('PASS: real read-only FUSE mount, exact copy out, writes refused, no journals.')
        finally:
            if os.path.ismount(mount):
                subprocess.run(['fusermount', '-u', str(mount)], check=True)
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


# Exercise the real mount entry point with a removable simulated disk. The
# control file exists only inside this temporary test; no production option or
# serial-device hook is needed.
for read_only in (False, True):
    with tempfile.TemporaryDirectory(prefix='joymc-media-recovery-') as folder:
        base = Path(folder)
        mount = base/'mnt'
        mount.mkdir()
        state = base/'state'
        state.write_text('unsupported')
        wrapper = '''
import os
from pathlib import Path
import demo
OriginalDemo = demo.DemoDisk
class RemovableDemo(OriginalDemo):
    def __init__(self):
        super().__init__()
        self.good_header = self.sectors[360]
    def read_sector(self, drive, sector):
        state = Path(os.environ['JOYMC_TEST_MEDIA_STATE']).read_text()
        if state == 'absent':
            raise OSError('simulated disk removal')
        self.sectors[360] = bytes(128) if state == 'unsupported' else self.good_header
        return super().read_sector(drive, sector)
demo.DemoDisk = RemovableDemo
import mount
mount.main()
'''
        args = [sys.executable, '-c', wrapper, str(mount), '--demo',
                '--media-check-interval', '1', '--journal-dir', str(base/'journals')]
        if read_only:
            args.append('--read-only')
        with (base/'mount.log').open('w+') as log:
            process = subprocess.Popen(args, cwd=root, stdout=log, stderr=log,
                                       env=dict(os.environ, JOYMC_TEST_MEDIA_STATE=str(state)))
            def await_listing(expect_error):
                for _ in range(100):
                    assert process.poll() is None, 'mount exited during media recovery'
                    try:
                        names = os.listdir(mount)
                    except OSError as exc:
                        assert exc.errno == errno.EIO, exc
                        if expect_error:
                            return
                    else:
                        if not expect_error and 'HELLO.TXT' in names:
                            return
                    time.sleep(.05)
                log.seek(0)
                raise AssertionError('media recovery timed out: ' + log.read())
            try:
                for _ in range(100):
                    if os.path.ismount(mount):
                        break
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read())
                    time.sleep(.05)
                assert os.path.ismount(mount), 'unsupported media prevented mount'
                assert mount.is_dir(), 'root must remain accessible'
                await_listing(True)
                state.write_text('supported')
                await_listing(False)
                assert (mount/'HELLO.TXT').read_bytes() == b'JoyMC FUSE demo disk.\n'
                state.write_text('absent')
                await_listing(True)
                state.write_text('supported')
                await_listing(False)
                assert (mount/'HELLO.TXT').read_bytes() == b'JoyMC FUSE demo disk.\n'
                assert not (base/'journals').exists()
                log.flush()
                log.seek(0)
                messages = log.read()
                assert 'Unknown disk format' in messages
                assert 'Mount will remain active' in messages
                mode = 'read-only' if read_only else 'read/write'
                print(f'PASS: {mode} mount survives unsupported startup, swap, removal and reinsertion.')
            finally:
                if os.path.ismount(mount):
                    subprocess.run(['fusermount', '-u', str(mount)], check=True)
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)

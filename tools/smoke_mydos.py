"""Exercise nested MyDOS paths on real FUSE, using only a volatile disk."""
import errno
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='joymc-mydos-smoke-') as folder:
    base = Path(folder)
    mount = base/'mnt'
    mount.mkdir()
    with (base/'mount.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, str(root/'mount.py'), str(mount),
                                    '--demo-mydos', '--journal-dir', str(base/'journals')], stdout=log, stderr=log)
        try:
            for _ in range(100):
                if os.path.ismount(mount): break
                if process.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read())
                time.sleep(.1)
            if not os.path.ismount(mount):
                log.seek(0)
                raise AssertionError('mount timed out: '+log.read(6000))
            docs = mount/'DOCS'
            docs.mkdir()
            assert docs.is_dir()
            assert not list(docs.iterdir())
            path = docs/'NOTE.TXT'
            path.write_bytes(b'MyDOS through real FUSE\n' * 20)
            assert path.read_bytes() == b'MyDOS through real FUSE\n' * 20
            path.write_bytes(b'edited')
            assert path.read_bytes() == b'edited'
            path.rename(docs/'NEW.TXT')
            try:
                docs.rmdir()
                raise AssertionError('nonempty directory removed')
            except OSError as exc:
                assert exc.errno == errno.ENOTEMPTY
            nested = docs/'NESTED'
            nested.mkdir()
            (nested/'FILE.TXT').write_bytes(b'nested file')
            assert (nested/'FILE.TXT').read_bytes() == b'nested file'
            (nested/'FILE.TXT').unlink()
            nested.rmdir()
            (docs/'NEW.TXT').unlink()
            docs.rmdir()
            assert not docs.exists()
            assert (mount/'HELLO.TXT').read_bytes() == b'JoyMC FUSE demo disk.\n'
            print('PASS: real FUSE mkdir, directory listing, create/read/overwrite/rename/delete inside directory, rmdir, nested directories.')
        finally:
            if os.path.ismount(mount): subprocess.run(['fusermount', '-u', str(mount)], check=True)
            if process.poll() is None: process.terminate()
            process.wait(timeout=10)
            if process.returncode not in (0, -15):
                log.seek(0)
                print(log.read())


# Cold directory trees: test actual kernel callbacks and on-demand navigation,
# independently of the warm caches created by the write roundtrip above.
wrapper = '''
import sys
sys.path.insert(0, 'tests')
from test_lazy_directories import tree_disk
import demo
def crc_disk(**kwargs):
    disk = tree_disk()[0]
    disk.verify_directory = disk.verify_metadata
    return disk
demo.DemoDisk = crc_disk
import mount
mount.main()
'''
sys.path.insert(0, str(root/'tests'))
sys.path.insert(0, str(root))
from test_lazy_directories import tree_disk
_, starts = tree_disk()

for mode in ([], ['--read-only']):
    with tempfile.TemporaryDirectory(prefix='joymc-cold-directories-') as folder:
        base = Path(folder)
        mount = base/'mnt'
        mount.mkdir()
        with (base/'mount.log').open('w+') as log:
            process = subprocess.Popen([sys.executable, '-c', wrapper, str(mount),
                                        '--demo', '--timing', '--media-check-interval', '1', *mode],
                                       cwd=root, stdout=log, stderr=log)
            def directory_reads():
                log.seek(0)
                return [int(value) for value in re.findall(r'DISK read_sectors\s+D\d+ sector=(\d+)', log.read())]
            try:
                deadline = time.monotonic()+10
                while not os.path.ismount(mount) and time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError('cold-tree mount exited')
                    time.sleep(.05)
                assert os.path.ismount(mount), 'cold-tree mount timed out'
                for path in mount.iterdir():
                    path.stat()
                assert set(directory_reads()) == {361}, directory_reads()
                before = len(directory_reads())
                nested = mount/'ONE'/'NEST'
                assert [p.name for p in nested.iterdir()] == ['DEEP.TXT']
                assert (nested/'DEEP.TXT').stat().st_size == 125
                assert directory_reads()[before:] == [starts['ONE'], starts['ONE/NEST']]
                time.sleep(1.1)
                before = len(directory_reads())
                list(mount.iterdir())
                assert not directory_reads()[before:], directory_reads()[before:]
                list(nested.iterdir())
                assert not directory_reads()[before:], directory_reads()[before:]
                log.seek(0)
                crc_checks = [int(value) for value in re.findall(
                    r'DISK verify_directory\s+D\d+ sector=(\d+)', log.read())]
                assert crc_checks.count(starts['ONE']) >= 2, crc_checks
                assert crc_checks.count(starts['ONE/NEST']) >= 2, crc_checks
                if '--mc' in sys.argv:
                    import pexpect
                    config = base/'config'
                    (config/'mc').mkdir(parents=True)
                    (config/'mc'/'ini').write_text('[Midnight-Commander]\n')
                    env = dict(os.environ, TERM='xterm', LC_ALL='C', XDG_CONFIG_HOME=str(config))
                    child = pexpect.spawn('mc', ['-u', str(nested), str(base)], env=env,
                                          encoding='utf8', timeout=15, dimensions=(35, 140))
                    try:
                        child.expect('DEEP.TXT')
                        child.send('\x1bOF')  # End selects the only file.
                        child.send('\x1b[15~')  # F5
                        child.expect('Copy')
                        child.send('\r')
                        deadline = time.monotonic()+15
                        target = base/'DEEP.TXT'
                        while time.monotonic() < deadline:
                            try:
                                child.read_nonblocking(65536, timeout=.1)
                            except pexpect.TIMEOUT:
                                pass
                            if target.exists() and target.read_bytes() == b'content':
                                break
                        else:
                            raise AssertionError('MC nested copy did not finish byte-exactly')
                        child.send('\x1b[21~')  # F10, no error dialog should remain.
                        child.expect(pexpect.EOF)
                    finally:
                        child.close(force=True)
                    print('PASS: actual MC F5 copies previously unopened nested file byte-exactly.')
                assert (nested/'DEEP.TXT').read_bytes() == b'content'
                assert starts['TWO'] not in directory_reads()
                assert starts['THREE'] not in directory_reads()
                print(f'PASS: {mode or ["writable"]}: real FUSE cold root has no child reads; '
                      'nested navigation checks only its ancestors; exact file contents.')
            except Exception:
                log.seek(0)
                print(log.read())
                raise
            finally:
                if os.path.ismount(mount):
                    subprocess.run(['fusermount', '-u', str(mount)], check=True)
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)

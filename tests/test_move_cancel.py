import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from demo import DemoDisk
from filesystem import DiskFS
from dos2 import read_file
from dos2_write import audit_snapshot
from inspect_disk import load_journal


class MoveCancelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = DemoDisk()
        self.fs = DiskFS(self.disk, 2, self.temp.name)

    def create(self, name, payload):
        fh = self.fs.create('/'+name, 0o644)
        self.fs.write('/'+name, payload, 0, fh)
        self.fs.flush('/'+name, fh)
        self.fs.release('/'+name, fh)

    def test_move_overwrite_same_and_different_directory_sectors(self):
        for i in range(9): self.create(f'F{i}.TXT', bytes([65+i])*300)
        for source, target in [('F0.TXT','F1.TXT'), ('F8.TXT','F2.TXT')]:
            payload = read_file(self.disk, 2, source)
            before_free = self.fs.statfs('/')['f_bfree']
            before = len(self.disk.writes)
            self.fs.rename('/'+source, '/'+target)
            self.assertEqual(read_file(self.disk, 2, target), payload)
            self.assertNotIn(source, self.fs.readdir('/', 0))
            self.assertEqual(self.fs.statfs('/')['f_bfree'], before_free+3)
            self.assertTrue(all(360 <= n <= 368 for n in self.disk.writes[before:]))
            audit_snapshot(self.disk.sectors)
        for path in Path(self.temp.name).glob('*.jsonl'):
            self.assertEqual(load_journal(path)['state'], 'complete')

    def test_locked_and_open_target_rejected(self):
        self.create('DEST.TXT', b'old')
        self.fs.chmod('/DEST.TXT', 0o444)
        with self.assertRaises(OSError) as e: self.fs.rename('/HELLO.TXT', '/DEST.TXT')
        self.assertEqual(e.exception.errno, errno.EACCES)
        self.fs.chmod('/DEST.TXT', 0o644)
        fh = self.fs.open('/DEST.TXT', os.O_RDONLY)
        with self.assertRaises(OSError) as e: self.fs.rename('/HELLO.TXT', '/DEST.TXT')
        self.assertEqual(e.exception.errno, errno.EBUSY)
        self.fs.release('/DEST.TXT', fh)

    def test_cancel_free_data_writes_preserves_old_file_and_mount(self):
        for path in ('/NEW.TXT', '/HELLO.TXT'):
            original = dict(self.disk.sectors)
            fh = self.fs.create(path, 0o644) if path == '/NEW.TXT' else self.fs.open(path, os.O_WRONLY | os.O_TRUNC)
            self.fs.write(path, b'X'*2500, 0, fh)
            before = len(self.disk.writes)
            self.fs.cancel_requested = lambda: len(self.disk.writes) >= before+2
            with self.assertRaises(OSError) as e: self.fs.flush(path, fh)
            self.assertEqual(e.exception.errno, errno.EINTR)
            self.fs.release(path, fh)
            self.fs.cancel_requested = lambda: False
            self.assertFalse(self.fs.failed)
            self.assertEqual({n:self.disk.sectors[n] for n in range(360,369)}, {n:original[n] for n in range(360,369)})
            self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), b'JoyMC FUSE demo disk.\n')
            audit_snapshot(self.disk.sectors)
        states = [load_journal(p)['state'] for p in Path(self.temp.name).glob('*.jsonl')]
        self.assertEqual(states, ['cancelled']*2)
        self.create('AFTER.TXT', b'works')

    def test_cancel_during_commit_finishes_consistently(self):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', b'new', 0, fh)
        self.fs.cancel_requested = lambda: 360 in self.disk.writes
        self.fs.flush('/HELLO.TXT', fh)
        self.fs.release('/HELLO.TXT', fh)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), b'new')
        audit_snapshot(self.disk.sectors)

    def test_rename_write_failure_stops_mount_without_freeing_target_early(self):
        self.create('DEST.TXT', b'old')
        original_write = self.disk.write_sector
        before = len(self.disk.writes)
        def fail_allocation(drive, sector, data):
            if sector == 360: raise RuntimeError('simulated allocation failure')
            return original_write(drive, sector, data)
        old_vtoc = self.disk.sectors[360]
        with patch.object(self.disk, 'write_sector', side_effect=fail_allocation), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            self.fs.rename('/HELLO.TXT', '/DEST.TXT')
        self.assertTrue(self.fs.failed)
        self.assertEqual(self.disk.sectors[360], old_vtoc)
        self.assertTrue(all(361 <= n <= 368 for n in self.disk.writes[before:]))
        journals = [load_journal(p) for p in Path(self.temp.name).glob('*.jsonl')]
        self.assertEqual(next(j for j in journals if j['operation']=='rename-replace')['state'], 'failed')

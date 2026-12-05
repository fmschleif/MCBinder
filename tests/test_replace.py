import errno
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from demo import DemoDisk
from filesystem import DiskFS
from dos2 import read_file
from dos2_write import audit_snapshot, plan_create


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = DemoDisk()
        self.fs = DiskFS(self.disk, 2, self.temp.name)
        self.original = read_file(self.disk, 2, 'HELLO.TXT')

    def save(self, payload):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', payload, 0, fh)
        self.fs.flush('/HELLO.TXT', fh)
        self.fs.release('/HELLO.TXT', fh)

    def test_grow_shrink_empty_and_sector_boundaries(self):
        for size in (126, 0, 125, 8001, 1):
            payload = bytes(i % 251 for i in range(size))
            self.save(payload)
            self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), payload)
            self.assertEqual(self.fs.contents('HELLO.TXT'), payload)
            audit_snapshot(self.disk.sectors)
            self.assertEqual(self.fs.statfs('/')['f_bfree'], 707-max(1, (size+124)//125))

    def test_partial_update_append_and_repeated_flush(self):
        fh = self.fs.open('/HELLO.TXT', os.O_RDWR)
        self.fs.write('/HELLO.TXT', b'XYZ', 1, fh)
        expected = self.original[:1]+b'XYZ'+self.original[4:]
        self.assertEqual(self.fs.read('/HELLO.TXT', 200, 0, fh), expected)
        self.fs.flush('/HELLO.TXT', fh)
        writes = list(self.disk.writes)
        self.fs.flush('/HELLO.TXT', fh)
        self.assertEqual(self.disk.writes, writes)
        self.fs.write('/HELLO.TXT', b'!', len(expected)+2, fh)
        self.fs.flush('/HELLO.TXT', fh)
        self.fs.release('/HELLO.TXT', fh)
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_APPEND)
        self.fs.write('/HELLO.TXT', b'end', 0, fh)
        self.fs.flush('/HELLO.TXT', fh)
        self.fs.release('/HELLO.TXT', fh)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), expected+b'\0\0!end')

    def test_unflushed_truncation_preserves_disk(self):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), self.original)
        self.fs.release('/HELLO.TXT', fh)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), self.original)
        self.assertFalse(self.disk.writes)

    def test_truncate_without_handle(self):
        self.fs.truncate('/HELLO.TXT', 3)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), self.original[:3])

    def test_locked_and_concurrent_writers_rejected(self):
        self.fs.chmod('/HELLO.TXT', 0o444)
        with self.assertRaises(PermissionError): self.fs.open('/HELLO.TXT', os.O_RDWR)
        self.fs.chmod('/HELLO.TXT', 0o644)
        fh = self.fs.open('/HELLO.TXT', os.O_RDWR)
        with self.assertRaises(OSError) as caught: self.fs.open('/HELLO.TXT', os.O_WRONLY)
        self.assertEqual(caught.exception.errno, errno.EBUSY)
        self.fs.release('/HELLO.TXT', fh)

    def test_disk_full_keeps_original_and_mount_usable(self):
        plan = plan_create(self.disk.sectors, 'FULL.BIN', b'x' * (706*125))
        for c in plan.changes: self.disk.sectors[c.sector] = c.data
        with self.assertRaises(OSError) as caught: self.save(b'changed')
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertFalse(self.fs.failed)
        self.assertFalse(self.disk.writes)
        self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), self.original)
        self.assertFalse(list(Path(self.temp.name).glob('*.jsonl')))

    def test_replacement_keeps_slot_even_when_earlier_slot_is_free(self):
        plan = plan_create(self.disk.sectors, 'OTHER.TXT', b'other')
        for c in plan.changes: self.disk.sectors[c.sector] = c.data
        self.fs.unlink('/HELLO.TXT')
        entry = self.fs.entry('OTHER.TXT')
        fh = self.fs.open('/OTHER.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/OTHER.TXT', b'new other', 0, fh)
        self.fs.flush('/OTHER.TXT', fh)
        self.assertEqual(self.fs.entry('OTHER.TXT').slot, entry.slot)
        audit_snapshot(self.disk.sectors)

    def test_every_write_failure_stops_mount_and_keeps_old_sector_bytes(self):
        for failure in range(1, 5):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                disk = DemoDisk()
                fs = DiskFS(disk, 2, folder)
                old_sector = disk.sectors[4]
                real = disk.write_sector
                def write(drive, sector, data):
                    real(drive, sector, data)
                    if len(disk.writes) == failure: raise TimeoutError('lost write reply')
                fh = fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
                fs.write('/HELLO.TXT', b'replacement', 0, fh)
                with patch.object(disk, 'write_sector', side_effect=write), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                    fs.flush('/HELLO.TXT', fh)
                self.assertTrue(fs.failed)
                self.assertEqual(disk.sectors[4], old_sector)
                before = list(disk.writes)
                with self.assertRaises(OSError): fs.flush('/HELLO.TXT', fh)
                self.assertEqual(disk.writes, before)
                events = [json.loads(line) for line in next(Path(folder).glob('*.jsonl')).read_text().splitlines()]
                self.assertEqual(events[0]['operation'], 'replace')
                self.assertEqual(events[-1]['event'], 'failed')
                if failure < 3:
                    self.assertEqual(read_file(disk, 2, 'HELLO.TXT'), self.original)

    def test_audit_read_failure_does_not_write(self):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', b'new', 0, fh)
        with patch.object(self.disk, 'read_chain', side_effect=RuntimeError('final read failed')), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            self.fs.flush('/HELLO.TXT', fh)
        self.assertFalse(self.disk.writes)

    def test_final_read_failure_preserves_allocated_old_chain(self):
        self.fs.getattr('/HELLO.TXT')
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', b'new', 0, fh)
        with patch.object(self.disk, 'read_chain', side_effect=RuntimeError('final read failed')), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            self.fs.flush('/HELLO.TXT', fh)
        self.assertEqual(self.disk.writes, [5, 360, 361])
        self.assertFalse(self.disk.sectors[360][10] & 0x08)
        self.assertEqual(self.disk.sectors[4][:len(self.original)], self.original)

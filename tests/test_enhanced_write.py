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
from dos2_write import audit_snapshot, plan_create, capture_snapshot
from allocation_map import free_sectors, data_sectors, updated_maps
from inspect_disk import load_journal


class EnhancedWriteTests(unittest.TestCase):
    def setUp(self):
        self.disk = DemoDisk(enhanced=True)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fs = DiskFS(self.disk, 1, self.temp.name, media_interval=0)

    def save(self, name, data, replace=False):
        handle = self.fs.open('/'+name, os.O_WRONLY | os.O_TRUNC) if replace else self.fs.create('/'+name, 0o644)
        self.fs.write('/'+name, data, 0, handle)
        self.fs.flush('/'+name, handle)
        self.fs.release('/'+name, handle)

    def occupy_low(self):
        plan = plan_create(self.disk.sectors, 'LOW.DAT', b'L' * (706*125))
        for change in plan.changes:
            self.disk.sectors[change.sector] = change.data
        self.assertEqual(int.from_bytes(self.disk.sectors[360][3:5], 'little'), 0)

    def test_full_high_area_create_read_replace_rename_delete_remount(self):
        self.occupy_low()
        data = b'Z' * (303*125)
        self.save('HIGH.DAT', data)
        self.assertEqual(self.fs.entry('HIGH.DAT').flags, 3)
        self.assertEqual(self.fs.entry('HIGH.DAT').first_sector, 721)
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 0)
        self.assertEqual(read_file(self.disk, 1, 'HIGH.DAT'), data)
        self.fs = DiskFS(self.disk, 1, self.temp.name, media_interval=0)
        self.assertEqual(self.fs.contents('HIGH.DAT'), data)
        self.fs.chmod('/HIGH.DAT', 0o444)
        self.assertEqual(self.fs.entry('HIGH.DAT').flags, 0x23)
        self.fs.chmod('/HIGH.DAT', 0o644)
        self.fs.rename('/HIGH.DAT', '/NEW.DAT')
        self.fs.unlink('/NEW.DAT')
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 303)
        self.save('HIGH.DAT', b'old')
        self.save('HIGH.DAT', b'new'*100, replace=True)
        self.save('OTHER.DAT', b'other')
        self.fs.rename('/HIGH.DAT', '/OTHER.DAT')
        self.assertEqual(self.fs.contents('OTHER.DAT'), b'new'*100)
        audit_snapshot(capture_snapshot(self.disk, 1, metadata_only=True))
        self.assertEqual(self.disk.sectors[1024][:84], self.disk.sectors[360][16:100])
        for journal in Path(self.temp.name).glob('*.jsonl'):
            self.assertEqual(load_journal(journal)['state'], 'complete')

    def test_cross_boundary_and_1011_variant(self):
        for total in (1010, 1011):
            disk = DemoDisk(enhanced=True)
            vtoc = bytearray(disk.sectors[360]); vtoc[1:3] = total.to_bytes(2, 'little')
            disk.sectors[360] = bytes(vtoc)
            disk.sectors.update(updated_maps(disk.sectors, data_sectors(vtoc)-{4}))
            plan = plan_create(disk.sectors, 'CROSS.DAT', b'C' * (708*125))
            for change in plan.changes: disk.sectors[change.sector] = change.data
            self.assertEqual(read_file(disk, 1, 'CROSS.DAT'), b'C' * (708*125))
            self.assertEqual(720 in plan.allocated, total == 1011)
            self.assertEqual(disk.sectors[1024][:84], disk.sectors[360][16:100])
            audit_snapshot(disk.sectors)

    def test_invalid_duplicate_bitmap_counter_and_reserved_sector_rejected(self):
        for offset, mask in ((0, 1), (84, 128), (122, 1)):
            disk = DemoDisk(enhanced=True)
            block = bytearray(disk.sectors[1024]); block[offset] ^= mask
            disk.sectors[1024] = bytes(block)
            with self.assertRaises(ValueError): audit_snapshot(disk.sectors)
            self.assertFalse(disk.writes)

    def test_high_map_change_invalidates_media_and_handles(self):
        handle = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        block = bytearray(self.disk.sectors[1024]); block[122] ^= 1
        self.disk.sectors[1024] = bytes(block)
        with self.assertLogs(level='WARNING'):
            self.fs.readdir('/', 0)
        with self.assertRaises(OSError) as caught: self.fs.read('/HELLO.TXT', 20, 0, handle)
        self.assertEqual(caught.exception.errno, errno.ESTALE)

    def test_all_create_commit_failures_are_journaled_and_not_retried(self):
        for failure in range(1, 5):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                disk = DemoDisk(enhanced=True)
                fs = DiskFS(disk, 1, folder)
                write = disk.write_sector
                def fail(drive, sector, data):
                    write(drive, sector, data)
                    if len(disk.writes) == failure: raise TimeoutError('lost reply')
                handle = fs.create('/NEW.DAT', 0o644)
                fs.write('/NEW.DAT', b'new', 0, handle)
                with patch.object(disk, 'write_sector', side_effect=fail), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                    fs.flush('/NEW.DAT', handle)
                self.assertTrue(fs.failed)
                writes = list(disk.writes)
                with self.assertRaises(OSError): fs.flush('/NEW.DAT', handle)
                self.assertEqual(disk.writes, writes)
                prepared = json.loads(next(Path(folder).glob('*.jsonl')).read_text().splitlines()[0])
                self.assertEqual([c['sector'] for c in prepared['changes']], [5, 1024, 360, 361])

    def test_physical_write_protection_prevents_any_write_but_keeps_reading(self):
        self.disk.read_drive_status = lambda drive: b'\x08\xff\xe0\0'
        for operation in (lambda: self.fs.unlink('/HELLO.TXT'),
                          lambda: self.fs.create('/NEW', 0o644),
                          lambda: self.fs.open('/HELLO.TXT', os.O_RDWR),
                          lambda: self.fs.chmod('/HELLO.TXT', 0o444)):
            with self.assertRaises(OSError) as caught: operation()
            self.assertEqual(caught.exception.errno, errno.EROFS)
        self.assertFalse(self.disk.writes)
        self.assertFalse(self.fs.failed)
        self.assertEqual(self.fs.contents('HELLO.TXT'), b'JoyMC FUSE demo disk.\n')
        self.disk.read_drive_status = lambda drive: bytes(4)
        self.fs.unlink('/HELLO.TXT')
        audit_snapshot(self.disk.sectors)

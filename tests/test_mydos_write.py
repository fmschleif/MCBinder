"""MyDOS SD boundary and mutation regression tests, no hardware writes."""
import os
import tempfile
import unittest
from demo import DemoDisk
from filesystem import DiskFS
from dos2 import read_file
from dos2_write import audit_snapshot, plan_create


def mydos_disk():
    disk = DemoDisk()
    vtoc = bytearray(disk.sectors[360])
    vtoc[1:3] = (708).to_bytes(2, 'little')
    vtoc[3:5] = (707).to_bytes(2, 'little')
    vtoc[100] |= 0x80
    disk.sectors[360] = bytes(vtoc)
    disk.sectors[720] = bytes(128)
    # Existing MyDOS full-link file in a nonzero directory slot.
    raw = bytearray(disk.sectors[361])
    raw[16:32] = raw[:16]
    raw[0] = 0x80
    raw[16] = 0x46
    disk.sectors[361] = bytes(raw)
    return disk


class MyDOSWriteTests(unittest.TestCase):
    def test_normal_operations_and_reaudit(self):
        disk = mydos_disk()
        with tempfile.TemporaryDirectory() as folder:
            fs = DiskFS(disk, 1, folder)
            self.assertEqual(fs.statfs('/')['f_blocks'], 708)
            self.assertEqual(fs.contents('HELLO.TXT'), b'JoyMC FUSE demo disk.\n')
            fs.rename('/HELLO.TXT', '/OLD.TXT')
            fs.chmod('/OLD.TXT', 0o444)
            with self.assertRaises(OSError): fs.open('/OLD.TXT', os.O_WRONLY)
            fs.chmod('/OLD.TXT', 0o644)
            fh = fs.open('/OLD.TXT', os.O_WRONLY | os.O_TRUNC)
            fs.write('/OLD.TXT', b'updated' * 40, 0, fh)
            fs.flush('/OLD.TXT', fh)
            fs.release('/OLD.TXT', fh)
            self.assertEqual(read_file(disk, 1, 'OLD.TXT'), b'updated' * 40)
            fh = fs.create('/NEW.TXT', 0o644)
            fs.write('/NEW.TXT', b'new', 0, fh)
            fs.flush('/NEW.TXT', fh)
            fs.release('/NEW.TXT', fh)
            fs.rename('/NEW.TXT', '/OLD.TXT')
            self.assertEqual(read_file(disk, 1, 'OLD.TXT'), b'new')
            fs.unlink('/OLD.TXT')
            audit_snapshot(disk.sectors)
            self.assertEqual(fs.statfs('/')['f_bfree'], 708)

    def test_allocate_read_delete_sector_720(self):
        disk = mydos_disk()
        payload = b'x' * (707 * 125)
        plan = plan_create(disk.sectors, 'FULL.BIN', payload)
        self.assertEqual(plan.allocated[-1], 720)
        for change in plan.changes: disk.sectors[change.sector] = change.data
        self.assertEqual(read_file(disk, 1, 'FULL.BIN'), payload)
        audit_snapshot(disk.sectors)
        with tempfile.TemporaryDirectory() as folder:
            fs = DiskFS(disk, 1, folder)
            fs.unlink('/FULL.BIN')
        self.assertTrue(disk.sectors[360][100] & 0x80)
        audit_snapshot(disk.sectors)

    def test_reserved_bitmap_bits_rejected(self):
        for sector in (0, 360, 721, 943):
            disk = mydos_disk()
            vtoc = bytearray(disk.sectors[360])
            vtoc[10 + sector // 8] |= 0x80 >> (sector % 8)
            disk.sectors[360] = bytes(vtoc)
            with self.assertRaises(ValueError): audit_snapshot(disk.sectors)
            self.assertFalse(disk.writes)

    def test_subdirectory_and_invalid_full_link_refused(self):
        disk = mydos_disk()
        raw = bytearray(disk.sectors[361]); raw[16] = 0x10
        disk.sectors[361] = bytes(raw)
        with self.assertRaises(ValueError): audit_snapshot(disk.sectors)
        disk = mydos_disk()
        raw = bytearray(disk.sectors[4]); raw[125] = 4
        disk.sectors[4] = bytes(raw)
        with self.assertRaises(ValueError): audit_snapshot(disk.sectors)
        self.assertFalse(disk.writes)

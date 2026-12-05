import errno
import os
import tempfile
import unittest
from unittest.mock import patch
from demo import DemoDisk
from dos2_write import plan_create
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS
from adaptive import AdaptiveDiskFS

class StreamingTests(unittest.TestCase):
    def test_partial_reads_seek_completion_and_cancel(self):
        for cls in (DiskFS, ReadOnlyDiskFS, AdaptiveDiskFS):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as tmp:
                disk = DemoDisk()
                data = bytes(n % 251 for n in range(20001))
                for change in plan_create(disk.sectors, 'LONG.BIN', data).changes:
                    disk.sectors[change.sector] = change.data
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=60)
                with patch.object(disk, 'read_chain', wraps=disk.read_chain) as reads:
                    handle = fs.open('/LONG.BIN', 0)
                    self.assertEqual(reads.call_count, 1)
                    self.assertEqual(fs.read('/LONG.BIN', 4096, 0, handle), data[:4096])
                    self.assertEqual(reads.call_count, 1)
                    self.assertEqual(fs.read('/LONG.BIN', 4096, 4096, handle), data[4096:8192])
                    self.assertEqual(reads.call_count, 2)
                    self.assertEqual(fs.read('/LONG.BIN', 50, 10, handle), data[10:60])
                    self.assertEqual(reads.call_count, 2)
                    self.assertEqual(fs.read('/LONG.BIN', 30000, 8192, handle), data[8192:])
                    self.assertEqual(reads.call_count, 3)
                    self.assertEqual(fs.getattr('/LONG.BIN')['st_size'], len(data))
                fs.release('/LONG.BIN', handle)
                # A fresh mount, partial read cancelled before the next disk batch.
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=60)
                handle = fs.open('/LONG.BIN', 0)
                fs.cancel_requested = lambda: True
                with self.assertRaises(OSError) as error:
                    fs.read('/LONG.BIN', 4096, 8000, handle)
                self.assertEqual(error.exception.errno, errno.EINTR)
                fs.cancel_requested = lambda: False
                with self.assertRaises(OSError):
                    fs.read('/LONG.BIN', 4096, 8000, handle)
                self.assertFalse(disk.writes)

    def test_corruption_in_later_batch_never_becomes_successful_eof(self):
        for cls in (DiskFS, ReadOnlyDiskFS, AdaptiveDiskFS):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as tmp:
                disk = DemoDisk()
                plan = plan_create(disk.sectors, 'LONG.BIN', b'x'*18000)
                for change in plan.changes:
                    disk.sectors[change.sector] = change.data
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=60)
                handle = fs.open('/LONG.BIN', 0)
                self.assertEqual(fs.read('/LONG.BIN', 100, 0, handle), b'x'*100)
                with patch.object(disk, 'read_chain', return_value=[bytes(128)]):
                    with self.assertRaises(OSError):
                        fs.read('/LONG.BIN', 4096, 8000, handle)
                with self.assertRaises(OSError):
                    fs.read('/LONG.BIN', 4096, 8000, handle)
                self.assertFalse(disk.writes)

    def test_slow_read_final_confirmation_is_reused_for_trailing_stat(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk = DemoDisk()
            for change in plan_create(disk.sectors, 'LONG.BIN', b'x'*16001).changes:
                disk.sectors[change.sector] = change.data
            clock = [0.0]
            original = disk.read_chain
            def slow(drive, sector):
                clock[0] += 10
                return original(drive, sector)
            fs = AdaptiveDiskFS(disk, 3, tmp, exact_sizes=False, clock=lambda: clock[0])
            with patch.object(disk, 'read_chain', side_effect=slow):
                handle = fs.open('/LONG.BIN', 0)
                self.assertEqual(fs.read('/LONG.BIN', 20000, 0, handle), b'x'*16001)
            with patch.object(disk, 'read_sector', side_effect=AssertionError('duplicate root check')), patch.object(disk, 'read_drive_status', side_effect=AssertionError('duplicate status')):
                self.assertEqual(fs.getattr('/LONG.BIN')['st_size'], 16001)
                fs.flush('/LONG.BIN', handle)
                fs.release('/LONG.BIN', handle)

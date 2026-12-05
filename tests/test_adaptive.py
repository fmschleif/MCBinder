import errno
import os
import tempfile
import unittest
from unittest.mock import patch

from adaptive import AdaptiveDiskFS
from demo import DemoDisk
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = DemoDisk(enhanced=True)
        self.protected = False
        self.disk.read_drive_status = lambda drive: bytes([8 if self.protected else 0, 255, 224, 0])
        self.now = 0
        self.fs = AdaptiveDiskFS(self.disk, 1, self.temp.name, media_interval=5, clock=lambda: self.now)

    def test_protected_ed_reads_then_switches_to_write_after_unprotect(self):
        self.protected = True
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertIsInstance(self.fs.backend, ReadOnlyDiskFS)
        handle = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        self.assertEqual(self.fs.read('/HELLO.TXT', 30, 0, handle), b'JoyMC FUSE demo disk.\n')
        with self.assertRaises(OSError) as caught: self.fs.unlink('/HELLO.TXT')
        self.assertEqual(caught.exception.errno, errno.EROFS)
        self.assertFalse(self.disk.writes)
        self.protected = False
        self.now += 6
        self.fs.readdir('/', 0)
        self.assertIsInstance(self.fs.backend, DiskFS)
        with self.assertRaises(OSError) as caught: self.fs.read('/HELLO.TXT', 30, 0, handle)
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.fs.release('/HELLO.TXT', handle)
        self.fs.unlink('/HELLO.TXT')
        self.assertEqual(self.fs.readdir('/', 0), ['.', '..'])

    def test_readonly_layout_falls_back_and_sd_swap_recovers(self):
        vtoc = bytearray(self.disk.sectors[360]); vtoc[0] = 3
        vtoc[1:3] = (1027).to_bytes(2, 'little')
        self.disk.sectors[360] = bytes(vtoc)
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertIsInstance(self.fs.backend, ReadOnlyDiskFS)
        with self.assertRaises(OSError) as caught: self.fs.create('/NEW', 0o644)
        self.assertEqual(caught.exception.errno, errno.EROFS)
        self.disk.sectors = DemoDisk().sectors
        self.now += 6
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertIsInstance(self.fs.backend, DiskFS)
        handle = self.fs.create('/NEW', 0o644)
        self.fs.write('/NEW', b'new', 0, handle)
        self.fs.flush('/NEW', handle)
        self.fs.release('/NEW', handle)
        self.assertIn('NEW', self.fs.readdir('/', 0))

    def test_protection_change_with_dirty_handle_does_not_write(self):
        handle = self.fs.create('/NEW', 0o644)
        self.fs.write('/NEW', b'new', 0, handle)
        self.protected = True
        with self.assertRaises(OSError) as caught: self.fs.flush('/NEW', handle)
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertFalse(self.disk.writes)
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))

    def test_mount_dispatch_name_does_not_shadow_backend_dispatch(self):
        class Mounted(AdaptiveDiskFS):
            def dispatch(self, *args):
                raise AssertionError('recursive mount dispatch')
        fs = Mounted(self.disk, 1, self.temp.name)
        self.assertIn('HELLO.TXT', fs.readdir('/', 0))

    def test_create_and_unchanged_chmod_check_media_only_once(self):
        self.fs.readdir('/', 0)
        monitor = self.fs.backend.media
        with patch.object(monitor, 'check', wraps=monitor.check) as checks:
            handle = self.fs.create('/NEW', 0o644)
            self.assertEqual(checks.call_count, 1)
            self.fs.release('/NEW', handle)
            checks.reset_mock()
            self.fs.chmod('/HELLO.TXT', 0o644)
            self.assertEqual(checks.call_count, 1)
        self.assertFalse(self.disk.writes)

    def test_changed_chmod_keeps_transaction_check(self):
        self.fs.readdir('/', 0)
        monitor = self.fs.backend.media
        with patch.object(monitor, 'check', wraps=monitor.check) as checks:
            self.fs.chmod('/HELLO.TXT', 0o444)
            self.assertEqual(checks.call_count, 2)
        self.assertTrue(self.disk.writes)
        self.assertTrue(self.fs.backend.entry('HELLO.TXT').locked)

    def test_failed_open_does_not_suppress_next_standalone_check(self):
        self.fs.readdir('/', 0)
        with self.assertRaises(OSError):
            self.fs.open('/MISSING', os.O_RDONLY)
        monitor = self.fs.backend.media
        with patch.object(monitor, 'check', wraps=monitor.check) as checks:
            self.fs.backend.check_media(force=True)
            self.assertEqual(checks.call_count, 1)

"""Command savings and bounded scheduling, with no timing assumptions about SIO."""
import tempfile
import unittest
from unittest.mock import patch
from adaptive import AdaptiveDiskFS
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS
from metadata_checks import ListingChecks
from test_lazy_directories import tree_disk


class ListingCheckTests(unittest.TestCase):
    def test_actual_atari_command_sequence(self):
        from test_local_verify import LocalVerifyTests
        runner = LocalVerifyTests()
        runner.setUp()
        runner.disk, _ = tree_disk()
        now = [0]
        with tempfile.TemporaryDirectory() as tmp:
            fs = AdaptiveDiskFS(runner.client, 3, tmp, exact_sizes=False,
                                clock=lambda: now[0])
            fs.check_media(force=True)
            self.assertEqual(runner.commands, [1, 12, 2, 6])
            runner.commands.clear()
            fs.readdir('/ONE', 0)
            self.assertEqual(runner.commands, [2, 13])
            runner.commands.clear()
            now[0] = 6
            fs.readdir('/ONE', 0)
            self.assertEqual(runner.commands, [6, 12, 13])
            self.assertFalse(runner.disk.writes)

    def test_directory_crc_failure_invalidates_open_handles(self):
        for cls in (DiskFS, ReadOnlyDiskFS, AdaptiveDiskFS):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as tmp:
                disk, _ = tree_disk()
                disk.verify_directory = disk.verify_metadata
                now = [0]
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=5)
                if cls is DiskFS:
                    fs.media.clock = lambda: now[0]
                else:
                    fs.clock = lambda: now[0]
                handle = fs.open('/ONE/FILE.TXT', 0)
                now[0] = 6
                with patch.object(disk, 'verify_directory', side_effect=RuntimeError('bad CRC reply')):
                    with self.assertRaises((RuntimeError, OSError)):
                        fs.readdir('/ONE', 0)
                with self.assertRaises(OSError):
                    fs.read('/ONE/FILE.TXT', 7, 0, handle)
                self.assertFalse(disk.writes)

    def test_grace_is_not_renewed_by_repeated_listings(self):
        checks = ListingChecks()
        checks.completed(7, 0, 5)
        self.assertFalse(checks.due(8, 0, 5))
        checks.completed(11, 0, 5)
        self.assertTrue(checks.due(12, 0, 5))
        checks.completed(14, 12, 5)
        self.assertTrue(checks.due(17, 12, 5))
        checks.completed(18, 12, 5)
        self.assertFalse(checks.due(22, 12, 5))
        self.assertTrue(checks.due(23, 12, 5))

    def test_adaptive_reuses_vtoc_and_verifies_root_only_once(self):
        for protected in (False, True):
            with self.subTest(protected=protected), tempfile.TemporaryDirectory() as tmp:
                disk, _ = tree_disk()
                disk.write_protected = protected
                with patch.object(disk, 'read_sector', wraps=disk.read_sector) as reads, patch.object(disk, 'verify_metadata', wraps=disk.verify_metadata) as checks:
                    fs = AdaptiveDiskFS(disk, 3, tmp, exact_sizes=False)
                    fs.check_media(force=True)
                    self.assertEqual(sum(c.args[1] == 360 for c in reads.call_args_list), 1)
                    self.assertEqual(checks.call_count, 1)
                    reads.reset_mock(); checks.reset_mock()
                    fs.check_media(force=True)
                    self.assertEqual(reads.call_count, 0)
                    self.assertEqual(checks.call_count, 1)

    def test_one_child_transfer_crc_refresh_and_change_detection(self):
        for cls in (DiskFS, ReadOnlyDiskFS, AdaptiveDiskFS):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as tmp:
                disk, starts = tree_disk()
                disk.verify_directory = disk.verify_metadata
                now = [0]
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=5)
                if cls is DiskFS:
                    fs.media.clock = lambda: now[0]
                else:
                    fs.clock = lambda: now[0]
                fs.check_media(force=True)
                with patch.object(disk, 'read_sectors', wraps=disk.read_sectors) as reads, patch.object(disk, 'verify_directory', wraps=disk.verify_directory) as checks:
                    fs.readdir('/ONE', 0)
                    self.assertEqual([c.args[1] for c in reads.call_args_list], [starts['ONE']])
                    self.assertEqual(checks.call_count, 1)
                    reads.reset_mock(); checks.reset_mock()
                    now[0] = 6
                    fs.readdir('/ONE', 0)
                    self.assertEqual(reads.call_count, 0)
                    self.assertEqual(checks.call_count, 1)
                    raw = bytearray(disk.sectors[starts['ONE']])
                    raw[5:13] = b'CHANGED '
                    disk.sectors[starts['ONE']] = bytes(raw)
                    now[0] = 12
                    self.assertIn('CHANGED.TXT', fs.readdir('/ONE', 0))

    def test_slow_listing_gets_one_grace_but_force_bypasses_it(self):
        for cls in (DiskFS, ReadOnlyDiskFS, AdaptiveDiskFS):
            with self.subTest(cls=cls), tempfile.TemporaryDirectory() as tmp:
                disk, starts = tree_disk()
                disk.verify_directory = disk.verify_metadata
                now = [0]
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=5)
                if cls is DiskFS:
                    fs.media.clock = lambda: now[0]
                else:
                    fs.clock = lambda: now[0]
                fs.check_media(force=True)
                fs.readdir('/', 0)
                original = disk.read_sectors
                def slow(drive, start):
                    if start == starts['ONE']:
                        now[0] += 7
                    return original(drive, start)
                with patch.object(disk, 'read_sectors', side_effect=slow), patch.object(disk, 'verify_metadata', wraps=disk.verify_metadata) as checks:
                    fs.readdir('/ONE', 0)
                    fs.readdir('/ONE', 0)
                    self.assertEqual(checks.call_count, 0)
                    now[0] = 11
                    fs.readdir('/ONE', 0)
                    self.assertEqual(checks.call_count, 0)
                    now[0] = 12
                    fs.readdir('/ONE', 0)
                    self.assertEqual(checks.call_count, 1)
                    fs.check_media(force=True)
                    self.assertEqual(checks.call_count, 2)

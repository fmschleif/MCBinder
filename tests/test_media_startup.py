import errno
import stat
import unittest
from unittest.mock import Mock, patch

from demo import DemoDisk
from filesystem import DiskFS
from media_info import MediaNotReady, describe_media
from mount import prepare_media
from readonly import ReadOnlyDiskFS


def header(code, capacity):
    result = bytearray(128)
    result[0] = code
    result[1:3] = capacity.to_bytes(2, 'little')
    return bytes(result)


class MediaStartupTests(unittest.TestCase):
    def test_supported_layout_families_not_exact_dos_claims(self):
        for code, capacity, expected in ((2, 707, 'DOS 2-compatible'),
                                        (2, 708, 'MyDOS-compatible single-density'),
                                        (2, 1010, 'DOS 2.5-compatible'),
                                        (2, 1011, 'DOS 2.5/BiboDOS-compatible'),
                                        (3, 1027, 'MyDOS-compatible enhanced-density')):
            with self.subTest(capacity=capacity):
                message = describe_media(header(code, capacity))
                self.assertIn(expected, message)
                self.assertIn(f'capacity={capacity}', message)
                self.assertIn('do not identify an exact DOS/version', message)

    def test_unknown_and_short_header_diagnostics(self):
        self.assertIn('Unknown disk format', describe_media(header(4, 5000)))
        self.assertIn('code=4 (0x04)', describe_media(header(4, 5000)))
        self.assertIn('does not establish that the disk is empty', describe_media(bytes(128)))
        self.assertIn('returned 5 bytes', describe_media(bytes(5)))
        self.assertNotIn('double-density', describe_media(bytes(256)))

    def test_initial_unsupported_media_survives_and_recovers_in_both_modes(self):
        for cls in (DiskFS, ReadOnlyDiskFS):
            with self.subTest(mode=cls.__name__):
                disk = DemoDisk()
                good = disk.sectors[360]
                disk.sectors[360] = bytes(128)
                fs = cls(disk, 2, '/unused-journals', media_interval=5)
                with self.assertLogs(level='WARNING') as logs:
                    prepare_media(fs)
                self.assertIn('Mount will remain active', '\n'.join(logs.output))
                self.assertTrue(stat.S_ISDIR(fs.getattr('/')['st_mode']))
                with self.assertRaises(MediaNotReady) as error:
                    fs.readdir('/', 0)
                self.assertIn('Unknown disk format', error.exception.strerror)
                disk.sectors[360] = good
                fs.check_media(force=True)
                self.assertIn('HELLO.TXT', fs.readdir('/', 0))
                self.assertFalse(disk.writes)

    def test_write_mode_diagnoses_mydos_ed_and_suggests_reader(self):
        disk = DemoDisk()
        disk.sectors[360] = header(3, 1027)
        fs = DiskFS(disk, 2, '/unused-journals', media_interval=5)
        with self.assertLogs(level='WARNING') as logs:
            prepare_media(fs)
        message = '\n'.join(logs.output)
        self.assertIn('MyDOS-compatible enhanced-density', message)
        self.assertIn('--read-only', message)
        self.assertNotIn('Input/output error', message)
        self.assertFalse(disk.writes)

    def test_missing_media_at_startup_can_be_reinserted(self):
        for cls in (DiskFS, ReadOnlyDiskFS):
            with self.subTest(mode=cls.__name__):
                disk = DemoDisk()
                fs = cls(disk, 2, '/unused-journals', media_interval=5)
                with patch.object(disk, 'read_sector', side_effect=TimeoutError('SIO timeout')):
                    with self.assertLogs(level='WARNING') as logs:
                        prepare_media(fs)
                self.assertIn('SIO timeout', '\n'.join(logs.output))
                self.assertIn('format not identified', '\n'.join(logs.output))
                fs.check_media(force=True)
                self.assertIn('HELLO.TXT', fs.readdir('/', 0))

    def test_readonly_error_retries_are_throttled_but_recover_on_interval(self):
        disk = DemoDisk()
        good = disk.sectors[360]
        disk.sectors[360] = bytes(128)
        now = [0]
        fs = ReadOnlyDiskFS(disk, 2, clock=lambda: now[0])
        with self.assertLogs(level='WARNING'):
            prepare_media(fs)
        with patch.object(disk, 'read_sector', wraps=disk.read_sector) as read:
            for _ in range(10):
                with self.assertRaises(MediaNotReady):
                    fs.readdir('/', 0)
            self.assertEqual(read.call_count, 0)
            disk.sectors[360] = good
            now[0] = 6
            self.assertIn('HELLO.TXT', fs.readdir('/', 0))
            self.assertIsNone(fs.media_error)

    def test_directory_failure_keeps_layout_information(self):
        disk = DemoDisk()
        directory = bytearray(disk.sectors[361])
        directory[0] = 0x11
        disk.sectors[361] = bytes(directory)
        fs = DiskFS(disk, 2, '/unused-journals', media_interval=5)
        with self.assertLogs(level='WARNING') as logs:
            prepare_media(fs)
        message = '\n'.join(logs.output)
        self.assertIn('DOS 2-compatible layout', message)
        self.assertIn('slot 0', message)
        self.assertIn('0x11', message)

    def test_unrelated_startup_errors_remain_fatal(self):
        for error in (OSError(errno.EACCES, 'permission denied'), RuntimeError('program bug')):
            fs = Mock()
            fs.check_media.side_effect = error
            with self.assertRaises(type(error)):
                prepare_media(fs)

    def test_removal_after_unsupported_media_updates_diagnosis(self):
        disk = DemoDisk()
        disk.sectors[360] = header(3, 1027)
        fs = DiskFS(disk, 2, '/unused-journals', media_interval=5)
        with self.assertLogs(level='WARNING'):
            prepare_media(fs)
        with patch.object(disk, 'read_sector', side_effect=TimeoutError('disk removed')):
            with self.assertLogs(level='WARNING'), self.assertRaises(MediaNotReady) as cm:
                fs.check_media(force=True)
        self.assertIn('disk removed', cm.exception.strerror)
        self.assertNotIn('DOS 2.5-compatible', cm.exception.strerror)
        self.assertTrue(fs.media.unavailable)

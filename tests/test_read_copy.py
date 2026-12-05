"""Reading a file checks its path; closing it must not inspect the disk."""
import os
import tempfile
import unittest
from unittest.mock import patch
from adaptive import AdaptiveDiskFS
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS
from test_lazy_directories import tree_disk

class ReadCopyTests(unittest.TestCase):
    def test_only_ancestors_are_checked_and_read_close_is_local(self):
        for kind in ('adaptive', 'protected', 'readonly', 'writable'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                disk, starts = tree_disk()
                disk.verify_directory = disk.verify_metadata
                disk.write_protected = kind == 'protected'
                cls = {'readonly': ReadOnlyDiskFS, 'writable': DiskFS}.get(kind, AdaptiveDiskFS)
                fs = cls(disk, 3, tmp, exact_sizes=False, media_interval=5)
                for path in ('/ONE/NEST', '/TWO', '/THREE'):
                    fs.readdir(path, 0)
                with patch.object(disk, 'verify_directory', wraps=disk.verify_directory) as checks:
                    fh = fs.open('/ONE/NEST/DEEP.TXT', os.O_RDONLY)
                    self.assertEqual(set(c.args[1] for c in checks.call_args_list),
                                     {starts['ONE'], starts['ONE/NEST']})
                    self.assertEqual(fs.read('/ONE/NEST/DEEP.TXT', 100, 0, fh), b'content')
                with patch.object(disk, 'verify_metadata', side_effect=AssertionError('close checks root')), patch.object(disk, 'verify_directory', side_effect=AssertionError('close checks children')), patch.object(disk, 'read_drive_status', side_effect=AssertionError('close checks status')):
                    fs.flush('/ONE/NEST/DEEP.TXT', fh)
                    if isinstance(fs, AdaptiveDiskFS):
                        fs.fsync('/ONE/NEST/DEEP.TXT', False, fh)
                    fs.release('/ONE/NEST/DEEP.TXT', fh)
                self.assertFalse(disk.writes)

    def test_parent_change_detected_even_inside_poll_interval(self):
        for protected in (False, True):
            with self.subTest(protected=protected), tempfile.TemporaryDirectory() as tmp:
                disk, starts = tree_disk()
                disk.verify_directory = disk.verify_metadata
                disk.write_protected = protected
                fs = AdaptiveDiskFS(disk, 3, tmp, exact_sizes=False)
                fs.readdir('/ONE', 0)
                old = fs.open('/ONE/FILE.TXT', 0)
                raw = bytearray(disk.sectors[starts['ONE']])
                raw[5:13] = b'CHANGED '
                disk.sectors[starts['ONE']] = bytes(raw)
                new = fs.open('/ONE/CHANGED.TXT', 0)
                self.assertEqual(fs.read('/ONE/CHANGED.TXT', 100, 0, new), b'content')
                with self.assertRaises(OSError):
                    fs.flush('/ONE/FILE.TXT', old)

    def test_writable_flush_still_checks_unrelated_loaded_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk, starts = tree_disk()
            disk.verify_directory = disk.verify_metadata
            fs = AdaptiveDiskFS(disk, 3, tmp, exact_sizes=False)
            fs.readdir('/TWO', 0)
            handle = fs.open('/ONE/FILE.TXT', os.O_RDWR)
            with patch.object(disk, 'verify_directory', wraps=disk.verify_directory) as checks:
                fs.flush('/ONE/FILE.TXT', handle)
                self.assertIn(starts['TWO'], [c.args[1] for c in checks.call_args_list])

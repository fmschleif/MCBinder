"""Fast listings must not read file chains; opened files still have exact EOF."""
import errno
import os
import tempfile
import unittest
from unittest.mock import patch

from adaptive import AdaptiveDiskFS
from demo import DemoDisk
from dos2_write import plan_create
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS


class LazySizesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def make_fs(self, kind, disk):
        if kind == 'protected':
            disk.write_protected = True
        cls = {'writable': DiskFS, 'readonly': ReadOnlyDiskFS,
               'adaptive': AdaptiveDiskFS, 'protected': AdaptiveDiskFS}[kind]
        return cls(disk, 3, self.temp.name, exact_sizes=False, media_interval=60)

    def test_cold_listing_never_reads_chains_and_open_has_exact_eof(self):
        for kind in ('writable', 'readonly', 'adaptive', 'protected'):
            with self.subTest(kind=kind):
                disk = DemoDisk()
                payloads = {}
                for size in (0, 1, 124, 125, 126, 8001):
                    name = f'F{size}.BIN'
                    payload = bytes(n % 251 for n in range(size))
                    for change in plan_create(disk.sectors, name, payload).changes:
                        disk.sectors[change.sector] = change.data
                    payloads[name] = payload
                fs = self.make_fs(kind, disk)
                with patch.object(disk, 'read_chain', side_effect=AssertionError('listing read file data')), \
                     patch.object(disk, 'read_chain_metadata', side_effect=AssertionError('listing scanned a chain')):
                    names = fs.readdir('/', 0)
                    for name, data in payloads.items():
                        self.assertIn(name, names)
                        self.assertEqual(fs.getattr('/'+name)['st_size'], max(1, (len(data)+124)//125)*125)
                for name, data in payloads.items():
                    path = '/'+name
                    handle = fs.open(path, os.O_RDONLY)
                    expected_size = len(data) if len(data) <= 8000 else ((len(data)+124)//125)*125
                    self.assertEqual(fs.getattr(path)['st_size'], expected_size)
                    actual = bytearray()
                    while True:
                        block = fs.read(path, 83, len(actual), handle)
                        if not block:
                            break
                        actual.extend(block)
                    self.assertEqual(bytes(actual), data)
                    self.assertEqual(fs.read(path, 125, len(data), handle), b'')
                    fs.release(path, handle)
                    self.assertEqual(fs.getattr(path)['st_size'], len(data))
                self.assertFalse(disk.writes)

    def test_bad_chain_is_visible_but_cannot_be_opened(self):
        for kind in ('writable', 'readonly', 'adaptive', 'protected'):
            with self.subTest(kind=kind):
                disk = DemoDisk()
                sector = int.from_bytes(disk.sectors[361][3:5], 'little')
                data = bytearray(disk.sectors[sector])
                data[125] = 4  # Wrong directory owner for HELLO.TXT.
                disk.sectors[sector] = bytes(data)
                fs = self.make_fs(kind, disk)
                self.assertIn('HELLO.TXT', fs.readdir('/', 0))
                self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 125)
                with self.assertRaises(OSError) as error:
                    fs.open('/HELLO.TXT', os.O_RDONLY)
                self.assertEqual(error.exception.errno, errno.EIO)
                self.assertFalse(disk.writes)

    def test_media_swap_discards_exact_cached_size(self):
        for kind in ('writable', 'readonly', 'adaptive', 'protected'):
            with self.subTest(kind=kind):
                disk = DemoDisk()
                fs = self.make_fs(kind, disk)
                handle = fs.open('/HELLO.TXT', os.O_RDONLY)
                fs.release('/HELLO.TXT', handle)
                self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], len(b'JoyMC FUSE demo disk.\n'))
                for change in plan_create(disk.sectors, 'OTHER.TXT', b'new disk').changes:
                    disk.sectors[change.sector] = change.data
                fs.check_media(force=True)
                self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 125)

    def test_write_and_rename_keep_known_exact_size(self):
        fs = self.make_fs('adaptive', DemoDisk())
        handle = fs.create('/NEW.BIN', 0o644)
        fs.write('/NEW.BIN', b'hello', 0, handle)
        self.assertEqual(fs.getattr('/NEW.BIN')['st_size'], 5)
        fs.flush('/NEW.BIN', handle)
        fs.release('/NEW.BIN', handle)
        fs.rename('/NEW.BIN', '/RENAMED.BIN')
        self.assertEqual(fs.getattr('/RENAMED.BIN')['st_size'], 5)


if __name__ == '__main__':
    unittest.main()

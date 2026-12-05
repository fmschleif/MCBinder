import errno
import os
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from readonly import ReadOnlyDiskFS, layout, parse_directory


class Disk:
    """Literal 1050 sectors; deliberately has no write or chain interface."""
    def __init__(self, code=2, capacity=707):
        self.blocks = {n: bytes(128) for n in range(1, 1041)}
        v = bytearray(128)
        v[0] = code
        v[1:3] = capacity.to_bytes(2, 'little')
        self.blocks[360] = bytes(v)
        self.reads = []

    def read_sector(self, drive, sector):
        self.reads.append(sector)
        return self.blocks[sector]

    def read_sectors(self, drive, start):
        return b''.join(self.read_sector(drive, n) for n in range(start, start+8))

    def entry(self, name='HELLO.TXT', slot=0, first=4, count=1, flags=0x42, directory=361):
        base, _, extension = name.partition('.')
        raw = (bytes([flags]) + count.to_bytes(2, 'little') + first.to_bytes(2, 'little')
               + base.ljust(8).encode('ascii') + extension.ljust(3).encode('ascii'))
        n, offset = directory + slot//8, 16*(slot%8)
        block = bytearray(self.blocks[n])
        block[offset:offset+16] = raw
        self.blocks[n] = bytes(block)

    def data(self, n, content, trailer):
        self.blocks[n] = content.ljust(125, b'\0') + bytes(trailer)


class ReadOnlyTests(unittest.TestCase):
    def test_bad_file_size_is_reported_and_retries_are_throttled(self):
        disk = Disk()
        disk.entry('GOOD.TXT', first=4)
        disk.data(4, b'A', (0, 0, 1))
        disk.entry('HIGH.DAT', slot=1, first=5)
        disk.data(5, b'B', (0, 0, 1))
        now = [0]
        fs = ReadOnlyDiskFS(disk, 3, clock=lambda: now[0])
        with self.assertLogs(level='WARNING') as logs:
            with self.assertRaisesRegex(OSError, 'file number 0, expected directory slot 1'):
                fs.getattr('/HIGH.DAT')
        self.assertIn('trailer 00 00 01', logs.output[0])
        for _ in range(10):
            with self.assertRaises(OSError):
                fs.getattr('/HIGH.DAT')
        self.assertEqual(disk.reads.count(5), 1)
        self.assertEqual(fs.getattr('/GOOD.TXT')['st_size'], 1)
        disk.data(5, b'B', (4, 0, 1))
        now[0] = 31
        self.assertEqual(fs.getattr('/HIGH.DAT')['st_size'], 1)
        self.assertEqual(disk.reads.count(5), 2)

    def test_disk_change_clears_failed_size_cache(self):
        disk = Disk()
        disk.entry('OTHER.TXT', first=6)
        disk.entry(slot=1)
        disk.data(4, b'A', (0, 0, 1))
        fs = self.fs(disk)
        with self.assertLogs(level='WARNING'), self.assertRaises(OSError):
            fs.getattr('/HELLO.TXT')
        disk.data(4, b'A', (4, 0, 1))
        disk.entry('NEW.TXT', slot=2, first=5)
        fs.check_media(force=True)
        self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 1)

    def fs(self, disk):
        return ReadOnlyDiskFS(disk, 2, clock=lambda: 0)

    def test_dos25_file_crosses_719_and_reaches_1023(self):
        disk = Disk(capacity=1010)
        disk.entry(first=719, count=3, flags=0x03)
        disk.data(719, b'A', (2, 208, 1))  # 720
        disk.data(720, b'BC', (3, 255, 2))  # 1023
        disk.data(1023, b'D', (0, 0, 1))
        fs = self.fs(disk)
        self.assertEqual(fs.readdir('/'), ['.', '..', 'HELLO.TXT'])
        self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 4)
        fh = fs.open('/HELLO.TXT', os.O_RDONLY)
        self.assertEqual(fs.read('/HELLO.TXT', 99, 0, fh), b'ABCD')
        self.assertIn(1023, disk.reads)
        self.assertEqual(fs.statfs('/')['f_blocks'], 1010)

    def test_mydos_sd_uses_sector_720(self):
        disk = Disk(capacity=708)
        disk.entry(first=720)
        disk.data(720, b'M', (0, 0, 1))
        fs = self.fs(disk)
        self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 1)

    def test_mydos_nested_directories_full_width_links_and_case(self):
        disk = Disk(3, 1027)
        disk.entry('Programs', first=100, count=8, flags=0x10)
        disk.entry('Sub_dir', first=200, count=8, flags=0x30, directory=100)
        disk.entry('Mixed_@.BIN', first=1023, count=2, flags=0x46, directory=200)
        disk.data(1023, b'A', (4, 16, 1))  # 1040, not sector 16!
        disk.data(1040, b'B', (0, 0, 1))
        fs = self.fs(disk)
        self.assertEqual(fs.readdir('/Programs/Sub_dir'), ['.', '..', 'Mixed_@.BIN'])
        path = '/Programs/Sub_dir/Mixed_@.BIN'
        fh = fs.open(path, os.O_RDONLY)
        self.assertEqual(fs.read(path, 10, 0, fh), b'AB')
        self.assertTrue(stat.S_ISDIR(fs.getattr('/Programs')['st_mode']))
        self.assertIn(1040, disk.reads)
        self.assertNotIn(16, disk.reads)

    def test_same_slot_in_different_directories_has_separate_content(self):
        disk = Disk(capacity=708)
        disk.entry('ONE', first=100, count=8, flags=0x10)
        disk.entry('TWO', slot=1, first=200, count=8, flags=0x10)
        for directory, sector, value in ((100, 4, b'A'), (200, 5, b'B')):
            disk.entry(first=sector, directory=directory)
            disk.data(sector, value, (0, 0, 1))
        fs = self.fs(disk)
        for name, expected in (('ONE', b'A'), ('TWO', b'B')):
            path = f'/{name}/HELLO.TXT'
            self.assertEqual(fs.read(path, 10, 0, fs.open(path, 0)), expected)

    def test_all_write_callbacks_refused_without_disk_access(self):
        disk = Disk()
        fs = self.fs(disk)
        for method in ('write', 'create', 'truncate', 'unlink', 'rename', 'mkdir', 'rmdir',
                       'chmod', 'chown', 'utimens', 'symlink', 'link', 'mknod', 'setxattr', 'removexattr'):
            with self.subTest(method=method), self.assertRaises(OSError) as cm:
                getattr(fs, method)('/HELLO.TXT', 0, 0)
            self.assertEqual(cm.exception.errno, errno.EROFS)
        for flags in (os.O_WRONLY, os.O_RDWR, os.O_TRUNC, os.O_APPEND, os.O_CREAT):
            with self.assertRaises(OSError) as cm:
                fs.open('/HELLO.TXT', flags)
            self.assertEqual(cm.exception.errno, errno.EROFS)
        self.assertEqual(disk.reads, [])

    def test_corrupt_chains_are_not_returned(self):
        for first, count, trailer in ((4, 1, (0, 4, 1)), (4, 2, (0, 0, 1)),
                                      (4, 1, (4, 0, 1)), (4, 1, (0, 0, 126)),
                                      (360, 1, (0, 0, 1)), (1024, 1, (0, 0, 1))):
            with self.subTest(first=first, count=count, trailer=trailer):
                disk = Disk(capacity=1010)
                disk.entry(first=first, count=count)
                if first != 360:
                    disk.data(first, b'A', trailer)
                fs = self.fs(disk)
                with self.assertRaises(OSError):
                    fs.open('/HELLO.TXT', 0)
                self.assertFalse(fs.contents)

    def test_subdirectory_cycles_and_metadata_overlap(self):
        for target in (100, 104, 359, 361):
            disk = Disk(3, 1027)
            disk.entry('DIR', first=100, count=8, flags=0x10)
            disk.entry('LOOP', first=target, count=8, flags=0x10, directory=100)
            with self.subTest(target=target), self.assertRaises(OSError):
                self.fs(disk).readdir('/DIR/LOOP')

    def test_disk_swap_invalidates_handles_and_cached_contents(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'A', (0, 0, 1))
        fs = self.fs(disk)
        fh = fs.open('/HELLO.TXT', 0)
        disk.entry(first=5)
        disk.data(5, b'B', (0, 0, 1))
        self.assertTrue(fs.check_media(force=True))
        with self.assertRaises(OSError) as cm:
            fs.read('/HELLO.TXT', 1, 0, fh)
        self.assertEqual(cm.exception.errno, errno.ESTALE)
        self.assertEqual(fs.read('/HELLO.TXT', 1, 0, fs.open('/HELLO.TXT', 0)), b'B')

    def test_subdirectory_only_change_invalidates_cache(self):
        disk = Disk(capacity=708)
        disk.entry('DIR', first=100, count=8, flags=0x10)
        disk.entry(directory=100)
        disk.data(4, b'A', (0, 0, 1))
        fs = self.fs(disk)
        fh = fs.open('/DIR/HELLO.TXT', 0)
        disk.entry(first=5, directory=100)
        self.assertTrue(fs.check_media(force=True))
        with self.assertRaises(OSError):
            fs.read('/DIR/HELLO.TXT', 1, 0, fh)

    def test_unavailable_disk_invalidates_old_handles(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'A', (0, 0, 1))
        fs = self.fs(disk)
        fh = fs.open('/HELLO.TXT', 0)
        vtoc = disk.blocks[360]
        disk.blocks[360] = b''
        with self.assertRaises(OSError):
            fs.check_media(force=True)
        disk.blocks[360] = vtoc
        fs.check_media(force=True)
        with self.assertRaises(OSError) as cm:
            fs.read('/HELLO.TXT', 1, 0, fh)
        self.assertEqual(cm.exception.errno, errno.ESTALE)

    def test_bibodos_capacity_and_decorative_names(self):
        self.assertEqual(layout(Disk(capacity=1011).blocks[360]).last, 1023)
        disk = Disk()
        disk.entry('%AB.TXT', count=0, first=0)
        raw = bytearray(disk.blocks[361])
        raw[5] = 0x9b
        entries = parse_directory(bytes(raw) + bytes(896))
        self.assertIn('%9BAB.TXT', entries)

    def test_unknown_and_256_byte_layouts_rejected(self):
        for raw in (bytes(256), bytes(128), Disk(3, 707).blocks[360]):
            with self.assertRaises(OSError):
                layout(raw)

    def test_chain_batch_is_used_for_sd_but_not_extended_mydos_links(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'abc', (0, 0, 3))
        calls = []
        def chain(drive, first):
            calls.append(first)
            return [disk.blocks[first]]
        disk.read_chain = chain
        self.assertEqual(self.fs(disk).getattr('/HELLO.TXT')['st_size'], 3)
        self.assertEqual(calls, [4])
        disk.entry(flags=0x46)
        self.assertEqual(self.fs(disk).getattr('/HELLO.TXT')['st_size'], 3)
        self.assertEqual(calls, [4, 4])
        vtoc = bytearray(disk.blocks[360])
        vtoc[:3] = bytes((3, 3, 4))  # MyDOS ED, capacity 1027.
        disk.blocks[360] = bytes(vtoc)
        self.assertEqual(self.fs(disk).getattr('/HELLO.TXT')['st_size'], 3)
        self.assertEqual(calls, [4, 4])

    def test_sd_mydos_compact_scan_rejects_high_bits_in_original_link(self):
        disk = Disk(capacity=708)
        disk.entry(flags=0x46, count=2)
        # A corrupt link to 1040 must not be accepted as sector 16 just because
        # the Atari chain command masks high bits.
        disk.read_chain_metadata = lambda *args: [bytes((4, 16, 1)), bytes((0, 0, 1))]
        fs = self.fs(disk)
        with self.assertRaisesRegex(OSError, '1040'):
            fs.getattr('/HELLO.TXT')
        self.assertFalse(fs.sizes)

    def test_compact_sizes_never_become_file_contents(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'actual content', (0, 0, 14))
        calls = []
        def metadata(drive, first):
            calls.append(first)
            return [disk.blocks[first][125:]]
        disk.read_chain_metadata = metadata
        fs = self.fs(disk)
        self.assertEqual(fs.getattr('/HELLO.TXT')['st_size'], 14)
        self.assertEqual(calls, [4])
        self.assertFalse(fs.contents)
        handle = fs.open('/HELLO.TXT', 0)
        self.assertEqual(fs.read('/HELLO.TXT', 20, 0, handle), b'actual content')

    def test_duplicate_name_does_not_hide_later_valid_file(self):
        disk = Disk()
        disk.entry(flags=0x43, count=0)
        disk.entry(slot=1)
        disk.data(4, b'ok', (4, 0, 2))
        fs = self.fs(disk)
        self.assertEqual(fs.readdir('/'), ['.', '..', '%S01-HELLO.TXT', 'HELLO.TXT'])
        with self.assertRaises(OSError):
            fs.open('/HELLO.TXT', 0)
        path = '/%S01-HELLO.TXT'
        self.assertEqual(fs.read(path, 2, 0, fs.open(path, 0)), b'ok')

    def test_swap_during_file_read_does_not_publish_mixed_data(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'old', (0, 0, 3))
        original = disk.read_sector
        def swapped(drive, sector):
            data = original(drive, sector)
            if sector == 4:
                disk.entry(first=5)
            return data
        disk.read_sector = swapped
        fs = self.fs(disk)
        with self.assertRaises(OSError) as cm:
            fs.open('/HELLO.TXT', 0)
        self.assertEqual(cm.exception.errno, errno.ESTALE)
        self.assertFalse(fs.contents)
        self.assertFalse(fs.handles)

    def test_seven_file_size_listing_does_not_reread_directory_per_file(self):
        disk = Disk()
        for slot in range(7):
            disk.entry(f'FILE{slot}.TXT', slot=slot, first=4+slot)
            disk.data(4+slot, b'abc', (slot << 2, 0, 3))
        now = [0]
        metadata_calls = []
        def metadata(drive, first):
            metadata_calls.append(first)
            now[0] += .5
            return [disk.blocks[first][125:]]
        disk.read_chain_metadata = metadata
        fs = ReadOnlyDiskFS(disk, 2, clock=lambda: now[0])
        names = fs.readdir('/')[2:]
        disk.reads.clear()
        for name in names:
            self.assertEqual(fs.getattr('/'+name)['st_size'], 3)
        self.assertEqual(len(metadata_calls), 7)
        self.assertEqual(disk.reads, [])
        for name in names:
            fs.getattr('/'+name)
        self.assertEqual(len(metadata_calls), 7)
        self.assertFalse(fs.contents)

    def test_compact_media_check_detects_swap_without_full_reads_when_unchanged(self):
        disk = Disk()
        disk.entry()
        disk.data(4, b'A', (0, 0, 1))
        checks = []
        def verify(drive, sector, expected):
            checks.append(sector)
            if expected != b''.join(disk.blocks[n] for n in range(360, 369)):
                raise ValueError('changed metadata')
        disk.verify_metadata = verify
        fs = self.fs(disk)
        fh = fs.open('/HELLO.TXT', 0)
        self.assertEqual(checks, [360, 360])  # Initial snapshot and forced check after content read.
        disk.reads.clear()
        fs.check_media(force=True)
        self.assertEqual(disk.reads, [])
        disk.entry(first=5)
        disk.data(5, b'B', (0, 0, 1))
        self.assertTrue(fs.check_media(force=True))
        with self.assertRaises(OSError) as cm:
            fs.read('/HELLO.TXT', 1, 0, fh)
        self.assertEqual(cm.exception.errno, errno.ESTALE)

    def test_compact_root_check_still_checks_mydos_subdirectories(self):
        disk = Disk(capacity=708)
        disk.entry('DIR', first=100, count=8, flags=0x10)
        disk.entry(directory=100)
        fs = self.fs(disk)
        fs.readdir('/DIR')
        disk.verify_metadata = lambda *args: None  # Root metadata is unchanged.
        disk.entry('NEW.TXT', directory=100)
        self.assertTrue(fs.check_media(force=True))
        self.assertIn('NEW.TXT', fs.readdir('/DIR'))


if __name__ == '__main__':
    unittest.main()

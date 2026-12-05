"""Directory access counts and invalidation, independent of hardware speed."""
import errno
import os
import tempfile
import unittest
from unittest.mock import patch

from adaptive import AdaptiveDiskFS
from demo import DemoDisk
from dos2 import parse_directory
from dos2_write import plan_create
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS


def tree_disk():
    disk = DemoDisk(mydos=True)
    starts = {}

    def add(name, parent=361, directory=False):
        plan = plan_create(disk.sectors, name, b'' if directory else b'content',
                           directory_start=parent, is_directory=directory)
        for change in plan.changes:
            disk.sectors[change.sector] = change.data
        return next(e.first_sector for e in parse_directory(disk.read_sectors(3, parent)) if e.name == name)

    for name in ('ONE', 'TWO', 'THREE'):
        starts[name] = add(name, directory=True)
        add('FILE.TXT', parent=starts[name])
    starts['ONE/NEST'] = add('NEST', parent=starts['ONE'], directory=True)
    add('DEEP.TXT', parent=starts['ONE/NEST'])

    def verify(drive, sector, expected):
        if b''.join(disk.sectors[n] for n in range(sector, sector+len(expected)//128)) != expected:
            raise ValueError('metadata changed')
    disk.verify_metadata = verify
    return disk, starts


class LazyDirectoryTests(unittest.TestCase):
    kinds = ('writable', 'readonly', 'adaptive', 'protected')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 0

    def make_fs(self, kind, disk):
        cls = {'writable': DiskFS, 'readonly': ReadOnlyDiskFS,
               'adaptive': AdaptiveDiskFS, 'protected': AdaptiveDiskFS}[kind]
        if kind == 'protected':
            disk.write_protected = True
        fs = cls(disk, 3, self.temp.name, exact_sizes=False, media_interval=5)
        if kind == 'writable':
            fs.media.clock = lambda: self.now
        else:
            fs.clock = lambda: self.now
        return fs

    def rename_child(self, disk, start):
        block = bytearray(disk.sectors[start])
        block[5:13] = b'CHANGED '
        disk.sectors[start] = bytes(block)

    def test_startup_and_root_refresh_do_not_visit_children(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                disk, starts = tree_disk()
                fs = self.make_fs(kind, disk)
                with patch.object(disk, 'read_sectors', wraps=disk.read_sectors) as reads:
                    fs.check_media(force=True)
                    self.assertIn('ONE', fs.readdir('/', 0))
                    self.assertEqual({call.args[1] for call in reads.call_args_list}, {361})
                    reads.reset_mock()
                    for _ in range(3):
                        self.now += 6
                        fs.readdir('/', 0)
                        fs.getattr('/ONE')
                    self.assertEqual(reads.call_count, 0)

    def test_navigation_reads_only_path_and_reuses_validated_directories(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                disk, starts = tree_disk()
                fs = self.make_fs(kind, disk)
                fs.readdir('/', 0)
                with patch.object(disk, 'read_sectors', wraps=disk.read_sectors) as reads:
                    self.assertIn('DEEP.TXT', fs.readdir('/ONE/NEST', 0))
                    self.assertEqual([call.args[1] for call in reads.call_args_list],
                                     [starts['ONE'], starts['ONE'], starts['ONE/NEST'], starts['ONE/NEST']])
                    reads.reset_mock()
                    for _ in range(10):
                        fs.getattr('/ONE/NEST/DEEP.TXT')
                        fs.readdir('/ONE/NEST', 0)
                    self.assertEqual(reads.call_count, 0)
                    self.now += 6
                    fs.readdir('/ONE/NEST', 0)
                    self.assertEqual([call.args[1] for call in reads.call_args_list],
                                     [starts['ONE'], starts['ONE/NEST']])

    def test_root_activity_cannot_postpone_child_change_detection(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                disk, starts = tree_disk()
                fs = self.make_fs(kind, disk)
                fs.readdir('/ONE', 0)
                fs.readdir('/TWO', 0)
                handle = fs.open('/ONE/FILE.TXT', os.O_RDONLY)
                self.now += 6
                fs.readdir('/', 0)  # Refresh root's timer, not ONE's timer.
                self.rename_child(disk, starts['ONE'])
                with patch.object(disk, 'read_sectors', wraps=disk.read_sectors) as reads:
                    self.assertIn('CHANGED.TXT', fs.readdir('/ONE', 0))
                    self.assertNotIn(starts['TWO'], [call.args[1] for call in reads.call_args_list])
                with self.assertRaises(OSError) as error:
                    fs.read('/ONE/FILE.TXT', 99, 0, handle)
                self.assertEqual(error.exception.errno, errno.ESTALE)
                fs.release('/ONE/FILE.TXT', handle)

    def test_read_handle_checks_its_parent_even_without_relisting(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                disk, starts = tree_disk()
                fs = self.make_fs(kind, disk)
                handle = fs.open('/ONE/FILE.TXT', os.O_RDONLY)
                self.rename_child(disk, starts['ONE'])
                self.now += 6
                with self.assertRaises(OSError) as error:
                    fs.read('/ONE/FILE.TXT', 99, 0, handle)
                self.assertEqual(error.exception.errno, errno.ESTALE)
                fs.release('/ONE/FILE.TXT', handle)

    def test_write_checks_changed_sibling_even_within_poll_interval(self):
        disk, starts = tree_disk()
        fs = self.make_fs('adaptive', disk)
        fs.readdir('/TWO', 0)
        handle = fs.open('/ONE/FILE.TXT', os.O_WRONLY)
        fs.write('/ONE/FILE.TXT', b'edit', 0, handle)
        self.rename_child(disk, starts['TWO'])
        before = dict(disk.sectors)
        with self.assertRaises(OSError) as error:
            fs.flush('/ONE/FILE.TXT', handle)
        self.assertEqual(error.exception.errno, errno.ESTALE)
        self.assertEqual(disk.sectors, before)
        self.assertFalse(disk.writes)

    def test_mutation_discovers_cold_tree_and_rejects_corruption_before_write(self):
        disk, starts = tree_disk()
        # Duplicate child names are readable via the broad reader, not writable.
        block = bytearray(disk.sectors[starts['TWO']])
        block[16:32] = block[:16]
        disk.sectors[starts['TWO']] = bytes(block)
        fs = self.make_fs('adaptive', disk)
        self.assertIn('TWO', fs.readdir('/', 0))
        handle = fs.create('/NEW.TXT', 0o644)
        fs.write('/NEW.TXT', b'new', 0, handle)
        with self.assertRaises(OSError):
            fs.flush('/NEW.TXT', handle)
        self.assertFalse(disk.writes)
        self.assertIsInstance(fs.backend, ReadOnlyDiskFS)

    def test_cold_child_retains_readonly_fallback_on_navigation(self):
        disk, starts = tree_disk()
        block = bytearray(disk.sectors[starts['TWO']])
        block[16:32] = block[:16]
        disk.sectors[starts['TWO']] = bytes(block)
        fs = self.make_fs('adaptive', disk)
        fs.readdir('/', 0)
        self.assertIsInstance(fs.backend, DiskFS)
        self.assertIn('%S01-FILE.TXT', fs.readdir('/TWO', 0))
        self.assertIsInstance(fs.backend, ReadOnlyDiskFS)
        self.assertFalse(disk.writes)

    def test_access_can_trigger_cold_child_readonly_fallback(self):
        disk, starts = tree_disk()
        block = bytearray(disk.sectors[starts['TWO']])
        block[16:32] = block[:16]
        disk.sectors[starts['TWO']] = bytes(block)
        fs = self.make_fs('adaptive', disk)
        self.assertEqual(fs.access('/TWO/FILE.TXT', os.R_OK), 0)
        self.assertIsInstance(fs.backend, ReadOnlyDiskFS)
        self.assertFalse(disk.writes)

    def test_child_read_failure_invalidates_handle_on_same_disk(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                disk, starts = tree_disk()
                fs = self.make_fs(kind, disk)
                handle = fs.open('/ONE/FILE.TXT', os.O_RDONLY)
                self.now += 6
                original = disk.read_sectors
                def failed(drive, sector):
                    if sector == starts['ONE']:
                        raise OSError(errno.EIO, 'disk removed during child read')
                    return original(drive, sector)
                with patch.object(disk, 'read_sectors', side_effect=failed):
                    with self.assertRaises(OSError):
                        fs.read('/ONE/FILE.TXT', 99, 0, handle)
                fs.check_media(force=True)
                self.assertIn('FILE.TXT', fs.readdir('/ONE', 0))
                with self.assertRaises(OSError) as error:
                    fs.read('/ONE/FILE.TXT', 99, 0, handle)
                self.assertEqual(error.exception.errno, errno.ESTALE)
                fs.release('/ONE/FILE.TXT', handle)

    def test_change_during_last_parent_resolution_cannot_commit_old_buffer(self):
        disk, starts = tree_disk()
        fs = self.make_fs('adaptive', disk)
        handle = fs.open('/ONE/FILE.TXT', os.O_WRONLY)
        fs.write('/ONE/FILE.TXT', b'edit', 0, handle)
        original = fs.backend.parent_start
        changed = False
        def change_before_parent(name, writable=False):
            nonlocal changed
            if not changed:
                changed = True
                self.rename_child(disk, starts['ONE'])
                self.now += 6
            return original(name, writable=writable)
        with patch.object(fs.backend, 'parent_start', side_effect=change_before_parent):
            with self.assertRaises(OSError) as error:
                fs.flush('/ONE/FILE.TXT', handle)
        self.assertEqual(error.exception.errno, errno.ESTALE)
        self.assertFalse(disk.writes)

    def test_deep_path_resolution_is_iterative_and_does_not_visit_siblings(self):
        disk, starts = tree_disk()
        parent = 361
        path = ''
        expected = []
        for i in range(24):
            name = f'N{i}'
            for change in plan_create(disk.sectors, name, b'', directory_start=parent,
                                      is_directory=True).changes:
                disk.sectors[change.sector] = change.data
            parent = next(e.first_sector for e in parse_directory(disk.read_sectors(3, parent)) if e.name == name)
            expected.extend([parent, parent])
            path += '/'+name
        fs = self.make_fs('adaptive', disk)
        fs.readdir('/', 0)
        with patch.object(disk, 'read_sectors', wraps=disk.read_sectors) as reads:
            self.assertEqual(fs.readdir(path, 0), ['.', '..'])
            self.assertEqual([call.args[1] for call in reads.call_args_list], expected)


if __name__ == '__main__':
    unittest.main()

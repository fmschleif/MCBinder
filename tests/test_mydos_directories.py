import errno
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from demo import DemoDisk
from filesystem import DiskFS
from dos2_write import audit_snapshot, plan_create, capture_snapshot
from test_mydos_write import mydos_disk


class MyDOSDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.disk = mydos_disk()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fs = DiskFS(self.disk, 1, self.temp.name, media_interval=0)

    def save(self, path, data, create=True):
        fh = self.fs.create(path, 0o644) if create else self.fs.open(path, os.O_WRONLY | os.O_TRUNC)
        self.fs.write(path, data, 0, fh)
        self.fs.flush(path, fh)
        self.fs.release(path, fh)

    def test_directory_files_roundtrip_remount_and_remove(self):
        free = self.fs.statfs('/')['f_bfree']
        self.fs.mkdir('/DOCS', 0o755)
        entry = self.fs.entry('DOCS')
        self.assertEqual(entry.flags, 0x10)
        self.assertEqual(entry.sectors, 8)
        self.assertEqual(b''.join(self.disk.sectors[n] for n in range(entry.first_sector, entry.first_sector+8)), bytes(1024))
        self.assertTrue(stat.S_ISDIR(self.fs.getattr('/DOCS')['st_mode']))
        self.assertEqual(self.fs.readdir('/DOCS', 0), ['.', '..'])
        self.assertEqual(self.fs.statfs('/')['f_bfree'], free-8)
        self.save('/DOCS/NOTE.TXT', b'a' * 126)
        self.save('/DOCS/NOTE.TXT', b'edited', create=False)
        self.fs.rename('/DOCS/NOTE.TXT', '/DOCS/OTHER.TXT')
        self.fs.chmod('/DOCS/OTHER.TXT', 0o444)
        with self.assertRaises(OSError): self.fs.unlink('/DOCS/OTHER.TXT')
        self.fs.chmod('/DOCS/OTHER.TXT', 0o644)
        self.save('/DOCS/NOTE.TXT', b'new')
        self.fs.rename('/DOCS/NOTE.TXT', '/DOCS/OTHER.TXT')
        self.fs = DiskFS(self.disk, 1, self.temp.name, media_interval=0)
        self.assertEqual(self.fs.readdir('/DOCS', 0), ['.', '..', 'OTHER.TXT'])
        self.assertEqual(self.fs.contents('DOCS/OTHER.TXT'), b'new')
        with self.assertRaises(OSError) as caught: self.fs.rmdir('/DOCS')
        self.assertEqual(caught.exception.errno, errno.ENOTEMPTY)
        self.fs.rename('/DOCS', '/TEXTS')
        self.assertEqual(self.fs.contents('TEXTS/OTHER.TXT'), b'new')
        self.fs.unlink('/TEXTS/OTHER.TXT')
        self.fs.rmdir('/TEXTS')
        self.assertEqual(self.fs.statfs('/')['f_bfree'], free)
        audit_snapshot(self.disk.sectors)

    def test_equal_names_and_slots_in_multiple_directories(self):
        for folder in ('ONE', 'TWO'):
            self.fs.mkdir('/'+folder, 0o755)
            self.save('/'+folder+'/SAME.TXT', folder.encode())
        self.save('/SAME.TXT', b'root')
        for folder in ('ONE', 'TWO'):
            self.assertEqual(self.fs.contents(folder+'/SAME.TXT'), folder.encode())
        self.assertEqual(self.fs.contents('SAME.TXT'), b'root')
        self.fs.unlink('/ONE/SAME.TXT')
        self.assertEqual(self.fs.contents('TWO/SAME.TXT'), b'TWO')
        audit_snapshot(capture_snapshot(self.disk, 1, metadata_only=True))

    def test_refusals_do_not_write_or_poison_mount(self):
        self.fs.mkdir('/DOCS', 0o755)
        operations = [lambda: self.fs.mkdir('/MISSING/NESTED', 0o755),
                      lambda: self.fs.open('/DOCS', os.O_WRONLY | os.O_TRUNC),
                      lambda: self.fs.unlink('/DOCS'),
                      lambda: self.fs.mkdir('/DOCS', 0o755),
                      lambda: self.fs.create('/MISSING/FILE', 0o644),
                      lambda: self.fs.rename('/HELLO.TXT', '/DOCS/HELLO.TXT')]
        before = list(self.disk.writes)
        for op in operations:
            with self.assertRaises(OSError): op()
        self.assertEqual(self.disk.writes, before)
        self.assertFalse(self.fs.failed)
        self.fs.chmod('/DOCS', 0o555)
        with self.assertRaises(OSError): self.save('/DOCS/NO.TXT', b'x')
        self.fs.chmod('/DOCS', 0o755)
        self.save('/DOCS/YES.TXT', b'ok')

    def test_only_mydos_sd_mkdir(self):
        disk = DemoDisk()
        fs = DiskFS(disk, 1, self.temp.name)
        with self.assertRaises(OSError) as caught: fs.mkdir('/DOCS', 0o755)
        self.assertEqual(caught.exception.errno, errno.EOPNOTSUPP)
        self.assertFalse(disk.writes)

    def test_mkdir_failures_stop_without_retry(self):
        for fail in range(1, 11):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as folder:
                disk = mydos_disk()
                fs = DiskFS(disk, 1, folder)
                write = disk.write_sector
                def failing(drive, sector, data):
                    write(drive, sector, data)
                    if len(disk.writes) == fail: raise TimeoutError('lost reply')
                with patch.object(disk, 'write_sector', side_effect=failing), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                    fs.mkdir('/DOCS', 0o755)
                writes = list(disk.writes)
                with self.assertRaises(OSError): fs.mkdir('/NEXT', 0o755)
                self.assertEqual(disk.writes, writes)
                journal = next(Path(folder).glob('*.jsonl'))
                self.assertEqual(json.loads(journal.read_text().splitlines()[0])['operation'], 'mkdir')

    def test_child_change_invalidates_open_handles(self):
        self.fs.mkdir('/DOCS', 0o755)
        self.save('/DOCS/ONE.TXT', b'one')
        fh = self.fs.open('/DOCS/ONE.TXT', os.O_RDONLY)
        start = self.fs.entry('DOCS').first_sector
        block = bytearray(self.disk.sectors[start])
        block[5:13] = b'TWO     '
        self.disk.sectors[start] = bytes(block)
        with self.assertLogs(level='WARNING'):
            self.assertIn('TWO.TXT', self.fs.readdir('/DOCS', 0))
        with self.assertRaises(OSError) as caught: self.fs.read('/DOCS/ONE.TXT', 20, 0, fh)
        self.assertEqual(caught.exception.errno, errno.ESTALE)

    def test_crosslinks_and_directory_cycles_audit_rejected(self):
        self.fs.mkdir('/DOCS', 0o755)
        self.save('/DOCS/FILE.TXT', b'file')
        start = self.fs.entry('DOCS').first_sector
        original = self.disk.sectors[start]
        for pointer, flag, count in ((4, 0x42, 1), (start, 0x10, 8)):
            block = bytearray(original)
            block[0] = flag
            block[1:3] = count.to_bytes(2, 'little')
            block[3:5] = pointer.to_bytes(2, 'little')
            self.disk.sectors[start] = bytes(block)
            with self.assertRaises(ValueError): audit_snapshot(self.disk.sectors)
        self.disk.sectors[start] = original

    def test_fragmented_space_cannot_allocate_directory(self):
        from dos2_write import PlanningSpaceError
        reserved = set(range(4, 721, 8))
        with self.assertRaises(PlanningSpaceError):
            plan_create(self.disk.sectors, 'DOCS', b'', is_directory=True, reserved_sectors=reserved)
        self.assertFalse(self.disk.writes)

    def test_full_child_directory_does_not_block_root(self):
        self.fs.mkdir('/DOCS', 0o755)
        start = self.fs.entry('DOCS').first_sector
        for i in range(64):
            plan = plan_create(self.disk.sectors, f'F{i}', b'', directory_start=start)
            for change in plan.changes:
                self.disk.sectors[change.sector] = change.data
        self.fs = DiskFS(self.disk, 1, self.temp.name)
        before = list(self.disk.writes)
        with self.assertRaises(OSError) as caught: self.save('/DOCS/FULL', b'x')
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertFalse(self.fs.failed)
        self.assertEqual(self.disk.writes, before)
        self.save('/ROOT.TXT', b'root still usable')
        self.assertEqual(self.fs.contents('ROOT.TXT'), b'root still usable')
        audit_snapshot(self.disk.sectors)

    def test_nested_roundtrip(self):
        free = self.fs.statfs('/')['f_bfree']
        for path in ('/ONE', '/ONE/TWO', '/ONE/TWO/THREE'):
            self.fs.mkdir(path, 0o755)
        self.save('/ONE/TWO/THREE/FILE.TXT', b'nested')
        self.fs = DiskFS(self.disk, 1, self.temp.name, media_interval=0)
        self.assertEqual(self.fs.contents('ONE/TWO/THREE/FILE.TXT'), b'nested')
        self.fs.rename('/ONE', '/NEW')
        self.save('/NEW/TWO/THREE/FILE.TXT', b'changed', create=False)
        self.assertEqual(self.fs.contents('NEW/TWO/THREE/FILE.TXT'), b'changed')
        self.fs.unlink('/NEW/TWO/THREE/FILE.TXT')
        for path in ('/NEW/TWO/THREE', '/NEW/TWO', '/NEW'):
            self.fs.rmdir(path)
        self.assertEqual(self.fs.statfs('/')['f_bfree'], free)
        audit_snapshot(capture_snapshot(self.disk, 1))

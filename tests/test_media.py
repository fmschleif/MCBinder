import errno
import os
import tempfile
import unittest
from unittest.mock import patch

from demo import DemoDisk
from dos2_write import plan_create
from filesystem import DiskFS


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = DemoDisk()
        self.front = dict(self.disk.sectors)
        self.fs = DiskFS(self.disk, 2, self.temp.name, media_interval=5)
        self.now = 0
        self.fs.media.clock = lambda: self.now
        self.fs.check_media(force=True)

    def swap(self, sectors):
        self.disk.sectors = dict(sectors)
        self.now += 6

    def other(self):
        other = DemoDisk()
        plan = plan_create(other.sectors, 'BACK.TXT', b'back side')
        for c in plan.changes: other.sectors[c.sector] = c.data
        return other.sectors

    def test_front_back_front_reloads_directory_and_space(self):
        self.fs.getattr('/HELLO.TXT')
        self.fs.contents('HELLO.TXT')
        self.swap(self.other())
        self.assertIn('BACK.TXT', self.fs.readdir('/', 0))
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 705)
        self.swap(self.front)
        self.assertEqual(self.fs.readdir('/', 0), ['.', '..', 'HELLO.TXT'])
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 706)
        self.assertEqual(self.fs.contents('HELLO.TXT'), b'JoyMC FUSE demo disk.\n')

    def test_invalid_layout_then_supported_disk_recovers(self):
        bad = self.other()
        bad[360] = bytes(128)
        self.swap(bad)
        with self.assertRaises(OSError): self.fs.readdir('/', 0)
        self.assertFalse(self.fs.failed)
        self.swap(self.front)
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertIsNone(self.fs.media.error)

    def test_bad_chain_not_retried_forever_and_front_recovers(self):
        bad = dict(self.front)
        directory = bytearray(bad[361])
        directory[1:3] = (36).to_bytes(2, 'little')
        bad[361] = bytes(directory)
        self.swap(bad)
        self.fs.readdir('/', 0)
        with self.assertRaises(OSError): self.fs.getattr('/HELLO.TXT')
        with patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('repeated invalid chain read')):
            for _ in range(3):
                self.now += 6
                with self.assertRaises(OSError): self.fs.getattr('/HELLO.TXT')
        self.swap(self.front)
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], 22)

    def test_removal_then_same_disk_reinsertion_invalidates_old_handles(self):
        fh = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        self.now += 6
        with patch.object(self.disk, 'read_sector', side_effect=TimeoutError('no disk')):
            with self.assertRaises(OSError): self.fs.readdir('/', 0)
        self.now += 6
        self.assertIn('HELLO.TXT', self.fs.readdir('/', 0))
        with self.assertRaises(OSError) as caught: self.fs.read('/HELLO.TXT', 100, 0, fh)
        self.assertEqual(caught.exception.errno, errno.ESTALE)

    def test_dirty_handle_never_commits_to_replacement_disk(self):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', b'old disk edit', 0, fh)
        other = dict(self.other())
        # Immediate save detects a swap even inside the polling interval.
        self.disk.sectors = dict(other)
        with self.assertRaises(OSError) as caught: self.fs.flush('/HELLO.TXT', fh)
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertEqual(self.disk.sectors, other)
        self.assertFalse(self.disk.writes)
        self.assertFalse(self.fs.failed)
        self.assertIn('BACK.TXT', self.fs.readdir('/', 0))

    def test_pending_create_disappears_after_swap_but_is_not_written(self):
        fh = self.fs.create('/PENDING.TXT', 0o644)
        self.fs.write('/PENDING.TXT', b'data', 0, fh)
        self.swap(self.other())
        self.assertNotIn('PENDING.TXT', self.fs.readdir('/', 0))
        with self.assertRaises(OSError) as caught: self.fs.flush('/PENDING.TXT', fh)
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertFalse(self.disk.writes)
        self.fs.release('/PENDING.TXT', fh)

    def test_change_before_rename_aborts_stale_request(self):
        self.disk.sectors = dict(self.other())
        with self.assertRaises(OSError) as caught: self.fs.rename('/HELLO.TXT', '/NEW.TXT')
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertFalse(self.disk.writes)
        self.fs.rename('/HELLO.TXT', '/NEW.TXT')
        self.assertIn('NEW.TXT', self.fs.readdir('/', 0))

    def test_unsupported_initial_audit_does_not_poison_new_media(self):
        bad = dict(self.front)
        vtoc = bytearray(bad[360]); vtoc[10] &= ~0x04
        vtoc[3:5] = (705).to_bytes(2, 'little')
        bad[360] = bytes(vtoc)
        self.swap(bad)
        self.fs.readdir('/', 0)
        fh = self.fs.create('/NEW.TXT', 0o644)
        with self.assertLogs(level='WARNING'), self.assertRaises(OSError): self.fs.flush('/NEW.TXT', fh)
        self.assertFalse(self.fs.failed)
        self.assertFalse(self.disk.writes)
        self.swap(self.front)
        self.fs.readdir('/', 0)
        fresh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.flush('/NEW.TXT', fresh)
        self.assertIn('NEW.TXT', self.fs.readdir('/', 0))

    def test_uncertain_write_failure_is_not_cleared_by_disk_swap(self):
        self.disk.fail = True
        with self.assertLogs(level='ERROR'), self.assertRaises(OSError): self.fs.chmod('/HELLO.TXT', 0o444)
        self.assertTrue(self.fs.failed)
        self.disk.fail = False
        self.swap(self.other())
        self.fs.readdir('/', 0)
        with self.assertRaises(OSError): self.fs.create('/NEW.TXT', 0o644)
        self.assertTrue(self.fs.failed)

    def test_checks_are_throttled_between_panel_queries(self):
        with patch.object(self.disk, 'read_sector', wraps=self.disk.read_sector) as reads:
            for _ in range(20):
                self.fs.readdir('/', 0)
                self.fs.statfs('/')
            self.assertEqual(reads.call_count, 0)
            self.now += 6
            self.fs.readdir('/', 0)
            self.assertEqual(reads.call_count, 1)

    def test_transient_chain_read_error_can_recover_on_same_disk(self):
        with patch.object(self.disk, 'read_chain_metadata', side_effect=RuntimeError('temporary read error')):
            with self.assertRaises(OSError): self.fs.getattr('/HELLO.TXT')
        self.now += 6
        self.fs.readdir('/', 0)
        self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], 22)

    def test_bad_owner_does_not_hide_directory_or_other_files(self):
        other = self.other()
        # BACK.TXT is in slot 1; reproduce HIGH.DAT's owner-zero trailer.
        first = int.from_bytes(other[361][19:21], 'little')
        block = bytearray(other[first])
        block[125] &= 3
        other[first] = bytes(block)
        self.swap(other)
        self.fs.readdir('/', 0)
        handle = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        with self.assertLogs(level='WARNING'), self.assertRaises(OSError):
            self.fs.getattr('/BACK.TXT')
        self.assertIsNone(self.fs.media.error)
        self.assertIn('BACK.TXT', self.fs.readdir('/', 0))
        self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], 22)
        self.assertEqual(self.fs.read('/HELLO.TXT', 22, 0, handle), b'JoyMC FUSE demo disk.\n')
        with patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('repeated bad file read')):
            with self.assertRaises(OSError): self.fs.getattr('/BACK.TXT')
        with self.assertRaises(OSError): self.fs.open('/BACK.TXT', os.O_RDONLY)
        self.assertIsNone(self.fs.media.error)
        # A write still performs the global allocation/ownership audit.
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.write('/NEW.TXT', b'new', 0, fh)
        with self.assertLogs(level='WARNING'), self.assertRaises(OSError):
            self.fs.flush('/NEW.TXT', fh)
        self.assertFalse(self.disk.writes)

    def test_bad_file_size_recovers_after_retry_without_metadata_change(self):
        with patch.object(self.disk, 'read_chain_metadata', return_value=[bytes([4, 0, 22])]):
            with self.assertLogs(level='WARNING'), self.assertRaises(OSError):
                self.fs.getattr('/HELLO.TXT')
        self.assertIsNone(self.fs.media.error)
        self.now += 31
        self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], 22)

    def test_rejected_delete_keeps_directory_and_good_files_readable(self):
        other = self.other()
        first = int.from_bytes(other[361][19:21], 'little')
        block = bytearray(other[first])
        block[125] &= 3
        other[first] = bytes(block)
        self.swap(other)
        self.fs.readdir('/', 0)
        epoch = self.fs.media.epoch
        original = dict(self.disk.sectors)
        for _ in range(2):
            with self.assertLogs(level='WARNING'), self.assertRaises(OSError) as caught:
                self.fs.unlink('/HELLO.TXT')
            self.assertIn('before any write', str(caught.exception))
            self.assertIsNone(self.fs.media.error)
            self.assertFalse(self.fs.failed)
            self.assertEqual(self.fs.media.epoch, epoch)
            self.assertEqual(self.fs.readdir('/', 0), ['.', '..', 'BACK.TXT', 'HELLO.TXT'])
            self.assertEqual(self.fs.contents('HELLO.TXT'), b'JoyMC FUSE demo disk.\n')
            self.assertEqual(self.disk.sectors, original)
            self.assertFalse(self.disk.writes)
        self.swap(self.front)
        self.fs.readdir('/', 0)
        self.fs.unlink('/HELLO.TXT')
        self.assertEqual(self.fs.readdir('/', 0), ['.', '..'])

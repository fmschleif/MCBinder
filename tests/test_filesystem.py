import errno
import logging
from pathlib import Path
import tempfile
import unittest
import os
from unittest.mock import patch
from filesystem import DiskFS, MAX_SIZE
from demo import DemoDisk


class FilesystemTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = DemoDisk()
        self.fs = DiskFS(self.disk, 2, Path(self.temp.name))

    def test_exact_size_read_and_refresh(self):
        self.assertEqual(self.fs.readdir('/', 0), ['.', '..', 'HELLO.TXT'])
        size = self.fs.getattr('/HELLO.TXT')['st_size']
        self.assertEqual(size, len(b'JoyMC FUSE demo disk.\n'))
        fh = self.fs.open('/hello.txt', os.O_RDONLY)
        self.assertEqual(self.fs.read('/hello.txt', 100, 0, fh), b'JoyMC FUSE demo disk.\n')
        self.fs.release('/hello.txt', fh)

    def test_native_rename_and_chmod(self):
        self.fs.chmod('/HELLO.TXT', 0o444)
        self.assertFalse(self.fs.getattr('/HELLO.TXT')['st_mode'] & 0o222)
        with self.assertRaises(OSError) as caught: self.fs.rename('/HELLO.TXT', '/NEW.TXT')
        self.assertEqual(caught.exception.errno, errno.EACCES)
        self.fs.chmod('/HELLO.TXT', 0o644)
        self.fs.rename('/HELLO.TXT', '/NEW.TXT')
        self.assertIn('NEW.TXT', self.fs.readdir('/', 0))
        self.assertNotIn('HELLO.TXT', self.fs.readdir('/', 0))
        self.assertEqual(self.disk.writes, [361, 361, 361])

    def test_create_flush_once_and_delete(self):
        fh = self.fs.create('/NEW.BIN', 0o644)
        self.fs.write('/NEW.BIN', b'abc', 0, fh)
        self.fs.write('/NEW.BIN', b'z', 5, fh)
        self.fs.flush('/NEW.BIN', fh)
        writes = list(self.disk.writes)
        self.fs.flush('/NEW.BIN', fh)
        self.fs.release('/NEW.BIN', fh)
        self.assertEqual(self.disk.writes, writes)
        self.assertEqual(self.fs.getattr('/NEW.BIN')['st_size'], 6)
        self.assertEqual(self.fs.contents('NEW.BIN'), b'abc\0\0z')
        self.fs.unlink('/NEW.BIN')
        self.assertNotIn('NEW.BIN', self.fs.readdir('/', 0))

    def test_duplicate_create_and_open_file_rename_rejected(self):
        with self.assertRaises(OSError): self.fs.create('/hello.txt', 0o644)
        fh = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        with self.assertRaises(OSError): self.fs.rename('/HELLO.TXT', '/NEW.TXT')
        self.fs.release('/HELLO.TXT', fh)
        self.assertFalse(self.disk.writes)

    def test_failure_stops_all_later_mutations(self):
        self.disk.fail = True
        with self.assertLogs(level=logging.ERROR), self.assertRaises(OSError): self.fs.chmod('/HELLO.TXT', 0o444)
        writes = list(self.disk.writes)
        with self.assertRaises(OSError): self.fs.chmod('/HELLO.TXT', 0o644)
        self.assertEqual(self.disk.writes, writes)
        self.assertEqual(len(list(Path(self.temp.name).glob('*.jsonl'))), 1)

    def test_failed_upload_never_retried_or_published(self):
        fh = self.fs.create('/NEW.BIN', 0o644)
        self.fs.write('/NEW.BIN', b'payload', 0, fh)
        self.disk.fail = True
        with self.assertLogs(level=logging.ERROR), self.assertRaises(OSError): self.fs.flush('/NEW.BIN', fh)
        writes = list(self.disk.writes)
        with self.assertRaises(OSError): self.fs.flush('/NEW.BIN', fh)
        self.fs.release('/NEW.BIN', fh)
        self.assertEqual(self.disk.writes, writes)
        self.assertNotIn('NEW.BIN', self.fs.readdir('/', 0))

    def test_too_large_upload_not_committed_on_close(self):
        fh = self.fs.create('/BIG.BIN', 0o644)
        with self.assertRaises(OSError): self.fs.write('/BIG.BIN', b'x', MAX_SIZE, fh)
        with self.assertRaises(OSError): self.fs.flush('/BIG.BIN', fh)
        self.fs.release('/BIG.BIN', fh)
        self.assertFalse(self.disk.writes)

    def test_invalid_names_and_nested_paths(self):
        for path in ('/../x', '/dir/file', '/TOOLONGNAME.TXT'):
            with self.assertRaises(OSError): self.fs.create(path, 0o644)
        self.assertFalse(self.disk.writes)

    def test_rename_and_lock_do_not_reread_contents(self):
        with patch.object(self.disk, 'read_chain', wraps=self.disk.read_chain) as chains:
            expected = self.fs.getattr('/HELLO.TXT')['st_size']
            self.assertEqual(chains.call_count, 1)
            self.fs.chmod('/HELLO.TXT', 0o444)
            self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], expected)
            self.fs.chmod('/HELLO.TXT', 0o644)
            self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
            self.assertEqual(self.fs.getattr('/OTHER.TXT')['st_size'], expected)
            self.assertEqual(chains.call_count, 1)

    def test_repeated_metadata_queries_never_poll_disk(self):
        with patch.object(self.disk, 'read_sectors', wraps=self.disk.read_sectors) as directory, patch.object(self.disk, 'read_sector', wraps=self.disk.read_sector) as sectors:
            for _ in range(100):
                self.fs.readdir('/', 0)
                self.fs.statfs('/')
            self.assertEqual(directory.call_count, 1)
            self.assertEqual(sectors.call_count, 1)

    def test_reused_chain_never_returns_deleted_contents(self):
        self.fs.getattr('/HELLO.TXT')
        self.fs.unlink('/HELLO.TXT')
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.write('/NEW.TXT', b'different', 0, fh)
        self.fs.flush('/NEW.TXT', fh)
        self.fs.release('/NEW.TXT', fh)
        self.assertEqual(self.fs.getattr('/NEW.TXT')['st_size'], 9)
        self.assertEqual(self.fs.contents('NEW.TXT'), b'different')

    def test_free_space_invalidated_by_create(self):
        before = self.fs.statfs('/')['f_bfree']
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.flush('/NEW.TXT', fh)
        self.fs.release('/NEW.TXT', fh)
        self.assertEqual(self.fs.statfs('/')['f_bfree'], before-1)

    def test_getattr_uses_only_compact_metadata(self):
        entry = self.fs.entry('HELLO.TXT')
        trailers = self.disk.read_chain_metadata(2, entry.first_sector)
        with patch.object(self.disk, 'read_chain_metadata', return_value=trailers) as compact, patch.object(self.disk, 'read_chain', side_effect=AssertionError('full file read for stat')):
            self.assertEqual(self.fs.getattr('/HELLO.TXT')['st_size'], len(b'JoyMC FUSE demo disk.\n'))
            self.fs.getattr('/HELLO.TXT')
            self.assertEqual(compact.call_count, 1)
        self.assertFalse(self.fs.cache)
        fh = self.fs.open('/HELLO.TXT', os.O_RDONLY)
        self.assertEqual(self.fs.read('/HELLO.TXT', 100, 0, fh), b'JoyMC FUSE demo disk.\n')
        self.fs.release('/HELLO.TXT', fh)

    def test_rename_uses_cached_directory_and_rechecks_target(self):
        self.fs.refresh()
        self.fs.statfs('/')
        with patch.object(self.disk, 'read_sectors', side_effect=AssertionError('directory reread')), patch.object(self.disk, 'read_sector', wraps=self.disk.read_sector) as reads:
            self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
            self.assertEqual(reads.call_args_list, [unittest.mock.call(2, 361), unittest.mock.call(2, 361)])

    def test_post_rename_ui_does_not_read_disk(self):
        self.fs.getattr('/HELLO.TXT')
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        with patch.object(self.disk, 'read_sector', side_effect=AssertionError('UI sector read')), patch.object(self.disk, 'read_sectors', side_effect=AssertionError('UI directory read')), patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('UI chain read')):
            self.assertIn('OTHER.TXT', self.fs.readdir('/', 0))
            self.assertNotIn('HELLO.TXT', self.fs.readdir('/', 0))
            self.fs.getattr('/OTHER.TXT')
            self.fs.statfs('/')

    def test_rename_detects_changed_target_sector_before_write(self):
        real = self.disk.read_sector
        def changing(drive, sector):
            data = real(drive, sector)
            return data[:-1]+b'X' if sector == 361 else data
        with patch.object(self.disk, 'read_sector', side_effect=changing), self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        self.assertFalse(self.disk.writes)

    def test_delete_only_requests_compact_chain_audit(self):
        trailers = self.disk.read_chain_metadata(2, 4)
        with patch.object(self.disk, 'read_chain', side_effect=AssertionError('full payload requested')), patch.object(self.disk, 'read_chain_metadata', return_value=trailers) as compact:
            self.fs.unlink('/HELLO.TXT')
            self.assertEqual(compact.call_count, 1)
        with patch.object(self.disk, 'read_sector', side_effect=AssertionError('UI read')), patch.object(self.disk, 'read_sectors', side_effect=AssertionError('UI read')):
            self.assertEqual(self.fs.readdir('/', 0), ['.', '..'])
            self.assertEqual(self.fs.statfs('/')['f_bfree'], 707)

    def test_delete_rejects_corrupt_metadata_before_writing(self):
        for trailer in (b'\x04\0\x16', b'\0\x04\x16', b'\0\0\x80'):
            with patch.object(self.disk, 'read_chain_metadata', return_value=[trailer]), self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
                self.fs.failed = False
                self.fs.unlink('/HELLO.TXT')
            self.assertFalse(self.disk.writes)

    def test_creation_audit_does_not_download_existing_files(self):
        original_chain = self.disk.read_chain
        original_metadata = self.disk.read_chain_metadata
        existing_start = self.fs.entry('HELLO.TXT').first_sector
        trailers = original_metadata(2, existing_start)
        def read_chain(drive, sector):
            self.assertNotEqual(sector, existing_start, 'creation downloaded existing content')
            return original_chain(drive, sector)
        with patch.object(self.disk, 'read_chain', side_effect=read_chain), patch.object(self.disk, 'read_chain_metadata', return_value=trailers) as compact:
            fh = self.fs.create('/NEW.TXT', 0o644)
            self.fs.write('/NEW.TXT', b'new payload', 0, fh)
            self.fs.flush('/NEW.TXT', fh)
            self.fs.release('/NEW.TXT', fh)
            self.assertEqual(compact.call_count, 1)
        self.assertEqual(self.fs.contents('NEW.TXT'), b'new payload')
        self.assertEqual(self.disk.sectors[existing_start][:22], b'JoyMC FUSE demo disk.\n')
        import json
        journal, = Path(self.temp.name).glob('*.jsonl')
        event = json.loads(journal.read_text().splitlines()[0])
        self.assertEqual(event['audit_scope'], 'metadata-and-chain-trailers')
        for change in event['changes']:
            self.assertEqual(len(bytes.fromhex(change['before'])), 128)

    def test_creation_compact_audit_rejects_wrong_owner(self):
        with patch.object(self.disk, 'read_chain_metadata', return_value=[b'\x04\0\x16']), self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            fh = self.fs.create('/NEW.TXT', 0o644)
            self.fs.flush('/NEW.TXT', fh)
        self.assertFalse(self.disk.writes)

    def test_allocation_audit_shared_across_create_rename_lock_delete(self):
        with patch.object(self.disk, 'read_chain_metadata', wraps=self.disk.read_chain_metadata) as compact:
            fh = self.fs.create('/ONE.TXT', 0o644)
            self.fs.write('/ONE.TXT', b'first', 0, fh)
            self.fs.flush('/ONE.TXT', fh)
            self.fs.release('/ONE.TXT', fh)
            first_calls = compact.call_count
            self.assertGreater(first_calls, 0)
            self.fs.rename('/ONE.TXT', '/TWO.TXT')
            self.fs.chmod('/TWO.TXT', 0o444)
            self.fs.chmod('/TWO.TXT', 0o644)
            self.fs.unlink('/TWO.TXT')
            fh = self.fs.create('/THREE.TXT', 0o644)
            self.fs.write('/THREE.TXT', b'replacement', 0, fh)
            self.fs.flush('/THREE.TXT', fh)
            self.fs.release('/THREE.TXT', fh)
            self.assertEqual(compact.call_count, first_calls)
        from dos2_write import audit_snapshot
        audit_snapshot(self.fs.allocation.sectors)
        self.assertEqual(self.fs.contents('THREE.TXT'), b'replacement')

    def test_changed_metadata_invalidates_allocation_before_next_write(self):
        self.fs.allocation.prepare(self.disk, 2)
        data = bytearray(self.disk.sectors[360]); data[3] ^= 1
        self.disk.sectors[360] = bytes(data)
        with self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.unlink('/HELLO.TXT')
        self.assertFalse(self.disk.writes)
        self.assertIsNone(self.fs.allocation.sectors)
        self.assertTrue(self.fs.failed)

    def test_partial_delete_invalidates_cached_allocation_without_retry(self):
        self.fs.allocation.prepare(self.disk, 2)
        self.disk.fail = True
        with self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.unlink('/HELLO.TXT')
        self.assertIsNone(self.fs.allocation.sectors)
        self.assertEqual(self.disk.writes, [361])
        with self.assertRaises(OSError): self.fs.unlink('/HELLO.TXT')
        self.assertEqual(self.disk.writes, [361])

    def test_cached_delete_has_one_directory_read_and_no_chain_reads(self):
        self.fs.refresh()
        self.fs.allocation.prepare(self.disk, 2)
        with patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('repeated audit')), patch.object(self.disk, 'read_sectors', wraps=self.disk.read_sectors) as directory:
            self.fs.unlink('/HELLO.TXT')
            self.assertEqual(directory.call_count, 1)
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 707)

    def test_create_journal_keeps_real_reused_sector_preimage(self):
        self.fs.unlink('/HELLO.TXT')
        before = self.disk.sectors[4]
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.write('/NEW.TXT', b'new', 0, fh)
        self.fs.flush('/NEW.TXT', fh)
        import json
        prepared = [json.loads(p.read_text().splitlines()[0]) for p in Path(self.temp.name).glob('*.jsonl')]
        creation = next(e for e in prepared if e.get('name') == 'NEW.TXT')
        self.assertTrue(creation['mount_snapshot_reused'])
        data = next(c for c in creation['changes'] if c['role'] == 'data')
        self.assertEqual(bytes.fromhex(data['before']), before)
        self.assertEqual(self.fs.contents('NEW.TXT'), b'new')

    def test_unchanged_chmod_never_touches_disk_or_journal(self):
        self.fs.refresh()
        for locked, modes in ((False, (0o644, 0o600, 0o666)), (True, (0o444, 0o400))):
            if locked:
                self.fs.chmod('/HELLO.TXT', 0o444)
            journals = set(Path(self.temp.name).glob('*.jsonl'))
            with patch.object(self.disk, 'read_sector', side_effect=AssertionError('no-op sector read')), patch.object(self.disk, 'read_sectors', side_effect=AssertionError('no-op directory read')), patch.object(self.disk, 'write_sector', side_effect=AssertionError('no-op write')):
                for mode in modes:
                    self.assertEqual(self.fs.chmod('/HELLO.TXT', mode), 0)
            self.assertEqual(set(Path(self.temp.name).glob('*.jsonl')), journals)
        self.fs.chmod('/HELLO.TXT', 0o644)
        self.assertEqual(self.disk.writes, [361, 361])

    def test_noop_chmod_does_not_hide_failed_mount_or_missing_file(self):
        self.fs.refresh()
        self.fs.failed = True
        with self.assertRaises(OSError) as caught:
            self.fs.chmod('/HELLO.TXT', 0o644)
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.fs.failed = False
        with self.assertRaises(OSError) as caught:
            self.fs.chmod('/MISSING.TXT', 0o644)
        self.assertEqual(caught.exception.errno, errno.ENOENT)

    def test_first_create_reuses_size_chain_after_rename(self):
        self.fs.getattr('/HELLO.TXT')
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        with patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('duplicate chain read')):
            fh = self.fs.create('/NEW.TXT', 0o644)
            self.fs.write('/NEW.TXT', b'new', 0, fh)
            self.fs.flush('/NEW.TXT', fh)
        self.assertEqual(self.fs.contents('OTHER.TXT'), b'JoyMC FUSE demo disk.\n')

    def test_first_delete_reuses_full_read_chain(self):
        self.fs.contents('HELLO.TXT')
        with patch.object(self.disk, 'read_chain_metadata', side_effect=AssertionError('duplicate chain read')):
            self.fs.unlink('/HELLO.TXT')
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 707)
        self.assertFalse(self.fs.chains)

    def test_partial_size_cache_reads_only_missing_chains(self):
        from dos2_write import plan_create
        plan = plan_create(self.disk.sectors, 'BIG.BIN', b'x' * (125 * 65 + 7))
        for change in plan.changes:
            self.disk.sectors[change.sector] = change.data
        self.assertEqual(self.fs.getattr('/BIG.BIN')['st_size'], 125 * 65 + 7)
        with patch.object(self.disk, 'read_chain_metadata', wraps=self.disk.read_chain_metadata) as reads:
            self.fs.unlink('/BIG.BIN')
            self.assertEqual(reads.call_args_list, [unittest.mock.call(2, 4)])
        self.assertEqual(self.fs.contents('HELLO.TXT'), b'JoyMC FUSE demo disk.\n')

    def test_cached_chains_still_audit_fresh_allocation(self):
        self.fs.getattr('/HELLO.TXT')
        vtoc = bytearray(self.disk.sectors[360])
        vtoc[10] |= 0x08  # Mark occupied sector 4 free, with a matching free count.
        vtoc[3:5] = (707).to_bytes(2, 'little')
        self.disk.sectors[360] = bytes(vtoc)
        with self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.unlink('/HELLO.TXT')
        self.assertFalse(self.disk.writes)
        self.assertFalse(self.fs.chains)

    def test_failed_size_validation_does_not_cache_partial_chain(self):
        with patch.object(self.disk, 'read_chain_metadata', return_value=[b'\x04\0\x16']):
            with self.assertLogs(level=logging.WARNING), self.assertRaises(OSError) as caught:
                self.fs.getattr('/HELLO.TXT')
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertFalse(self.fs.chains)
        with patch.object(self.disk, 'read_chain_metadata', wraps=self.disk.read_chain_metadata) as reads:
            self.fs.unlink('/HELLO.TXT')
            self.assertEqual(reads.call_count, 1)

    def test_first_cached_audit_reads_metadata_once(self):
        self.fs.getattr('/HELLO.TXT')
        with patch.object(self.disk, 'read_sectors', wraps=self.disk.read_sectors) as directory, patch.object(self.disk, 'read_sector', wraps=self.disk.read_sector) as sectors:
            self.fs.allocation.prepare(self.disk, 2, self.fs.chains)
            self.assertEqual(directory.call_count, 1)
            self.assertEqual(sectors.call_args_list, [unittest.mock.call(2, 360)])

    def test_uncached_audit_and_standalone_keep_metadata_recheck(self):
        from dos2_write import capture_snapshot
        self.fs.getattr('/HELLO.TXT')
        with patch.object(self.disk, 'read_sectors', wraps=self.disk.read_sectors) as directory:
            capture_snapshot(self.disk, 2, metadata_only=True, cached_chains=self.fs.chains)
            self.assertEqual(directory.call_count, 2)
        with patch.object(self.disk, 'read_sectors', wraps=self.disk.read_sectors) as directory:
            self.fs.allocation.prepare(self.disk, 2)
            self.assertEqual(directory.call_count, 2)

    def test_delete_reuses_directory_readback(self):
        self.fs.getattr('/HELLO.TXT')
        with patch.object(self.disk, 'read_sector', wraps=self.disk.read_sector) as sectors:
            self.fs.unlink('/HELLO.TXT')
            self.assertEqual([c.args[1] for c in sectors.call_args_list], [360, 361, 360, 360])

    def test_delete_bad_readback_never_frees_allocation(self):
        self.fs.getattr('/HELLO.TXT')
        original = self.disk.read_sector
        def readback(drive, sector):
            data = original(drive, sector)
            return bytes(128) if sector == 361 and self.disk.writes else data
        with patch.object(self.disk, 'read_sector', side_effect=readback), self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.unlink('/HELLO.TXT')
        self.assertEqual(self.disk.writes, [361])
        self.assertFalse(self.fs.metadata)

    def test_cached_rename_bad_readback_stops_mount(self):
        self.fs.getattr('/HELLO.TXT')
        original = self.disk.read_sector
        def readback(drive, sector):
            data = original(drive, sector)
            return bytes(128) if sector == 361 and self.disk.writes else data
        with patch.object(self.disk, 'read_sector', side_effect=readback), self.assertLogs(level=logging.ERROR), self.assertRaises(OSError):
            self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        self.assertTrue(self.fs.failed)
        self.assertFalse(self.fs.metadata)
        self.assertEqual(self.disk.writes, [361])

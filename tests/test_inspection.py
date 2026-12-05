import contextlib
import errno
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demo import DemoDisk
from filesystem import DiskFS
from dos2_write import plan_create
from inspect_disk import load_journal, inspect_disk, main, ReadOnlyClient
from diagnostics import log_fuse_error
from lotharek.transport import device_lock as acquire_device_lock


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.disk = DemoDisk()
        self.fs = DiskFS(self.disk, 2, self.base)

    def journals(self):
        return [load_journal(p) for p in self.base.glob('*.jsonl')]

    def test_completed_journals_for_all_operations(self):
        self.fs.chmod('/HELLO.TXT', 0o444)
        self.fs.chmod('/HELLO.TXT', 0o644)
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.write('/NEW.TXT', b'new', 0, fh)
        self.fs.flush('/NEW.TXT', fh)
        self.fs.release('/NEW.TXT', fh)
        fh = self.fs.open('/NEW.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/NEW.TXT', b'replacement', 0, fh)
        self.fs.flush('/NEW.TXT', fh)
        self.fs.release('/NEW.TXT', fh)
        self.fs.unlink('/OTHER.TXT')
        reports = self.journals()
        self.assertEqual({r['operation'] for r in reports}, {'lock', 'unlock', 'rename', 'create', 'replace', 'delete'})
        self.assertTrue(all(r['state'] == 'complete' for r in reports), reports)

    def test_disk_check_reads_only_and_compares_final_state(self):
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        journal, = self.journals()
        with patch.object(self.disk, 'write_sector', side_effect=AssertionError('inspection wrote disk')):
            result = inspect_disk(self.disk, 2, journal)
        self.assertTrue(result['consistent'])
        self.assertEqual(result['files'], 1)
        self.assertEqual(result['journal_comparison'], [dict(sector=361, match='final')])
        self.assertFalse(hasattr(ReadOnlyClient(self.disk), 'write_sector'))
        self.assertFalse(hasattr(ReadOnlyClient(self.disk), 'write_sector_verified'))

    def test_orphan_allocation_reported_without_repair(self):
        vtoc = bytearray(self.disk.sectors[360])
        vtoc[10] &= ~0x04  # Allocate unreferenced sector 5.
        vtoc[3:5] = (705).to_bytes(2, 'little')
        self.disk.sectors[360] = bytes(vtoc)
        before = dict(self.disk.sectors)
        result = inspect_disk(self.disk, 2)
        self.assertFalse(result['consistent'])
        self.assertIn('not accounted for', result['issues'][0])
        self.assertEqual(self.disk.sectors, before)
        self.assertFalse(self.disk.writes)

    def test_truncated_and_missing_completion_are_not_success(self):
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        original = next(self.base.glob('*.jsonl')).read_text().splitlines()
        for suffix, expected in (('', 'incomplete'), ('{"event":', 'invalid')):
            path = self.base/'broken.jsonl'
            path.write_text('\n'.join(original[:-1])+'\n'+suffix)
            self.assertEqual(load_journal(path)['state'], expected)
        path.write_text(original[0]+'\n'+original[-1]+'\n')
        self.assertEqual(load_journal(path)['state'], 'invalid')

    def test_failed_write_exposes_uncertain_sector(self):
        self.disk.fail = True
        with self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            self.fs.chmod('/HELLO.TXT', 0o444)
        report, = self.journals()
        self.assertEqual(report['state'], 'failed')
        self.assertEqual(report['uncertain_sector'], 361)
        self.assertEqual(report['verified_steps'], 0)

    def test_replacement_intermediate_state_and_initial_state(self):
        fh = self.fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
        self.fs.write('/HELLO.TXT', b'replace', 0, fh)
        self.fs.flush('/HELLO.TXT', fh)
        journal, = self.journals()
        vtoc_changes = [c for c in journal['changes'] if c['sector'] == 360]
        self.disk.sectors[360] = vtoc_changes[0]['after']
        result = inspect_disk(self.disk, 2, journal)
        self.assertFalse(result['consistent'])
        self.assertIn(dict(sector=360, match='intermediate'), result['journal_comparison'])
        original = DemoDisk()
        result = inspect_disk(original, 2, journal)
        self.assertTrue(result['consistent'])
        self.assertTrue(all(c['match'] == 'initial' for c in result['journal_comparison']))

    def test_bad_journal_schema_and_drive_mismatch(self):
        path = self.base/'bad.jsonl'
        for obj in ({'event': 'prepared'}, {'event': 'prepared', 'version': 1, 'drive': 2, 'changes': [None]}):
            path.write_text(json.dumps(obj)+'\n')
            self.assertEqual(load_journal(path)['state'], 'invalid')
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        journal = next(r for r in self.journals() if r['state'] == 'complete')
        with self.assertRaises(ValueError): inspect_disk(self.disk, 1, journal)

    def test_cli_json_and_exit_codes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(['disk', '--demo', '--json']), 0)
        self.assertTrue(json.loads(output.getvalue())['consistent'])
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(['journals', str(self.base), '--json']), 0)
        self.assertEqual(json.loads(output.getvalue())[0]['state'], 'complete')
        path = self.base/'broken.jsonl'
        path.write_text('{')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['journals', str(path)]), 1)

    def test_disk_full_creation_keeps_mount_usable(self):
        plan = plan_create(self.disk.sectors, 'FULL.BIN', b'x'*(706*125))
        for c in plan.changes: self.disk.sectors[c.sector] = c.data
        fh = self.fs.create('/NEW.TXT', 0o644)
        with self.assertRaises(OSError) as caught: self.fs.flush('/NEW.TXT', fh)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.fs.release('/NEW.TXT', fh)
        self.assertFalse(self.fs.failed)
        self.assertFalse(self.disk.writes)
        self.fs.unlink('/FULL.BIN')
        self.assertEqual(self.fs.statfs('/')['f_bfree'], 706)

    def test_full_directory_returns_enospc_without_writing(self):
        for i in range(63):
            plan = plan_create(self.disk.sectors, f'F{i}.TXT', b'')
            for c in plan.changes: self.disk.sectors[c.sector] = c.data
        fh = self.fs.create('/NEW.TXT', 0o644)
        with self.assertRaises(OSError) as caught: self.fs.flush('/NEW.TXT', fh)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertFalse(self.fs.failed)
        self.assertFalse(self.disk.writes)

    def test_expected_refusals_logged_but_lookup_probes_quiet(self):
        with self.assertLogs(level='WARNING') as logs:
            log_fuse_error('open', ('/LOCK.TXT',), OSError(errno.EACCES, 'Atari file is locked'))
            log_fuse_error('flush', ('/BIG.TXT',), OSError(errno.ENOSPC, 'disk full'))
        with self.assertLogs(level='WARNING') as names:
            log_fuse_error('getattr', ('/ex1_hello.xex',), OSError(errno.EINVAL, 'DOS 8.3 name required'))
        self.assertIn('ex1_hello.xex', names.output[0])
        self.assertIn('DOS 8.3', names.output[0])
        self.assertIn('EACCES', logs.output[0])
        self.assertIn('ENOSPC', logs.output[1])
        with self.assertNoLogs(level='WARNING'):
            log_fuse_error('getattr', ('/.Trash',), OSError(errno.EINVAL, 'invalid name'))
            for name in ('glibc-hwcaps', 'libc.so.6', 'libaspell.la', 'libselinux.so.1'):
                for operation in ('getattr', 'open'):
                    log_fuse_error(operation, ('/'+name,), OSError(errno.EINVAL, 'invalid name'))
        with self.assertLogs(level='WARNING'):
            log_fuse_error('create', ('/libselinux.so.1',), OSError(errno.EINVAL, 'invalid name'))

    def test_inspection_and_mount_share_device_lock(self):
        with patch('lotharek.transport.Path', side_effect=lambda value: self.base if value == '/var/lock/atari1029pd' else Path(value)):
            first = acquire_device_lock('/dev/joymc-test-only')
            try:
                with self.assertRaisesRegex(RuntimeError, 'belegt'):
                    acquire_device_lock('/dev/joymc-test-only')
            finally: first.close()
            second = acquire_device_lock('/dev/joymc-test-only')
            second.close()

    def test_legacy_rename_completion_is_recognized(self):
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        path = next(self.base.glob('*.jsonl'))
        events = [json.loads(line) for line in path.read_text().splitlines()]
        path.write_text(''.join(json.dumps(e)+'\n' for e in events if e['event'] != 'verified'))
        report = load_journal(path)
        self.assertEqual(report['state'], 'complete')
        self.assertTrue(report['legacy_completion'])

    def test_write_protection_failure_keeps_data_and_journal(self):
        before = dict(self.disk.sectors)
        fh = self.fs.create('/NEW.TXT', 0o644)
        self.fs.write('/NEW.TXT', b'payload', 0, fh)
        with patch.object(self.disk, 'write_sector', side_effect=PermissionError(errno.EROFS, 'simulated disk write protection')), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
            self.fs.flush('/NEW.TXT', fh)
        self.assertEqual(self.disk.sectors, before)
        self.assertTrue(self.fs.failed)
        journal, = self.journals()
        self.assertEqual(journal['state'], 'failed')
        self.assertIn('write protection', journal['failure'])

    def test_journal_comparison_distinguishes_unrelated_sector_data(self):
        self.fs.rename('/HELLO.TXT', '/OTHER.TXT')
        journal, = self.journals()
        self.disk.sectors[361] = b'X'*128
        result = inspect_disk(self.disk, 2, journal)
        self.assertFalse(result['consistent'])
        self.assertEqual(result['journal_comparison'], [dict(sector=361, match='other')])

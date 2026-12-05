import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import test_local_verify
from joymc_read import JoyMCClient, BatchWriteError
from filesystem import DiskFS
from dos2 import read_file
from dos2_write import audit_snapshot
from inspect_disk import load_journal


class BatchWriteTests(test_local_verify.LocalVerifyTests):
    def test_drive_status_and_ed_transactions_on_6502(self):
        from demo import DemoDisk
        from dos2_write import plan_create
        self.disk = DemoDisk(enhanced=True)
        for change in plan_create(self.disk.sectors, 'LOW.DAT', b'L' * (706*125)).changes:
            self.disk.sectors[change.sector] = change.data
        self.disk.write_protected = True
        self.assertEqual(self.client.read_drive_status(2)[0] & 8, 8)
        with tempfile.TemporaryDirectory() as folder:
            fs = DiskFS(self.client, 2, folder)
            with self.assertRaises(OSError) as caught: fs.unlink('/HELLO.TXT')
            self.assertEqual(caught.exception.errno, 30)
            self.assertFalse(self.disk.writes)
            self.disk.write_protected = False
            fh = fs.create('/HIGH.DAT', 0o644)
            fs.write('/HIGH.DAT', b'ED bytes' * 32, 0, fh)
            fs.flush('/HIGH.DAT', fh)
            fs.release('/HIGH.DAT', fh)
            self.assertGreater(fs.entry('HIGH.DAT').first_sector, 720)
            self.assertEqual(read_file(self.client, 2, 'HIGH.DAT'), b'ED bytes' * 32)
            fs.truncate('/HIGH.DAT', 1)
            fs.unlink('/HIGH.DAT')
            audit_snapshot(self.disk.sectors)
            self.assertIn(1024, self.disk.writes)
            self.assertEqual(fs.statfs('/')['f_bfree'], 303)
        # Single-sector metadata writes include 1024; batches stop at 1023.
        self.client.write_sector_verified(2, 1024, self.disk.sectors[1024])
        self.client.write_sectors_verified(2, 1022, [bytes(128), bytes(128)])
        before = list(self.calls)
        for request in (b'JM\x0c\0\x68\1', b'JM\x0c\2\x68\1'+bytes(128)):
            self.assertNotEqual(self.exchange(request, 11)[3], 0)
        self.assertEqual(self.calls, before)

    def test_mydos_directory_transactions_through_atari(self):
        from demo import DemoDisk
        self.disk = DemoDisk(mydos=True)
        with tempfile.TemporaryDirectory() as folder:
            fs = DiskFS(self.client, 2, folder, media_interval=0)
            fs.mkdir('/DOCS', 0o755)
            fh = fs.create('/DOCS/NOTE.TXT', 0o644)
            fs.write('/DOCS/NOTE.TXT', b'MyDOS directory data' * 15, 0, fh)
            fs.flush('/DOCS/NOTE.TXT', fh)
            fs.release('/DOCS/NOTE.TXT', fh)
            fs = DiskFS(self.client, 2, folder, media_interval=0)
            self.assertEqual(fs.contents('DOCS/NOTE.TXT'), b'MyDOS directory data' * 15)
            fs.truncate('/DOCS/NOTE.TXT', 5)
            fs.rename('/DOCS/NOTE.TXT', '/DOCS/NEW.TXT')
            fs.unlink('/DOCS/NEW.TXT')
            fs.rmdir('/DOCS')
            audit_snapshot(self.disk.sectors)
            self.assertEqual(fs.statfs('/')['f_bfree'], 707)
            for path in Path(folder).glob('*.jsonl'):
                self.assertEqual(load_journal(path)['state'], 'complete')

    def test_mydos_last_sector_single_and_batch(self):
        self.client.write_sector_verified(2, 720, b'M' * 128)
        self.assertEqual(self.disk.sectors[720], b'M' * 128)
        self.client.write_sectors_verified(2, 719, [b'A' * 128, b'B' * 128])
        self.assertEqual(self.disk.sectors[720], b'B' * 128)

    def test_capability_probe_has_no_sio(self):
        self.client.check_batch_writer(2)
        self.assertFalse(self.calls)

    def test_batch_all_counts_and_page_crossing(self):
        for count in range(1, 9):
            self.calls.clear()
            blocks = [bytes((n+i)%256 for n in range(128)) for i in range(count)]
            self.client.write_sectors_verified(2, 252, blocks)
            self.assertEqual(self.calls, [(cmd, n) for n in range(252, 252+count) for cmd in (0x57, 0x52)])
            self.assertEqual([self.disk.sectors[n] for n in range(252, 252+count)], blocks)

    def test_failure_at_every_batch_write_and_read_stops_immediately(self):
        blocks = [bytes([i])*128 for i in range(8)]
        for fail in range(1, 17):
            self.calls.clear()
            self.fail_at = fail
            with self.assertRaises(BatchWriteError) as caught:
                self.client.write_sectors_verified(2, 40, blocks)
            self.assertEqual(caught.exception.verified, (fail-1)//2)
            self.assertEqual(caught.exception.failed_sector, 40+(fail-1)//2)
            self.assertEqual(len(self.calls), fail)

    def test_batch_readback_mismatch_reports_prefix(self):
        self.corrupt_readback = True
        with self.assertRaises(BatchWriteError) as caught:
            self.client.write_sectors_verified(2, 40, [bytes(128)]*8)
        self.assertEqual(caught.exception.status, 124)
        self.assertEqual(caught.exception.verified, 0)
        self.assertEqual(self.calls, [(0x57, 40), (0x52, 40)])

    def test_receiver_bounds_and_reserved_ranges_never_write(self):
        for start, count, length in ((4, 0, 0), (4, 9, 1152), (4, 8, 1023), (4, 8, 1025), (3, 1, 128), (359, 2, 256), (360, 1, 128), (368, 1, 128), (1023, 2, 256), (65535, 2, 256)):
            self.calls.clear()
            packet = self.exchange(b'JM\x08\2'+start.to_bytes(2, 'little')+bytes([count])+bytes(length), 10)
            self.assertNotEqual(packet[3], 0, (start, count, length))
            self.assertFalse(self.calls)

    def test_host_rejects_bad_batch_replies_and_old_writer(self):
        class Reply:
            def __init__(self, packet): self.packet = packet
            def exchange(self, request, response_len): return self.packet
        for packet in (b'JM\x81\x7e\4\0\0', b'JM\x88\0\4\0\1\2\0\0', b'JM\x88\x8a\4\0\2\2\6\0', b'JM\x88\x8a\4\0\1\2\4\0'):
            with self.assertRaises(RuntimeError):
                JoyMCClient(Reply(packet)).write_sectors_verified(2, 4, [bytes(128)]*2)
        with self.assertRaisesRegex(RuntimeError, 'WRITER 13'):
            JoyMCClient(Reply(b'JM\x81\x7e\x68\1\0')).check_batch_writer(2)
        with self.assertRaisesRegex(RuntimeError, 'WRITER 13'):
            JoyMCClient(Reply(b'JM\x89\0\x68\1\x0a')).check_batch_writer(2)

    def test_37_sector_replace_batches_and_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            fh = fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
            payload = bytes(n%251 for n in range(37*125))
            fs.write('/HELLO.TXT', payload, 0, fh)
            self.commands.clear()
            fs.flush('/HELLO.TXT', fh)
            fs.release('/HELLO.TXT', fh)
            self.assertEqual(self.commands.count(11), 1)
            self.assertEqual(self.commands.count(3), 0)
            self.assertEqual(self.commands.count(8), 5)
            self.assertEqual(self.commands.count(7), 3)  # metadata only
            self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), payload)
            audit_snapshot(self.disk.sectors)
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'complete', journal['issues'])
            self.assertEqual(journal['verified_steps'], 40)

    def test_failed_batch_journal_prefix_no_metadata_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            fh = fs.create('/NEW.TXT', 0o644)
            fs.write('/NEW.TXT', b'x' * (8*125), 0, fh)
            real = self.client.write_sectors_verified
            def failing(drive, sector, blocks):
                self.fail_at = len(self.calls) + 5
                return real(drive, sector, blocks)
            with patch.object(self.client, 'write_sectors_verified', side_effect=failing), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.flush('/NEW.TXT', fh)
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'failed', journal['issues'])
            self.assertEqual(journal['verified_steps'], 2)
            self.assertEqual(journal['uncertain_sectors'], list(range(7, 13)))
            self.assertFalse(any(n in (360, 361) for n in self.disk.writes))
            self.assertTrue(fs.failed)

    def test_lost_reply_keeps_entire_batch_unconfirmed_without_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            fh = fs.create('/NEW.TXT', 0o644)
            fs.write('/NEW.TXT', b'x'*(8*125), 0, fh)
            real = self.client.write_sectors_verified
            def lost(drive, sector, blocks):
                real(drive, sector, blocks)
                raise TimeoutError('batch reply lost')
            with patch.object(self.client, 'write_sectors_verified', side_effect=lost), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.flush('/NEW.TXT', fh)
            before = list(self.disk.writes)
            with self.assertRaises(OSError): fs.flush('/NEW.TXT', fh)
            self.assertEqual(self.disk.writes, before)
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'failed', journal['issues'])
            self.assertEqual(journal['verified_steps'], 0)
            self.assertEqual(journal['uncertain_sectors'], list(range(5, 13)))
            self.assertFalse(any(n in (360, 361) for n in self.disk.writes))

    def test_create_batch_preimages_are_original_payloads(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            originals = {n: bytes([n])*128 for n in range(5, 13)}
            self.disk.sectors.update(originals)
            fs = DiskFS(self.client, 2, directory)
            fh = fs.create('/NEW.TXT', 0o644)
            fs.write('/NEW.TXT', b'x'*(8*125), 0, fh)
            fs.flush('/NEW.TXT', fh)
            prepared = json.loads(next(Path(directory).glob('*.jsonl')).read_text().splitlines()[0])
            self.assertEqual({c['sector']: bytes.fromhex(c['before']) for c in prepared['changes'] if c['role'] == 'data'}, originals)

    def test_large_create_crosses_reserved_gap_without_batching_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            fh = fs.create('/LARGE.BIN', 0o644)
            payload = b'z'*(360*125)
            fs.write('/LARGE.BIN', payload, 0, fh)
            fs.flush('/LARGE.BIN', fh)
            self.assertEqual(read_file(self.disk, 2, 'LARGE.BIN'), payload)
            audit_snapshot(self.disk.sectors)
            self.assertFalse(any(n in range(362, 369) for n in self.disk.writes))
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'complete', journal['issues'])

    def test_range_read_all_counts_and_page_crossing(self):
        for count in range(1, 9):
            self.calls.clear()
            expected = b''.join(self.disk.sectors[n] for n in range(252, 252+count))
            self.assertEqual(self.client.read_sector_range(2, 252, count), expected)
            self.assertEqual(self.calls, [(0x52, n) for n in range(252, 252+count)])

    def test_range_invalid_requests_do_not_touch_disk(self):
        for request in (b'JM\x0a\2\4\0', b'JM\x0a\2\4\0\2\0',
                        b'JM\x0a\2\4\0\0', b'JM\x0a\2\4\0\x09',
                        b'JM\x0a\2\xff\xff\2', b'JM\x0a\0\4\0\2',
                        b'JM\x0a\2\0\0\2'):
            self.calls.clear()
            self.assertNotEqual(self.exchange(request, 1031)[3], 0)
            self.assertFalse(self.calls)

    def test_range_read_failure_stops_at_failing_sector(self):
        for fail in range(1, 9):
            self.calls.clear()
            self.fail_at = fail
            with self.assertRaisesRegex(RuntimeError, 'status=138'):
                self.client.read_sector_range(2, 252, 8)
            self.assertEqual(len(self.calls), fail)

    def test_media_confirmation_reused_for_initial_and_cached_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory, media_interval=5)
            fs.check_media(force=True)
            fs.getattr('/HELLO.TXT')  # Cache validated chain trailers.
            for name in ('ONE.TXT', 'TWO.TXT'):
                fh = fs.create('/'+name, 0o644)
                fs.write('/'+name, b'x'*(6*125), 0, fh)
                self.commands.clear()
                fs.flush('/'+name, fh)
                self.assertEqual(self.commands.count(6), 1)
                self.assertEqual(self.commands.count(10), 1)
                fs.release('/'+name, fh)
                journal = load_journal(next(Path(directory).glob('*'+name+'*.jsonl')))
                self.assertEqual(journal['state'], 'complete', journal['issues'])

    def test_unrelated_confirmation_cannot_skip_allocation_check(self):
        from allocation import AllocationState
        state = AllocationState()
        state.sectors = dict(self.disk.sectors)
        self.disk.sectors[360] = bytes(128)
        with self.assertRaises(ValueError):
            state.prepare(self.client, 2, confirmed_metadata=bytes(9*128))
        self.assertIsNone(state.sectors)
        self.assertEqual(self.commands, [6])

    def test_host_rejects_malformed_range_reply_without_retry(self):
        class Reply:
            calls = 0
            def exchange(self, request, response_len):
                self.calls += 1
                return self.packet
        for packet in (b'JM\x81\x7e\4\0\0', b'JM\x8a\0\5\0\2'+bytes(256),
                       b'JM\x8a\0\4\0\1'+bytes(256), b'JM\x8a\0\4\0\2'+bytes(255)):
            peer = Reply()
            peer.packet = packet
            with self.assertRaises(RuntimeError): JoyMCClient(peer).read_sector_range(2, 4, 2)
            self.assertEqual(peer.calls, 1)

    def test_chain_crc_full_batch_and_all_sector_bytes(self):
        blocks = []
        for i in range(64):
            n = 40+i
            following = n+1 if i < 63 else 0
            block = bytes([i])*125 + bytes([following >> 8, following & 255, 125])
            self.disk.sectors[n] = block
            blocks.append(block)
        self.client.verify_chain(2, 40, blocks)
        self.assertEqual(self.calls, [(0x52, n) for n in range(40,104)])
        for offset in (0, 124, 125, 127):
            altered = bytearray(blocks[-1])
            altered[offset] ^= 4
            self.disk.sectors[103] = bytes(altered)
            with self.assertRaisesRegex(RuntimeError, 'CRC differs'):
                self.client.verify_chain(2, 40, blocks)
        self.disk.sectors[103] = blocks[-1]

    def test_chain_crc_failure_never_releases_old_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            fh = fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
            fs.write('/HELLO.TXT', b'new', 0, fh)
            real = self.client.verify_chain
            def corrupt(drive, sector, expected):
                block = bytearray(self.disk.sectors[sector])
                block[0] ^= 1
                self.disk.sectors[sector] = bytes(block)
                return real(drive, sector, expected)
            with patch.object(self.client, 'verify_chain', side_effect=corrupt), self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.flush('/HELLO.TXT', fh)
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'failed')
            self.assertEqual(sum(n == 360 for n in self.disk.writes), 1)
            self.assertTrue(fs.failed)

    def test_chain_crc_sio_failure_and_short_chain(self):
        self.fail_at = 1
        with self.assertRaisesRegex(RuntimeError, 'status=138'):
            self.client.verify_chain(2, 4, [self.disk.sectors[4]])
        self.fail_at = None
        with self.assertRaisesRegex(RuntimeError, 'length mismatch'):
            self.client.verify_chain(2, 4, [self.disk.sectors[4]]*2)

    def test_cancel_after_verified_batch_does_not_publish_or_release(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory)
            original = dict(self.disk.sectors)
            fh = fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
            fs.write('/HELLO.TXT', b'x'*2500, 0, fh)
            fs.cancel_requested = lambda: 8 in self.commands
            with self.assertRaises(OSError) as caught: fs.flush('/HELLO.TXT', fh)
            self.assertEqual(caught.exception.errno, 4)
            self.assertEqual(self.commands.count(8), 1)
            self.assertFalse(fs.failed)
            self.assertEqual({n:self.disk.sectors[n] for n in range(360,369)}, {n:original[n] for n in range(360,369)})
            journal = load_journal(next(Path(directory).glob('*.jsonl')))
            self.assertEqual(journal['state'], 'cancelled', journal['issues'])
            self.assertEqual(journal['verified_steps'], 8)

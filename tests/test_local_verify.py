from collections import deque
from pathlib import Path
import tempfile
import test_reader
from demo import DemoDisk
from filesystem import DiskFS
from joymc_read import JoyMCClient


class LocalVerifyTests(test_reader.AtariTests):
    labels_file = 'writer-labels.txt'
    xex_file = 'atari_write_sector.xex'
    instruction_limit = 2000000

    def setUp(self):
        super().setUp()
        self.disk = DemoDisk()
        self.calls = []
        self.commands = []
        self.fail_at = None
        self.corrupt_readback = False
        self.client = JoyMCClient(self)

    def exchange(self, request, response_len):
        self.commands.append(request[2])
        frames = deque([(1, request[n:n+64]) for n in range(0, len(request), 64)] + [(3, b'')])
        def receive():
            kind, data = frames.popleft()
            addr = self.labels['RXFRM']
            self.cpu.memory[addr] = kind
            self.cpu.memory[addr+3] = len(data)
            self.cpu.memory[addr+4:addr+4+len(data)] = data
            self.cpu.p &= ~1
        def ack():
            self.cpu.p &= ~1
        self.run_subroutine('REQUEST', {self.labels['RCVBLK']: receive, self.labels['RCVEOTQ']: ack})
        def sio():
            dcb = bytes(self.cpu.memory[0x300:0x30c])
            command, sector = dcb[2], int.from_bytes(dcb[10:12], 'little')
            ptr = int.from_bytes(dcb[4:6], 'little')
            self.calls.append((command, sector))
            if len(self.calls) == self.fail_at:
                self.cpu.memory[0x303] = 138
                return
            if command == 0x53:
                self.assertEqual(dcb[8:12], bytes([4, 0, 0, 0]))
                self.cpu.memory[ptr:ptr+4] = [8 if getattr(self.disk, 'write_protected', False) else 0, 255, 224, 0]
            elif command == 0x57:
                self.disk.write_sector(dcb[1], sector, bytes(self.cpu.memory[ptr:ptr+128]))
            else:
                self.assertEqual(command, 0x52)
                data = self.disk.sectors[sector]
                if self.corrupt_readback and self.disk.writes:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                self.cpu.memory[ptr:ptr+128] = data
            self.cpu.memory[0x303] = 1
            for label in ('FPTR', 'MSGADR'):
                ptr = self.labels[label]
                self.cpu.memory[ptr:ptr+2] = [0, 0]
        self.run_subroutine('HANDLE', {0xe459: sio})
        addr = self.labels['REPLYLEN']
        length = self.cpu.memory[addr] | self.cpu.memory[addr+1] << 8
        self.assertLessEqual(length, response_len)
        addr = self.labels['REPLY']
        return bytes(self.cpu.memory[addr:addr+length])

    def expected(self):
        return b''.join(self.disk.sectors[n] for n in range(360, 369))

    def test_directory_crc_all_sectors_and_error_positions(self):
        expected = b''.join(self.disk.sectors[n] for n in range(361, 369))
        self.client.verify_directory(3, 361, expected)
        self.assertEqual(self.calls, [(0x52, n) for n in range(361, 369)])
        for failure in range(1, 9):
            self.calls.clear()
            self.fail_at = failure
            with self.assertRaisesRegex(RuntimeError, 'status=138'):
                self.client.verify_directory(3, 361, expected)
            self.assertEqual(len(self.calls), failure)
        self.fail_at = None
        self.disk.sectors[368] = bytes(127) + b'X'
        with self.assertRaises(ValueError):
            self.client.verify_directory(3, 361, expected)
        self.assertFalse(self.disk.writes)

    def test_directory_crc_bounds_and_bad_packets(self):
        for drive, sector in ((0, 361), (9, 361), (3, 0), (3, 65529)):
            self.calls.clear()
            packet = self.exchange(b'JM\x0d' + bytes([drive]) + sector.to_bytes(2, 'little'), 11)
            self.assertNotEqual(packet[3], 0)
            self.assertFalse(self.calls)
        for length in (7, 134):
            self.calls.clear()
            packet = self.exchange(b'JM\x0d\3\x69\1' + bytes(length-6), 11)
            self.assertNotEqual(packet[3], 0)
            self.assertFalse(self.calls)
        for n in range(65528, 65536):
            self.disk.sectors[n] = bytes([n & 255]) * 128
        expected = b''.join(self.disk.sectors[n] for n in range(65528, 65536))
        self.client.verify_directory(3, 65528, expected)
        class Reply:
            def __init__(self, packet): self.packet = packet
            def exchange(self, request, response_len): return self.packet
        for packet in (b'JM\x81\x7e\x69\1\0', b'JM\x8d\0\x68\1\4'+bytes(4),
                       b'JM\x8d\0\x69\1\4', b'JM\x8d\0\x69\1\3'+bytes(4)):
            with self.assertRaises(RuntimeError):
                JoyMCClient(Reply(packet)).verify_directory(3, 361, bytes(1024))

    def test_crc_vectors_and_all_nine_sectors(self):
        for pattern in (bytes(128), bytes([255])*128, bytes(range(128))):
            for n in range(360, 369):
                self.disk.sectors[n] = pattern
            self.calls.clear()
            self.client.verify_metadata(2, 360, self.expected())
            self.assertEqual(self.calls, [(0x52, n) for n in range(360, 369)])
        expected = self.expected()
        self.disk.sectors[368] = bytes(128)
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.client.verify_metadata(2, 360, expected)
        self.assertFalse(self.disk.writes)

    def test_crc_mid_batch_error(self):
        self.fail_at = 5
        with self.assertRaisesRegex(RuntimeError, 'status=138'):
            self.client.verify_metadata(2, 360, self.expected())
        self.assertEqual(len(self.calls), 5)

    def test_verified_write_exact_readback_and_errors(self):
        data = bytes(range(128))
        self.client.write_sector_verified(2, 719, data)
        self.assertEqual(self.calls, [(0x57, 719), (0x52, 719)])
        self.assertEqual(self.disk.sectors[719], data)
        for failure in (1, 2, 'mismatch'):
            self.calls.clear()
            self.fail_at = failure if isinstance(failure, int) else None
            self.corrupt_readback = failure == 'mismatch'
            with self.assertRaisesRegex(RuntimeError, 'status=' + ('124' if failure == 'mismatch' else '138')):
                self.client.write_sector_verified(2, 4, data)
            self.assertEqual(len(self.calls), 1 if failure == 1 else 2)

    def test_new_commands_reject_malformed_requests_before_sio(self):
        for request in (b'JM\6\2\x69\1', b'JM\6\0\x68\1', b'JM\7\2\4\0', b'JM\7\2\3\0'+bytes(128), b'JM\7\2\1\4'+bytes(128), b'JM\6\2\x68\1'+bytes(128)):
            self.calls.clear()
            packet = self.exchange(request, 11)
            self.assertNotEqual(packet[3], 0)
            self.assertFalse(self.calls)

    def test_mount_transactions_use_new_commands_and_preserve_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.getattr('/HELLO.TXT')
            fs.rename('/HELLO.TXT', '/OTHER.TXT')
            fh = fs.create('/NEW.TXT', 0o644)
            fs.write('/NEW.TXT', b'new payload', 0, fh)
            fs.flush('/NEW.TXT', fh)
            fs.release('/NEW.TXT', fh)
            self.commands.clear()
            fs.unlink('/OTHER.TXT')
            self.assertEqual(self.commands, [12, 6, 7, 1, 7])
            self.assertEqual(fs.contents('NEW.TXT'), b'new payload')
            self.assertEqual(fs.statfs('/')['f_bfree'], 706)

    def test_changed_metadata_crc_stops_mount_before_write(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.refresh()
            fs.allocation.prepare(self.client, 2)
            self.disk.sectors[368] = b'X'+bytes(127)
            with self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.unlink('/HELLO.TXT')
            self.assertTrue(fs.failed)
            self.assertIsNone(fs.allocation.sectors)
            self.assertFalse(self.disk.writes)

    def test_local_readback_mismatch_stops_delete_before_allocation_write(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.getattr('/HELLO.TXT')
            self.corrupt_readback = True
            with self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.unlink('/HELLO.TXT')
            self.assertEqual(self.disk.writes, [361])
            self.assertTrue(fs.failed)
            self.assertFalse(fs.metadata)

    def test_host_rejects_old_writer_and_bad_reply_without_retry(self):
        class Reply:
            def __init__(self, packet): self.packet = packet
            def exchange(self, request, response_len): return self.packet
        for packet in (b'JM\x81\x7e\x68\1\0', b'JM\x86\0\x69\1\4'+bytes(4), b'JM\x86\0\x68\1\4', b'JM\x86\0\x68\1\3'+bytes(4)):
            with self.assertRaises(RuntimeError):
                JoyMCClient(Reply(packet)).verify_metadata(2, 360, self.expected())
        for packet in (b'JM\x81\x7e\4\0\0', b'JM\x87\0\5\0\0', b'JM\x87\0\4\0\1', b'JM\x87\0\4\0\0X'):
            with self.assertRaises(RuntimeError):
                JoyMCClient(Reply(packet)).write_sector_verified(2, 4, bytes(128))

    def test_first_audit_uses_crc_when_mount_snapshot_is_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.getattr('/HELLO.TXT')
            fs.statfs('/')
            self.commands.clear()
            fs.allocation.prepare(self.client, 2, fs.chains, fs.metadata)
            self.assertEqual(self.commands, [6])
            self.assertIsNotNone(fs.allocation.sectors)

    def test_first_cached_audit_rejects_changed_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.getattr('/HELLO.TXT')
            fs.statfs('/')
            self.disk.sectors[368] = b'X' + bytes(127)
            with self.assertLogs(level='ERROR'), self.assertRaises(OSError):
                fs.unlink('/HELLO.TXT')
            self.assertTrue(fs.failed)
            self.assertFalse(self.disk.writes)

    def test_edit_through_assembled_writer(self):
        import os
        from dos2 import read_file
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, Path(directory))
            fs.getattr('/HELLO.TXT')
            fs.statfs('/')
            fh = fs.open('/HELLO.TXT', os.O_WRONLY | os.O_TRUNC)
            payload = b'edited via writer 07\n' * 10
            fs.write('/HELLO.TXT', payload, 0, fh)
            fs.flush('/HELLO.TXT', fh)
            fs.release('/HELLO.TXT', fh)
            self.assertEqual(read_file(self.disk, 2, 'HELLO.TXT'), payload)
            self.assertNotIn(4, self.commands)
            self.assertIn(7, self.commands)

    def test_media_swap_recovery_through_writer07_crc(self):
        from dos2_write import plan_create
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory, media_interval=5)
            fs.check_media(force=True)
            fs.contents('HELLO.TXT')
            front = dict(self.disk.sectors)
            plan = plan_create(self.disk.sectors, 'BACK.TXT', b'back')
            for change in plan.changes: self.disk.sectors[change.sector] = change.data
            fs.check_media(force=True)
            self.assertIn('BACK.TXT', fs.readdir('/', 0))
            self.disk.sectors = front
            fs.check_media(force=True)
            self.assertEqual(fs.readdir('/', 0), ['.', '..', 'HELLO.TXT'])
            self.assertFalse(self.disk.writes)
            self.assertIn(6, self.commands)

    def test_own_write_updates_media_fingerprint_without_staling_handle(self):
        import os
        with tempfile.TemporaryDirectory() as directory:
            fs = DiskFS(self.client, 2, directory, media_interval=5)
            fs.check_media(force=True)
            fh = fs.open('/HELLO.TXT', os.O_RDWR)
            fs.write('/HELLO.TXT', b'A', 0, fh)
            fs.flush('/HELLO.TXT', fh)
            epoch = fs.media.epoch
            fs.check_media(force=True)
            self.assertEqual(fs.media.epoch, epoch)
            fs.write('/HELLO.TXT', b'B', 0, fh)
            fs.flush('/HELLO.TXT', fh)
            fs.release('/HELLO.TXT', fh)
            self.assertTrue(fs.contents('HELLO.TXT').startswith(b'B'))

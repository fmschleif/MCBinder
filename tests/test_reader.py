import base64
import binascii
from collections import deque
from pathlib import Path
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"core"))

from joymc_read import JoyMCClient, MockTransport, build_read_request, parse_read_response
from joybridge_transport import JoybridgeTransport, load_peer


class FakeLink:
    def __init__(self, replies):
        self.replies = deque(replies)
        self.commands = []

    def write_line(self, command):
        self.commands.append(command)

    def read_line(self, timeout):
        if not self.replies:
            raise TimeoutError('no reply')
        return self.replies.popleft()


def transport(lines):
    result = JoybridgeTransport.__new__(JoybridgeTransport)
    result.link = FakeLink(lines)
    result.timeout = 1
    result.fd = None
    return result


def receive_lines(packet):
    lines = []
    for i in range(0, len(packet), 64):
        lines += ['D' + base64.b64encode(packet[i:i+64]).decode(), 'OK R']
    return lines + ['T', 'OK R']


def sender_hooks(runner, delivered):
    """Mock physical exchange with previous-frame ACK, keeping real CRC/sender."""
    ack, expected = 255, 0
    runner.instruction_limit = max(getattr(runner, 'instruction_limit', 0), 1000000)
    runner.run_subroutine('CRCINIT', {})
    def exchange():
        nonlocal ack, expected
        address = runner.labels['TXFRM']
        packet = bytes(runner.cpu.memory[address:address+70])
        reply = bytes([0, 0, ack, 0]) + bytes(64)
        reply += binascii.crc_hqx(reply, 0).to_bytes(2, 'big')
        address = runner.labels['RXFRM']
        runner.cpu.memory[address:address+70] = reply
        if packet[0] == 1 and packet[1] == expected:
            delivered.append((1, packet[4:4+packet[3]]))
            ack = expected
            expected = (expected + 1) & 255
        runner.cpu.p &= ~1
    def turn():
        address = runner.labels['TXFRM']
        assert runner.cpu.memory[address] == 3
        delivered.append((3, b''))
        runner.cpu.p &= ~1
    return {runner.labels['XCHGFRM']: exchange, runner.labels['SNDBLK']: turn}


class ProtocolTests(unittest.TestCase):
    def test_receive_timings_preserve_exchange_and_count_commands(self):
        request = build_read_request(3, 361)
        packet = MockTransport().exchange(request, 135)
        bridge = transport(['OK T', 'OK U'] + receive_lines(packet))
        bridge.timing = True
        with self.assertLogs(level='INFO') as logs:
            self.assertEqual(bridge.exchange(request, 135), packet)
        self.assertTrue(any('LINK RX cmd=1 calls=4 command-time=' in line for line in logs.output))
        self.assertTrue(any('host-gaps=' in line and 'max-host-gap=' in line for line in logs.output))
        self.assertEqual(bridge.link.commands.count('R'), 4)

    def test_real_peer_loads(self):
        self.assertEqual(load_peer().PAY, 64)

    def test_bridge_transcript_and_three_frame_reply(self):
        request = build_read_request(1, 361)
        packet = MockTransport().exchange(request, 135)
        bridge = transport(['OK T', 'OK U'] + receive_lines(packet))
        self.assertEqual(JoyMCClient(bridge).read_sector(1, 361), packet[7:])
        self.assertEqual(bridge.link.commands, ['T' + base64.b64encode(request).decode(), 'U'] + ['R'] * 4)

    def test_sio_error_without_payload(self):
        bridge = transport(['OK T', 'OK U'] + receive_lines(b'JM\x81\x8a\x69\x01\0'))
        with self.assertRaisesRegex(RuntimeError, 'status=138'):
            JoyMCClient(bridge).read_sector(1, 361)

    def test_sio_timeout_identifies_requested_drive_and_sector(self):
        bridge = transport(['OK T', 'OK U'] + receive_lines(b'JM\x81\x8a\x68\x01\0'))
        with self.assertRaises(RuntimeError) as caught:
            JoyMCClient(bridge).read_sector(2, 360)
        message = str(caught.exception)
        self.assertIn('D2: sector 360', message)
        self.assertIn('status=138 (device timeout', message)
        self.assertIn('drive number', message)

    def test_bad_replies(self):
        packet = MockTransport().exchange(build_read_request(1, 361), 135)
        for bad in [b'', b'XX'+packet[2:], packet[:2]+b'\x82'+packet[3:], packet[:4]+b'\0\0'+packet[6:], packet[:-1], packet+b'x']:
            with self.subTest(bad=bad[:7]), self.assertRaises(RuntimeError):
                parse_read_response(bad, 361)

    def test_bridge_failures(self):
        for lines in [['ERR busy'], ['OK T', 'OK U', 'D@@@', 'OK R'], ['OK T', 'OK U'] + receive_lines(bytes(136)), []]:
            with self.subTest(lines=lines), self.assertRaises((RuntimeError, TimeoutError)):
                transport(lines).exchange(build_read_request(1, 361), 135)

    def test_validation(self):
        for drive, sector in [(0, 361), (9, 361), (1, 0), (1, -1), (1, 65536)]:
            with self.assertRaises(ValueError):
                build_read_request(drive, sector)

    def test_batch_request_uses_seventeen_usb_frames_one_turnaround(self):
        blocks = [bytes([i])*128 for i in range(8)]
        request = b'JM\x08\2\x28\0\x08'+b''.join(blocks)
        response = b'JM\x88\0\x28\0\x08\x08\0\0'
        bridge = transport(['OK T']*17 + ['OK U'] + receive_lines(response))
        JoyMCClient(bridge).write_sectors_verified(2, 40, blocks)
        frames = [base64.b64decode(c[1:]) for c in bridge.link.commands if c.startswith('T')]
        self.assertEqual(b''.join(frames), request)
        self.assertEqual(len(frames), 17)
        self.assertTrue(all(len(frame) <= 64 for frame in frames))
        self.assertEqual(bridge.link.commands.count('U'), 1)


try:
    from py65.devices.mpu6502 import MPU
except ImportError:
    MPU = None


@unittest.skipIf(MPU is None, 'optional py65 needed for assembled Atari handler tests')
class AtariTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / 'build'
        self.labels = {name: int(addr, 16) for addr, name in (line.split() for line in (root / getattr(self, 'labels_file', 'labels.txt')).read_text().splitlines())}
        self.cpu = MPU()
        data = (root / getattr(self, 'xex_file', 'atari_read_sector.xex')).read_bytes()
        pos = 0
        while pos < len(data):
            start = int.from_bytes(data[pos:pos+2], 'little')
            pos += 2
            if start == 65535:
                continue
            end = int.from_bytes(data[pos:pos+2], 'little')
            pos += 2
            self.cpu.memory[start:end+1] = data[pos:pos+end-start+1]
            pos += end-start+1

    def run_subroutine(self, label, hooks):
        self.cpu.stPushWord(0x05ff)
        self.cpu.pc = self.labels[label]
        for _ in range(getattr(self, 'instruction_limit', 100000)):
            if self.cpu.pc == 0x600:
                return
            if self.cpu.pc in hooks:
                hooks[self.cpu.pc]()
                self.cpu.pc = self.cpu.stPopWord() + 1
            else:
                self.cpu.step()
        self.fail('handler did not return')

    def test_read_dcb_success_and_error(self):
        for drive, status in [(1, 1), (2, 1), (8, 1), (2, 138), (2, 0)]:
            with self.subTest(drive=drive, status=status):
                req = self.labels['REQUESTBUF']
                reply = self.labels['REPLY']
                self.cpu.memory[req:req+6] = build_read_request(drive, 361)
                self.cpu.memory[self.labels['SEEN']] = 1
                calls = []
                def sio():
                    calls.append(bytes(self.cpu.memory[0x300:0x30c]))
                    self.cpu.memory[0x303] = status
                    self.cpu.memory[reply+7:reply+135] = bytes(range(128))
                self.run_subroutine('HANDLE', {0xe459: sio})
                self.assertEqual(calls, [bytes([0x31, drive, 0x52, 0x40]) + (reply+7).to_bytes(2, 'little') + bytes([7, 0, 128, 0, 105, 1])])
                packet = bytes(self.cpu.memory[reply:reply+7+(128 if status == 1 else 0)])
                if status == 1:
                    self.assertEqual(parse_read_response(packet, 361), bytes(range(128)))
                else:
                    with self.assertRaisesRegex(RuntimeError, f'status={status or 127}'):
                        parse_read_response(packet, 361)

    def test_invalid_requests_never_call_sio(self):
        for request in [b'XX\1\1\x69\1', b'JM\4\1\x69\1', b'JM\1\0\x69\1', b'JM\1\x09\x69\1', b'JM\1\1\0\0']:
            address = self.labels['REQUESTBUF']
            self.cpu.memory[address:address+6] = request
            self.cpu.memory[self.labels['SEEN']] = 1
            self.run_subroutine('HANDLE', {0xe459: lambda: self.fail('invalid request reached SIO')})
            self.assertEqual(self.cpu.memory[self.labels['REPLY']+3], 126)
            self.assertEqual(self.cpu.memory[self.labels['REPLY']+6], 0)

    def test_bounded_receiver(self):
        request = build_read_request(1, 361)
        for frames, bad in [([(1, request), (3, b'')], 0), ([(1, bytes(64)), (3, b'')], 1), ([(1, request), (1, request), (3, b'')], 1)]:
            pending = deque(frames)
            reply = self.labels['REPLY']
            self.cpu.memory[reply:reply+135] = [0xa5]*135
            def receive():
                kind, payload = pending.popleft()
                frame = self.labels['RXFRM']
                self.cpu.memory[frame] = kind
                self.cpu.memory[frame+3] = len(payload)
                self.cpu.memory[frame+4:frame+4+len(payload)] = payload
                self.cpu.p &= ~1
            def ack():
                self.cpu.p &= ~1
            self.run_subroutine('REQUEST', {self.labels['RCVBLK']: receive, self.labels['RCVEOTQ']: ack})
            self.assertFalse(pending)
            self.assertEqual(self.cpu.memory[self.labels['BAD']], bad)
            self.assertEqual(self.cpu.memory[reply:reply+135], [0xa5]*135)


    def test_batch_handler_success_and_mid_batch_error(self):
        for fail_at in (None, 4):
            with self.subTest(fail_at=fail_at):
                req = self.labels['REQUESTBUF']
                reply = self.labels['REPLY']
                self.cpu.memory[req:req+6] = b'JM\x02\x02\x69\x01'
                self.cpu.memory[self.labels['SEEN']] = 1
                calls = []
                def sio():
                    dcb = self.cpu.memory[0x300:0x30c]
                    sector = dcb[10] | (dcb[11] << 8)
                    ptr = dcb[4] | (dcb[5] << 8)
                    self.assertEqual(dcb[:4], [49, 2, 82, 64])
                    self.assertEqual(dcb[8:10], [128, 0])
                    self.assertEqual(ptr, reply+7+len(calls)*128)
                    calls.append(sector)
                    self.cpu.memory[ptr:ptr+128] = [sector & 255]*128
                    self.cpu.memory[0x303] = 144 if len(calls) == fail_at else 1
                self.run_subroutine('HANDLE', {0xe459: sio})
                self.assertEqual(calls, list(range(361, 361+(fail_at or 8))))
                length = self.cpu.memory[self.labels['REPLYLEN']] | (self.cpu.memory[self.labels['REPLYLEN']+1] << 8)
                self.assertEqual(length, 7 if fail_at else 1031)
                self.assertEqual(self.cpu.memory[reply+2], 0x82)
                self.assertEqual(self.cpu.memory[reply+6], 0 if fail_at else 8)
                if not fail_at:
                    self.assertEqual(bytes(self.cpu.memory[reply+7:reply+1031]), b''.join(bytes([n & 255])*128 for n in range(361, 369)))

    def test_full_batch_loop_and_real_message_fragmentation(self):
        pending = deque([(1, b'JM\x02\x02\x69\x01'), (3, b'')])
        sent = []
        reads = []
        def receive():
            if not pending:
                self.cpu.p |= 1  # BREAK exits second request wait.
                return
            kind, data = pending.popleft()
            frame = self.labels['RXFRM']
            self.cpu.memory[frame] = kind
            self.cpu.memory[frame+3] = len(data)
            self.cpu.memory[frame+4:frame+4+len(data)] = data
            self.cpu.p &= ~1
        def sio():
            sector = self.cpu.memory[0x30a] | (self.cpu.memory[0x30b] << 8)
            ptr = self.cpu.memory[0x304] | (self.cpu.memory[0x305] << 8)
            reads.append(sector)
            self.cpu.memory[ptr:ptr+128] = [sector & 255]*128
            self.cpu.memory[0x303] = 1
        # Exercise real REQUEST, RCVEOTQ, HANDLE, SNDMSG, loop and console;
        # only hardware frame exchange, block ACK, SIO and console OS are mocked.
        self.cpu.memory[self.labels['PROGF']] = 0
        self.run_subroutine('LOOP', {self.labels['RCVBLK']: receive,
                            **sender_hooks(self, sent), 0xe459: sio, 0xe456: lambda: None})
        self.assertEqual(reads, list(range(361, 369)))
        self.assertEqual([len(data) for kind, data in sent if kind == 1], [64]*16+[7])
        self.assertEqual(sent[-1], (3, b''))
        reply = b''.join(data for kind, data in sent if kind == 1)
        self.assertEqual(reply, b'JM\x82\0\x69\x01\x08' + b''.join(bytes([n & 255])*128 for n in reads))


    def test_chain_batches_noncontiguous_short_full_and_error(self):
        for count, fail_at in [(1, None), (3, None), (39, None), (45, None), (64, None), (64, 3)]:
            req = self.labels['REQUESTBUF']
            reply = self.labels['REPLY']
            chain = [4, 700, 9, 800, 10, 999] + list(range(20, 80))
            self.cpu.memory[req:req+6] = b'JM\x03\x02\x04\0'
            self.cpu.memory[self.labels['SEEN']] = 1
            calls = []
            expected = bytearray()
            def sio():
                sector = self.cpu.memory[0x30a] | (self.cpu.memory[0x30b] << 8)
                ptr = self.cpu.memory[0x304] | (self.cpu.memory[0x305] << 8)
                index = len(calls)
                self.assertEqual(sector, chain[index])
                calls.append(sector)
                nxt = chain[index+1] if index+1 < count or count == 64 else 0
                block = bytes([index])*125 + bytes([4 | (nxt >> 8), nxt & 255, 125])
                self.cpu.memory[ptr:ptr+128] = block
                expected.extend(block)
                self.cpu.memory[0x303] = 144 if len(calls) == fail_at else 1
            self.run_subroutine('HANDLE', {0xe459: sio})
            self.assertEqual(len(calls), fail_at or count)
            length = self.cpu.memory[self.labels['REPLYLEN']] | (self.cpu.memory[self.labels['REPLYLEN']+1] << 8)
            self.assertEqual(length, 7 if fail_at else 7+count*128)
            self.assertEqual(self.cpu.memory[reply+2], 0x83)
            self.assertEqual(self.cpu.memory[reply+6], 0 if fail_at else count)
            if not fail_at:
                self.assertEqual(bytes(self.cpu.memory[reply+7:reply+length]), bytes(expected))


    def test_full_8kb_message_fragmentation(self):
        reply = self.labels['REPLY']
        payload = bytes(n % 256 for n in range(8199))
        self.cpu.memory[reply:reply+8199] = payload
        self.cpu.memory[self.labels['MSGADR']] = reply & 255
        self.cpu.memory[self.labels['MSGADR']+1] = reply >> 8
        self.cpu.memory[self.labels['MSGLN']] = 7
        self.cpu.memory[self.labels['MSGLN']+1] = 32
        self.cpu.memory[self.labels['PROGF']] = 0
        frames = []
        self.run_subroutine('SNDMSG', sender_hooks(self, frames))
        self.assertEqual(b''.join(data for kind, data in frames if kind == 1), payload)
        self.assertEqual([len(data) for kind, data in frames if kind == 1], [64]*128+[7])
        self.assertEqual(frames[-1], (3, b''))

    def test_reader_rejects_write_command(self):
        if self.labels.get('WRITEENABLE'):
            return  # The writer build has its own positive write tests.
        req = self.labels['REQUESTBUF']
        self.cpu.memory[req:req+134] = b'JM\4\2\x58\0'+bytes(128)
        self.cpu.memory[self.labels['RXCOUNT']] = 134
        self.cpu.memory[self.labels['SEEN']] = 1
        self.run_subroutine('HANDLE', {0xe459: lambda: self.fail('reader performed a write')})
        self.assertEqual(self.cpu.memory[self.labels['REPLY']+3], 126)

    def test_reader_rejects_batch_and_writer_capability(self):
        if self.labels.get('WRITEENABLE'): return
        req = self.labels['REQUESTBUF']
        for command in (8, 9):
            self.cpu.memory[req:req+7] = b'JM'+bytes([command, 2, 40, 0, 1])
            self.cpu.memory[self.labels['SEEN']] = 1
            self.run_subroutine('HANDLE', {0xe459: lambda: self.fail('read-only build used write command')})
            self.assertNotEqual(self.cpu.memory[self.labels['REPLY']+3], 0)

class BatchTransportTests(unittest.TestCase):
    def test_slave_batches_and_legacy_fallback(self):
        request = b'JM\x08\3\4\0\x08' + bytes(1024)
        for size, prefix in ((384, 'B'), (64, 'T')):
            count = (len(request)+size-1)//size
            bridge = transport(['OK '+prefix]*count + ['OK U'] + receive_lines(b'reply'))
            bridge.batch_size = size
            self.assertEqual(bridge.exchange(request, 10), b'reply')
            sent = bridge.link.commands[:count]
            self.assertTrue(all(line.startswith(prefix) for line in sent))
            self.assertEqual(b''.join(base64.b64decode(line[1:]) for line in sent), request)
            self.assertEqual(bridge.link.commands[count], 'U')

    def test_failed_batch_is_never_replayed_as_legacy_write(self):
        bridge = transport(['ERR role'])
        bridge.batch_size = 384
        with self.assertRaises(RuntimeError): bridge.exchange(bytes(134), 7)
        self.assertEqual(len(bridge.link.commands), 1)
        self.assertTrue(bridge.link.commands[0].startswith('B'))

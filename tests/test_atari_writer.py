from collections import deque
import unittest
import test_reader


class WriterTests(test_reader.AtariTests):
    labels_file = 'writer-labels.txt'
    xex_file = 'atari_write_sector.xex'

    def test_write_receive_and_dcb(self):
        data = bytes(range(128))
        request = b'JM\4\2\x58\0' + data
        frames = deque([(1, request[n:n+64]) for n in range(0, len(request), 64)] + [(3, b'')])
        def receive():
            kind, block = frames.popleft()
            frame = self.labels['RXFRM']
            self.cpu.memory[frame] = kind
            self.cpu.memory[frame+3] = len(block)
            self.cpu.memory[frame+4:frame+4+len(block)] = block
            self.cpu.p &= ~1
        def ack():
            self.cpu.p &= ~1
        self.run_subroutine('REQUEST', {self.labels['RCVBLK']: receive, self.labels['RCVEOTQ']: ack})
        self.assertEqual(self.cpu.memory[self.labels['BAD']], 0)
        self.assertEqual(self.cpu.memory[self.labels['RXCOUNT']], 134)
        calls = []
        def sio():
            dcb = bytes(self.cpu.memory[0x300:0x30c])
            calls.append(dcb)
            ptr = dcb[4] | (dcb[5] << 8)
            self.assertEqual(bytes(self.cpu.memory[ptr:ptr+128]), data)
            self.assertEqual(dcb[:4], bytes([49, 2, 87, 128]))
            self.assertEqual(dcb[8:], bytes([128, 0, 88, 0]))
            self.cpu.memory[0x303] = 1
        self.run_subroutine('HANDLE', {0xe459: sio})
        self.assertEqual(len(calls), 1)
        reply = self.labels['REPLY']
        self.assertEqual(bytes(self.cpu.memory[reply:reply+7]), b'JM\x84\0\x58\0\0')

    def test_boot_and_outside_sd_writes_rejected(self):
        for sector in (0, 1, 3, 1025, 65535):
            req = self.labels['REQUESTBUF']
            self.cpu.memory[req:req+6] = b'JM\4\2'+sector.to_bytes(2, 'little')
            self.cpu.memory[self.labels['RXCOUNT']] = 134
            self.cpu.memory[self.labels['SEEN']] = 1
            self.run_subroutine('HANDLE', {0xe459: lambda: self.fail('invalid write reached SIO')})
            self.assertEqual(self.cpu.memory[self.labels['REPLY']+3], 126)

import unittest
import test_reader
from joymc_read import JoyMCClient
from dos2 import read_entry_size, read_entry_file, read_directory
from dos2_write import plan_create
from demo import DemoDisk


class CompactTests(test_reader.AtariTests):
    labels_file = 'writer-labels.txt'
    xex_file = 'atari_write_sector.xex'

    def exchange(self, request, response_len):
        req = self.labels['REQUESTBUF']
        self.cpu.memory[req:req+len(request)] = request
        self.cpu.memory[self.labels['RXCOUNT']] = len(request)
        self.cpu.memory[self.labels['SEEN']] = 1
        self.cpu.memory[self.labels['BAD']] = 0
        def sio():
            sector = self.cpu.memory[0x30a] | self.cpu.memory[0x30b]<<8
            ptr = self.cpu.memory[0x304] | self.cpu.memory[0x305]<<8
            self.cpu.memory[ptr:ptr+128] = self.disk.sectors[sector]
            self.cpu.memory[0x303] = self.sio_status
            # SIO is permitted to clobber the link's zero-page pointers.
            self.cpu.memory[self.labels['FPTR']] = 0
            self.cpu.memory[self.labels['FPTR']+1] = 0
        self.run_subroutine('HANDLE', {0xe459:sio})
        addr = self.labels['REPLYLEN']
        length = self.cpu.memory[addr] | self.cpu.memory[addr+1]<<8
        self.assertLessEqual(length, response_len)
        self.lengths.append(length)
        start = self.labels['REPLY']
        return bytes(self.cpu.memory[start:start+length])

    def prepare(self):
        self.disk = DemoDisk()
        self.sio_status = 1
        self.lengths = []
        return JoyMCClient(self)

    def test_compact_sizes_and_real_content_boundaries(self):
        for size in (0, 1, 125, 126, 4875, 5560, 8000, 8001, 88375-125):
            with self.subTest(size=size):
                client = self.prepare()
                payload = bytes(n%251 for n in range(size))
                plan = plan_create(self.disk.sectors, 'TEST.BIN', payload)
                for change in plan.changes: self.disk.sectors[change.sector] = change.data
                entry = read_directory(self.disk, 2)[1]
                self.assertEqual(read_entry_size(client, 2, entry), size)
                self.assertTrue(all(n <= 199 for n in self.lengths))
                self.assertEqual(read_entry_file(client, 2, entry), payload)

    def test_compact_error_and_corrupt_chain(self):
        for corrupt in ('owner', 'count', 'loop', 'reserved', 'sio'):
            client = self.prepare()
            entry = read_directory(self.disk, 2)[0]
            data = bytearray(self.disk.sectors[entry.first_sector])
            if corrupt == 'owner': data[125] = 4
            if corrupt == 'count': data[127] = 126
            if corrupt == 'loop': data[126] = entry.first_sector
            if corrupt == 'reserved': data[125:127] = bytes([1,104])
            if corrupt == 'sio': self.sio_status = 138
            self.disk.sectors[entry.first_sector] = bytes(data)
            with self.subTest(corrupt=corrupt), self.assertRaises((ValueError, RuntimeError)):
                read_entry_size(client, 2, entry)

    def test_packet_validation_and_old_writer(self):
        class Reply:
            def __init__(self, packet): self.packet = packet
            def exchange(self, request, response_len): return self.packet
        for packet in (b'JM\x81\x7e\4\0\0', b'JM\x85\0\5\0\1\0\0\1', b'JM\x85\0\4\0\0', b'JM\x85\0\4\0\1\0'):
            with self.assertRaises(RuntimeError): JoyMCClient(Reply(packet)).read_chain_metadata(2, 4)

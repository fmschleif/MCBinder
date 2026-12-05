"""Exercise the assembled CRC32 routine against an independent zlib oracle."""
import random
import unittest
import zlib

import test_reader


@unittest.skipIf(test_reader.MPU is None, 'py65 needed for Atari CRC32 tests')
class CRC32Tests(unittest.TestCase):
    def machine(self, writer=True):
        runner = test_reader.AtariTests()
        runner.labels_file = 'writer-labels.txt' if writer else 'labels.txt'
        runner.xex_file = 'atari_write_sector.xex' if writer else 'atari_read_sector.xex'
        runner.instruction_limit = 1000000
        runner.setUp()
        return runner

    def check_hash(self, runner, data, command=11):
        cpu, labels = runner.cpu, runner.labels
        reply = labels['REPLY']
        count = len(data) // 128
        header = b'JM' + bytes([command | 0x80, 0, 0x68, 1, count])
        cpu.memory[labels['REQUESTBUF']+2] = command
        cpu.memory[reply:reply+7] = header
        cpu.memory[reply+7:reply+7+len(data)] = data
        # Check read boundaries and ensure the result does not overwrite payload
        # beyond the four bytes deliberately reused for the outgoing checksum.
        cpu.memory[reply+7+len(data):reply+9+len(data)] = [0x96, 0x69]
        before = cpu.processorCycles
        runner.run_subroutine('HASHRESULT', {})
        cycles = cpu.processorCycles - before
        self.assertEqual(bytes(cpu.memory[reply+7:reply+11]),
                         zlib.crc32(data).to_bytes(4, 'little'))
        expected_header = header if command == 11 else header[:6] + b'\4'
        self.assertEqual(bytes(cpu.memory[reply:reply+7]), expected_header)
        self.assertEqual(bytes(cpu.memory[reply+11:reply+7+len(data)]), data[4:])
        self.assertEqual(cpu.memory[reply+7+len(data):reply+9+len(data)], [0x96, 0x69])
        length = labels['REPLYLEN']
        self.assertEqual(cpu.memory[length:length+2], [11, 0])
        return cycles

    def test_all_chain_lengths_in_reader_and_writer(self):
        # Odd/even sector lengths and every 256-byte crossing, including 8192
        # bytes at the maximum command size; repeated calls also test CRC reset.
        for writer in (False, True):
            runner = self.machine(writer)
            rng = random.Random(42)
            for count in range(1, 65):
                with self.subTest(writer=writer, sectors=count):
                    data = bytes(rng.randrange(256) for _ in range(count * 128))
                    self.check_hash(runner, data)

    def test_metadata_patterns_and_last_byte(self):
        for writer in (False, True):
            runner = self.machine(writer)
            for data in (bytes(1152), b'\xff' * 1152,
                         bytes(range(256)) * 4 + bytes(range(128)),
                         bytes(1151) + b'\x80'):
                with self.subTest(writer=writer, pattern=data[:4], tail=data[-1]):
                    self.check_hash(runner, data, command=6)

    def test_directory_patterns_in_both_builds(self):
        for writer in (False, True):
            runner = self.machine(writer)
            for data in (bytes(1024), b'\xff' * 1024, bytes(range(256)) * 4,
                         bytes(1023) + b'\x80'):
                self.check_hash(runner, data, command=13)

    def test_directory_command_in_read_only_build(self):
        from test_local_verify import LocalVerifyTests
        runner = LocalVerifyTests()
        runner.labels_file = 'labels.txt'
        runner.xex_file = 'atari_read_sector.xex'
        runner.setUp()
        expected = b''.join(runner.disk.sectors[n] for n in range(361, 369))
        runner.client.verify_directory(3, 361, expected)
        self.assertEqual(runner.calls, [(0x52, n) for n in range(361, 369)])
        self.assertFalse(runner.disk.writes)

    def test_each_input_bit_is_covered(self):
        runner = self.machine()
        for bit in range(8):
            with self.subTest(bit=bit):
                self.check_hash(runner, bytes([1 << bit]) * 128)

    def test_crc_cpu_budget(self):
        # A speed regression check for this routine only, not a disk-speed claim.
        # The previous bitwise writer took 1,578,315 cycles for this same input.
        rng = random.Random(42)
        data = bytes(rng.randrange(256) for _ in range(27 * 128))
        cycles = self.check_hash(self.machine(), data)
        self.assertLess(cycles, 120 * len(data))


if __name__ == '__main__':
    unittest.main()

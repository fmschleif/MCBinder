import tempfile
import unittest
from pathlib import Path
from disk_image import encode_atr, decode_atr, blank_payload, read_image, write_image, verify_image, quick_format
from allocation_map import free_sectors
from joymc_read import BatchWriteError, JoyMCClient
from test_local_verify import LocalVerifyTests

class ImageDisk:
    def __init__(self, density='sd'):
        self.payload = bytearray(blank_payload(density))
        self.density = density
        self.writes = []
        self.formats = []
        self.protected = False
    def check_image_writer(self, drive): pass
    def read_drive_status(self, drive):
        return bytes([(128 if self.density == 'ed' else 0) | (8 if self.protected else 0), 255, 224, 0])
    def read_sector_range(self, drive, start, count):
        return bytes(self.payload[(start-1)*128:(start-1+count)*128])
    def write_raw_sectors_verified(self, drive, start, blocks):
        self.writes.append(start)
        self.payload[(start-1)*128:(start-1+len(blocks))*128] = b''.join(blocks)
    def format_disk(self, drive, density):
        self.formats.append(density)
        self.density = density
        self.payload = bytearray(128*(720 if density == 'sd' else 1040))

class ImagesTests(unittest.TestCase):
    def test_quick_format_preserves_all_data_and_checks_only_metadata(self):
        for density, count in [('sd', 720), ('ed', 1040)]:
            disk = ImageDisk(density)
            disk.payload[:] = bytes([0xa5])*len(disk.payload)
            reads = []
            original = disk.read_sector_range
            def read(drive, start, size):
                reads.extend(range(start, start+size))
                return original(drive, start, size)
            disk.read_sector_range = read
            quick_format(disk, 1, density)
            targets = set(range(1, 4)) | set(range(360, 369))
            if density == 'ed': targets.add(1024)
            self.assertEqual(set(reads), targets)
            self.assertEqual(len(reads), len(targets))
            self.assertFalse(disk.formats)
            expected = blank_payload(density)
            for n in range(1, count+1):
                actual = bytes(disk.payload[(n-1)*128:n*128])
                self.assertEqual(actual, expected[(n-1)*128:n*128] if n in targets else bytes([0xa5])*128)

    def test_quick_rejects_density_protection_and_verify_failure(self):
        disk = ImageDisk('ed')
        with self.assertRaises(ValueError): quick_format(disk, 1, 'sd')
        disk.protected = True
        with self.assertRaises(RuntimeError): quick_format(disk, 1, 'ed')
        self.assertFalse(disk.writes)
        disk.protected = False
        disk.read_sector_range = lambda *args: bytes([0xff])*384
        with self.assertRaisesRegex(RuntimeError, 'comparison failed'):
            quick_format(disk, 1, 'ed')
        self.assertEqual(disk.writes, [1])

    def test_roundtrip_and_blank_allocations(self):
        for density, count in [('sd', 720), ('ed', 1040)]:
            payload = blank_payload(density)
            self.assertEqual(decode_atr(encode_atr(payload)), (density, payload))
            sectors = {n: payload[(n-1)*128:n*128] for n in range(1, count+1)}
            self.assertEqual(len(free_sectors(sectors)), 707 if density == 'sd' else 1010)
            disk = ImageDisk(density)
            pattern = bytes(n % 251 for n in range(count*128))
            write_image(disk, 3, density, pattern, format_first=True)
            self.assertEqual(read_image(disk, 3, density), pattern)
            self.assertEqual(disk.writes[-1], count-7)
            disk.payload[10] ^= 1
            with self.assertRaises(RuntimeError): verify_image(disk, 3, pattern)
    def test_bad_images_and_protected_or_wrong_density_never_write(self):
        image = encode_atr(blank_payload('sd'))
        for broken in (b'', image[:-1], image+b'x', b'00'+image[2:], image[:4]+b'\0\1'+image[6:]):
            with self.assertRaises(ValueError): decode_atr(broken)
        disk = ImageDisk('ed')
        with self.assertRaises(ValueError): write_image(disk, 3, 'sd', blank_payload('sd'))
        disk.protected = True
        with self.assertRaises(RuntimeError): write_image(disk, 3, 'ed', blank_payload('ed'), format_first=True)
        self.assertFalse(disk.writes or disk.formats)
    def test_cancel_stops_before_next_write_and_logs_progress(self):
        disk = ImageDisk()
        events = []
        with self.assertRaises(InterruptedError):
            write_image(disk, 3, 'sd', blank_payload('sd'), cancel=lambda: len(disk.writes) == 2,
                        event=lambda event, **kw: events.append((event, kw)))
        self.assertEqual(disk.writes, [1, 9])
        self.assertEqual([e[0] for e in events], ['readback-policy']+['write-start', 'write-verified']*2)

class RawWriterTests(LocalVerifyTests):
    def test_raw_boot_metadata_and_last_ed_sector(self):
        self.client.check_image_writer(3)
        for start, count in ((1, 8), (357, 8), (1033, 8)):
            blocks = [bytes([n%256])*128 for n in range(start, start+count)]
            self.client.write_raw_sectors_verified(3, start, blocks)
            self.assertEqual([self.disk.sectors[n] for n in range(start, start+count)], blocks)
        self.assertEqual(self.commands[-1], 14)
    def test_raw_failure_and_bounds(self):
        self.fail_at = 4
        with self.assertRaises(BatchWriteError) as exc:
            self.client.write_raw_sectors_verified(3, 1, [bytes(128)]*8)
        self.assertEqual((exc.exception.verified, exc.exception.failed_sector), (1, 2))
        for start, count in ((0, 1), (1040, 2), (65535, 8)):
            self.calls.clear()
            req = b'JM\x0e\3'+start.to_bytes(2, 'little')+bytes([count])+bytes(count*128)
            response = self.exchange(req, 10)
            self.assertEqual(response[3], 126)
            self.assertFalse(self.calls)
    def test_format_dcb_success_bad_sectors_and_failure(self):
        for command in (0x21, 0x22):
            for status, bad in ((1, False), (1, True), (138, False)):
                request = b'JM\x0f\3'+bytes([command, 0])
                at = self.labels['REQUESTBUF']
                self.cpu.memory[at:at+6] = request
                self.cpu.memory[self.labels['RXCOUNT']:self.labels['RXCOUNT']+2] = [6, 0]
                self.cpu.memory[self.labels['BAD']] = 0
                self.cpu.memory[self.labels['SEEN']] = 1
                def sio():
                    dcb = bytes(self.cpu.memory[0x300:0x30c])
                    self.assertEqual(dcb[:4], bytes([0x31, 3, command, 0x40]))
                    self.assertEqual(dcb[6:12], bytes([128, 0, 128, 0, 0, 0]))
                    ptr = int.from_bytes(dcb[4:6], 'little')
                    self.cpu.memory[ptr:ptr+2] = [0, 1] if bad else [255, 255]
                    self.cpu.memory[0x303] = status
                self.run_subroutine('HANDLE', {0xe459: sio})
                reply = bytes(self.cpu.memory[self.labels['REPLY']:self.labels['REPLY']+7])
                self.assertEqual(reply, b'JM\x8f'+bytes([138 if status == 138 else 123 if bad else 0, command, 0, 0]))
        for command in (0, 0x20, 0x23, 0x121):
            self.calls.clear()
            response = self.exchange(b'JM\x0f\3'+command.to_bytes(2, 'little'), 7)
            self.assertEqual(response[3], 126)
            self.assertFalse(self.calls)

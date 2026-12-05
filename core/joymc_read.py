#!/usr/bin/env python3
"""JoyMC read-only sector probe v0.1.

Keeps disk logic independent from transport. The Joybridge adapter uses the launcher USB text protocol; later DOS2 and MC
layers can reuse JoyMCClient.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MAGIC = b"JM"
CMD_READ_SECTOR = 0x01
RSP_READ_SECTOR = 0x81
SECTOR_SIZE = 128


class BatchWriteError(RuntimeError):
    def __init__(self, status, verified, failed_sector):
        self.status, self.verified, self.failed_sector = status, verified, failed_sector
        super().__init__(f'Atari batch write failed, status={status}; {verified} sectors verified; failed sector={failed_sector}')


class Transport(Protocol):
    def exchange(self, request: bytes, response_len: int) -> bytes: ...


def build_read_request(drive: int, sector: int) -> bytes:
    if not 1 <= drive <= 8:
        raise ValueError("drive must be in range 1..8")
    if not 1 <= sector <= 0xFFFF:
        raise ValueError("sector must be in range 1..65535")
    return MAGIC + bytes((CMD_READ_SECTOR, drive, sector & 0xFF, sector >> 8))


def parse_read_response(packet: bytes, expected_sector: int) -> bytes:
    if len(packet) < 7:
        raise RuntimeError(f"short reply header: {len(packet)} bytes")
    if packet[:2] != MAGIC:
        raise RuntimeError(f"bad reply magic: {packet[:2]!r}")
    if packet[2] != RSP_READ_SECTOR:
        raise RuntimeError(f"unexpected reply command: 0x{packet[2]:02x}")
    status = packet[3]
    sector = packet[4] | (packet[5] << 8)
    length = packet[6]
    if sector != expected_sector:
        raise RuntimeError(f"reply sector mismatch: got {sector}, expected {expected_sector}")
    if status != 0:
        detail = (" (device timeout; check the selected Atari drive number, drive power and SIO connection)"
                  if status == 138 else "")
        raise RuntimeError(f"Atari/SIO read failed, status={status}{detail}")
    if length != SECTOR_SIZE:
        raise RuntimeError(f"unexpected sector size {length}, expected {SECTOR_SIZE}")
    if len(packet) != 7 + length:
        raise RuntimeError(f"reply length mismatch: header says {length}, packet has {len(packet)-7}")
    return packet[7:]


@dataclass
class JoyMCClient:
    transport: Transport

    def read_sector(self, drive: int, sector: int) -> bytes:
        req = build_read_request(drive, sector)
        rsp = self.transport.exchange(req, 7 + SECTOR_SIZE)
        try:
            return parse_read_response(rsp, sector)
        except RuntimeError as exc:
            raise RuntimeError(f'D{drive}: sector {sector}: {exc}') from exc


    def read_sectors(self, drive: int, sector: int) -> bytes:
        """Read exactly eight consecutive 128-byte sectors in one transaction."""
        req = bytearray(build_read_request(drive, sector))
        if sector > 65528:
            raise ValueError("eight-sector range exceeds 65535")
        req[2] = 2
        packet = self.transport.exchange(bytes(req), 1031)
        if len(packet) < 7 or packet[:3] != b"JM\x82":
            raise RuntimeError("batch read unsupported or invalid reply; load the updated Atari XEX")
        if packet[4:6] != req[4:6]:
            raise RuntimeError("batch reply sector mismatch")
        if packet[3]:
            raise RuntimeError(f"Atari/SIO batch read failed, status={packet[3]}")
        if packet[6] != 8 or len(packet) != 1031:
            raise RuntimeError("invalid eight-sector batch length")
        return packet[7:]


    def read_sector_range(self, drive, sector, count):
        """Read 1..8 consecutive sectors using Writer/Reader 09 command 10."""
        if not isinstance(count, int) or not 1 <= count <= 8 or sector + count - 1 > 65535:
            raise ValueError('invalid sector range')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 10
        req.append(count)
        packet = self.transport.exchange(bytes(req), 7 + count * 128)
        if len(packet) < 7 or packet[:3] != b'JM\x8a' or packet[4:6] != req[4:6]:
            raise RuntimeError('invalid range read reply; load Writer/Reader 09')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO range read failed, status={packet[3]}')
        if packet[6] != count or len(packet) != 7 + count * 128:
            raise RuntimeError('invalid range read length')
        return packet[7:]


    def verify_chain(self, drive, sector, expected_blocks):
        """Compare CRC32 of up to 64 freshly read, linked full sector images."""
        import zlib
        if not 1 <= len(expected_blocks) <= 64 or any(len(b) != 128 for b in expected_blocks):
            raise ValueError('invalid expected chain batch')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 11
        packet = self.transport.exchange(bytes(req), 11)
        if len(packet) < 7 or packet[:3] != b'JM\x8b' or packet[4:6] != req[4:6]:
            raise RuntimeError('invalid chain CRC reply; load Writer 10')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO chain CRC failed, status={packet[3]}')
        if len(packet) != 11 or packet[6] != len(expected_blocks):
            raise RuntimeError('chain CRC length mismatch')
        if int.from_bytes(packet[7:], 'little') != zlib.crc32(b''.join(expected_blocks)):
            raise RuntimeError('final chain readback CRC differs from expected sectors')


    def read_chain(self, drive: int, sector: int) -> list[bytes]:
        req = bytearray(build_read_request(drive, sector))
        req[2] = 3
        packet = self.transport.exchange(bytes(req), 8199)
        if len(packet) < 7 or packet[:3] != b"JM\x83":
            raise RuntimeError("chain batch unsupported; load JOYMC CHAIN READER 04 XEX")
        if packet[4:6] != req[4:6]:
            raise RuntimeError("chain reply start mismatch")
        if packet[3]:
            raise RuntimeError(f"Atari/SIO chain read failed, status={packet[3]}")
        count = packet[6]
        if not 1 <= count <= 64 or len(packet) != 7 + count*128:
            raise RuntimeError("invalid chain batch length")
        return [packet[n:n+128] for n in range(7, len(packet), 128)]


    def read_chain_metadata(self, drive, sector):
        req = bytearray(build_read_request(drive, sector))
        req[2] = 5
        packet = self.transport.exchange(bytes(req), 199)
        if len(packet) < 7 or packet[:3] != b"JM\x85":
            raise RuntimeError("compact sizes unsupported; load JOYMC WRITER 06 XEX")
        if packet[4:6] != req[4:6]:
            raise RuntimeError("metadata chain start mismatch")
        if packet[3]:
            raise RuntimeError(f"Atari/SIO metadata read failed, status={packet[3]}")
        count = packet[6]
        if not 1 <= count <= 64 or len(packet) != 7+3*count:
            raise RuntimeError("invalid metadata chain length")
        return [packet[n:n+3] for n in range(7, len(packet), 3)]


    def verify_metadata(self, drive, sector, expected):
        """Compare CRC32 of freshly read sectors 360..368 against mount state."""
        import zlib
        if sector != 360 or len(expected) != 9 * 128:
            raise ValueError('metadata check requires sectors 360..368')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 6
        packet = self.transport.exchange(bytes(req), 11)
        if len(packet) < 7 or packet[:3] != b'JM\x86' or packet[4:6] != req[4:6]:
            raise RuntimeError('metadata CRC unsupported or invalid reply; load JOYMC WRITER 07')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO metadata CRC failed, status={packet[3]}')
        if len(packet) != 11 or packet[6] != 4:
            raise RuntimeError('invalid metadata CRC length')
        if int.from_bytes(packet[7:], 'little') != zlib.crc32(expected):
            raise ValueError('disk metadata differs from mount state; remount required')

    def verify_directory(self, drive, sector, expected):
        """Writer/Reader 13: CRC32 of eight consecutive 128-byte sectors."""
        import zlib
        if len(expected) != 8 * 128 or sector > 65528:
            raise ValueError('directory check requires eight non-wrapping sectors')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 13
        packet = self.transport.exchange(bytes(req), 11)
        if len(packet) < 7 or packet[:3] != b'JM\x8d' or packet[4:6] != req[4:6]:
            raise RuntimeError('directory CRC unsupported or invalid reply; load JOYMC WRITER/READER 13')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO directory CRC failed, status={packet[3]}')
        if len(packet) != 11 or packet[6] != 4:
            raise RuntimeError('invalid directory CRC length')
        if int.from_bytes(packet[7:], 'little') != zlib.crc32(expected):
            raise ValueError('directory metadata differs from cached state')

    def check_batch_writer(self, drive):
        req = bytearray(build_read_request(drive, 360))
        req[2] = 9
        packet = self.transport.exchange(bytes(req), 7)
        if len(packet) != 7 or packet[:6] != b'JM\x89\0' + req[4:6] or not 13 <= packet[6] <= 15:
            raise RuntimeError('this mount requires JOYMC WRITER 13; load the new Atari XEX')

    def read_drive_status(self, drive):
        req = bytearray(build_read_request(drive, 360))
        req[2] = 12
        packet = self.transport.exchange(bytes(req), 11)
        if len(packet) < 7 or packet[:3] != b'JM\x8c' or packet[4:6] != req[4:6]:
            raise RuntimeError('invalid drive status reply; load JOYMC WRITER 12')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO status failed, status={packet[3]}')
        if len(packet) != 11 or packet[6] != 4:
            raise RuntimeError('invalid drive status length')
        return packet[7:11]

    def check_image_writer(self, drive):
        req = bytearray(build_read_request(drive, 360))
        req[2] = 9
        if self.transport.exchange(bytes(req), 7) != b'JM\x89\0' + req[4:6] + b'\x0f':
            raise RuntimeError('ATR write/format requires JOYMC WRITER 15')

    def write_raw_sectors_verified(self, drive, sector, blocks):
        blocks = [bytes(b) for b in blocks]
        if not 1 <= len(blocks) <= 8 or any(len(b) != 128 for b in blocks):
            raise ValueError('raw batch requires 1..8 sectors of 128 bytes')
        if not 1 <= sector <= sector + len(blocks) - 1 <= 1040:
            raise ValueError('raw batch outside 1050 disk')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 14
        packet = self.transport.exchange(bytes(req) + bytes([len(blocks)]) + b''.join(blocks), 10)
        if len(packet) != 10 or packet[:3] != b'JM\x8e' or packet[4:6] != req[4:6] or packet[7] != len(blocks):
            raise RuntimeError('invalid raw write reply; disk state uncertain')
        status, verified = packet[3], packet[6]
        failed = int.from_bytes(packet[8:], 'little')
        if status:
            if not (status == 0x7e and verified == 0 and failed == 0):
                if verified >= len(blocks) or failed != sector + verified:
                    raise RuntimeError('inconsistent raw write failure')
            raise BatchWriteError(status, verified, failed or None)
        if verified != len(blocks) or failed:
            raise RuntimeError('inconsistent raw write success')

    def format_disk(self, drive, density):
        if density not in ('sd', 'ed'):
            raise ValueError('1050 format must be sd or ed')
        req = bytearray(build_read_request(drive, 0x21 if density == 'sd' else 0x22))
        req[2] = 15
        packet = self.transport.exchange(bytes(req), 7)
        if len(packet) != 7 or packet[:3] != b'JM\x8f' or packet[4:6] != req[4:6] or packet[6]:
            raise RuntimeError('invalid format reply; disk state uncertain')
        if packet[3]:
            raise RuntimeError(f'1050 format failed, status={packet[3]} (123: bad sectors)')

    def write_sectors_verified(self, drive, sector, blocks):
        blocks = [bytes(block) for block in blocks]
        count = len(blocks)
        if not 1 <= count <= 8 or any(len(block) != 128 for block in blocks):
            raise ValueError('batch requires 1..8 complete 128-byte sectors')
        if any(n < 4 or n > 1023 or 360 <= n <= 368 for n in range(sector, sector+count)):
            raise ValueError('batch writes support data sectors only; no boot/VTOC/directory sectors')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 8
        packet = self.transport.exchange(bytes(req) + bytes([count]) + b''.join(blocks), 10)
        if len(packet) != 10 or packet[:3] != b'JM\x88' or packet[4:6] != req[4:6] or packet[7] != count:
            raise RuntimeError('invalid batch write reply; no automatic retry')
        status, verified = packet[3], packet[6]
        failed = int.from_bytes(packet[8:10], 'little')
        if status == 0:
            if verified != count or failed != 0:
                raise RuntimeError('inconsistent batch success reply')
            return
        if status == 0x7e and verified == 0 and failed == 0:
            raise BatchWriteError(status, 0, None)
        if verified >= count or failed != sector + verified:
            raise RuntimeError('inconsistent batch failure reply')
        raise BatchWriteError(status, verified, failed)

    def write_sector_verified(self, drive, sector, data):
        """Write with drive verify and independent bytewise Atari readback."""
        if not 4 <= sector <= 1024 or len(data) != 128:
            raise ValueError('write requires 128-byte sector 4..1024 and exactly 128 bytes')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 7
        packet = self.transport.exchange(bytes(req) + bytes(data), 7)
        if len(packet) != 7 or packet[:3] != b'JM\x87' or packet[4:6] != req[4:6] or packet[6] != 0:
            raise RuntimeError('verified write unsupported or invalid reply; load JOYMC WRITER 07')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO verified write failed, status={packet[3]}')


    def write_sector(self, drive, sector, data):
        if not 4 <= sector <= 1024 or len(data) != 128:
            raise ValueError('write requires 128-byte sector 4..1024 and exactly 128 bytes')
        req = bytearray(build_read_request(drive, sector))
        req[2] = 4
        packet = self.transport.exchange(bytes(req)+bytes(data), 7)
        if len(packet) != 7 or packet[:3] != b'JM\x84' or packet[4:6] != req[4:6] or packet[6] != 0:
            raise RuntimeError('invalid write reply; load JOYMC WRITER 05')
        if packet[3]:
            raise RuntimeError(f'Atari/SIO write failed, status={packet[3]}')


class MockTransport:
    def exchange(self, request: bytes, response_len: int) -> bytes:
        if len(request) != 6 or request[:3] != MAGIC + bytes((CMD_READ_SECTOR,)):
            raise RuntimeError("bad mock request")
        sector = request[4] | (request[5] << 8)
        # Stable recognisable pattern; useful for parser/hexdump testing.
        payload = bytes(((sector + i) & 0xFF) for i in range(SECTOR_SIZE))
        return MAGIC + bytes((RSP_READ_SECTOR, 0, sector & 0xFF, sector >> 8, SECTOR_SIZE)) + payload



class DirectoryMockTransport:
    """Sector 361 from the user's successful hardware read; remaining slots empty."""
    def exchange(self, request: bytes, response_len: int) -> bytes:
        if len(request) == 6 and request[:3] == b"JM\x02":
            start = int.from_bytes(request[4:6], 'little')
            data = b''.join(self.exchange(build_read_request(request[3], n), 135)[7:]
                            for n in range(start, start + 8))
            return b"JM\x82\0" + request[4:6] + b"\x08" + data
        if len(request) != 6 or request[:3] != MAGIC + bytes((CMD_READ_SECTOR,)):
            raise RuntimeError("bad mock request")
        sector = int.from_bytes(request[4:6], 'little')
        if not 361 <= sector <= 368:
            raise RuntimeError("directory mock only contains sectors 361..368")
        payload = bytes(128)
        if sector == 361:
            payload = bytes.fromhex(
                '42 27 00 04 00 42 44 4f 53 20 20 20 20 53 59 53 '
                '42 2d 00 2b 00 42 44 55 50 20 20 20 20 53 59 53'
            ) + bytes(96)
        return MAGIC + bytes((RSP_READ_SECTOR, 0)) + request[4:6] + bytes((128,)) + payload


def hexdump(data: bytes) -> str:
    rows = []
    for off in range(0, len(data), 16):
        block = data[off:off+16]
        hx = " ".join(f"{b:02x}" for b in block)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in block)
        rows.append(f"{off:04x}  {hx:<47}  |{text}|")
    return "\n".join(rows)


def main() -> int:
    p = argparse.ArgumentParser(description="JoyMC D1:-D8: 128-byte sector reader v0.1")
    sub = p.add_subparsers(dest="mode", required=True)

    pm = sub.add_parser("mock", help="exercise parser without hardware")
    pm.add_argument("sector", type=int)
    pm.add_argument("--out", type=Path)

    ps = sub.add_parser("serial", help="read through the launcher Joybridge USB interface")
    ps.add_argument("device")
    ps.add_argument("sector", type=int)
    ps.add_argument("--timeout", type=float, default=60.0)
    ps.add_argument("--no-reset", action="store_true", help="skip the usual 1200-baud bridge reset")
    ps.add_argument("--verbose", action="store_true")
    ps.add_argument("--out", type=Path)

    pl = sub.add_parser("ls", help="list a DOS 2 / standard BiboDOS directory")
    pl.add_argument("device", nargs="?")
    pl.add_argument("--mock", action="store_true", help="use the captured BiboDOS example")
    pl.add_argument("--timeout", type=float, default=60.0)
    pl.add_argument("--no-reset", action="store_true")
    pl.add_argument("--verbose", action="store_true")

    pg = sub.add_parser("get", help="copy a DOS 2 / standard BiboDOS file to Linux")
    pg.add_argument("device")
    pg.add_argument("name", help="Atari filename, e.g. BDOS.SYS")
    pg.add_argument("output", type=Path, help="new Linux output file (must not exist)")
    pg.add_argument("--timeout", type=float, default=60.0)
    pg.add_argument("--no-reset", action="store_true")
    pg.add_argument("--verbose", action="store_true")

    pi = sub.add_parser("info", help="read disk allocation information and file locks")
    pi.add_argument("device")
    pi.add_argument("--timeout", type=float, default=60.0)
    pi.add_argument("--no-reset", action="store_true")
    pi.add_argument("--verbose", action="store_true")

    pp = sub.add_parser("plan-put", help="read-only plan for creating a file; does NOT write the disk")
    pp.add_argument("device")
    pp.add_argument("source", type=Path)
    pp.add_argument("name", help="new Atari 8.3 filename")
    pp.add_argument("--timeout", type=float, default=60.0)
    pp.add_argument("--no-reset", action="store_true")
    pp.add_argument("--verbose", action="store_true")

    pw = sub.add_parser("put", help="create a new Atari file with verified writes (requires writer XEX)")
    pw.add_argument("device")
    pw.add_argument("source", type=Path)
    pw.add_argument("name")
    pw.add_argument("--journal", type=Path, required=True, help="new local recovery journal file")
    pw.add_argument("--timeout", type=float, default=60.0)
    pw.add_argument("--no-reset", action="store_true")
    pw.add_argument("--verbose", action="store_true")

    pr = sub.add_parser("rename", help="rename an unlocked Atari file (writer 05 required)")
    pr.add_argument("device")
    pr.add_argument("old_name")
    pr.add_argument("new_name")
    pr.add_argument("--journal", type=Path, required=True)
    pr.add_argument("--timeout", type=float, default=60.0)
    pr.add_argument("--no-reset", action="store_true")
    pr.add_argument("--verbose", action="store_true")
    pd = sub.add_parser("delete", help="delete an unlocked file and free its sectors (writer 05 required)")
    pd.add_argument("device")
    pd.add_argument("name")
    pd.add_argument("--journal", type=Path, required=True)
    pd.add_argument("--timeout", type=float, default=60.0)
    pd.add_argument("--no-reset", action="store_true")
    pd.add_argument("--verbose", action="store_true")
    lock_parsers = []
    for action in ('lock', 'unlock'):
        parser = sub.add_parser(action, help=f'{action} an Atari file (writer 05 required)')
        parser.add_argument('device')
        parser.add_argument('name')
        parser.add_argument('--journal', type=Path, required=True)
        parser.add_argument('--timeout', type=float, default=60.0)
        parser.add_argument('--no-reset', action='store_true')
        parser.add_argument('--verbose', action='store_true')
        lock_parsers.append(parser)
    for parser in (pw, pr, pd, *lock_parsers):
        parser.add_argument("--timing", action="store_true", help="show measured operation phases")

    for parser in (pm, ps, pl, pg, pi, pp, pw, pr, pd, *lock_parsers):
        parser.add_argument('--compression', choices=('off', 'rle', 'sampled'), default='off',
                            help='optional read-reply compression (default: off)')
        parser.add_argument("--drive", type=int, choices=range(1, 9), default=1,
                            help="Atari drive number (default: 1; use 2 for D2:)")

    a = p.parse_args()
    if a.mode == "ls" and bool(a.device) == a.mock:
        p.error("ls requires either a device or --mock")
    build_read_request(a.drive, 361 if a.mode in ("ls", "get", "info", "plan-put", "put", "rename", "delete", "lock", "unlock") else a.sector)
    use_mock = a.mode == "mock" or (a.mode == "ls" and a.mock)
    if a.mode == "get" and (a.output.exists() or a.output.is_symlink()):
        raise ValueError(f"output already exists: {a.output}; choose a new filename")
    if a.mode in ("plan-put", "put"):
        from dos2_write import normalize_name
        normalize_name(a.name)
        with a.source.open('rb') as source:
            payload = source.read(1011*125+1)
        if len(payload) > 1011*125:
            raise ValueError('source exceeds maximum single-density file-data capacity')
    transport: Transport
    if use_mock:
        transport = DirectoryMockTransport() if a.mode == "ls" else MockTransport()
    else:
        from joybridge_transport import JoybridgeTransport
        transport = JoybridgeTransport(a.device, timeout=a.timeout, reset=not a.no_reset, verbose=a.verbose,
                                       compression=a.compression)
        if a.no_reset:
            print("Bridge ready. Using the running Atari reader.", flush=True)
        else:
            binary = 'atari_write_sector' if a.mode in ('put', 'rename', 'delete', 'lock', 'unlock') else 'atari_read_sector'
            binary += '_rle' if a.compression != 'off' else ''
            print(f'Bridge ready. Start/restart build/{binary}.xex on Atari now.', flush=True)

    try:
        client = JoyMCClient(transport)
        if a.mode in ('lock', 'unlock'):
            from dos2_rename import set_locked
            from timings import Timings
            timing = Timings()
            try:
                set_locked(client, a.drive, a.name, a.mode == 'lock', a.journal, timing)
                print(f'{a.name.upper()}: {a.mode} verified')
            finally:
                if a.timing:
                    print(timing.report())
            return 0
        if a.mode == "delete":
            from dos2_delete import delete_file
            from timings import Timings
            timing = Timings()
            try:
                freed = delete_file(client, a.drive, a.name, a.journal, timing)
                print(f"Deleted {a.name.upper()}; {freed} sectors released; metadata readback verified")
            finally:
                if a.timing:
                    print(timing.report())
            return 0
        if a.mode == "rename":
            from dos2_rename import rename_file
            from timings import Timings
            timing = Timings()
            try:
                renamed = rename_file(client, a.drive, a.old_name, a.new_name, a.journal, timing)
                print(f"Renamed {a.old_name.upper()} to {renamed}; directory readback verified")
            finally:
                if a.timing:
                    print(timing.report())
            return 0
        if a.mode == "put":
            from dos2_write import create_file
            print("Auditing disk before creating the new file...", flush=True)
            from timings import Timings
            timing = Timings()
            try:
                create_file(client, a.drive, a.name, payload, a.journal,
                            lambda role, sector: print(f"Verified {role} sector {sector}", flush=True), timing=timing)
            finally:
                if a.timing:
                    print(timing.report())
            print(f"Created {a.name.upper()}: {len(payload)} bytes; full file readback verified")
            return 0
        if a.mode == "plan-put":
            from dos2_write import capture_and_plan
            print("Checking allocation and existing file chains; disk stays read-only.", flush=True)
            print(capture_and_plan(client, a.drive, a.name, payload).summary(a.drive))
            return 0
        if a.mode == "info":
            from disk_info import report
            print(report(client, a.drive))
            return 0
        if a.mode == "ls":
            from dos2 import read_directory, format_directory
            print(format_directory(read_directory(client, a.drive), a.drive))
            return 0
        if a.mode == "get":
            from dos2 import read_file
            def progress(done, total):
                if done == 1 or done % 8 == 0 or done == total:
                    print(f"Reading {a.name}: {done}/{total} sectors", flush=True)
            data = read_file(client, a.drive, a.name, progress=progress)
            # Do not create any output until all remote data has been validated.
            # Exclusive creation also prevents overwriting a file created meanwhile.
            with a.output.open("xb") as output:
                output.write(data)
            print(f"D{a.drive}: {a.name}: {len(data)} bytes; wrote {a.output}")
            return 0
        data = client.read_sector(a.drive, a.sector)
    finally:
        if not use_mock:
            transport.close()
    print(f"D{a.drive}: sector {a.sector}: {len(data)} bytes")
    print(hexdump(data))
    if a.out:
        a.out.write_bytes(data)
        print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)

#!/usr/bin/env python3
"""Whole-disk ATR backup, comparison, restore and 1050 formatting.

Uses a separate exclusive device session; never operates inside a live mount.
"""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import signal
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / 'core'))
from joymc_read import JoyMCClient


from allocation_map import data_sectors, updated_maps

COUNTS = {'sd': 720, 'ed': 1040}


def encode_atr(payload):
    if len(payload) not in (720*128, 1040*128):
        raise ValueError('1050 images require 720 or 1040 sectors of 128 bytes')
    header = bytearray(16)
    header[:2] = b'\x96\x02'
    paragraphs = len(payload) // 16
    header[2:4] = (paragraphs & 65535).to_bytes(2, 'little')
    header[4:6] = (128).to_bytes(2, 'little')
    header[6:8] = (paragraphs >> 16).to_bytes(2, 'little')
    return bytes(header) + payload


def decode_atr(image):
    if len(image) < 16 or image[:2] != b'\x96\x02':
        raise ValueError('invalid ATR header')
    if int.from_bytes(image[4:6], 'little') != 128:
        raise ValueError('standard 1050 requires 128-byte sectors; DD is unsupported')
    length = (int.from_bytes(image[2:4], 'little') | int.from_bytes(image[6:8], 'little') << 16) * 16
    if length not in (720*128, 1040*128) or len(image) != length+16:
        raise ValueError('ATR size must be exactly 720 or 1040 sectors; truncated/extended image rejected')
    return ('sd' if length == 720*128 else 'ed'), image[16:]


def blank_payload(density):
    """Empty, nonbootable DOS 2.0 SD / DOS 2.5 ED filesystem."""
    sectors = {n: bytes(128) for n in range(1, COUNTS[density]+1)}
    vtoc = bytearray(128)
    vtoc[0] = 2
    vtoc[1:3] = (707 if density == 'sd' else 1010).to_bytes(2, 'little')
    sectors[360] = bytes(vtoc)
    sectors.update(updated_maps(sectors, data_sectors(vtoc)))
    return b''.join(sectors.values())


class OperationLog:
    def __init__(self, path, **details):
        self.file = Path(path).open('x', encoding='utf8')
        self.event('started', **details)

    def event(self, event, **details):
        self.file.write(json.dumps(dict(event=event, time=time.time(), **details)) + '\n')
        self.file.flush()
        os.fsync(self.file.fileno())

    def close(self):
        self.file.close()


def noop(*args, **kwargs):
    pass


def check_cancel(cancel):
    if cancel():
        raise InterruptedError('operation cancelled at a completed sector-block boundary')


def check_density(client, drive, density):
    status = client.read_drive_status(drive)
    if len(status) != 4:
        raise RuntimeError('invalid drive status')
    if status[0] & 0x20 or bool(status[0] & 0x80) != (density == 'ed'):
        raise ValueError('inserted disk density differs from selected image geometry')


def read_image(client, drive, density, *, cancel=lambda: False, progress=noop, event=noop):
    check_density(client, drive, density)
    payload = bytearray()
    total = COUNTS[density]
    for start in range(1, total+1, 8):
        check_cancel(cancel)
        count = min(8, total-start+1)
        try:
            data = client.read_sector_range(drive, start, count)
            if len(data) != count*128:
                raise RuntimeError('short sector block')
        except Exception as exc:
            event('read-failed', sector=start, count=count, error=str(exc))
            raise
        payload.extend(data)
        progress('read', start+count-1, total)
    return bytes(payload)


def verify_image(client, drive, payload, *, cancel=lambda: False, progress=noop, event=noop):
    if len(payload) not in (720*128, 1040*128):
        raise ValueError('invalid comparison image size')
    check_density(client, drive, 'sd' if len(payload) == 720*128 else 'ed')
    total = len(payload)//128
    for start in range(1, total+1, 8):
        check_cancel(cancel)
        count = min(8, total-start+1)
        actual = client.read_sector_range(drive, start, count)
        expected = payload[(start-1)*128:(start-1+count)*128]
        if actual != expected:
            event('verify-failed', sector=start, count=count)
            raise RuntimeError(f'D{drive}: comparison failed at sector block {start}..{start+count-1}')
        progress('verify', start+count-1, total)


def quick_format(client, drive, density, *, cancel=lambda: False, progress=noop, event=noop):
    """Initialize an already physically formatted disk; preserve data sectors."""
    if density not in COUNTS:
        raise ValueError('invalid density')
    client.check_image_writer(drive)
    status = client.read_drive_status(drive)
    if len(status) != 4 or status[0] & 8:
        raise RuntimeError('disk is write protected or status is invalid')
    if bool(status[0] & 0x80) != (density == 'ed') or status[0] & 0x20:
        raise ValueError('Quick-Format requires an already formatted disk of matching density')
    payload = blank_payload(density)
    # Clear stale boot code as well as VTOC and directory. Publish VTOC last.
    groups = [(1, 3), (361, 8)]
    if density == 'ed': groups.append((1024, 1))
    groups.append((360, 1))
    total = sum(count for _, count in groups)
    done = 0
    for start, count in groups:
        check_cancel(cancel)
        expected = payload[(start-1)*128:(start-1+count)*128]
        event('quick-write-start', sector=start, count=count)
        client.write_raw_sectors_verified(drive, start,
            [expected[n:n+128] for n in range(0, len(expected), 128)])
        if client.read_sector_range(drive, start, count) != expected:
            raise RuntimeError(f'Quick-Format comparison failed at sector block {start}')
        event('quick-write-verified', sector=start, count=count)
        done += count
        progress('quick-format', done, total)


def write_image(client, drive, density, payload, *, format_first=False, readback=True,
                cancel=lambda: False, progress=noop, event=noop):
    if density not in COUNTS or len(payload) != COUNTS[density]*128:
        raise ValueError('invalid image geometry')
    client.check_image_writer(drive)
    status = client.read_drive_status(drive)
    if len(status) != 4 or status[0] & 8:
        raise RuntimeError('disk is write protected or status is invalid')
    check_cancel(cancel)
    if format_first:
        event('format-start', density=density)
        client.format_disk(drive, density)
        event('format-complete')
    elif bool(status[0] & 0x80) != (density == 'ed') or status[0] & 0x20:
        raise ValueError('inserted disk density differs from ATR; select --format first')
    event('readback-policy', enabled=readback)
    total = COUNTS[density]
    for start in range(1, total+1, 8):
        check_cancel(cancel)
        count = min(8, total-start+1)
        blocks = [payload[(n-1)*128:n*128] for n in range(start, start+count)]
        event('write-start', sector=start, count=count)
        if readback:client.write_raw_sectors_verified(drive, start, blocks)
        else:client.write_raw_sectors(drive, start, blocks)
        event('write-verified' if readback else 'write-complete', sector=start, count=count)
        progress('write', start+count-1, total)
    if readback:verify_image(client, drive, payload, cancel=cancel, progress=progress, event=event)


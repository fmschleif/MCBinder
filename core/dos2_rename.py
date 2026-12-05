"""Verified one-sector filename and lock changes for the currently supported flat DOS 2 layout."""
import json
import os
from pathlib import Path
from dos2 import parse_directory
from dos2_write import write_and_verify, normalize_name, data_sectors
from timings import Timings


def rename_file(client, drive, old_name, new_name, journal_path, timing=None, *, mount_metadata=None, directory_start=361):
    return change_metadata(client, drive, old_name, journal_path, timing, new_name=new_name, mount_metadata=mount_metadata, directory_start=directory_start)


def set_locked(client, drive, name, locked, journal_path, timing=None, *, mount_metadata=None, directory_start=361):
    return change_metadata(client, drive, name, journal_path, timing, locked=locked, mount_metadata=mount_metadata, directory_start=directory_start)


def change_metadata(client, drive, old_name, journal_path, timing=None, *, new_name=None, locked=None, mount_metadata=None, directory_start=361):
    old_name = normalize_name(old_name)
    operation = 'rename' if new_name is not None else ('lock' if locked else 'unlock')
    if new_name is not None:
        new_name = normalize_name(new_name)
    timing = timing or Timings()
    path = Path(journal_path)
    if path.exists() or path.is_symlink():
        raise ValueError('journal already exists; choose a new journal filename')
    vtoc = (timing.call('metadata reads', client.read_sector, drive, 360)
            if mount_metadata is None else mount_metadata[360])
    data_sectors(vtoc)
    directory = (timing.call('metadata reads', client.read_sectors, drive, directory_start)
                 if mount_metadata is None else b''.join(mount_metadata[n] for n in range(directory_start, directory_start+8)))
    entries = parse_directory(directory)
    if any(e.flags not in (0x42, 0x62, 0x46, 0x66, 0x10, 0x30, 0x03, 0x23) for e in entries):
        raise ValueError('unsupported directory entry flags')
    ended = False
    for offset in range(0, 1024, 16):
        flag = directory[offset]
        if flag == 0:
            ended = True
        elif ended and not flag & 0x80:
            raise ValueError('occupied entry after directory end marker')
    names = [e.name.upper() for e in entries]
    if len(names) != len(set(names)):
        raise ValueError('duplicate names in directory')
    if old_name not in names:
        raise ValueError(f'{old_name}: file not found')
    entry = entries[names.index(old_name)]
    if new_name is not None and entry.locked:
        raise ValueError(f'{old_name} is locked')
    if new_name in names:
        raise ValueError(f'{new_name} already exists')
    sector = directory_start + entry.slot//8
    before = directory[(sector-directory_start)*128:(sector-directory_start+1)*128]
    updated = bytearray(before)
    if new_name is not None:
        base, _, extension = new_name.partition('.')
        start = entry.slot%8*16+5
        updated[start:start+11] = (base.ljust(8)+extension.ljust(3)).encode('ascii')
    else:
        start = entry.slot%8*16
        updated[start] = (updated[start] | 0x20) if locked else (updated[start] & ~0x20)
    after = bytes(updated)
    with path.open('x', encoding='utf8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n'); journal.flush(); os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, operation=operation, directory_start=directory_start, drive=drive,
                    old_name=old_name, new_name=new_name, locked=locked,
                    changes=[dict(sector=sector, role='directory', before=before.hex(), after=after.hex())]))
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        attempted = False
        try:
            # Exclusive disk use is required. Validate the exact sector being
            # replaced; rename/lock never modify the VTOC or other sectors.
            if timing.call('metadata checks', client.read_sector, drive, sector) != before:
                raise ValueError('disk metadata changed; operation cancelled')
            if after == before:
                record(dict(event='complete', unchanged=True, timings=dict(timing.seconds)))
                return old_name
            record(dict(event='write-start', sector=sector))
            attempted = True
            write_and_verify(client, drive, sector, after, timing)
            record(dict(event='verified', sector=sector))
            record(dict(event='complete', timings=dict(timing.seconds)))
        except BaseException as exc:
            try:
                record(dict(event='failed', write_attempted=attempted, error=str(exc)))
            except OSError:
                pass
            raise RuntimeError(f'{operation.capitalize()} failed; write attempted={attempted}. '
                               f'No automatic retry/rollback. Preserve {path}: {exc}') from exc
    return new_name or old_name

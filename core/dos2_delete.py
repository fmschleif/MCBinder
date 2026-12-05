"""Audited, journaled delete for the flat DOS 2/MyDOS SD layouts."""
import errno
import json
import os
from pathlib import Path
from dos2 import parse_directory
from dos2_write import write_and_verify, capture_snapshot, audit_snapshot, normalize_name
from timings import Timings


def delete_file(client, drive, name, journal_path, timing=None, *, verified_snapshot=None, is_directory=False, directory_start=361):
    name = normalize_name(name)
    path = Path(journal_path)
    if path.exists() or path.is_symlink():
        raise ValueError('journal already exists; choose a new journal filename')
    timing = timing or Timings()
    sectors = (timing.call('audit reads', capture_snapshot, client, drive, metadata_only=True)
               if verified_snapshot is None else dict(verified_snapshot))
    from allocation_map import enhanced
    if enhanced(sectors[360]):
        from ed_transactions import delete
        return delete(client, drive, name, journal_path, sectors, timing, directory_start)
    entries, free, _ = audit_snapshot(sectors, directory_start)
    matches = [e for e in entries if e.name.upper() == name]
    if not matches:
        raise ValueError(f'{name}: file not found')
    entry = matches[0]
    if entry.directory != is_directory:
        raise ValueError('delete operation does not match entry type')
    if is_directory and parse_directory(b''.join(sectors[n] for n in range(entry.first_sector, entry.first_sector+8))):
        raise OSError(errno.ENOTEMPTY, 'directory is not empty')
    if entry.locked:
        raise ValueError(f'{name} is locked')
    released = list(range(entry.first_sector, entry.first_sector+8)) if is_directory else []
    sector = 0 if is_directory else entry.first_sector
    while sector:
        released.append(sector)
        data = sectors[sector]  # audited above, including owner/count/cycles
        sector = ((data[125] & 3) << 8) | data[126]
    directory_sector = directory_start + entry.slot//8
    directory = bytearray(sectors[directory_sector])
    directory[entry.slot%8*16] = 0x80  # deleted, not an unused/end marker
    vtoc = bytearray(sectors[360])
    for sector in released:
        vtoc[10+sector//8] |= 0x80 >> (sector%8)
    vtoc[3:5] = (len(free)+len(released)).to_bytes(2, 'little')
    changes = [(directory_sector, 'directory', bytes(directory)), (360, 'allocation', bytes(vtoc))]
    with path.open('x', encoding='utf8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n')
            journal.flush()
            os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, directory_start=directory_start, operation='rmdir' if is_directory else 'delete', drive=drive, name=name,
                    released_sectors=released, mount_snapshot_reused=verified_snapshot is not None,
                    changes=[dict(sector=n, role=role, before=sectors[n].hex(), after=data.hex()) for n, role, data in changes]))
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        attempted = False
        try:
            expected_directory = b''.join(sectors[n] for n in range(directory_start, directory_start+8))
            if verified_snapshot is None and (timing.call('metadata checks', client.read_sector, drive, 360) != sectors[360] or timing.call('metadata checks', client.read_sectors, drive, directory_start) != expected_directory):
                raise ValueError('disk metadata changed; delete cancelled')
            for sector, role, data in changes:
                if role == 'allocation':
                    # Never release blocks unless deletion is still visible and
                    # allocation is still the state we audited.
                    offset = (directory_sector-directory_start)*128
                    expected_directory = expected_directory[:offset]+bytes(directory)+expected_directory[offset+128:]
                    directory_matches = (True  # Previous write's readback already verified this directory sector.
                                         if verified_snapshot is not None else timing.call('metadata checks', client.read_sectors, drive, directory_start) == expected_directory)
                    if not directory_matches or timing.call('metadata checks', client.read_sector, drive, 360) != sectors[360]:
                        raise ValueError('metadata changed after marking file deleted')
                record(dict(event='write-start', sector=sector, role=role))
                attempted = True
                write_and_verify(client, drive, sector, data, timing)
                record(dict(event='verified', sector=sector, role=role))
            record(dict(event='complete', timings=dict(timing.seconds)))
        except BaseException as exc:
            try:
                record(dict(event='failed', write_attempted=attempted, error=str(exc)))
            except OSError:
                pass
            raise RuntimeError(f'Delete interrupted; disk may be partially updated. '
                               f'No automatic retry/rollback. Preserve {path}: {exc}') from exc
    return len(released)


def remove_directory(client, drive, name, journal_path, *, verified_snapshot, directory_start=361):
    return delete_file(client, drive, name, journal_path,
                       verified_snapshot=verified_snapshot, is_directory=True, directory_start=directory_start)

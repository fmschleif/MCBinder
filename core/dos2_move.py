"""Journaled rename over an existing file, retaining source directory ownership."""
import json
import os
from pathlib import Path
from dos2_write import audit_snapshot, normalize_name, write_and_verify
from timings import Timings


def rename_overwrite(client, drive, name, target, journal_path, *, verified_snapshot, directory_start=361):
    from allocation_map import enhanced
    if enhanced(verified_snapshot[360]):
        from ed_transactions import rename_replace
        return rename_replace(client, drive, name, target, journal_path, verified_snapshot, directory_start)
    name, target = normalize_name(name), normalize_name(target)
    sectors = dict(verified_snapshot)
    entries, free, _ = audit_snapshot(sectors, directory_start)
    by_name = {e.name.upper(): e for e in entries}
    source, dest = by_name[name], by_name[target]
    if source.directory or dest.directory:
        raise IsADirectoryError('directory replacement is unsupported')
    if source.locked or dest.locked:
        raise ValueError('source or target is locked')
    if source.slot == dest.slot:
        return
    released = []
    n = dest.first_sector
    while n:
        released.append(n)
        data = sectors[n]
        n = ((data[125] & 3) << 8) | data[126]
    ds, ss = directory_start + dest.slot//8, directory_start + source.slot//8
    images = {n: bytearray(sectors[n]) for n in (ds, ss)}
    images[ds][dest.slot%8*16] = 0x80
    base, _, ext = target.partition('.')
    offset = source.slot%8*16+5
    images[ss][offset:offset+11] = (base.ljust(8)+ext.ljust(3)).encode('ascii')
    # When slots share a sector, publish the entire change in one verified write.
    changes = [(ds, 'directory', bytes(images[ds]))]
    if ss != ds:
        changes.append((ss, 'directory', bytes(images[ss])))
    vtoc = bytearray(sectors[360])
    for n in released:
        vtoc[10+n//8] |= 0x80 >> (n%8)
    vtoc[3:5] = (len(free)+len(released)).to_bytes(2, 'little')
    changes.append((360, 'allocation', bytes(vtoc)))
    timing = Timings()
    path = Path(journal_path)
    with path.open('x', encoding='utf8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n')
            journal.flush()
            os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, directory_start=directory_start, operation='rename-replace', drive=drive,
                    name=name, new_name=target, released_sectors=released,
                    changes=[dict(sector=n, role=role, before=sectors[n].hex(), after=data.hex()) for n, role, data in changes]))
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
        try:
            for n in {360, ds, ss}:
                if client.read_sector(drive, n) != sectors[n]:
                    raise ValueError('metadata changed before rename replacement')
            for n, role, data in changes:
                if role == 'allocation' and client.read_sector(drive, 360) != sectors[360]:
                    raise ValueError('allocation changed before releasing replaced file')
                record(dict(event='write-start', sector=n, role=role))
                write_and_verify(client, drive, n, data, timing)
                record(dict(event='verified', sector=n, role=role))
            record(dict(event='complete', timings=dict(timing.seconds)))
        except BaseException as exc:
            record(dict(event='failed', error=str(exc)))
            raise RuntimeError(f'Rename replacement interrupted; preserve {path}: {exc}') from exc

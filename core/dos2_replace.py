"""Replace an existing file using a fresh chain; keep old data until publication."""
import errno
import hashlib
import json
import os
from pathlib import Path

from dos2 import parse_directory, read_entry_file
from dos2_write import PlanningSpaceError, audit_snapshot, normalize_name, plan_create, write_and_verify, read_preimages, write_data_runs, final_entry_readback
from timings import Timings
from cancellation import CopyCancelled, checkpoint


class ReplacementSpaceError(PlanningSpaceError):
    def __init__(self):
        super().__init__('replacement needs free space for the complete new file')


def plan_replace(sectors, name, payload, directory_start=361):
    name = normalize_name(name)
    entries, free, _ = audit_snapshot(sectors, directory_start)
    entry = next((e for e in entries if e.name.upper() == name), None)
    if entry is None:
        raise ValueError('replacement target missing')
    if entry.directory:
        raise IsADirectoryError(name)
    if entry.locked:
        raise PermissionError(errno.EACCES, 'file is locked')
    if max(1, (len(payload)+124)//125) > len(free):
        raise ReplacementSpaceError()
    old = []
    sector = entry.first_sector
    while sector:
        old.append(sector)
        block = sectors[sector]
        sector = ((block[125] & 3) << 8) | block[126]
    # Build the final image locally with the same validated create planner.
    virtual = dict(sectors)
    vtoc = bytearray(sectors[360])
    for sector in old:
        vtoc[10+sector//8] |= 0x80 >> (sector%8)
    vtoc[3:5] = (len(free)+len(old)).to_bytes(2, 'little')
    virtual[360] = bytes(vtoc)
    ds = directory_start + entry.slot//8
    directory = bytearray(sectors[ds])
    directory[entry.slot%8*16] = 0x80
    virtual[ds] = bytes(directory)
    plan = plan_create(virtual, name, payload, reserved_sectors=set(old), target_slot=entry.slot, directory_start=directory_start)
    reserved = bytearray(sectors[360])
    for sector in plan.allocated:
        reserved[10+sector//8] &= ~(0x80 >> (sector%8))
    reserved[3:5] = (len(free)-len(plan.allocated)).to_bytes(2, 'little')
    return plan, bytes(reserved), tuple(old)


def replace_file(client, drive, name, payload, journal_path, *, verified_snapshot, directory_start=361):
    from allocation_map import enhanced
    if enhanced(verified_snapshot[360]):
        from ed_transactions import replace
        return replace(client, drive, name, bytes(payload), journal_path, verified_snapshot, directory_start)
    payload = bytes(payload)
    plan, reserved, old = plan_replace(verified_snapshot, name, payload, directory_start)
    changes = [(c.sector, c.role, c.data) for c in plan.changes if c.role == 'data']
    directory = plan.changes[-1]
    final_vtoc = plan.changes[-2].data
    changes += [(360, 'reserve-new-chain', reserved),
                (directory.sector, 'publish-replacement', directory.data),
                (360, 'release-old-chain', final_vtoc)]
    timing = Timings()
    originals = read_preimages(client, drive, changes, verified_snapshot, timing)
    path = Path(journal_path)
    with path.open('x', encoding='utf8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n')
            journal.flush()
            os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, directory_start=directory_start, operation='replace', drive=drive,
                    name=plan.name, size=len(payload), old_sectors=old,
                    new_sectors=plan.allocated, source_sha256=hashlib.sha256(payload).hexdigest(),
                    changes=[dict(sector=n, role=role, before=(reserved if role == 'release-old-chain' else originals[n]).hex(), after=data.hex())
                             for n, role, data in changes]))
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)
        try:
            write_data_runs(client, drive, changes, record, timing)
            checkpoint(client)
            for sector, role, data in changes:
                if role == 'data': continue
                if role == 'reserve-new-chain':
                    if client.read_sector(drive, 360) != originals[360] or client.read_sector(drive, directory.sector) != originals[directory.sector]:
                        raise ValueError('metadata changed before replacement allocation')
                if role == 'publish-replacement':
                    if client.read_sector(drive, directory.sector) != originals[directory.sector]:
                        raise ValueError('directory changed before replacement publication')
                if role == 'release-old-chain':
                    updated = dict(verified_snapshot)
                    updated[directory.sector] = directory.data
                    entries = parse_directory(b''.join(updated[n] for n in range(directory_start, directory_start+8)))
                    entry = next(e for e in entries if e.slot == plan.slot)
                    if timing.call('final file verification', final_entry_readback, client, drive, entry,
                                   {n: data for n, role, data in changes if role == 'data'}) != payload:
                        raise RuntimeError('replacement file readback differs from source')
                    if client.read_sector(drive, 360) != reserved:
                        raise ValueError('allocation changed before releasing old chain')
                record(dict(event='write-start', sector=sector, role=role))
                write_and_verify(client, drive, sector, data, timing)
                record(dict(event='verified', sector=sector, role=role))
            record(dict(event='complete', timings=dict(timing.seconds)))
        except CopyCancelled:
            record(dict(event='cancelled', metadata_unchanged=True))
            raise
        except BaseException as exc:
            record(dict(event='failed', error=str(exc)))
            raise RuntimeError(f'Replacement interrupted; preserve journal {path}: {exc}') from exc
    return plan

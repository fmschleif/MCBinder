"""DOS 2.5 transactions with both VTOCs journaled and verified.

Reserve a replacement's new chain in both maps before publication; only then
release its old chain. No automatic retry/rollback after an uncertain write.
"""
import errno
import json
import os
from pathlib import Path

from allocation_map import allocation_sectors, updated_maps
from dos2 import parse_directory
from dos2_write import (audit_snapshot, normalize_name, plan_create, read_preimages,
                       write_data_runs, write_and_verify, final_entry_readback,
                       PlanningSpaceError)
from cancellation import CopyCancelled, checkpoint
from timings import Timings


def chain(sectors, entry):
    result = []
    sector = entry.first_sector
    while sector:
        result.append(sector)
        data = sectors[sector]
        sector = ((data[125] & 3) << 8) | data[126]
    return result


def maps_changes(images, role):
    # The redundant copy is updated first. A failure between these writes
    # leaves an explicit journal and the mount stops; never hide disagreement.
    return [(n, role, images[n]) for n in (1024, 360)]


def commit(client, drive, changes, snapshot, path, operation, name, *,
           verify=None, before_release=None, progress=None, timing=None):
    timing = timing or Timings()
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise ValueError('journal already exists')
    originals = read_preimages(client, drive, changes, snapshot, timing)
    metadata = {n: snapshot[n] for n in (*allocation_sectors(snapshot[360]), *range(361, 369))}

    def check_metadata():
        for n in (360, 1024):
            if client.read_sector(drive, n) != metadata[n]:
                raise ValueError('allocation changed before ED commit')
        if client.read_sectors(drive, 361) != b''.join(metadata[n] for n in range(361, 369)):
            raise ValueError('directory changed before ED commit')

    check_metadata()
    expected = dict(originals)
    records = []
    for n, role, data in changes:
        records.append(dict(sector=n, role=role, before=expected[n].hex(), after=data.hex()))
        expected[n] = data
    with path.open('x', encoding='utf8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n')
            journal.flush()
            os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, operation=operation, drive=drive, name=name,
                    changes=records, allocation_layout='DOS 2.5 ED'))
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            write_data_runs(client, drive, changes, record, timing, progress)
            checkpoint(client)
            check_metadata()
            expected = dict(originals)
            checked_replacement = False
            for n, role, data in changes:
                if role == 'data':
                    expected[n] = data
                    continue
                if role == 'release-old-chain' and not checked_replacement:
                    before_release()
                    checked_replacement = True
                if client.read_sector(drive, n) != expected[n]:
                    raise ValueError(f'metadata changed before ED step {role}')
                record(dict(event='write-start', sector=n, role=role))
                write_and_verify(client, drive, n, data, timing)
                expected[n] = data
                record(dict(event='verified', sector=n, role=role))
                if progress:
                    progress(role, n)
            if verify:
                verify()
            record(dict(event='complete', timings=dict(timing.seconds)))
        except CopyCancelled:
            record(dict(event='cancelled', metadata_unchanged=True))
            raise
        except BaseException as exc:
            record(dict(event='failed', error=str(exc)))
            raise RuntimeError(f'ED {operation} interrupted; preserve journal {path}: {exc}') from exc


def verify_plan(client, drive, plan, payload, snapshot):
    final = dict(snapshot)
    final.update({c.sector: c.data for c in plan.changes})
    entry = next(e for e in parse_directory(b''.join(final[n] for n in range(361, 369))) if e.slot == plan.slot)
    actual = final_entry_readback(client, drive, entry,
                                 {c.sector: c.data for c in plan.changes if c.role == 'data'})
    if actual != payload:
        raise RuntimeError('ED final file readback differs from source')


def commit_create(client, drive, plan, payload, path, progress=None, timing=None):
    snapshot = dict(plan.metadata)
    changes = [(c.sector, c.role, c.data) for c in plan.changes if c.role == 'data']
    images = {c.sector: c.data for c in plan.changes if c.role == 'allocation'}
    changes += maps_changes(images, 'allocation')
    directory = plan.changes[-1]
    changes.append((directory.sector, 'directory', directory.data))
    commit(client, drive, changes, snapshot, path, 'create', plan.name,
           verify=lambda: verify_plan(client, drive, plan, payload, snapshot), progress=progress, timing=timing)
    return plan


def delete(client, drive, name, path, sectors, timing=None, directory_start=361):
    entries, free, _ = audit_snapshot(sectors, directory_start)
    entry = next((e for e in entries if e.name.upper() == normalize_name(name)), None)
    if entry is None:
        raise ValueError('delete target missing')
    if entry.directory or entry.locked:
        raise PermissionError(errno.EACCES, 'delete target is not an unlocked file')
    released = chain(sectors, entry)
    n = directory_start + entry.slot//8
    raw = bytearray(sectors[n])
    raw[entry.slot%8*16] = 0x80
    changes = [(n, 'directory', bytes(raw))]
    changes += maps_changes(updated_maps(sectors, free | set(released)), 'allocation')
    commit(client, drive, changes, sectors, path, 'delete', name, timing=timing)
    return len(released)


def replace(client, drive, name, payload, path, sectors, directory_start=361):
    entries, free, _ = audit_snapshot(sectors, directory_start)
    entry = next((e for e in entries if e.name.upper() == normalize_name(name)), None)
    if entry is None:
        raise ValueError('replacement target missing')
    if entry.directory or entry.locked:
        raise PermissionError(errno.EACCES, 'replacement target is not an unlocked file')
    if max(1, (len(payload)+124)//125) > len(free):
        raise PlanningSpaceError('replacement needs free space for the complete new file')
    old = set(chain(sectors, entry))
    virtual = dict(sectors)
    virtual.update(updated_maps(sectors, free | old))
    n = directory_start + entry.slot//8
    raw = bytearray(sectors[n]); raw[entry.slot%8*16] = 0x80
    virtual[n] = bytes(raw)
    plan = plan_create(virtual, name, payload, reserved_sectors=old, target_slot=entry.slot, directory_start=directory_start)
    changes = [(c.sector, c.role, c.data) for c in plan.changes if c.role == 'data']
    changes += maps_changes(updated_maps(sectors, free-set(plan.allocated)), 'reserve-new-chain')
    directory = plan.changes[-1]
    changes.append((directory.sector, 'publish-replacement', directory.data))
    changes += maps_changes({c.sector: c.data for c in plan.changes if c.role == 'allocation'}, 'release-old-chain')
    commit(client, drive, changes, sectors, path, 'replace', name,
           before_release=lambda: verify_plan(client, drive, plan, payload, sectors))
    return plan


def rename_replace(client, drive, name, target, path, sectors, directory_start=361):
    entries, free, _ = audit_snapshot(sectors, directory_start)
    by_name = {e.name.upper(): e for e in entries}
    source, dest = by_name[normalize_name(name)], by_name[normalize_name(target)]
    if source.locked or dest.locked or source.directory or dest.directory:
        raise PermissionError(errno.EACCES, 'rename targets must be unlocked files')
    if source.slot == dest.slot:
        return
    ds, ss = directory_start+dest.slot//8, directory_start+source.slot//8
    images = {n: bytearray(sectors[n]) for n in (ds, ss)}
    images[ds][dest.slot%8*16] = 0x80
    base, _, ext = normalize_name(target).partition('.')
    offset = source.slot%8*16+5
    images[ss][offset:offset+11] = (base.ljust(8)+ext.ljust(3)).encode('ascii')
    changes = [(n, 'directory', bytes(images[n])) for n in dict.fromkeys((ds, ss))]
    changes += maps_changes(updated_maps(sectors, free | set(chain(sectors, dest))), 'allocation')
    commit(client, drive, changes, sectors, path, 'rename-replace', name)

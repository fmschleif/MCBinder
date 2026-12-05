"""Audited DOS 2/MyDOS SD creation plans and journaled write transactions."""
from cancellation import CopyCancelled, checkpoint
from dataclasses import dataclass
import hashlib
import errno
import re

from dos2 import parse_directory, read_entry_file
from allocation_map import data_sectors, free_sectors, updated_maps, enhanced, allocation_sectors, read_extra

DATA_SECTORS = set(range(4, 360)) | set(range(369, 720))


class PlanningSpaceError(OSError):
    """A capacity refusal before any disk write; the mount can remain usable."""
    def __init__(self, message):
        super().__init__(errno.ENOSPC, message)


@dataclass(frozen=True)
class SectorChange:
    sector: int
    role: str
    data: bytes


@dataclass(frozen=True)
class CreatePlan:
    name: str
    size: int
    slot: int
    allocated: tuple
    free_before: int
    free_after: int
    snapshot_sha256: str
    changes: tuple
    metadata: tuple

    def summary(self, drive):
        sectors = ', '.join(str(n) for n in self.allocated)
        return '\n'.join([
            f'D{drive}: CREATE PLAN ONLY — disk is unchanged',
            f'File: {self.name}, {self.size} bytes, directory slot {self.slot}',
            f'Data sectors ({len(self.allocated)}): {sectors}',
            f'Free sectors: {self.free_before} -> {self.free_after}',
            f'Proposed sector updates: {len(self.changes)} (data, VTOC, directory)',
            f'Input snapshot SHA-256: {self.snapshot_sha256}',
            'All existing file chains and the allocation map were checked.',
            'This command did not write the disk; this is not a saved/replayable transaction.',
        ])


def normalize_name(name):
    normalized = name.upper()
    if not re.fullmatch(r'[A-Z][A-Z0-9_@]{0,7}(?:\.[A-Z0-9_@]{1,3})?', normalized):
        raise ValueError('new name must be DOS 8.3: letters/digits/_/@, starting with a letter')
    return normalized


class Snapshot:
    def __init__(self, sectors, allowed=None):
        self.allowed = DATA_SECTORS if allowed is None else allowed
        self.sectors = sectors
        self.claimed = set()

    def read_chain(self, drive, sector):
        if sector not in self.allowed:
            raise ValueError(f'existing file uses unsupported/reserved sector {sector}')
        if sector in self.claimed:
            raise ValueError(f'existing chains share or repeat sector {sector}')
        self.claimed.add(sector)
        if sector not in self.sectors:
            raise ValueError(f'missing existing data sector {sector}')
        return [self.sectors[sector]]


def directory_entries(sectors, start=361):
    raw = b''.join(sectors.get(n, b'') for n in range(start, start+8))
    if any(len(sectors.get(n, b'')) != 128 for n in range(start, start+8)):
        raise ValueError('missing/invalid directory sector')
    ended = False
    for offset in range(0, 1024, 16):
        flags = raw[offset]
        if not flags:
            ended = True
        elif ended and not flags & 0x80:
            raise ValueError('occupied directory entry follows an unused end marker')
    entries = parse_directory(raw, start)
    if any(e.flags not in (0x42, 0x62, 0x46, 0x66, 0x10, 0x30, 0x03, 0x23) for e in entries):
        raise ValueError('unsupported directory flags for single-density write planning')
    if len({e.name.upper() for e in entries}) != len(entries):
        raise ValueError('duplicate names in existing directory')
    return entries


def audit_snapshot(sectors, directory_start=361):
    vtoc = sectors.get(360, b'')
    allowed = data_sectors(vtoc)
    free = free_sectors(sectors)
    snapshot = Snapshot(sectors, allowed)
    directories = {361: directory_entries(sectors)}
    if not enhanced(vtoc) and any(e.flags in (0x03, 0x23) for e in directories[361]):
        raise ValueError('DOS 2.5 extended file flags require an ED allocation layout')
    pending = list(directories[361])
    for entry in pending:
        if entry.directory:
            if enhanced(vtoc):
                raise ValueError('directories in DOS 2.5 ED are unsupported')
            if entry.sectors != 8:
                raise ValueError('MyDOS directory must occupy eight contiguous sectors')
            for n in range(entry.first_sector, entry.first_sector+8):
                snapshot.read_chain(1, n)
            children = directory_entries(sectors, entry.first_sector)
            if any(e.flags in (0x03, 0x23) for e in children):
                raise ValueError('DOS 2.5 flags in a MyDOS directory')
            pending.extend(children)
            directories[entry.first_sector] = children
    for entries in directories.values():
        for entry in entries:
            if not entry.directory:
                read_entry_file(snapshot, 1, entry)
    if snapshot.claimed & free:
        raise ValueError('an existing file/directory sector is marked free')
    if snapshot.claimed != allowed - free:
        raise ValueError('allocated sectors are not accounted for by file chains/directories')
    if directory_start not in directories:
        raise ValueError('target directory is not a reachable MyDOS directory')
    return directories[directory_start], free, snapshot


def plan_create(sectors, name, payload, *, reserved_sectors=frozenset(), target_slot=None, is_directory=False, directory_start=361):
    """Validate a captured disk snapshot and build proposed 128-byte updates."""
    name = normalize_name(name)
    payload = bytes(payload)
    entries, free, snapshot = audit_snapshot(sectors, directory_start)
    vtoc = sectors[360]
    directory = b''.join(sectors[n] for n in range(directory_start, directory_start+8))
    if name in [e.name.upper() for e in entries]:
        raise ValueError(f'{name} already exists; overwrite is not supported')
    available_slots = [n for n in range(64) if directory[n*16] == 0 or directory[n*16] & 0x80]
    if not available_slots:
        raise PlanningSpaceError('directory is full (64 entries)')
    # DOS-style empty file still owns one terminating sector with zero used bytes.
    needed = 8 if is_directory else max(1, (len(payload)+124)//125)
    usable = free - reserved_sectors
    if needed > len(usable):
        raise PlanningSpaceError(f'disk full: need {needed} sectors, only {len(usable)} free')
    if is_directory:
        if int.from_bytes(vtoc[1:3], 'little') != 708:
            raise ValueError('mkdir requires the MyDOS 708-sector SD layout')
        allocated = next((tuple(range(n, n+8)) for n in sorted(usable)
                          if set(range(n, n+8)) <= usable), None)
        if allocated is None:
            raise PlanningSpaceError('directory requires eight consecutive free sectors')
    else:
        allocated = tuple(sorted(usable)[:needed])
    slot = available_slots[0] if target_slot is None else target_slot
    if slot not in available_slots:
        raise ValueError('requested directory slot is unavailable')
    changes = []
    for index, sector in enumerate(allocated):
        content = payload[index*125:(index+1)*125]
        nxt = allocated[index+1] if index+1 < needed else 0
        block = content.ljust(125, b'\0') + bytes([(slot << 2) | (nxt >> 8), nxt & 255, len(content)])
        changes.append(SectorChange(sector, 'data', bytes(128) if is_directory else block))
    for sector, data in updated_maps(sectors, free-set(allocated)).items():
        changes.append(SectorChange(sector, 'allocation', data))
    base, _, extension = name.partition('.')
    flags = 0x10 if is_directory else (0x03 if enhanced(vtoc) and max(allocated) >= 720 else 0x42)
    raw = bytes([flags]) + needed.to_bytes(2, 'little') + allocated[0].to_bytes(2, 'little')
    raw += base.ljust(8).encode('ascii') + extension.ljust(3).encode('ascii')
    directory_sector = directory_start + slot//8
    updated_directory = bytearray(sectors[directory_sector])
    offset = (slot%8)*16
    updated_directory[offset:offset+16] = raw
    changes.append(SectorChange(directory_sector, 'directory', bytes(updated_directory)))
    digest = hashlib.sha256()
    for sector in sorted({360, *range(directory_start, directory_start+8), *snapshot.claimed}):
        digest.update(sector.to_bytes(2, 'little') + sectors[sector])
    return CreatePlan(name, len(payload), slot, allocated, len(free), len(free)-needed,
                      digest.hexdigest(), tuple(changes), tuple((n, sectors[n]) for n in (*allocation_sectors(vtoc), *range(directory_start, directory_start+8))))


def capture_snapshot(client, drive, metadata_only=False, cached_chains=None, exclusive_mount=False):
    """Read existing chains using batches; never read free sectors or write anything."""
    sectors = {360: client.read_sector(drive, 360)}
    read_extra(client, drive, sectors)
    raw = client.read_sectors(drive, 361)
    if len(raw) != 1024:
        raise ValueError('invalid directory batch')
    sectors.update({361+i: raw[i*128:(i+1)*128] for i in range(8)})
    class Capture:
        def read_chain(self, selected_drive, start):
            if metadata_only:
                trailers = client.read_chain_metadata(selected_drive, start)
                if any(len(t) != 3 for t in trailers):
                    raise ValueError('invalid chain metadata length')
                blocks = [bytes(125)+t for t in trailers]
            else:
                blocks = client.read_chain(selected_drive, start)
            sector = start
            for block in blocks:
                if len(block) != 128:
                    raise ValueError('invalid file sector length')
                if sector in sectors and sectors[sector] != block:
                    raise ValueError('disk data changed while capturing the plan')
                sectors[sector] = block
                sector = ((block[125] & 3) << 8) | block[126]
            return blocks
    reused = 0
    fetched = False
    entries = parse_directory(raw)
    children_metadata = {}
    for entry in entries:
        if not entry.directory:
            continue
        if entry.sectors != 8 or not set(range(entry.first_sector, entry.first_sector+8)) <= data_sectors(sectors[360]):
            raise ValueError('invalid MyDOS directory extent')
        blocks = client.read_sectors(drive, entry.first_sector)
        if len(blocks) != 1024:
            raise ValueError('invalid MyDOS directory read')
        child_entries = parse_directory(blocks, entry.first_sector)
        for i in range(8):
            n, block = entry.first_sector+i, blocks[i*128:(i+1)*128]
            if n in sectors:
                raise ValueError('overlapping MyDOS directory')
            sectors[n] = block
        children_metadata[entry.first_sector] = blocks
        entries.extend(child_entries)
        fetched = True
    for entry in entries:
        if entry.directory:
            continue
        key = (entry.slot, entry.first_sector, entry.sectors)
        if entry.directory_start != 361:
            key = (entry.directory_start, *key)
        cached = cached_chains.get(key) if metadata_only and cached_chains is not None else None
        if cached is None:
            fetched = True
            read_entry_file(Capture(), drive, entry)
        else:
            read_entry_file(Snapshot(cached, data_sectors(sectors[360])), drive, entry)
            for sector, block in cached.items():
                if sector in sectors and sectors[sector] != block:
                    raise ValueError('conflicting cached chain sectors')
                sectors[sector] = block
            reused += 1
    for start, blocks in children_metadata.items():
        if client.read_sectors(drive, start) != blocks:
            raise ValueError('directory changed during allocation audit')
    if cached_chains is not None:
        import logging
        logging.info('AUDIT chains: reused %d validated file chains', reused)
    # Detect a metadata change while the existing file chains were read.
    if not exclusive_mount or fetched:
        if client.read_sector(drive, 360) != sectors[360] or client.read_sectors(drive, 361) != raw:
            raise ValueError('disk metadata changed while planning; retry with the disk idle')
    else:
        import logging
        logging.info('AUDIT metadata: single pass; all chains cached')
    for n in allocation_sectors(sectors[360]):
        if n != 360 and client.read_sector(drive, n) != sectors[n]:
            raise ValueError('extended allocation changed during audit')
    return sectors


def capture_and_plan(client, drive, name, payload, metadata_only=False):
    return plan_create(capture_snapshot(client, drive, metadata_only=metadata_only), name, payload)



def data_runs(changes):
    """Consecutive data images grouped into at most eight sectors."""
    run = []
    for sector, role, data in changes:
        if role != 'data': continue
        if run and (len(run) == 8 or sector != run[-1][0]+1):
            yield run
            run = []
        run.append((sector, role, data))
    if run: yield run


def read_preimages(client, drive, changes, snapshot, timing):
    originals = {n: snapshot[n] for n, role, _ in changes if role != 'data'}
    for run in data_runs(changes):
        checkpoint(client)
        ranged = getattr(client, 'read_sector_range', None)
        if 1 < len(run) < 8 and ranged is not None:
            raw = timing.call('preimage range reads', ranged, drive, run[0][0], len(run))
            if len(raw) != 128 * len(run): raise ValueError('invalid preimage range length')
            originals.update({n: raw[i*128:(i+1)*128] for i, (n, _, _) in enumerate(run)})
        elif len(run) == 8:
            raw = timing.call('preimage batch reads', client.read_sectors, drive, run[0][0])
            if len(raw) != 1024: raise ValueError('invalid preimage batch length')
            originals.update({n: raw[i*128:(i+1)*128] for i, (n, _, _) in enumerate(run)})
        else:
            for n, _, _ in run:
                checkpoint(client)
                originals[n] = timing.call('preimage reads', client.read_sector, drive, n)
    if any(len(data) != 128 for data in originals.values()):
        raise ValueError('invalid pre-write sector backup')
    return originals


def write_data_runs(client, drive, changes, record, timing, progress=None):
    from joymc_read import BatchWriteError
    batch = getattr(client, 'write_sectors_verified', None)
    for run in data_runs(changes):
        checkpoint(client)
        if batch is not None and len(run) > 1:
            record(dict(event='batch-start', role='data', sectors=[n for n, _, _ in run]))
            try:
                timing.call('data batch writes', batch, drive, run[0][0], [data for _, _, data in run])
            except BatchWriteError as exc:
                for n, role, _ in run[:exc.verified]:
                    record(dict(event='verified', role=role, sector=n))
                record(dict(event='batch-failed', verified=exc.verified, failed_sector=exc.failed_sector, status=exc.status))
                raise
            for n, role, _ in run:
                record(dict(event='verified', role=role, sector=n))
                if progress: progress(role, n)
        else:
            for n, role, data in run:
                checkpoint(client)
                record(dict(event='write-start', role=role, sector=n))
                write_and_verify(client, drive, n, data, timing)
                record(dict(event='verified', role=role, sector=n))
                if progress: progress(role, n)


def final_entry_readback(client, drive, entry, expected):
    """Validate the planned chain locally and freshly reread its images on Atari.

    CRC32 covers payload, padding, owner, next pointer and byte count. Returned
    local bytes are used only for this comparison, never as observed disk images.
    """
    verify = getattr(client, 'verify_chain', None)
    if verify is None:
        return read_entry_file(client, drive, entry)
    class CheckedChain:
        def read_chain(self, selected_drive, start):
            blocks = []
            sector = start
            seen = set()
            while sector and len(blocks) < 64:
                if sector in seen or sector not in expected:
                    raise ValueError('invalid planned verification chain')
                seen.add(sector)
                block = expected[sector]
                blocks.append(block)
                sector = ((block[125] & 3) << 8) | block[126]
            verify(selected_drive, start, blocks)
            return blocks
    return read_entry_file(CheckedChain(), drive, entry)


def write_and_verify(client, drive, sector, data, timing):
    verified = getattr(client, 'write_sector_verified', None)
    if verified is not None:
        timing.call('write and local readback', verified, drive, sector, data)
    else:
        timing.call('sector writes', client.write_sector, drive, sector, data)
        if timing.call('sector readback', client.read_sector, drive, sector) != data:
            raise RuntimeError(f'readback mismatch at sector {sector}')


def create_file(client, drive, name, payload, journal_path, progress=None, timing=None, *, verified_snapshot=None, is_directory=False, directory_start=361):
    """Create only; fail-stop on any uncertain write, retaining a local journal."""
    import json
    import os
    from pathlib import Path
    from dos2 import read_file
    payload = bytes(payload)
    journal_path = Path(journal_path)
    if journal_path.exists() or journal_path.is_symlink():
        raise ValueError('journal already exists; choose a new journal filename')
    from timings import Timings
    timing = timing or Timings()
    if verified_snapshot is None:
        snapshot = capture_snapshot(client, drive, metadata_only=True)
        plan = timing.call('audit', plan_create, snapshot, name, payload, is_directory=is_directory, directory_start=directory_start)
    else:
        plan = timing.call('local audit', plan_create, verified_snapshot, name, payload, is_directory=is_directory, directory_start=directory_start)
    if enhanced(dict(plan.metadata)[360]):
        from ed_transactions import commit_create
        return commit_create(client, drive, plan, payload, journal_path, progress, timing)
    # Cached metadata was checked against disk by AllocationState.prepare.
    # Never substitute synthetic chain data for actual overwritten preimages.
    metadata = dict(plan.metadata)
    originals = read_preimages(client, drive,
        [(c.sector, c.role, c.data) for c in plan.changes], metadata, timing)
    def unchanged_metadata():
        if client.read_sector(drive, 360) != metadata[360] or client.read_sectors(drive, directory_start) != b''.join(metadata[n] for n in range(directory_start, directory_start+8)):
            raise ValueError('disk metadata changed before commit; no further writes made')
    if verified_snapshot is None:
        timing.call('metadata checks', unchanged_metadata)
    for change in plan.changes:
        if change.role != 'data' and originals[change.sector] != metadata[change.sector]:
            raise ValueError('metadata changed while recording preimages')
    # Local preimages and intent are durable before the first disk write.
    with journal_path.open('x', encoding='utf-8') as journal:
        def record(event):
            journal.write(json.dumps(event)+'\n')
            journal.flush()
            os.fsync(journal.fileno())
        record(dict(event='prepared', version=1, operation='mkdir' if is_directory else 'create', directory_start=directory_start, drive=drive, name=plan.name,
                    audit_scope='metadata-and-chain-trailers',
                    mount_snapshot_reused=verified_snapshot is not None,
                    size=len(payload), source_sha256=hashlib.sha256(payload).hexdigest(),
                    snapshot_sha256=plan.snapshot_sha256,
                    changes=[dict(sector=c.sector, role=c.role,
                                  before=originals[c.sector].hex(), after=c.data.hex()) for c in plan.changes]))
        directory_fd = os.open(journal_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        try:
            write_data_runs(client, drive, [(c.sector, c.role, c.data) for c in plan.changes], record, timing, progress)
            checkpoint(client)
            for change in plan.changes:
                if change.role == 'data': continue
                if change.role == 'allocation':
                    if verified_snapshot is None:
                        timing.call('metadata checks', unchanged_metadata)
                    else:
                        target = plan.changes[-1].sector
                        if client.read_sector(drive, 360) != metadata[360] or client.read_sector(drive, target) != metadata[target]:
                            raise ValueError('target metadata changed before allocation')
                elif change.role == 'directory':
                    if timing.call('metadata checks', client.read_sector, drive, change.sector) != metadata[change.sector]:
                        raise ValueError('directory changed before publication')
                record(dict(event='write-start', role=change.role, sector=change.sector))
                write_and_verify(client, drive, change.sector, change.data, timing)
                record(dict(event='verified', role=change.role, sector=change.sector))
                if progress:
                    progress(change.role, change.sector)
            # Directory publication was already read back in full above.
            final_directory = dict(metadata)
            final_directory[plan.changes[-1].sector] = plan.changes[-1].data
            entry = next(e for e in parse_directory(b''.join(final_directory[n] for n in range(directory_start, directory_start+8)), directory_start) if e.slot == plan.slot)
            if is_directory:
                if client.read_sectors(drive, entry.first_sector) != bytes(1024):
                    raise RuntimeError('final directory readback differs from empty directory')
            else:
                actual = timing.call('final file verification', final_entry_readback, client, drive, entry,
                                     {c.sector: c.data for c in plan.changes if c.role == 'data'})
                if actual != payload:
                    raise RuntimeError('final file readback differs from source')
            record(dict(event='complete', timings=dict(timing.seconds)))
        except CopyCancelled:
            record(dict(event='cancelled', metadata_unchanged=True))
            raise
        except BaseException as exc:
            try:
                record(dict(event='failed', error=str(exc)))
            except OSError:
                pass
            raise RuntimeError(f'Create interrupted; disk may be partially updated. '
                               f'No automatic retry/rollback. Preserve {journal_path}: {exc}') from exc
    return plan


def create_directory(client, drive, name, journal_path, *, verified_snapshot, directory_start=361):
    return create_file(client, drive, name, b'', journal_path,
                       verified_snapshot=verified_snapshot, is_directory=True, directory_start=directory_start)

"""Mount-local audited allocation state. Requires exclusive disk access."""
import logging

from dos2_write import capture_snapshot, audit_snapshot
from dos2 import parse_directory
from allocation_map import allocation_sectors, read_extra
from metadata_checks import directory_matches


class AllocationState:
    def __init__(self):
        self.sectors = None

    def invalidate(self):
        self.sectors = None

    def prepare(self, client, drive, cached_chains=None, metadata=None, confirmed_metadata=None):
        if self.sectors is None:
            logging.info('AUDIT initial: checking all chains once for this mount')
            check = getattr(client, 'verify_metadata', None)
            sectors = None
            if check is not None and metadata is not None and all(n in metadata for n in range(360, 369)):
                raw = b''.join(metadata[n] for n in range(361, 369))
                entries = parse_directory(raw)
                keys = [(e.slot, e.first_sector, e.sectors) for e in entries]
                if not any(e.directory for e in entries) and cached_chains is not None and all(key in cached_chains for key in keys):
                    sectors = dict(metadata)
                    read_extra(client, drive, sectors)
                    for key in keys:
                        for n, data in cached_chains[key].items():
                            if n in sectors and sectors[n] != data:
                                raise ValueError('conflicting cached chain sectors')
                            sectors[n] = data
                    audit_snapshot(sectors)
                    expected = b''.join(metadata[n] for n in range(360, 369))
                    if confirmed_metadata != expected:
                        check(drive, 360, expected)
                    logging.info('AUDIT initial: cached snapshot confirmed by metadata CRC')
            if sectors is None:
                sectors = capture_snapshot(client, drive, metadata_only=True, cached_chains=cached_chains, exclusive_mount=True)
            audit_snapshot(sectors)
            self.sectors = sectors
        else:
            logging.info('AUDIT reused: checking current metadata against mount state')
            try:
                check = getattr(client, 'verify_metadata', None)
                expected = b''.join(self.sectors[n] for n in range(360, 369))
                if confirmed_metadata == expected:
                    pass  # Confirmed by the forced media check in this same mutation.
                elif check is not None:
                    check(drive, 360, b''.join(self.sectors[n] for n in range(360, 369)))
                else:
                    vtoc = client.read_sector(drive, 360)
                    directory = client.read_sectors(drive, 361)
                    if vtoc != self.sectors[360] or directory != b''.join(self.sectors[n] for n in range(361, 369)):
                        raise ValueError('disk metadata differs from audited mount state; remount required')
            except Exception:
                self.invalidate()
                raise
        for n in allocation_sectors(self.sectors[360]):
            if n != 360 and client.read_sector(drive, n) != self.sectors[n]:
                self.invalidate()
                raise ValueError('extended allocation changed outside this mount; remount required')
        # Root CRC does not cover child directory metadata. Confirm each child
        # before reusing any cached global allocation state.
        pending = parse_directory(b''.join(self.sectors[n] for n in range(361, 369)))
        for entry in pending:
            if entry.directory:
                expected = b''.join(self.sectors[n] for n in range(entry.first_sector, entry.first_sector+8))
                pending.extend(parse_directory(expected, entry.first_sector))
                if not directory_matches(client, drive, entry.first_sector, expected):
                    self.invalidate()
                    raise ValueError('MyDOS directory changed outside this mount; remount required')
        return dict(self.sectors)

    def committed(self, observed):
        if self.sectors is None:
            return
        updated = dict(self.sectors)
        updated.update(observed)
        # Verify all ownership/counters locally, without any disk accesses.
        audit_snapshot(updated)
        self.sectors = updated

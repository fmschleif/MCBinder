"""Read the standard 64-slot, 128-byte-sector DOS 2 directory.

Includes validated file-chain extraction. No allocation or disk writes. BiboDOS's extended
256-byte directory format is outside this reader's scope.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class DirectoryEntry:
    slot: int
    name: str
    sectors: int
    first_sector: int
    flags: int
    directory_start: int = 361

    @property
    def directory(self):
        return self.flags & ~0x20 == 0x10

    @property
    def locked(self):
        return bool(self.flags & 0x20)


def parse_directory(data, directory_start=361):
    if len(data) != 8 * 128:
        raise ValueError('directory must contain eight 128-byte sectors')
    entries = []
    for slot in range(64):
        raw = data[slot*16:(slot+1)*16]
        flags = raw[0]
        if flags == 0:
            break  # First never-used entry terminates the directory.
        if flags & 0x80:
            continue  # Deleted slot; subsequent slots can still be occupied.
        if flags not in (0x42, 0x62, 0x46, 0x66, 0x03, 0x23, 0x10, 0x30):
            raise ValueError(f'directory slot {slot}: unsupported/open entry flags 0x{flags:02x}')
        parts = []
        for field in (raw[5:13], raw[13:16]):
            part = field.rstrip(b' ')
            if any(b < 33 or b > 126 or b in b'./\\' for b in part):
                raise ValueError(f'directory slot {slot}: invalid filename bytes')
            parts.append(part.decode('ascii'))
        if not parts[0]:
            raise ValueError(f'directory slot {slot}: empty filename')
        count = int.from_bytes(raw[1:3], 'little')
        first = int.from_bytes(raw[3:5], 'little')
        if count and not first:
            raise ValueError(f'directory slot {slot}: nonempty file has no first sector')
        name = parts[0] + ('.' + parts[1] if parts[1] else '')
        entries.append(DirectoryEntry(slot, name, count, first, flags, directory_start))
    return entries


def read_directory(client, drive):
    try:
        return parse_directory(client.read_sectors(drive, 361))
    except (RuntimeError, OSError) as exc:
        raise RuntimeError(f'D{drive}: directory batch 361-368: {exc}') from exc


def format_directory(entries, drive):
    lines = [f'D{drive}: directory (128-byte sectors)',
             f'{"NAME":12} {"SECTORS":>7} {"FIRST":>6}  LOCKED  FLAGS']
    for entry in entries:
        lines.append(f'{entry.name:12} {entry.sectors:7} {entry.first_sector:6}  '
                     f'{"yes" if entry.locked else "no":6}  ${entry.flags:02X}')
    lines.append(f'{len(entries)} files; {sum(e.sectors for e in entries)} sectors listed')
    return '\n'.join(lines)


def read_file(client, drive, name, progress=None):
    """Extract a standard DOS 2 chain; return bytes only after full validation."""
    matches = [e for e in read_directory(client, drive) if e.name.upper() == name.upper()]
    if len(matches) != 1:
        raise ValueError(f'{name}: file not found' if not matches else f'{name}: duplicate directory names')
    return read_entry_file(client, drive, matches[0], progress)


class FileChainError(ValueError):
    """File-local structural validation failure, not a transport/media change."""


def iter_entry_file(client, drive, entry, progress=None, sector_images=None, cancel=None):
    """Read an entry from an already fetched directory."""
    if entry.directory:
        raise IsADirectoryError(entry.name)
    if not 0 <= entry.sectors <= 1023:
        raise FileChainError(f'{entry.name}: invalid sector count {entry.sectors}')
    sector = entry.first_sector
    seen = set()
    output = bytearray()
    pending = []
    captured = {}
    while sector:
        if cancel is not None and cancel():
            import errno
            raise OSError(errno.EINTR, "read cancelled")
        if sector in seen:
            raise FileChainError(f'{entry.name}: sector chain loop at {sector}')
        if len(seen) >= entry.sectors:
            raise FileChainError(f'{entry.name}: chain longer than directory count {entry.sectors}')
        if not 4 <= sector <= 1023 or 360 <= sector <= 368:
            raise FileChainError(f'{entry.name}: invalid/reserved data sector {sector}')
        try:
            if not pending:
                pending = list(client.read_chain(drive, sector))
                if not 1 <= len(pending) <= 64:
                    raise FileChainError(f'{entry.name}: invalid chain batch count')
            data = pending.pop(0)
        except (RuntimeError, OSError) as exc:
            raise RuntimeError(f'D{drive}: {entry.name}, sector {sector}: {exc}') from exc
        if len(data) != 128:
            raise FileChainError(f'{entry.name}: sector {sector} is not 128 bytes')
        owner = data[125] >> 2
        if not entry.flags & 0x04 and owner != entry.slot:
            raise FileChainError(f'{entry.name}: sector {sector} belongs to slot {owner}, expected {entry.slot}')
        used = data[127]
        if used > 125:
            raise FileChainError(f'{entry.name}: sector {sector} has invalid byte count {used}')
        captured[sector] = bytes(125) + bytes(data[125:])
        output.extend(data[:used])
        seen.add(sector)
        sector = ((data[125] & (255 if entry.flags & 0x04 else 3)) << 8) | data[126]
        if progress:
            progress(len(seen), entry.sectors)
        if sector and not pending:
            yield bytes(output)
            output.clear()
    if pending:
        raise FileChainError(f'{entry.name}: data follows end of chain')
    if len(seen) != entry.sectors:
        raise FileChainError(f'{entry.name}: chain ended after {len(seen)} sectors, expected {entry.sectors}')
    if sector_images is not None:
        sector_images.update(captured)
    yield bytes(output)


def read_entry_file(client, drive, entry, progress=None, sector_images=None):
    return b"".join(iter_entry_file(client, drive, entry, progress, sector_images))


def read_entry_size(client, drive, entry, sector_images=None):
    """Validate a compact trailer chain using the same checks as extraction.

    Zero-filled data is private to this size calculation, never file content.
    """
    class MetadataClient:
        def read_chain(self, drive, sector):
            trailers = client.read_chain_metadata(drive, sector)
            if any(len(trailer) != 3 for trailer in trailers):
                raise ValueError('invalid sector trailer length')
            return [bytes(125)+trailer for trailer in trailers]
    return len(read_entry_file(MetadataClient(), drive, entry, sector_images=sector_images))

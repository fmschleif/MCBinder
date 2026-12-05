"""Read-only DOS-family mount for standard 1050 disks (128-byte sectors).

Separate from the audited SD writer: no write operation or allocator is exposed.
MyDOS uses bit 2 for full 16-bit links and bit 4 for contiguous subdirectories.
See docs/READ_ONLY_FORMATS.md for supported layouts and format references.
"""
from read_stream import ReadStream
from dataclasses import dataclass
from metadata_checks import ListingChecks, directory_matches
import errno
import logging
import os
import stat
import time
from media_info import MediaLayoutError, MediaNotReady, error_detail, media_diagnosis


def fail(code, message):
    raise OSError(code, message)


@dataclass(frozen=True)
class Entry:
    slot: int
    name: str
    sectors: int
    first: int
    flags: int

    @property
    def directory(self):
        return self.flags & ~0x20 == 0x10


@dataclass(frozen=True)
class Layout:
    label: str
    last: int
    capacity: int
    reserved: frozenset


def layout(vtoc):
    if len(vtoc) != 128:
        fail(errno.EIO, 'This reader requires 128-byte sectors (standard Atari 1050)')
    code, total = vtoc[0], int.from_bytes(vtoc[1:3], 'little')
    reserved = set(range(360, 369))
    if code == 2 and total in (707, 708):
        last = 719 if total == 707 else 720
        label = 'DOS 2 / compatible BiboDOS / MyDOS, single density'
    elif code == 2 and total in (1010, 1011):
        last = 1023
        label = 'DOS 2.5 / compatible BiboDOS, enhanced density'
    elif code == 3 and total == 1027:
        last = 1040
        reserved.add(359)
        label = 'MyDOS, enhanced density'
    else:
        raise MediaLayoutError(vtoc, read_only=True,
             reason='Supported: DOS 2/2.5, compatible BiboDOS and MyDOS on 720/1040-sector disks')
    return Layout(label, last, total, frozenset(reserved))


def display_field(raw):
    # Reversible representation for decorative/inverse ATASCII names. Percent
    # itself is escaped so distinct raw names cannot collide after conversion.
    return ''.join(chr(b) if 33 <= b <= 126 and b not in b'%./\\' else f'%{b:02X}'
                   for b in raw.rstrip(b' '))


def parse_directory(raw):
    if len(raw) != 1024:
        fail(errno.EIO, 'Directory must contain eight 128-byte sectors')
    entries = {}
    for slot in range(64):
        record = raw[slot*16:(slot+1)*16]
        flag = record[0]
        if not flag:
            break
        if flag & 0x80:
            continue
        base, ext = display_field(record[5:13]), display_field(record[13:16])
        if not base:
            fail(errno.EIO, f'Empty name in directory slot {slot}')
        name = base + ('.' + ext if ext else '')
        if name in entries:
            # Old disks sometimes contain repeated decorative labels or an
            # abandoned entry with the same name as a later, valid file.
            # %S cannot occur in display_field's output (only %HH escapes).
            name = f'%S{slot:02d}-' + name
        entries[name] = Entry(slot, name, int.from_bytes(record[1:3], 'little'),
                              int.from_bytes(record[3:5], 'little'), flag)
    return entries


class _DirectoryChanged(Exception):
    """Restart path resolution after invalidating an old directory tree."""


class ReadOnlyDiskFS:
    def __init__(self, client, drive, journals=None, *, media_interval=5, clock=time.monotonic, exact_sizes=True):
        self.client, self.drive = client, drive
        self.exact_sizes = exact_sizes
        self.interval = 5 if media_interval is None else media_interval
        self.clock = clock
        self.checked = float('-inf')
        self.listing = ListingChecks()
        self.metadata = {}
        self.directories = {}
        self.directory_checked = {}
        self.contents = {}
        self.sizes = {}
        self.size_errors = {}
        self.handles = {}
        self.epoch = 0
        self.serial = 0
        self.format = None
        self.media_error = None
        self.cancel_requested = lambda: False
        self._checked_dispatch = False

    def sector(self, n):
        data = self.client.read_sector(self.drive, n)
        if len(data) != 128:
            fail(errno.EIO, f'Sector {n}: expected 128 bytes')
        return bytes(data)

    def directory_bytes(self, start):
        raw = self.client.read_sectors(self.drive, start)
        if len(raw) != 1024:
            fail(errno.EIO, f'Directory at sector {start}: short read')
        return bytes(raw)

    def invalidate(self):
        self.epoch += 1
        self.metadata.clear()
        self.directories.clear()
        self.directory_checked.clear()
        self.contents.clear()
        self.sizes.clear()
        self.size_errors.clear()
        self.format = None

    def check_media(self, force=False, *, confirmed_root=None, prefetched_vtoc=None, directory_path=None):
        if self._checked_dispatch:
            self._checked_dispatch = False
            return False
        if not force and confirmed_root is None and prefetched_vtoc is None and not self.listing.due(self.clock(), self.checked, self.interval):
            if self.media_error:
                raise MediaNotReady(self.media_error)
            return False
        vtoc = None
        try:
            verify = getattr(self.client, 'verify_metadata', None)
            if self.metadata and verify is not None:
                expected = self.metadata[360] + self.metadata[361]
                try:
                    if confirmed_root != expected:
                        verify(self.drive, 360, expected)
                except ValueError:
                    pass  # Changed disk: fetch and validate its new directory.
                else:
                    if not force or self.children_unchanged(directory_path):
                        return False
            vtoc = confirmed_root[:128] if confirmed_root is not None else (prefetched_vtoc if prefetched_vtoc is not None else self.sector(360))
            root = confirmed_root[128:] if confirmed_root is not None else self.directory_bytes(361)
            current = {360: vtoc, 361: root}
            changed = bool(self.metadata and any(current[n] != self.metadata[n] for n in current))
            if self.metadata and not changed:
                if force and not self.children_unchanged(directory_path):
                    changed = True
                if not changed:
                    return False
            fmt = layout(vtoc)
            entries = parse_directory(root)
            # Do not publish a directory that changed while it was being read.
            if confirmed_root == vtoc + root:
                pass
            elif verify is not None:
                verify(self.drive, 360, vtoc + root)
            elif self.sector(360) != vtoc or self.directory_bytes(361) != root:
                fail(errno.EIO, 'Disk changed while reading directory; refresh and retry')
            self.invalidate()
            self.format = fmt
            self.metadata = current
            self.directories[361] = entries
            self.media_error = None
            logging.info('READ ONLY: %s; %s root entries', fmt.label, len(entries))
            return changed
        except (OSError, RuntimeError, ValueError) as exc:
            detail = error_detail(exc)
            if vtoc is not None and not isinstance(exc, MediaLayoutError):
                detail = media_diagnosis(vtoc, read_only=True, reason=detail)
            elif vtoc is None:
                detail = f'Disk metadata could not be read: {detail}; format not identified'
            message = f'{detail}; insert a supported disk and refresh the panel'
            self.invalidate()
            if message != self.media_error:
                logging.warning('MEDIA: %s', message)
            self.media_error = message
            raise MediaNotReady(message) from exc
        finally:
            self.checked = self.clock()

    def call_after_media_check(self, operation, *args, **kwargs):
        """Reuse the adaptive dispatcher's fresh check once, at method entry.

        Only methods starting with check_media may use this path. Later checks
        inside mutations still run, and standalone DiskFS calls are unchanged.
        """
        self._checked_dispatch = True
        try:
            return getattr(self, operation)(*args, **kwargs)
        finally:
            self._checked_dispatch = False

    def valid_sector(self, n):
        if not 4 <= n <= self.format.last or n in self.format.reserved:
            fail(errno.EIO, f'Invalid/reserved data sector {n}')

    def children_unchanged(self, directory_path=None):
        selected = None
        if directory_path is not None:
            selected = set()
            parent = 361
            for name in directory_path.strip('/').split('/')[:-1]:
                entry = self.directories.get(parent, {}).get(name)
                if entry is None or not entry.directory:
                    break
                parent = entry.first
                selected.add(parent)
        for start, old in self.metadata.items():
            if start in (360, 361) or (selected is not None and start not in selected):
                continue
            if not directory_matches(self.client, self.drive, start, old):
                return False
            self.directory_checked[start] = self.clock()
        return True

    def directory(self, start, ancestors):
        try:
            return self._directory(start, ancestors)
        except (OSError, RuntimeError):
            # A failed read can be removal/reinsertion of an otherwise identical
            # disk. Never leave old handles usable after this uncertainty.
            self.invalidate()
            self.checked = float('-inf')
            raise

    def _directory(self, start, ancestors):
        occupied = set(range(start, start+8))
        if any(occupied.intersection(range(parent, parent+8)) for parent in ancestors):
            fail(errno.EIO, 'Overlapping or cyclic MyDOS directory')
        for n in occupied:
            self.valid_sector(n)
        cached = start in self.directories
        if cached and self.clock() - self.directory_checked[start] < self.interval:
            return self.directories[start]
        if cached:
            if not directory_matches(self.client, self.drive, start, self.metadata[start]):
                self.invalidate()
                self.check_media(force=True)
                raise _DirectoryChanged()
        else:
            raw = self.directory_bytes(start)
            entries = parse_directory(raw)
            if not directory_matches(self.client, self.drive, start, raw):
                fail(errno.EIO, 'Directory changed during read')
            self.directories[start] = entries
            self.metadata[start] = raw
        self.directory_checked[start] = self.clock()
        return self.directories[start]

    def resolve(self, path):
        for _ in range(2):
            try:
                return self._resolve(path)
            except _DirectoryChanged:
                pass
        fail(errno.EIO, 'Directories keep changing; refresh and retry')

    def _resolve(self, path):
        self.check_media()
        if path == '/':
            return None, 361, (361,)
        if not path.startswith('/') or any(p in ('', '.', '..') for p in path[1:].split('/')):
            fail(errno.EINVAL, 'Invalid path')
        parent, ancestors = 361, (361,)
        parts = path[1:].split('/')
        entries = self.directories[361]
        for index, name in enumerate(parts):
            if name not in entries:
                fail(errno.ENOENT, name)
            entry = entries[name]
            if index == len(parts)-1:
                return entry, parent, ancestors
            if not entry.directory:
                fail(errno.ENOTDIR, name)
            if entry.sectors != 8:
                fail(errno.EIO, 'MyDOS directory must occupy eight sectors')
            entries = self.directory(entry.first, ancestors)
            parent, ancestors = entry.first, (*ancestors, entry.first)

    def iter_contents(self, entry, parent, *, metadata_only=False, directory_path=None):
        key = (parent, entry)
        if key in self.contents:
            yield self.contents[key]
            return
        if entry.flags not in (0x42, 0x62, 0x03, 0x23, 0x46, 0x66):
            fail(errno.EIO, f'{entry.name}: unsupported/open file flags {entry.flags:#04x}')
        if entry.sectors > self.format.capacity:
            fail(errno.EIO, f'{entry.name}: invalid sector count')
        epoch = self.epoch
        full_link = bool(entry.flags & 4)
        sector, seen, output = entry.first, set(), bytearray()
        pending = []
        emitted = 0
        while sector:
            if self.cancel_requested():
                fail(errno.EINTR, 'Read cancelled')
            self.valid_sector(sector)
            if sector in seen or len(seen) >= entry.sectors:
                fail(errno.EIO, f'{entry.name}: cyclic/overlong chain at {sector}')
            if any(start <= sector < start+8 for start in self.directories):
                fail(errno.EIO, f'{entry.name}: file chain overlaps directory')
            if not pending:
                # The Atari command masks links to ten bits. This also works
                # for MyDOS SD: every legal sector fits in ten bits. The host
                # still validates the original full-width link before using
                # the next block. Larger MyDOS layouts require sector reads.
                if metadata_only:
                    trailers = self.client.read_chain_metadata(self.drive, sector)
                    if not 1 <= len(trailers) <= 64 or any(len(t) != 3 for t in trailers):
                        fail(errno.EIO, 'Invalid compact chain metadata')
                    pending = list(reversed([bytes(125) + t for t in trailers]))
                elif (not full_link or self.format.last <= 1023) and hasattr(self.client, 'read_chain'):
                    pending = list(reversed(self.client.read_chain(self.drive, sector)))
                    if not 1 <= len(pending) <= 64:
                        fail(errno.EIO, 'Invalid chain batch length')
                else:
                    pending = [self.sector(sector)]
            block = pending.pop()
            if len(block) != 128 or block[127] > 125:
                fail(errno.EIO, f'{entry.name}: invalid data sector {sector}')
            if not full_link and block[125] >> 2 != entry.slot:
                fail(errno.EIO, f'{entry.name}: sector {sector} has file number '
                     f'{block[125] >> 2}, expected directory slot {entry.slot}; '
                     f'trailer {block[125:].hex(" ")}')
            output.extend(block[:block[127]])
            seen.add(sector)
            sector = ((block[125] if full_link else block[125] & 3) << 8) | block[126]
            if sector and not pending:
                yield bytes(output[emitted:])
                emitted = len(output)
        if pending or len(seen) != entry.sectors:
            fail(errno.EIO, f'{entry.name}: chain length disagrees with directory')
        # Directory listings request a size for every file. Recheck metadata at
        # the normal interval for size-only scans, not once per file. Actual
        # content reads retain a forced check before publication.
        self.check_media(force=not metadata_only, directory_path=directory_path)
        if self.epoch != epoch:
            fail(errno.ESTALE, 'Disk changed during read; reopen the file')
        self.sizes[key] = len(output)
        if not metadata_only:
            self.contents[key] = bytes(output)
        yield bytes(output[emitted:])

    def file_contents(self, entry, parent, **kwargs):
        return b"".join(self.iter_contents(entry, parent, **kwargs))

    def file_size(self, entry, parent):
        key = (parent, entry)
        previous = self.size_errors.get(key)
        if previous is not None:
            retry_at, code, detail = previous
            if self.clock() < retry_at:
                fail(code, detail)
            del self.size_errors[key]
        if key not in self.sizes:
            compact = ((not entry.flags & 4 or self.format.last <= 1023)
                       and hasattr(self.client, 'read_chain_metadata'))
            logging.info('READ ONLY: determining size of %s (%s sectors)', entry.name, entry.sectors)
            epoch = self.epoch
            try:
                self.file_contents(entry, parent, metadata_only=compact)
            except (OSError, RuntimeError) as error:
                code = getattr(error, 'errno', None) or errno.EIO
                if code != errno.EIO or self.epoch != epoch:
                    raise
                detail = getattr(error, 'strerror', None) or str(error)
                self.size_errors[key] = (self.clock() + 30, code, detail)
                logging.warning('READ ONLY: cannot determine size of %s: %s; '
                                'size retry delayed for 30 seconds', entry.name, detail)
                fail(code, detail)
            logging.info('READ ONLY: %s: %s bytes; size cached', entry.name, self.sizes[key])
        return self.sizes[key]

    def getattr(self, path, fh=None):
        # The mountpoint itself must remain accessible with absent/unsupported
        # media, so a file manager can stay here and refresh after a disk swap.
        entry, parent, _ = (None, 361, (361,)) if path == '/' else self.resolve(path)
        directory = entry is None or entry.directory
        size = 0 if directory else (self.file_size(entry, parent) if self.exact_sizes else
                                    self.sizes.get((parent, entry), entry.sectors * 125))
        return dict(st_uid=os.getuid(), st_gid=os.getgid(), st_atime=0, st_mtime=0,
                    st_ctime=0, st_nlink=2 if directory else 1, st_size=size,
                    st_mode=(stat.S_IFDIR | 0o555) if directory else (stat.S_IFREG | 0o444))

    def readdir(self, path, fh=None):
        for _ in range(2):
            try:
                result = self._readdir(path)
                self.listing.completed(self.clock(), self.checked, self.interval)
                return result
            except _DirectoryChanged:
                pass
        fail(errno.EIO, 'Directory keeps changing; refresh and retry')

    def _readdir(self, path):
        entry, _, ancestors = self.resolve(path)
        if entry is None:
            entries = self.directories[361]
        else:
            if not entry.directory:
                fail(errno.ENOTDIR, path)
            if entry.sectors != 8:
                fail(errno.EIO, 'MyDOS directory must occupy eight sectors')
            entries = self.directory(entry.first, ancestors)
        return ['.', '..', *sorted(entries)]

    def open(self, path, flags):
        if flags & (os.O_ACCMODE | os.O_TRUNC | os.O_APPEND | os.O_CREAT):
            fail(errno.EROFS, 'Read-only disk')
        self.check_media(force=True, directory_path=path)
        entry, parent, _ = self.resolve(path)
        if entry is None or entry.directory:
            fail(errno.EISDIR, path)
        if self.exact_sizes:
            data = self.file_contents(entry, parent, directory_path=path)
        else:
            data = ReadStream(self.iter_contents(entry, parent, directory_path=path))
            data.advance()
        self.serial += 1
        self.handles[self.serial] = (self.epoch, data)
        return self.serial

    def read(self, path, size, offset, fh):
        self.check_media()
        if fh not in self.handles:
            fail(errno.EBADF, 'Invalid file handle')
        epoch, data = self.handles[fh]
        if epoch != self.epoch:
            fail(errno.ESTALE, 'Disk changed; reopen the file')
        try:
            self.resolve(path)
        finally:
            if epoch != self.epoch:
                fail(errno.ESTALE, 'Disk changed; reopen the file')
        if offset < 0 or size < 0:
            fail(errno.EINVAL, 'Negative read range')
        return data.read(size, offset) if isinstance(data, ReadStream) else data[offset:offset+size]

    def release(self, path, fh):
        self.handles.pop(fh, None)
        return 0

    def flush(self, path, fh):
        return 0

    def statfs(self, path):
        self.check_media()
        # Allocation maps may be damaged on disks being rescued. They are not
        # used for reading, and no writable free space is advertised.
        return dict(f_bsize=125, f_frsize=125, f_blocks=self.format.capacity,
                    f_bfree=0, f_bavail=0, f_namemax=40)

    def access(self, path, mode):
        if mode & os.W_OK:
            fail(errno.EROFS, 'Read-only disk')
        info = self.getattr(path)
        if mode & os.X_OK and not stat.S_ISDIR(info['st_mode']):
            fail(errno.EACCES, 'Files are not executable on the host')
        return 0

    def deny_write(self, *args, **kwargs):
        fail(errno.EROFS, 'Read-only disk')

    write = create = truncate = unlink = rename = mkdir = rmdir = deny_write
    chmod = chown = utimens = symlink = link = mknod = setxattr = removexattr = deny_write

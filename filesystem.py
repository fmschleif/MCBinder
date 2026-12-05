"""Single-drive DOS2 filesystem. All callbacks run on one FUSE thread."""
import errno
import logging
import os
from pathlib import Path
import stat
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent/'core'))
from read_stream import ReadStream
from dos2 import iter_entry_file, FileChainError, read_entry_file, read_entry_size, parse_directory
from dos2_write import create_file, create_directory, normalize_name, PlanningSpaceError
from dos2_delete import delete_file, remove_directory
from dos2_replace import replace_file
from dos2_move import rename_overwrite
from dos2_rename import rename_file, set_locked
from allocation import AllocationState
from media import MediaMonitor
from media_info import MediaLayoutError, DirectoryRepresentationError
from metadata_checks import directory_matches
from cancellation import CopyCancelled, checkpoint

MAX_SIZE = 1011 * 125


class DiskFS:
    def __init__(self, client, drive, journals, *, media_interval=None, exact_sizes=True):
        self.client, self.drive = client, drive
        self.exact_sizes = exact_sizes
        self.journals = Path(journals)
        self.entries = None
        self.metadata = {}
        self.directory_checked = {}
        self.cache = {}
        self.sizes = {}
        self.file_errors = {}
        self.chains = {}
        self.handles = {}
        self.serial = 0
        self.cancel_requested = lambda: False
        self.failed = False
        self.allocation = AllocationState()
        self.space_cache = None
        self.media = MediaMonitor(self, media_interval) if media_interval is not None else None
        self._checked_dispatch = False

    def check_media(self, force=False, *, confirmed_root=None, prefetched_vtoc=None, directory_path=None):
        if self._checked_dispatch:
            self._checked_dispatch = False
            return False
        return self.media.check(force, confirmed_root=confirmed_root,
                                prefetched_vtoc=prefetched_vtoc, directory_path=directory_path) if self.media is not None else False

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

    def handle_current(self, handle):
        return self.media is None or handle.get('epoch') == self.media.epoch

    def validate_handle(self, handle):
        if not self.handle_current(handle):
            self.error(errno.ESTALE, 'disk changed since file was opened; reopen the file on the current disk')

    def check_file_error(self, entry):
        previous = self.file_errors.get(entry)
        if previous is not None:
            retry_at, message = previous
            clock = self.media.clock if self.media is not None else time.monotonic
            if clock() < retry_at:
                self.error(errno.EIO, message)
            del self.file_errors[entry]

    def invalid_file(self, entry, exc):
        clock = self.media.clock if self.media is not None else time.monotonic
        message = str(exc)
        self.file_errors[entry] = (clock() + 30, message)
        key = self.content_key(entry)
        self.cache.pop(key, None)
        self.sizes.pop(key, None)
        self.chains.pop(key, None)
        logging.warning('FILE: %s (directory sector %s): %s; other entries remain accessible; retry in 30 seconds',
                        entry.name, entry.directory_start, message)
        self.error(errno.EIO, message)

    def read_failure(self, exc):
        if self.media is not None:
            self.media.read_failed(exc)
            self.error(errno.EIO, self.media.error)
        raise exc

    def error(self, code, reason=None):
        raise OSError(code, reason or os.strerror(code))

    def name(self, path):
        if not path.startswith('/') or path == '/':
            self.error(errno.EINVAL)
        try:
            return '/'.join(normalize_name(part) for part in path[1:].split('/'))
        except ValueError:
            self.error(errno.EINVAL, 'DOS 8.3 name required: 1-8 letters/digits/_/@, leading letter; optional 1-3 character extension')

    @staticmethod
    def content_key(entry):
        # The mount is the only disk writer. Rename and lock preserve this chain.
        key = (entry.slot, entry.first_sector, entry.sectors)
        return key if entry.directory_start == 361 else (entry.directory_start, *key)

    def refresh(self, force=True):
        if not force and self.entries is not None:
            return
        raw = self.client.read_sectors(self.drive, 361)
        self.accept_entries(parse_directory(raw))
        self.metadata.update({361+i: raw[i*128:(i+1)*128] for i in range(8)})

    def accept_entries(self, entries, directory_images=None):
        names = [e.name.upper() for e in entries]
        if len(names) != len(set(names)):
            self.error(errno.EIO)
        updated = dict(zip(names, entries))
        pending = list(updated.items())
        claimed = set(range(360, 369))
        loaded = {}
        for path, entry in pending:
            if not entry.directory:
                continue
            if entry.sectors != 8:
                self.error(errno.EIO, 'MyDOS directory must occupy eight sectors')
            from dos2_write import data_sectors
            vtoc = self.metadata.get(360)
            if vtoc is None:
                vtoc = self.client.read_sector(self.drive, 360)
            extent = set(range(entry.first_sector, entry.first_sector+8))
            if extent & claimed or not extent <= data_sectors(vtoc):
                self.error(errno.EIO, 'invalid MyDOS directory extent')
            claimed.update(extent)
            if directory_images is not None and all(n in directory_images for n in range(entry.first_sector, entry.first_sector+8)):
                raw = b''.join(directory_images[n] for n in range(entry.first_sector, entry.first_sector+8))
            else:
                # Listing the parent needs only this entry, not its contents.
                continue
            children = parse_directory(raw, entry.first_sector)
            names_in_child = [e.name.upper() for e in children]
            if len(names_in_child) != len(set(names_in_child)):
                self.error(errno.EIO, 'duplicate names in MyDOS directory')
            child_paths = {path+'/'+e.name.upper(): e for e in children}
            updated.update(child_paths)
            pending.extend(child_paths.items())
            self.metadata.update({entry.first_sector+i: raw[i*128:(i+1)*128] for i in range(8)})
            loaded[entry.first_sector] = self.directory_clock()
        self.file_errors = {e: error for e, error in self.file_errors.items() if e in updated.values()}
        valid = {self.content_key(e) for e in updated.values()}
        self.cache = {key: value for key, value in self.cache.items() if key in valid}
        self.sizes = {key: value for key, value in self.sizes.items() if key in valid}
        self.chains = {key: value for key, value in self.chains.items() if key in valid}
        self.entries = updated
        self.directory_checked = loaded

    def directory_clock(self):
        return self.media.clock() if self.media is not None else time.monotonic()

    def directory_bytes(self, start):
        try:
            raw = self.client.read_sectors(self.drive, start)
            if len(raw) != 1024:
                self.error(errno.EIO, 'short MyDOS directory read')
            return raw
        except (OSError, RuntimeError) as exc:
            self.read_failure(exc)

    def load_directory(self, name, *, ancestors_loaded=False):
        """Load just this directory; ancestors are resolved by entry()."""
        if ancestors_loaded:
            if name not in self.entries:
                self.error(errno.ENOENT)
            entry = self.entries[name]
        else:
            entry = self.entry(name)
        if not entry.directory:
            self.error(errno.ENOTDIR)
        start = entry.first_sector
        checked = self.directory_checked.get(start)
        if checked is not None and (self.media is None or
                self.directory_clock() - checked < self.media.interval):
            return
        if checked is not None:
            expected = b''.join(self.metadata[n] for n in range(start, start+8))
            if self.directory_matches(start, expected):
                self.directory_checked[start] = self.directory_clock()
                return
            # Child-only changes must invalidate exact sizes, contents, the
            # global allocation audit and every old open handle too.
            self.media.invalidate('MyDOS directory changed')
            self.media.snapshot = None
            self.check_media(force=True)
            return self.load_directory(name)
        raw = self.directory_bytes(start)
        if not self.directory_matches(start, raw):
            self.read_failure(OSError(errno.EIO, 'MyDOS directory changed while reading'))
        images = dict(self.metadata)
        images.update({start+i: raw[i*128:(i+1)*128] for i in range(8)})
        # Rebuild from already loaded images only. This retains cross-directory
        # overlap/cycle validation without visiting siblings on disk.
        root = b''.join(images[n] for n in range(361, 369))
        previous = dict(self.directory_checked)
        try:
            self.accept_entries(parse_directory(root), directory_images=images)
        except (ValueError, OSError) as exc:
            raise DirectoryRepresentationError(f'{name}: {exc}') from exc
        self.directory_checked.update(previous)
        self.directory_checked[start] = self.directory_clock()

    def directory_matches(self, start, expected):
        try:
            return directory_matches(self.client, self.drive, start, expected)
        except (OSError, RuntimeError) as exc:
            self.read_failure(exc)

    def load_all_directories(self):
        """Mutation preflight: discover the complete tree, including cold branches."""
        self.refresh(force=False)
        while True:
            missing = next((name for name, entry in self.entries.items()
                            if entry.directory and entry.first_sector not in self.directory_checked), None)
            if missing is None:
                return
            self.load_directory(missing)

    def parent_start(self, name, writable=False):
        if '/' not in name:
            return 361
        parent_name = name.rsplit('/', 1)[0]
        self.load_directory(parent_name)
        parent = self.entry(parent_name)
        if not parent.directory:
            self.error(errno.ENOTDIR)
        if writable and parent.locked:
            self.error(errno.EACCES, 'parent directory is locked')
        return parent.first_sector

    def children_unchanged(self, include_directories=True, directory_path=None):
        if 1024 in self.metadata and self.client.read_sector(self.drive, 1024) != self.metadata[1024]:
            return False
        if not include_directories:
            return True
        for name, entry in (self.entries or {}).items():
            if directory_path is not None and not directory_path.startswith('/' + name + '/'):
                continue
            if entry.directory and entry.first_sector in self.directory_checked:
                expected = b''.join(self.metadata.get(n, b'') for n in range(entry.first_sector, entry.first_sector+8))
                if not self.directory_matches(entry.first_sector, expected):
                    return False
                self.directory_checked[entry.first_sector] = self.directory_clock()
        return True

    def entry(self, name):
        if self.entries is None:
            self.refresh()
        parts = name.split('/')
        for depth in range(1, len(parts)):
            self.load_directory('/'.join(parts[:depth]), ancestors_loaded=True)
        if name not in self.entries:
            self.error(errno.ENOENT)
        return self.entries[name]

    def pending(self, name):
        return next((h for h in self.handles.values() if h['name'] == name and self.handle_current(h) and h.get('writable', h['new'])), None)

    def contents(self, name):
        entry = self.entry(name)
        if entry.directory: self.error(errno.EISDIR)
        self.check_file_error(entry)
        key = self.content_key(entry)
        if key not in self.cache:
            chain = {}
            try:
                self.cache[key] = read_entry_file(self.client, self.drive, entry, sector_images=chain)
            except ValueError as exc:
                self.invalid_file(entry, exc)
            except (OSError, RuntimeError) as exc:
                self.read_failure(exc)
            self.chains[key] = chain
            self.sizes[key] = len(self.cache[key])
        return self.cache[key]

    def stream_contents(self, name, path):
        entry = self.entry(name)
        self.check_file_error(entry)
        key = self.content_key(entry)
        if key in self.cache:
            yield self.cache[key]
            return
        chain = {}
        epoch = self.media.epoch if self.media else 0
        chunks = iter_entry_file(self.client, self.drive, entry, sector_images=chain, cancel=lambda: self.cancel_requested())
        output = bytearray()
        try:
            for chunk in chunks:
                if self.cancel_requested():
                    self.error(errno.EINTR, 'read cancelled')
                output.extend(chunk)
                # Hold the final batch until chain and metadata are confirmed.
                if len(chain) == entry.sectors:
                    self.check_media(force=True, directory_path=path)
                    if self.media and self.media.epoch != epoch:
                        self.error(errno.ESTALE, 'disk changed during read')
                    self.cache[key] = bytes(output)
                    self.chains[key] = chain
                    self.sizes[key] = len(output)
                yield chunk
        except ValueError as exc:
            self.invalid_file(entry, exc)
        except (OSError, RuntimeError) as exc:
            if isinstance(exc, OSError) and exc.errno in (errno.EINTR, errno.ESTALE):
                raise
            self.read_failure(exc)

    def file_size(self, entry):
        self.check_file_error(entry)
        key = self.content_key(entry)
        if key not in self.sizes:
            chain = {}
            try:
                self.sizes[key] = read_entry_size(self.client, self.drive, entry, sector_images=chain)
            except ValueError as exc:
                self.invalid_file(entry, exc)
            except (OSError, RuntimeError) as exc:
                self.read_failure(exc)
            self.chains[key] = chain
        return self.sizes[key]

    def ensure_writable(self):
        status = getattr(self.client, 'read_drive_status', None)
        if status is not None:
            data = status(self.drive)
            if len(data) != 4:
                self.error(errno.EIO, 'invalid drive status')
            if data[0] & 8:
                self.error(errno.EROFS, 'disk is physically write protected')

    def mutation(self, operation, name, *args, handle=None):
        if self.failed:
            self.error(errno.EIO, 'mount stopped after a failed transaction; inspect journal before remounting')
        changed = self.check_media(force=True)
        if handle is not None:
            self.validate_handle(handle)
        elif changed:
            self.error(errno.ESTALE, 'disk changed; refresh the panel and retry on the current disk')
        epoch = self.media.epoch if self.media is not None else None
        self.load_all_directories()
        if self.media is not None and self.media.epoch != epoch:
            self.error(errno.ESTALE, 'directory changed during preflight; refresh and retry')
        self.ensure_writable()
        directory_start = self.parent_start(name, writable=True)
        if self.media is not None and self.media.epoch != epoch:
            self.error(errno.ESTALE, 'directory changed during preflight; refresh and retry')
        self.journals.mkdir(parents=True, exist_ok=True, mode=0o700)
        journal = self.journals/f'D{self.drive}-{name.replace(chr(47), chr(45))}-{uuid.uuid4().hex}.jsonl'
        succeeded = False
        old_entry = self.entries.get(name) if self.entries is not None else None
        observed = ObservedClient(self.client)
        observed.cancel_requested = self.cancel_requested
        try:
            checkpoint(observed)
            leaf = name.rsplit('/', 1)[-1]
            if operation in (create_file, create_directory, remove_directory, delete_file, replace_file, rename_overwrite):
                snapshot = self.allocation.prepare(
                    observed, self.drive, self.chains, self.metadata,
                    confirmed_metadata=self.media.snapshot if self.media is not None else None)
                operation(observed, self.drive, leaf, *args, journal, verified_snapshot=snapshot, directory_start=directory_start)
            else:
                self.refresh(force=False)
                if 360 not in self.metadata:
                    self.accept_space(observed.read_sector(self.drive, 360))
                operation(observed, self.drive, leaf, *args, journal, mount_metadata=dict(self.metadata), directory_start=directory_start)
            self.allocation.committed(observed.sectors)
            if operation is rename_overwrite:
                self.cache.clear()
                self.sizes.clear()
                self.chains.clear()
            # Publish only after the complete operation, including readback,
            # succeeded. Reuse those actual sector images, never reread for UI.
            updated_metadata = dict(self.metadata)
            updated_metadata.update(observed.sectors)
            directory = b''.join(updated_metadata[n] for n in range(361, 369))
            self.accept_entries(parse_directory(directory), directory_images=updated_metadata)
            self.accept_space(updated_metadata[360])
            self.metadata = updated_metadata
            succeeded = True
            if self.media is not None: self.media.remember()
        except CopyCancelled:
            succeeded = True
            # Only free data sectors may have changed; no allocation/publication.
            logging.info('COPY cancelled before metadata commit; directory and allocation unchanged')
            raise
        except PlanningSpaceError:
            succeeded = True  # Planning failed before writes; the old file is intact.
            raise
        except Exception as exc:
            if isinstance(exc, FileChainError) and not observed.write_attempted:
                # An allocation/format refusal is not a failed disk write or
                # evidence of a media change. Keep the directory readable.
                succeeded = True
                self.allocation.invalidate()
                self.chains.clear()
                message = f'operation refused before any write: {exc}; directory remains readable'
                logging.error('AUDIT: %s', message)
                self.error(errno.EIO, message)
            if self.media is not None and not observed.write_attempted:
                logging.warning('MEDIA: operation refused before any write: %s', exc)
                self.media.read_failed(exc)
                self.error(errno.EIO, self.media.error)
            # An uncertain metadata write must never be automatically retried.
            self.failed = True
            logging.exception('Mutation failed; remount only after inspecting disk and journal %s', journal)
            self.error(errno.EIO)
        finally:
            if not succeeded:
                self.allocation.invalidate()
                self.entries = None
                self.metadata.clear()
                self.directory_checked.clear()
                self.space_cache = None
                self.cache.clear()
                self.sizes.clear()
                self.chains.clear()
            elif operation in (delete_file, replace_file) and old_entry is not None:
                self.cache.pop(self.content_key(old_entry), None)
                self.sizes.pop(self.content_key(old_entry), None)
                self.chains.pop(self.content_key(old_entry), None)

    def getattr(self, path, fh=None):
        result = dict(st_uid=os.getuid(), st_gid=os.getgid(), st_atime=0, st_mtime=0, st_ctime=0)
        if path == '/':
            return dict(result, st_mode=stat.S_IFDIR|0o700, st_nlink=2, st_size=0)
        if self.media is not None and self.media.error: self.check_media()
        name = self.name(path)
        pending = self.pending(name)
        if pending:
            size = len(pending['data'])
            locked = False if pending['new'] else self.entry(name).locked
        else:
            entry = self.entry(name)
            if entry.directory:
                return dict(result, st_mode=stat.S_IFDIR|(0o555 if entry.locked else 0o755), st_nlink=2, st_size=1024)
            # A directory already stores the sector count. Do not walk every
            # file chain merely to paint a panel. open() reads and validates
            # the contents and caches the exact size before returning a handle.
            size = (self.file_size(entry) if self.exact_sizes else
                    self.sizes.get(self.content_key(entry), entry.sectors * 125))
            locked = entry.locked
        return dict(result, st_mode=stat.S_IFREG|(0o444 if locked else 0o644), st_nlink=1, st_size=size)

    def readdir(self, path, fh):
        self.check_media()
        self.refresh(force=False)
        prefix = ''
        if path != '/':
            name = self.name(path)
            if not self.entry(name).directory: self.error(errno.ENOTDIR)
            self.load_directory(name)
            prefix = name + '/'
        names = set(self.entries) | {h['name'] for h in self.handles.values() if h['new'] and self.handle_current(h)}
        result = ['.', '..'] + sorted(n[len(prefix):] for n in names if n.startswith(prefix) and '/' not in n[len(prefix):])
        if self.media is not None:
            self.media.listing.completed(self.media.clock(), self.media.checked, self.media.interval)
        return result

    def mkdir(self, path, mode):
        if self.check_media(force=True):
            self.error(errno.ESTALE, 'disk changed; refresh and retry')
        name = self.name(path)
        self.refresh(force=False)
        self.parent_start(name, writable=True)
        if name in self.entries or self.pending(name): self.error(errno.EEXIST)
        if self.statfs('/')['f_blocks'] != 708:
            self.error(errno.EOPNOTSUPP, 'mkdir requires MyDOS SD (708 data sectors)')
        self.mutation(create_directory, name)
        return 0

    def rmdir(self, path):
        if self.check_media(force=True):
            self.error(errno.ESTALE, 'disk changed; refresh and retry')
        name = self.name(path)
        entry = self.entry(name)
        if not entry.directory: self.error(errno.ENOTDIR)
        self.load_directory(name)
        self.busy(name)
        if entry.locked: self.error(errno.EACCES)
        if any(n.startswith(name+'/') for n in self.entries): self.error(errno.ENOTEMPTY)
        self.mutation(remove_directory, name)
        return 0

    def open(self, path, flags):
        read_only = not flags & (os.O_ACCMODE | os.O_TRUNC | os.O_CREAT | os.O_APPEND)
        self.check_media(force=True, directory_path=path if read_only else None)
        name = self.name(path)
        entry = self.entry(name)
        if entry.directory: self.error(errno.EISDIR)
        writable = (flags & os.O_ACCMODE) in (os.O_WRONLY, os.O_RDWR)
        if self.pending(name): self.error(errno.EBUSY, 'file is open for writing; close it first')
        if writable:
            self.ensure_writable()
            self.parent_start(name, writable=True)
            if self.failed: self.error(errno.EIO, 'mount stopped after a failed transaction; inspect journal before remounting')
            if entry.locked: self.error(errno.EACCES, 'Atari file is locked; unlock via MC Chmod')
            self.busy(name)
        truncated = writable and bool(flags & os.O_TRUNC)
        if read_only and not self.exact_sizes:
            data = ReadStream(self.stream_contents(name, path))
            data.advance()
        else:
            data = b'' if truncated else self.contents(name)
        self.serial += 1
        self.handles[self.serial] = dict(name=name, new=False,
            writable=writable, dirty=truncated, error=False, epoch=self.media.epoch if self.media else 0,
            append=bool(flags & os.O_APPEND), data=bytearray(data) if writable else data)
        return self.serial

    def create(self, path, mode, fi=None):
        self.check_media(force=True)
        self.ensure_writable()
        name = self.name(path)
        if self.failed: self.error(errno.EIO, 'mount stopped after a failed transaction; inspect journal before remounting')
        self.refresh(force=False)
        self.parent_start(name, writable=True)
        if name in self.entries or self.pending(name): self.error(errno.EEXIST)
        self.serial += 1
        self.handles[self.serial] = dict(name=name, new=True, writable=True, dirty=True, epoch=self.media.epoch if self.media else 0, append=False, data=bytearray(), error=False)
        return self.serial

    def read(self, path, size, offset, fh):
        self.check_media()
        try:
            self.entry(self.name(path))
        finally:
            self.validate_handle(self.handles[fh])
        data = self.handles[fh]['data']
        return data.read(size, offset) if isinstance(data, ReadStream) else bytes(data[offset:offset+size])

    def write(self, path, data, offset, fh):
        handle = self.handles[fh]
        self.validate_handle(handle)
        if not handle.get('writable'): self.error(errno.EACCES)
        if handle['error'] or self.failed: self.error(errno.EIO)
        if not handle['new'] and self.entry(handle['name']).locked: self.error(errno.EACCES, 'Atari file is locked; unlock via MC Chmod')
        if handle.get('append'): offset = len(handle['data'])
        if offset < 0 or offset+len(data) > MAX_SIZE:
            handle['error'] = True
            self.error(errno.EFBIG)
        buf = handle['data']
        if offset+len(data) > len(buf): buf.extend(bytes(offset+len(data)-len(buf)))
        buf[offset:offset+len(data)] = data
        handle['dirty'] = True
        return len(data)

    def truncate(self, path, length, fh=None):
        if self.failed: self.error(errno.EIO, 'mount stopped after a failed transaction; inspect journal before remounting')
        if not 0 <= length <= MAX_SIZE: self.error(errno.EFBIG)
        handle = self.handles.get(fh) if fh is not None else self.pending(self.name(path))
        if handle is None:
            owned = self.open(path, os.O_RDWR)
            try:
                self.truncate(path, length, owned)
                self.flush(path, owned)
            finally:
                self.release(path, owned)
            return 0
        self.validate_handle(handle)
        if not handle.get('writable'): self.error(errno.EACCES)
        if handle.get('error'): self.error(errno.EIO)
        if not handle['new'] and self.entry(handle['name']).locked: self.error(errno.EACCES, 'Atari file is locked; unlock via MC Chmod')
        buf = handle['data']
        if length != len(buf):
            del buf[length:]
            if length > len(buf): buf.extend(bytes(length-len(buf)))
            handle['dirty'] = True
        return 0

    def flush(self, path, fh):
        handle = self.handles[fh]
        self.validate_handle(handle)
        if handle.get('error'): self.error(errno.EIO)
        if handle.get('dirty'):
            try:
                self.mutation(create_file if handle['new'] else replace_file,
                              handle['name'], bytes(handle['data']), handle=handle)
            except OSError:
                handle['error'] = True
                raise
            handle['new'] = False
            handle['dirty'] = False
            key = self.content_key(self.entry(handle['name']))
            self.cache[key] = bytes(handle['data'])
            self.sizes[key] = len(handle['data'])
        return 0

    def fsync(self, path, datasync, fh):
        return self.flush(path, fh)

    def release(self, path, fh):
        # Commit only through flush/fsync, where errors can reach the caller.
        self.handles.pop(fh, None)
        return 0

    def busy(self, name):
        if any((h['name'] == name or h['name'].startswith(name+'/')) and self.handle_current(h) for h in self.handles.values()): self.error(errno.EBUSY, 'file has an open handle; close it before changing it')

    def rename(self, old, new):
        if self.check_media(force=True):
            self.error(errno.ESTALE, 'disk changed; refresh and retry')
        name, target = self.name(old), self.name(new)
        if self.parent_start(name, writable=True) != self.parent_start(target, writable=True):
            self.error(errno.EXDEV, 'move between directories requires copy followed by delete')
        # The verified rename freshly checks the target against mount metadata.
        entry = self.entry(name)
        self.busy(name)
        if entry.locked: self.error(errno.EACCES, 'Atari file is locked; unlock via MC Chmod')
        if name == target: return 0
        self.busy(target)
        if target in self.entries:
            if entry.directory or self.entry(target).directory: self.error(errno.EISDIR)
            if self.entry(target).locked: self.error(errno.EACCES, 'target is locked; unlock via MC Chmod')
            self.mutation(rename_overwrite, name, target.rsplit('/', 1)[-1])
        else:
            self.mutation(rename_file, name, target.rsplit('/', 1)[-1])
        return 0

    def chmod(self, path, mode):
        if self.check_media(force=True):
            self.error(errno.ESTALE, 'disk changed; refresh and retry')
        name = self.name(path)
        pending = self.pending(name)
        if pending and pending.get('dirty'): self.error(errno.EBUSY, 'file has unsaved changes; save and close it first')
        if self.failed: self.error(errno.EIO, 'mount stopped after a failed transaction; inspect journal before remounting')
        entry = self.entry(name)
        locked = not bool(mode & 0o222)
        # Only the DOS lock bit is represented. MC often reapplies permissions
        # without changing it. Exclusive mount ownership makes this a no-op.
        if entry.locked == locked:
            return 0
        self.mutation(set_locked, name, locked)
        return 0

    def unlink(self, path):
        if self.check_media(force=True):
            self.error(errno.ESTALE, 'disk changed; refresh and retry')
        name = self.name(path)
        self.refresh(force=False)
        self.busy(name)
        if self.entry(name).directory: self.error(errno.EISDIR)
        if self.entry(name).locked: self.error(errno.EACCES, 'Atari file is locked; unlock via MC Chmod')
        self.mutation(delete_file, name)
        return 0

    def utimens(self, path, times=None):
        # DOS2 has no timestamps; copy programs may request them.
        self.getattr(path)
        return 0

    def statfs(self, path):
        self.check_media()
        if self.space_cache is not None:
            return dict(self.space_cache)
        self.accept_space(self.client.read_sector(self.drive, 360))
        return dict(self.space_cache)

    def accept_space(self, vtoc):
        if len(vtoc) != 128 or vtoc[0] != 2 or int.from_bytes(vtoc[1:3], 'little') not in (707, 708, 1010, 1011):
            raise MediaLayoutError(vtoc, read_only=False,
                                   reason='This allocation layout is not supported in read/write mode')
        self.metadata[360] = bytes(vtoc)
        free = int.from_bytes(vtoc[3:5], 'little')
        from allocation_map import enhanced
        if enhanced(vtoc):
            extra = self.client.read_sector(self.drive, 1024)
            if len(extra) != 128: self.error(errno.EIO, 'invalid extended VTOC')
            self.metadata[1024] = extra
            free += int.from_bytes(extra[122:124], 'little')
        self.space_cache = dict(f_bsize=125, f_frsize=125, f_blocks=int.from_bytes(vtoc[1:3], 'little'), f_bfree=free, f_bavail=free, f_namemax=12)
        return dict(self.space_cache)


class ObservedClient:
    """Record metadata already read/written by a verified transaction.

    This is observation only: every request still reaches the real client.
    The caller publishes these images only on successful transaction return.
    """
    def __init__(self, client):
        self.client = client
        self.sectors = {}
        self.write_attempted = False

    def __getattr__(self, name):
        method = getattr(self.client, name)
        if name == 'write_sectors_verified':
            def verified_batch(drive, sector, blocks):
                blocks = list(blocks)
                self.write_attempted = True
                result = method(drive, sector, blocks)
                self.sectors.update({sector+i: bytes(data) for i, data in enumerate(blocks)})
                return result
            return verified_batch
        if name == 'write_sector_verified':
            def verified(drive, sector, data):
                self.write_attempted = True
                result = method(drive, sector, data)
                self.sectors[sector] = bytes(data)
                return result
            return verified
        return method

    def read_sector(self, drive, sector):
        data = self.client.read_sector(drive, sector)
        self.sectors[sector] = data
        return data

    def read_sectors(self, drive, sector):
        data = self.client.read_sectors(drive, sector)
        for offset in range(0, len(data), 128):
            self.sectors[sector+offset//128] = data[offset:offset+128]
        return data

    def write_sector(self, drive, sector, data):
        self.write_attempted = True
        result = self.client.write_sector(drive, sector, data)
        self.sectors[sector] = bytes(data)
        return result

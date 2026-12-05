"""Choose a writable implementation or a read-only reader per inserted disk.

Mode changes invalidate external handles. A failed write remains fail-stop even
when a different disk is inserted; switching readers never clears that state.
"""
import errno
import logging
import os
import stat
import time

from metadata_checks import ListingChecks
from filesystem import DiskFS
from readonly import ReadOnlyDiskFS, layout
from allocation_map import capacity
from media_info import MediaNotReady, DirectoryRepresentationError


class AdaptiveDiskFS:
    mutations = {'create', 'write', 'truncate', 'unlink', 'rename', 'mkdir', 'rmdir',
                 'chmod', 'chown', 'utimens', 'symlink', 'link', 'mknod', 'setxattr', 'removexattr'}
    handle_calls = {'read', 'write', 'flush', 'fsync', 'release'}
    supported = mutations | handle_calls | {'getattr', 'readdir', 'open', 'statfs', 'access'}

    def __init__(self, client, drive, journals, *, media_interval=5, clock=time.monotonic, exact_sizes=True):
        self.client, self.drive, self.journals = client, drive, journals
        self.exact_sizes = exact_sizes
        self.interval = 5 if media_interval is None else media_interval
        self.clock = clock
        self.checked = float('-inf')
        self.listing = ListingChecks()
        self.backend = None
        self.key = None
        self.generation = 0
        self.serial = 0
        self.handles = {}
        self.cancel_requested = lambda: False
        self.failed = False
        self.last_error = None
        self.reason = ''

    def __getattr__(self, name):
        if name not in self.supported:
            raise AttributeError(name)
        return lambda *args, **kwargs: self._dispatch_backend(name, *args, **kwargs)

    def check_media(self, force=False, *, directory_path=None):
        if not force and not self.listing.due(self.clock(), self.checked, self.interval):
            if self.last_error:
                raise MediaNotReady(self.last_error)
            return False
        try:
            confirmed_root = None
            snapshot = None
            if isinstance(self.backend, DiskFS):
                monitor = self.backend.media
                if not monitor.error and not monitor.unavailable:
                    snapshot = monitor.snapshot
            elif isinstance(self.backend, ReadOnlyDiskFS) and not self.backend.media_error:
                if self.backend.metadata:
                    snapshot = self.backend.metadata[360] + self.backend.metadata[361]
            verify = getattr(self.client, 'verify_metadata', None)
            if snapshot is not None and verify is not None:
                try:
                    verify(self.drive, 360, snapshot)
                except ValueError:
                    pass
                else:
                    confirmed_root = snapshot
            vtoc = confirmed_root[:128] if confirmed_root is not None else self.client.read_sector(self.drive, 360)
            fmt = layout(vtoc)  # Unknown layouts are not guessed.
            try:
                capacity(vtoc)
                writable = True
                reason = 'supported allocation layout'
            except ValueError:
                writable = False
                reason = 'layout supported for reading only'
            status = getattr(self.client, 'read_drive_status', None)
            if writable and status is not None:
                drive_status = status(self.drive)
                if len(drive_status) != 4:
                    raise ValueError('invalid drive status length')
                if drive_status[0] & 8:
                    writable = False
                    reason = 'physical write protection'
            key = (vtoc[0], fmt.capacity, writable)
            changed = self.key is not None and key != self.key
            if self.backend is None or key != self.key:
                if self.backend is not None:
                    self.failed |= getattr(self.backend, 'failed', False)
                backend = (DiskFS if writable else ReadOnlyDiskFS)(
                    self.client, self.drive, self.journals, media_interval=self.interval,
                    exact_sizes=self.exact_sizes)
                if not writable:
                    backend.clock = self.clock
                else:
                    backend.media.clock = self.clock
                self.backend = backend
                self.key = key
                self.generation += 1
                self.reason = reason
                logging.info('MEDIA MODE: %s (%s)', 'read/write' if writable else 'read-only', reason)
            self.backend.cancel_requested = self.cancel_requested
            try:
                # Passive navigation checks the root fingerprint. Forced
                # reads confirm their ancestors; writes confirm all loaded children.
                changed = self.backend.check_media(force=force, confirmed_root=confirmed_root,
                                                   prefetched_vtoc=vtoc, directory_path=directory_path) or changed
            except MediaNotReady:
                # A readable directory can use names/flags or nesting unsupported
                # by the writer. Try the broader reader without altering disk data.
                if not isinstance(self.backend, DiskFS) or self.backend.media.unavailable:
                    raise
                self.use_readonly_directory_reader()
                changed = True
            self.last_error = None
            return changed
        except (OSError, RuntimeError, ValueError) as exc:
            # Any unavailable/unknown disk invalidates handles, without forgetting
            # a fail-stop decision from an earlier transaction.
            self.generation += 1
            if self.backend is not None:
                self.failed |= getattr(self.backend, 'failed', False)
            self.backend = None
            self.key = None
            message = str(exc)
            if message != self.last_error:
                logging.warning('MEDIA: %s', message)
            self.last_error = message
            raise MediaNotReady(message) from exc
        finally:
            self.checked = self.clock()

    def use_readonly_directory_reader(self):
        reader = ReadOnlyDiskFS(self.client, self.drive, self.journals,
                                media_interval=self.interval, clock=self.clock,
                                exact_sizes=self.exact_sizes)
        reader.cancel_requested = self.cancel_requested
        reader.check_media(force=True)
        self.failed |= self.backend.failed
        self.backend = reader
        self.generation += 1
        self.reason = 'directory representation supported for reading only'
        logging.warning('MEDIA MODE: read-only (%s)', self.reason)

    def _dispatch_backend(self, operation, *args, **kwargs):
        if operation == 'getattr' and args[0] == '/':
            return dict(st_mode=stat.S_IFDIR | 0o755, st_nlink=2, st_size=0,
                        st_uid=os.getuid(), st_gid=os.getgid(), st_atime=0, st_mtime=0, st_ctime=0)
        if operation == 'release':
            stored = self.handles.pop(args[-1], None)
            if stored is None:
                return 0
            backend, generation, local = stored
            return backend.release(args[0], local)
        if operation in ('flush', 'fsync'):
            stored = self.handles.get(args[-1])
            if stored is None or stored[:2] != (self.backend, self.generation):
                raise OSError(errno.ESTALE, 'disk or access mode changed; reopen file')
            backend, _, local = stored
            if isinstance(backend, ReadOnlyDiskFS):
                if local not in backend.handles or backend.handles[local][0] != backend.epoch:
                    raise OSError(errno.ESTALE, 'disk changed; reopen file')
                return 0
            handle = backend.handles.get(local)
            if handle is not None and not handle.get('writable', False):
                return backend.flush(args[0], local)
        mutating = operation in self.mutations or (operation == 'open' and args[1] & os.O_ACCMODE != os.O_RDONLY)
        force = mutating or operation in ('open', 'flush', 'fsync')
        read_open = operation == 'open' and not args[1] & (os.O_ACCMODE | os.O_TRUNC | os.O_APPEND | os.O_CREAT)
        changed = self.check_media(force=force, directory_path=args[0] if read_open else None)
        if mutating and changed:
            raise OSError(errno.ESTALE, 'disk or access mode changed; refresh and retry')
        if mutating and (self.failed or getattr(self.backend, 'failed', False)):
            raise OSError(errno.EIO, 'mount stopped after an uncertain write; inspect journal and remount')
        if mutating and isinstance(self.backend, ReadOnlyDiskFS):
            raise OSError(errno.EROFS, self.reason)
        if operation in self.handle_calls:
            stored = self.handles.get(args[-1])
            if stored is None or stored[:2] != (self.backend, self.generation):
                raise OSError(errno.ESTALE, 'disk or access mode changed; reopen file')
            args = (*args[:-1], stored[2])
        elif operation == 'truncate' and len(args) > 2 and args[2] is not None:
            stored = self.handles.get(args[2])
            if stored is None or stored[:2] != (self.backend, self.generation):
                raise OSError(errno.ESTALE, 'disk or access mode changed; reopen file')
            args = (args[0], args[1], stored[2])
        self.backend.cancel_requested = lambda: self.cancel_requested()
        try:
            if operation == 'access' and isinstance(self.backend, DiskFS):
                self.backend.getattr(args[0])
                result = 0
            elif operation == 'fsync' and isinstance(self.backend, ReadOnlyDiskFS):
                result = 0
            elif operation == 'open' and isinstance(self.backend, ReadOnlyDiskFS):
                result = self.backend.call_after_media_check(operation, *args, **kwargs)
            elif isinstance(self.backend, DiskFS) and operation in {
                    'create', 'open', 'chmod', 'rename', 'unlink', 'mkdir', 'rmdir'}:
                # Reuse the dispatcher's check once; transaction checks remain.
                result = self.backend.call_after_media_check(operation, *args, **kwargs)
            else:
                result = getattr(self.backend, operation)(*args, **kwargs)
        except DirectoryRepresentationError:
            # Cold children are now parsed on entry, not at mount time. Retain
            # the former read-only fallback, but never replay a write/handle.
            self.use_readonly_directory_reader()
            if operation in self.handle_calls or operation == 'truncate':
                raise OSError(errno.ESTALE, 'access mode changed; reopen the file')
            if mutating:
                raise OSError(errno.EROFS, self.reason)
            result = getattr(self.backend, operation)(*args, **kwargs)
        if operation in ('open', 'read'):
            # A completed stream confirms root and ancestors before its tail.
            # Reuse that confirmation for trailing stat/list callbacks.
            checked = (self.backend.media.checked if isinstance(self.backend, DiskFS)
                       else self.backend.checked)
            self.checked = max(self.checked, checked)
        if operation == 'readdir':
            self.listing.completed(self.clock(), self.checked, self.interval)
        if operation in ('open', 'create'):
            self.serial += 1
            self.handles[self.serial] = (self.backend, self.generation, result)
            return self.serial
        return result


def _forward(operation):
    def call(self, *args, **kwargs):
        return self._dispatch_backend(operation, *args, **kwargs)
    call.__name__ = operation
    return call


# Concrete methods must precede fuse.Operations in the MRO; __getattr__ alone
# would let its default implementations swallow readdir/getattr/write calls.
for _operation in AdaptiveDiskFS.supported:
    setattr(AdaptiveDiskFS, _operation, _forward(_operation))

"""Activity-driven media checks; no background serial traffic."""
import logging
import time

from dos2 import parse_directory
from media_info import MediaLayoutError, MediaNotReady, error_detail, media_diagnosis
from metadata_checks import ListingChecks


class MediaMonitor:
    def __init__(self, fs, interval, clock=time.monotonic):
        self.fs = fs
        self.interval = interval
        self.clock = clock
        self.checked = float('-inf')
        self.snapshot = None
        self.unavailable = False
        self.error = None
        self.epoch = 0
        self.listing = ListingChecks()

    def remember(self):
        fs = self.fs
        if all(n in fs.metadata for n in range(360, 369)):
            self.snapshot = b''.join(fs.metadata[n] for n in range(360, 369))
            self.checked = self.clock()

    def invalidate(self, reason):
        fs = self.fs
        self.epoch += 1
        fs.entries = None
        fs.metadata.clear()
        fs.directory_checked.clear()
        fs.cache.clear()
        fs.chains.clear()
        fs.sizes.clear()
        fs.file_errors.clear()
        fs.space_cache = None
        fs.allocation.invalidate()
        logging.warning('MEDIA: %s; discarded old disk caches and invalidated open handles', reason)

    def check(self, force=False, *, confirmed_root=None, prefetched_vtoc=None, directory_path=None):
        fs = self.fs
        if not force and confirmed_root is None and prefetched_vtoc is None and not self.listing.due(self.clock(), self.checked, self.interval):
            if self.error: raise MediaNotReady(self.error)
            return False
        changed = False
        try:
            if self.snapshot is not None and not self.unavailable:
                verify = getattr(fs.client, 'verify_metadata', None)
                if confirmed_root == self.snapshot:
                    if self.error: raise MediaNotReady(self.error)
                    if fs.children_unchanged(include_directories=force, directory_path=directory_path):
                        return False
                    changed = True
                    confirmed_root = None  # A child changed; recapture the root too.
                elif verify is not None:
                    try:
                        verify(fs.drive, 360, self.snapshot)
                    except ValueError:
                        changed = True
                    else:
                        if self.error: raise MediaNotReady(self.error)
                        if fs.children_unchanged(include_directories=force, directory_path=directory_path):
                            return False
                        changed = True
                else:
                    current = fs.client.read_sector(fs.drive, 360) + fs.client.read_sectors(fs.drive, 361)
                    changed = current != self.snapshot
                    if not changed:
                        if self.error: raise MediaNotReady(self.error)
                        if fs.children_unchanged(include_directories=force, directory_path=directory_path):
                            return False
                        changed = True
            # Initial load, changed checksum, or recovery after a read failure.
            # Fetch and confirm one coherent metadata image before publishing it.
            vtoc = (confirmed_root[:128] if confirmed_root is not None else
                    prefetched_vtoc if prefetched_vtoc is not None else fs.client.read_sector(fs.drive, 360))
            directory = (confirmed_root[128:] if confirmed_root is not None else
                         fs.client.read_sectors(fs.drive, 361))
            current = vtoc + directory
            if len(vtoc) != 128 or len(directory) != 1024:
                raise ValueError('short metadata read')
            verify = getattr(fs.client, 'verify_metadata', None)
            if confirmed_root == current:
                pass  # The adaptive dispatcher has just confirmed these bytes.
            elif verify is not None:
                verify(fs.drive, 360, current)
            elif fs.client.read_sector(fs.drive, 360) + fs.client.read_sectors(fs.drive, 361) != current:
                raise ValueError('disk changed while reading its directory')
            changed = changed or self.unavailable or (self.snapshot is not None and current != self.snapshot)
            if changed:
                self.invalidate('disk changed or reinserted')
            self.snapshot = current
            self.unavailable = False
            self.error = None
            try:
                entries = parse_directory(directory)
                fs.accept_space(vtoc)
                fs.accept_entries(entries)
                fs.metadata.update({361+i: directory[i*128:(i+1)*128] for i in range(8)})
            except (ValueError, OSError) as exc:
                detail = error_detail(exc)
                if not isinstance(exc, MediaLayoutError):
                    detail = media_diagnosis(vtoc, read_only=False, reason=detail)
                self.error = f'{detail}; insert a supported disk and refresh the panel'
                logging.warning('MEDIA: %s', self.error)
                raise MediaNotReady(self.error) from exc
            logging.info('MEDIA: directory loaded for D%s (%s files)', fs.drive, len(entries))
            return changed
        except MediaNotReady:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            if not self.unavailable:
                self.invalidate('disk unavailable or metadata read failed')
            self.unavailable = True
            message = (f'Disk metadata could not be read/confirmed: {error_detail(exc)}; '
                       'format not identified. Insert a disk and refresh the panel')
            if message != self.error:
                logging.warning('MEDIA: %s', message)
            self.error = message
            raise MediaNotReady(self.error) from exc
        finally:
            self.checked = self.clock()

    def read_failed(self, exc):
        # Keep the fingerprint so a replacement can be detected, but stop
        # hammering an unsupported file chain on every getattr callback.
        if self.error is None:
            self.invalidate('file-chain validation/read failed')
            self.error = f'unsupported or changed disk: {exc}; insert a supported disk and refresh the panel'
            self.unavailable = isinstance(exc, (OSError, RuntimeError))
            logging.warning('MEDIA: %s', self.error)
            self.checked = float('-inf')

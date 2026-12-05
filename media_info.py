"""Conservative media diagnostics shared by read-only and read/write mounts.

Header matches identify a layout family, never the DOS brand or physical density.
No extra disk probes are issued merely to produce an error message.
"""
import errno


class MediaNotReady(OSError):
    """Recoverable disk state; the mount may remain alive until media changes."""
    def __init__(self, message):
        super().__init__(errno.EIO, message)


class DirectoryRepresentationError(MediaNotReady):
    """A lazily loaded child cannot be represented by the writable backend."""


class MediaLayoutError(OSError):
    """A rejected layout with its diagnosis already attached."""
    def __init__(self, vtoc, *, read_only, reason):
        super().__init__(errno.EIO, media_diagnosis(vtoc, read_only=read_only, reason=reason))


def error_detail(exc):
    return exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)


def describe_media(vtoc):
    if len(vtoc) != 128:
        return f'Sector 360 returned {len(vtoc)} bytes; expected 128; disk format not identified'
    code = vtoc[0]
    capacity = int.from_bytes(vtoc[1:3], 'little')
    free = int.from_bytes(vtoc[3:5], 'little')
    family = {
        (2, 707): 'DOS 2-compatible layout (also used by BiboDOS and MyDOS)',
        (2, 708): 'MyDOS-compatible single-density layout',
        (2, 1010): 'DOS 2.5-compatible enhanced-density layout',
        (2, 1011): 'DOS 2.5/BiboDOS-compatible enhanced-density layout',
        (3, 1027): 'MyDOS-compatible enhanced-density layout',
    }.get((code, capacity))
    if family is None:
        family = 'Unknown disk format'
        if not any(vtoc):
            family += ' (sector 360 is all zero; this does not establish that the disk is empty)'
    return (f'{family}; sector 360: VTOC code={code} (0x{code:02X}), '
            f'capacity={capacity}, primary free={free}. '
            'These header fields do not identify an exact DOS/version')


def media_diagnosis(vtoc, *, read_only, reason):
    message = f'{describe_media(vtoc)}. {reason}'
    if not read_only:
        message += ('. Read/write mode supports DOS 2/MyDOS SD and DOS 2.5 ED layouts (707/708/1010/1011 data sectors); '
                    'for MyDOS enhanced density, use the automatic read-only fallback or --read-only')
    return message

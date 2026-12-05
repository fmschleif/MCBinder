"""Cancellation only at completed-command boundaries, before metadata commit."""
import errno


class CopyCancelled(OSError):
    def __init__(self):
        super().__init__(errno.EINTR, 'copy cancelled before metadata commit; original file retained')


def checkpoint(client):
    check = getattr(client, 'cancel_requested', None)
    if check is not None and check():
        raise CopyCancelled()

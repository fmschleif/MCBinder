"""Concise FUSE refusal reporting without noisy desktop lookup probes."""
import errno
import logging
import re

MUTATIONS = {'create', 'write', 'truncate', 'flush', 'fsync', 'rename', 'unlink', 'chmod'}


def log_fuse_error(operation, values, error):
    code = error.errno or errno.EIO
    path = values[0] if values else '/'
    basename = str(path).rsplit('/', 1)[-1]
    loader_probe = basename == 'glibc-hwcaps' or re.fullmatch(r'lib[^/]+\.(?:so(?:\.[0-9]+)*|la)', basename) is not None
    invalid_lookup = not loader_probe and operation in ('getattr', 'open') and code == errno.EINVAL and not str(path).rsplit('/', 1)[-1].startswith('.')
    # Desktop/editor probes for invalid names, xattrs, etc. are expected.
    if not invalid_lookup and operation not in MUTATIONS and not (operation == 'open' and code in (errno.EACCES, errno.EBUSY, errno.EIO, errno.ESTALE)):
        return
    symbol = errno.errorcode.get(code, str(code))
    path = values[0] if values else '/'
    logging.warning('FUSE rejected %s %r: %s — %s', operation, path, symbol, error.strerror or str(error))

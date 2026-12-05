"""Optional timings: no extra disk/USB requests, no payload logging."""
import logging
import time


class TimedClient:
    def __init__(self, client):
        self.client = client

    def __getattr__(self, name):
        function = getattr(self.client, name)
        if name not in ('read_sector', 'read_sectors', 'read_sector_range', 'read_chain', 'read_chain_metadata', 'write_sector', 'write_sector_verified', 'verify_metadata', 'verify_directory', 'verify_chain', 'write_sectors_verified'):
            return function
        def measured(*args, **kwargs):
            start = time.monotonic()
            try:
                return function(*args, **kwargs)
            finally:
                logging.info('DISK %-12s D%s sector=%s %.3fs', name, args[0], args[1], time.monotonic()-start)
        return measured

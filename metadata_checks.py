"""Read-only metadata confirmation and bounded listing check deferral."""


def directory_matches(client, drive, sector, expected):
    verify = getattr(client, 'verify_directory', None)
    if verify is None:
        # Simulators and older non-protocol clients can compare full images.
        # A real client that advertises the method must support command 13;
        # protocol/transport failures are never silently retried as reads.
        return client.read_sectors(drive, sector) == expected
    try:
        verify(drive, sector, expected)
    except ValueError:
        return False
    return True


class ListingChecks:
    """Grant one post-listing interval per actual root check, never per stat.

    A slow directory read can outlast the normal polling interval. Completing
    that listing grants one interval for its trailing callbacks. Repeated
    listings cannot renew it until a real root check has taken place. Forced
    open/write checks bypass this scheduling completely.
    """
    def __init__(self):
        self.for_check = None
        self.until = float('-inf')

    def due(self, now, checked, interval):
        deadline = checked + interval
        if self.for_check == checked:
            deadline = max(deadline, self.until)
        return now >= deadline

    def completed(self, now, checked, interval):
        # A quick root listing must not consume the grace needed by the slow
        # child listing immediately following it.
        if now >= checked + interval and self.for_check != checked:
            self.for_check = checked
            self.until = now + interval

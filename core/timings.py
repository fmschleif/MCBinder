"""Wall-clock phase timings, including the link and SIO waits within each call."""
import time
from collections import defaultdict


class Timings:
    def __init__(self):
        self.seconds = defaultdict(float)
        self.started = time.monotonic()

    def call(self, phase, function, *args, **kwargs):
        start = time.monotonic()
        try:
            return function(*args, **kwargs)
        finally:
            self.seconds[phase] += time.monotonic() - start

    def report(self):
        return 'Timing (seconds, includes SIO/link waits):\n' + '\n'.join(
            f'  {phase}: {duration:.3f}' for phase, duration in self.seconds.items()
        ) + f'\n  total: {time.monotonic()-self.started:.3f}'

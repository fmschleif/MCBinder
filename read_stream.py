"""Buffered forward disk reader with local seek and sticky read failures."""
import errno

class ReadStream:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.data = bytearray()
        self.done = False
        self.error = None

    def advance(self):
        if self.error is not None:
            raise self.error
        if self.done:
            return
        try:
            self.data.extend(next(self.chunks))
        except StopIteration:
            self.done = True
        except Exception as exc:
            self.error = exc
            raise

    def read(self, size, offset):
        if size < 0 or offset < 0:
            raise OSError(errno.EINVAL, 'negative read range')
        if self.error is not None:
            raise self.error
        if size == 0:
            return b''
        while not self.done and len(self.data) < offset + size:
            self.advance()
        return bytes(self.data[offset:offset + size])

"""Adapter to the launcher's existing USB text/message protocol (Linux only)."""
import base64
import importlib.util
import os
import logging
from pathlib import Path
import time

try:
    from .payload_codec import decode as decode_payload
except ImportError:
    from payload_codec import decode as decode_payload

COMPRESSIBLE_READS = frozenset((1, 2, 3, 5, 6, 10, 11, 13))


def load_peer():
    path = Path(__file__).resolve().parent / 'mc_peer.py'
    spec = importlib.util.spec_from_file_location('joymc_launcher_peer', path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Cannot load launcher transport: {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JoybridgeTransport:
    def __init__(self, device, timeout=60.0, reset=True, verbose=False, compression='off'):
        if timeout <= 0:
            raise ValueError('timeout must be positive')
        if compression not in ('off', 'rle', 'sampled'):
            raise ValueError('compression must be off, rle or sampled')
        self.compression = compression
        self._compression_supported = None
        peer = load_peer()
        self.timeout = timeout
        self.fd = None
        if reset:
            _, self.fd, self.link = peer.hard_sync(device, verbose=verbose)
        else:
            self.fd = peer.open_serial(device)
            self.link = peer.Link(self.fd, verbose=verbose)
        try:
            self.link.command('S', 'OK S', timeout=5.0)
            info = self._command('?', 'OK ?', time.monotonic() + 5.0)
            self.batch_size = 384 if any('slavebatch=384' in line for line in info) else 64
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _command(self, command, ok, deadline):
        self.link.write_line(command)
        lines = []
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('Joybridge timeout; restart bridge and Atari reader')
            try:
                line = self.link.read_line(left)
            except TimeoutError as exc:
                phase = ('sending request frame' if command.startswith('T') else
                         'finishing request turnaround' if command == 'U' else
                         'waiting for reply' if command == 'R' else command)
                raise TimeoutError(f'Joybridge timeout while {phase} ({command[:1]}). '
                                   'Restart the bridge and load the current Atari reader XEX.') from exc
            if line == ok:
                return lines
            if line.startswith('ERR') or line == 'X':
                raise RuntimeError(f'Joybridge rejected {command!r}: {line}')
            lines.append(line)
            if len(lines) > 256:
                raise RuntimeError('Too many Joybridge response lines')

    def exchange(self, request, response_len):
        mode = getattr(self, 'compression', 'off')
        if (mode == 'off' or len(request) < 6 or request[:2] != b'JM'
                or request[2] not in COMPRESSIBLE_READS):
            return self._exchange_wire(request, response_len)
        feature = 1 if mode == 'rle' else 2
        supported = getattr(self, '_compression_supported', None)
        if supported is None:
            reply = self._exchange_wire(b'JM\x10'+request[3:4]+b'\0\0', 13)
            if reply == b'JM\x81\x7e\0\0\0':
                supported = 0
            elif (len(reply) == 13 and reply[:7] == b'JM\x90\0\0\0\6'
                  and reply[7:10] == b'JR\1'
                  and int.from_bytes(reply[11:13], 'little') >= 8199):
                supported = reply[10]
            else:
                raise RuntimeError('Invalid compression capability reply; restart the reader')
            self._compression_supported = supported
            logging.info('LINK compression requested=%s reader_features=0x%02x', mode, supported)
            if not supported & feature:
                logging.info('Reader does not support %s compression; using original replies', mode)
        if not supported & feature:
            return self._exchange_wire(request, response_len)
        if not 1 <= response_len <= 8199:
            raise ValueError('compressed reply bound must be 1..8199')
        flagged = request[:2]+bytes([request[2] | (0x80 if mode == 'rle' else 0xc0)])+request[3:]
        packet = self._exchange_wire(flagged, response_len+6)
        try:
            result = decode_payload(packet, max_length=response_len)
        except ValueError as exc:
            raise RuntimeError(f'Invalid compressed JoyMC reply: {exc}') from exc
        if getattr(self, 'timing', False):
            logging.info('LINK payload cmd=%d codec=%s mode=%s wire=%d decoded=%d', request[2], mode,
                         'rle' if packet[3] else 'raw', len(packet), len(result))
        return result

    def _exchange_wire(self, request, response_len):
        log_command = request[2] & 0x3f if request[:2] == b'JM' and request[2] & 0x80 else request[2]
        started = time.monotonic()
        deadline = started + self.timeout
        first_data = None
        batch = getattr(self, 'batch_size', 64) if len(request) > 64 else 64
        command = 'B' if batch > 64 else 'T'
        for offset in range(0, len(request), batch):
            self._command(command + base64.b64encode(request[offset:offset+batch]).decode('ascii'), 'OK ' + command, deadline)
        self._command('U', 'OK U', deadline)
        sent = time.monotonic()
        result = bytearray()
        receive_calls = 0
        receive_seconds = 0.0
        host_gap = 0.0
        max_host_gap = 0.0
        previous_reply = sent
        while True:
            before_receive = time.monotonic()
            gap = before_receive - previous_reply
            host_gap += gap
            max_host_gap = max(max_host_gap, gap)
            lines = self._command('R', 'OK R', deadline)
            previous_reply = time.monotonic()
            receive_calls += 1
            receive_seconds += previous_reply - before_receive
            turn = False
            for line in lines:
                if line.startswith('D'):
                    if first_data is None:
                        first_data = time.monotonic()
                    try:
                        block = base64.b64decode(line[1:], validate=True)
                    except ValueError as exc:
                        raise RuntimeError('Invalid Joybridge base64') from exc
                    if turn or len(block) > 64 or len(result) + len(block) > response_len:
                        raise RuntimeError('Invalid/oversized Joybridge reply')
                    result.extend(block)
                elif line == 'T':
                    turn = True
            if turn:
                if getattr(self, 'timing', False):
                    done = time.monotonic()
                    first = first_data if first_data is not None else done
                    logging.info('LINK cmd=%s bytes=%s send=%.3fs first-reply=%.3fs remainder=%.3fs total=%.3fs',
                                 log_command, len(result), sent-started, first-sent, done-first, done-started)
                    # R includes USB, bridge work, physical exchange and ACKs;
                    # it is not a measurement of the wire speed alone.
                    logging.info('LINK RX cmd=%s calls=%s command-time=%.3fs host-gaps=%.6fs max-host-gap=%.6fs',
                                 log_command, receive_calls, receive_seconds, host_gap, max_host_gap)
                if getattr(self, 'timing', False) and getattr(self, 'batch_size', 64) > 64:
                    stats = self._command('?', 'OK ?', time.monotonic() + 5.0)
                    for line in stats:
                        if line.startswith('# fw='):
                            logging.info('LINK STATS cmd=%s %s', log_command, line[2:])
                return bytes(result)

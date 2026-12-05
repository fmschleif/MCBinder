"""Standard 19200-baud 1050 SIO transactions. Never retry a command."""
import time


def checksum(data):
    value = 0
    for byte in data:
        value += byte
        value = (value & 255) + (value >> 8)
    return value


class SIOError(RuntimeError):
    def __init__(self, phase, message, ambiguous=False):
        super().__init__(f'{phase}: {message}')
        self.phase, self.ambiguous = phase, ambiguous


class SIOHost:
    def __init__(self, wire, log=lambda **kw: None, sleep=time.sleep):
        self.wire, self.log, self.sleep = wire, log, sleep
        self.failed = False
        self.number = 0

    def transact(self, drive, command, sector=0, payload=b'', length=None):
        if self.failed:
            raise SIOError('session', 'Session stopped after error; reopen deliberately')
        if not isinstance(drive, int) or not 1 <= drive <= 8:
            raise ValueError('Drive must be 1..8')
        if command not in (0x53, 0x52, 0x57, 0x21, 0x22):
            raise ValueError('Unsupported 1050 command')
        if command in (0x52, 0x57) and not 1 <= sector <= 1040:
            raise ValueError('Sector must be 1..1040')
        if command not in (0x52, 0x57) and sector != 0:
            raise ValueError('Status/format requires AUX=0')
        expected = 4 if command == 0x53 else 128
        if command == 0x57:
            if len(payload) != 128: raise ValueError('Write requires 128 bytes')
        elif payload: raise ValueError('Read command cannot have a payload')
        if length is not None and length != expected: raise ValueError('Invalid response length')
        header = bytes((0x30+drive, command, sector & 255, sector >> 8))
        self.number += 1
        self.log(event='command', number=self.number, drive=drive, command=command, sector=sector, payload_hex=payload.hex())
        phase = 'command'; attempted = False
        try:
            self.wire.clear_input(); self.wire.command(True); self.sleep(.001)
            if command in (0x21,0x22):attempted=True
            self.wire.write_all(header + bytes([checksum(header)]), phase)
            self.wire.drain(5); self.sleep(.00085); self.wire.command(False)
            phase = 'command_ack'; self.expect(0x41, phase)
            if command == 0x57:
                self.sleep(.001); phase = 'data'; attempted = True
                self.wire.write_all(payload + bytes([checksum(payload)]), phase)
                self.wire.drain(129); phase = 'data_ack'; self.expect(0x41, phase)
            # Format starts when the command is accepted, without a data phase.
            if command in (0x21, 0x22): attempted = True
            phase = 'complete'; self.expect(0x43, phase, 180 if command in (0x21, 0x22) else 30)
            result = b''
            if command != 0x57:
                phase = 'response'; raw = self.wire.read_exact(expected+1, 2, phase)
                if checksum(raw[:-1]) != raw[-1]: raise SIOError(phase, 'Invalid checksum')
                result = raw[:-1]
            self.log(event='complete', number=self.number, response_hex=result.hex())
            return result
        except BaseException as exc:
            self.failed = True
            self.log(event='failed', number=self.number, phase=phase, error=str(exc), media_may_have_changed=attempted)
            if isinstance(exc, SIOError): exc.ambiguous = attempted
            raise
        finally:
            self.wire.command(False)

    def expect(self, value, phase, timeout=.5):
        raw = self.wire.read_exact(1, timeout, phase)
        if raw != bytes([value]):
            raise SIOError(phase, f'Got {raw.hex()}, expected {value:02x}')

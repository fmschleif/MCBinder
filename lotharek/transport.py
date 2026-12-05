import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import time
from .sio import SIOError


def device_lock(serial):
    shared=Path('/var/lock/atari1029pd')
    directory=shared if shared.exists() else Path(os.environ.get('XDG_RUNTIME_DIR',f'/tmp/atari1029pd-{os.getuid()}'))
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=directory/('atari1029pd-'+hashlib.sha256(serial.encode()).hexdigest()[:16]+'.lock')
    lock=path.open('a')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BaseException:
        lock.close();raise RuntimeError('Lotharek-Adapter ist bereits belegt (Druckertreiber/MCBinder)')
    return lock


def switch_mode(root, adapter, mode, log):
    binary=root/'build/lotharek-switch'
    if not binary.exists():raise RuntimeError('Umschalter fehlt: zuerst make ausfuehren')
    log(event='switch_start',mode=mode,serial=adapter.serial)
    result=subprocess.run([str(binary),adapter.serial,mode],capture_output=True,text=True,timeout=10)
    log(event='switch_result',returncode=result.returncode,stdout=result.stdout,stderr=result.stderr)
    if result.returncode:
        raise RuntimeError('Modusumschaltung fehlgeschlagen: '+result.stderr.strip()+
                           '\nUSB-Zugriffsrechte pruefen; siehe docs/TESTPLAN.md. Es wurden noch keine SIO-Befehle gesendet.')


class SerialWire:
    def __init__(self, adapter, log, early=False):
        import serial
        self.log=log;self.early=early
        self.serial=serial.Serial(port=None,baudrate=19200,bytesize=8,parity='N',stopbits=1,
                                  timeout=.25,write_timeout=1,xonxoff=False,rtscts=False,dsrdtr=False,exclusive=True)
        self.serial.dtr=not early
        self.serial.rts=early
        self.serial.port=adapter.port
        try:self.serial.open()
        except BaseException:
            self.serial.close();raise
        self.command(False)
        self.log(event='serial_open',port=adapter.port,baud=19200,early_inverted_rts=early)

    def command(self, asserted):
        self.serial.rts=(not asserted) if self.early else asserted
        self.log(event='command_line',asserted=asserted)

    def clear_input(self):self.serial.reset_input_buffer()

    def write_all(self, data, phase):
        offset=0
        self.log(event='tx_intent',phase=phase,hex=data.hex())
        while offset<len(data):
            count=self.serial.write(data[offset:])
            if not count:raise SIOError(phase,'Serieller Schreibvorgang blieb stehen',phase=='data')
            self.log(event='tx',phase=phase,hex=data[offset:offset+count].hex())
            offset+=count

    def drain(self,count):
        # FTDI tcdrain may need UART-shift headroom, as in AtariSIO relaxed mode.
        time.sleep(min(.005,.0002+count*10/19200*1.5))
        self.serial.flush()

    def read_exact(self,count,timeout,phase):
        end=time.monotonic()+timeout;result=bytearray()
        while len(result)<count:
            left=end-time.monotonic()
            if left<=0:raise SIOError(phase,f'Timeout; bisher {bytes(result).hex() or "keine Bytes"}')
            self.serial.timeout=left
            data=self.serial.read(count-len(result))
            if data:
                self.log(event='rx',phase=phase,hex=data.hex());result.extend(data)
        return bytes(result)

    def close(self):
        try:self.command(False)
        finally:self.serial.close()

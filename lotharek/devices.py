"""Read sysfs metadata without opening the serial or USB device."""
from dataclasses import dataclass, asdict
from pathlib import Path
import glob
import os
import time

PRODUCT = '10502PC/SIO2PC-USB'


@dataclass
class Adapter:
    port: str
    serial: str
    product: str
    vid: str
    pid: str
    usb_path: str

    def as_dict(self): return asdict(self)


def discover(sysfs='/sys/class/tty'):
    result=[]
    for node in sorted(Path(sysfs).glob('ttyUSB*')):
        device=(node/'device').resolve()
        for parent in (device,*device.parents):
            if not (parent/'idVendor').exists(): continue
            def get(name):
                try:return (parent/name).read_text().strip()
                except OSError:return ''
            if get('idVendor')=='0403' and get('idProduct')=='6001' and get('product')==PRODUCT:
                result.append(Adapter('/dev/'+node.name,get('serial'),get('product'),'0403','6001',str(parent)))
            break
    return result


def select_adapter(adapters, port=None, serial=None):
    matches=[a for a in adapters if (not serial or a.serial==serial) and
             (not port or os.path.realpath(a.port)==os.path.realpath(port))]
    if len(matches)!=1:
        raise RuntimeError(f'{len(matches)} passende Lotharek-Adapter; --serial oder --device eindeutig angeben. Gefunden: {[a.as_dict() for a in adapters]}')
    if not matches[0].serial: raise RuntimeError('Adapter ohne Seriennummer wird nicht automatisch umgeschaltet')
    return matches[0]


def rediscover(serial, timeout=5):
    end=time.monotonic()+timeout
    while True:
        matches=[a for a in discover() if a.serial==serial]
        # USB mode switching rebinds ftdi_sio. The tty appears before
        # udev has finished applying the user's ACL. Wait for both.
        if len(matches)==1 and os.access(matches[0].port, os.R_OK | os.W_OK):
            return matches[0]
        if time.monotonic()>=end:raise RuntimeError('Serieller Port nach Umschaltung nicht rechtzeitig zugreifbar; USB-Verbindung und udev-Rechte pruefen')
        time.sleep(.1)

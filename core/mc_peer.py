#!/usr/bin/env python3
"""JoyMC v0.1 Notebook peer: Filemanager + resident XEX launcher.

Spricht ueber die vorhandene Joybridge-USB-Textschnittstelle mit dem Atari.
Keine Zusatzmodule noetig (Linux, Python-Standardbibliothek).

Anwendungsprotokoll Atari -> Notebook:
  L                 Verzeichnis listen
  C<name> / C..     Verzeichnis wechseln
  D<name>            Datei/leeres Verzeichnis loeschen
  R<old>\t<new>      umbenennen
  K<name>            Verzeichnis anlegen
  F<name>            leere Datei anlegen
  G<name>            Datei holen; Antwort = status byte + Dateiinhalt
  P<name>            Datei ablegen; ready, Daten, result als 3 Nachrichten

Die Link-Nachrichten selbst werden in 64-Byte-Frames zerlegt; TTURN beendet
jede Nachricht. Der Atari ist physischer Master, die Joybridge wird auf S gesetzt.
"""

import argparse
import base64
import glob
import os
from pathlib import Path
import select
import struct
import sys
import termios
import time

BAUD = termios.B115200
PAY = 64
EOL = 0x9B
TAB = 0x09
MAX_LIST_MSG = 2048
MAX_ENTRIES = 96
MAX_NAME = 13
MAX_FILE = 8192
FW_MARKER = None  # firmware is detected by the generic '?' command
LAUNCH_CHUNK = 160



def candidates(preferred=None):
    out = []
    if preferred and os.path.exists(preferred):
        out.append(os.path.realpath(preferred))
    for p in sorted(glob.glob('/dev/serial/by-id/*')):
        if os.path.exists(p):
            rp = os.path.realpath(p)
            if rp not in out:
                out.append(rp)
    for pat in ('/dev/ttyACM*', '/dev/ttyUSB*'):
        for p in sorted(glob.glob(pat)):
            rp = os.path.realpath(p)
            if rp not in out:
                out.append(rp)
    return out


def auto_port(preferred=None):
    if preferred and preferred != 'auto':
        if not os.path.exists(preferred):
            raise RuntimeError(f'Angegebener serieller Port fehlt: {preferred}')
        return os.path.realpath(preferred)
    byid = sorted(p for p in glob.glob('/dev/serial/by-id/*') if os.path.exists(p))
    known = [p for p in byid if any(name in os.path.basename(p).lower()
             for name in ('sparkfun', 'pro_micro', 'joybridge', 'joymc'))]
    known_targets = {os.path.realpath(p) for p in known}
    if len(known_targets) == 1:
        return known[0]  # Keep the stable name across USB re-enumeration.
    allc = {os.path.realpath(p) for p in byid}
    for pattern in ('/dev/ttyACM*', '/dev/ttyUSB*'):
        allc.update(os.path.realpath(p) for p in glob.glob(pattern) if os.path.exists(p))
    if len(allc) == 1:
        return byid[0] if byid else next(iter(allc))
    if not allc:
        raise RuntimeError('Kein serieller Adapter gefunden; USB-Verbindung pruefen')
    raise RuntimeError('Mehrere serielle Adapter gefunden; --device bzw. --port ausdruecklich angeben')


def configure(fd, speed):
    a = termios.tcgetattr(fd)
    a[0] = 0
    a[1] = 0
    a[2] = termios.CLOCAL | termios.CREAD | termios.CS8
    a[3] = 0
    a[4] = speed
    a[5] = speed
    a[6][termios.VMIN] = 0
    a[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, a)


def open_serial(port):
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    configure(fd, BAUD)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def touch1200(port):
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        a = termios.tcgetattr(fd)
        a[4] = termios.B1200
        a[5] = termios.B1200
        a[2] |= termios.HUPCL
        termios.tcsetattr(fd, termios.TCSANOW, a)
        time.sleep(0.15)
    finally:
        os.close(fd)


class Link:
    def __init__(self, fd, verbose=False):
        self.fd = fd
        self.buf = bytearray()
        self.verbose = verbose

    def write_line(self, s):
        if self.verbose:
            print(f'> {s}')
        os.write(self.fd, s.encode('ascii') + b'\n')

    def read_line(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            nl = self.buf.find(b'\n')
            if nl >= 0:
                raw = bytes(self.buf[:nl])
                del self.buf[:nl + 1]
                return raw.rstrip(b'\r').decode('ascii', 'replace')
            left = None if end is None else end - time.monotonic()
            if left is not None and left <= 0:
                raise TimeoutError('Timeout auf USB/Joybridge')
            r, _, _ = select.select([self.fd], [], [], left)
            if not r:
                continue
            chunk = os.read(self.fd, 4096)
            if chunk:
                self.buf.extend(chunk)

    def command(self, cmd, ok, timeout=30.0):
        self.write_line(cmd)
        lines = []
        while True:
            line = self.read_line(timeout)
            if line:
                if self.verbose and not line.startswith('# ASCII:'):
                    print(f'  < {line}')
                lines.append(line)
            if line == ok:
                return lines
            if line.startswith('ERR') or line == 'X':
                raise RuntimeError(f'Bridge-Fehler bei {cmd!r}: {line}')

    def recv_message(self):
        out = bytearray()
        while True:
            # R darf beliebig lange blockieren: der Filemanager wartet oft auf
            # Tastatureingaben, waehrend die Joybridge als Slave in R steht.
            lines = self.command('R', 'OK R', timeout=None)
            turn = False
            for line in lines:
                if line.startswith('D'):
                    try:
                        out.extend(base64.b64decode(line[1:], validate=True))
                    except Exception as e:
                        raise RuntimeError(f'Ungueltiges Base64 von Bridge: {line!r}') from e
                elif line == 'T':
                    turn = True
            if turn:
                return bytes(out)

    def send_message(self, data):
        for i in range(0, len(data), PAY):
            enc = base64.b64encode(data[i:i + PAY]).decode('ascii')
            self.command('T' + enc, 'OK T', timeout=30.0)
        self.command('U', 'OK U', timeout=30.0)


def wait_for_app(timeout=20.0, verbose=False):
    """Find the application port after a 1200-baud Caterina reset.

    Do not depend on a particular firmware banner: both the normal Joybridge
    and OptiCamBridge answer the generic '?' command with 'OK ?'.
    """
    end = time.monotonic() + timeout
    seen = set()
    while time.monotonic() < end:
        for p in candidates(None):
            if not os.path.exists(p):
                continue
            try:
                fd = open_serial(p)
            except OSError:
                continue
            link = Link(fd, verbose=verbose)
            try:
                link.write_line('?')
                until = min(end, time.monotonic() + 1.2)
                while time.monotonic() < until:
                    try:
                        line = link.read_line(max(0.05, until - time.monotonic()))
                    except TimeoutError:
                        break
                    if line:
                        if (p, line) not in seen:
                            print(f'  < {line}')
                            seen.add((p, line))
                    if line == 'OK ?':
                        return p, fd, link
            except OSError:
                pass
            os.close(fd)
        time.sleep(0.35)
    raise TimeoutError('Joybridge-Applikation kam nach Reset nicht zurueck')

def hard_sync(preferred=None, verbose=False):
    port = auto_port(preferred)
    print(f'Bridge-Synchronisation: 1200-Baud-Reset auf {port} ...')
    touch1200(port)
    time.sleep(0.5)
    print('Warte auf Joybridge-Firmware (Bootloader-Port wird ignoriert) ...')
    p, fd, link = wait_for_app(20.0, verbose=verbose)
    print(f'Joybridge wieder bereit auf {p}')
    return p, fd, link


def ascii_name(raw):
    try:
        s = raw.decode('ascii')
    except UnicodeDecodeError:
        return None
    if not s or len(raw) > MAX_NAME:
        return None
    if s in ('.', '..'):
        return s
    if any(ord(c) < 32 or ord(c) > 126 for c in s):
        return None
    if any(c in '/\\\x00\t' for c in s):
        return None
    return s


class FileServer:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.cwd = self.root

    def rel_display(self):
        rel = self.cwd.relative_to(self.root)
        if str(rel) == '.':
            return '/'
        return '/' + '/'.join(rel.parts)

    def child(self, name):
        p = (self.cwd / name).resolve()
        try:
            p.relative_to(self.root)
        except ValueError:
            raise ValueError('Pfad verlaesst Share-Root')
        return p

    def compact_listing(self):
        payload = bytearray(b'P')
        path = self.rel_display().encode('ascii', 'replace')[:38]
        payload.extend(path)
        payload.append(EOL)

        entries = []
        skipped = []
        try:
            source = list(self.cwd.iterdir())
        except OSError as e:
            print(f'LIST-Fehler: {e}', file=sys.stderr)
            source = []
        source.sort(key=lambda p: (not p.is_dir(), p.name.lower()))

        for p in source:
            if p.is_symlink():
                skipped.append(p.name)
                continue
            try:
                nb = p.name.encode('ascii')
            except UnicodeEncodeError:
                skipped.append(p.name)
                continue
            if len(nb) == 0 or len(nb) > MAX_NAME or any(b < 32 or b > 126 for b in nb) or TAB in nb:
                skipped.append(p.name)
                continue
            typ = b'D' if p.is_dir() else b'F'
            line = typ + nb + bytes([EOL])
            if len(entries) >= MAX_ENTRIES or len(payload) + len(line) > MAX_LIST_MSG:
                break
            entries.append(p)
            payload.extend(line)

        print(f'LIST {self.rel_display()}: {len(entries)} Eintraege', end='')
        if skipped:
            print(f' ({len(skipped)} Namen uebersprungen: >{MAX_NAME} Zeichen/non-ASCII/Symlink)')
        else:
            print()
        return bytes(payload)

    def cd(self, arg):
        if arg == '..':
            if self.cwd != self.root:
                self.cwd = self.cwd.parent
            return
        if arg in ('', '.'):
            return
        p = self.child(arg)
        if not p.is_dir():
            raise FileNotFoundError(arg)
        self.cwd = p

    def status(self, ok):
        return b'\x00' if ok else b'\x01'

    def simple_request(self, req):
        if not req:
            return self.status(False)
        cmd = chr(req[0])
        body = req[1:]

        try:
            if cmd == 'L':
                return self.compact_listing()
            if cmd == 'C':
                name = ascii_name(body)
                if name is None:
                    raise ValueError('ungueltiger Verzeichnisname')
                self.cd(name)
                return self.compact_listing()
            if cmd == 'D':
                name = ascii_name(body)
                if name is None:
                    raise ValueError('ungueltiger Name')
                p = self.child(name)
                if p.is_dir():
                    p.rmdir()       # absichtlich nicht rekursiv
                else:
                    p.unlink()
                print(f'DELETE {self.rel_display()}/{name}')
                return self.status(True)
            if cmd == 'R':
                if bytes([TAB]) not in body:
                    raise ValueError('Rename ohne TAB')
                oldb, newb = body.split(bytes([TAB]), 1)
                old = ascii_name(oldb)
                new = ascii_name(newb)
                if old is None or new is None or new in ('.', '..'):
                    raise ValueError('ungueltiger Rename-Name')
                src, dst = self.child(old), self.child(new)
                if dst.exists():
                    raise FileExistsError(new)
                src.rename(dst)
                print(f'RENAME {old} -> {new}')
                return self.status(True)
            if cmd == 'K':
                name = ascii_name(body)
                if name is None or name in ('.', '..'):
                    raise ValueError('ungueltiger Verzeichnisname')
                self.child(name).mkdir()
                print(f'MKDIR {name}')
                return self.status(True)
            if cmd == 'F':
                name = ascii_name(body)
                if name is None or name in ('.', '..'):
                    raise ValueError('ungueltiger Dateiname')
                self.child(name).open('xb').close()
                print(f'NEW {name}')
                return self.status(True)
            if cmd == 'G':
                name = ascii_name(body)
                if name is None:
                    raise ValueError('ungueltiger Dateiname')
                p = self.child(name)
                if not p.is_file() or p.is_symlink():
                    raise FileNotFoundError(name)
                size = p.stat().st_size
                if size > MAX_FILE:
                    raise ValueError(f'Datei zu gross ({size} > {MAX_FILE})')
                data = p.read_bytes()
                print(f'GET {name}: {len(data)} Bytes')
                return b'\x00' + data
            raise ValueError(f'unbekanntes Kommando {cmd!r}')
        except Exception as e:
            print(f'{cmd}-FEHLER: {e}', file=sys.stderr)
            if cmd in ('L', 'C'):
                # Der Atari-Parser erwartet bei L/C zwingend eine Listing-Antwort.
                # Bei C-Fehler bleibt das aktuelle Verzeichnis aktiv.
                return self.compact_listing()
            return self.status(False)

    def put_target(self, body):
        name = ascii_name(body)
        if name is None or name in ('.', '..'):
            return None, 'ungueltiger Dateiname'
        try:
            p = self.child(name)
        except Exception as e:
            return None, str(e)
        if p.exists() and p.is_dir():
            return None, 'Ziel ist ein Verzeichnis'
        return p, None


# ---------------------------------------------------------------------------
# XEX parser / streaming launcher
# ---------------------------------------------------------------------------

# Inclusive ranges/bytes which must survive while a launched program runs.
# $B000-$BFFF contains the resident loader. XL/XE BASICF makes it visible before DOSINI.
PROTECTED_RANGES = [
    (0x0008, 0x0009, 'WARMST/BOOT'),
    (0x000C, 0x000D, 'DOSINI'),
    (0x00E0, 0x00EF, 'resident loader zero page'),
    (0x0244, 0x0244, 'COLDST'),
    (0x033D, 0x033F, 'PUPBT warmstart signature'),
    (0x03F8, 0x03F8, 'BASICF'),
    (0x03FA, 0x03FA, 'GINTLK cartridge interlock'),
    (0xB000, 0xBFFF, 'resident loader'),
]
RUN_LO, RUN_HI = 0x02E0, 0x02E1
INIT_LO, INIT_HI = 0x02E2, 0x02E3


def _word(data, off):
    return data[off] | (data[off + 1] << 8)


def _protected(addr):
    for lo, hi, name in PROTECTED_RANGES:
        if lo <= addr <= hi:
            return name
    return None


def _resident_range(addr):
    return 0xB000 <= addr <= 0xBFFF


def _staging_range(addr):
    return 0x9000 <= addr <= 0x9FFF


def _safe_exec(addr):
    name = _protected(addr)
    if name:
        raise ValueError(f'entry ${addr:04X} liegt in geschuetztem Bereich ({name})')


class XexSession:
    """Pre-parsed XEX as resident-loader events."""
    def __init__(self, path, events, run_addr, ignored=0):
        self.path = Path(path)
        self.events = events + [b'R' + bytes((run_addr & 255, run_addr >> 8))]
        self.pos = 0
        self.ignored = ignored
        self.data_total = sum(1 for event in self.events if event[:1] == b'D')
        self.data_pos = 0
        self.started_at = time.monotonic()

    @classmethod
    def from_file(cls, path, recovery=False):
        path = Path(path)
        data = path.read_bytes()
        if len(data) < 6 or data[:2] != b'\xff\xff':
            raise ValueError('kein Atari-XEX (fehlendes FFFF am Anfang)')

        off = 2
        events = []
        run_lo = run_hi = None
        first_load = None
        ignored = 0
        segments = 0

        while off < len(data):
            # Optional FFFF separators before subsequent segments.
            while off + 1 < len(data) and data[off:off + 2] == b'\xff\xff':
                off += 2
            if off == len(data):
                break
            if off + 4 > len(data):
                raise ValueError(f'abgeschnittener Segmentheader bei Offset {off}')
            start = _word(data, off)
            end = _word(data, off + 2)
            off += 4
            if end < start:
                raise ValueError(f'ungueltiges Segment ${start:04X}-${end:04X}')
            n = end - start + 1
            if off + n > len(data):
                raise ValueError(f'abgeschnittenes Segment ${start:04X}-${end:04X}')
            payload = data[off:off + n]
            off += n
            segments += 1
            if first_load is None and not (end < 0x0200):
                first_load = start

            init_lo = init_hi = None
            run_start = None
            run_buf = bytearray()

            def flush():
                nonlocal run_start, run_buf
                if run_buf:
                    pos = 0
                    while pos < len(run_buf):
                        chunk = bytes(run_buf[pos:pos + LAUNCH_CHUNK])
                        addr = run_start + pos
                        events.append(b'D' + bytes((addr & 255, addr >> 8, len(chunk))) + chunk)
                        pos += len(chunk)
                run_start = None
                run_buf = bytearray()

            for i, val in enumerate(payload):
                addr = start + i
                if addr == RUN_LO:
                    flush(); run_lo = val; continue
                if addr == RUN_HI:
                    flush(); run_hi = val; continue
                if addr == INIT_LO:
                    flush(); init_lo = val; continue
                if addr == INIT_HI:
                    flush(); init_hi = val; continue

                # RESET cable fallback needs only the live MC image.  The
                # $9000 staging copy is initial-install material and the $B000
                # loader is already resident, so neither is retransmitted.
                if recovery and _staging_range(addr):
                    flush(); ignored += 1; continue

                pname = _protected(addr)
                if pname:
                    if recovery and _resident_range(addr):
                        flush(); ignored += 1; continue
                    raise ValueError(
                        f'Segment ${start:04X}-${end:04X} schreibt ${addr:04X} ({pname})')

                if run_start is None:
                    run_start = addr
                elif addr != run_start + len(run_buf):
                    flush(); run_start = addr
                run_buf.append(val)
            flush()

            if init_lo is not None or init_hi is not None:
                if init_lo is None or init_hi is None:
                    raise ValueError('INITAD nur teilweise gesetzt')
                init = init_lo | (init_hi << 8)
                if init:
                    _safe_exec(init)
                    events.append(b'I' + bytes((init_lo, init_hi)))

        if segments == 0:
            raise ValueError('XEX enthaelt keine Segmente')
        if run_lo is None and run_hi is None:
            if first_load is None:
                raise ValueError('kein RUNAD und kein ladbares Segment')
            run_addr = first_load
        elif run_lo is None or run_hi is None:
            raise ValueError('RUNAD nur teilweise gesetzt')
        else:
            run_addr = run_lo | (run_hi << 8)
        _safe_exec(run_addr)
        if recovery:
            # $2006 = CABLESTART: freshly streamed MC rebuilds its hidden cache.
            run_addr = 0x2006
        return cls(path, events, run_addr, ignored=ignored)

    def next_record(self):
        if self.pos >= len(self.events):
            return b'Efinished'
        r = self.events[self.pos]
        self.pos += 1
        if r[:1] == b'D':
            self.data_pos += 1
            elapsed = min(0xFFFF, max(0, round(time.monotonic() - self.started_at)))
            if self.data_pos >= 3 and elapsed:
                eta = round(elapsed * (self.data_total - self.data_pos) / self.data_pos)
            else:
                eta = 0
            eta = min(0xFFFF, max(0, eta))
            # Eight optional progress bytes follow the data payload.  Old
            # resident loaders reject them; this bundle's loader accepts both
            # the old D record and this extended form.
            r += struct.pack('<HHHH', self.data_pos, self.data_total, elapsed, eta)
        return r

    @property
    def done(self):
        return self.pos >= len(self.events)

    def summary(self):
        ds = sum(1 for e in self.events if e[:1] == b'D')
        ins = sum(1 for e in self.events if e[:1] == b'I')
        return f'{self.path.name}: {ds} Datenchunks, {ins} INIT, RUN=${self.events[-1][1] | (self.events[-1][2]<<8):04X}'


def printable_req(req):
    if not req:
        return '<leer>'
    out = []
    for b in req[:80]:
        if 32 <= b <= 126:
            out.append(chr(b))
        elif b == TAB:
            out.append('\\t')
        else:
            out.append(f'\\x{b:02X}')
    if len(req) > 80:
        out.append('...')
    return ''.join(out)


def main():
    ap = argparse.ArgumentParser(description='JoyMC v0.4 Notebook-Dateiserver + Instant-Recovery')
    ap.add_argument('--port')
    ap.add_argument('--root', default='./notebook_root', help='freigegebenes Notebook-Verzeichnis')
    ap.add_argument('--manager-xex', default='./build/mc_launcher.xex',
                    help='JoyMC-XEX fuer RESET-Recovery')
    ap.add_argument('--no-reset', action='store_true', help='Joybridge zu Beginn nicht hart synchronisieren')
    ap.add_argument('-v', '--verbose', action='store_true', help='USB-Kommandos anzeigen')
    ap.add_argument('--nowait', action='store_true', help='nicht auf ENTER vor dem ersten Request warten')
    ap.add_argument('--check-xex', help='nur XEX pruefen und beenden')
    args = ap.parse_args()

    if args.check_xex:
        x = XexSession.from_file(args.check_xex, recovery=False)
        print('OK:', x.summary())
        return

    fs = FileServer(args.root)
    manager_xex = Path(args.manager_xex).expanduser().resolve()
    if not manager_xex.is_file():
        raise FileNotFoundError(f'JoyMC-Recovery-XEX fehlt: {manager_xex} (erst make build)')
    # Parse once at startup too; catches malformed manager images early.
    test_mgr = XexSession.from_file(manager_xex, recovery=True)

    print(f'Freigabe-Root: {fs.root}')
    print(f'Recovery-XEX:  {manager_xex}')
    print(f'Recovery-Test: {test_mgr.summary()}')
    print(f'Grenzen Filecopy: Namen <= {MAX_NAME} ASCII-Zeichen, Dateien <= {MAX_FILE} Bytes')
    print('Launcher: XEX wird gestreamt; kein 8-KB-Limit fuer Startdateien.')

    if args.no_reset:
        port = auto_port(args.port)
        fd = open_serial(port)
        link = Link(fd, verbose=args.verbose)
        print(f'Joybridge auf {port} (ohne Reset)')
    else:
        port, fd, link = hard_sync(args.port, verbose=args.verbose)

    launch = None
    try:
        print('Setze Joybridge auf Slave (Atari bleibt physischer Master) ...')
        link.command('S', 'OK S', timeout=5.0)
        print('Bridge bereit.')
        print('Jetzt build/mc_launcher.xex auf dem Atari STARTEN/NEU STARTEN.')
        if not args.nowait and sys.stdin.isatty():
            input('Danach hier ENTER druecken ... ')
        print('JoyMC-Dateiserver aktiv. Beenden mit Ctrl-C.\n')

        while True:
            req = link.recv_message()
            if not req:
                print('REQ <leer>')
                link.send_message(b'\x01')
                continue
            print(f'REQ {printable_req(req)}')
            cmd = chr(req[0])

            if cmd == 'J':
                # Prepare remote XEX. The resident loader will subsequently
                # fetch events with X. No extension check: content decides.
                name = ascii_name(req[1:])
                try:
                    if name is None:
                        raise ValueError('ungueltiger Dateiname')
                    path = fs.child(name)
                    if not path.is_file() or path.is_symlink():
                        raise FileNotFoundError(name)
                    launch = XexSession.from_file(path, recovery=False)
                    print('LAUNCH vorbereitet:', launch.summary())
                    link.send_message(b'\x00')
                except Exception as e:
                    launch = None
                    print(f'LAUNCH-FEHLER: {e}', file=sys.stderr)
                    link.send_message(b'\x01')
                continue

            if cmd == 'Z':
                # Warm RESET: resident loader asks for a fresh JoyMC image.
                try:
                    launch = XexSession.from_file(manager_xex, recovery=True)
                    print('RESET -> JoyMC reload:', launch.summary())
                    link.send_message(b'\x00')
                except Exception as e:
                    launch = None
                    print(f'RECOVERY-FEHLER: {e}', file=sys.stderr)
                    link.send_message(b'\x01')
                continue

            if cmd == 'X':
                if launch is None:
                    link.send_message(b'Eno launch session')
                    continue
                record = launch.next_record()
                if record[:1] == b'D':
                    addr = record[1] | (record[2] << 8)
                    print(f'  XEX DATA ${addr:04X} +{record[3]}')
                elif record[:1] == b'I':
                    addr = record[1] | (record[2] << 8)
                    print(f'  XEX INIT ${addr:04X}')
                elif record[:1] == b'R':
                    addr = record[1] | (record[2] << 8)
                    print(f'  XEX RUN  ${addr:04X}')
                link.send_message(record)
                if launch.done:
                    launch = None
                continue

            if cmd == 'P':
                target, err = fs.put_target(req[1:])
                link.send_message(fs.status(err is None))
                data = link.recv_message()
                ok = err is None and len(data) <= MAX_FILE
                if ok:
                    try:
                        target.write_bytes(data)
                        print(f'PUT {target.name}: {len(data)} Bytes')
                    except Exception as e:
                        err = str(e)
                        ok = False
                if not ok:
                    if err is None:
                        err = f'Datei zu gross ({len(data)} > {MAX_FILE})'
                    print(f'PUT-FEHLER: {err}', file=sys.stderr)
                link.send_message(fs.status(ok))
            else:
                reply = fs.simple_request(req)
                link.send_message(reply)
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nJoyMC-Dateiserver beendet.', file=sys.stderr)
        raise SystemExit(130)
    except Exception as e:
        print(f'FEHLER: {e}', file=sys.stderr)
        print('Beim naechsten Start wird die Joybridge standardmaessig hart synchronisiert.', file=sys.stderr)
        raise SystemExit(1)

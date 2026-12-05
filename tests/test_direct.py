import errno
import os
from pathlib import Path
import tempfile
import unittest
from lotharek.image import ImageWire
from lotharek.sio import SIOHost, SIOError, checksum
from lotharek.client import DiskClient
from disk_image import encode_atr,read_image,write_image,blank_payload,quick_format
from demo import DemoDisk
from adaptive import AdaptiveDiskFS
from readonly import ReadOnlyDiskFS


def fixture(path,density='sd'):
    disk=DemoDisk(enhanced=density=='ed')
    path.write_bytes(encode_atr(b''.join(disk.sectors.get(n,bytes(128)) for n in range(1,721 if density=='sd' else 1041))))


def client(path,writable=False):
    wire=ImageWire(path,writable)
    host=SIOHost(wire,sleep=lambda _:None)
    return DiskClient(host,writable),wire


class DirectTests(unittest.TestCase):
    def test_actual_sio_backend_filesystem_mutations_sd_ed(self):
        for density in ('sd','ed'):
            with tempfile.TemporaryDirectory() as td:
                path=Path(td)/'disk.atr';fixture(path,density)
                disk,wire=client(path,True)
                fs=AdaptiveDiskFS(disk,1,Path(td)/'journals')
                fs.check_media(force=True)
                h=fs.open('/HELLO.TXT',os.O_RDONLY)
                self.assertEqual(fs.read('/HELLO.TXT',100,0,h),b'JoyMC FUSE demo disk.\n');fs.release('/HELLO.TXT',h)
                data=bytes(range(256))*(350 if density=='ed' else 70)
                h=fs.create('/DATA.BIN',0o644)
                fs.write('/DATA.BIN',data,0,h);fs.flush('/DATA.BIN',h);fs.release('/DATA.BIN',h)
                h=fs.open('/DATA.BIN',os.O_RDONLY)
                self.assertEqual(fs.read('/DATA.BIN',len(data),0,h),data);fs.release('/DATA.BIN',h)
                fs.rename('/DATA.BIN','/RENAMED.BIN');fs.unlink('/RENAMED.BIN')
                self.assertNotIn('RENAMED.BIN',fs.readdir('/',0))
                self.assertTrue(any(c[1]==0x57 for c in wire.commands))

    def test_readonly_and_checksum_failstop(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path)
            with self.assertRaises(PermissionError):disk.write_sector(1,4,bytes(128))
            self.assertFalse(wire.commands)
            wire.fault='checksum'
            with self.assertRaises(SIOError):disk.read_sector(1,360)
            count=len(wire.commands)
            with self.assertRaises(SIOError):disk.read_drive_status(1)
            self.assertEqual(len(wire.commands),count)

    def test_lost_write_reply_is_not_retried(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path,True);wire.fault='lost-complete'
            with self.assertRaises(SIOError) as error:disk.write_sector_verified(1,4,b'X'*128)
            self.assertTrue(error.exception.ambiguous)
            self.assertEqual(len(wire.commands),1)
            with self.assertRaises(SIOError):disk.read_sector(1,4)
            self.assertEqual(len(wire.commands),1)
            reopened,_=client(path)
            self.assertEqual(reopened.read_sector(1,4),b'X'*128)

    def test_backup_restore_format_and_density(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path,True)
            for density in ('sd','ed'):
                payload=blank_payload(density)
                write_image(disk,1,density,payload,format_first=True)
                self.assertEqual(read_image(disk,1,density),payload)
                quick_format(disk,1,density)
                self.assertEqual(read_image(disk,1,density),payload)
            self.assertEqual(disk.read_sector(1,1040),bytes(128))
            with self.assertRaises(ValueError):disk.read_sector_range(1,1039,3)

    def test_cancel_before_command(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path,True);disk.cancel_requested=lambda:True
            with self.assertRaises(OSError):disk.write_sector(1,4,bytes(128))
            self.assertFalse(wire.commands)

    def test_invalid_requests_never_touch_wire(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr';fixture(path)
            disk,wire=client(path,True)
            for drive,cmd,sec,data in [(0,0x52,1,b''),(1,0x50,1,bytes(128)),(1,0x52,0,b''),(1,0x57,4,b'x'),(1,0x53,1,b'')]:
                with self.assertRaises(ValueError):disk.host.transact(drive,cmd,sec,data)
            self.assertFalse(wire.commands)

    def test_direct_mydos_nested_directories(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'disk.atr'
            demo=DemoDisk(mydos=True)
            path.write_bytes(encode_atr(b''.join(demo.sectors.get(n,bytes(128)) for n in range(1,721))))
            disk,wire=client(path,True)
            fs=AdaptiveDiskFS(disk,1,Path(td)/'journals');fs.check_media(force=True)
            fs.mkdir('/DIR',0o755)
            h=fs.create('/DIR/NEST.TXT',0o644);fs.write('/DIR/NEST.TXT',b'nested',0,h);fs.flush('/DIR/NEST.TXT',h);fs.release('/DIR/NEST.TXT',h)
            h=fs.open('/DIR/NEST.TXT',os.O_RDONLY);self.assertEqual(fs.read('/DIR/NEST.TXT',100,0,h),b'nested');fs.release('/DIR/NEST.TXT',h)
            fs.unlink('/DIR/NEST.TXT');fs.rmdir('/DIR')
            self.assertNotIn('DIR',fs.readdir('/',0))

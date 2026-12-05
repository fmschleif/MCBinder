"""JoyMC filesystem-compatible client implemented with direct disk SIO."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'core'))
from joymc_read import BatchWriteError


class DiskClient:
    def __init__(self, host, writable=False):
        self.host, self.writable = host, writable
        self.cancel_requested = lambda: False

    def checkpoint(self):
        from cancellation import checkpoint
        checkpoint(self)

    def read_sector(self, drive, sector):
        self.checkpoint()
        return self.host.transact(drive, 0x52, sector)

    def read_drive_status(self, drive):
        self.checkpoint()
        return self.host.transact(drive, 0x53)

    def read_sector_range(self, drive, sector, count):
        if not 1 <= count <= 8 or not 1 <= sector <= sector+count-1 <= 1040:
            raise ValueError('Invalid sector range')
        return b''.join(self.read_sector(drive,n) for n in range(sector,sector+count))

    def read_sectors(self, drive, sector):
        return self.read_sector_range(drive,sector,8)

    def read_chain(self, drive, sector):
        # Return one sector at a time: the filesystem owns DOS-specific chain
        # decoding, including the MyDOS 16-bit link flag and owner validation.
        if not 4 <= sector <= 1023 or 360 <= sector <= 368:
            raise ValueError('Invalid file-chain sector')
        return [self.read_sector(drive,sector)]

    def read_chain_metadata(self, drive, sector):
        return [block[125:] for block in self.read_chain(drive,sector)]

    def verify_chain(self, drive, sector, expected_blocks):
        # Writable 1050 layouts here use 10-bit links. The read-only MyDOS
        # reader handles its own 16-bit links through read_sector().
        expected_blocks=list(expected_blocks)
        if not 1 <= len(expected_blocks) <= 64:raise ValueError('Invalid chain verification')
        for expected in expected_blocks:
            if len(expected)!=128 or self.read_sector(drive,sector)!=expected:
                raise ValueError('File-chain readback mismatch')
            sector=((expected[125]&3)<<8)|expected[126]

    def verify_metadata(self, drive, sector, expected):
        if sector != 360 or len(expected)!=1152:raise ValueError('Invalid metadata verification')
        if self.read_sector_range(drive,360,8)+self.read_sector(drive,368)!=expected:
            raise ValueError('Disk metadata changed; remount required')

    def verify_directory(self, drive, sector, expected):
        if len(expected)!=1024:raise ValueError('Invalid directory verification')
        if self.read_sectors(drive,sector)!=expected:raise ValueError('Directory changed')

    def require_write(self):
        if not self.writable:raise PermissionError('Read-only session: explicitly enable writes')

    def check_batch_writer(self, drive):
        self.require_write()
        status=self.read_drive_status(drive)
        if status[0]&8:raise PermissionError('Disk is write protected')

    check_image_writer=check_batch_writer

    def write_sector(self, drive, sector, data):
        self.require_write();self.checkpoint()
        self.host.transact(drive,0x57,sector,bytes(data))

    def write_sector_verified(self, drive, sector, data):
        self.write_sector(drive,sector,data)
        if self.read_sector(drive,sector)!=bytes(data):
            self.host.failed=True
            raise RuntimeError(f'Write readback differs at sector {sector}; stop, no retry')

    def write_raw_sectors(self, drive, sector, blocks, *, readback=False):
        """Use drive write-with-verify; optional additional host readback."""
        self.require_write();blocks=[bytes(b) for b in blocks]
        if not 1<=len(blocks)<=8 or any(len(b)!=128 for b in blocks) or not 1<=sector<=sector+len(blocks)-1<=1040:
            raise ValueError('Invalid 1050 batch')
        for offset,block in enumerate(blocks):
            try:
                if readback:self.write_sector_verified(drive,sector+offset,block)
                else:self.write_sector(drive,sector+offset,block)
            except BaseException as exc:
                raise BatchWriteError(0x8f,offset,sector+offset) from exc

    def write_raw_sectors_verified(self, drive, sector, blocks):
        self.write_raw_sectors(drive,sector,blocks,readback=True)

    def write_sectors_verified(self, drive, sector, blocks):
        blocks=list(blocks)
        if any(n<4 or n>1023 or 360<=n<=368 for n in range(sector,sector+len(blocks))):
            raise ValueError('Data batch includes reserved sectors')
        self.write_raw_sectors_verified(drive,sector,blocks)

    def format_disk(self, drive, density):
        self.require_write();self.checkpoint()
        if density not in ('sd','ed'):raise ValueError('Invalid density')
        result=self.host.transact(drive,0x21 if density=='sd' else 0x22)
        if result[:2]!=b'\xff\xff':
            self.host.failed=True
            raise RuntimeError('1050 format reports bad sectors; stop')

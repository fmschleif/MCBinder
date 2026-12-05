"""Volatile DOS2 disk for mount testing without an Atari or serial device."""
import filesystem  # initializes the local core import path
from dos2_write import plan_create


class DemoDisk:
    def __init__(self, mydos=False, enhanced=False):
        self.sectors = {n: bytes(128) for n in range(4, 720)}
        vtoc = bytearray(128)
        vtoc[0] = 2
        vtoc[1:3] = (707).to_bytes(2, 'little')
        vtoc[3:5] = (707).to_bytes(2, 'little')
        for n in list(range(4, 360))+list(range(369, 720)):
            vtoc[10+n//8] |= 0x80 >> (n%8)
        self.sectors[360] = bytes(vtoc)
        if mydos:
            vtoc[1:3] = (708).to_bytes(2, 'little')
            vtoc[3:5] = (708).to_bytes(2, 'little')
            vtoc[100] |= 0x80
            self.sectors[360] = bytes(vtoc)
            self.sectors[720] = bytes(128)
        if enhanced:
            from allocation_map import updated_maps, data_sectors
            vtoc[1:3] = (1010).to_bytes(2, 'little')
            self.sectors[360] = bytes(vtoc)
            self.sectors.update({n: bytes(128) for n in range(720, 1041)})
            self.sectors.update(updated_maps(self.sectors, data_sectors(vtoc)))
        self.write_protected = False
        self.writes = []
        self.fail = False
        plan = plan_create(self.sectors, 'HELLO.TXT', b'JoyMC FUSE demo disk.\n')
        for change in plan.changes:
            self.sectors[change.sector] = change.data

    def read_drive_status(self, drive):
        return bytes([8 if self.write_protected else 0, 255, 224, 0])

    def read_sector(self, drive, sector):
        return self.sectors[sector]

    def read_sectors(self, drive, sector):
        return b''.join(self.sectors[n] for n in range(sector, sector+8))

    def read_chain(self, drive, sector):
        blocks = []
        while sector and len(blocks) < 64:
            data = self.sectors[sector]
            blocks.append(data)
            sector = ((data[125] & 3) << 8) | data[126]
        return blocks

    def read_chain_metadata(self, drive, sector):
        return [block[125:] for block in self.read_chain(drive, sector)]

    def write_sector(self, drive, sector, data):
        self.writes.append(sector)
        self.sectors[sector] = data
        if self.fail: raise TimeoutError('simulated lost write reply')

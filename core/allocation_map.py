"""128-byte DOS 2 / MyDOS SD and DOS 2.5 ED allocation maps.

DOS 2.5 sector 1024 bytes 0..83 mirror sector 360 bytes 16..99;
bytes 84..121 describe sectors 720..1023; 122..123 hold the high count.
Reference: https://github.com/jhallen/atari-tools/blob/master/readme.md
"""


def capacity(vtoc):
    if len(vtoc) != 128 or vtoc[0] != 2:
        raise ValueError('unsupported writable allocation header')
    total = int.from_bytes(vtoc[1:3], 'little')
    if total not in (707, 708, 1010, 1011):
        raise ValueError('supported writable capacities: 707, 708, 1010, 1011')
    return total


def enhanced(vtoc):
    return capacity(vtoc) in (1010, 1011)


def allocation_sectors(vtoc):
    return (360, 1024) if enhanced(vtoc) else (360,)


def data_sectors(vtoc):
    total = capacity(vtoc)
    allowed = set(range(4, 360)) | set(range(369, 720))
    if total in (708, 1011):
        allowed.add(720)
    if total in (1010, 1011):
        allowed.update(range(721, 1024))
    return allowed


def free_sectors(sectors):
    vtoc = sectors[360]
    allowed = data_sectors(vtoc)
    limit = 720 if enhanced(vtoc) else 944
    free = {n for n in range(limit) if vtoc[10+n//8] & (0x80 >> (n%8))}
    if len(free) != int.from_bytes(vtoc[3:5], 'little'):
        raise ValueError('VTOC free count disagrees with bitmap')
    if enhanced(vtoc):
        extra = sectors.get(1024, b'')
        if len(extra) != 128:
            raise ValueError('missing/invalid extended VTOC sector 1024')
        if extra[:84] != vtoc[16:100]:
            raise ValueError('primary and extended allocation maps disagree')
        high = {n for n in range(720, 1024) if extra[(n-48)//8] & (0x80 >> (n%8))}
        if len(high) != int.from_bytes(extra[122:124], 'little'):
            raise ValueError('extended VTOC free count disagrees with bitmap')
        free |= high
    if free - allowed:
        raise ValueError('reserved sectors are marked free')
    return free


def updated_maps(sectors, free):
    vtoc = bytearray(sectors[360])
    allowed = data_sectors(vtoc)
    if not free <= allowed:
        raise ValueError('cannot allocate reserved sectors')
    if enhanced(vtoc):
        vtoc[10:100] = bytes(90)
        for n in free:
            if n < 720:
                vtoc[10+n//8] |= 0x80 >> (n%8)
        vtoc[3:5] = sum(n < 720 for n in free).to_bytes(2, 'little')
        extra = bytearray(sectors[1024])
        extra[:84] = vtoc[16:100]
        extra[84:122] = bytes(38)
        for n in free:
            if n >= 720:
                extra[(n-48)//8] |= 0x80 >> (n%8)
        extra[122:124] = sum(n >= 720 for n in free).to_bytes(2, 'little')
        return {360: bytes(vtoc), 1024: bytes(extra)}
    vtoc[10:] = bytes(118)
    for n in free:
        vtoc[10+n//8] |= 0x80 >> (n%8)
    vtoc[3:5] = len(free).to_bytes(2, 'little')
    return {360: bytes(vtoc)}


def read_extra(client, drive, sectors):
    for n in allocation_sectors(sectors[360]):
        if n != 360:
            sectors[n] = client.read_sector(drive, n)

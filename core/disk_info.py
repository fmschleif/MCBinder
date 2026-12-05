"""Conservative DOS 2 allocation metadata report; never modifies the disk."""
from dos2 import read_directory, format_directory


def report(client, drive):
    vtoc = client.read_sector(drive, 360)
    if len(vtoc) != 128:
        raise ValueError('VTOC sector 360 must contain 128 bytes')
    code = vtoc[0]
    total = int.from_bytes(vtoc[1:3], 'little')
    low_free = int.from_bytes(vtoc[3:5], 'little')
    lines = [f'D{drive}: disk information (read only)',
             'Sector size: 128 bytes (current reader mode; not density detection)',
             f'VTOC header: code={code}, allocation capacity={total}, primary free={low_free}']
    recognized = code == 2 and total in (707, 1010, 1011)
    if recognized:
        enhanced = total != 707
        lines.append('Layout: DOS 2.5 enhanced-density allocation metadata' if enhanced else
                     'Layout: DOS 2 single-density-compatible allocation metadata')
        lines.append('DOS name/version: not identifiable from these fields (BiboDOS can use this layout)')
        bitmap_free = sum(b.bit_count() for b in vtoc[10:100])
        free = low_free
        consistent = low_free == bitmap_free and low_free <= 707
        if not consistent:
            lines.append(f'WARNING: primary free count/bitmap mismatch or invalid count (bitmap={bitmap_free})')
        # Reserved sectors must not be available for file allocation.
        for sector in (0, 1, 2, 3, *range(360, 369)):
            if vtoc[10 + sector//8] & (0x80 >> (sector % 8)):
                consistent = False
                lines.append(f'WARNING: reserved sector {sector} is marked free')
        if enhanced:
            extra = client.read_sector(drive, 1024)
            if len(extra) != 128:
                raise ValueError('extended VTOC sector 1024 must contain 128 bytes')
            high_free = int.from_bytes(extra[122:124], 'little')
            high_bitmap = sum(b.bit_count() for b in extra[84:122])
            lines.append(f'Extended free sectors: {high_free}')
            if high_free != high_bitmap or high_free > 304:
                consistent = False
                lines.append(f'WARNING: extended free count/bitmap mismatch (bitmap={high_bitmap})')
            if extra[:84] != vtoc[16:100]:
                consistent = False
                lines.append('WARNING: primary and extended allocation maps disagree')
            free += high_free
        if free > total:
            consistent = False
            lines.append('WARNING: free count exceeds allocation capacity')
        if consistent:
            lines.append(f'Free: {free} sectors ({free*125} bytes of file-data capacity)')
            lines.append(f'Allocated: {total-free} of {total} allocatable sectors')
            lines.append('Allocation counters agree with bitmaps; file ownership has not been audited.')
        else:
            lines.append('Free space: unverified; do not use these counters for writing')
    else:
        lines += ['Layout: unknown or unsupported VTOC variant',
                  'Free space: unknown (raw header values above are not trusted)']
    entries = read_directory(client, drive)
    lines += ['', format_directory(entries, drive),
              f'File locks: {sum(e.locked for e in entries)} locked, {sum(not e.locked for e in entries)} unlocked',
              'Listed file sizes are sector counts; no file contents were read.']
    return '\n'.join(lines)

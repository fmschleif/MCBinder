#!/usr/bin/python3
"""MCBinder: direct Linux access to Atari 1050 disks through Lotharek USB."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
from lotharek.session import session
from disk_image import read_image, verify_image, write_image, quick_format, encode_atr, decode_atr, blank_payload


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('operation',choices=['devices','status','ls','get','backup','verify','restore','format','mount','mc'])
    p.add_argument('path',nargs='?',type=Path,help='ATR backup/input, output file or mountpoint')
    p.add_argument('--image',type=Path,help='Offline ATR instead of USB (writes modify this ATR only)')
    p.add_argument('--drive',type=int,choices=range(1,9),default=1)
    p.add_argument('--serial');p.add_argument('--device');p.add_argument('--execute',action='store_true')
    p.add_argument('--early-inverted-rts',action='store_true')
    p.add_argument('--write',action='store_true',help='Enable file writes in mount; default read-only')
    p.add_argument('--erase',help='Required destructive target, e.g. D1')
    p.add_argument('--density',choices=['sd','ed'])
    p.add_argument('--readback',action='store_true',help='Restore: additionally reread sectors and compare the entire disk (slower)')
    p.add_argument('--format',action='store_true',help='Physically format before restore')
    p.add_argument('--quick',action='store_true',help='Initialize filesystem only, matching disk geometry required')
    p.add_argument('--name',help='Atari file name for get')
    p.add_argument('--log',type=Path)
    p.add_argument('--journal-dir',type=Path,help='File-operation recovery journals for mounts')
    a=p.parse_args(argv)
    if a.operation=='devices':
        from lotharek.devices import discover
        print(json.dumps([d.as_dict() for d in discover()],indent=2));return 0
    if a.operation in ('get','backup','verify','restore','mount','mc') and a.path is None:p.error('This operation requires a path')
    if a.operation in ('backup','format') and not a.density:p.error('--density sd/ed required')
    if a.operation=='get' and not a.name:p.error('get requires --name')
    if a.quick and a.operation!='format':p.error('--quick is only valid for format')
    if a.readback and a.operation!='restore':p.error('--readback is only valid for restore; use verify for a separate comparison')
    if a.format and a.operation!='restore':p.error('--format is only valid for restore')
    destructive=a.operation in ('restore','format')
    if destructive and a.erase!=f'D{a.drive}':p.error(f'Explicit target required: --erase D{a.drive}')
    if not a.image and not a.execute:
        print('Plan only: '+a.operation+f' D{a.drive}; no USB access. Add --execute or use --image.');return 0
    if a.operation=='mc':
        from tools.mc_launcher import launch
        return launch(a)
    if a.operation=='mount':
        from mount import run_mount
        return run_mount(a)
    # Validate all inputs and refuse output overwrite before opening a disk.
    if a.operation in ('backup','get') and a.path.exists():raise ValueError('Output exists; choose a new file')
    source=decode_atr(a.path.read_bytes()) if a.operation in ('restore','verify') else None
    a.log=a.log or Path('logs')/(time.strftime('%Y%m%d-%H%M%S')+f'-{a.operation}-{time.time_ns()}.jsonl')
    print('Protocol: '+str(a.log.resolve()),flush=True)
    with session(image=a.image,writable=destructive,execute=a.execute,serial=a.serial,device=a.device,early=a.early_inverted_rts,log=a.log) as client:
        if a.operation=='status':print(client.read_drive_status(a.drive).hex())
        elif a.operation=='ls':
            from core.dos2 import read_directory,format_directory
            print(format_directory(read_directory(client,a.drive),a.drive))
        elif a.operation=='get':
            from core.dos2 import read_file
            data=read_file(client,a.drive,a.name)
            with a.path.open('xb') as f:f.write(data)
        elif a.operation=='backup':
            data=read_image(client,a.drive,a.density)
            with a.path.open('xb') as f:f.write(encode_atr(data));f.flush();os.fsync(f.fileno())
        elif a.operation=='verify':verify_image(client,a.drive,source[1])
        elif a.operation=='restore':
            print('ATR readback: '+('enabled' if a.readback else 'off; drive write-with-verify remains enabled'),flush=True)
            write_image(client,a.drive,*source,format_first=a.format,readback=a.readback)
        elif a.operation=='format':
            if a.quick:quick_format(client,a.drive,a.density)
            else:write_image(client,a.drive,a.density,blank_payload(a.density),format_first=True)
    print('Completed; no automatic retry.');return 0


if __name__=='__main__':
    try:sys.exit(main())
    except (OSError,ValueError,RuntimeError,KeyboardInterrupt) as exc:
        print('MCBinder: '+str(exc)+'; stopped, no automatic retry.',file=sys.stderr);sys.exit(1)

#!/usr/bin/python3
"""Reject truncated XEX records and missing/unmapped RUN vectors."""
from pathlib import Path
import sys


def verify(path):
    data=Path(path).read_bytes()
    if data[:2]!=b'\xff\xff':raise ValueError('Missing XEX signature')
    offset=2;blocks=[];memory={}
    while offset<len(data):
        if data[offset:offset+2]==b'\xff\xff':offset+=2;continue
        if len(data)-offset<4:raise ValueError('Truncated segment header')
        start=int.from_bytes(data[offset:offset+2],'little');end=int.from_bytes(data[offset+2:offset+4],'little');offset+=4
        size=end-start+1
        if size<1 or len(data)-offset<size:raise ValueError('Invalid/truncated segment')
        memory.update(enumerate(data[offset:offset+size],start));blocks.append((start,end));offset+=size
    if 0x2e0 not in memory or 0x2e1 not in memory:raise ValueError('RUN vector missing')
    entry=memory[0x2e0]|memory[0x2e1]<<8
    if not any(start<=entry<=end for start,end in blocks if start>0x2ff):raise ValueError('RUN entry not mapped to code')
    return len(blocks),entry

if __name__=='__main__':
    for path in sys.argv[1:]:
        count,entry=verify(path);print(f'{path}: {count} complete segments; RUN ${entry:04X}')

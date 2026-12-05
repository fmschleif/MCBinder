"""Deterministic 1050 wire model over a standard SD/ED ATR image."""
from pathlib import Path
import os
from .sio import checksum, SIOError


class ImageWire:
    def __init__(self, path, writable=False):
        from disk_image import decode_atr
        self.path=Path(path);self.density,self.payload=decode_atr(self.path.read_bytes())
        self.payload=bytearray(self.payload);self.writable=writable
        self.pending=None;self.input=bytearray();self.commands=[];self.asserted=False
        self.fault=None

    def clear_input(self):self.input.clear()
    def command(self,value):self.asserted=value
    def drain(self,count):pass
    def close(self):pass

    def write_all(self,data,phase):
        data=bytes(data)
        if checksum(data[:-1])!=data[-1]:self.input.extend(b'N');return
        if phase=='command':
            if not self.asserted or len(data)!=5:raise AssertionError('Invalid command framing')
            address,command,lo,hi=data[:4];sector=lo|hi<<8
            if not 0x31<=address<=0x38:raise AssertionError('Invalid disk address')
            self.commands.append((address,command,sector));self.input.extend(b'A')
            if command==0x57:
                self.pending=sector;return
            if command==0x53:
                result=bytes([(0 if self.writable else 8)|(0x80 if self.density=='ed' else 0),255,224,0])
            elif command==0x52:
                if not 1<=sector<=len(self.payload)//128:self.input.extend(b'E');return
                result=bytes(self.payload[(sector-1)*128:sector*128])
            elif command in (0x21,0x22):
                if not self.writable:self.input.extend(b'E');return
                self.density='sd' if command==0x21 else 'ed'
                self.payload=bytearray((720 if self.density=='sd' else 1040)*128)
                self.save();result=b'\xff\xff'+bytes(126)
            else:self.input.extend(b'N');return
            trailer=checksum(result)
            if self.fault=='checksum':trailer^=1;self.fault=None
            self.input.extend(b'C'+result+bytes([trailer]))
        elif phase=='data':
            if len(data)!=129 or self.pending is None:raise AssertionError('Unexpected write phase')
            sector,self.pending=self.pending,None
            self.input.extend(b'A')
            if not self.writable or not 1<=sector<=len(self.payload)//128:self.input.extend(b'E');return
            self.payload[(sector-1)*128:sector*128]=data[:-1];self.save()
            if self.fault=='lost-complete':self.fault=None;return
            self.input.extend(b'C')
        else:raise AssertionError('Unknown phase')

    def save(self):
        from disk_image import encode_atr
        # This model represents a mutable disk, including partial disk writes.
        with self.path.open('r+b') as stream:
            stream.write(encode_atr(self.payload));stream.truncate();stream.flush();os.fsync(stream.fileno())

    def read_exact(self,count,timeout,phase):
        if len(self.input)<count:raise SIOError(phase,'Simulated timeout/short reply')
        result=bytes(self.input[:count]);del self.input[:count];return result

"""Bounded JR1 read-reply decoder, independent of disk semantics."""


def decode(packet, max_length=8199):
    if len(packet) < 6 or packet[:3] != b'JR\1' or packet[3] not in (0, 1):
        raise ValueError('invalid payload envelope')
    length = int.from_bytes(packet[4:6], 'little')
    if not 1 <= length <= min(8199, max_length):
        raise ValueError('invalid original length')
    body = packet[6:]
    if packet[3] == 0:
        if len(body) != length:
            raise ValueError('raw length mismatch')
        return body
    out = bytearray()
    position = 0
    while position < len(body):
        value = body[position]
        position += 1
        if value == 0x90:
            if position == len(body):
                raise ValueError('truncated escape')
            count = body[position]
            position += 1
            if count:
                if count < 4 or position == len(body):
                    raise ValueError('invalid run')
                value = body[position]
                position += 1
                if len(out)+count > length:
                    raise ValueError('decoded length overflow')
                out.extend(bytes([value])*count)
                continue
        if len(out) == length:
            raise ValueError('decoded length overflow')
        out.append(value)
    if len(out) != length:
        raise ValueError('decoded length mismatch')
    return bytes(out)

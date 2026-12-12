import hashlib
import struct

from chipathon2026_integration.layout_hash import layout_sha256


def gds(timestamp=1, coordinate=10, name=b'cell', layer=1):
    def record(tag, data=b''):
        return struct.pack('>HH', len(data) + 4, tag) + data
    return b''.join([
        record(0x0002, struct.pack('>h', 600)),
        record(0x0102, struct.pack('>12h', *([timestamp] * 12))),
        record(0x0206, b'LIB0'), record(0x0305, bytes(16)),
        record(0x0502, struct.pack('>12h', *([timestamp] * 12))),
        record(0x0606, name), record(0x0800),
        record(0x0D02, struct.pack('>h', layer)),
        record(0x1003, struct.pack('>ii', coordinate, 0)),
        record(0x1100), record(0x0700), record(0x0400)])


def test_gds_identity_ignores_timestamps_and_padding_only(tmp_path):
    path = tmp_path / 'chip.gds'
    path.write_bytes(gds())
    original = layout_sha256(path)
    path.write_bytes(gds(timestamp=2) + bytes(100))
    assert layout_sha256(path) == original
    for changed in (gds(coordinate=11), gds(name=b'next'), gds(layer=2)):
        path.write_bytes(changed)
        assert layout_sha256(path) != original


def test_bad_streams_keep_byte_identity(tmp_path):
    path = tmp_path / 'chip.gds'
    for data in (b'not GDS', gds()[:-1], gds() + b'bad', b'\x00\x06\x00\x02\x00\x01\x00'):
        path.write_bytes(data)
        assert layout_sha256(path) == hashlib.sha256(data).hexdigest()

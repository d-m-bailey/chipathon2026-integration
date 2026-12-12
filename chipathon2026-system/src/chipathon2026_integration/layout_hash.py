"""Conservative GDS identity ignoring only library/cell timestamp payloads."""
from __future__ import annotations

import hashlib
from pathlib import Path


def layout_sha256(path: Path) -> str:
    """Hash GDS records with BGNLIB/BGNSTR timestamps zeroed, without rewriting.

    Unknown/non-GDS or malformed streams fall back to byte identity. Record
    ordering, names, properties, units, hierarchy and geometry remain significant.
    """
    digest = hashlib.sha256(b'chipathon-gds-no-timestamps-v1\0')
    try:
        with path.open('rb') as source:
            if source.read(4) != b'\x00\x06\x00\x02':
                raise ValueError('not GDSII')
            source.seek(0)
            ended = False
            while header := source.read(4):
                if len(header) != 4:
                    raise ValueError('truncated record header')
                size = int.from_bytes(header[:2], 'big')
                if size < 4 or size % 2:
                    raise ValueError('invalid record size')
                data = source.read(size - 4)
                if len(data) != size - 4:
                    raise ValueError('truncated record')
                if header[2:] in (b'\x01\x02', b'\x05\x02'):
                    if size != 28:
                        raise ValueError('invalid timestamp record')
                    data = bytes(24)
                digest.update(header)
                digest.update(data)
                if header[2:] == b'\x04\x00':
                    # GDS files may be padded with zero bytes after ENDLIB.
                    if size != 4:
                        raise ValueError('invalid ENDLIB')
                    while padding := source.read(1024 * 1024):
                        if any(padding):
                            raise ValueError('invalid trailing data')
                    ended = True
                    break
            if not ended:
                raise ValueError('missing ENDLIB')
        return digest.hexdigest()
    except ValueError:
        raw = hashlib.sha256()
        with path.open('rb') as source:
            while chunk := source.read(1024 * 1024):
                raw.update(chunk)
        return raw.hexdigest()


def content_sha256(path: Path) -> str:
    """Use timestamp-insensitive identity for GDS; byte identity for other files."""
    if path.suffix.lower() in ('.gds', '.gdsii'):
        return layout_sha256(path)
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()

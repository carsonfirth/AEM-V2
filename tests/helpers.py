"""Small assertion helpers shared by the test modules."""

import pytest

from aem.errors import AdminError


def fails(site, code, fn, *args, **kwargs):
    """Assert the operation raises AdminError(code) and leaves the data unchanged."""
    before = site.to_dict()
    with pytest.raises(AdminError) as exc:
        fn(site, *args, **kwargs)
    assert exc.value.code == code, exc.value.message
    assert site.to_dict() == before, "a failed operation must not change anything"
    return exc.value


# ---- tiny MP4 files for the fast-start tests ---------------------------------

def mp4_box(kind: bytes, payload: bytes) -> bytes:
    import struct
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def build_mp4(chunks: list[bytes], moov_first: bool = False, co64: bool = False,
              tracks: int = 1, between: bytes = b"") -> tuple[bytes, list[bytes]]:
    """An MP4-shaped file: ftyp, mdat (the chunks), optional boxes in ``between``,
    and moov with one offset table per track (each pointing at every chunk).
    Returns (file, chunks); the offset tables are correct for the layout built."""
    import struct
    ftyp = mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")

    def moov(offsets):
        width, fmt, kind = (8, ">Q", b"co64") if co64 else (4, ">I", b"stco")
        table = mp4_box(kind, b"\x00\x00\x00\x00" + struct.pack(">I", len(offsets))
                        + b"".join(struct.pack(fmt, o) for o in offsets))
        stbl = mp4_box(b"stbl", mp4_box(b"stsd", b"\x00" * 8) + table)
        trak = mp4_box(b"trak", mp4_box(b"tkhd", b"\x00" * 20)
                       + mp4_box(b"mdia", mp4_box(b"minf", stbl)))
        return mp4_box(b"moov", mp4_box(b"mvhd", b"\x00" * 100) + trak * tracks)

    def offsets(mdat_start):
        out, pos = [], mdat_start + 8
        for c in chunks:
            out.append(pos)
            pos += len(c)
        return out

    mdat = mp4_box(b"mdat", b"".join(chunks))
    if moov_first:
        size = len(moov(offsets(0)))  # same size whatever the offsets
        start = len(ftyp) + size
        return ftyp + moov(offsets(start)) + mdat + between, chunks
    start = len(ftyp)
    return ftyp + mdat + between + moov(offsets(start)), chunks


def chunk_offsets(data: bytes) -> list[int]:
    """Every chunk offset in the file's stco/co64 tables (test helper)."""
    import re
    import struct
    out = []
    for m in re.finditer(rb"(stco|co64)", data):
        kind, at = m.group(1), m.start() + 4
        (count,) = struct.unpack(">I", data[at + 4:at + 8])
        width, fmt = (4, ">I") if kind == b"stco" else (8, ">Q")
        out += [struct.unpack(fmt, data[at + 8 + i * width:at + 8 + (i + 1) * width])[0]
                for i in range(count)]
    return out

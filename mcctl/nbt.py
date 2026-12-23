"""A small, read-only reader for Minecraft's NBT format (what `level.dat` is written in). Pure: no other module is imported.

A world file comes from anywhere (a friend, a download), so every read is bounds-checked, the unpacked size, the nesting depth and
the size of each list are limited, and bad data raises `NbtError` instead of anything else. Nothing here writes.
"""
import gzip
import struct
import zlib

MAX_BYTES = 4 * 1024 * 1024         # unpacked size; a level.dat is tens of KB, and a bomb must not eat the memory
MAX_DEPTH = 64
MAX_NODES = 400_000                 # values in one file; 16 MB of empty compounds would otherwise become millions of objects

END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTE_ARRAY, STRING, LIST, COMPOUND, INT_ARRAY, LONG_ARRAY = range(13)
FIXED = {BYTE: ">b", SHORT: ">h", INT: ">i", LONG: ">q", FLOAT: ">f", DOUBLE: ">d"}


class NbtError(ValueError):
    pass


class _Reader:
    def __init__(self, data):
        self.data, self.pos, self.nodes = data, 0, 0

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise NbtError("the file ends in the middle of a value")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def unpack(self, fmt):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self):
        return self.take(self.unpack(">H")).decode("utf-8", errors="replace")

    def payload(self, tag, depth):
        if depth > MAX_DEPTH:
            raise NbtError("nested too deeply")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise NbtError("far more values than any level.dat holds")
        if tag in FIXED:
            return self.unpack(FIXED[tag])
        if tag == STRING:
            return self.string()
        if tag == BYTE_ARRAY:
            return self.take(self.unpack(">i"))
        if tag == INT_ARRAY:
            n = self.unpack(">i")
            return list(struct.unpack(f">{n}i", self.take(n * 4))) if n >= 0 else self.take(-1)
        if tag == LONG_ARRAY:
            n = self.unpack(">i")
            return list(struct.unpack(f">{n}q", self.take(n * 8))) if n >= 0 else self.take(-1)
        if tag == LIST:
            elem, n = self.unpack(">B"), self.unpack(">i")
            if n < 0 or (elem == END and n > 0) or n > len(self.data) - self.pos:      # every element takes at least a byte
                raise NbtError("a list with an impossible length")
            return [self.payload(elem, depth + 1) for _ in range(n)]
        if tag == COMPOUND:
            out = {}
            while True:
                child = self.unpack(">B")
                if child == END:
                    return out
                name = self.string()
                out[name] = self.payload(child, depth + 1)
        raise NbtError(f"unknown tag type {tag}")


def loads(data):
    """(root name, root value) of uncompressed NBT bytes."""
    r = _Reader(data)
    tag = r.unpack(">B")
    if tag != COMPOUND:
        raise NbtError("not an NBT file (it does not start with a compound)")
    name = r.string()
    return name, r.payload(COMPOUND, 0)


def unpack(raw):
    """gzip (level.dat's usual form) or already plain NBT bytes -> plain bytes, refusing more than MAX_BYTES."""
    if raw[:2] == b"\x1f\x8b":
        try:
            data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, MAX_BYTES + 1)
        except (zlib.error, EOFError, gzip.BadGzipFile) as e:
            raise NbtError(f"not a readable gzip file ({e})") from e
        if len(data) > MAX_BYTES:
            raise NbtError("far bigger than any level.dat")
        return data
    return raw


def load_bytes(raw):
    """The root compound of a (gzip) NBT file's bytes."""
    return loads(unpack(raw))[1]


def load_file(path):
    """The root compound of an NBT file on disk. Raises NbtError (a ValueError) for anything that is not a sane NBT file."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise NbtError(f"can't read it ({e.strerror or e})") from e
    if len(raw) > MAX_BYTES:
        raise NbtError("far bigger than any level.dat")
    return load_bytes(raw)

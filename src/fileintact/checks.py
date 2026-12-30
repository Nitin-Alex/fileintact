"""One check per file format. Files are only ever opened for reading.

Most formats record, somewhere near the start or end, how long the file has to
be. Each check works out that length and compares it with the real one, so it
reads very little of the file. gzip records nothing useful, so it is read whole.
"""

import os
import re
import struct
import zlib
from typing import NamedTuple, Optional

OK = "ok"
BROKEN = "broken"
UNKNOWN = "unknown"  # not a format we know, or its length cannot be worked out
ERROR = "error"  # the operating system would not let us read it

# File names that promise data. An empty file or a web page is only reported
# under one of these names, because an empty notes.txt is nobody's problem.
DATA_SUFFIXES = {
    ".nc", ".nc3", ".nc4", ".cdf", ".netcdf",
    ".h5", ".hdf5", ".he5", ".hdf",
    ".grib", ".grb", ".gb", ".grib1", ".grb1", ".grib2", ".grb2", ".gb2",
    ".fits", ".fit", ".fts",
    ".tif", ".tiff", ".gtiff",
    ".parquet", ".pq",
    ".zip", ".npz", ".gz", ".tgz",
}  # fmt: skip
GRIB_SUFFIXES = {s for s in DATA_SUFFIXES if s.startswith((".gr", ".gb"))}

CHUNK = 1 << 20


class Result(NamedTuple):
    path: str
    status: str
    format: Optional[str]
    reason: str

    @property
    def broken(self):
        return self.status == BROKEN


class Broken(Exception):
    """The file is damaged. The message is the reason shown to the user."""


class Unsure(Exception):
    """The file may be fine, but its length cannot be worked out."""


class Reader:
    """Reads at a position, and never asks for more than the file holds."""

    def __init__(self, handle):
        self.handle = handle
        self.size = os.fstat(handle.fileno()).st_size

    def at(self, offset, count):
        if offset + count > self.size:
            raise Broken("cut short: the file ends inside its own index or header")
        self.handle.seek(offset)
        data = self.handle.read(count)
        if len(data) != count:
            raise Broken("cut short: the file ended while it was being read")
        return data

    def upto(self, offset, count):
        return self.at(offset, max(0, min(count, self.size - offset)))

    def number(self, offset, code):
        return struct.unpack(code, self.at(offset, struct.calcsize(code)))[0]

    def need(self, expected):
        if self.size < expected:
            missing = expected - self.size
            raise Broken(
                f"cut short: {self.size:,} bytes, should be at least "
                f"{expected:,} ({missing:,} missing)"
            )


# --- classic netCDF -------------------------------------------------------

NC_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 4, 6: 8, 7: 1, 8: 2, 9: 4, 10: 8, 11: 8}


def check_netcdf(r):
    version = r.at(3, 1)[0]
    wide = version == 5  # CDF-5 stores counts in 8 bytes
    offset_code = ">I" if version == 1 else ">Q"
    pos = 4

    def number(code):
        nonlocal pos
        value = r.number(pos, code)
        pos += struct.calcsize(code)
        return value

    def count():
        return number(">Q" if wide else ">I")

    def skip(length):
        nonlocal pos
        pos += length + (-length % 4)
        if pos > r.size:
            raise Broken("cut short: the file ends inside its header")

    def listing(tag):
        found, items = number(">I"), count()
        if found not in (0, tag) or (found == 0 and items):
            raise Broken("damaged: the header does not make sense")
        return items

    def size_of_type():
        kind = number(">I")
        if kind not in NC_SIZES:
            raise Broken("damaged: the header does not make sense")
        return NC_SIZES[kind]

    def attributes():
        for _ in range(listing(12)):
            skip(count())
            width = size_of_type()
            skip(count() * width)

    records = count()
    streaming = records == (2**64 - 1 if wide else 2**32 - 1)
    dims = []
    for _ in range(listing(10)):
        skip(count())
        dims.append(count())
    attributes()

    end = 0
    record_vars = []
    for _ in range(listing(11)):
        skip(count())
        shape = []
        for _ in range(count()):
            index = count()
            if index >= len(dims):
                raise Broken("damaged: the header does not make sense")
            shape.append(dims[index])
        attributes()
        size = size_of_type()
        count()  # the stored size is unreliable for big variables: use the shape
        begin = number(offset_code)
        is_record = bool(shape) and shape[0] == 0
        for length in shape[1:] if is_record else shape:
            size *= length
        if is_record:
            record_vars.append((begin, size))
        elif size:
            end = max(end, begin + size)

    if record_vars and records and not streaming:
        # Records are padded to 4 bytes, unless there is only one such variable.
        if len(record_vars) == 1:
            stride = record_vars[0][1]
        else:
            stride = sum(size + (-size % 4) for _, size in record_vars)
        for begin, size in record_vars:
            if size:
                end = max(end, begin + (records - 1) * stride + size)
    r.need(max(end, pos))
    if record_vars and streaming:
        raise Unsure("the file does not record how many time steps it should have")


# --- HDF5 and netCDF-4 ----------------------------------------------------

HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"


def find_hdf5(r):
    """The signature sits at byte 0, or at 512, 1024, 2048... after user data."""
    offset = 0
    while offset + 8 <= r.size:
        if r.at(offset, 8) == HDF5_MAGIC:
            return offset
        offset = offset * 2 or 512
    return None


def check_hdf5(r):
    start = find_hdf5(r)
    version = r.at(start + 8, 1)[0]
    if version in (0, 1):
        width = r.at(start + 13, 1)[0]
        base_at = start + (24 if version == 0 else 28)
        end_at = base_at + 2 * width
    elif version in (2, 3):
        width = r.at(start + 9, 1)[0]
        base_at = start + 12
        end_at = base_at + 2 * width
    else:
        raise Unsure(f"HDF5 superblock version {version} is newer than this tool")
    if width not in (2, 4, 8):
        raise Broken("damaged: the header does not make sense")

    def address(offset):
        return int.from_bytes(r.at(offset, width), "little")

    undefined = 256**width - 1
    end = address(end_at)
    if end == undefined:
        raise Broken("never finished: the program writing it did not close it")
    if version < 2 and address(end_at + width) != undefined:
        raise Unsure("one part of an HDF5 file that is split over several files")
    # The stored end counts from the base address. If user data was added in
    # front later, the whole file moved along by the difference.
    r.need(end - address(base_at) + start)


# --- GRIB -----------------------------------------------------------------


def next_grib(r, offset, limit=None):
    """Position of the next message, or None. Headers may sit in between."""
    stop = r.size if limit is None else min(r.size, limit)
    while offset < stop:
        block = r.upto(offset, CHUNK)
        found = block.find(b"GRIB")
        if found >= 0:
            return offset + found
        if offset + len(block) >= r.size:
            return None
        offset += len(block) - 3
    return None


def grib1_length(r, start, length):
    """Messages over 8 MB store their length in units of 120 bytes."""
    if not length & 0x800000:
        return length
    pos = start + 8
    flags = r.at(pos + 7, 1)[0]
    pos += int.from_bytes(r.at(pos, 3), "big")
    for present in (flags & 0x80, flags & 0x40):
        if present:
            pos += int.from_bytes(r.at(pos, 3), "big")
    data = int.from_bytes(r.at(pos, 3), "big")
    if data >= 120:
        return length
    return (length & 0x7FFFFF) * 120 - data + 4


def check_grib(r):
    pos = next_grib(r, 0)
    messages = 0
    while pos is not None:
        if pos + 16 > r.size:
            raise Broken(f"cut short: ends at the start of message {messages + 1}")
        head = r.at(pos, 16)
        edition = head[7]
        if edition == 1:
            length = grib1_length(r, pos, int.from_bytes(head[4:7], "big"))
        elif edition == 2:
            length = int.from_bytes(head[8:16], "big")
        elif messages:
            pos = next_grib(r, pos + 4)  # the letters GRIB in some other text
            continue
        else:
            raise Unsure(f"GRIB edition {edition} is not covered")
        if length < 20:
            raise Broken(f"damaged: message {messages + 1} has an impossible length")
        if pos + length > r.size:
            raise Broken(
                f"cut short: message {messages + 1} needs "
                f"{pos + length - r.size:,} more bytes"
            )
        if r.at(pos + length - 4, 4) != b"7777":
            raise Broken(f"damaged: message {messages + 1} has no end marker")
        messages += 1
        end = pos + length
        pos = next_grib(r, end)
    if r.size == end + 1:
        return  # some downloaders take one byte too many from a larger file
    tail = r.upto(max(end, r.size - 3), 3).lstrip(b"\0")
    if tail and b"GRIB".startswith(tail):
        raise Broken(f"cut short: ends at the start of message {messages + 1}")


# --- FITS -----------------------------------------------------------------

BLOCK = 2880


def fits_header(r, pos):
    """Reads one header. Returns its sizes and where its data starts."""
    cards = {}
    while True:
        if pos + BLOCK > r.size:
            raise Broken("cut short: the file ends inside a header")
        block = r.at(pos, BLOCK)
        pos += BLOCK
        for i in range(0, BLOCK, 80):
            card = block[i : i + 80]
            key = card[:8].rstrip()
            if key == b"END":
                return cards, pos
            if card[8:10] == b"= " and key not in cards:
                cards[key] = card[10:].split(b"/")[0].strip()


def check_fits(r):
    pos = 0
    while True:
        cards, pos = fits_header(r, pos)

        def value(key, default):
            try:
                return int(cards.get(key, default))
            except ValueError:
                raise Broken("damaged: a header does not make sense") from None

        axes = [value(b"NAXIS%d" % n, 0) for n in range(1, value(b"NAXIS", 0) + 1)]
        if cards.get(b"GROUPS") == b"T" and axes and axes[0] == 0:
            axes = axes[1:]  # the old "random groups" layout
        size = 1 if axes else 0
        for axis in axes:
            size *= axis
        size = (size + value(b"PCOUNT", 0)) * value(b"GCOUNT", 1)
        size *= abs(value(b"BITPIX", 8)) // 8
        if size < 0:
            raise Broken("damaged: a header does not make sense")
        r.need(pos + size)
        pos += size + (-size % BLOCK)
        if pos > r.size:
            # The data so far is whole, but a cut that lands in the filler loses
            # any parts that came after it, and a proper file is always filled.
            raise Broken(
                "cut short or badly written: it stops before the end of a block, "
                "so later parts may be missing"
            )
        if pos == r.size:
            return
        following = r.upto(pos, 8)
        if not b"XTENSION".startswith(following):
            return  # leftovers after the last part are allowed


# --- TIFF -----------------------------------------------------------------

TIFF_WIDTHS = {
    1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8,
    13: 4, 16: 8, 17: 8, 18: 8,
}  # fmt: skip
TIFF_CODES = {1: "B", 3: "H", 4: "I", 13: "I", 16: "Q", 18: "Q"}
POINTER_TAGS = {273, 279, 324, 325, 330}


def check_tiff(r):
    order = "<" if r.at(0, 2) == b"II" else ">"
    big = r.number(2, order + "H") == 43
    word = order + ("Q" if big else "I")
    word_size = struct.calcsize(word)
    entry_size = 20 if big else 12
    todo = [r.number(8 if big else 4, word)]
    seen = set()
    if todo == [0]:
        raise Broken("never finished: it has no image directory")

    end = 0
    while todo:
        pos = todo.pop()
        if pos == 0 or pos in seen:
            continue
        seen.add(pos)
        if pos >= r.size:
            raise Broken(
                f"cut short: its image directory should be at byte {pos:,}, "
                f"but the file ends at {r.size:,}"
            )
        entries = r.number(pos, order + ("Q" if big else "H"))
        pos += 8 if big else 2
        table = r.at(pos, entries * entry_size)
        found = {}
        for i in range(0, len(table), entry_size):
            tag, kind = struct.unpack_from(order + "HH", table, i)
            count = struct.unpack_from(word, table, i + 4)[0]
            length = count * TIFF_WIDTHS.get(kind, 0)
            where = pos + i + 4 + word_size
            if length > word_size:
                where = r.number(where, word)
                end = max(end, where + length)
            if tag in POINTER_TAGS and kind in TIFF_CODES:
                r.need(where + length)
                raw = r.at(where, length)
                found[tag] = struct.unpack(f"{order}{count}{TIFF_CODES[kind]}", raw)
        for offsets, counts in ((273, 279), (324, 325)):
            for start, length in zip(found.get(offsets, ()), found.get(counts, ())):
                if length:  # zero length marks a tile left out on purpose
                    end = max(end, start + length)
        todo.extend(found.get(330, ()))
        after = pos + len(table)
        todo.append(r.number(after, word))
    r.need(end)


# --- Parquet --------------------------------------------------------------


def check_parquet(r):
    if r.size < 12 or r.at(r.size - 4, 4) != r.at(0, 4):
        raise Broken("cut short: the index at the end of the file is missing")
    footer = r.number(r.size - 8, "<I")
    if footer + 12 > r.size:
        raise Broken("damaged: the index is larger than the file")


# --- zip ------------------------------------------------------------------


def check_zip(r):
    tail_at = max(0, r.size - 65557)
    tail = r.upto(tail_at, 65557)
    found = tail.rfind(b"PK\x05\x06")
    while found >= 0:
        if len(tail) - found >= 22:
            comment = struct.unpack_from("<H", tail, found + 20)[0]
            if found + 22 + comment <= len(tail):
                break
        found = tail.rfind(b"PK\x05\x06", 0, found)
    if found < 0:
        raise Broken("cut short: the list of contents at the end is missing")
    end = tail_at + found
    size, offset = struct.unpack_from("<II", tail, found + 12)
    if 0xFFFFFFFF in (size, offset) and end >= 20:
        locator = r.at(end - 20, 20)
        if locator[:4] == b"PK\x06\x07":
            record = r.at(struct.unpack_from("<Q", locator, 8)[0], 56)
            size, offset = struct.unpack_from("<QQ", record, 40)
    if offset + size > end:
        raise Broken("damaged: part of the contents is missing")


# --- gzip -----------------------------------------------------------------


def check_gzip(r):
    r.handle.seek(0)
    data = r.handle.read(CHUNK)
    first = True
    while data:
        if not first:
            # Another compressed part may follow; padding or leftovers may too.
            if len(data) < 2:
                data += r.handle.read(CHUNK)
            if data == b"\x1f":
                raise Broken("cut short: ends at the start of another part")
            if not data.startswith(b"\x1f\x8b"):
                return
        unpacker = zlib.decompressobj(31)
        while not unpacker.eof:
            if not data:
                raise Broken("cut short: the compressed data stops too early")
            try:
                unpacker.decompress(data, CHUNK)
            except zlib.error:
                raise Broken("damaged: the compressed data does not unpack") from None
            data = unpacker.unconsumed_tail
            if not data and not unpacker.eof:
                data = r.handle.read(CHUNK)
        data = unpacker.unused_data or r.handle.read(CHUNK)
        first = False


# --- which check to use ---------------------------------------------------


def identify(r, head, suffix):
    if head[:3] == b"CDF" and head[3:4] in (b"\x01", b"\x02", b"\x05"):
        return "netCDF", check_netcdf
    if head[:4] == b"GRIB":
        return "GRIB", check_grib
    # .hdr files are FITS headers saved on their own, with no data to follow.
    if head[:9] == b"SIMPLE  =" and suffix != ".hdr":
        return "FITS", check_fits
    if head[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
        return "TIFF", check_tiff
    if head[:4] in (b"PAR1", b"PARE"):
        return "Parquet", check_parquet
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip", check_zip
    if head[:3] == b"\x1f\x8b\x08":
        return "gzip", check_gzip
    if find_hdf5(r) is not None:
        return "HDF5", check_hdf5
    if suffix in GRIB_SUFFIXES and next_grib(r, 0, 1024) is not None:
        return "GRIB", check_grib
    return None, None


def not_data(head, size):
    """Why a file with a data file's name holds no data, or None."""
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if re.match(rb"<(!doctype html|html|head|body|script)\b", text) or (
        text.startswith((b"<?xml", b"<!--")) and b"<html" in text
    ):
        return "not data: it is a web page, often a login or error page"
    if re.match(rb"(<\?xml[^>]*>\s*)?<(\w+:)?(error|exceptionreport|serviceexception)", text):
        return "not data: it is an error message from a server"
    if re.match(rb'\{\s*"(error|errors|message|detail|status|code)"', text):
        return "not data: it is an error message from a server"
    if size < 16:
        return f"cut short: only {size} bytes long"
    if not head[:16].strip(b"\0"):
        return "damaged: it starts with zeros where the header should be"
    return None


def check(path, expected_size=None):
    """Check one file and return a Result. Never changes the file.

    If you know how many bytes the file should have, for example because the
    server said so, pass expected_size. Any other size is then broken, which
    catches every cut in every format.
    """
    path = os.fspath(path)
    suffix = os.path.splitext(path)[1].lower()
    named_as_data = suffix in DATA_SUFFIXES
    kind = None
    try:
        with open(path, "rb") as handle:
            r = Reader(handle)
            if expected_size is not None and r.size != expected_size:
                word = "cut short" if r.size < expected_size else "wrong size"
                reason = f"{word}: {r.size:,} bytes, expected {expected_size:,}"
                return Result(path, BROKEN, None, reason)
            if r.size == 0:
                if named_as_data:
                    return Result(path, BROKEN, None, "empty: 0 bytes")
                return Result(path, UNKNOWN, None, "not a format this tool knows")
            head = r.upto(0, 1024)
            kind, checker = identify(r, head, suffix)
            if checker is None:
                reason = not_data(head, r.size) if named_as_data else None
                if reason:
                    return Result(path, BROKEN, None, reason)
                return Result(path, UNKNOWN, None, "not a format this tool knows")
            checker(r)
    except Broken as problem:
        return Result(path, BROKEN, kind, str(problem))
    except Unsure as problem:
        return Result(path, UNKNOWN, kind, str(problem))
    except OSError as problem:
        return Result(path, ERROR, kind, f"could not be read: {problem.strerror}")
    return Result(path, OK, kind, "complete")

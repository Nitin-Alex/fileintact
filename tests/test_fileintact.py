"""Builds a small file in each format, then cuts it at every possible point.

The files are built here byte by byte, so the tests need nothing but Python.
"""

import contextlib
import gzip
import io
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fileintact import BROKEN, ERROR, OK, UNKNOWN, check, scan  # noqa: E402
from fileintact.cli import main  # noqa: E402

HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"


def netcdf(version=1, records=3, record_vars=2):
    """A fixed variable of 5 shorts, then record variables of 3 shorts each."""
    count = ">Q" if version == 5 else ">I"
    offset = ">I" if version == 1 else ">Q"

    def n(value):
        return struct.pack(count, value)

    def name(text):
        return n(len(text)) + text + b"\0" * (-len(text) % 4)

    def tag(value):
        return struct.pack(">I", value)

    def build(begins):
        out = b"CDF" + bytes([version]) + n(records)
        out += tag(10) + n(3)
        out += name(b"time") + n(0) + name(b"x") + n(3) + name(b"five") + n(5)
        out += tag(12) + n(1) + name(b"title") + tag(2) + n(5) + b"hello\0\0\0"
        out += tag(11) + n(1 + record_vars)
        shapes = [[2]] + [[0, 1]] * record_vars
        for i, (shape, begin) in enumerate(zip(shapes, begins)):
            out += name(b"v%d" % i) + n(len(shape)) + b"".join(map(n, shape))
            out += tag(0) + n(0) + tag(3) + n(8) + struct.pack(offset, begin)
        return out

    size = len(build([0] * (1 + record_vars)))
    stride = 6 if record_vars == 1 else 8
    begins = [size] + [size + 12 + 8 * i for i in range(record_vars)]
    body = b"\1" * 10 + b"\0\0"
    real_records = 3 if records > 1000 else records
    body += (b"\2" * 6 + b"\0" * (stride - 6)) * (record_vars * real_records)
    return build(begins) + body


def hdf5(version=0, user_block=0, moved=0, end=None):
    size = 400
    end = user_block + size if end is None else end
    none = 2**64 - 1
    if version < 2:
        head = HDF5_MAGIC + bytes([version, 0, 0, 0, 0, 8, 8, 0]) + b"\0" * 8
        head += b"\0" * (4 if version else 0)
        head += struct.pack("<4Q", user_block, none, end, none)
    else:
        head = HDF5_MAGIC + bytes([version, 8, 8, 0])
        head += struct.pack("<4Q", user_block, none, end, 48)
    return b"\0" * (user_block + moved) + head + b"\7" * (size - len(head))


def grib1(payload=30):
    length = 8 + payload + 4
    return b"GRIB" + length.to_bytes(3, "big") + b"\1" + b"\3" * payload + b"7777"


def grib2(payload=30):
    length = 16 + payload + 4
    head = b"GRIB\0\0\0\2" + length.to_bytes(8, "big")
    return head + b"\3" * payload + b"7777"


def big_grib1():
    """Over 8 MB, where the length is stored in units of 120 bytes."""
    section1 = (28).to_bytes(3, "big") + b"\0" * 25
    total = 120 * 70000
    padding = 50
    section4 = (padding + 4).to_bytes(3, "big")
    body = section1 + section4
    head = b"GRIB" + (70000 | 0x800000).to_bytes(3, "big") + b"\1"
    length = total - (padding + 4) + 4
    return head + body + b"\5" * (length - 8 - len(body) - 4) + b"7777"


def fits(parts=2, pad=True):
    def header(cards):
        text = b"".join(c.ljust(80) for c in cards + [b"END"])
        return text + b" " * (-len(text) % 2880)

    out = b""
    for i in range(parts):
        first = b"SIMPLE  =                    T" if i == 0 else b"XTENSION= 'IMAGE   '"
        out += header(
            [first, b"BITPIX  =                  -32 / float", b"NAXIS   =  2"]
            + [b"NAXIS1  =                   30", b"NAXIS2  =    40 / rows"]
        )
        data = b"\1" * (30 * 40 * 4)
        out += data + b"\0" * (-len(data) % 2880 if pad or i < parts - 1 else 0)
    return out


def tiff(order="<", big=False, sparse=False):
    """Two strips of image data in front, and the directory at the end."""
    word = "Q" if big else "I"
    kind = 16 if big else 4
    start = 16 if big else 8
    strips = [start, start + 50]
    counts = [50, 0 if sparse else 50]
    arrays = start + 100
    size = struct.calcsize(word) * 2
    directory = arrays + 2 * size
    out = b"II" if order == "<" else b"MM"
    if big:
        out += struct.pack(order + "HHHQ", 43, 8, 0, directory)
    else:
        out += struct.pack(order + "HI", 42, directory)
    out += b"\1" * 100
    out += struct.pack(f"{order}4{word}", *strips, *counts)
    entries = [(256, kind, 1, 10), (273, kind, 2, arrays), (279, kind, 2, arrays + size)]
    out += struct.pack(order + ("Q" if big else "H"), len(entries))
    for entry in entries:
        out += struct.pack(f"{order}HH{word}{word}", *entry)
    return out + struct.pack(order + word, 0)


def parquet():
    return b"PAR1" + b"\1" * 50 + b"\2" * 20 + struct.pack("<I", 20) + b"PAR1"


def zipped(comment=b""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("a.txt", "hello " * 20)
        z.writestr("b.txt", "there " * 20)
        z.comment = comment
    return out.getvalue()


GOOD = {
    "classic.nc": netcdf(),
    "offset64.nc": netcdf(version=2),
    "cdf5.nc": netcdf(version=5),
    "one_record_variable.nc": netcdf(record_vars=1),
    "no_records_yet.nc": netcdf(records=0),
    "v0.h5": hdf5(0),
    "v1.h5": hdf5(1),
    "v2.h5": hdf5(2),
    "v3.h5": hdf5(3),
    "user_block.h5": hdf5(0, user_block=512),
    "moved.h5": hdf5(2, moved=1024),
    "one.grib": grib1(),
    "one.grib2": grib2(),
    "several.grib": grib1() + grib2() + grib1(),
    "gaps.grib": grib1() + b"\0" * 40 + grib2() + b"\r\r\n",
    "bulletin.grib": b"\1\r\r\n123\r\r\nHTXX KWBC\r\r\n" + grib2(),
    "image.fits": fits(),
    "little.tif": tiff("<"),
    "big_endian.tif": tiff(">"),
    "bigtiff.tif": tiff("<", big=True),
    "sparse.tif": tiff("<", sparse=True),
    "table.parquet": parquet(),
    "files.zip": zipped(),
    "comment.zip": zipped(b"a comment"),
    "text.gz": gzip.compress(b"hello " * 100),
    "two_parts.gz": gzip.compress(b"hello") + gzip.compress(b"there"),
    "padded.gz": gzip.compress(b"hello") + b"\0" * 100,
}

# Cuts that lose no data (filler bytes), or that nothing in the file gives away
# (the end of a GRIB message). These are the limits stated in the README.
HARMLESS_OR_HIDDEN = {
    "classic.nc": lambda b: {len(b) - 1, len(b) - 2},
    "offset64.nc": lambda b: {len(b) - 1, len(b) - 2},
    "cdf5.nc": lambda b: {len(b) - 1, len(b) - 2},
    "no_records_yet.nc": lambda b: {len(b) - 1, len(b) - 2},
    "several.grib": lambda b: {
        len(messages) + extra
        for messages in (grib1(), grib1() + grib2())
        for extra in (0, 1)
    },
    "gaps.grib": lambda b: (
        set(range(len(grib1()), len(grib1()) + 41)) | set(range(len(b) - 3, len(b)))
    ),
    "bulletin.grib": lambda b: set(range(16, b.index(b"GRIB") + 4)),
    "image.fits": lambda b: {2880 + 5760},
    "two_parts.gz": lambda b: {len(gzip.compress(b"hello"))},
    "padded.gz": lambda b: set(range(len(b) - 100, len(b))),
}


class FileTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def write(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return path

    def status(self, name, data):
        return check(self.write(name, data)).status


class Checks(FileTest):
    def test_complete_files_pass(self):
        for name, data in GOOD.items():
            with self.subTest(name):
                result = check(self.write(name, data))
                self.assertEqual((result.status, result.reason), (OK, "complete"))

    def test_every_cut_is_found(self):
        for name, data in GOOD.items():
            path = self.write(name, data)
            allowed = HARMLESS_OR_HIDDEN.get(name, lambda b: set())(data)
            missed = set()
            for size in range(len(data) - 1, -1, -1):
                os.truncate(path, size)
                if check(path).status != BROKEN:
                    missed.add(size)
            with self.subTest(name):
                self.assertEqual(missed, allowed)

    def test_large_grib1_message(self):
        data = big_grib1()
        self.assertEqual(self.status("a.grib", data), OK)
        self.assertEqual(self.status("a.grib", data[:-1]), BROKEN)

    def test_grib_with_one_byte_of_the_next_message(self):
        # Herbie's downloads from ECMWF have this after every message.
        data = (grib2() + b"G") * 3
        self.assertEqual(self.status("a.grib2", data), OK)
        self.assertEqual(self.status("a.grib2", data + b"RI"), BROKEN)

    def test_grib_without_end_marker(self):
        self.assertEqual(self.status("a.grib", grib2()[:-4] + b"xxxx"), BROKEN)

    def test_fits_cut_in_filler(self):
        result = check(self.write("a.fits", fits(parts=1, pad=False)))
        self.assertEqual(result.status, BROKEN)
        self.assertIn("badly written", result.reason)

    def test_expected_size_finds_every_cut(self):
        for name, data in GOOD.items():
            path = self.write(name, data)
            self.assertEqual(check(path, expected_size=len(data)).status, OK)
            self.assertEqual(check(path, expected_size=len(data) - 1).status, BROKEN)
            for size in range(len(data) - 1, -1, -1):
                os.truncate(path, size)
                result = check(path, expected_size=len(data))
                self.assertEqual(result.status, BROKEN, f"{name} cut at {size}")

    def test_netcdf_with_unknown_record_count(self):
        data = netcdf(records=2**32 - 1)
        self.assertEqual(self.status("a.nc", data), UNKNOWN)
        self.assertEqual(self.status("a.nc", data[:100]), BROKEN)

    def test_hdf5_never_closed(self):
        data = hdf5(2, end=2**64 - 1)
        self.assertEqual(self.status("a.h5", data), BROKEN)

    def test_zip64(self):
        with mock.patch.object(zipfile, "ZIP64_LIMIT", 10):
            data = zipped()
        self.assertIn(b"PK\x06\x07", data)
        self.assertEqual(self.status("a.zip", data), OK)
        self.assertEqual(self.status("a.zip", data[:-1]), BROKEN)

    def test_zip_missing_its_middle(self):
        data = zipped()
        self.assertEqual(self.status("a.zip", data[:20] + data[60:]), BROKEN)

    def test_damaged_gzip(self):
        data = bytearray(gzip.compress(os.urandom(5000)))
        data[2000:2010] = b"\0" * 10
        self.assertEqual(self.status("a.gz", bytes(data)), BROKEN)

    def test_random_damage_never_crashes(self):
        import random

        rng = random.Random(1)
        for name, data in GOOD.items():
            for _ in range(300):
                bad = bytearray(data)
                for _ in range(rng.randint(1, 4)):
                    bad[rng.randrange(len(bad))] = rng.choice((0, 1, 127, 255))
                self.assertIn(self.status(name, bytes(bad)), (OK, BROKEN, UNKNOWN))


def field(number, member=None, level=0):
    """A GRIB2 message with just enough inside to say what it holds."""
    section = b"\4\0\0" + (0 if member is None else 1).to_bytes(2, "big")
    section += bytes([0, number]) + b"\0" * 11
    section += bytes([100, 0]) + level.to_bytes(4, "big") + b"\xff" * 6
    if member is not None:
        section += bytes([3, member, 50])
    section = (len(section) + 4).to_bytes(4, "big") + section
    body = (21).to_bytes(4, "big") + b"\1" + b"\0" * 16 + section
    head = b"GRIB\0\0\0\2" + (16 + len(body) + 4).to_bytes(8, "big")
    return head + body + b"7777"


class Series(FileTest):
    def unsure(self, files):
        for old in self.folder.iterdir():
            old.unlink()
        for name, fields in files.items():
            self.write(name, b"".join(fields))
        results = list(scan(self.folder))
        self.assertEqual(len(results), len(files))
        self.assertEqual({r.status for r in results} - {OK, UNKNOWN}, set())
        return [Path(r.path).name for r in results if r.status == UNKNOWN]

    def steps(self, fields):
        return {f"gfs.f{step:03d}.grib2": list(fields) for step in range(5)}

    def test_file_that_lost_its_last_messages(self):
        for step in range(1, 5):
            files = self.steps([field(n, level=lv) for n in (1, 2) for lv in (5, 9)])
            self.assertEqual(self.unsure(files), [])
            name = f"gfs.f{step:03d}.grib2"
            files[name] = files[name][:3]
            self.assertEqual(self.unsure(files), [name])

    def test_first_step_may_hold_less(self):
        files = self.steps([field(1), field(2)])
        files["gfs.f000.grib2"].pop()
        self.assertEqual(self.unsure(files), [])

    def test_missing_ensemble_members(self):
        for step in range(5):
            files = self.steps([field(1, member) for member in range(10)])
            name = f"gfs.f{step:03d}.grib2"
            files[name] = files[name][::3]
            self.assertEqual(self.unsure(files), [name])

    def test_names_with_a_random_part(self):
        names = ["ab12cd3e_3h", "00aa11bb_6h", "ffee00a1_9h", "1234abcd_12h"]
        files = {f"{n}.grib2": [field(1, m) for m in range(9)] for n in names}
        files["ffee00a1_9h.grib2"].pop()
        self.assertEqual(self.unsure(files), ["ffee00a1_9h.grib2"])

    def test_herbie_names_with_only_digits_in_the_random_part(self):
        names = ["88b2dcde__3h", "88129271__6h", "88890f20__9h"]
        files = {f"subset_{n}.grib2": [field(1, m) for m in range(9)] for n in names}
        files["subset_88129271__6h.grib2"].pop()
        self.assertEqual(self.unsure(files), ["subset_88129271__6h.grib2"])

    def test_different_downloads_are_not_compared(self):
        files = self.steps([field(1), field(2)])
        files["gfs.f002.grib2"] = [field(3)]
        self.assertEqual(self.unsure(files), [])
        self.assertEqual(self.unsure({"a1.grib2": [field(1)] * 2, "a2.grib2": [field(1)]}), [])

    def test_missing_messages_do_not_change_the_exit_code(self):
        files = self.steps([field(1), field(2)])
        files["gfs.f002.grib2"].pop()
        self.unsure(files)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([str(self.folder)]), 0)
        self.assertIn("messages may be missing: it has 1", out.getvalue())


class NotData(FileTest):
    def test_web_pages_and_server_errors(self):
        for text in (
            b"<!DOCTYPE html><html><title>Earthdata Login</title>",
            b"\xef\xbb\xbf\n  <HTML lang='en'>",
            b"<?xml version='1.0'?><!DOCTYPE html><html xmlns='x'>",
            b"<?xml version='1.0' encoding='UTF-8'?>\n<Error><Code>AccessDenied",
            b'{"error": "not logged in"}',
        ):
            with self.subTest(text):
                result = check(self.write("a.nc", text))
                self.assertEqual(result.status, BROKEN)
                self.assertIn("not data", result.reason)
                self.assertEqual(self.status("page.txt", text), UNKNOWN)

    def test_empty_and_blank_files(self):
        self.assertIn("empty", check(self.write("a.tif", b"")).reason)
        self.assertEqual(self.status("__init__.py", b""), UNKNOWN)
        self.assertEqual(self.status("a.h5", b"\0" * 5000), BROKEN)

    def test_other_formats_are_not_called_broken(self):
        self.assertEqual(self.status("garmin.fit", b"\x0e\x10\x64\x00.FIT" + b"\1" * 99), UNKNOWN)
        self.assertEqual(self.status("old.hdf", b"\x0e\x03\x13\x01" + b"\1" * 99), UNKNOWN)

    def test_missing_file(self):
        self.assertEqual(check(self.folder / "nope.nc").status, ERROR)


class Command(FileTest):
    def run_it(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main([str(a) for a in args])
        return code, out.getvalue()

    def test_folder_with_broken_files(self):
        (self.folder / "deep" / "er").mkdir(parents=True)
        self.write("good.nc", GOOD["classic.nc"])
        self.write("notes.txt", b"")
        bad = self.write(os.path.join("deep", "er", "bad.nc"), GOOD["classic.nc"][:-9])
        code, out = self.run_it(self.folder)
        self.assertEqual(code, 1)
        self.assertIn("missing", out)
        self.assertIn("2 data files: 1 complete, 1 broken", out)
        self.assertEqual(self.run_it("--list", self.folder), (1, f"{bad}\n"))
        self.assertEqual(len(list(scan(self.folder))), 2)

    def test_unsure_says_what_to_do(self):
        for step, members in ((3, 9), (6, 4), (9, 9), (12, 9)):
            data = b"".join(field(1, m) for m in range(members))
            self.write(f"ens_{step}h.grib2", data)
        out = self.run_it(self.folder)[1]
        self.assertIn("has 4, and similar files next to it have 9 and 9\n    to be sure:", out)
        self.assertEqual(out.count("to be sure"), 1)
        self.assertNotIn("Note:", out)

    def test_note_about_grib_files_that_were_not_compared(self):
        lone = self.write("lone.grib2", field(1))
        self.write("good.nc", GOOD["classic.nc"])
        for target, total in ((self.folder, "2 data files: 2"), (lone, "1 data file: 1")):
            code, out = self.run_it(target)
            self.assertEqual(code, 0)
            self.assertIn(total + " complete", out)
            self.assertIn("Note: 1 of the complete files could still lack", out)
        out = self.run_it("--all", self.folder)[1]
        self.assertIn("lone.grib2\n    nothing is cut short, but whole messages", out)
        self.assertEqual(self.run_it("--list", self.folder), (0, ""))

    def test_files_with_other_contents_do_not_count_as_compared(self):
        for step in range(3):
            self.write(f"run_{step}.grib2", field(step))
        self.assertIn("Note: 3 of the complete files", self.run_it(self.folder)[1])

    def test_nothing_broken(self):
        self.write("good.nc", GOOD["classic.nc"])
        self.assertEqual(self.run_it(self.folder)[0], 0)
        self.assertEqual(self.run_it("--list", self.folder), (0, ""))

    def test_missing_folder(self):
        self.assertEqual(self.run_it(self.folder / "nope")[0], 2)

    def test_files_are_not_changed(self):
        paths = [self.write(name, data) for name, data in GOOD.items()]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
        self.run_it(self.folder)
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths])


if __name__ == "__main__":
    unittest.main()

"""Cuts files written by the real libraries. Run by hand or by GitHub Actions:

    pip install numpy h5py netCDF4 astropy rasterio pyarrow eccodes
    python tests/real_libraries.py
"""

import os
import random
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fileintact import BROKEN, OK, check  # noqa: E402

VALUES = np.random.default_rng(1).normal(280, 10, (20, 30, 40)).astype("f4")


def write_netcdf(path, kind):
    import netCDF4

    with netCDF4.Dataset(path, "w", format=kind) as f:
        f.createDimension("time", None)
        f.createDimension("y", 30)
        f.createDimension("x", 40)
        f.createVariable("t", "f4", ("time", "y", "x"))[:] = VALUES
        f.createVariable("time", "f8", ("time",))[:] = np.arange(20)


def write_hdf5(path, version):
    import h5py

    with h5py.File(path, "w", libver=version) as f:
        f.create_dataset("t", data=VALUES, chunks=True, compression="gzip")


def write_fits(path):
    from astropy.io import fits

    parts = [fits.PrimaryHDU(VALUES), fits.ImageHDU(VALUES[0])]
    fits.HDUList(parts).writeto(path)


def write_tiff(path, **options):
    import rasterio

    warnings.simplefilter("ignore")
    shape = {"height": 300, "width": 400, "count": 1, "dtype": "float32"}
    with rasterio.open(path, "w", driver="GTiff", **shape, **options) as f:
        f.write(np.kron(VALUES[0], np.ones((10, 10), "f4")), 1)


def write_parquet(path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(pa.table({"t": VALUES.ravel()}), path)


def write_grib(path, edition):
    import eccodes

    with open(path, "wb") as f:
        for _ in range(3):
            message = eccodes.codes_grib_new_from_samples(f"GRIB{edition}")
            size = eccodes.codes_get_size(message, "values")
            eccodes.codes_set_values(message, np.arange(size, dtype=float))
            eccodes.codes_write(message, f)
            eccodes.codes_release(message)


class RealLibraries(unittest.TestCase):
    def cut(self, name, write, *args, **options):
        """Checks the whole file, then 200 cuts of it."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            write(path, *args, **options)
            self.assertEqual(check(path).status, OK, check(path).reason)
            size = path.stat().st_size
            rng = random.Random(1)
            points = {size - 1, size // 2, size * 6 // 10, 20, 0}
            points |= {rng.randrange(size) for _ in range(200)}
            for point in sorted(points, reverse=True):
                os.truncate(path, point)
                self.assertEqual(check(path).status, BROKEN, f"cut {point} of {size}")

    def test_classic_netcdf(self):
        for kind in ("NETCDF3_CLASSIC", "NETCDF3_64BIT_OFFSET", "NETCDF3_64BIT_DATA"):
            with self.subTest(kind):
                self.cut("a.nc", write_netcdf, kind)

    def test_netcdf4(self):
        self.cut("a.nc", write_netcdf, "NETCDF4")

    def test_hdf5(self):
        for version in ("earliest", "latest"):
            with self.subTest(version):
                self.cut("a.h5", write_hdf5, version)

    def test_tiff(self):
        for options in (
            {},
            {"compress": "deflate", "tiled": True},
            {"BIGTIFF": "YES"},
        ):
            with self.subTest(options):
                self.cut("a.tif", write_tiff, **options)

    def test_parquet(self):
        self.cut("a.parquet", write_parquet)

    def test_grib(self):
        for edition in (1, 2):
            with self.subTest(edition):
                self.cut("a.grib", write_grib, edition)

    def test_fits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.fits"
            write_fits(path)
            self.assertEqual(check(path).status, OK)
            os.truncate(path, 50_000)
            self.assertEqual(check(path).status, BROKEN)


if __name__ == "__main__":
    unittest.main()

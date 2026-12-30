# fileintact

Did my data files arrive whole? `fileintact` looks through a folder of
scientific data files and lists the ones that were cut short, are empty, or are
really a login or error page saved under a data file's name.

Downloads break, disks fill up and jobs get stopped. The damaged file keeps its
normal name, and some widely used software reads it without complaint, filling
the missing part with zeros or leaving it out.

```console
$ python3 -m fileintact downloads
BROKEN  downloads/air_2021.nc
    cut short: 1,203,404 bytes, should be at least 2,949,120 (1,745,716 missing)
BROKEN  downloads/granule_17.h5
    not data: it is a web page, often a login or error page
212 data files: 210 complete, 2 broken, 0 unsure, 0 unreadable
```

It never changes your files, and it needs nothing but Python 3.9 or later.

## Formats

Classic netCDF, netCDF-4, HDF5, GRIB, FITS, GeoTIFF and other TIFF, Parquet,
zip and gzip.

Most of these record how long the file should be, so only a small part of each
file is read. gzip does not, so gzip files are read from start to end.

## Install

You need [Python](https://www.python.org/downloads/) 3.9 or later. Open a terminal
(PowerShell on Windows, Terminal on Mac and Linux) and run the line for your
computer.

Windows:

```
py -m pip install https://github.com/Nitin-Alex/fileintact/archive/refs/heads/main.zip
```

Mac and Linux:

```
python3 -m pip install https://github.com/Nitin-Alex/fileintact/archive/refs/heads/main.zip
```

If it says `externally-managed-environment`, nothing is wrong with your computer:
Python from Homebrew on a Mac, and from many Linux systems, refuses installs like
this one. In that case, or if you would rather not install anything, use it
straight from the download:

1. On the [GitHub page](https://github.com/Nitin-Alex/fileintact), press **Code**,
   then **Download ZIP**, and unzip it.
2. In the terminal, type `cd`, a space, and the path of the `src` folder inside the
   unzipped folder. Press Enter.
3. Run `python3 -m fileintact FOLDER` (`py -m fileintact FOLDER` on Windows).

## Use

Give it the folder that holds your data. Subfolders are included. Put quotes
around the path if it has spaces in it.

Windows:

```
py -m fileintact "C:\Users\me\my downloads"
```

Mac and Linux:

```
python3 -m fileintact "/home/me/my downloads"
```

On many computers the short form `fileintact FOLDER` works too. If yours can't
find it, keep using the longer one.

Files that are fine are only counted. The others are listed with a reason, and
those it is unsure about also with what to do next:

```console
$ python3 -m fileintact forecast
UNSURE  forecast/ens_66h.grib2
    messages may be missing: it has 15, and similar files next to it have 50 and 50
    to be sure: compare it with the source, or download it again
5 data files: 4 complete, 0 broken, 1 unsure, 0 unreadable
```

| Word | Meaning | What to do |
| --- | --- | --- |
| `BROKEN` | Cut short, damaged, empty, or not data at all | Download it again |
| `UNSURE` | It could not decide, or messages may be missing | Compare it with the source, or download it again |
| `UNREADABLE` | The file or folder could not be opened | Check the path and your permissions |

Two options, typed just before the folder, change what is shown:

- `--list` shows only the names of broken files, one per line.
- `--all` also shows the files that are fine.

GRIB files with too few similar files next to them are counted as complete if
nothing is cut short, but a note at the end says that whole messages could still
be missing. `--all` shows which files these are.

For scripts, the exit code is 0 if nothing broken was found, 1 if something was,
and 2 if a file or folder could not be read.

### From Python

```python
from fileintact import check, scan

result = check("air_2021.nc")
if result.broken:
    print(result.reason)

# A download tool that knows the right size can pass it in.
check("air_2021.nc", expected_size=2949120)

for result in scan("downloads"):
    print(result.path, result.status)  # "ok", "broken", "unknown" or "error"
```

## What it cannot tell you

- **It finds missing data, not wrong data.** Changed values inside a file of the
  right length need a checksum from whoever published the file.
- **A GRIB file that lost whole messages looks complete on its own.** Nothing in
  the file says how many there should be. In a folder with at least three similar
  files, such as one per forecast step, `fileintact` compares each with those next
  to it and reports one that holds less as "unsure". It cannot see this in a lone
  file (a note says so), in files damaged in the same way side by side, in the
  first of a series (unless ensemble members are missing), or when only some dates
  or steps are missing.
- **A FITS or gzip file cut exactly between two parts looks complete too.** This
  is rare.
- **Passing `expected_size` from Python catches all of these.**
- **A complete FITS file can be called broken if it was badly written.** The
  format requires a file to be filled up to a full block. One that isn't may have
  lost its later parts, so it is reported.
- **In other formats, lost filler bytes at the end are not reported**, because no
  data is lost.
- **"Unsure" means it could not decide.** The file may be a format it does not
  know, may not record its own length, or may hold less than similar files.
  `--list` leaves these out, so look at the full output too.

## How it was made

The code, tests and documentation were written by an AI, Claude, under the
direction of the repository's owner, who has not reviewed the code line by line.
The tests build a file in each format and cut it at every possible byte.

## Licence

MIT

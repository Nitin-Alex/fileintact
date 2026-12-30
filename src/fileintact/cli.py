"""The fileintact command."""

import argparse
import sys
from collections import Counter

from . import __version__
from .checks import BROKEN, ERROR, OK, UNKNOWN
from .scan import scan
from .series import NOT_COMPARED

LABELS = {BROKEN: "BROKEN", UNKNOWN: "UNSURE", ERROR: "UNREADABLE", OK: "ok"}
NEXT_STEP = "to be sure: compare it with the source, or download it again"


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="fileintact",
        description="Find data files that were cut short, are empty, or are really "
        "a web page. Nothing is ever changed.",
        epilog="Exit code: 0 if nothing broken was found, 1 if something was, "
        "2 if a file or folder could not be read.",
    )
    parser.add_argument("paths", nargs="+", metavar="folder", help="folder or file")
    parser.add_argument(
        "--list",
        action="store_true",
        help="print only the names of broken files, one per line",
    )
    parser.add_argument(
        "--all", action="store_true", help="also show the files that are fine"
    )
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    # Odd characters in a file name must not stop the scan.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            keep = sys.platform != "win32" and args.list
            stream.reconfigure(errors="surrogateescape" if keep else "backslashreplace")

    counts = Counter()
    not_compared = 0
    for path in args.paths:
        for result in scan(path):
            counts[result.status] += 1
            not_compared += result.reason == NOT_COMPARED
            if args.list:
                if result.status == BROKEN:
                    print(result.path)
                elif result.status == ERROR:
                    print(f"{result.path}: {result.reason}", file=sys.stderr)
            elif result.status != OK or args.all:
                print(f"{LABELS[result.status]}  {result.path}\n    {result.reason}")
                if result.status == UNKNOWN:
                    print(f"    {NEXT_STEP}")

    if not args.list:
        total = sum(counts.values())
        print(
            f"{total:,} data file{'s' * (total != 1)}: {counts[OK]:,} complete, "
            f"{counts[BROKEN]:,} broken, {counts[UNKNOWN]:,} unsure, "
            f"{counts[ERROR]:,} unreadable"
        )
        if not_compared:
            print(
                f"Note: {not_compared:,} of the complete files could still lack whole "
                "GRIB messages.\n    There were too few similar files in the same "
                "folder to compare with.\n    To be sure, compare the file size with "
                "the source."
                + ("" if args.all else " Add --all to see which files.")
            )
    if counts[ERROR]:
        return 2
    return 1 if counts[BROKEN] else 0

"""Walk through folders and check what is in them."""

import os

from .checks import DATA_SUFFIXES, ERROR, UNKNOWN, Result, check
from .series import compare


def scan(path):
    """Yield a Result for each data file in a folder and its subfolders.

    A file counts as a data file if its contents or its name says so. Anything
    else is skipped. GRIB files are also compared with similar files in the same
    folder. A single file can be given too, and is always reported.
    """
    path = os.fspath(path)
    if not os.path.isdir(path):
        yield from compare([check(path)])
        return

    problems = []
    for folder, subfolders, names in os.walk(path, onerror=problems.append):
        subfolders.sort()
        results = []
        for name in sorted(names):
            full = os.path.join(folder, name)
            if not os.path.isfile(full) and not os.path.islink(full):
                continue  # pipes, sockets and the like would hang
            result = check(full)
            named_as_data = os.path.splitext(name)[1].lower() in DATA_SUFFIXES
            if result.status == UNKNOWN and not result.format and not named_as_data:
                continue
            results.append(result)
        yield from compare(results)
    for problem in problems:
        reason = f"could not be read: {problem.strerror}"
        yield Result(problem.filename, ERROR, None, reason)

"""Compare GRIB files with the similar files next to them.

A GRIB file does not say how many messages it should hold, so one that lost
whole messages looks complete on its own. Forecasts usually come as a series of
files with the same contents, one per time step, so the files on either side
show what is missing. This is a hint and not proof, so it is reported as unsure.
"""

import os
import re
from collections import defaultdict

from .checks import OK, UNKNOWN, Broken, Reader, next_grib

NUMBER_OR_HASH = re.compile(r"[0-9a-f]{8,}|\d+")
# The reason given for a GRIB file that is fine as far as it goes.
NOT_COMPARED = (
    "nothing is cut short, but whole messages could be missing: "
    "there are too few similar files next to it to tell"
)
HERBIE_HASH = re.compile(r"^subset_[0-9a-f]{8}__")


def grib2_fields(r, pos, end, discipline):
    """Yield (field, ensemble member) for each field in one message."""
    pos += 16
    while pos + 5 <= end - 4:
        length = r.number(pos, ">I")
        if length < 5:
            raise Broken("damaged")
        if r.at(pos + 4, 1) == b"\4":
            section = r.at(pos, min(length, 37))
            template = int.from_bytes(section[7:9], "big")
            if template > 15 or len(section) < 34:
                raise Broken("a layout this comparison does not cover")
            member = section[34:36] if template in (1, 11) else b""
            # What is measured, and at which height. Not the time.
            yield (discipline, section[9:11], section[22:34]), member
        pos += length


def grib1_field(r, pos):
    section = r.upto(pos + 8, 50)
    member = b""
    if section[4] == 98 and section[:3] >= b"\0\0\x33" and section[40] == 1:
        member = section[49:50]  # where the European centre keeps it
    return (section[3], section[8], section[9:12]), member


def contents(path):
    """Return {field: ensemble members} and the number of messages, or None."""
    fields = defaultdict(set)
    count = 0
    try:
        with open(path, "rb") as handle:
            r = Reader(handle)
            pos = next_grib(r, 0)
            while pos is not None:
                head = r.at(pos, 16)
                if head[7] == 2:
                    end = pos + int.from_bytes(head[8:16], "big")
                    for field, member in grib2_fields(r, pos, end, head[6]):
                        fields[field].add(member)
                elif head[7] == 1:
                    end = pos + int.from_bytes(head[4:7], "big")
                    field, member = grib1_field(r, pos)
                    fields[field].add(member)
                else:
                    return None
                count += 1
                pos = next_grib(r, end)
    except (Broken, OSError, IndexError):
        return None
    return dict(fields), count


def lacks_something(file, one, other, first):
    """Is something missing from file that both of the others have?"""
    shared = one.keys() & other.keys()
    # Step 0 often holds fewer fields than the rest, so the first file of a
    # series is only checked for missing ensemble members.
    if not first and file.keys() <= one.keys() | other.keys() and shared - file.keys():
        return True
    return any(
        len(members) < min(len(one[field]), len(other[field]))
        for field, members in file.items()
        if field in shared
    )


def series_key(path):
    """Split a name into the part a series shares and the numbers that vary."""
    name = HERBIE_HASH.sub("subset_", os.path.basename(path).lower())
    numbers = [int(n) for n in NUMBER_OR_HASH.findall(name) if n.isdigit()]
    return NUMBER_OR_HASH.sub("#", name), numbers


def compare(results):
    """Take the results for one folder, and mark GRIB files that look short.

    Those that had nothing to be compared with stay ok, but the reason says so.
    """
    series = defaultdict(list)
    for index, result in enumerate(results):
        if result.format == "GRIB" and result.status == OK:
            shared, numbers = series_key(result.path)
            series[shared, len(numbers)].append((numbers, index))
            results[index] = result._replace(reason=NOT_COMPARED)

    for files in series.values():
        if len(files) < 3:
            continue
        files.sort()
        known = [(i, contents(results[i].path)) for _, i in files]
        known = [(i, found) for i, found in known if found]
        if len(known) < 3:
            continue
        for at, (index, (fields, count)) in enumerate(known):
            # The files on either side, or the nearest two at either end.
            start = min(max(at - 1, 0), len(known) - 3)
            near = [known[i][1] for i in range(start, start + 3) if i != at]
            (one, one_count), (other, other_count) = near
            if lacks_something(fields, one, other, first=at == 0):
                results[index] = results[index]._replace(
                    status=UNKNOWN,
                    reason=f"messages may be missing: it has {count:,}, and similar "
                    f"files next to it have {one_count:,} and {other_count:,}",
                )
            elif fields.keys() & one.keys() & other.keys():
                results[index] = results[index]._replace(reason="complete")
    return results

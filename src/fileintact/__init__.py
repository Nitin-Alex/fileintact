"""Find data files that were cut short, are empty, or are really a web page."""

__version__ = "0.1.0"

from .checks import BROKEN, ERROR, OK, UNKNOWN, Result, check
from .scan import scan

__all__ = ["check", "scan", "Result", "OK", "BROKEN", "UNKNOWN", "ERROR"]

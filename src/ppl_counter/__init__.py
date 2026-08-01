"""People counter package.

Multi-stream people counter for festival entrances. Detects pedestrians from a
top-down camera view (phone mounted above an entrance), tracks them frame to
frame, and counts crossings of a user-defined virtual line in each direction.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("peuplc")
except PackageNotFoundError:
    __version__ = "0.0.0-dev"

__all__ = ["__version__"]

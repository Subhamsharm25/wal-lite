"""wallite: a small write-ahead log with torn-write crash recovery."""

from .wal import CorruptionError, WriteAheadLog

__version__ = "0.1.0"
__all__ = ["CorruptionError", "WriteAheadLog"]

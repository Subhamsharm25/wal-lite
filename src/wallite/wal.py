"""The log itself.

On-disk format, per record:

    [u32 payload length][u32 CRC-32 of payload][payload bytes]

both integers little-endian. Records live in numbered segment files
(``wal-00000001.log``, ``wal-00000002.log``, ...); a new segment starts once
the current one reaches ``segment_max_bytes``.

Crash model. A crash (power loss, SIGKILL) can leave the *tail* of the last
segment torn: a half-written header, a payload shorter than its declared
length, or payload bytes that no longer match their CRC. Recovery keeps every
record before the tear and drops the tear itself: on open, a bad record at the
tail of the last segment is truncated away. A bad record in any *earlier*
segment means real corruption (bit rot, a second writer) and raises
``CorruptionError`` rather than silently dropping committed data.

Durability. ``sync="always"`` fsyncs after every append (slow, zero loss on
crash); ``sync="batch"`` fsyncs only on ``sync()``, rotation and close, so a
crash may lose the unsynced suffix but recovery still works; ``sync="never"``
leaves flushing entirely to the OS (benchmark baseline, not for real use).
"""

from __future__ import annotations

import os
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path

_HEADER = struct.Struct("<II")  # payload length, crc32
_SEGMENT_GLOB = "wal-*.log"


class CorruptionError(Exception):
    """A record failed its CRC or framing somewhere other than the recoverable tail."""


def _segment_name(index: int) -> str:
    return f"wal-{index:08d}.log"


def _segment_index(path: Path) -> int:
    return int(path.stem.split("-")[1])


class WriteAheadLog:
    """Append-only, CRC-framed, segmented log. Single writer per directory."""

    def __init__(self, directory: str | Path, segment_max_bytes: int = 1 << 20, sync: str = "always") -> None:
        if sync not in ("always", "batch", "never"):
            raise ValueError(f"sync must be always, batch or never, not {sync!r}")
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.segment_max_bytes = segment_max_bytes
        self.sync_mode = sync
        self._base_lsn = 0  # records checkpointed away during this object's lifetime
        count = sum(1 for _ in self._scan(repair=True))  # recover: truncate a torn tail
        self._next_lsn = count + 1
        segments = self._segments()
        self._segment_index = _segment_index(segments[-1]) if segments else 1
        self._fh = open(self.directory / _segment_name(self._segment_index), "ab")

    # -- public API ---------------------------------------------------------

    def append(self, payload: bytes) -> int:
        """Append one record; returns its log sequence number (1-based)."""
        frame = _HEADER.pack(len(payload), zlib.crc32(payload)) + payload
        if self._fh.tell() + len(frame) > self.segment_max_bytes and self._fh.tell() > 0:
            self._rotate()
        self._fh.write(frame)
        if self.sync_mode == "always":
            self._fh.flush()
            os.fsync(self._fh.fileno())
        lsn = self._next_lsn
        self._next_lsn += 1
        return lsn

    def sync(self) -> None:
        """Force everything written so far to stable storage (the fsync for batch mode)."""
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def replay(self) -> Iterator[tuple[int, bytes]]:
        """Yield every durable record as (lsn, payload), oldest first."""
        self._fh.flush()
        lsn = self._base_lsn
        for payload in self._scan(repair=False):
            lsn += 1
            yield lsn, payload

    def checkpoint(self, lsn: int) -> int:
        """Delete whole segments whose records are all <= lsn; returns segments removed.

        The active segment is never deleted. LSNs stay stable for the life of
        this object; after a restart the log is renumbered from 1 (see README).
        """
        self._fh.flush()
        removed = 0
        for path in self._segments()[:-1]:
            n = sum(1 for _ in self._read_segment(path, is_last=False, repair=False))
            if self._base_lsn + n <= lsn:
                path.unlink()
                self._base_lsn += n
                removed += 1
            else:
                break
        return removed

    def close(self) -> None:
        if self._fh and not self._fh.closed:
            if self.sync_mode != "never":
                self.sync()
            self._fh.close()

    def __enter__(self) -> WriteAheadLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals ----------------------------------------------------------

    def _segments(self) -> list[Path]:
        return sorted(self.directory.glob(_SEGMENT_GLOB), key=_segment_index)

    def _rotate(self) -> None:
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._fh.close()
        self._segment_index += 1
        self._fh = open(self.directory / _segment_name(self._segment_index), "ab")

    def _scan(self, repair: bool) -> Iterator[bytes]:
        segments = self._segments()
        for path in segments:
            yield from self._read_segment(path, is_last=path == segments[-1], repair=repair)

    @staticmethod
    def _read_segment(path: Path, is_last: bool, repair: bool) -> Iterator[bytes]:
        """Yield payloads; on a torn record in the last segment, stop (and optionally truncate)."""
        size = path.stat().st_size
        with open(path, "rb") as fh:
            offset = 0
            while offset < size:
                header = fh.read(_HEADER.size)
                torn = len(header) < _HEADER.size
                if not torn:
                    length, crc = _HEADER.unpack(header)
                    payload = fh.read(length)
                    torn = len(payload) < length or zlib.crc32(payload) != crc
                if torn:
                    if not is_last:
                        raise CorruptionError(f"bad record mid-log in {path.name} at offset {offset}")
                    if repair:
                        with open(path, "r+b") as wf:
                            wf.truncate(offset)
                    return
                yield payload
                offset += _HEADER.size + length

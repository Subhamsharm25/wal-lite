"""Round-trip, rotation, checkpoint and — the point of the project — torn-write crash recovery."""

import os
import random

import pytest

from wallite import CorruptionError, WriteAheadLog


def payloads(n: int, seed: int = 7) -> list[bytes]:
    rng = random.Random(seed)
    return [rng.randbytes(rng.randint(0, 200)) for _ in range(n)]


class TestRoundTrip:
    def test_append_replay(self, tmp_path):
        data = payloads(50)
        with WriteAheadLog(tmp_path) as wal:
            lsns = [wal.append(p) for p in data]
        assert lsns == list(range(1, 51))
        with WriteAheadLog(tmp_path) as wal:
            assert [(i, p) for i, p in wal.replay()] == list(enumerate(data, start=1))

    def test_replay_on_live_log_sees_unsynced_appends(self, tmp_path):
        with WriteAheadLog(tmp_path, sync="batch") as wal:
            wal.append(b"a")
            wal.append(b"b")
            assert [p for _, p in wal.replay()] == [b"a", b"b"]

    def test_empty_log(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:
            assert list(wal.replay()) == []

    def test_empty_payload_allowed(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:
            wal.append(b"")
        with WriteAheadLog(tmp_path) as wal:
            assert list(wal.replay()) == [(1, b"")]

    def test_bad_sync_mode_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            WriteAheadLog(tmp_path, sync="sometimes")


class TestSegments:
    def test_rotation_creates_segments_and_replay_spans_them(self, tmp_path):
        data = payloads(100)
        with WriteAheadLog(tmp_path, segment_max_bytes=512) as wal:
            for p in data:
                wal.append(p)
        assert len(list(tmp_path.glob("wal-*.log"))) > 3
        with WriteAheadLog(tmp_path, segment_max_bytes=512) as wal:
            assert [p for _, p in wal.replay()] == data

    def test_append_continues_numbering_after_reopen(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:
            for p in payloads(10):
                wal.append(p)
        with WriteAheadLog(tmp_path) as wal:
            assert wal.append(b"next") == 11

    def test_checkpoint_removes_old_segments_keeps_lsns(self, tmp_path):
        data = payloads(100)
        with WriteAheadLog(tmp_path, segment_max_bytes=512) as wal:
            for p in data:
                wal.append(p)
            before = len(list(tmp_path.glob("wal-*.log")))
            removed = wal.checkpoint(lsn=50)
            assert 0 < removed < before
            remaining = list(wal.replay())
            first_lsn = remaining[0][0]
            assert first_lsn > 1  # early records gone, numbering preserved
            assert remaining == [(i, p) for i, p in enumerate(data, start=1)][first_lsn - 1 :]

    def test_checkpoint_never_deletes_active_segment(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:  # everything in one active segment
            for p in payloads(20):
                wal.append(p)
            assert wal.checkpoint(lsn=20) == 0
            assert len(list(wal.replay())) == 20


class TestCrashRecovery:
    """Simulate a crash by truncating the last segment at every possible byte offset."""

    def test_torn_tail_recovers_prefix_at_any_cut(self, tmp_path):
        data = payloads(12, seed=1)
        with WriteAheadLog(tmp_path / "ref") as wal:
            for p in data:
                wal.append(p)
        ref = (tmp_path / "ref" / "wal-00000001.log").read_bytes()
        boundaries = []  # byte offset after each complete record
        off = 0
        for p in data:
            off += 8 + len(p)
            boundaries.append(off)
        for cut in range(len(ref) + 1):  # every crash point, exhaustively
            d = tmp_path / f"cut{cut}"
            d.mkdir()
            (d / "wal-00000001.log").write_bytes(ref[:cut])
            with WriteAheadLog(d) as wal:
                recovered = [p for _, p in wal.replay()]
            survivors = sum(1 for b in boundaries if b <= cut)
            assert recovered == data[:survivors], f"cut at byte {cut}"

    def test_bitflip_in_tail_record_is_dropped(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:
            wal.append(b"keep me")
            wal.append(b"flip me")
        seg = next(tmp_path.glob("wal-*.log"))
        raw = bytearray(seg.read_bytes())
        raw[-1] ^= 0xFF  # corrupt the last payload byte
        seg.write_bytes(raw)
        with WriteAheadLog(tmp_path) as wal:
            assert [p for _, p in wal.replay()] == [b"keep me"]

    def test_append_works_after_recovery(self, tmp_path):
        with WriteAheadLog(tmp_path) as wal:
            wal.append(b"one")
            wal.append(b"two")
        seg = next(tmp_path.glob("wal-*.log"))
        with open(seg, "r+b") as fh:  # tear the second record's payload
            fh.truncate(seg.stat().st_size - 1)
        with WriteAheadLog(tmp_path) as wal:
            assert wal.append(b"three") == 2  # "two" was torn away, lsn 2 is reused
            assert [p for _, p in wal.replay()] == [b"one", b"three"]

    def test_corruption_in_earlier_segment_raises(self, tmp_path):
        with WriteAheadLog(tmp_path, segment_max_bytes=64) as wal:
            for p in payloads(30, seed=2):
                wal.append(p)
        first = sorted(tmp_path.glob("wal-*.log"))[0]
        raw = bytearray(first.read_bytes())
        raw[10] ^= 0xFF
        first.write_bytes(raw)
        with pytest.raises(CorruptionError):
            WriteAheadLog(tmp_path, segment_max_bytes=64)


class TestDurabilityModes:
    @pytest.mark.parametrize("mode", ["always", "batch", "never"])
    def test_all_modes_replayable_after_clean_close(self, tmp_path, mode):
        data = payloads(25, seed=3)
        wal = WriteAheadLog(tmp_path, sync=mode)
        for p in data:
            wal.append(p)
        if mode == "batch":
            wal.sync()
        wal.close()
        with WriteAheadLog(tmp_path) as wal:
            assert [p for _, p in wal.replay()] == data

    def test_fsync_called_per_append_in_always(self, tmp_path, monkeypatch):
        calls = []
        real = os.fsync
        monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
        with WriteAheadLog(tmp_path, sync="always") as wal:
            wal.append(b"x")
            wal.append(b"y")
        assert len(calls) >= 2

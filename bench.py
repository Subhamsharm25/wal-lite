#!/usr/bin/env python3
"""Benchmark the three durability modes; writes reports/bench.md.

Usage: python bench.py [--quick]
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
from wallite import WriteAheadLog  # noqa: E402

PAYLOAD = b"x" * 100


def run_mode(mode: str, n: int, batch_every: int = 1000) -> dict[str, float]:
    d = Path(tempfile.mkdtemp(prefix=f"wallite-bench-{mode}-"))
    try:
        wal = WriteAheadLog(d, segment_max_bytes=8 << 20, sync=mode)
        t0 = time.perf_counter()
        for i in range(n):
            wal.append(PAYLOAD)
            if mode == "batch" and (i + 1) % batch_every == 0:
                wal.sync()
        wal.close()
        dt = time.perf_counter() - t0
        t1 = time.perf_counter()
        replayed = sum(1 for _ in WriteAheadLog(d).replay())
        rt = time.perf_counter() - t1
        assert replayed == n, f"{mode}: replay returned {replayed} of {n}"
        return {"n": n, "append_s": dt, "ops": n / dt, "replay_ops": replayed / rt}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    is_quick = "--quick" in sys.argv[1:]  # smaller counts for CI
    plan = [
        ("always", 200 if is_quick else 1000),
        ("batch", 5000 if is_quick else 50000),
        ("never", 5000 if is_quick else 50000),
    ]
    rows = []
    for mode, n in plan:
        r = run_mode(mode, n)
        rows.append((mode, r))
        print(f"{mode:>7}: {r['ops']:>10.0f} appends/s over {r['n']} records, replay {r['replay_ops']:.0f} rec/s")
    out = Path("reports")
    out.mkdir(exist_ok=True)
    lines = ["| sync mode | records | appends/s | replay records/s |", "|---|---|---|---|"]
    for mode, r in rows:
        lines.append(f"| {mode} | {r['n']} | {r['ops']:.0f} | {r['replay_ops']:.0f} |")
    (out / "bench.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote reports/bench.md ({'quick' if is_quick else 'full'} run)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

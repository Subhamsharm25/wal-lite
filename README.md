# wal-lite 📝

A write-ahead log that survives torn writes — the small, sharp core inside every database, message broker and filesystem journal, built in ~150 lines of dependency-free Python and **property-tested at every possible crash point**.

**The problem.** Any system that promises "your write is safe" (Postgres, Kafka, SQLite, etcd) relies on a WAL: append the change to a log, fsync, only then apply it. The hard part is not the appending — it is the crash. Power loss mid-write leaves a *torn record* at the tail: half a header, a short payload, bytes that no longer match their checksum. Recovery must keep every record before the tear, drop the tear itself, and never confuse a torn tail (normal) with mid-log corruption (data loss). Most homegrown logs get exactly this wrong.

## Design

```mermaid
flowchart LR
  A[append] --> F["frame: len u32 · crc32 u32 · payload"]
  F --> S1[wal-00000001.log]
  F --> S2[wal-00000002.log<br/>rotation at segment_max_bytes]
  C[crash ⚡] -.torn tail.-> R[recovery scan]
  R -->|CRC valid| K[keep record]
  R -->|torn at tail of last segment| T[truncate tear, continue]
  R -->|bad record earlier| E[CorruptionError — never silent]
```

- Records are CRC-32-framed; segments rotate at a size limit; `checkpoint(lsn)` deletes whole retired segments.
- Three durability modes: `always` (fsync per append), `batch` (fsync on demand), `never` (OS decides — baseline only).
- A torn record at the tail of the **last** segment is truncated away on open. A bad record anywhere **earlier** raises `CorruptionError` — committed data never disappears silently.

```python
from wallite import WriteAheadLog

with WriteAheadLog("journal/", sync="batch") as wal:
    lsn = wal.append(b"debit account 42 by 100")
    wal.sync()                      # group commit
    for lsn, payload in wal.replay():
        ...                         # rebuild state after a restart
    wal.checkpoint(lsn)             # forget what's already applied
```

## The crash test (the point of the repo)

`test_torn_tail_recovers_prefix_at_any_cut` writes 12 random records, then simulates a crash at **every byte offset of the file, exhaustively** — about 1,300 separate truncations — and proves recovery always returns exactly the records completed before the cut: never one byte more, never one record less. Plus: bit-flip in the tail → dropped cleanly; bit-flip in an earlier segment → `CorruptionError`; append after recovery reuses the torn LSN.

## Measured results (this laptop: Windows 11, NVMe)

| sync mode | records | appends/s | replay records/s |
|---|---|---|---|
| always | 1,000 | 1,747 | 259,141 |
| batch | 50,000 | 364,952 | 725,659 |
| never | 50,000 | 446,113 | 615,501 |

That 200× gap between `always` and `batch` is the entire reason real databases do **group commit**: amortise one fsync across many transactions. Re-measure yourself with `python bench.py` (CI runs `--quick`).

## Pipeline

One `ci.py` holds every stage; GitHub Actions (Linux **and** Windows) and the Jenkinsfile both just call it.

| Stage | What it proves |
|---|---|
| `lint` | ruff check + format |
| `unit` | 17 tests, **100% line coverage**, exhaustive crash-point sweep |
| `bench` | append + replay complete at every sync mode |

## Honest scope and limits

- Single writer per directory; no locking against a second process.
- LSNs are stable for the life of one `WriteAheadLog` object; after a restart the log renumbers from 1 (a production WAL would persist the epoch).
- Recovery stops at the *first* invalid record of the last segment — a mid-segment bit-flip there sacrifices the valid records after it, the same trade-off ARIES-style scanners make.
- Pure Python: the framing and recovery logic are the point, not the throughput ceiling.

## Research directions

- Group-commit scheduling: latency/throughput Pareto front as batch window varies.
- Torn-page vs torn-record detection: comparing CRC framing with shadow paging and double-write buffers.
- `O_DIRECT`/`io_uring` variants and what Python's buffering actually costs.

## License

MIT — see [LICENSE](LICENSE). Author: Subham Sharma.

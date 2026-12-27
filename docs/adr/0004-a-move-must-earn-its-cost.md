# 4. A move must earn its cost

Status: accepted (owner, 2026-12-27). Extends ADR 0003: its goal (relieve the fullest and the pool-limiting OSDs) gets a gain criterion.

## Context
- A move costs a new interval and peering (~2.5-3 s of blocked I/O, ~3 osdmap epochs) and a backfill slot on the target, whatever its size.
  The optimizer took any move that put the target below the source and that CRUSH allows, so 0 B and KB-sized PGs passed.
- In the replay of the 14:32 state (`s1`), 39 of 53 commands moved PGs under 1 MB, and the slots of osd.28, osd.16 and osd.2 went to empty
  or 1 KB PGs. NVMe sits at its noise floor: its variance has no trend over 48 cycles, and an OSD moves more between two cycles than a plan
  moves it. The next cycle may move the same PG back (28.11 moved 13 times in 24 cycles).
- No new threshold setting (owner).

## Decision
- Rule 1, no move without gain: the runner passes `--ensure-variance-decrease --ensure-target-limits` (strict decrease, `--min-variance-decrease`
  stays 0). `--drain-osds` overrides both, so a drain still empties an OSD with its empty PGs.
- Rule 2, a shard must be larger than the noise: `balance --usage-history FILE` (the runner: `runs/usage.json`, one per host, not pruned).
  A run ends by storing each OSD's crush class and predicted usage after its plan. The next run measures, per class, the median over the
  OSDs of how far their usage moved since, minus the class's median shift, and skips a PG whose shard is not above that noise times the size
  of its source. A class absent from the file is no source. Drain mode ignores it.
- No file (first run, new host) or a corrupt one: the run plans nothing and writes the file.
- No `JJ_*` setting is added or removed; no new ceph command is gathered.

## Consequences
- After the first deploy, and on a new host, one interval passes without balancing.
- After a failover the new host may read an old file: the noise is then measured over a long interval, it is larger, and that cycle moves
  fewer PGs. The next cycle is normal.
- A class that does not drift has noise 0: its KB-sized PGs pass Rule 2 again (Rule 1 still applies). A constant floor would cover it, at
  the price of a constant.
- NVMe metadata and `.mgr` PGs (110 M-1.2 G) are about as large as the NVMe noise (0.01-0.02 pp, ~0.1-0.3 G): they move or not from cycle to cycle.
- Rule 1's target-limit half drops the HDD moves that would make one OSD a pool's limit (4 of 8 in `s1`).
- The history file is a second piece of state per host; losing it costs one interval.

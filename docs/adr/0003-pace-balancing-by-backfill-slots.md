# 3. Pace balancing by per-OSD backfill slots

Status: accepted (owner, 2026-12-24). Partly supersedes ADR 0001 (pending-moves gate, credentials). Extended by ADR 0004 (gain criterion for a move).

## Context
- The cycle skipped when more than `JJ_MAX_PENDING` PGs were moving, else planned up to `JJ_MAX_PG_MOVES` more. The gate
  ignores where moves go: on 2026-12-23 a plan sent most of its moves to one new OSD, which runs `osd_max_backfills`
  backfills at once, and swapped PGs with an OSD near backfillfull.
- The simulation treated a pending move as done. Ceph reserves against current usage, and a target runs only a few
  backfills at a time.

## Decision
- No global pending gate. The optimizer counts the shards still to arrive at each OSD (up but not yet acting, per shard
  position for EC, pending and planned in the run) and takes no destination at its running `osd_max_backfills`
  (unknown: 1).
- A destination's fullness is its peak (used plus what still arrives); sources keep the credited final fullness. A target
  must also stay under `backfillfull_ratio` of its `osd df` size.
- `client.balancer` gets one more mon cap, `config show` for `osd_max_backfills` (`config get` stays refused).
- `JJ_MAX_PENDING` and `JJ_MAX_PG_MOVES` are removed (`--max-pg-moves` has no default limit); `JJ_INTERVAL` defaults to 1 h.

## Consequences
- A target gets at most its free slots per cycle, so a run moves less per cycle; the shorter interval makes up for it.
- Recovery of misplaced data without degraded PGs now runs beside the balancer, bounded per target by Ceph's own setting.
- A spec that still sets a removed variable makes `jj-runner` exit 1: ship the spec change with the image.
- Gathering reads one more value per up OSD, after the epoch check.

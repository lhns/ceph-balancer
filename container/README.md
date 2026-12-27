# ceph-balancer container

Runs this repo's `placementoptimizer.py` (a fork of upstream at 18dbc30, see Changes to the optimizer below) as a cephadm custom container (`service_type: container`):
every `JJ_INTERVAL` seconds one cycle checks the mode, the leader and the cluster gates, balances, validates the
printed `ceph osd pg-upmap-items` / `rm-pg-upmap-items` lines and applies them. The image is
`ghcr.io/lhns/ceph-balancer`, built by `.github/workflows/image.yml`; it is based on our ceph-nix image, pinned by digest, in two variants (see Tracks and tags).
A spec template is in [balancer.example.yaml](balancer.example.yaml). The container runs as uid/gid 41167 with the
identity from `CEPH_ARGS` (`client.balancer`, keyring `/etc/ceph/ceph.client.balancer.keyring`).

## Tracks and tags

One image per maintained ceph-nix track, built from the same commit (ADR 0002):

| variant | base (pinned by digest in [Dockerfile](Dockerfile)) | Ceph | tags |
|---|---|---|---|
| Tentacle | `ghcr.io/lhns/ceph-nix` v20.2.5-11 | 20.2.5 | `sha-<commit>`, `sha-<commit>-tentacle`, branch `master`, `master-tentacle`, release `vX`, `vX-tentacle` |
| Umbrella | `ghcr.io/lhns/ceph-nix` v21.2.0-10 | 21.2.0 | `sha-<commit>-umbrella`, `master-umbrella`, `vX-umbrella` |

The tags without a suffix always mean Tentacle (the deployed specs use them); pin a spec by the `tag@digest` of the CI run
summary. The smoke test runs on both, with the expected Ceph version per track. Build locally with
`docker build -f container/Dockerfile .` (Tentacle) or `--build-arg TRACK=umbrella`.

## Credentials

The image's `ceph` ([ceph-via-mon.py](ceph-via-mon.py), ahead of `/usr/bin/ceph` in `PATH`) sends mgr commands
(`pg dump`, `pg stat`, `osd df`) to the mon, which proxies them to the active mgr. The upstream CLI would send them to
the mgr directly; for that it needs the mgr map, which the mon only gives to `allow service mon r`, and that cap also
allows `config dump` (all secrets in the mon config database). So the client has command-level mon caps only and no
mgr caps:

```sh
ceph auth get-or-create client.balancer mon '
  allow command "versions", allow command "health", allow command "df",
  allow command "osd dump", allow command "osd tree", allow command "osd pool ls",
  allow command "osd crush dump", allow command "osd crush class ls", allow command "osd crush class ls-osd",
  allow command "osd metadata",
  allow command "config show" with key=osd_max_backfills,
  allow command "pg dump", allow command "pg stat", allow command "osd df",
  allow command "mgr stat", allow command "mgr metadata",
  allow command "osd pg-upmap-items", allow command "osd rm-pg-upmap-items",
  allow command "config-key ls",
  allow command "config-key get" with key prefix osd-disk/move/,
  allow command "config-key get" with key prefix lhns/ceph-balancer/' > /dev/null
ceph orch client-keyring set client.balancer label:balancer --owner 41167:41167 --mode 0400
```

`config show` is allowed for the key `osd_max_backfills` only (each OSD's running backfill budget, see Changes to the optimizer);
`config dump`, `config get`, `auth *`, `config-key get` outside the two prefixes, `orch *` and any other write are
refused (EACCES).

## Update

Change the `image:` line of the spec to the new `tag@digest` (from the CI run summary), then
`ceph orch apply -i balancer.yaml`. Only the `container.balancer.*` daemons restart.

cephadm redeploys a custom container when its dependencies (none), `extra_container_args` or
`extra_entrypoint_args` change, not when only its image does. So the example spec repeats the image as the
entrypoint argument through a YAML alias (`&image` / `*image`, resolved by the YAML parser of `ceph orch apply`): one line to change, and
the changed argument triggers the redeploy. `jj-runner` only logs it. Without the alias, follow `apply` with
`ceph orch redeploy container.balancer`.

## Mode (config-key)

`ceph config-key get lhns/ceph-balancer/mode`:

| value | effect |
|---|---|
| `apply` | balance and apply |
| `dry-run` | balance, print the commands, apply nothing. Also the default when the key does not exist |
| `pause` | do nothing, before any other ceph call. Any unknown value counts as `pause` (with an error line) |

The key and the leader are checked at the start and again right before applying; applying needs `apply` and the leader at the second check.
Right after that check the cluster gates run again: applying needs them to say ok and to name the same pools as the first run (the plan was made for those), otherwise nothing is applied.
A key that cannot be read (other than missing) fails the cycle.

## Leader

Run the service on every mgr host (label). A cycle acts only when the active mgr runs on this host (short names;
this host = the first line of `JJ_HOSTNAME_FILE`, the bind-mounted `/etc/hostname`), otherwise it logs
`skipped: not the leader` and ends. `JJ_LEADER=always` skips the check (tests, manual runs).

## Settings (environment)

| variable | default | meaning |
|---|---|---|
| `JJ_INTERVAL` | 3600 | seconds from one cycle start to the next |
| `JJ_MAX_MOVE_ATTEMPTS` | 100 | balancer limit: source OSDs tried before it gives up |
| `JJ_STATE_DIR` | /var/lib/ceph-balancer | run files go to `$JJ_STATE_DIR/runs` (also the lock `.lock`) |
| `JJ_HOSTNAME_FILE`, `JJ_LEADER` | see Leader | |

Fixed, not settable: the first cycle starts 60 s after the start, a cycle is killed after 5400 s and the balancer after 3600 s, the newest 200 runs are kept. Tests also set `JJ_SCRIPT`, `JJ_GATES` and `JJ_CYCLE` (paths of the balancer, the gates and the cycle script). Any other `JJ_*` variable (a removed or misspelled setting) makes `jj-runner` log an error and exit 1. `JJ_MAX_PENDING` and `JJ_MAX_PG_MOVES` are removed (ADR 0003): a spec that still sets either makes `jj-runner` exit 1, so the spec change must ship in the same `ceph orch apply` as the image.

`jj-runner --once` runs one cycle and exits with its exit code. The container log (`podman logs`, journald) has one
UTC-timestamped line per step. Each balancer run writes `<UTC time>.upmaps` (the commands), `.log` (the balancer's
`-v` output) and `.time` (wall time, peak memory) to the `runs` directory, which the spec keeps under the daemon directory.
The same directory holds `usage.json`, the usage history of Rule 2 below: one per host, rewritten by every run, not pruned with the old runs. A host that has none (first run, a new acting host) plans nothing in its first cycle and only writes it.

## Changes to the optimizer

`placementoptimizer.py` is upstream at 18dbc30 plus these changes (about 556 lines added, 156 removed; `git diff 18dbc30 master -- placementoptimizer.py`). CI pins its checksum.

- `--skip-down-osds` (no down OSD as destination) and `--drain-osds` (empty the given OSDs); a down OSD no longer counts as 0% used under `--osdused shardsum`.
- A negative estimate of already transferred objects is clamped to 0 instead of aborting the run.
- Undersized PGs of replicated pools are balanced (the up set is padded to the pool size).
- A destination takes at most `osd_max_backfills` pending shards at once: each OSD's running value is gathered with `ceph config show` (after the epoch check, stored in the state as `osd_max_backfills`; 1 where unknown, with a warning), and an OSD whose in-flight shards (up but not yet acting, per shard position for EC; including the moves planned in the same run) reach it is no candidate. `--max-pg-moves` has no default limit any more.
- A destination's fullness is its peak (`device_used` plus what is still to copy in, outbound moves never subtracted) in the emptiest-first order, the pre-filter and the "not fuller than the source" check; sources keep the credited final fullness. A target must also stay under `backfillfull_ratio` of its `osd df` size, as Ceph checks it.
- A search pass that finds no move ends the run (it looped until the timeout when no destination had a free slot).
- Upmap items are merged in the order Ceph applies them: a planned move continues an existing item only if that item placed its source OSD, so EC shards keep their positions (before, `44 9` plus a move 29→44 became `29 9`, two shard moves instead of one); the `--add-upmaps` reader and the `--ignore-state-upmaps` revert follow the same order (a `pg-upmap-items` line sets the PG's whole item list, applied to the vector Ceph starts from).
- A move must put the destination strictly below the source (equally full OSDs used to trade a PG), and a PG never returns to an OSD it left earlier in the same run.
- A move must earn its cost (ADR 0004). Rule 1: the cycle passes `--ensure-variance-decrease --ensure-target-limits` (no move that does not lower the fill-rate variance or that makes its target the pool's limiting OSD); `--drain-osds` overrides both. Rule 2: `--usage-history FILE` (the cycle passes `runs/usage.json`) skips a PG whose shard is not larger than the noise of its source's crush class times the source's size. The noise is measured, not set: each run stores every OSD's class and predicted usage after its plan, and the next run takes, per class, the median over the OSDs of how far their usage moved since, after subtracting the class's median shift. Without the file (or when it is corrupt) the run plans nothing and writes it; without the option nothing changes. The noise per class (in pp, bytes and number of OSDs) is logged at INFO at the start of a run. Drain mode ignores Rule 2.

Upstream behavior the cycle relies on: `--osdsize crush` (the default) leaves a separate DB device out of an OSD's size, which needs `osd metadata` in the gathered state (hence the cap above); `--min-variance-decrease` acts only with `--ensure-variance-decrease`, which the cycle passes since ADR 0004 with the minimum left at 0 (a plain strict decrease).

The retry when the osdmap changes while gathering is in `cycle.sh`, not in the optimizer.

## Tests

`python -m unittest discover -s container/tests -v` (needs bash and jq).

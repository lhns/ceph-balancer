# ceph-balancer container

Runs the unmodified `placementoptimizer.py` of this repo as a cephadm custom container (`service_type: container`):
every `JJ_INTERVAL` seconds one cycle checks the mode, the leader and the cluster gates, balances, validates the
printed `ceph osd pg-upmap-items` / `rm-pg-upmap-items` lines and applies them. The image is
`ghcr.io/lhns/ceph-balancer`, built by `.github/workflows/image.yml`; it contains ceph-common 20.2.5.
A spec template is in [balancer.example.yaml](balancer.example.yaml). The container runs as uid/gid 41167 with the
identity from `CEPH_ARGS` (`client.balancer`, keyring `/etc/ceph/ceph.client.balancer.keyring`).

## Mode (config-key)

`ceph config-key get lhns/ceph-balancer/mode` (override the key with `JJ_MODE_KEY`):

| value | effect |
|---|---|
| `apply` | balance and apply |
| `dry-run` | balance, print the commands, apply nothing. Also the default when the key does not exist |
| `pause` | do nothing, before any other ceph call. Any unknown value counts as `pause` (with an error line) |

The key and the leader are checked at the start and again right before applying; applying needs `apply` and the leader at the second check.
A key that cannot be read (other than missing) fails the cycle.

## Leader

Run the service on every mgr host (label). A cycle acts only when the active mgr runs on this host (short names;
this host = `JJ_HOST` or the first line of `JJ_HOSTNAME_FILE`, the bind-mounted `/etc/hostname`), otherwise it logs
`skipped: not the leader` and ends. `JJ_LEADER=always` skips the check (tests, manual runs).

## Settings (environment)

| variable | default | meaning |
|---|---|---|
| `JJ_INTERVAL` | 21600 | seconds from one cycle start to the next |
| `JJ_START_DELAY` | 60 | wait before the first cycle |
| `JJ_CYCLE_TIMEOUT` | 5400 | seconds before a whole cycle is killed |
| `JJ_BALANCE_TIMEOUT` | 3600 | seconds before the balancer itself is killed |
| `JJ_MAX_PG_MOVES` / `JJ_MAX_MOVE_ATTEMPTS` | 500 / 100 | balancer limits |
| `JJ_MAX_PENDING` | 50 | gate: more PGs backfilling or recovering skips the cycle |
| `JJ_ALLOW_DEGRADED` | false | `true` removes the degraded/undersized gate |
| `JJ_EXTRA_ARGS` | empty | appended to the balancer call, split into words |
| `JJ_STATE_DIR` | /var/lib/ceph-balancer | run files go to `$JJ_STATE_DIR/runs` (also the lock `.lock`) |
| `JJ_KEEP_RUNS` | 200 | newest runs kept |
| `JJ_MODE_KEY`, `JJ_HOST`, `JJ_HOSTNAME_FILE`, `JJ_LEADER` | see above | |

`jj-runner --once` runs one cycle and exits with its exit code. The container log (`podman logs`, journald) has one
UTC-timestamped line per step. Each balancer run writes `<UTC time>.upmaps` (the commands), `.log` (the balancer's
`-v` output) and `.time` (wall time, peak memory) to the `runs` directory, which the spec keeps under the daemon directory.

## Tests

`python -m unittest discover -s container/tests -v` (needs bash and jq).

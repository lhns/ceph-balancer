#!/bin/bash
# Entrypoint (jj-runner): run jj-cycle every JJ_INTERVAL seconds, forever; a failed cycle never ends the loop.
# `jj-runner --once` runs one cycle and exits with its code. Any other argument (the spec passes the image) is logged.
set -u
JJ_INTERVAL=${JJ_INTERVAL:-21600}
START_DELAY=60
CYCLE_TIMEOUT=5400  # seconds before a whole cycle is killed
JJ_CYCLE=${JJ_CYCLE:-/usr/local/bin/jj-cycle}

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) runner: $*"; }

# Every JJ_* setting the scripts read (runner.sh, cycle.sh, gates.sh). jj-cycle always runs under this entrypoint, so the
# check lives only here. A removed setting still in a spec would otherwise be ignored without a word.
known=" JJ_INTERVAL JJ_CYCLE JJ_MAX_PG_MOVES JJ_MAX_MOVE_ATTEMPTS JJ_MAX_PENDING JJ_STATE_DIR JJ_HOSTNAME_FILE JJ_LEADER JJ_SCRIPT JJ_GATES "
unknown=
while IFS= read -r name; do
  case "$known" in *" $name "*) ;; *) unknown="$unknown $name" ;; esac
done < <(compgen -e | grep '^JJ_')
[ -z "$unknown" ] || { log "unknown setting(s):$unknown (removed or misspelled; see container/README.md)"; exit 1; }
[[ $JJ_INTERVAL =~ ^[0-9]+$ ]] || { log "JJ_INTERVAL must be an integer, got '$JJ_INTERVAL'"; exit 1; }

child=
stop() {
  log "signal received, stopping"
  [ -z "$child" ] || kill "$child" 2> /dev/null
  exit 0
}
trap stop TERM INT

# run a command in the background and wait, so that a signal interrupts the wait at once
bg() { "$@" & child=$!; wait "$child"; local rc=$?; child=; return $rc; }

if [ "${1:-}" = --once ]; then
  rc=0; bg timeout "$CYCLE_TIMEOUT" "$JJ_CYCLE" || rc=$?
  exit "$rc"
fi

[ -z "${1:-}" ] || log "image $1 (from the spec's extra_entrypoint_args)"
log "interval ${JJ_INTERVAL}s, start delay ${START_DELAY}s, cycle timeout ${CYCLE_TIMEOUT}s"
log "settings: $(env | grep -E '^JJ_' | grep -v '^JJ_CYCLE=' | sort | tr '\n' ' ')"
bg sleep "$START_DELAY"
while :; do
  SECONDS=0
  log "cycle starts"
  rc=0; bg timeout "$CYCLE_TIMEOUT" "$JJ_CYCLE" || rc=$?
  log "cycle ended with exit code $rc"
  left=$((JJ_INTERVAL - SECONDS))
  if [ "$left" -gt 0 ]; then log "next cycle in ${left}s"; bg sleep "$left"; fi
done

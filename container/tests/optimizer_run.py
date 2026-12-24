"""Run a placementoptimizer.py on a state file the way the cycle does and read back the planned moves."""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OPTIMIZER = os.path.join(ROOT, "placementoptimizer.py")
CYCLE_ARGS = ["balance", "--osdused", "delta", "--ignore-ideal-pgcounts", "all", "--ignore-pgsize-toolarge",
              "--max-move-attempts", "100"]
SAVE = re.compile(r"SAVE move (\S+) osd\.(\d+) => osd\.(\d+)")


def planned_moves(statefile, optimizer=OPTIMIZER, extra=()):
    """[(pgid, osd_from, osd_to)] in planning order, from the -v log."""
    env = dict(os.environ, PYTHONHASHSEED="0")
    p = subprocess.run([sys.executable, optimizer, "-v"] + CYCLE_ARGS + list(extra) + ["--state", statefile],
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=300)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[-2000:])
    return [(m[1], int(m[2]), int(m[3])) for m in SAVE.finditer(p.stderr)]

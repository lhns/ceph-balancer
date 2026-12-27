"""Run a placementoptimizer.py on a state file the way the cycle does and read back the planned moves."""
import importlib.util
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


VARIANCE = re.compile(r"=> variance new=([\d.]+) (\S+) ([\d.]+)=old")


def run_balance(statefile, extra=(), optimizer=OPTIMIZER, cycle_args=True):
    """the finished process of one offline balance run (-v), the cycle's arguments unless cycle_args is False"""
    env = dict(os.environ, PYTHONHASHSEED="0")
    cmd = [sys.executable, optimizer, "-v", "balance"] + (CYCLE_ARGS[1:] if cycle_args else []) \
        + list(extra) + ["--state", statefile]
    p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                       timeout=300)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[-2000:])
    return p


def parsed_moves(p):
    """[(pgid, osd_from, osd_to, op, new_variance, old_variance)] of a run, in planning order"""
    moves = SAVE.findall(p.stderr)
    variances = VARIANCE.findall(p.stderr)
    assert len(moves) == len(variances), (len(moves), len(variances))
    return [(pg, int(a), int(b), op, float(new), float(old)) for (pg, a, b), (new, op, old) in zip(moves, variances)]


def load_optimizer():
    spec = importlib.util.spec_from_file_location("placementoptimizer", OPTIMIZER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

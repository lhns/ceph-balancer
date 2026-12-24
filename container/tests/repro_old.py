"""Reproduces the 17:31 incident shape on the optimizer before the in-flight budget (commit 969f923):
    git show 969f923:placementoptimizer.py > /tmp/old.py && python repro_old.py /tmp/old.py
Prints the moves it plans into S and the inbound count (pending + planned) of N."""
import os
import sys
import tempfile
from collections import Counter

import fixture_cluster as fx
from optimizer_run import planned_moves

old = sys.argv[1]
with tempfile.TemporaryDirectory() as d:
    state = os.path.join(d, "fixture.xz")
    fx.write(state)
    moves = planned_moves(state, optimizer=old, extra=["--max-pg-moves", "50"])
into = Counter(t for _, _, t in moves)
pending_n = sum(1 for _, (acting, up) in fx.PENDING.items() if fx.N in up and acting != up
                for i, o in enumerate(up) if o == fx.N and acting[i] != fx.N)
print("planned moves: %d" % len(moves))
print("planned into S (osd.%d): %d" % (fx.S, into[fx.S]))
print("inbound into N (osd.%d): %d pending + %d planned = %d" % (fx.N, pending_n, into[fx.N], pending_n + into[fx.N]))

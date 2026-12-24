"""The in-flight budget and the peak fullness of destinations (placementoptimizer.py), on the synthetic cluster of
fixture_cluster.py, a miniature of the 2026-12-23 17:31 incident: S looked emptier than it was because of its pending
outbound moves, and N, a new disk, was given far more backfills than it runs at once."""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest

import fixture_cluster as fx
from optimizer_run import OPTIMIZER, planned_moves


def load_optimizer():
    spec = importlib.util.spec_from_file_location("placementoptimizer", OPTIMIZER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


opt = load_optimizer()
BACKFILLFULL_LOW = 0.878     # binds: most targets would pass it with the shard (82-85 % + 3.9 %)


class Cluster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.paths = {}
        for name, kw in (("budget", {}), ("unknown", {"with_budget": False}),
                         ("lowfull", {"backfillfull_ratio": BACKFILLFULL_LOW})):
            cls.paths[name] = os.path.join(cls.tmp.name, name + ".xz")
            fx.write(cls.paths[name], **kw)
        cls.plans = {name: planned_moves(path) for name, path in cls.paths.items()}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def mappings(self, name="budget"):
        cluster = opt.ClusterState(self.paths[name], osdsize_method=opt.OSDSizeMethod.CRUSH)
        cluster.preprocess()
        return cluster, opt.PGMappings(cluster, osdused_method=opt.OSDUsedMethod.DELTA, need_simulation=True)

    def replay(self, name, check=None):
        """Apply the plan to a fresh simulation; check(pm, pgid, osd_from, osd_to) runs before each move."""
        cluster, pm = self.mappings(name)
        pending = {osd: pm.get_inflight(osd) for osd in fx.OLD_OSDS + [fx.N]}
        for pgid, osd_from, osd_to in self.plans[name]:
            if check:
                check(cluster, pm, pgid, osd_from, osd_to)
            ok, msg = pm.apply_remap(pgid, osd_from, osd_to)
            self.assertTrue(ok, msg)
        return cluster, pm, pending

    def test_plan_moves_and_spreads(self):
        targets = {t for _, _, t in self.plans["budget"]}
        self.assertGreaterEqual(len(self.plans["budget"]), 4)
        self.assertGreaterEqual(len(targets), 3)

    def test_nothing_into_s_or_n(self):
        targets = [t for _, _, t in self.plans["budget"]]
        self.assertNotIn(fx.S, targets)  # its pending outbound moves are not free space yet
        self.assertNotIn(fx.N, targets)  # 4 pending = its budget

    def test_inflight_stays_within_the_budget(self):
        cluster, pm, _ = self.replay("budget")
        for osd in fx.OLD_OSDS + [fx.N]:
            self.assertLessEqual(pm.get_inflight(osd), cluster.get_osd_max_backfills(osd), "osd.%d" % osd)

    def test_targets_are_judged_by_peak(self):
        def check(cluster, pm, pgid, osd_from, osd_to):
            shard = cluster.get_pg_shardsize(pgid)
            self.assertLessEqual(pm.get_osd_peak_usage(osd_to, shard), pm.get_osd_usage(osd_from), (pgid, osd_to))
            self.assertLess(pm.get_osd_peak_size(osd_to, shard),
                            cluster.backfillfull_ratio * cluster.osds[osd_to]["device_size"], (pgid, osd_to))
        self.replay("budget", check)

    def test_old_credit_would_have_accepted_s(self):
        # the reproduction in miniature: S's final usage is far below its peak
        cluster, pm = self.mappings()
        shard = cluster.get_pg_shardsize(fx.PG_1BF)
        self.assertLess(pm.get_osd_usage(fx.S, shard), 87.0)
        self.assertGreater(pm.get_osd_peak_usage(fx.S, shard), 91.0)

    def test_backfillfull_guard(self):
        limit = BACKFILLFULL_LOW

        def check(cluster, pm, pgid, osd_from, osd_to):
            self.assertLess(pm.get_osd_peak_size(osd_to, cluster.get_pg_shardsize(pgid)),
                            limit * cluster.osds[osd_to]["device_size"])
        self.replay("lowfull", check)
        # and it binds: the plan without the guard has a move that would pass the lowered ratio
        cluster, pm = self.mappings("lowfull")
        over = [m for m in self.plans["budget"]
                if pm.get_osd_peak_size(m[2], cluster.get_pg_shardsize(m[0])) >= limit * cluster.osds[m[2]]["device_size"]]
        self.assertTrue(over)
        self.assertNotEqual(self.plans["lowfull"], self.plans["budget"])

    def test_unknown_budget_is_one(self):
        with self.assertLogs(level="WARNING") as logs:
            cluster, _ = self.mappings("unknown")
        self.assertIn("osd_max_backfills unknown for osd.0, osd.1,", "\n".join(logs.output))
        cluster, pm, pending = self.replay("unknown")
        self.assertTrue(self.plans["unknown"])
        for osd in fx.OLD_OSDS + [fx.N]:
            self.assertEqual(cluster.get_osd_max_backfills(osd), 1)
            self.assertLessEqual(pm.get_inflight(osd), max(1, pending[osd]), "osd.%d" % osd)
            if pending[osd] >= 1:
                self.assertEqual(pm.get_inflight(osd), pending[osd], "osd.%d got a move" % osd)

    def test_shards_count_per_position(self):
        cluster, pm = self.mappings()
        # 1.0: acting [S,2,5,N] -> up [N,2,5,Z]. N is acting at position 3 and up at position 0: inbound there.
        self.assertIn(fx.PG_1BF, pm.inbound[fx.N])
        self.assertIn(fx.PG_1BF, pm.inbound[fx.Z])
        self.assertNotIn(fx.PG_1BF, pm.inbound[fx.S])
        self.assertEqual(pm.get_inflight(fx.N), 4)
        self.assertEqual(pm.get_inflight(fx.Z), 1)
        self.assertIn((fx.PG_1BF, fx.N), cluster.inbound_remainings)  # also the estimator, not only the ledger
        # bytes: 70 % of a shard is still to copy, and outbound moves never lower the peak
        used = cluster.osds[fx.N]["device_used"]
        self.assertAlmostEqual(pm.get_osd_peak_size(fx.N), used + 4 * 0.7 * fx.SHARD, delta=4 * fx.SHARD * 1e-3)
        self.assertAlmostEqual(pm.get_osd_peak_size(fx.S), cluster.osds[fx.S]["device_used"])
        self.assertLess(pm.get_osd_usage(fx.S), 83.0)  # final, credited for the two outbound moves
        # final (source side): N gains position 0 of 1.0 and gives up position 3, so the pg nets one shard out
        inbound = sum(b for (pg, osd), b in cluster.inbound_remainings.items() if osd == fx.N)
        self.assertAlmostEqual(cluster.osd_transfer_remainings[fx.N], inbound - fx.SHARD, delta=fx.SHARD * 1e-3)

    def test_replanning_a_pending_move_frees_the_slot(self):
        cluster, pm = self.mappings()
        peak = pm.get_osd_peak_size(fx.N)
        ok, msg = pm.apply_remap("1.1", fx.N, 10)  # pending S->N: now planned to 10 instead
        self.assertTrue(ok, msg)
        self.assertEqual(pm.get_inflight(fx.N), 3)
        self.assertEqual(pm.get_inflight(10), 1)
        self.assertAlmostEqual(pm.get_osd_peak_size(fx.N), peak - 0.7 * fx.SHARD, delta=fx.SHARD * 1e-3)
        self.assertAlmostEqual(pm.get_osd_peak_size(10) - cluster.osds[10]["device_used"], fx.SHARD, delta=1)
        # the freed slot takes another move (a pg without N), at the full shard size
        pgid = next(p for p, up in pm.get_mappings().items() if fx.N not in up and 12 in up)
        osd_from = 12
        ok, msg = pm.apply_remap(pgid, osd_from, fx.N)
        self.assertTrue(ok, msg)
        self.assertEqual(pm.get_inflight(fx.N), 4)
        self.assertEqual(pm.inbound[fx.N][pgid], cluster.get_pg_shardsize(pgid))

    def test_moving_back_to_the_acting_osd_is_not_inbound(self):
        cluster, pm = self.mappings()
        ok, msg = pm.apply_remap("1.1", fx.N, fx.S)  # up [N,3,7,12] -> [S,3,7,12] = acting
        self.assertTrue(ok, msg)
        self.assertEqual(pm.get_inflight(fx.N), 3)
        self.assertEqual(pm.get_inflight(fx.S), 0)
        ok, msg = pm.apply_remap("1.1", fx.S, fx.N)  # and out again: the revert restores the entry
        self.assertTrue(ok, msg)
        self.assertEqual(pm.get_inflight(fx.N), 4)
        self.assertEqual(pm.get_inflight(fx.S), 0)


    def test_size_zero_osd_is_an_error_for_peak_and_final_usage(self):
        cluster, pm = self.mappings()
        real = cluster.get_osd_size
        cluster.get_osd_size = lambda osdid, adjust_full_ratio=True: 0 if osdid == 3 else real(osdid, adjust_full_ratio)
        with self.assertRaises(RuntimeError):
            pm.get_osd_usage(3)
        with self.assertRaises(RuntimeError):
            pm.get_osd_peak_usage(3)

    def test_shardsum_peak_counts_inbound_by_position(self):
        cluster = opt.ClusterState(self.paths["budget"], osdsize_method=opt.OSDSizeMethod.CRUSH)
        cluster.preprocess()
        pm = opt.PGMappings(cluster, osdused_method=opt.OSDUsedMethod.SHARDSUM, need_simulation=True)
        # 1.0: N is acting at position 3 and up at position 0, so it is in both sets but still receives position 0
        shard = cluster.get_pg_shardsize(fx.PG_1BF)
        inbound = sum(cluster.get_pg_shardsize(pg) for pg in pm.inbound[fx.N])
        self.assertIn(fx.PG_1BF, pm.inbound[fx.N])
        self.assertEqual(pm.get_osd_peak_size(fx.N), pm.osd_shardsize_sum_acting[fx.N] + inbound)
        self.assertEqual(inbound, 4 * shard)


class TiePingPong(unittest.TestCase):
    """Equally full osds must not trade a pg back and forth (moves have no limit by default, so it would only end at
    the timeout): a move needs a target strictly below the source and never returns a pg to an osd it left."""
    BOUND = 60

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(cls.tmp.name, "tie.xz")
        fx.write(path, tie=True)
        cls.cluster = opt.ClusterState(path, osdsize_method=opt.OSDSizeMethod.CRUSH)
        cls.cluster.preprocess()
        cls.plan = planned_moves(path, extra=["--max-pg-moves", str(cls.BOUND)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_plan_ends_before_the_bound(self):
        self.assertTrue(self.plan)
        self.assertLess(len(self.plan), self.BOUND)

    def test_no_pg_returns_to_an_osd_it_left(self):
        left = {}
        for pgid, osd_from, osd_to in self.plan:
            self.assertNotIn(osd_to, left.setdefault(pgid, set()), (pgid, osd_from, osd_to))
            left[pgid].add(osd_from)

    def test_every_move_ends_strictly_below_the_source(self):
        pm = opt.PGMappings(self.cluster, osdused_method=opt.OSDUsedMethod.DELTA, need_simulation=True)
        for pgid, osd_from, osd_to in self.plan:
            shard = self.cluster.get_pg_shardsize(pgid)
            self.assertLess(pm.get_osd_peak_usage(osd_to, shard), pm.get_osd_usage(osd_from), (pgid, osd_from, osd_to))
            ok, msg = pm.apply_remap(pgid, osd_from, osd_to)
            self.assertTrue(ok, msg)


class Gather(unittest.TestCase):
    def test_budgets_are_gathered_for_up_osds_and_a_failing_call_means_unknown(self):
        state = fx.build(with_budget=False)
        state["osd_dump"]["osds"][4]["state"] = ["exists"]  # osd.4 is down: not asked
        answers = [("osd dump", state["osd_dump"]), ("pg dump", state["pg_dump"]), ("osd df tree", state["osd_df_tree_dump"]),
                   ("osd df", state["osd_df_dump"]), ("df detail", state["df_dump"]), ("osd pool ls", state["pool_dump"]),
                   ("osd crush dump", state["crush_dump"]), ("osd metadata", state["osd_metadata"]),
                   ("osd crush class ls-osd", state["crush_class_osds"]["hdd"]), ("osd crush class ls", ["hdd"]),
                   ("versions", {}), ("health detail", {})]
        asked = []

        def jsoncall(cmd, swallow_stderr=False):
            text = " ".join(cmd[1:])
            if text.startswith("config show"):
                asked.append(text)
                osd = int(cmd[3].split(".")[1])
                if osd == 1:  # ENOENT: no config state for the daemon
                    raise subprocess.CalledProcessError(2, cmd)
                return "3" if osd == 2 else 5  # ceph prints a number, possibly as a string
            return next(answer for prefix, answer in answers if text.startswith(prefix))

        real, opt.jsoncall = opt.jsoncall, jsoncall
        try:
            cluster = opt.ClusterState()
        finally:
            opt.jsoncall = real
        self.assertEqual(len(asked), 16)  # the 17 osds, not the down one
        self.assertIn("config show osd.0 osd_max_backfills --format json", asked)
        budgets = cluster.state["osd_max_backfills"]
        self.assertEqual(budgets["2"], 3)
        self.assertEqual(budgets["0"], 5)
        self.assertNotIn("1", budgets)  # unknown
        self.assertNotIn("4", budgets)  # down
        self.assertEqual(opt.ClusterState.STATE_VERSION, cluster.state["stateversion"])


if __name__ == "__main__":
    unittest.main()

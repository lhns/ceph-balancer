"""ADR 0004, a move must earn its cost: Rule 1 (the cycle's flags: no move without gain, drain exempt) and Rule 2 (a
shard must be larger than the measured noise of its source's class, from --usage-history), offline on the synthetic
clusters of fixture_small.py."""
import json
import os
import subprocess
import tempfile
import unittest

import fixture_small as fx
from optimizer_run import OPTIMIZER, ROOT, load_optimizer, parsed_moves, planned_moves, run_balance

opt = load_optimizer()
RULE1 = ["--ensure-variance-decrease", "--ensure-target-limits"]
T0, T1 = "2026-12-27T14:00:00", "2026-12-27T15:00:00"   # the gather times of the state and of a later one
MB = 2 ** 20


def mappings(path):
    cluster = opt.ClusterState(path, osdsize_method=opt.OSDSizeMethod.CRUSH)
    cluster.preprocess()
    return cluster, opt.PGMappings(cluster, osdused_method=opt.OSDUsedMethod.DELTA, need_simulation=True)


def start_usage(path):
    cluster, pm = mappings(path)
    return opt.osd_usage_snapshot(cluster, pm)


def write_history(path, start, drift, timestamp="2026-12-27T13:00:00", only_classes=None):
    """a history file from which the state's osds moved by drift[osd] pp (start - drift = what the last run predicted)"""
    osds = {str(o): {"class": v["class"], "usage": v["usage"] - drift[o]} for o, v in start.items()
            if only_classes is None or v["class"] in only_classes}
    with open(path, "w") as f:
        json.dump({"version": 1, "timestamp": timestamp, "osds": osds}, f)


def alternating(start, pp_by_class):
    """+d and -d on alternate osds of a class: its median shift is 0 and its noise exactly d"""
    return {o: (pp_by_class[v["class"]] if (o // 2) % 2 else -pp_by_class[v["class"]]) for o, v in start.items()}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.main = os.path.join(cls.tmp.name, "main.xz")
        fx.write(cls.main)
        cls.mixed = os.path.join(cls.tmp.name, "mixed.xz")      # even osds hdd, odd osds nvme
        fx.write(cls.mixed, classes={o: "nvme" if o % 2 else "hdd" for o in fx.OSDS})
        cls.limit = os.path.join(cls.tmp.name, "limit.xz")
        fx.write_limit(cls.limit)
        cls.start = start_usage(cls.main)
        cls.start_mixed = start_usage(cls.mixed)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.hist = os.path.join(self.tmp.name, "usage-%s.json" % self.id().split(".")[-1])
        if os.path.exists(self.hist):
            os.unlink(self.hist)

    def shard(self, path, pgid):
        return mappings(path)[0].get_pg_shardsize(pgid)

    def read_hist(self):
        with open(self.hist) as f:
            return json.load(f)


class Reproduce(Base):
    """What 2fec888 and the optimizer without the new options do on the fixture"""

    def test_old_arguments_plan_empty_and_kilobyte_moves(self):
        moves = parsed_moves(run_balance(self.main))
        sizes = [self.shard(self.main, m[0]) for m in moves]
        self.assertGreaterEqual(sizes.count(0), 4)             # empty pgs, they only shuffle the pool's limit
        self.assertGreaterEqual(sizes.count(fx.TINY_PG), 8)    # and 1 KiB pgs
        self.assertGreaterEqual(sum(1 for s in sizes if s == fx.BIG_PG), 10)
        self.assertTrue([m for m in moves if m[3] == "=="])    # moves without any gain

    def test_without_the_options_the_plan_is_that_of_2fec888(self):
        old = subprocess.run(["git", "show", "2fec888:placementoptimizer.py"], cwd=ROOT, stdout=subprocess.PIPE)
        if old.returncode != 0:
            self.skipTest("2fec888 is not in this checkout")
        path = os.path.join(self.tmp.name, "old.py")
        with open(path, "wb") as f:
            f.write(old.stdout)
        for state in (self.main, self.limit):
            self.assertEqual(planned_moves(state, optimizer=path), planned_moves(state))


class Rule1(Base):
    def test_every_move_lowers_the_variance(self):
        moves = parsed_moves(run_balance(self.main, RULE1))
        self.assertTrue(moves)
        for pgid, _, _, op, new, old in moves:
            self.assertEqual(op, "<", pgid)
            self.assertLessEqual(new, old, pgid)

    def test_empty_pgs_are_not_moved_and_big_ones_are(self):
        moves = parsed_moves(run_balance(self.main, RULE1))
        sizes = [self.shard(self.main, m[0]) for m in moves]
        self.assertNotIn(0, sizes)
        self.assertGreaterEqual(sizes.count(fx.BIG_PG), 10)

    def limiting_targets(self, moves):
        """the planned moves that make their target the limiting osd of the moved pool"""
        cluster, pm = mappings(self.limit)
        bad = []
        for pgid, osd_from, osd_to in moves:
            _, limiting = pm.get_pool_max_avail_limited(1, add_size=(osd_to, cluster.get_pg_shardsize(pgid)))
            if limiting == osd_to:
                bad.append(pgid)
            pm.apply_remap(pgid, osd_from, osd_to)
        return bad

    def test_a_target_does_not_become_the_limiting_osd(self):
        var_only = planned_moves(self.limit, extra=["--ensure-variance-decrease"])
        both = planned_moves(self.limit, extra=RULE1)
        self.assertTrue(self.limiting_targets(var_only))       # the shape binds: the variance check alone allows it
        self.assertEqual(self.limiting_targets(both), [])
        self.assertGreaterEqual(len(both), 6)                  # the other big moves are still planned
        self.assertEqual(both, var_only[:len(both)])


class Drain(Base):
    def on_osd(self, osd):
        _, pm = mappings(self.main)
        return sorted(pg for pg in pm.cluster.pgs if osd in pm.get_mapping(pg))

    def test_drain_ignores_both_flags(self):
        moves = parsed_moves(run_balance(self.main, ["--drain-osds", "5"] + RULE1))
        self.assertEqual(sorted(m[0] for m in moves), self.on_osd(5))
        self.assertEqual({m[1] for m in moves}, {5})
        sizes = [self.shard(self.main, m[0]) for m in moves]
        self.assertIn(0, sizes)                                # the empty pgs go too
        self.assertTrue([m for m in moves if m[3] != "<"])     # moves that don't lower the variance
        self.assertEqual(planned_moves(self.main, extra=["--drain-osds", "5"] + RULE1),
                         planned_moves(self.main, extra=["--drain-osds", "5"]))

    def test_drain_ignores_rule_2(self):
        write_history(self.hist, self.start, alternating(self.start, {"hdd": 5.0}))   # 90 GB: no shard is above it
        moves = parsed_moves(run_balance(self.main, ["--drain-osds", "5", "--usage-history", self.hist] + RULE1))
        self.assertEqual(sorted(m[0] for m in moves), self.on_osd(5))

    def test_drain_without_a_history_file_plans_and_writes_it(self):
        moves = parsed_moves(run_balance(self.main, ["--drain-osds", "5", "--usage-history", self.hist]))
        self.assertEqual(len(moves), len(self.on_osd(5)))
        self.assertEqual(self.read_hist()["timestamp"], T0)


class Noise(unittest.TestCase):
    """usage_noise: pure"""

    @staticmethod
    def osds(*rows):
        return {o: {"class": c, "usage": u} for o, c, u in rows}

    def test_a_common_shift_is_no_noise(self):
        prev = self.osds((1, "hdd", 50), (2, "hdd", 60), (3, "hdd", 70), (4, "hdd", 80))
        now = self.osds((1, "hdd", 50.3), (2, "hdd", 60.3), (3, "hdd", 70.3), (4, "hdd", 80.3))
        self.assertAlmostEqual(opt.usage_noise(prev, now)["hdd"], 0.0)

    def test_median_of_the_deviations_from_the_median_shift(self):
        prev = self.osds(*[(i, "hdd", 50) for i in range(5)])
        now = self.osds(*[(i, "hdd", 50 + d) for i, d in enumerate([0.1, 0.2, 0.3, 0.4, 0.5])]) # median 0.3
        self.assertAlmostEqual(opt.usage_noise(prev, now)["hdd"], 0.1)                          # |dev| .2 .1 0 .1 .2
        now = self.osds(*[(i, "hdd", 50 + d) for i, d in enumerate([0.0, 0.0, 0.0, 9.0, -9.0])])
        self.assertAlmostEqual(opt.usage_noise(prev, now)["hdd"], 0.0)                          # outliers don't count

    def test_classes_are_separate(self):
        prev = self.osds(*[(i, "hdd", 50) for i in range(3)], *[(10 + i, "nvme", 20) for i in range(3)])
        now = self.osds(*[(i, "hdd", 50 + d) for i, d in enumerate([-.01, .0, .01])],
                        *[(10 + i, "nvme", 20 + d) for i, d in enumerate([-.5, .0, .5])])
        noise = opt.usage_noise(prev, now)
        self.assertAlmostEqual(noise["hdd"], 0.01)
        self.assertAlmostEqual(noise["nvme"], 0.5)

    def test_a_class_that_does_not_drift_has_noise_zero(self):
        prev = self.osds((1, "hdd", 50), (2, "hdd", 60), (3, "nvme", 20), (4, "nvme", 21), (5, "nvme", 22))
        now = self.osds((1, "hdd", 50), (2, "hdd", 60), (3, "nvme", 20.2), (4, "nvme", 21), (5, "nvme", 21.8))
        self.assertEqual(opt.usage_noise(prev, now)["hdd"], 0)
        self.assertAlmostEqual(opt.usage_noise(prev, now)["nvme"], 0.2)

    def test_osds_on_one_side_only_are_ignored(self):
        prev = self.osds((1, "hdd", 50), (2, "hdd", 50), (3, "hdd", 50), (9, "hdd", 10))   # 9 is gone
        now = self.osds((1, "hdd", 50.1), (2, "hdd", 50.1), (3, "hdd", 50.1), (10, "hdd", 90))  # 10 is new
        self.assertAlmostEqual(opt.usage_noise(prev, now)["hdd"], 0.0)
        self.assertEqual(opt.usage_noise(prev, {}), {})
        self.assertEqual(opt.usage_noise({}, now), {})

    def test_an_osd_with_another_class_is_ignored(self):
        prev = self.osds((1, "hdd", 50), (2, "hdd", 50), (3, "hdd", 50), (4, "ssd", 50))
        now = self.osds((1, "hdd", 50), (2, "hdd", 50), (3, "hdd", 50), (4, "nvme", 80))   # 4 was reclassified
        self.assertEqual(opt.usage_noise(prev, now), {"hdd": 0})                          # no ssd, no nvme

    def test_snapshot_skips_osds_without_size_or_class(self):
        class Cluster:
            osds = {1: {"crush_class": "hdd"}, 2: {"crush_class": "hdd"}, 3: {"crush_class": None}}

            def get_osd_size(self, osdid, adjust_full_ratio):
                return 0 if osdid == 2 else 100

        class Mappings:
            def get_osd_usage(self, osdid):
                return 42.0

        self.assertEqual(opt.osd_usage_snapshot(Cluster(), Mappings()), {1: {"class": "hdd", "usage": 42.0}})


class HistoryFile(Base):
    def test_round_trip_and_no_leftovers(self):
        osds = {3: {"class": "hdd", "usage": 12.5}, 1: {"class": "nvme", "usage": 7.0}}
        opt.write_usage_history(self.hist, T0, osds)
        self.assertEqual(opt.read_usage_history(self.hist), (T0, osds))
        self.assertEqual([f for f in os.listdir(self.tmp.name) if f.endswith(".tmp")], [])

    def test_no_file_is_none_without_a_warning(self):
        with self.assertNoLogs(level="WARNING"):
            self.assertIsNone(opt.read_usage_history(self.hist))

    def test_corrupt_files_are_none_with_a_warning(self):
        for text in ("", "{not json", "[]", '{"version": 1}', '{"version": 2, "timestamp": "x", "osds": {}}',
                     '{"version": 1, "timestamp": "x", "osds": {"1": {"class": "hdd"}}}',
                     '{"version": 1, "timestamp": "x", "osds": {"one": {"class": "hdd", "usage": 1}}}'):
            with open(self.hist, "w") as f:
                f.write(text)
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(opt.read_usage_history(self.hist), text)

    def test_an_unwritable_place_is_a_warning(self):
        with self.assertLogs(level="WARNING"):
            opt.write_usage_history(os.path.join(self.tmp.name, "no", "such", "dir", "usage.json"), T0, {})


class SimulationCache(Base):
    def test_a_move_changes_the_usage_the_run_writes(self):
        cluster, pm = mappings(self.main)
        pgid = next(pg for pg in cluster.pgs if pg.startswith("1."))
        src, dst = pm.get_mapping(pgid)[0], next(o for o in fx.OSDS if o not in pm.get_mapping(pgid))
        before = {o: pm.get_osd_usage(o) for o in (src, dst)}      # cached now
        ok, msg = pm.apply_remap(pgid, src, dst)
        self.assertTrue(ok, msg)
        pp = fx.BIG_PG * 100 / cluster.get_osd_size(src, adjust_full_ratio=False)
        self.assertAlmostEqual(pm.get_osd_usage(src), before[src] - pp)
        self.assertAlmostEqual(pm.get_osd_usage(dst), before[dst] + pp)


class Rule2(Base):
    def run_with(self, state, extra=()):
        return run_balance(state, ["--usage-history", self.hist] + list(extra))

    def assert_above_noise(self, state, moves, noise_pp):
        cluster, _ = mappings(state)
        for pgid, osd_from, *_ in moves:
            floor = noise_pp[cluster.osds[osd_from]["crush_class"]] / 100 * cluster.get_osd_size(osd_from, False)
            self.assertGreater(cluster.get_pg_shardsize(pgid), floor, pgid)

    def test_only_shards_above_the_noise_are_planned(self):
        write_history(self.hist, self.start, alternating(self.start, {"hdd": 1.0}))      # 18 GB on a 1.8 TB osd
        p = self.run_with(self.main, RULE1)
        moves = parsed_moves(p)
        self.assertGreaterEqual(len(moves), 8)
        self.assert_above_noise(self.main, moves, {"hdd": 1.0})
        self.assertEqual({self.shard(self.main, m[0]) for m in moves}, {fx.BIG_PG})      # no KiB, no empty pg
        self.assertIn("noise of class hdd: 1.00000 pp = 16.8G on the median osd, over 12 osds", p.stderr)
        self.assertIn("60.0 min", p.stderr)                                              # the history's age
        rule1_big = [m for m in parsed_moves(run_balance(self.main, RULE1)) if m[0][0] == "1"]
        self.assertGreaterEqual(len(moves), len(rule1_big))      # the big moves are kept (the freed slots add one)

    def test_a_shard_equal_to_or_below_the_noise_is_not_moved(self):
        write_history(self.hist, self.start, alternating(self.start, {"hdd": 2.5}))      # 45 GB > the 40 GB shards
        p = self.run_with(self.main, RULE1)
        self.assertEqual(parsed_moves(p), [])
        self.assertEqual(p.stdout, "")
        self.assertEqual(self.read_hist()["timestamp"], T0)                              # and the file is written

    def test_no_drift_no_floor_but_rule_1_still_holds(self):
        write_history(self.hist, self.start, {o: 0.0 for o in self.start})
        moves = parsed_moves(self.run_with(self.main, RULE1))
        self.assertEqual(moves, parsed_moves(run_balance(self.main, RULE1)))
        self.assertTrue(all(m[3] == "<" for m in moves))

    def test_the_noise_is_per_class(self):
        write_history(self.hist, self.start_mixed, alternating(self.start_mixed, {"hdd": 1.0, "nvme": 2.5}))
        moves = parsed_moves(self.run_with(self.mixed, RULE1))
        self.assertTrue(moves)
        self.assertEqual({m[1] % 2 for m in moves}, {0})                                 # nothing from the nvme osds
        self.assert_above_noise(self.mixed, moves, {"hdd": 1.0, "nvme": 2.5})

    def test_a_class_missing_from_the_history_is_not_a_source(self):
        start = self.start_mixed
        write_history(self.hist, start, alternating(start, {"hdd": 1.0, "nvme": 0.0}), only_classes={"hdd"})
        moves = parsed_moves(self.run_with(self.mixed, RULE1))
        self.assertTrue(moves)
        self.assertEqual({m[1] % 2 for m in moves}, {0})

    def test_cold_start_plans_nothing_and_writes_the_file(self):
        self.assertTrue(parsed_moves(run_balance(self.main, RULE1)))                     # there is something to plan
        p = self.run_with(self.main, RULE1)
        self.assertEqual(p.stdout, "")
        self.assertEqual(parsed_moves(p), [])
        self.assertIn("planning nothing", p.stderr)
        data = self.read_hist()
        self.assertEqual(data["timestamp"], T0)
        self.assertEqual(set(data["osds"]), {str(o) for o in fx.OSDS})
        for osd, v in self.start.items():                                                # nothing moved: the start usage
            self.assertEqual(data["osds"][str(osd)]["class"], v["class"])
            self.assertAlmostEqual(data["osds"][str(osd)]["usage"], v["usage"])

    def test_a_corrupt_file_is_a_cold_start(self):
        for text in ("{not json", '{"version": 1, "osds": {}}'):
            with open(self.hist, "w") as f:
                f.write(text)
            p = self.run_with(self.main, RULE1)
            self.assertEqual(p.stdout, "")
            self.assertIn("corrupt" if "version" in text else "unreadable", p.stderr)
            self.assertEqual(self.read_hist()["timestamp"], T0)                          # replaced by a valid one

    def test_the_file_written_is_the_usage_after_the_plan(self):
        write_history(self.hist, self.start, alternating(self.start, {"hdd": 1.0}))
        moves = parsed_moves(self.run_with(self.main, RULE1))
        expect = {o: v["usage"] for o, v in self.start.items()}
        cluster, _ = mappings(self.main)
        for pgid, osd_from, osd_to, *_ in moves:
            pp = cluster.get_pg_shardsize(pgid) * 100 / cluster.get_osd_size(osd_from, False)
            expect[osd_from] -= pp
            expect[osd_to] += pp
        data = self.read_hist()["osds"]
        self.assertTrue({m[1] for m in moves} | {m[2] for m in moves})
        for osd, usage in expect.items():
            self.assertAlmostEqual(data[str(osd)]["usage"], usage, places=6, msg="osd.%d" % osd)

    def test_a_run_without_the_option_writes_no_file(self):
        run_balance(self.main, RULE1)
        self.assertFalse(os.path.exists(self.hist))

    def test_round_trip_through_two_offline_runs(self):
        # run 1 on the state of 14:00 writes the file (a cold start); run 2 on the state of 15:00, in which each
        # osd's usage has drifted by +-0.5 pp, reads it
        later = os.path.join(self.tmp.name, "later.xz")
        base = int(0.02 * fx.SIZE)
        fx.write(later, timestamp=T1, base_used={o: base + (9 * 10 ** 9 if o % 2 else -9 * 10 ** 9) for o in fx.OSDS})
        self.assertEqual(parsed_moves(self.run_with(self.main, RULE1)), [])
        p = self.run_with(later, RULE1)
        self.assertIn("60.0 min", p.stderr)
        self.assertIn("noise of class hdd: 0.50000 pp", p.stderr)
        moves = parsed_moves(p)
        self.assertTrue(moves)
        self.assert_above_noise(later, moves, {"hdd": 0.5})
        self.assertEqual(self.read_hist()["timestamp"], T1)                              # run 3 would read this one


if __name__ == "__main__":
    unittest.main()

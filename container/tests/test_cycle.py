"""One balance cycle (container/cycle.sh) against a fake ceph and a stub balancer."""
import json
import os
import shutil
import subprocess
import unittest

from common import BASH, CONTAINER, STUB_SCRIPT, Base, canned, pool

CYCLE = CONTAINER.replace("\\", "/") + "/cycle.sh"
RUNNER = CONTAINER.replace("\\", "/") + "/runner.sh"
MODE_FILE = "key.lhns_ceph-balancer_mode"
UPMAPS = ("ceph osd pg-upmap-items 1.a 3 4 5 6\n"
          "ceph osd rm-pg-upmap-items 2.1f\n"
          "ceph osd pg-upmap-items 1.b 7 8\n")


class Cycle(Base):
    def setUp(self):
        super().setUp()
        self.stub = self.root + "/stub.py"
        self.write(self.stub, STUB_SCRIPT)
        self.load(canned())
        self.write(self.fake + "/stub_out.txt", UPMAPS)
        self.hostname = self.root + "/hostname"
        self.write(self.hostname, "host1\n")

    def set_mode(self, value):
        self.write("%s/%s" % (self.fake, MODE_FILE), value)

    def cycle(self, **extra):
        settings = dict(JJ_SCRIPT=self.stub, JJ_STATE_DIR=self.state, JJ_HOSTNAME_FILE=self.hostname, STUB_DIR=self.fake,
                        JJ_GATES=CONTAINER.replace("\\", "/") + "/gates.sh")
        settings.update(extra)
        env = self.env(**settings)
        return self.run_bash([CYCLE], env)

    def writes(self):
        return self.read(self.fake + "/writes.log").splitlines()

    def calls(self):
        return self.read(self.fake + "/calls.log")

    def argv(self):
        return json.loads(self.read(self.fake + "/argv.json") or "null")

    def runs(self):
        d = self.state + "/runs"
        return sorted(f for f in os.listdir(d) if not f.startswith("."))

    def test_missing_key_is_a_dry_run(self):
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [])
        self.assertIn("dry run: 3 upmap commands not applied", p.stdout)
        self.assertIn("ceph osd rm-pg-upmap-items 2.1f", p.stdout)
        ups = [f for f in self.runs() if f.endswith(".upmaps")]
        self.assertEqual(len(ups), 1)
        self.assertTrue(any(f.endswith(".log") for f in self.runs()))
        self.assertNotIn(b"\r", open(self.state + "/runs/" + ups[0], "rb").read())

    def test_apply_applies_every_line_in_order(self):
        self.set_mode("apply\n")
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [l[len("ceph "):] for l in UPMAPS.splitlines()])
        self.assertIn("applied 3 of 3 upmap commands", p.stdout)

    def test_balance_command_line(self):
        self.cycle()
        a = self.argv()
        self.assertEqual(a[0], "-v")
        self.assertEqual(a[1], "balance")
        self.assertNotIn("--max-pg-moves", a)  # unbounded: the optimizer's slot budget limits the run
        self.assertIn("--max-move-attempts=100", a)
        self.assertIn("--ignore-pgsize-toolarge", a)
        # ADR 0004: no move without gain, and the history file that measures the noise, next to the run logs
        self.assertEqual(a[-4:], ["--ensure-variance-decrease", "--ensure-target-limits",
                                  "--usage-history", self.state + "/runs/usage.json"])
        self.assertNotIn("--skip-down-osds", a)  # the gates cover down OSDs
        self.assertNotIn("--only-poolid", a)
        self.assertFalse([x for x in a if "\\" in x])  # a stray backslash would reach the balancer

    def test_only_poolid_comes_from_the_gates(self):
        dump = {"flags": "", "pools": [pool(1, "rbd"), pool(5, "merging", pg_num=41, target=32), pool(10, "cephfs")]}
        self.load(canned(osd_dump=dump))
        self.cycle()
        a = self.argv()
        self.assertEqual(a[-2:], ["--only-poolid", "1,10"])
        self.assertEqual(a.count("--only-poolid"), 1)

    def test_pause_skips_before_anything_else(self):
        self.set_mode("pause")
        p = self.cycle()
        self.assertEqual(p.returncode, 0)
        self.assertIn("skipped: paused", p.stdout)
        self.assertNotIn("osd dump", self.calls())
        self.assertNotIn("mgr", self.calls())
        self.assertIsNone(self.argv())

    def test_unknown_value_is_pause_with_an_error(self):
        self.set_mode("aply")
        p = self.cycle()
        self.assertEqual(p.returncode, 0)
        self.assertIn("unknown value 'aply'", p.stdout)
        self.assertIn("skipped: paused", p.stdout)
        self.assertIsNone(self.argv())

    def test_not_leader_is_skipped(self):
        self.set_mode("apply")
        self.write(self.hostname, "other.example.org\n")
        p = self.cycle()
        self.assertEqual(p.returncode, 0)
        self.assertIn("skipped: not the leader (active mgr a runs on host1, this is other)", p.stdout)
        self.assertIsNone(self.argv())
        self.assertNotIn("osd dump", self.calls())

    def test_no_active_mgr_is_skipped(self):
        self.load(canned(mgr_stat={"active_name": ""}))
        p = self.cycle()
        self.assertEqual(p.returncode, 0)
        self.assertIn("skipped: no active mgr", p.stdout)

    def test_leader_always_bypasses_the_check(self):
        self.write(self.hostname, "other\n")
        p = self.cycle(JJ_LEADER="always")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("mgr", self.calls())
        self.assertIsNotNone(self.argv())

    def test_host_comes_from_the_file(self):
        self.write(self.hostname, "host1.lan\n")  # the short name counts
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIsNotNone(self.argv())

    def test_unreadable_hostname_file_fails(self):
        p = self.cycle(JJ_HOSTNAME_FILE=self.root + "/missing")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cannot read", p.stdout)
        self.assertIsNone(self.argv())

    def test_closed_gate_does_not_run_the_balancer(self):
        self.set_mode("apply")
        self.load(canned(osd_dump={"flags": "nobackfill", "pools": [pool(1, "rbd")]}))
        p = self.cycle()
        self.assertEqual(p.returncode, 0)
        self.assertIn("skipped: nobackfill is set", p.stdout)
        self.assertIsNone(self.argv())
        self.assertEqual(self.writes(), [])

    def test_invalid_output_applies_nothing(self):
        self.set_mode("apply")
        self.write(self.fake + "/stub_out.txt", UPMAPS + "ceph osd purge 1 --yes-i-really-mean-it\n")
        p = self.cycle()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unexpected balancer output", p.stdout)
        self.assertIn("ceph osd purge 1", p.stdout)
        self.assertEqual(self.writes(), [])

    def test_mode_flips_to_pause_before_apply(self):
        self.set_mode("apply")
        self.write(self.fake + "/actions.json", json.dumps([["%s/%s" % (self.fake, MODE_FILE), "pause"]]))
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [])
        self.assertRegex(p.stdout, r"dry run: 3 upmap commands not applied .*mode changed to pause")

    def test_leader_changes_before_apply(self):
        self.set_mode("apply")
        self.write(self.fake + "/actions.json",
                   json.dumps([[self.fake + "/mgr_meta.json", json.dumps({"hostname": "host2"})]]))
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [])
        self.assertRegex(p.stdout, r"dry run: 3 upmap commands not applied .*not the leader")

    def gates_script(self, *runs):
        """A JJ_GATES stub: the n-th call prints runs[n] (a string of output lines) or exits 1 for None; the last repeats."""
        d = self.root + "/gates"
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        for i, out in enumerate(runs):
            self.write("%s/%d" % (d, i), "" if out is None else out)
            if out is None:
                self.write("%s/%d.fail" % (d, i), "")
        script = self.root + "/gates_stub.sh"
        self.write(script, """#!/bin/bash
d=%s
n=$(cat "$d/n" 2>/dev/null || echo 0)
[ -f "$d/$((n + 1))" ] && echo $((n + 1)) > "$d/n" || true
[ ! -f "$d/$n.fail" ] || exit 1
cat "$d/$n"
""" % d, executable=True)
        return script

    def test_gates_run_again_before_apply_and_agree(self):
        self.set_mode("apply")
        gates = self.gates_script("only-poolid=1,10\nok, x\n", "only-poolid=1,10\nok, x\n")
        p = self.cycle(JJ_GATES=gates)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.writes()), 3)

    def test_gates_closed_before_apply_apply_nothing(self):
        self.set_mode("apply")
        p = self.cycle(JJ_GATES=self.gates_script("ok\n", "skipped: nobackfill is set\n"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [])
        self.assertIn("not applied: gates now say: skipped: nobackfill is set", p.stdout)

    def test_pool_set_changing_before_apply_applies_nothing(self):
        self.set_mode("apply")
        for second in ("only-poolid=1\nok, x\n", "ok\n"):
            p = self.cycle(JJ_GATES=self.gates_script("only-poolid=1,10\nok, x\n", second))
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.writes(), [])
            self.assertIn("pool set changed", p.stdout)
        p = self.cycle(JJ_GATES=self.gates_script("ok\n", "only-poolid=1\nok, x\n"))
        self.assertEqual(self.writes(), [])
        self.assertIn("pool set changed", p.stdout)

    def test_gates_failing_before_apply_fail_the_cycle(self):
        self.set_mode("apply")
        p = self.cycle(JJ_GATES=self.gates_script("ok\n", None))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.writes(), [])
        self.assertIn("cluster gates failed", p.stdout)

    def test_dry_run_does_not_run_the_gates_again(self):
        gates = self.gates_script("ok\n", None)
        p = self.cycle(JJ_GATES=gates)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("dry run: 3 upmap commands not applied", p.stdout)

    def test_mode_read_error_does_nothing(self):
        self.write(self.fake + "/key.error", "")
        p = self.cycle()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cannot read config-key", p.stdout)
        self.assertIsNone(self.argv())
        self.assertEqual(self.writes(), [])

    def test_failing_apply_stops(self):
        self.set_mode("apply")
        self.write(self.fake + "/fail_on", "osd rm-pg-upmap-items 2.1f")
        p = self.cycle()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("failed after 1 of 3: ceph osd rm-pg-upmap-items 2.1f", p.stdout)
        self.assertEqual(len(self.writes()), 2)

    def test_script_failure_shows_the_log_tail(self):
        self.set_mode("apply")
        self.write(self.fake + "/stub_rc", "3")
        p = self.cycle()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("balancer failed (exit 3)", p.stdout)
        self.assertIn("stub log line 2", p.stdout)
        self.assertEqual(self.writes(), [])

    def fake_sleep(self):
        self.write(self.bin + "/sleep", '#!/bin/sh\necho "$@" >> "$FAKE_CEPH_DIR/sleeps.log"\n', executable=True)

    def test_epoch_change_while_gathering_is_retried(self):
        self.set_mode("apply")
        self.fake_sleep()
        self.write(self.fake + "/epoch_failures", "2")
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read(self.fake + "/sleeps.log").split(), ["20", "20"])
        self.assertEqual(p.stdout.count("the osdmap changed while gathering"), 2)
        self.assertEqual(len(self.writes()), 3)
        self.assertNotIn("--unsafe-gather", self.read(self.fake + "/argv.json"))

    def test_epoch_change_gives_up_after_five_attempts(self):
        self.set_mode("apply")
        self.fake_sleep()
        self.write(self.fake + "/epoch_failures", "9")
        p = self.cycle()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.read(self.fake + "/sleeps.log").split(), ["20"] * 4)
        self.assertIn("balancer failed (exit 1)", p.stdout)
        self.assertEqual(self.read(self.fake + "/epoch_failures"), "4")
        self.assertEqual(self.writes(), [])

    def test_other_failures_are_not_retried(self):
        self.set_mode("apply")
        self.fake_sleep()
        self.write(self.fake + "/stub_rc", "3")
        self.cycle()
        self.assertEqual(self.read(self.fake + "/sleeps.log"), "")

    def test_invalid_settings_fail(self):
        for var, value in (("JJ_MAX_MOVE_ATTEMPTS", "x"), ("JJ_LEADER", "maybe")):
            p = self.cycle(**{var: value})
            self.assertNotEqual(p.returncode, 0, var)
            self.assertIn(var, p.stdout)

    def test_prune_keeps_the_newest_runs(self):
        d = self.state + "/runs"
        os.makedirs(d)
        for i in range(1, 204):  # 203 old runs, the cycle adds one: the newest 200 stay
            for ext in ("upmaps", "log", "time"):
                self.write("%s/2020%04dT000000Z.%s" % (d, i, ext), "x")
        self.write(d + "/notes.txt", "keep")
        self.write(d + "/usage.json", "history")  # ADR 0004: kept per host, only timestamp-named runs are pruned
        p = self.cycle()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        stamps = sorted({f.split(".")[0] for f in self.runs() if f[0].isdigit()})
        self.assertEqual(len(stamps), 200)
        self.assertEqual(stamps[0], "20200005T000000Z")
        self.assertEqual(self.read(d + "/20200004T000000Z.log"), "")
        self.assertIn("notes.txt", self.runs())
        self.assertEqual(self.read(d + "/usage.json"), "history")

    @unittest.skipUnless(shutil.which("flock"), "needs flock")
    def test_lock_held_is_skipped(self):
        os.makedirs(self.state + "/runs")
        holder = subprocess.Popen([BASH, "-c", 'exec 9> "%s/runs/.lock"; flock -n 9; echo held; sleep 30' % self.state],
                                  stdout=subprocess.PIPE, universal_newlines=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            p = self.cycle()
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("skipped: another cycle holds the lock", p.stdout)
        self.assertIsNone(self.argv())


class Runner(Base):
    def test_once_passes_the_exit_code_through(self):
        for rc in (0, 3):
            cyc = "%s/cycle%d.sh" % (self.root, rc)
            self.write(cyc, "#!/bin/sh\necho cycle ran\nexit %d\n" % rc, executable=True)
            p = self.run_bash([RUNNER, "--once"], self.env(JJ_CYCLE=cyc))
            self.assertEqual(p.returncode, rc, p.stderr)
            self.assertIn("cycle ran", p.stdout)

    def test_unknown_setting_fails(self):
        for name in ("JJ_MAX_PENDING", "JJ_MAX_PG_MOVES", "JJ_EXTRA_ARGS", "JJ_ALLOW_DEGRADED", "JJ_BALANCE_TIMEOUT", "JJ_KEEP_RUNS", "JJ_HOST"):
            p = self.run_bash([RUNNER, "--once"], self.env(**{name: "1"}))
            self.assertEqual(p.returncode, 1, name)
            self.assertIn(name, p.stdout)

    def test_known_settings_are_accepted(self):
        cyc = self.root + "/cycle.sh"
        self.write(cyc, "#!/bin/sh\necho cycle ran\n", executable=True)
        known = dict(JJ_INTERVAL="60", JJ_MAX_MOVE_ATTEMPTS="5", JJ_STATE_DIR=self.state, JJ_HOSTNAME_FILE="/x", JJ_LEADER="always", JJ_SCRIPT="/x", JJ_GATES="/x",
                     JJ_CYCLE=cyc)
        p = self.run_bash([RUNNER, "--once"], self.env(**known))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_invalid_interval_fails(self):
        p = self.run_bash([RUNNER, "--once"], self.env(JJ_INTERVAL="soon"))
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()

"""The upmap-file reader (--add-upmaps) and the --ignore-state-upmaps revert follow Ceph's item order, on a pg whose
cluster upmap items are 42.1bf-shaped: raw [x, a, b, y], items y->z then x->y, up [y, a, b, z]."""
import json
import logging
import lzma
import os
import tempfile
import unittest

import fixture_cluster as fx
from test_inflight import opt


class AddUpmaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        state = fx.build()
        cls.pgid = next(p for p in state["pg_dump"]["pg_map"]["pg_stats"] if p["pgid"] not in fx.PENDING)["pgid"]
        stat = next(p for p in state["pg_dump"]["pg_map"]["pg_stats"] if p["pgid"] == cls.pgid)
        cls.y, cls.a, cls.b, cls.z = stat["up"]
        free = [o for o in fx.OLD_OSDS if o not in stat["up"]]
        cls.x, cls.w = free[:2]
        state["osd_dump"]["pg_upmap_items"] = [{"pgid": cls.pgid, "mappings": [
            {"from": cls.y, "to": cls.z}, {"from": cls.x, "to": cls.y}]}]
        cls.raw = [cls.x, cls.a, cls.b, cls.y]
        cls.path = os.path.join(cls.tmp.name, "state.xz")
        with lzma.open(cls.path, "wt") as f:
            json.dump(state, f)
        cls.cluster = opt.ClusterState(cls.path, osdsize_method=opt.OSDSizeMethod.CRUSH)
        cls.cluster.preprocess()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def mappings(self, line=None, **kw):
        upmaps = None
        if line is not None:
            upmaps = os.path.join(self.tmp.name, "upmaps.txt")
            with open(upmaps, "w") as f:
                f.write(line + "\n")
        return opt.PGMappings(self.cluster, osdused_method=opt.OSDUsedMethod.DELTA, add_upmaps=upmaps,
                              need_simulation=True, **kw)

    def test_state_is_as_built(self):
        self.assertEqual(self.cluster.upmap_items[self.pgid], {self.y: self.z, self.x: self.y})
        self.assertEqual(self.mappings().get_mapping(self.pgid), [self.y, self.a, self.b, self.z])

    def test_line_sets_the_item_list_on_the_raw_vector(self):
        # the line replaces the pg's items: y->z again, x->w instead of x->y
        pm = self.mappings(f"ceph osd pg-upmap-items {self.pgid} {self.y} {self.z} {self.x} {self.w}")
        self.assertEqual(pm.get_mapping(self.pgid), [self.w, self.a, self.b, self.z])
        self.assertEqual(list(pm.get_pg_upmap(self.pgid).items()), [(self.y, self.z), (self.x, self.w)])

    def test_rm_line_gives_the_raw_vector(self):
        pm = self.mappings(f"ceph osd rm-pg-upmap-items {self.pgid}")
        self.assertEqual(pm.get_mapping(self.pgid), self.raw)
        self.assertEqual(list(pm.get_upmap_items_commands()), [f"ceph osd rm-pg-upmap-items {self.pgid}"])

    def test_ignored_state_upmaps_revert_to_raw_without_a_warning(self):
        with self.assertNoLogs(level=logging.WARNING):
            pm = self.mappings(ignore_cluster_upmaps=True)
        self.assertEqual(pm.get_mapping(self.pgid), self.raw)

    def test_line_after_ignored_state_upmaps(self):
        pm = self.mappings(f"ceph osd pg-upmap-items {self.pgid} {self.y} {self.z} {self.x} {self.w}",
                           ignore_cluster_upmaps=True)
        self.assertEqual(pm.get_mapping(self.pgid), [self.w, self.a, self.b, self.z])


if __name__ == "__main__":
    unittest.main()

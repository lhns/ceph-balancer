"""Merged upmap items must reproduce the planned up vector when ceph applies them in order."""
import importlib.util
import os
import random
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "placementoptimizer", os.path.join(HERE, "..", "..", "placementoptimizer.py"))
po = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(po)


def ceph_apply(raw, items):
    """OSDMap::_apply_upmap: per item, skip if `to` is present, else replace the first `from`."""
    up = list(raw)
    for osd_from, osd_to in items:
        if osd_to in up or osd_from not in up:
            continue
        up[up.index(osd_from)] = osd_to
    return up


def has_cycle(items):
    """upmap items can't express shards swapping osds: a to->from dependency cycle"""
    nxt = {f: t for f, t in items.items()}
    for start in nxt:
        seen, cur = set(), start
        while cur in nxt:
            if cur in seen:
                return True
            seen.add(cur)
            cur = nxt[cur]
    return False


def plan(raw, previous, moves):
    """mimic apply_remap (merge into the pg's remaps) and get_pg_upmap (merge onto cluster items)"""
    remaps = {}
    for osd_from, osd_to in moves:
        po.remaps_merge(remaps, {osd_from: osd_to}, in_place=True)
        if has_cycle(remaps):
            return None
    new = po.remaps_merge(remaps, in_place=True)
    return po.remaps_merge(dict(previous), new) if previous else new


class UpmapOrder(unittest.TestCase):
    def check(self, raw, previous, moves):
        sim = ceph_apply(raw, previous.items())
        for osd_from, osd_to in moves:
            self.assertNotIn(osd_to, sim)
            sim[sim.index(osd_from)] = osd_to
        items = plan(raw, previous, moves)
        if items is None or has_cycle(items):
            return None
        self.assertEqual(ceph_apply(raw, items.items()), sim, (raw, previous, moves, items))
        for osd_from in items:
            self.assertIn(osd_from, raw, "ceph cancels items whose from is not in raw")
        self.assertEqual(list(po.remaps_merge(dict(items)).items()), list(items.items()), "merge is idempotent")
        self.check_unapply(raw, items)
        return items

    def check_unapply(self, raw, items):
        """undoing items that all took effect gives back the raw vector"""
        vector = list(raw)
        for osd_from, osd_to in items.items():
            if osd_to in vector or osd_from not in vector:
                return False
            vector[vector.index(osd_from)] = osd_to
        self.assertEqual(po.upmap_apply(raw, items.items()), vector)
        self.assertEqual(po.upmap_unapply(vector, items.items()), list(raw), (raw, items))
        return True

    def test_pg_42_1bf(self):
        items = self.check([29, 21, 48, 44], {44: 9}, [(29, 44)])
        self.assertEqual(list(items.items()), [(44, 9), (29, 44)])
        self.assertEqual(ceph_apply([29, 21, 48, 44], items.items()), [44, 21, 48, 9])

    def test_unapply_42_1bf(self):
        self.assertEqual(po.upmap_unapply([44, 21, 48, 9], [(44, 9), (29, 44)]), [29, 21, 48, 44])
        # an item whose `to` is gone or whose `from` is present did not take effect: nothing to undo
        self.assertEqual(po.upmap_unapply([1, 2], [(1, 2), (3, 4)]), [1, 2])

    def test_forward_chain_and_move_back(self):
        self.assertEqual(self.check([1, 5], {}, [(1, 2), (2, 3)]), {1: 3})
        self.assertEqual(self.check([1, 5], {}, [(1, 2), (2, 1)]), {})

    def test_random_ec(self):
        rnd = random.Random(42)
        checked = 0
        for _ in range(3000):
            raw = rnd.sample(range(12), rnd.randint(3, 6))
            previous = {}
            for _ in range(rnd.randint(0, 2)):
                osd_from = rnd.choice(raw)
                free = [o for o in range(12) if o not in ceph_apply(raw, previous.items())]
                if osd_from in previous or osd_from not in ceph_apply(raw, previous.items()) or not free:
                    continue
                previous[osd_from] = rnd.choice(free)
            sim = ceph_apply(raw, previous.items())
            moves = []
            for _ in range(rnd.randint(1, 8)):
                osd_from = rnd.choice(sim)
                osd_to = rnd.choice([o for o in range(12) if o not in sim])
                sim[sim.index(osd_from)] = osd_to
                moves.append((osd_from, osd_to))
            checked += self.check(raw, previous, moves) is not None
        self.assertGreater(checked, 2000)


if __name__ == "__main__":
    unittest.main()

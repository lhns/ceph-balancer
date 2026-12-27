"""A synthetic cluster for the gain rules of ADR 0004 (a move must earn its cost), in the format ClusterState.load
reads. One host per OSD, three-way replicated pools on one rule:

  big    36 pgs of 40 GB: a real imbalance, the moves that are worth their cost
  empty  48 pgs of 0 B (an unused pool: its limiting OSD is the fullest, and any move "relieves" it)
  tiny   48 pgs of 1 KiB

12 OSDs of 1.8 TB; `sizes` overrides the size of single OSDs, `classes` their crush class (default all hdd; the
rule takes the whole root, so a class is only a label), `base_used` their used bytes beyond the pg shards, `place(pool, pg index)` fixes the acting set of a pg.
"""
import json
import lzma
import random

OSDS = list(range(12))
SIZE = int(1.8e12)
BIG_PG = 40 * 10 ** 9
TINY_PG = 1024
POOLS = {1: ("big", 36, BIG_PG), 2: ("empty", 48, 0), 3: ("tiny", 48, TINY_PG)}


def host(osd):
    return osd


def build(sizes=None, classes=None, base_used=None, pools=None, weights=None, place=None, backfills=4, seed=3,
          timestamp="2026-12-27T14:00:00"):
    sizes = {o: SIZE for o in OSDS} | (sizes or {})
    classes = {o: "hdd" for o in OSDS} | (classes or {})
    pools = pools or POOLS
    rnd = random.Random(seed)
    weights = weights or {pid: {o: 1.0 for o in OSDS} for pid in pools}

    pg_stats = []
    shard_bytes = {o: 0 for o in OSDS}
    for pid, (name, pg_num, pg_bytes) in pools.items():
        w = weights[pid]
        for i in range(pg_num):
            left, acting = list(OSDS), []
            for _ in range(3):  # weighted sample without replacement
                pick = rnd.choices(left, [w[o] for o in left])[0]
                left.remove(pick)
                acting.append(pick)
            if place and place(pid, i):  # an explicit placement
                acting = place(pid, i)
            for o in acting:
                shard_bytes[o] += pg_bytes
            pg_stats.append({
                "pgid": "%d.%x" % (pid, i), "state": "active+clean", "up": acting, "acting": acting,
                "stat_sum": {"num_objects": pg_bytes // 4096 + (1 if pg_bytes else 0), "num_bytes": pg_bytes,
                             "num_omap_bytes": 0, "num_objects_misplaced": 0, "num_objects_degraded": 0}})

    base_used = {o: int(0.02 * SIZE) for o in OSDS} | (base_used or {})
    used = {o: shard_bytes[o] + base_used[o] for o in OSDS}
    osd_stats = [{"osd": o, "statfs": {"total": sizes[o], "allocated": used[o], "internal_metadata": 0,
                                       "omap_allocated": 0, "available": sizes[o] - used[o]}} for o in OSDS]

    hosts = [{"id": -2 - o, "name": "host%d" % o, "type_id": 1, "type_name": "host", "alg": "straw2",
              "hash": "rjenkins1", "weight": int(sizes[o] / 2 ** 24),
              "items": [{"id": o, "weight": int(sizes[o] / 2 ** 24), "pos": 0}]} for o in OSDS]
    root = {"id": -1, "name": "default", "type_id": 11, "type_name": "root", "alg": "straw2", "hash": "rjenkins1",
            "weight": sum(h["weight"] for h in hosts),
            "items": [{"id": h["id"], "weight": h["weight"], "pos": p} for p, h in enumerate(hosts)]}
    class_names = sorted(set(classes.values()))

    def pool_stats(pid, pg_num, pg_bytes):
        return {"poolid": pid, "stat_sum": {"num_objects": pg_num, "num_object_copies": pg_num * 3,
                                            "num_objects_degraded": 0, "num_objects_misplaced": 0,
                                            "num_omap_bytes": 0, "num_omap_keys": 0, "num_bytes": pg_bytes * pg_num}}

    state = {
        "stateversion": 1, "timestamp": timestamp, "versions": {}, "health_detail": {},
        "osd_dump": {
            "fsid": "00000000-0000-0000-0000-000000000000", "epoch": 1, "full_ratio": 0.97,
            "backfillfull_ratio": 0.955, "nearfull_ratio": 0.9,
            "pools": [{"pool": pid, "pool_name": name, "crush_rule": 0, "pg_num": n, "pg_placement_num": n,
                       "pg_num_target": n, "size": 3, "min_size": 2} for pid, (name, n, _) in pools.items()],
            "erasure_code_profiles": {},
            "osds": [{"osd": o, "weight": 1.0, "up": 1, "in": 1, "state": ["exists", "up"],
                      "cluster_addr": "", "public_addr": ""} for o in OSDS],
            "osd_xinfo": [{"osd": o, "features": 0, "laggy_probability": 0.0} for o in OSDS],
            "pg_upmap_items": [], "pg_upmap": []},
        "pg_dump": {"pg_map": {
            "pool_stats": [pool_stats(pid, n, b) for pid, (_, n, b) in pools.items()],
            "pg_stats": pg_stats, "osd_stats": osd_stats}},
        "osd_df_dump": {"nodes": [{"id": o, "utilization": used[o] / sizes[o] * 100, "status": "up"} for o in OSDS]},
        "osd_df_tree_dump": {"nodes": [{"id": h["id"], "name": h["name"], "children": [i["id"] for i in h["items"]]}
                                       for h in hosts]},
        "df_dump": {"stats_by_class": {c: {"total_bytes": 1, "total_avail_bytes": 1, "total_used_raw_bytes": 1,
                                           "total_used_raw_ratio": 0.5} for c in class_names},
                    "pools": [{"id": pid, "stats": {"stored": b * n, "objects": n, "bytes_used": b * n * 3,
                                                    "max_avail": 1, "percent_used": 0.5, "quota_bytes": 0,
                                                    "quota_objects": 0}} for pid, (_, n, b) in pools.items()]},
        "pool_dump": [{"pool_id": pid, "type": 1, "erasure_code_profile": ""} for pid in pools],
        "crush_dump": {
            "devices": [{"id": o, "name": "osd.%d" % o, "class": classes[o]} for o in OSDS],
            "buckets": [root] + hosts,
            "rules": [{"rule_id": 0, "rule_name": "repl", "steps": [
                {"op": "take", "item": -1, "item_name": "default"},
                {"op": "chooseleaf_firstn", "num": 0, "type": "host"}, {"op": "emit"}]}]},
        "osd_metadata": [{"id": o} for o in OSDS],
        "crush_class_osds": {c: [o for o in OSDS if classes[o] == c] for c in class_names},
    }
    if backfills:
        state["osd_max_backfills"] = {str(o): backfills if isinstance(backfills, int) else backfills[o] for o in OSDS}
    return state


def write(path, **kw):
    with lzma.open(path, "wt") as f:
        json.dump(build(**kw), f)


# the pool-59/osd.17 shape: T is the emptiest OSD (3 pgs of the pool, 20 % full) but small, so one more pg of the pool
# makes it the pool's limiting OSD; two OSDs are well above the others and want to give shards away.
T = 11
LIMIT_POOLS = {1: ("big", 36, BIG_PG)}
LIMIT_SIZES = {T: int(0.6e12)}
LIMIT_BASE = {T: 0} | {o: int(0.02 * SIZE) + 300 * 10 ** 9 for o in (0, 1, 2, 3)}
LIMIT_BACKFILLS = {o: 4 if o == T else 1 for o in OSDS}  # the others' slots fill up, T is then the next best target


def limit_place(pid, i):
    acting = [(3 * i + k) % 11 for k in range(3)]
    return [T] + acting[1:] if i < 3 else acting


def write_limit(path):
    write(path, pools=LIMIT_POOLS, sizes=LIMIT_SIZES, base_used=LIMIT_BASE, place=limit_place, backfills=LIMIT_BACKFILLS)

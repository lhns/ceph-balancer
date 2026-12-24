"""A small synthetic cluster state in the format ClusterState.load reads (lzma JSON), shaped like the 2026-12-23 17:31
incident: a k2m2 EC pool with ~70 GB shards over 9 hosts, one device class, and

  S  osd.0   a 1.8 TB osd at 88 % with two outbound moves pending, so the DELTA estimate credits it at ~80 %
  N  osd.16  a new 16 TB osd at 35 % with four moves pending in, and in the up set of most pgs
  Z  osd.9   receives the second shard of the 42.1bf-shaped pg (PG_1BF)
  four sources sit at 89-90.5 %, the other old osds at 81-85 %; backfillfull_ratio 0.955; osd_max_backfills 4 everywhere.
"""
import json
import lzma
import random

S, N, Z = 0, 16, 9
OLD_OSDS = list(range(16))          # osd 2*h and 2*h+1 sit on host h (0..7), N alone on host 8
SHARD = 70 * 10 ** 9
OBJS = 17500                         # objects per pg (4 MB each)
PG_BYTES = SHARD * 2                 # k=2: the pg's data is two shards
OLD_SIZE, N_SIZE = 1.8e12, 16e12
USED = {0: .88, 1: .84, 2: .905, 3: .90, 4: .895, 5: .89, 6: .85, 7: .84, 8: .85, 9: .81, 10: .84, 11: .845,
        12: .84, 13: .84, 14: .845, 15: .84, N: .35}
PG_1BF = "1.0"                       # acting [S,2,5,N] -> up [N,2,5,Z]: N moves from position 3 to 0, Z is new
# pending moves into N: pg -> (acting, up)
PENDING = {
    PG_1BF: ([S, 2, 5, N], [N, 2, 5, Z]),
    "1.1": ([S, 3, 7, 12], [N, 3, 7, 12]),
    "1.2": ([6, 2, 9, 14], [N, 2, 9, 14]),
    "1.3": ([8, 3, 11, 13], [N, 3, 11, 13]),
}
PENDING_COPIED = 0.3                 # share of a pending shard already copied
PG_COUNT = 64


def host(osd):
    return 8 if osd == N else osd // 2


def placements():
    """pg -> acting list for all pgs, random but valid (four hosts) and reproducible."""
    rnd = random.Random(7)
    pgs = {}
    for i in range(PG_COUNT):
        pgid = "1.%x" % i
        if pgid in PENDING:
            pgs[pgid] = PENDING[pgid][0]
            continue
        hosts = rnd.sample(range(8), 3)
        if rnd.random() < 0.7:
            hosts.append(8)
        else:
            hosts.append(rnd.choice([h for h in range(8) if h not in hosts]))
        rnd.shuffle(hosts)
        pgs[pgid] = [N if h == 8 else 2 * h + rnd.randrange(2) for h in hosts]
    return pgs


def build(with_budget=True, backfillfull_ratio=0.955, tie=False):
    """tie: leave osds with equal USED exactly equally full (otherwise o * 1e-4 keeps every osd distinct)."""
    skew = (lambda o: 0) if tie else (lambda o: o * 1e-4)
    acting = placements()
    up_of = {pgid: PENDING[pgid][1] if pgid in PENDING else acting[pgid] for pgid in acting}

    pg_stats = []
    for pgid, act in acting.items():
        up = up_of[pgid]
        moves = sum(1 for u, a in zip(up, act) if u != a)
        # misplaced object copies: what still has to be copied for the moves
        misplaced = int(moves * OBJS * (1 - PENDING_COPIED))
        pg_stats.append({
            "pgid": pgid, "state": "active+remapped+backfilling" if moves else "active+clean",
            "up": up, "acting": act,
            "stat_sum": {"num_objects": OBJS, "num_bytes": PG_BYTES, "num_omap_bytes": 0,
                         "num_objects_misplaced": misplaced, "num_objects_degraded": 0},
        })

    osds = OLD_OSDS + [N]
    osd_stats = []
    for o in osds:
        size = N_SIZE if o == N else OLD_SIZE
        used = int(size * (USED[o] + skew(o)))  # no two osds equally full: ties let a pg ping-pong
        osd_stats.append({"osd": o, "statfs": {"total": int(size), "allocated": used, "internal_metadata": 0,
                                               "omap_allocated": 0, "available": int(size) - used}})

    hosts = []
    for h in range(9):
        members = [N] if h == 8 else [2 * h, 2 * h + 1]
        hosts.append({"id": -2 - h, "name": "host%d" % h, "type_id": 1, "type_name": "host", "weight": 0,
                      "alg": "straw2", "hash": "rjenkins1",
                      "items": [{"id": o, "weight": int((N_SIZE if o == N else OLD_SIZE) / 2 ** 24), "pos": p}
                                for p, o in enumerate(members)]})
        hosts[-1]["weight"] = sum(i["weight"] for i in hosts[-1]["items"])
    root = {"id": -1, "name": "default", "type_id": 11, "type_name": "root", "weight": sum(h["weight"] for h in hosts),
            "alg": "straw2", "hash": "rjenkins1",
            "items": [{"id": h["id"], "weight": h["weight"], "pos": p} for p, h in enumerate(hosts)]}

    state = {
        "stateversion": 1,
        "timestamp": "2026-12-24T00:00:00",
        "versions": {},
        "health_detail": {},
        "osd_dump": {
            "fsid": "00000000-0000-0000-0000-000000000000", "epoch": 1, "full_ratio": 0.97,
            "backfillfull_ratio": backfillfull_ratio, "nearfull_ratio": 0.9,
            "pools": [{"pool": 1, "pool_name": "ec", "crush_rule": 1, "pg_num": PG_COUNT, "pg_placement_num": PG_COUNT,
                       "pg_num_target": PG_COUNT, "size": 4, "min_size": 3}],
            "erasure_code_profiles": {"k2m2": {"k": "2", "m": "2"}},
            "osds": [{"osd": o, "weight": 1.0, "up": 1, "in": 1, "state": ["exists", "up"],
                      "cluster_addr": "", "public_addr": ""} for o in osds],
            "osd_xinfo": [{"osd": o, "features": 0, "laggy_probability": 0.0} for o in osds],
            "pg_upmap_items": [], "pg_upmap": [],
        },
        "pg_dump": {"pg_map": {
            "pool_stats": [{"poolid": 1, "stat_sum": {"num_objects": OBJS * PG_COUNT, "num_object_copies": OBJS * PG_COUNT * 4,
                                                     "num_objects_degraded": 0, "num_objects_misplaced": 0,
                                                     "num_omap_bytes": 0, "num_omap_keys": 0,
                                                     "num_bytes": PG_BYTES * PG_COUNT}}],
            "pg_stats": pg_stats, "osd_stats": osd_stats}},
        "osd_df_dump": {"nodes": [{"id": o, "utilization": (USED[o] + skew(o)) * 100, "status": "up"} for o in osds]},
        "osd_df_tree_dump": {"nodes": [{"id": h["id"], "name": h["name"], "children": [i["id"] for i in h["items"]]}
                                       for h in hosts]},
        "df_dump": {"stats_by_class": {"hdd": {"total_bytes": 1, "total_avail_bytes": 1, "total_used_raw_bytes": 1,
                                               "total_used_raw_ratio": 0.5}},
                    "pools": [{"id": 1, "stats": {"stored": PG_BYTES * PG_COUNT, "objects": OBJS * PG_COUNT,
                                                  "bytes_used": SHARD * 4 * PG_COUNT, "max_avail": 1,
                                                  "percent_used": 0.5, "quota_bytes": 0, "quota_objects": 0}}]},
        "pool_dump": [{"pool_id": 1, "type": 3, "erasure_code_profile": "k2m2"}],
        "crush_dump": {
            "devices": [{"id": o, "name": "osd.%d" % o, "class": "hdd"} for o in osds],
            "buckets": [root] + hosts,
            "rules": [{"rule_id": 1, "rule_name": "ec", "steps": [
                {"op": "take", "item": -1, "item_name": "default"},
                {"op": "chooseleaf_indep", "num": 0, "type": "host"}, {"op": "emit"}]}],
        },
        "osd_metadata": [{"id": o} for o in osds],
        "crush_class_osds": {"hdd": osds},
    }
    if with_budget:
        state["osd_max_backfills"] = {str(o): 4 for o in osds}
    return state


def write(path, **kw):
    with lzma.open(path, "wt") as f:
        json.dump(build(**kw), f)

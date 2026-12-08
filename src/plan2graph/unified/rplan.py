"""RPLAN (Graph2Plan data.mat) → unified schema u-0.1.  READS data/raw/rplan/Network/data.mat (80,788 plans).

What the source has: per-room rectilinear polygons (rBoundary) on a 256-px grid, room types (rType 0-12),
room adjacency (rEdge: i, j, direction — no door/open distinction), the dwelling outline (boundary) with the front-door
segment flagged. What it lacks: scale, walls/thickness (rooms share boundaries), interior doors, windows, fixtures.
Coordinates stay in pixels (meta.units = "px"); no scale is invented.
RPLAN license: research use only, no redistribution — converted files stay internal.

Usage: python -m plan2graph.unified.rplan [--limit N] [--out DIR]
"""
import argparse, datetime, hashlib, json, os
from collections import Counter, defaultdict

import numpy as np
import scipy.io as sio

from plan2graph.unified import SCHEMA_VERSION
from plan2graph.unified.roles import RPLAN_NAMES, unify

ROOT = os.path.expanduser("~/plan2graph")
SRC = os.path.join(ROOT, "data/raw/rplan/Network/data.mat")
OUT = os.path.join(ROOT, "data/staging/unified/rplan")


def _area(poly):
    x, y = np.asarray(poly, float).T
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def convert(s):
    notes = Counter()
    types = np.atleast_1d(np.asarray(s.rType)).astype(int)
    rb = s.rBoundary
    if isinstance(rb, np.ndarray) and rb.dtype != object and rb.ndim == 2:   # single room: squeezed to (n, 2)
        polys = [rb]
    else:
        polys = list(np.atleast_1d(np.asarray(rb, dtype=object)))
    if len(types) != len(polys):
        notes["type_polygon_count_mismatch"] += 1
    rooms = []
    for i, (t, p) in enumerate(zip(types, polys)):
        p = np.asarray(p, dtype=float)
        if p.ndim == 2 and not np.isfinite(p).all():
            p = p[np.isfinite(p).all(axis=1)]
            notes["room_polygon_nan_points_dropped"] += 1
        if p.ndim != 2 or len(p) < 3:
            notes["room_polygon_invalid"] += 1
            continue
        role, family, conf = unify("rplan", str(int(t)))
        rooms.append({"id": f"r{i}", "role_native": RPLAN_NAMES.get(int(t), str(int(t))), "role": role,
                      "family": family, "polygon": [[int(x), int(y)] for x, y in p], "area_px2": _area(p)})
        if conf != "mapped":
            notes["role_unmapped"] += 1
    ids = {r["id"] for r in rooms}
    edges = []
    for e in np.atleast_2d(np.asarray(s.rEdge)) if np.asarray(s.rEdge).size else []:
        u, v = f"r{int(e[0])}", f"r{int(e[1])}"
        if u in ids and v in ids and u != v:
            edges.append({"from": u, "to": v, "via": "adjacent", "direction_native": int(e[2])})
    b = np.atleast_2d(np.asarray(s.boundary))
    outline = [[int(x), int(y)] for x, y in b[:, :2]]
    openings = []
    door = [i for i in range(len(b)) if int(b[i, 3]) == 1]
    if len(door) == 2:     # 66,292 plans: the two flagged outline points are the door ends (median 12 px)
        p0, p1 = b[door[0], :2].astype(float), b[door[1], :2].astype(float)
        openings.append({"id": "front_door", "type": "entrance", "segment": [[int(v) for v in p0], [int(v) for v in p1]],
                         "position": [float((p0[0] + p1[0]) / 2), float((p0[1] + p1[1]) / 2)],
                         "width_px": float(np.hypot(*(p1 - p0))), "rule": "two_flagged_points"})
    elif len(door) == 1:   # 14,127 plans: one flagged point; neither neighbour gives a consistent length (5-75 px)
        p0 = b[door[0], :2]
        openings.append({"id": "front_door", "type": "entrance", "position": [float(p0[0]), float(p0[1])],
                         "width_px": None, "rule": "single_flagged_point"})
        notes["front_door_point_only"] += 1
    else:
        notes["no_front_door"] += 1
    sig = hashlib.md5("|".join(sorted(f"{r['role_native']}:{r['polygon']}" for r in rooms)).encode()).hexdigest()[:16]
    rec = {
        "schema_version": SCHEMA_VERSION,
        "meta": {"dataset": "RPLAN", "source_id": str(s.name), "country": "CN", "housing_type": "apartment",
                 "label_schema": "rplan-13", "unit": "dwelling", "units": "px", "m_per_px": None,
                 "license": "RPLAN research-only (no redistribution)",
                 "attribution": "RPLAN (Wu et al., ACM TOG 2019); vector form from Graph2Plan data.mat (Hu et al., 2020)",
                 "dup_group": sig},
        "outline": outline,
        "rooms": rooms, "walls": [], "openings": openings, "edges": edges, "fixtures": [],
        "availability": {"room_polygon": "source", "role": "source", "corridor": "absent", "wall_geometry": "absent",
                         "wall_thickness": "absent", "door": "absent", "door_swing": "absent", "entrance": "source",
                         "window": "absent", "scale": "absent", "fixtures": "absent",
                         "edges": "source_adjacency_only", "dedup": "grouped"},
        "provenance": {"converter": "plan2graph.unified.rplan", "schema": SCHEMA_VERSION,
                       "date": datetime.date.today().isoformat(), "source_file": "data/raw/rplan/Network/data.mat",
                       "notes": dict(notes)},
    }
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    data = sio.loadmat(SRC, struct_as_record=False, squeeze_me=True)["data"]
    if a.limit:
        data = data[:a.limit]
    os.makedirs(a.out, exist_ok=True)
    stat, notes, roles, groups, outl = Counter(), Counter(), Counter(), defaultdict(list), defaultdict(list)
    door_px = []
    rows = ["source_id,n_rooms,n_edges,has_front_door,dup_group"]
    for s in data:
        rec = convert(s)
        stat["converted"] += 1
        notes.update(rec["provenance"]["notes"])
        for r in rec["rooms"]:
            roles[r["role"]] += 1
        sid, m = rec["meta"]["source_id"], rec["meta"]
        groups[m["dup_group"]].append(sid)
        outl[hashlib.md5(json.dumps(rec["outline"]).encode()).hexdigest()].append(sid)
        door_px += [o["width_px"] for o in rec["openings"] if o["width_px"]]
        with open(os.path.join(a.out, f"rplan_{sid}.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        rows.append(f"{sid},{len(rec['rooms'])},{len(rec['edges'])},{int(bool(rec['openings']))},{m['dup_group']}")
    with open(os.path.join(a.out, "_manifest.csv"), "w") as fh:
        fh.write("\n".join(rows) + "\n")
    dp = sorted(door_px)
    rep = {"date": datetime.date.today().isoformat(), "plans": stat["converted"],
           "dup_groups_exact_rooms": len(groups), "group_size_hist": dict(sorted(Counter(len(v) for v in groups.values()).items())),
           "distinct_outlines": len(outl),
           "front_door_px": {"p10": dp[len(dp) // 10], "median": dp[len(dp) // 2], "p90": dp[9 * len(dp) // 10]} if dp else None,
           "notes": dict(notes), "roles": dict(roles.most_common())}
    with open(os.path.join(a.out, "_report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

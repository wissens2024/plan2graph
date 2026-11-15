#!/usr/bin/env python3
"""wall_snap_verify — 폴리곤만 바꿨는지, **확정 문의 배선이 어긋나지 않았는지** 본다.

읽기 전용. 전(백업 폴더)과 후(edits)를 같은 자로 재고 다른 것만 찍는다.

검사
 1) 불변식 — 방 수 · 방 id 집합 · 문 수 · 창 수 · 엣지 수 · 역할 집합
 2) 문 배선 — 문 position 에서 **기하로 가장 가까운 방 2개**(nearest-2)가 전/후로
    같은지. `data/link_overrides.json` 의 `doors`(사용자 확정 · 고정 좌표)에
    걸린 문은 ★ 로 표시한다. 폴리곤을 밀면 고정 좌표가 방 경계에서 어긋날 수 있다.
 3) 창 belongs_to — 창 position 에서 가장 가까운 방이 바뀌었는지

사용: wall_snap_verify.py --before <백업폴더> [--plans-file f]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

from shapely.geometry import Point, Polygon

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
LO = os.path.join(ROOT, "data", "link_overrides.json")

INV = ("n_rooms", "n_doors", "n_windows", "n_edges")


def polys(g):
    out = {}
    for rid, r in (g.get("rooms") or {}).items():
        p = r.get("polygon") or []
        if len(p) < 3:
            continue
        try:
            q = Polygon([(float(x), float(y)) for x, y in p])
            if not q.is_valid:
                q = q.buffer(0)
        except Exception:
            continue
        if q.is_empty or q.geom_type != "Polygon":
            continue
        out[str(rid)] = q
    return out


def near2(pt, ps):
    d = sorted(((q.distance(pt), rid) for rid, q in ps.items()))
    return tuple(sorted(r for _, r in d[:2])), (round(d[0][0], 1) if d else None)


def counts(g):
    rooms = g.get("rooms") or {}
    return {"n_rooms": len(rooms),
            "n_doors": len(g.get("doors") or []),
            "n_windows": len(g.get("windows") or []),
            "n_edges": len(g.get("edges") or []),
            "ids": tuple(sorted(map(str, rooms.keys()))),
            "roles": tuple(sorted(str(r.get("role")) for r in rooms.values())),
            "connects": tuple(sorted(
                (str(d.get("id")), tuple(sorted(map(str, d.get("connects") or []))))
                for d in (g.get("doors") or []))),
            "wbelong": tuple(sorted(
                (str(w.get("id")), str(w.get("belongs_to")))
                for w in (g.get("windows") or []))),
            }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True)
    ap.add_argument("--after", default=EDITS)
    ap.add_argument("--plans-file", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    lo = {}
    if os.path.exists(LO):
        lo = json.load(open(LO, encoding="utf-8"))
    pool = sorted(f[:-5] for f in os.listdir(a.before) if f.endswith(".json"))
    if a.plans_file:
        keep = {x.strip() for x in open(a.plans_file, encoding="utf-8") if x.strip()}
        pool = [p for p in pool if p in keep]
    T = collections.Counter()
    inv_bad, door_bad, win_bad, fail = [], [], [], []
    for pid in pool:
        try:
            b = json.load(open(os.path.join(a.before, pid + ".json"), encoding="utf-8"))
            c = json.load(open(os.path.join(a.after, pid + ".json"), encoding="utf-8"))
        except Exception as e:
            fail.append((pid, type(e).__name__, str(e)[:120]))
            continue
        T["도면"] += 1
        cb, cc = counts(b), counts(c)
        for k in INV + ("ids", "roles", "connects", "wbelong"):
            if cb[k] != cc[k]:
                inv_bad.append((pid, k, cb[k] if k in INV else "변경",
                                cc[k] if k in INV else "변경"))
                T["불변식 깨짐:" + k] += 1
        pb, pc = polys(b), polys(c)
        od = {str(d.get("id")) for d in (lo.get(pid, {}).get("doors") or [])}
        for d in (b.get("doors") or []):
            pos = d.get("position")
            if not pos or len(pos) != 2:
                continue
            did = str(d.get("id"))
            pt = Point(float(pos[0]), float(pos[1]))
            n0, d0 = near2(pt, pb)
            n1, d1 = near2(pt, pc)
            T["문" if did not in od else "문★확정"] += 1
            if n0 != n1:
                door_bad.append((pid, did, "★확정" if did in od else "",
                                 "/".join(n0), "/".join(n1), d0, d1))
                T["문 배선 어긋남" + ("★확정" if did in od else "")] += 1
        for w in (b.get("windows") or []):
            pos = w.get("position")
            if not pos or len(pos) != 2:
                continue
            pt = Point(float(pos[0]), float(pos[1]))
            s0 = sorted(((q.distance(pt), rid) for rid, q in pb.items()))
            s1 = sorted(((q.distance(pt), rid) for rid, q in pc.items()))
            if s0 and s1 and s0[0][1] != s1[0][1]:
                win_bad.append((pid, str(w.get("id")), s0[0][1], s1[0][1]))
                T["창 최근접방 바뀜"] += 1
            T["창"] += 1
    for k, v in T.most_common():
        print("%-26s %7d" % (k, v))
    print("\n-- 불변식 위반 %d" % len(inv_bad))
    for t in inv_bad[:40]:
        print("   ", t)
    print("\n-- 문 배선 어긋남 %d (★확정 %d)"
          % (len(door_bad), sum(1 for t in door_bad if t[2])))
    print("   plan_id · door · 확정 · 전 connects(기하) · 후 connects(기하) · 거리전 · 거리후")
    for t in sorted(door_bad, key=lambda x: (x[2] == "", x[0]))[:80]:
        print("   ", " · ".join(map(str, t)))
    print("\n-- 창 최근접방 바뀜 %d" % len(win_bad))
    for t in win_bad[:30]:
        print("   ", t)
    if fail:
        print("\n-- 읽기 실패 %d" % len(fail))
        for t in fail[:10]:
            print("   ", t)
    if a.out:
        json.dump({"counts": dict(T), "inv_bad": inv_bad, "door_bad": door_bad,
                   "win_bad": win_bad, "fail": fail},
                  open(a.out, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()

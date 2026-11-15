#!/usr/bin/env python3
"""fill_notches — **B등급: 진짜 L·T 자인데 변에 난 얕은 홈만 메운다.**

사용자(2026-11-15): *"역할의 영역이 직선이 아닌 부분은 모두 찾아서 직선화를 해야 한다."*
그리고 `APT_FP_1314cee9_17438443_u1` 을 보며 *"L자형 복도 있다 / 복도가 완벽한 L자가
아니라 거실과 직선으로 겹친다"* — **L자는 유지하고 변은 직선**이라는 뜻이다.

`rectify_rooms` 는 bbox 로 **통째** 교체하므로 진짜 L 자에는 못 쓴다. 여기서는
`straighten_lib.find_jogs` 가 찾은 **얕은 턱만** 지운다. 꺾임(깊은 턱)은 그대로 둔다.

깊이 임계값 — 벽 두께 한 장이 근거다(자세한 실측은 `straighten_worklist.py` 머리말):
  축척이 있으면 **250mm**, 없으면 **18px**. 축척 중앙 13.597mm/px 에서 250mm=18.4px 로
  두 자가 같은 24% 를 가리킨다. 사용자가 L 자라고 짚은 도면에서 진짜 홈(10~17px)과
  진짜 꺾임(34px 이상) 사이 빈 구간에 떨어진다.

★ **이웃 겹침 보호가 이 스크립트의 핵심이다.** 전수 실측(2026-11-15 · 표본 2,549장 ·
A등급 후보 3,257방)에서 밝혀진 것: 홈은 **빈 공간이 아니라 이웃 방의 혹**이다.
bbox 교체로 메워지는 면적 중앙 2,437px2 에 대해 **새로 생기는 겹침 중앙 986px2**
(약 0.18 m2) — 메우는 면적의 40% 가 이웃 살이다. 겹침 2px2 이하로 통과하는 것은
**1.3%** 뿐이다. 그래서 턱 하나를 지울 때마다 **그 도면 모든 방과 다시 재서**
새 겹침이 `--max-overlap`(기본 2px2) 를 넘으면 그 턱은 포기한다.

멱등하다: 한 번 더 돌리면 남은 턱은 전부 겹침·면적 보호에 걸리므로 아무것도 안 바뀐다.

출처 도장
  방:   polygon_parsed(없을 때만 — 이미 있으면 덮지 않는다) · shape_source="notch_filled"
        notch_fill = [[깊이, 면적변화, 방향], ...]
  도면: meta.box_fix_at · provenance.polygons="machine_rectify"

읽기 전용(기본). --apply 를 줘야 쓴다.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import shutil
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from scripts.straighten_lib import _slide, find_jogs, ring_of  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
BK = os.path.join(ROOT, "data", "staging", "corrected", "_manual_backup")

THR_PX = 18.0
THR_MM = 250.0


def thr_of(scale):
    return THR_MM / float(scale) if scale else THR_PX


def fill_room(ring, others, thr, max_ov, max_area_pct, max_iter=40):
    """얕은 턱을 하나씩 지운다. 이웃 겹침·면적 보호를 매번 다시 잰다."""
    cur = list(ring)
    q = Polygon(cur)
    a0 = q.area
    cap = max_area_pct / 100.0 * a0
    log = []
    blocked = collections.Counter()
    for _ in range(max_iter):
        js = sorted((d, i) for i, d in find_jogs(cur) if d <= thr + 1e-9)
        if not js:
            break
        hit = False
        for d, i in js:
            cands = []
            for mode in ("fwd", "bwd"):
                r, q2 = _slide(cur, i, mode)
                if r is None or q2 is None:
                    continue
                cands.append((q2.area - q.area, mode, r, q2))
            if not cands:
                blocked["폴리곤이 깨진다"] += 1
                continue
            cands.sort(key=lambda t: -t[0])       # 메우는 쪽을 먼저 본다
            took = False
            for da, mode, r, q2 in cands:
                if abs(q2.area - a0) > cap:
                    blocked["면적이 %.0f%% 넘게 바뀐다" % max_area_pct] += 1
                    continue
                bad = 0.0
                for o in others:
                    try:
                        bad += max(0.0, q2.intersection(o).area - q.intersection(o).area)
                    except Exception:
                        pass
                    if bad > max_ov:
                        break
                if bad > max_ov:
                    blocked["이웃 방과 새로 겹친다"] += 1
                    continue
                cur, q = r, q2
                log.append([round(d, 1), round(da, 1), mode, round(bad, 2)])
                took = hit = True
                break
            if took:
                break
        if not hit:
            break
    return (cur if log else None), q, log, blocked


def run(pid, thr_px, thr_mm, max_ov, max_area_pct, apply_, bk, T, verbose=False):
    p = os.path.join(EDITS, pid + ".json")
    g = json.load(open(p, encoding="utf-8"))
    rooms = g.get("rooms") or {}
    sc = g.get("scale_mm_per_px")
    try:
        sc = float(sc) if sc else None
    except Exception:
        sc = None
    thr = thr_mm / sc if sc else thr_px
    rings = {}
    polys = {}
    for rid, r in rooms.items():
        ring = ring_of(r.get("polygon") or [])
        if ring is None:
            continue
        rings[str(rid)] = ring
        polys[str(rid)] = Polygon(ring)
    # 얕은 턱이 많은 방부터 — 가장 확실한 것이 먼저 자리를 잡게 한다
    order = sorted(rings, key=lambda k: -sum(
        1 for _, d in find_jogs(rings[k]) if d <= thr + 1e-9))
    changed = {}
    for rid in order:
        n_sh = sum(1 for _, d in find_jogs(rings[rid]) if d <= thr + 1e-9)
        if not n_sh:
            continue
        T["얕은턱 있는 방"] += 1
        others = [polys[o] for o in polys if o != rid]
        new, q, log, blocked = fill_room(rings[rid], others, thr, max_ov, max_area_pct)
        for k, v in blocked.items():
            T["  막힘:" + k] += v
        if not new:
            T["한 턱도 못 지운 방"] += 1
            continue
        rings[rid] = new
        polys[rid] = q
        changed[rid] = (new, q, log)
        T["턱 지운 방"] += 1
        T["지운 턱"] += len(log)
        if verbose:
            print("   %-10s(%-3s) 턱 %d개 지움 %s"
                  % (rooms[rid].get("role"), rid, len(log), log[:4]))
    if not changed:
        return
    T["도면"] += 1
    if not apply_:
        return
    os.makedirs(bk, exist_ok=True)
    shutil.copy(p, os.path.join(bk, pid + ".json"))
    for rid, (new, q, log) in changed.items():
        k = rid if rid in rooms else (int(rid) if rid.isdigit() else rid)
        r = rooms[k]
        if "polygon_parsed" not in r:          # 이미 있으면 덮지 않는다(원본 보존)
            r["polygon_parsed"] = r["polygon"]
        r["polygon"] = [[round(x, 1), round(y, 1)] for x, y in new]
        b = q.bounds
        r["bbox_px"] = [round(b[0], 1), round(b[1], 1),
                        round(b[2] - b[0], 1), round(b[3] - b[1], 1)]
        r["area_px"] = round(q.area, 1)
        c = q.centroid
        r["centroid"] = [round(c.x, 1), round(c.y, 1)]
        if sc:
            r["area_m2"] = round(q.area * (sc / 1000.0) ** 2, 2)
        if "perimeter_px" in r:
            r["perimeter_px"] = round(q.length, 1)
        r["shape_source"] = "notch_filled"
        r["notch_fill"] = log
    g.setdefault("meta", {})["box_fix_at"] = (
        datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    g.setdefault("provenance", {})["polygons"] = "machine_rectify"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", nargs="*", default=[])
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--shard", default=None)
    ap.add_argument("--thr-px", type=float, default=THR_PX)
    ap.add_argument("--thr-mm", type=float, default=THR_MM)
    ap.add_argument("--max-overlap", type=float, default=2.0)
    ap.add_argument("--max-area-pct", type=float, default=8.0)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--stats-json", default=None)
    a = ap.parse_args()

    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    pool = a.plans or sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))
    pool = [p for p in pool if p not in ex][::a.every]
    if a.shard:
        si, sn = (int(x) for x in a.shard.split("/"))
        pool = [q for k, q in enumerate(pool) if k % sn == si]
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_notch")
    T = collections.Counter()
    fail = []
    for pid in pool:
        try:
            run(pid, a.thr_px, a.thr_mm, a.max_overlap, a.max_area_pct,
                a.apply, bk, T, verbose=bool(a.plans))
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
    print("대상 도면 %d" % len(pool))
    for k, v in T.most_common():
        print("   %-34s %7d" % (k, v))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    if a.stats_json:
        json.dump({k: v for k, v in T.items()} | {"pool": len(pool), "failed": fail,
                                                  "backup": bk if a.apply else None},
                  open(a.stats_json, "w", encoding="utf-8"), ensure_ascii=False)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

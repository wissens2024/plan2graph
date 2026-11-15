#!/usr/bin/env python3
"""wall_snap — 도면 단위로 **벽 선**을 세우고 방 폴리곤을 그 선 위로 민다.

사용자(2026-11-15): *"직선화와 직선의 아래위 조정을 통해 내외벽의 경계에 맞게
역할박스를 제대로 밀어 넣는 것이 좋다. 창틀과 문틀은 그냥 직선이 나을 수도 있다.
우리가 그렇게 정교하게 채우는 것보다 좌표의 위치만 정확하게 잡으면 학습데이터로
충분한 역할을 할 것이다. 너 무리해서 선을 긋지 말자."*

왜 방 하나씩 펴면 안 되는가(§8.17.8) — **홈은 빈 공간이 아니라 이웃 방의 혹**이다.
X 의 홈을 메우면 Y 의 혹과 겹쳐서 bbox 교체가 98.7% 막혔다. 여기서는 선을
**도면 단위로** 먼저 세운다. X 의 홈면과 Y 의 혹면은 같은 좌표라 같은 클러스터가
되고, 그 클러스터를 버리면 두 방이 **같은 선으로 동시에** 이동한다. 그래서 이번에는
겹침이 늘지 않고 **줄었다**(전수 −356만 px²).

절차
  1. 도면의 모든 방 폴리곤 변에서 수직선(x=c)·수평선(y=c) 후보를 모은다.
  2. 좌표를 --clus-mm 로 묶는다(연쇄 방지 폭 상한 2배). 대표좌표 = 연장 가중 중앙값.
  3. 방마다 **강한 선**을 고른다 = 연장 상위 2개(붕괴 방지) + share >= --min-share.
  4. 약한 좌표를 **자기 방의 강한 선**으로만 민다(이웃 방 선으로는 절대 안 민다).
  5. 중복점·동일선상 점을 지우고 유효한 단일 폴리곤이 될 때만 받는다.

임계값과 근거 (전수 실측은 docs/DATA.md §8.19)
  --clus-mm 50     한 벽의 두 면(내벽 150 · 외벽 250mm)이 한 선으로 합쳐지면 안 된다.
  --min-share .20  **그 면의 20% 이상을 차지하는 선은 창호 자리가 아니라 벽이다.**
                   이것이 '밀지 않을 것'을 고르는 자다. 0.25~0.30 사이에 절벽이 있다
                   (표본 1,530장 구멍>3m² : .20/.25 에서 +0.4pp, .30 에서 +2.1pp).
  --push-mm 300    약한 선을 미는 최대 거리. 벽 한 장(250mm)은 넘고 사용자가 승인한
                   `APT_FP_1314cee9_17438443_u1` 의 진짜 꺾임(353mm 이상)에는 못 닿는다.
  --long-push-mm 600 / --long-share .12
                   그 면의 12% 미만만 차지하는 선은 깊어도 요철이다 — 600mm 까지 민다.
                   기둥·덕트 자리 홈이 여기 걸린다. 끄려면 --long-push-mm 0.

⚠ 정직하게 적자 — **깊이(미는 거리)가 여전히 주된 자다.** share 는 '밀지 않을 것'을
지키는 쪽으로만 효과가 크고(0.55→0.20 으로 낮추자 구멍 악화가 +1.6pp → +0.2pp 로
줄었다), '밀 것'을 고르는 쪽에서는 대부분의 방이 축마다 선이 2개뿐이라 거의 inert 하다.

불변식 (하나라도 깨지면 그 도면은 적용하지 않는다)
  · 방 수 · 방 id 집합 그대로 (합치기·나누기·재부여 없음)
  · 문 · 창 · 엣지 · 역할 레코드는 **읽지도 쓰지도 않는다**
  · 도면 겹침 합계가 늘지 않는다 — 늘면 기여가 큰 방부터 되돌린다(--max-revert)
  · 방 면적 변화 --max-area-pct 이내

출처 도장
  방:   polygon_parsed(없을 때만 — 이미 있으면 덮지 않는다) · shape_source="wall_snap"
        wall_snap_push = [민거리 최대, 중앙]
  도면: provenance.polygons="wall_snap" · meta.wall_snap_at

검증: scripts/wall_snap_verify.py --before <백업폴더>
눈으로: scripts/_wall_snap_eye.py PLAN --crop   (파랑=전 · 빨강=후)

읽기 전용(기본). --apply 를 줘야 쓴다. 거의 멱등하다(전수 2패스에서 잔여 1.9%).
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
from scripts.straighten_lib import _clean, ring_of  # noqa: E402
from scripts.wall_lines import nearest, plan_lines, shares_of, strong_of  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
BK = os.path.join(ROOT, "data", "staging", "corrected", "_manual_backup")

CLUS_MM, CLUS_PX = 50.0, 4.0
PUSH_MM, PUSH_PX = 300.0, 22.0
LONG_MM, LONG_PX, LONG_SHARE = 600.0, 44.0, 0.12
MIN_SHARE = 0.20


def pair_overlap(polys):
    """(총겹침, {방: 그 방이 낀 겹침})"""
    ks = list(polys)
    tot = 0.0
    att = collections.Counter()
    for i in range(len(ks)):
        for j in range(i + 1, len(ks)):
            try:
                o = polys[ks[i]].intersection(polys[ks[j]]).area
            except Exception:
                continue
            if o > 0:
                tot += o
                att[ks[i]] += o
                att[ks[j]] += o
    return tot, att


def snap_one(ring, d_ax, strong, clus_tol, push, sh=None,
             long_push=0.0, long_share=0.0):
    """약한 좌표를 자기 방 강한 선으로 민다. ((새 ring, poly, 민거리), None) 또는 (None, 사유)

    sh/long_push/long_share — **extent share 가 아주 작은 선**(그 면의 long_share 미만)은
    push 대신 long_push 까지 밀 수 있다. 깊어도 그 면의 한 줌만 차지하면 꺾임이 아니라
    요철이라는 판정이다. 사용자가 말한 'extent share' 가 실제로 쓰이는 유일한 자리다.
    """
    rv, rh = sorted(strong["V"]), sorted(strong["H"])
    if not rv or not rh:
        return None, "강한 선 없음"
    mv, moved, nlong = {}, [], 0
    for ax, vals, rp in (("V", sorted({p[0] for p in ring}), rv),
                         ("H", sorted({p[1] for p in ring}), rh)):
        own_keys = list(d_ax[ax].keys())
        m = {}
        for v in vals:
            own = nearest(own_keys, v)
            if own is not None and own in strong[ax] and abs(own - v) <= clus_tol:
                m[v] = own                       # 이미 강한 선 — 대표좌표로 정렬만
            else:
                lim = push
                if sh and long_push > push and own is not None:
                    if sh[ax].get(own, 1.0) < long_share:
                        lim = long_push
                t = nearest(rp, v)
                if t is not None and abs(t - v) <= lim:
                    m[v] = t
                    if abs(t - v) > push:
                        nlong += 1
                else:
                    m[v] = v
            if abs(m[v] - v) > 1e-6:
                moved.append(abs(m[v] - v))
        mv[ax] = m
    cand = [(mv["V"][p[0]], mv["H"][p[1]]) for p in ring]
    r2, q2 = _clean(cand)
    if r2 is None:
        return None, "폴리곤이 깨진다"
    return (r2, q2, moved, nlong), None


def plan_snap(g, clus_mm, clus_px, push_mm, push_px, min_share,
              max_area_pct, max_ov_gain, max_revert,
              long_push_mm=0.0, long_push_px=0.0, long_share=0.0):
    """(변경 dict, 리포트) — 쓰기는 하지 않는다."""
    rooms = g.get("rooms") or {}
    sc = g.get("scale_mm_per_px")
    try:
        sc = float(sc) if sc else None
    except Exception:
        sc = None
    ct = clus_mm / sc if sc else clus_px
    pu = push_mm / sc if sc else push_px
    lpu = (long_push_mm / sc if sc else long_push_px) if long_push_mm else 0.0
    rings, bad = {}, 0
    for rid, r in rooms.items():
        rr = ring_of(r.get("polygon") or [])
        if rr is None:
            bad += 1
            continue
        rings[str(rid)] = rr
    rep = {"n_rooms": len(rooms), "n_ring": len(rings), "unringable": bad,
           "scale": sc, "ct": round(ct, 2), "pu": round(pu, 2),
           "blocked": collections.Counter(), "reverted": [], "pushes": [],
           "v0": 0, "v1": 0, "nlong": 0}
    if len(rings) < 2:
        rep["skip"] = "방 2개 미만"
        return {}, rep
    lines, reps, per = plan_lines(rings, ct)
    old = {k: Polygon(v) for k, v in rings.items()}
    cand = {}
    for rid, ring in rings.items():
        st = strong_of(ring, per[rid], min_share)
        sh = shares_of(ring, per[rid]) if lpu else None
        res, why = snap_one(ring, per[rid], st, ct, pu, sh, lpu, long_share)
        if res is None:
            rep["blocked"][why] += 1
            continue
        r2, q2, moved, nlong = res
        if r2 == ring:
            continue
        da = abs(q2.area - old[rid].area) / max(old[rid].area, 1e-9) * 100.0
        if da > max_area_pct:
            rep["blocked"]["면적이 %.0f%% 넘게 바뀐다" % max_area_pct] += 1
            continue
        cand[rid] = (r2, q2, moved, len(ring), nlong)
    if not cand:
        return {}, rep
    ov0, att0 = pair_overlap(old)
    for _ in range(max_revert):
        cur = dict(old)
        for rid, t in cand.items():
            cur[rid] = t[1]
        ov1, att1 = pair_overlap(cur)
        if ov1 <= ov0 + max_ov_gain or not cand:
            break
        gain = {rid: att1.get(rid, 0.0) - att0.get(rid, 0.0) for rid in cand}
        worst = max(gain, key=lambda k: gain[k])
        if gain[worst] <= 0:                       # 더 되돌려도 안 줄어든다
            break
        rep["reverted"].append([worst, round(gain[worst], 0)])
        del cand[worst]
    cur = dict(old)
    for rid, t in cand.items():
        cur[rid] = t[1]
    ov1, _ = pair_overlap(cur)
    if cand and ov1 > ov0 + max_ov_gain:
        rep["skip"] = "겹침이 줄지 않는다"
        rep["ov0"], rep["ov1"] = ov0, ov1
        return {}, rep
    rep["ov0"], rep["ov1"] = ov0, ov1
    for rid, t in cand.items():
        rep["pushes"] += t[2]
        rep["v0"] += t[3]
        rep["v1"] += len(t[0])
        rep["nlong"] += t[4]
    return cand, rep


def write(pid, g, cand, sc, stamp, bk):
    p = os.path.join(EDITS, pid + ".json")
    os.makedirs(bk, exist_ok=True)
    shutil.copy(p, os.path.join(bk, pid + ".json"))
    rooms = g["rooms"]
    for rid, (r2, q2, moved, _n0, _nl) in cand.items():
        k = rid if rid in rooms else (int(rid) if rid.isdigit() else rid)
        r = rooms[k]
        if "polygon_parsed" not in r:
            r["polygon_parsed"] = r["polygon"]
        r["polygon"] = [[round(x, 1), round(y, 1)] for x, y in r2]
        b = q2.bounds
        r["bbox_px"] = [round(b[0], 1), round(b[1], 1),
                        round(b[2] - b[0], 1), round(b[3] - b[1], 1)]
        r["area_px"] = round(q2.area, 1)
        c = q2.centroid
        r["centroid"] = [round(c.x, 1), round(c.y, 1)]
        if sc:
            r["area_m2"] = round(q2.area * (sc / 1000.0) ** 2, 2)
        if "perimeter_px" in r:
            r["perimeter_px"] = round(q2.length, 1)
        r["shape_source"] = "wall_snap"
        r["wall_snap_push"] = [round(max(moved or [0]), 1),
                               round(statistics.median(moved or [0]), 1)]
    g.setdefault("meta", {})["wall_snap_at"] = stamp
    g.setdefault("provenance", {})["polygons"] = "wall_snap"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", nargs="*", default=[])
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--shard", default=None)
    ap.add_argument("--clus-mm", type=float, default=CLUS_MM)
    ap.add_argument("--clus-px", type=float, default=CLUS_PX)
    ap.add_argument("--push-mm", type=float, default=PUSH_MM)
    ap.add_argument("--push-px", type=float, default=PUSH_PX)
    ap.add_argument("--min-share", type=float, default=MIN_SHARE)
    ap.add_argument("--long-push-mm", type=float, default=LONG_MM,
                    help="share 가 --long-share 미만인 선만 이 거리까지 민다(0=끔)")
    ap.add_argument("--long-push-px", type=float, default=LONG_PX)
    ap.add_argument("--long-share", type=float, default=LONG_SHARE)
    ap.add_argument("--max-area-pct", type=float, default=12.0)
    ap.add_argument("--max-ov-gain", type=float, default=2.0,
                    help="도면 겹침 합계 증가 허용(px2)")
    ap.add_argument("--max-revert", type=int, default=12)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--only-file", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--stats-json", default=None)
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()

    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {x.strip() for x in open(a.exclude_file, encoding="utf-8") if x.strip()}
    if a.only_file:
        pool = [x.strip() for x in open(a.only_file, encoding="utf-8") if x.strip()]
    else:
        pool = a.plans or sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))
    pool = [p for p in pool if p not in ex][::a.every]
    if a.shard:
        si, sn = (int(x) for x in a.shard.split("/"))
        pool = [q for k, q in enumerate(pool) if k % sn == si]
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_wallsnap")
    T = collections.Counter()
    skipped, fail, pushes = [], [], []
    v0 = v1 = 0
    ovd = 0.0
    for pid in pool:
        try:
            p = os.path.join(EDITS, pid + ".json")
            g = json.load(open(p, encoding="utf-8"))
            keys0 = set(map(str, (g.get("rooms") or {}).keys()))
            sc = g.get("scale_mm_per_px")
            try:
                sc = float(sc) if sc else None
            except Exception:
                sc = None
            cand, rep = plan_snap(g, a.clus_mm, a.clus_px, a.push_mm, a.push_px,
                                  a.min_share, a.max_area_pct, a.max_ov_gain,
                                  a.max_revert, a.long_push_mm, a.long_push_px,
                                  a.long_share)
            for k, n in rep["blocked"].items():
                T["  막힘:" + k] += n
            T["되돌린 방"] += len(rep["reverted"])
            if rep.get("skip"):
                if rep["skip"] != "방 2개 미만":
                    skipped.append((pid, rep["skip"]))
                T["건너뛴 도면:" + rep["skip"]] += 1
                continue
            if not cand:
                continue
            if set(map(str, (g.get("rooms") or {}).keys())) != keys0:
                skipped.append((pid, "방 id 집합이 바뀐다"))
                T["건너뛴 도면:방 id"] += 1
                continue
            T["바뀐 도면"] += 1
            T["바뀐 방"] += len(cand)
            T["share로 길게 민 좌표"] += rep["nlong"]
            pushes += rep["pushes"]
            v0 += rep["v0"]
            v1 += rep["v1"]
            ovd += rep["ov1"] - rep["ov0"]
            if a.v:
                print(" %s 방 %d개 (겹침 %.0f->%.0f · 되돌림 %d)"
                      % (pid, len(cand), rep.get("ov0", 0), rep.get("ov1", 0),
                         len(rep["reverted"])))
            if a.apply:
                write(pid, g, cand, sc, stamp, bk)
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
    print("대상 도면 %d" % len(pool))
    for k, n in T.most_common():
        print("   %-44s %8d" % (k, n))
    print("   바뀐 방 꼭짓점 %d -> %d (%+.1f%%)"
          % (v0, v1, (v1 - v0) / max(v0, 1) * 100))
    print("   바뀐 도면 겹침 합계 변화 %+.0f px2" % ovd)
    if pushes:
        pushes.sort()
        print("   민 거리 px n=%d med=%.2f p90=%.2f p99=%.2f max=%.2f"
              % (len(pushes), pushes[len(pushes) // 2], pushes[int(len(pushes) * .9)],
                 pushes[int(len(pushes) * .99)], pushes[-1]))
    print("   건너뛴 도면 %d · 실패 %d" % (len(skipped), len(fail)))
    for t in skipped[:10]:
        print("      skip %s %s" % t)
    for t in fail[:10]:
        print("      fail %s %s %s" % t)
    if a.stats_json:
        json.dump({"counts": dict(T), "pool": len(pool), "v0": v0, "v1": v1,
                   "ov_delta": ovd, "skipped": skipped, "failed": fail,
                   "push_med": pushes[len(pushes) // 2] if pushes else None,
                   "backup": bk if a.apply else None},
                  open(a.stats_json, "w", encoding="utf-8"), ensure_ascii=False)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

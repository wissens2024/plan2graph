#!/usr/bin/env python3
"""straighten_worklist — **직선이 아닌 역할 영역을 전수로 찾아 등급을 매긴다.**

사용자(2026-11-15): *"아직도 직선이 아니다. 역할의 영역이 직선이 아닌 부분은 모두
찾아서 직선화를 해야 한다. worklist로 작업 범위에 포함시켜서."*

남은 것은 **사선이 아니라 축정렬된 홈(notch)** 이다. 2026-11-14 전수 적용에서 돈 것은
`snap_axis --tol 6`(+drop_collinear) -> `rebuild_links` -> `snap_doors` 뿐이고
`rectify_rooms` 는 전수로 돈 적이 없다. 사선변(dx>0.5 이고 dy>0.5)과 1~5px 군더더기
변은 `drop_collinear` 가 이미 걷었다.

등급
  A  직사각형이어야 하는데 홈만 있다      -> bbox 교체 (`rectify_rooms`)
     판정: bbox 채움 >= --min-fill(0.88)  — `rectify_rooms` 와 같은 바
  B  진짜 L·T 자인데 변에 얕은 홈이 있다  -> **그 홈만 메운다** (`fill_notches`)
     판정: 채움 < min-fill 이고, 임계값 이하 깊이의 홈이 하나 이상
  C  실제 모양이다                      -> 손대지 않는다(사유를 적는다)

홈 깊이 임계값 — **벽 두께 한 장**이 근거다
  홈은 마스크가 창호·문 기호나 벽 기둥을 **피해 돌면서** 생긴다. 그러니 깊이는
  최대 벽 한 장이다. 한국 아파트 내벽 150mm · 세대간벽·외벽 200~250mm.
  전수 실측(표본 85,128방 · 홈 57,696개 · 2026-11-15):
    축척 있는 도면의 홈 깊이  <=150mm 13.9% · <=200mm 20.9% · **<=250mm 24.1%**
    px 로는                 <=14px 17.9% · **<=18px 24.0%** · <=25px 30.5%
    scale_mm_per_px 중앙 13.597 -> 250mm = 18.4px. 두 자가 같은 24% 를 가리킨다.
  그래서 **축척이 있으면 250mm · 없으면 18px**. 축척이 있는 도면은 16% 뿐이라
  px 가 주된 자이고, 축척 분산(p10 8.6 ~ p90 17.2 mm/px) 이 이 자의 가장 큰 약점이다.
  대조(사용자가 L자라고 짚은 도면 `APT_FP_1314cee9_17438443_u1`, 축척 10.4mm/px):
    진짜 홈   10.4 · 11.7 · 15.5 · 15.9 · 16.2 · 16.3 · 16.4 · 16.8px (108~175mm)
    진짜 꺾임 33.9 · 57.8 · 58.3 · 61.9 · 63.8 · 96.4 · 172.1px (353mm 이상)
  18px 가 그 사이 빈 구간에 떨어진다. L 자는 유지되고 변만 직선이 된다.

읽기 전용. 아무것도 쓰지 않는다(worklist JSON 만 쓴다).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from scripts.straighten_lib import find_jogs, ring_of  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")

THR_PX = 18.0
THR_MM = 250.0


def thr_of(scale):
    """이 도면에서 '얕은 홈' 의 깊이 상한(px)."""
    if scale:
        return THR_MM / float(scale)
    return THR_PX


def grade_room(ring, scale, min_fill):
    q = Polygon(ring)
    b = q.bounds
    ba = (b[2] - b[0]) * (b[3] - b[1])
    fill = q.area / ba if ba > 0 else 1.0
    js = [d for _, d in find_jogs(ring)]
    t = thr_of(scale)
    shallow = sorted(d for d in js if d <= t)
    deep = sorted(d for d in js if d > t)
    if fill >= min_fill:
        g = "A"
        # A1 = bbox 채움 >= min-fill -> 직사각형이어야 하는 방. bbox 교체(rectify_rooms).
        why = "A1 채움>=%.2f(직사각형이어야 한다 · bbox 교체)" % min_fill
    elif shallow:
        g = "B"
        # B1 = 진짜 꺾임이 있는 방인데 변에 얕은 홈이 섞였다 -> 그 홈만 메운다(fill_notches).
        #      깊은 홈(n_deep)은 그대로 둔다. bbox 교체 금지.
        why = "B1 진짜 꺾임+얕은 홈(그 홈만 메움 · bbox 교체 금지)"
    else:
        g = "C"
        # C 는 94,903행이라 산문을 다 적으면 파일이 50MB 를 넘는다(git 에 못 올린다).
        # 사유는 코드로 적고 근거 숫자는 열(bbox_fill·n_deep·jog_max·thr_px)에 둔다.
        # 코드의 뜻: C1 = 축정렬 홈이 아예 없다 -> 실제 L·T·ㄷ 모양이다.
        #            C2 = 홈이 전부 임계 초과 -> 실제 꺾임이다. 메우면 방이 벽을 먹는다.
        why = "C1 축정렬 홈 없음(실제 꺾임 모양)" if not js else               "C2 홈 전부 깊이>임계(실제 꺾임 · 메우면 벽을 먹는다)"
    return g, fill, js, shallow, deep, why


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "worklist_straighten.json"))
    ap.add_argument("--min-fill", type=float, default=0.88)
    ap.add_argument("--every", type=int, default=1, help="N 장마다 하나(표본)")
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--label", default="측정")
    a = ap.parse_args()

    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    pool = sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))[::a.every]

    rows = []
    T = collections.Counter()
    fills = collections.defaultdict(list)
    fail = []
    for pid in pool:
        try:
            g = json.load(open(os.path.join(EDITS, pid + ".json"), encoding="utf-8"))
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:120]))
            continue
        sc = g.get("scale_mm_per_px")
        try:
            sc = float(sc) if sc else None
        except Exception:
            sc = None
        prot = pid in ex
        for rid, r in (g.get("rooms") or {}).items():
            ring = ring_of(r.get("polygon") or [])
            if ring is None:
                T["폴리곤 없음·깨짐"] += 1
                continue
            gr, fill, js, shallow, deep, why = grade_room(ring, sc, a.min_fill)
            T["방"] += 1
            fills[(r.get("role") or "")].append(fill)
            if gr == "A" and not js and fill >= 0.999:
                T["A(이미 직사각형)"] += 1       # 손댈 것이 없다 — worklist 에 안 넣는다
                continue
            if prot:
                gr2 = "보류"
                why = "승인(gold)·보호 도면 — 손대지 않는다. 원래 등급 %s. %s" % (gr, why)
            else:
                gr2 = gr
            T["등급 " + gr2] += 1
            rows.append({
                "plan_id": pid, "room": str(rid), "role": r.get("role"),
                "n_vtx": len(ring), "n_jog": len(js),
                "jog_max": round(max(js), 1) if js else 0.0,
                "jog_med": round(statistics.median(js), 1) if js else 0.0,
                "jog_min": round(min(js), 1) if js else 0.0,
                "n_shallow": len(shallow), "n_deep": len(deep),
                "thr_px": round(thr_of(sc), 1), "bbox_fill": round(fill, 3),
                "area_m2": r.get("area_m2"), "grade": gr2, "why": why,
            })
    print("## %s · 도면 %d · 방 %d" % (a.label, len(pool), T["방"]))
    for k, v in T.most_common():
        if k == "방":
            continue
        print("   %-18s %7d  (%.1f%% of 방)" % (k, v, 100 * v / max(T["방"], 1)))
    print("   실패 %d건" % len(fail))
    gc = collections.Counter(x["grade"] for x in rows)
    print("   worklist %d행 — " % len(rows)
          + " · ".join("%s %d" % kv for kv in sorted(gc.items())))
    for gr in ("A", "B", "C"):
        s = [x for x in rows if x["grade"] == gr]
        if s:
            print("   %s: 채움 중앙 %.2f · 홈 중앙 %d · 얕은홈 합 %d"
                  % (gr, statistics.median([x["bbox_fill"] for x in s]),
                     statistics.median([x["n_jog"] for x in s]),
                     sum(x["n_shallow"] for x in s)))
    print("   역할별 bbox 채움 중앙값")
    for k, v in sorted(fills.items(), key=lambda kv: -len(kv[1]))[:14]:
        print("      %-10s n=%6d 중앙 %.2f · <0.70 %4.1f%%"
              % (k, len(v), statistics.median(v),
                 100 * sum(1 for x in v if x < 0.70) / len(v)))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    print("   -> %s" % a.out)


if __name__ == "__main__":
    main()

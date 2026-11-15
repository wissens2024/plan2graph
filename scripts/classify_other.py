#!/usr/bin/env python3
"""classify_other — **기타(其他) 를 조정자 확정 규칙으로 가른다.** (옛 `split_other.py` 대체)

사용자 판정 4건이 규칙의 전부다(2026-11-15):
  `00054188_u2` 기타44 1.6m2 발코니 인접 -> 대피공간 (**"라벨링 있었음"**)
  `00054188_u1` 기타79 1.4m2 드레스룸 인접 -> 대피공간
  `0055ba97_u1` 기타18 2.4m2 현관 인접   -> 펜트리 ("현관에 있고 문도 있다")
  `004564d9_u1` 기타4  3.2m2 욕실만 인접  -> 삭제 (방 16->15)
같은 시트 `0055ba97_u1` 의 드레스룸 인접 3.8m2 는 펜트리 — **같은 이웃이라도 면적이 축**이다.

⚠⚠ **대피공간은 추론하지 않는다.** 사용자 정정(2026-11-15):
*"대피공간은 라벨이 있다. 나도 대피공간이란 바닥 글씨가 없으면 실외기나 발코니다."*
즉 대피공간은 도면 **바닥에 인쇄된 글자**로 판정되는 것이고 면적·이웃 같은 기하
신호로는 못 가린다. 기하에서 외삽했던 3,131건은 전부 **보류**(규칙 7)로 빼고
bbox·PNG 경로를 같이 담아 다음 단계에서 글자를 읽게 한다.

규칙 — 위에서 아래로, 먼저 맞는 것을 적용
```
1. 엣지 0                                   -> 삭제(기둥·변전함) · structures 레이어로
2. 계단실·엘리베이터홀·엘리베이터 인접         -> 세대 밖 · structures 레이어로
3. 현관 인접                                -> 펜트리 (면적 무관)
4. 이웃이 욕실 하나뿐                        -> 삭제 · structures 레이어로
5. 면적 >2.5m2 AND 드레스룸·복도·주방 인접    -> 펜트리
6. 면적 >3.5m2                              -> 알파룸
7. 면적 <=2.5m2 AND 발코니·드레스룸·안방 인접 -> **보류** (대피공간/실외기실/발코니 미결)
8. 그 외 · 축척 없어 면적 미상                -> 보류(사람)
```
면적 경계 2.5m2 의 근거(전수 실측): 대피공간 p95 = 2.5(중앙 1.9 · 2.5 초과 6.5%) ·
펜트리 중앙 2.0 · p75 3.2. 면적 단독으로는 못 가른다(펜트리의 61.7%가 2.5 이하) —
**이웃과 묶어야** 선다.

이 스크립트는 내가 앞서 **옛 규칙**(기타+문있음 -> 창 또는 >=3.5 ? 알파룸 : 펜트리)으로
바꾼 방도 모집단에 넣는다. `role_src="machine_normalize"` + `role_before="기타"` +
`role_rule=<옛 규칙>` 으로 식별해 **기타로 되돌린 뒤** 새 규칙으로 다시 판정한다.

출처 도장: role_src="machine_normalize" · role_before="기타" · role_rule · role_conf
삭제는 하지 않는다 — 삭제 대상은 worklist 로 내보내고
`del_rooms_bulk.py` -> `rooms_to_structures.py --migrate` 가 처리한다(순차).

읽기 전용(기본). --apply 를 줘야 쓴다.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from plan2graph.geomgraph import CONNECTOR_ROLES, PRIVACY  # noqa: E402

EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
BK = os.path.join(ROOT, "data", "staging", "corrected", "_manual_backup")
PNGIX = os.path.join(ROOT, "data", "staging", "parsed", "_png_index.json")

OLD_RULE = "기타+문있음 -> 창있음 또는 실면적>=3.5m2 ? 알파룸 : 펜트리"
RULE = ("기타 8단 규칙(조정자 확정 2026-11-15): 엣지0->삭제 · 공용부인접->삭제 · "
        "현관인접->펜트리 · 욕실만->삭제 · >2.5+드레스룸/복도/주방->펜트리 · "
        ">3.5->알파룸 · <=2.5+발코니/드레스룸/안방->보류 · 그외 보류")
OUTSIDE = {"계단실", "엘리베이터홀", "엘리베이터"}
_PNG = None


def png_of(pid):
    global _PNG
    if _PNG is None:
        try:
            _PNG = json.load(open(PNGIX, encoding="utf-8"))
        except Exception:
            _PNG = {}
    key = pid[len("APT_FP_"):] if pid[3:7] == "_FP_" else pid
    key = key.rsplit("_u", 1)[0]
    v = _PNG.get(key)
    return (v[0] + "!" + v[1]) if v else None


def classify(area, nb, n_edge):
    """-> (bucket, 조치, 사유)"""
    n = set(nb)
    if n_edge == 0:
        return "1.엣지0", "삭제", "엣지 0 — 기둥·변전함. 방이 아니다"
    if n & OUTSIDE:
        return ("2.공용부인접", "삭제",
                "세대 밖 공용부(%s)에 붙어 있다" % ",".join(sorted(n & OUTSIDE)))
    if "현관" in n:
        return "3.현관인접", "펜트리", "현관에 붙어 있다 — 사용자 판정(0055ba97_u1 기타18)"
    if n == {"욕실"}:
        return "4.욕실만", "삭제", "이웃이 욕실 하나뿐 — 사용자 판정(004564d9_u1 기타4)"
    if area is None:
        return "8.보류", None, "축척이 없어 실면적 미상 — 면적 축을 못 쓴다"
    if area > 2.5 and (n & {"드레스룸", "복도", "주방"}):
        return ("5.>2.5+수납동선", "펜트리",
                "실면적 %.1f > 2.5 이고 %s 에 붙어 있다"
                % (area, ",".join(sorted(n & {"드레스룸", "복도", "주방"}))))
    if area > 3.5:
        return "6.>3.5", "알파룸", "실면적 %.1f > 3.5 — 방 크기다" % area
    if area <= 2.5 and (n & {"발코니", "드레스룸", "안방"}):
        return ("7.보류:글자읽어야함", None,
                "실면적 %.1f <= 2.5 · %s 인접 — 대피공간/실외기실/발코니가 미결. "
                "대피공간은 **바닥에 인쇄된 글자**로만 판정된다(사용자 2026-11-15)"
                % (area, ",".join(sorted(n & {"발코니", "드레스룸", "안방"}))))
    return "8.보류", None, "실면적 %.1f · 이웃 %s — 어느 칸에도 안 맞는다" % (area, sorted(n))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--out-del", default=None)
    ap.add_argument("--out-holds", default=None)
    a = ap.parse_args()
    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_classother") if a.apply else None
    T = collections.Counter()
    done, dels, holds = [], [], []
    fail = []
    for f in sorted(os.listdir(EDITS)):
        if not f.endswith(".json"):
            continue
        pid = f[:-5]
        p = os.path.join(EDITS, f)
        try:
            g = json.load(open(p, encoding="utf-8"))
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
            continue
        R = {str(k): v for k, v in (g.get("rooms") or {}).items()}
        nb = collections.defaultdict(collections.Counter)
        deg = collections.Counter()
        for e in (g.get("edges") or []):
            x, y = str(e.get("from")), str(e.get("to"))
            if x not in R or y not in R:
                continue
            deg[x] += 1
            deg[y] += 1
            nb[x][(R[y].get("role") or "")] += 1
            nb[y][(R[x].get("role") or "")] += 1
        here = collections.Counter((r.get("role") or "") for r in R.values())
        hit = []
        for rid, r in R.items():
            ro = (r.get("role") or "")
            was_mine = (r.get("role_src") == "machine_normalize"
                        and r.get("role_before") == "기타"
                        and r.get("role_rule") == OLD_RULE)
            if ro != "기타" and not was_mine:
                continue
            if was_mine:
                T["옛 규칙 되돌림 대상"] += 1
            # 이웃 역할은 내가 바꾼 것까지 기타로 되돌려 본다
            nbr = dict(nb[rid])
            area = r.get("area_m2")
            bucket, act, why = classify(area, nbr, deg[rid])
            row = {"plan_id": pid, "room": rid, "area_m2": area, "bbox_px": r.get("bbox_px"),
                   "n_edge": deg[rid], "neighbors": nbr, "bucket": bucket,
                   "action": act, "why": why, "was_mine": ro if was_mine else None}
            if pid in ex:
                row["hold"] = "승인(gold)·보호 도면 — 손대지 않는다"
                holds.append(row)
                T["보류:승인·보호"] += 1
                continue
            if bucket.startswith("7."):
                row.update({"plan_refuge": here.get("대피공간", 0),
                            "plan_outdoor_unit": here.get("실외기실", 0),
                            "plan_balcony": here.get("발코니", 0),
                            "png": png_of(pid)})
            if act in ("펜트리", "알파룸"):
                hit.append((rid, act, bucket, why))
                T["기타 -> " + act] += 1
                done.append(row)
            elif act == "삭제":
                dels.append({"plan_id": pid, "room": rid, "role": "기타",
                             "tag": "other_rule", "area_m2": area,
                             "why": why + " (기타 8단 규칙 " + bucket + ")"})
                T["삭제 대상 " + bucket] += 1
            else:
                holds.append(row)
                T["보류 " + bucket] += 1
            if was_mine and act not in ("펜트리", "알파룸"):
                hit.append((rid, "기타", bucket, "옛 규칙 되돌림 — 새 규칙에서는 " + bucket))
                T["되돌려 기타로"] += 1
        if hit and a.apply:
            os.makedirs(bk, exist_ok=True)
            shutil.copy(p, os.path.join(bk, f))
            rooms = g["rooms"]
            for rid, new, bucket, why in hit:
                k = rid if rid in rooms else (int(rid) if rid.isdigit() else rid)
                r = rooms[k]
                if new == "기타":           # 되돌림 — 내 도장을 지운다
                    r["role"] = "기타"
                    for fld in ("role_src", "role_rule", "role_conf", "role_before"):
                        r.pop(fld, None)
                else:
                    if "role_before" not in r:
                        r["role_before"] = "기타"
                    r["role"] = new
                    r["role_src"] = "machine_normalize"
                    r["role_rule"] = RULE
                    r["role_bucket"] = bucket
                    r.pop("role_conf", None)
                r["privacy"] = PRIVACY.get(r["role"], "other")
                r["is_connector"] = r["role"] in CONNECTOR_ROLES
            g.setdefault("meta", {})["role_fix_at"] = stamp
            g.setdefault("provenance", {})["roles"] = "machine_normalize"
            tmp = p + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(g, fh, ensure_ascii=False)
            os.replace(tmp, p)
    for k, v in sorted(T.items()):
        print("   %-30s %6d" % (k, v))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    for pth, obj, nm in ((a.out, done, "역할변경"), (a.out_del, dels, "삭제대상"),
                         (a.out_holds, holds, "보류")):
        if pth:
            json.dump(obj, open(pth, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            print("   %s %d행 -> %s" % (nm, len(obj), pth))
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

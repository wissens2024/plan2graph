#!/usr/bin/env python3
"""del_rooms_bulk — **방이 아닌 것**을 전수로 지운다. `del_room.py` 의 전수판.

`scripts/del_room.py` 는 한 장씩 손으로 지울 때 쓴다(사용자와 같이 보던 화면).
이 스크립트는 같은 의미를 worklist JSON 으로 받아 전수로 돈다. 지우는 범위도
`del_room.py` 와 **글자 그대로 같다** — rooms 항목 · 그 방을 가리키는 문·창 ·
그 방이 든 엣지. 남는 것은 ②단계 `rebuild_links` 가 다시 푼다.

입력 worklist: [{"plan_id":..., "room":"15", "why":"...", "tag":"outside_core"}, ...]

출처 도장(§8.12) — 지운 방은 되돌릴 수 있게 전부 남긴다.
  meta.deleted_rooms[] <- {id, role, role_before, bbox_px, area_m2, polygon, at, why, by}
  meta.box_fix_at 은 건드리지 않는다(기하가 아니라 방 목록을 바꾼 것이다).
  provenance.rooms = "machine_delete"

읽기 전용(기본). --apply 를 줘야 쓴다.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
BK = os.path.join(ROOT, "data", "staging", "corrected", "_manual_backup")


def run(pid, kills, stamp, apply_=False, bk=None, strict=False):
    """kills: {room_id: {"why":..., "tag":...}}"""
    p = os.path.join(EDITS, pid + ".json")
    g = json.load(open(p, encoding="utf-8"))
    R = {str(k): v for k, v in (g.get("rooms") or {}).items()}
    ks = {r for r in kills if r in R}
    if not ks:
        return None
    d_hit = [d for d in (g.get("doors") or [])
             if ks & {str(x) for x in (d.get("connects") or [])}]
    if strict:
        d_out, d_keep = d_hit, []
    else:
        d_out = [d for d in d_hit
                 if not [x for x in (d.get("connects") or []) if str(x) not in ks]]
        d_keep = [d for d in d_hit if d not in d_out]
    w_out = [w for w in (g.get("windows") or []) if str(w.get("belongs_to")) in ks]
    e_out = [e for e in (g.get("edges") or [])
             if str(e.get("from")) in ks or str(e.get("to")) in ks]
    stat = {"rooms": len(ks), "doors": len(d_out), "doors_kept": len(d_keep),
            "windows": len(w_out), "edges": len(e_out), "left": len(R) - len(ks)}
    if not apply_:
        return stat

    if bk:
        os.makedirs(bk, exist_ok=True)
        shutil.copy(p, os.path.join(bk, pid + ".json"))
    gone = g.setdefault("meta", {}).setdefault("deleted_rooms", [])
    for r in sorted(ks):
        rr = R[r]
        gone.append({"id": r, "role": rr.get("role"),
                     "role_before": rr.get("role_before"),
                     "bbox_px": rr.get("bbox_px"), "area_m2": rr.get("area_m2"),
                     "polygon": rr.get("polygon"),
                     "at": stamp, "by": "machine_delete",
                     "why": kills[r].get("why", "")})
        g["rooms"].pop(r, None)
        g["rooms"].pop(int(r) if r.isdigit() else r, None)
    for d in d_keep:                  # 반대쪽이 살아 있는 문 -> 외부로 나가는 문
        left = [x for x in (d.get("connects") or []) if str(x) not in ks]
        d["connects"] = left
        d["to_outside"] = True
        if (R[str(left[0])].get("role") if str(left[0]) in R else "") == "현관":
            d["is_entrance"] = True
        d["link_source"] = "machine_delete_demote"
        d["suspect_reason"] = "세대 밖 공용부 방을 지워 한쪽이 비었다 — rebuild_links 가 다시 푼다"
    g["doors"] = [d for d in (g.get("doors") or []) if d not in d_out]
    g["windows"] = [w for w in (g.get("windows") or []) if w not in w_out]
    g["edges"] = [e for e in (g.get("edges") or []) if e not in e_out]
    g["n_rooms"] = len(g["rooms"])
    g["n_doors"] = len(g["doors"])
    g["n_windows"] = len(g["windows"])
    g["n_edges"] = len(g["edges"])
    g["meta"]["n_rooms"] = len(g["rooms"])
    g["meta"]["n_doors"] = len(g["doors"])
    g["meta"]["n_windows"] = len(g["windows"])
    g["meta"]["n_edges"] = len(g["edges"])
    g.setdefault("provenance", {})["rooms"] = "machine_delete"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)
    return stat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("worklist")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--tag", default=None, help="이 tag 인 행만 돈다")
    ap.add_argument("--strict-del", action="store_true",
                    help="del_room.py 와 똑같이 — 반대쪽이 살아 있는 문도 버린다")
    a = ap.parse_args()

    W = json.load(open(a.worklist, encoding="utf-8"))
    if a.tag:
        W = [x for x in W if x.get("tag") == a.tag]
    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    n_ex = sum(1 for x in W if x["plan_id"] in ex)
    W = [x for x in W if x["plan_id"] not in ex]
    if n_ex:
        print("보호 대상 %d행 제외" % n_ex)

    by = collections.defaultdict(dict)
    for x in W:
        by[x["plan_id"]][str(x["room"])] = x
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_delrooms") if a.apply else None

    T = collections.Counter()
    fail = []
    for pid, kills in sorted(by.items()):
        try:
            s = run(pid, kills, stamp, a.apply, bk, a.strict_del)
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
            continue
        if not s:
            T["대상 방 없음(이미 지워짐)"] += 1
            continue
        T["도면"] += 1
        for k in ("rooms", "doors", "doors_kept", "windows", "edges"):
            T[k] += s[k]
        if s["left"] < 5:
            T["!! 남는 방 5개 미만"] += 1
    print("도면 %d · 지운 방 %d · 같이 지운 문 %d · 창 %d · 엣지 %d"
          % (T["도면"], T["rooms"], T["doors"], T["windows"], T["edges"]))
    print("   외부문으로 남긴 문 %d개(반대쪽 생존)" % T["doors_kept"])
    for k in ("대상 방 없음(이미 지워짐)", "!! 남는 방 5개 미만"):
        if T[k]:
            print("   %s %d" % (k, T[k]))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

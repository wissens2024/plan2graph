#!/usr/bin/env python3
"""rooms_to_structures — 지운 방을 **되살리거나(restore) 비방 레이어로 옮긴다(migrate)**.

조정자 지시(2026-11-15), 사용자 확정에서 온 것:
  · 기둥·변전실은 접근이 안 되니 **방 그래프에서 빼는 게 맞다.** 다만 지우면 도면에
    흰 구멍이 생긴다. 그래서 **방 그래프에서 빼고 비방 레이어에 남긴다.**
  · 세대 밖 공용부(계단실·엘리베이터홀·실외)도 같은 레이어로 — 세대 밖이지만
    층평면도를 그릴 때는 있어야 한다.
  · 코덱 역할 어휘에 `구조물`(ROLES idx 19)이 있지만 데이터엔 0건이다. 슬롯은
    처음부터 이걸 위해 있었다. 다만 **역할로 두지 않는다** — 역할로 두면 코덱이
    방 토큰으로 생성하려 한다. 비방 레이어가 맞다(`fixtures` 옆).

  · 삭제 기준 정정: **"문 레코드 없음 != 문 없음"**. §8.16.10 에서 `rebuild_links` 가
    레코드 없던 문 엣지에 문 레코드를 11,053건 새로 만들었다. 펜트리의 56%가
    문·창 레코드가 없다. 그래서 기타 삭제는 **문 레코드 0 AND 창 레코드 0 AND 엣지 0**
    으로만 한정한다. 그 밖은 되살린다(--restore).

모드
  --restore WL   worklist 의 (plan_id, room) 을 **백업 폴더에서** 되살린다.
                 방 레코드 · belongs_to 가 그 방인 창 · 그 방이 든 엣지를 같이 되살리고
                 meta.deleted_rooms 에서 뺀다. 도장: meta.restored_rooms[]
  --migrate      meta.deleted_rooms 전부를 `structures[]` 로 옮긴다(멱등).
                 폴리곤이 없는 옛 항목은 `--parsed-fallback` 으로 parsed/graphs 에서 찾는다.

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
PARSED = os.path.join(ROOT, "data", "staging", "parsed", "graphs")
BK = os.path.join(ROOT, "data", "staging", "corrected", "_manual_backup")


def recount(g):
    g["n_rooms"] = len(g.get("rooms") or {})
    g["n_doors"] = len(g.get("doors") or [])
    g["n_windows"] = len(g.get("windows") or [])
    g["n_edges"] = len(g.get("edges") or [])
    for k in ("n_rooms", "n_doors", "n_windows", "n_edges"):
        g.setdefault("meta", {})[k] = g[k]


def do_restore(pid, kills, src_dir, stamp, apply_, bk, T):
    p = os.path.join(EDITS, pid + ".json")
    sp = os.path.join(src_dir, pid + ".json")
    if not os.path.exists(sp):
        T["백업 없음"] += 1
        return
    g = json.load(open(p, encoding="utf-8"))
    s = json.load(open(sp, encoding="utf-8"))
    SR = {str(k): v for k, v in (s.get("rooms") or {}).items()}
    cur = {str(k) for k in (g.get("rooms") or {})}
    add_r, add_w, add_e = [], [], []
    for rid, row in kills.items():
        if rid in cur:
            T["이미 있다(건너뜀)"] += 1
            continue
        if rid not in SR:
            T["백업에 그 방 없음"] += 1
            continue
        add_r.append(rid)
        for w in (s.get("windows") or []):
            if str(w.get("belongs_to")) == rid:
                add_w.append(w)
        for e in (s.get("edges") or []):
            if str(e.get("from")) == rid or str(e.get("to")) == rid:
                add_e.append(e)
    if not add_r:
        return
    T["도면"] += 1
    T["되살린 방"] += len(add_r)
    T["되살린 창"] += len(add_w)
    T["되살린 엣지"] += len(add_e)
    if not apply_:
        return
    os.makedirs(bk, exist_ok=True)
    shutil.copy(p, os.path.join(bk, pid + ".json"))
    have_w = {json.dumps(w, sort_keys=True, ensure_ascii=False)
              for w in (g.get("windows") or [])}
    have_e = {json.dumps(e, sort_keys=True, ensure_ascii=False)
              for e in (g.get("edges") or [])}
    for rid in add_r:
        g.setdefault("rooms", {})[rid] = SR[rid]
    g.setdefault("windows", [])
    for w in add_w:
        if json.dumps(w, sort_keys=True, ensure_ascii=False) not in have_w:
            g["windows"].append(w)
    g.setdefault("edges", [])
    for e in add_e:
        if json.dumps(e, sort_keys=True, ensure_ascii=False) not in have_e:
            g["edges"].append(e)
    meta = g.setdefault("meta", {})
    meta["deleted_rooms"] = [d for d in (meta.get("deleted_rooms") or [])
                             if str(d.get("id")) not in set(add_r)]
    if not meta["deleted_rooms"]:
        meta.pop("deleted_rooms")
    rs = meta.setdefault("restored_rooms", [])
    for rid in add_r:
        rs.append({"id": rid, "role": SR[rid].get("role"), "at": stamp,
                   "by": "machine_restore",
                   "why": kills[rid].get("why_restore", "삭제 기준 정정으로 복원")})
    recount(g)
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)


_PIDX = None


def parsed_poly(pid, rid):
    global _PIDX
    if _PIDX is None:
        _PIDX = set(os.listdir(PARSED)) if os.path.isdir(PARSED) else set()
    f = pid + ".json"
    if f not in _PIDX:
        return None, None
    try:
        g = json.load(open(os.path.join(PARSED, f), encoding="utf-8"))
    except Exception:
        return None, None
    r = {str(k): v for k, v in (g.get("rooms") or {}).items()}.get(str(rid))
    if not r:
        return None, None
    return r.get("polygon"), r.get("bbox_px")


def do_migrate(pid, stamp, apply_, bk, T, parsed_fb):
    p = os.path.join(EDITS, pid + ".json")
    g = json.load(open(p, encoding="utf-8"))
    meta = g.get("meta") or {}
    dr = meta.get("deleted_rooms") or []
    if not dr:
        return
    # ⚠ room_id 로 비교한다. id("st38") 와 deleted_rooms.id("38") 를 비교하면
    #    절대 안 맞아서 두 번째 실행이 전부 다시 들어간다(2026-11-15 실제로 당했다).
    have = {str(s.get("room_id")) for s in (g.get("structures") or [])} | \
           {str(s.get("id")) for s in (g.get("structures") or [])}
    new = []
    for d in dr:
        rid = str(d.get("id"))
        if rid in have:
            T["이미 structures 에 있다"] += 1
            continue
        ply, bb = d.get("polygon"), d.get("bbox_px")
        if not ply and parsed_fb:
            ply, bb2 = parsed_poly(pid, rid)
            bb = bb or bb2
            if ply:
                T["폴리곤 parsed 에서 복구"] += 1
        if not ply:
            T["폴리곤 못 찾음(bbox 만)"] += 1
        new.append({"id": "st%s" % rid, "room_id": rid,
                    "role_before": d.get("role"), "polygon": ply, "bbox_px": bb,
                    "area_m2": d.get("area_m2"),
                    "why": d.get("why", ""), "src": d.get("by") or "user",
                    "at": d.get("at"), "moved_at": stamp})
        T["옮긴 항목"] += 1
        T["  역할=" + str(d.get("role"))] += 1
    if not new:
        return
    T["도면"] += 1
    if not apply_:
        return
    os.makedirs(bk, exist_ok=True)
    shutil.copy(p, os.path.join(bk, pid + ".json"))
    g.setdefault("structures", []).extend(new)
    g["n_structures"] = len(g["structures"])
    g.setdefault("provenance", {})["structures"] = "machine_delete_moved"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--restore", default=None, help="복원 worklist JSON")
    ap.add_argument("--src-dir", default=None, help="복원 원본(백업) 폴더")
    ap.add_argument("--migrate", action="store_true")
    ap.add_argument("--parsed-fallback", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    a = ap.parse_args()
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    T = collections.Counter()
    fail = []

    if a.restore:
        assert a.src_dir, "--src-dir 가 필요하다"
        W = json.load(open(a.restore, encoding="utf-8"))
        by = collections.defaultdict(dict)
        for x in W:
            by[x["plan_id"]][str(x["room"])] = x
        bk = os.path.join(BK, stamp + "_restore")
        for pid, kills in sorted(by.items()):
            try:
                do_restore(pid, kills, a.src_dir, stamp, a.apply, bk, T)
            except Exception as exc:
                fail.append((pid, type(exc).__name__, str(exc)[:160]))
        print("## 복원")
    elif a.migrate:
        bk = os.path.join(BK, stamp + "_structures")
        pool = sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))
        for pid in pool:
            try:
                do_migrate(pid, stamp, a.apply, bk, T, a.parsed_fallback)
            except Exception as exc:
                fail.append((pid, type(exc).__name__, str(exc)[:160]))
        print("## 비방 레이어로 이동")
    else:
        ap.error("--restore 또는 --migrate")
    for k, v in T.most_common():
        print("   %-34s %6d" % (k, v))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

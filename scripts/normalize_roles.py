#!/usr/bin/env python3
"""normalize_roles — **같은 공간의 두 갈래 표기를 하나로 모은다.**

사용자가 정한 ①단계(역할·역할박스 완성)의 첫 칸. 전수 실측(2026-11-15)으로
확인된 다섯 갈래만 고친다. 정책(어느 역할이 이긴다)이 아니라 **표기 통일**이다.

  화장실     -> 욕실            욕실 65,934 대비 431(0.65%) 꼬리
  전용욕실    -> 욕실            40
  테라스     -> 발코니           533  (사용자 확인 2026-11-13: 테라스=발코니)
  팬트리     -> 펜트리           414  (철자 두 갈래)
  엘리베이터   -> 엘리베이터홀      1,622

근거 두 겹:
  (1) 코덱 `ROLE_ALIAS` 가 테라스/팬트리/엘리베이터를 **이미** 같은 토큰으로 접는다.
      즉 학습 쪽은 통일돼 있었고 데이터·에디터만 두 갈래였다.
      ⚠ 화장실·전용욕실은 ROLE_ALIAS 에 **없다**(ROLES idx 4·13 으로 각자 토큰 id 가
      있다). 이 둘은 표기 통일이 아니라 **역할 통합**이고, 근거는 (2) 다.
  (2) 알바가 이미 같은 방향으로 고쳤다 — parsed `화장실 2` -> edits `욕실 2`
      (APT_FP_014f64f8_17434949_u0 · APT_FP_03eda72f_17447720_u1, 둘 다 승인 도면).
      남은 것은 알바가 못 닿은 꼬리다.

손대지 않는 것
  · `전실` 62개 — AI-Hub 원본이 전실을 전부 현관으로 오라벨한 이력이 있어
    (전실 0건이었다) 살아남은 62개가 **진짜 전실**일 수 있다.
  · `세탁실` 13개 — 사용자 판단 대기.
  · `실외` 13개 — ROLE_ALIAS 는 기타로 접지만, ②단계에서 **삭제** 대상이라
    여기서 역할을 바꾸면 삭제 근거가 사라진다.
  · 방 레코드의 `base` — 파서가 읽은 원래 라벨, 받은 값이다. 절대 안 건드린다.

출처 도장(§8.12)
  방:    role_src="machine_normalize" · role_before="<옛 역할>"(이미 있으면 보존)
  도면:  provenance.roles="machine_normalize" · meta.role_fix_at=<타임스탬프>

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

MAP = {
    "화장실": "욕실",
    "전용욕실": "욕실",
    "테라스": "발코니",
    "팬트리": "펜트리",
    "엘리베이터": "엘리베이터홀",
}


def run(pid, stamp, apply_=False, bk=None, log=None):
    p = os.path.join(EDITS, pid + ".json")
    g = json.load(open(p, encoding="utf-8"))
    rooms = g.get("rooms") or {}
    hit = []
    for rid, r in rooms.items():
        old = (r.get("role") or "").strip()
        if old in MAP:
            hit.append((str(rid), old, MAP[old]))
    if not hit:
        return None
    if not apply_:
        for rid, o, n in hit:
            if log is not None:
                log.append({"plan_id": pid, "room": rid, "from": o, "to": n})
        return hit

    if bk:
        os.makedirs(bk, exist_ok=True)
        shutil.copy(p, os.path.join(bk, pid + ".json"))
    touched = set()
    for rid, o, n in hit:
        r = rooms[rid] if rid in rooms else rooms[int(rid)]
        r["role"] = n
        if "role_before" not in r:
            r["role_before"] = o
        r["role_src"] = "machine_normalize"
        if PRIVACY.get(o) != PRIVACY.get(n):
            r["privacy"] = PRIVACY.get(n, "other")
            r["is_connector"] = n in CONNECTOR_ROLES
            touched.add(rid)
        if log is not None:
            log.append({"plan_id": pid, "room": rid, "from": o, "to": n})
    if touched:                       # privacy 가 바뀐 방이 든 엣지만 다시 쓴다
        rk = {str(k): k for k in rooms}
        for e in (g.get("edges") or []):
            a, b = str(e.get("from")), str(e.get("to"))
            if (a in touched or b in touched) and a in rk and b in rk:
                e["privacy_transition"] = "%s_to_%s" % (
                    rooms[rk[a]].get("privacy"), rooms[rk[b]].get("privacy"))
    g.setdefault("meta", {})["role_fix_at"] = stamp
    g.setdefault("provenance", {})["roles"] = "machine_normalize"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)
    return hit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--shard", default=None)
    ap.add_argument("--plans", nargs="*", default=[])
    ap.add_argument("--log-json", default=None)
    ap.add_argument("--stamp", default=None)
    a = ap.parse_args()

    pool = a.plans or sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))
    if a.shard:
        si, sn = (int(x) for x in a.shard.split("/"))
        pool = [q for k, q in enumerate(pool) if k % sn == si]
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_normroles") if a.apply else None

    C = collections.Counter()
    log = []
    plans = 0
    fail = []
    for pid in pool:
        try:
            h = run(pid, stamp, a.apply, bk, log)
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
            continue
        if h:
            plans += 1
            for _, o, n in h:
                C["%s -> %s" % (o, n)] += 1
    print("대상 도면 %d · 바뀐 도면 %d · 바뀐 방 %d" % (len(pool), plans, sum(C.values())))
    for k, v in C.most_common():
        print("   %-24s %6d" % (k, v))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    if a.log_json:
        json.dump(log, open(a.log_json, "w", encoding="utf-8"), ensure_ascii=False)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

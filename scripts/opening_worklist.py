#!/usr/bin/env python3
"""opening_worklist — 현관·문·창의 **고쳐야 할 것**을 전수로 찾는다 (읽기 전용).

사용자 지시(2026-11-15): *"현관 / 창문 / 문을 내가 이상하다 하면 그때 확인하고
고쳤는데. 전수 조사를 통해 고쳐야 할 것을 확인해줘. 사실 내가 완벽하다고 말한
부분에 대한 기억과 기록이 있으면 기준은 그것을 하면 될 것 같다."*

기준(gold) = `data/gold_plans.json` 의 **승인 14장**. 사용자가 도면을 직접 열어
"완벽함"이라 선언한 보정본이다. 거기서 성립하는 것만 불변식으로 쓴다.
`link_overrides.json` 24장 중 미승인 10장은 기준 모집단이 아니라 **검증 대상**이다.

이 스크립트는 **아무것도 고치지 않는다.** `edits/` 를 읽기만 하고
결과를 `data/worklist_openings.json` 에 적는다(--write).

usage:
  python scripts/opening_worklist.py --gold              # 기준 14장 + 미승인 10장 대조표
  python scripts/opening_worklist.py --all --jobs 16     # 전수 측정
  python scripts/opening_worklist.py --all --jobs 16 --write
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys

from shapely.geometry import Point, Polygon

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITS = os.path.join(ROOT, "data", "staging", "corrected", "edits")
GOLD = os.path.join(ROOT, "data", "gold_plans.json")
OUT = os.path.join(ROOT, "data", "worklist_openings.json")

ENT = "현관"
BATH = ("욕실", "화장실")
PRIVATE = ("침실", "안방", "욕실", "화장실")   # 문으로만 닫히는 방
OUTDOOR = ("발코니", "테라스", "실외기실", "실외")
LIGHT = ("거실", "침실", "안방")          # 채광(L1) 대상 역할
SHAFT_ROLES = ("기타", "복도", "창고")    # 설비 샤프트가 들어온 역할 (실측)
# role_rules.FORBID_DOOR 와 같은 표 — 여기서 다시 적지 않고 불러온다
sys.path.insert(0, os.path.join(ROOT, "scripts"))
try:
    import role_rules
    FORBID = role_rules.FORBID_DOOR
except Exception:
    FORBID = (("침실", "침실"), ("욕실", "욕실"), ("화장실", "화장실"), ("침실", "안방"))

DUP_MM = 350.0      # 같은 개구부로 보는 중심 거리 (rebuild_links 의 (n) 과 같은 값)
DUP_PX = 35.0
SHAFT_FRAC = 0.012  # 세대 전체 방 면적 합의 이 비율 미만 = 작다
WALL_OUT_PX = 12.0  # 문이 두 방 모두에서 이보다 멀면 '벽 밖'


def _poly(r):
    p = r.get("polygon") or []
    if len(p) < 3:
        return None
    try:
        q = Polygon([(float(x), float(y)) for x, y in p])
    except Exception:
        return None
    return q


def facts(plan):
    """한 도면의 사실을 뽑는다. 실패하면 {'err': ...}."""
    try:
        with open(os.path.join(EDITS, plan + ".json"), encoding="utf-8") as f:
            g = json.load(f)
    except Exception as e:
        return {"plan": plan, "err": "%s: %s" % (type(e).__name__, e)}

    R = {str(k): v for k, v in (g.get("rooms") or {}).items()}
    scale = g.get("scale_mm_per_px")
    scale = float(scale) if scale else None
    dup_tol = (DUP_MM / scale) if scale else DUP_PX
    role = {k: (v.get("role") or v.get("base") or "기타") for k, v in R.items()}
    raw = {k: _poly(v) for k, v in R.items()}
    selfint = [k for k, q in raw.items() if q is not None and not q.is_valid]
    polys = {}
    for k, q in raw.items():
        if q is None:
            continue
        if not q.is_valid:
            q = q.buffer(0)
        if q.is_empty:
            continue
        if q.geom_type != "Polygon":
            try:
                q = max(q.geoms, key=lambda s: s.area)
            except Exception:
                continue
        polys[k] = q
    area = {k: q.area for k, q in polys.items()}
    tot = sum(area.values()) or 1.0

    doors = list(g.get("doors") or [])
    wins = list(g.get("windows") or [])
    edges = list(g.get("edges") or [])

    f = {"plan": plan, "scale": scale, "n_rooms": len(R), "n_doors": len(doors),
         "n_windows": len(wins), "n_edges": len(edges), "v": []}   # v = 위반 목록

    def add(inv, target, meas, conf, why):
        f["v"].append({"inv": inv, "target": target, "meas": meas,
                       "conf": conf, "why": why})

    # 현관
    ents = [k for k in R if role[k] == ENT]
    f["n_ent"] = len(ents)
    outd = [d for d in doors if d.get("to_outside")]
    f["n_outdoor_door"] = len(outd)
    ent_out = collections.Counter()
    for d in outd:
        cn = [str(x) for x in (d.get("connects") or [])]
        if len(cn) != 1:
            add("E3", d.get("id"), "connects=%s" % cn, "기계",
                "외부문인데 닿는 방이 %d개다 (1개여야 한다)" % len(cn))
        for c in cn:
            ent_out[c] += 1
            if role.get(c) != ENT:
                add("E4", d.get("id"), "%s(%s)" % (role.get(c), c), "사람",
                    "외부로 나가는 문이 현관이 아닌 방에 붙어 있다")
        if d.get("is_entrance") and not any(role.get(c) == ENT for c in cn):
            add("E5", d.get("id"), str(cn), "기계",
                "is_entrance=true 인데 현관에 닿지 않는다")
    # is_entrance 의 뜻이 두 갈래다 — geomgraph.py:465 는 '현관에 닿는 문',
    # link_overrides/rebuild_links 는 '외부 출입문' 으로 쓴다. 렌더러
    # (cadrender.py:419)는 이 플래그로 문을 특별히 그린다.
    for d in doors:
        if d.get("is_entrance") and not d.get("to_outside"):
            add("E6", d.get("id"),
                "connects=%s" % [str(x) for x in (d.get("connects") or [])], "기계",
                "is_entrance=true 인데 외부로 나가지 않는 실내문이다 "
                "— 플래그 의미가 '현관에 닿는 문'/'외부 출입문' 두 갈래로 섞여 있다")
    if len(ents) == 0:
        f["ent_state"] = "현관없음"
    elif len(ents) > 1:
        f["ent_state"] = "현관다수"
        add("E1", ",".join(ents), "현관 %d개" % len(ents), "사람",
            "단위세대에 현관이 둘 이상이다 — 층평면이 안 쪼개졌을 수 있다")
    else:
        e0 = ents[0]
        n = ent_out.get(e0, 0)
        f["ent_state"] = {0: "현관문없음", 1: "정상"}.get(n, "현관문다수")
        if n == 0:
            add("E2", e0, "외부문 0", "기계",
                "현관이 있는데 외부로 나가는 현관문이 없다")
        elif n > 1:
            add("E2b", e0, "외부문 %d" % n, "사람",
                "현관에 외부문이 %d개다" % n)

    # 엣지 그래프
    deg = collections.defaultdict(lambda: [0, 0, 0])   # 문/개방/창
    adj = collections.defaultdict(set)
    dadj = collections.defaultdict(set)
    for e in edges:
        a, b = str(e.get("from")), str(e.get("to"))
        via = e.get("via")
        i = {"door": 0, "open": 1, "window": 2}.get(via, 1)
        for k in (a, b):
            deg[k][i] += 1
        adj[a].add(b)
        adj[b].add(a)
        if via == "door":
            dadj[a].add(b)
            dadj[b].add(a)
        ra, rb = role.get(a), role.get(b)
        if via == "door" and (((ra, rb) in FORBID) or ((rb, ra) in FORBID)):
            add("D3", "%s-%s" % (a, b), "%s|%s" % (ra, rb), "기계",
                "이 역할 쌍은 문으로 이어지지 않는다 (role_rules.FORBID_DOOR)")

    def _reach_without(drop_a, drop_b, target):
        """그 엣지를 뺀 그래프에서 target 이 현관과 이어지나."""
        if not ents:
            return None
        seen, st = set(ents), list(ents)
        while st:
            x = st.pop()
            for y in adj[x]:
                if {x, y} == {drop_a, drop_b}:
                    continue
                if y not in seen:
                    seen.add(y)
                    st.append(y)
        return target in seen

    for e in edges:
        a, b = str(e.get("from")), str(e.get("to"))
        ra, rb = role.get(a), role.get(b)
        if e.get("via") == "door" and {ra, rb} == {"욕실", "안방"}:
            bath = a if ra == "욕실" else b
            safe = _reach_without(a, b, bath)
            add("D5", "%s-%s" % (a, b),
                "욕실|안방 문 · 끊어도 도달=%s" % {True: "유지", False: "끊김",
                                                None: "미상"}[safe],
                "기계" if safe is True else "사람",
                "욕실이 안방과 직접 문으로 붙어 있다 — 사용자가 승인본 14장 전부에서 "
                "끊은 패턴(파우더룸/드레스룸 경유가 정상). 끊어도 현관 도달이 유지되면 "
                "기계로 닫을 수 있다")
    for d in outd:
        for c in [str(x) for x in (d.get("connects") or [])]:
            deg[c][0] += 1

    # 문 중복
    ind = [d for d in doors if not d.get("to_outside") and d.get("position")
           and len(d.get("connects") or []) == 2]
    for i in range(len(ind)):
        for j in range(i + 1, len(ind)):
            a, b = ind[i], ind[j]
            pa, pb = a["position"], b["position"]
            try:
                dist = math.hypot(float(pa[0]) - float(pb[0]), float(pa[1]) - float(pb[1]))
            except Exception:
                continue
            if dist > dup_tol:
                continue
            ka = {str(x) for x in a["connects"]}
            kb = {str(x) for x in b["connects"]}
            mm = ("%.0fmm" % (dist * scale)) if scale else ("%.0fpx" % dist)
            if ka == kb:
                add("D1", "%s+%s" % (a.get("id"), b.get("id")), mm, "기계",
                    "같은 방 쌍(%s)의 문 레코드가 %s 떨어져 둘이다 — 같은 개구부"
                    % ("+".join(sorted(ka)), mm))
            elif ka & kb:
                add("D2", "%s+%s" % (a.get("id"), b.get("id")), mm, "사람",
                    "문 둘이 %s 안에 겹쳐 있다 (%s / %s) — 한쪽 배선이 틀렸을 수 있다"
                    % (mm, sorted(ka), sorted(kb)))

    # 문 위치가 벽 밖
    # 측정값 = max(두 방까지의 거리) − 간격/2.
    # 벽 위에 정확히 앉은 문은 두 방에서 각각 '벽두께/2' 만큼 떨어져 있는 것이
    # 정상이다. 그 몫을 빼지 않으면 두꺼운 벽의 정상 문이 전부 위반으로 나온다
    # (실측: a02e435f 의 사용자 확정 문 8개가 12~16px 로 전부 걸렸다).
    offs = []
    nobox = nowidth = 0
    for d in doors:
        if not d.get("bbox_px"):
            nobox += 1
        if d.get("width_m") in (None, 0):
            nowidth += 1
        p = d.get("position")
        cn = [str(x) for x in (d.get("connects") or [])]
        if not p or len(cn) != 2 or any(c not in polys for c in cn):
            continue
        try:
            pt = Point(float(p[0]), float(p[1]))
        except Exception:
            continue
        qa, qb = polys[cn[0]], polys[cn[1]]
        far = max(qa.distance(pt), qb.distance(pt)) - qa.distance(qb) / 2.0
        far = max(0.0, far)
        offs.append(far)
        if far > WALL_OUT_PX:
            add("S6", d.get("id"), "%.1fpx" % far,
                "기계" if d.get("position_source") not in ("user_override", "tag_detect") else "사람",
                "문이 두 방이 맞닿은 띠에서 %.1fpx 벗어나 있다 (벽두께 몫을 뺀 값 · source=%s)"
                % (far, d.get("position_source")))
    f["door_off_px"] = offs
    f["door_nobox"] = nobox
    f["door_nowidth"] = nowidth

    # 유령 문/창
    for d in doors:
        cn = [str(x) for x in (d.get("connects") or [])]
        miss = [c for c in cn if c not in R]
        if not cn:
            add("S4", d.get("id"), "connects=[]", "기계", "닿는 방이 없는 문 레코드")
        elif miss:
            add("S4", d.get("id"), "없는 방 %s" % miss, "기계",
                "문이 지워진 방을 가리킨다")
        elif len(cn) == 1 and not d.get("to_outside"):
            add("S4b", d.get("id"), "%s(%s)" % (role.get(cn[0]), cn[0]), "사람",
                "방 하나에만 닿는 문인데 to_outside 가 아니다")
    wown = collections.Counter()
    for w in wins:
        o = str(w.get("belongs_to"))
        if o not in R:
            add("S3", w.get("id"), "belongs_to=%s" % o, "기계",
                "주인 방이 없는 유령 창 — 방을 지울 때 같이 안 지워졌다")
        else:
            wown[o] += 1

    # 방별
    f["rooms"] = []
    for k in R:
        dn, on, wn = deg[k]
        ro = role[k]
        rel = (area.get(k, 0.0) / tot)
        f["rooms"].append({"id": k, "role": ro, "door": dn, "open": on,
                           "win": wn, "wrec": wown.get(k, 0), "rel": rel})
        if dn + on + wn == 0:
            add("D7", "%s(%s)" % (ro, k), "연결 0", "사람",
                "아무 연결이 없는 고립 방")
        elif dn == 0 and ro in PRIVATE:
            # 침실·욕실은 문으로만 닫힌다. 주방·거실·드레스룸은 개방이 정상이라
            # 같은 검사에 넣으면 기준이 무너진다(기준 14장에서 주방 문 0 이 흔하다).
            add("D6a", "%s(%s)" % (ro, k), "문 0 / 개방 %d / 창 %d" % (on, wn),
                "사람", "침실·욕실류인데 문이 하나도 없다 — 개방으로만 붙어 있다")
        elif dn == 0 and ro not in OUTDOOR and ro != ENT:
            add("D6b", "%s(%s)" % (ro, k), "문 0 / 개방 %d / 창 %d" % (on, wn),
                "사람", "실내 방인데 문이 없다 (주방·거실류는 개방이 정상일 수 있다)")
        if ro in BATH and dn >= 2:
            prt = "+".join(sorted(role.get(x, "?") for x in dadj[k]))
            add("D4", "%s(%s)" % (ro, k), "문 %d개 · %s" % (dn, prt), "사람",
                "욕실에 문이 %d개다 — 기준 14장은 전부 1개. ⚠ 다만 드레스룸+파우더룸 "
                "조합은 안방 스위트로 정상일 수 있다(전수 최다 조합)" % dn)
        if ro in SHAFT_ROLES and dn == 0 and rel < SHAFT_FRAC:
            add("S1", "%s(%s)" % (ro, k), "면적비 %.4f · 문 0" % rel, "사람",
                "설비 샤프트(AD/PD·EPS-TPS) 후보 — 작고 문이 없다. 도면이라면 방이 아니다")
        nw = R[k].get("n_windows")
        wid = R[k].get("window_ids") or []
        if nw is None:
            nw = len(wid)
        try:
            nwi = int(nw or 0)
        except Exception:
            nwi = 0
        if nwi != wown.get(k, 0):
            add("S5", "%s(%s)" % (ro, k), "n_windows=%s / 실제 %d" % (nw, wown.get(k, 0)),
                "기계", "방의 창 개수 필드가 창 레코드와 어긋난다 — gen_verify 채광(L1)이 이 값을 센다")
    for k in selfint:
        add("S2", "%s(%s)" % (role.get(k), k), "is_valid=False", "기계",
            "방 폴리곤이 자기교차다 (buffer(0) 이 조용히 삼킨다)")

    # 현관 미도달
    if len(ents) >= 1:
        seen, st = set(ents), list(ents)
        while st:
            x = st.pop()
            for y in adj[x]:
                if y not in seen:
                    seen.add(y)
                    st.append(y)
        un = [k for k in R if k not in seen]
        f["n_unreach"] = len(un)
        for k in un:
            add("D8", "%s(%s)" % (role[k], k), "현관 미도달", "사람",
                "현관에서 걸어 닿을 수 없는 방")
    else:
        f["n_unreach"] = None

    # 방-발코니 (측정만)
    bal = collections.Counter()
    for e in edges:
        a, b = str(e.get("from")), str(e.get("to"))
        ra, rb = role.get(a), role.get(b)
        for x, y in ((ra, rb), (rb, ra)):
            if x in ("발코니", "테라스") and y in LIGHT:
                bal[(y, e.get("via"))] += 1
                break
    f["bal"] = {"%s|%s" % k: v for k, v in bal.items()}
    only = 0
    for k in R:
        if role[k] not in LIGHT or wown.get(k, 0) != 1:
            continue
        wid = [w for w in wins if str(w.get("belongs_to")) == k]
        if not wid:
            continue
        wi = str(wid[0].get("id"))
        for e in edges:
            if e.get("via") == "window" and str(e.get("window_id")) == wi:
                o = str(e["to"]) if str(e["from"]) == k else str(e["from"])
                if role.get(o) in ("발코니", "테라스"):
                    only += 1
                break
    f["light_only_balcony"] = only
    return f


def _work(p):
    try:
        return facts(p)
    except Exception as e:
        return {"plan": p, "err": "%s: %s" % (type(e).__name__, e)}


# 이름 · 기준 14장에서 성립한 장수 · 등급
# 등급은 **승인 14장에서 얼마나 깨끗한가**로만 매긴다. 14/14 가 아니면 강이 아니다.
INV = {
    "E1":  ("현관 2개 이상", 14, "강"),
    "E2":  ("현관문 없음", 14, "강"),
    "E2b": ("현관문 2개 이상", 14, "강"),
    "E3":  ("외부문 connects!=1", 14, "강"),
    "E4":  ("외부문이 현관 아닌 방", 14, "강"),
    "E5":  ("is_entrance 오배치(외부문)", 14, "강"),
    "E6":  ("is_entrance 뜻 충돌(실내문)", 0, "약·스키마"),
    "D1":  ("같은 쌍 문 중복", 13, "중"),
    "D2":  ("겹친 문(다른 쌍)", 14, "강"),
    "D3":  ("금지 역할쌍 문", 14, "강"),
    "D4":  ("욕실 문 2개+", 14, "약"),
    "D5":  ("욕실-안방 직결문", 14, "중"),
    "D6a": ("침실/욕실 문 0", 12, "중"),
    "D6b": ("기타 실내방 문 0", 8, "약·측정용"),
    "D7":  ("고립 방", 14, "강"),
    "D8":  ("현관 미도달", 14, "강"),
    "S1":  ("설비샤프트 후보", 14, "강"),
    "S2":  ("자기교차 폴리곤", 13, "중"),
    "S3":  ("유령 창", 14, "강"),
    "S4":  ("유령 문", 14, "강"),
    "S4b": ("한쪽만 닿는 문", 14, "강"),
    "S5":  ("창 개수 필드 불일치", 1, "약·스키마"),
    "S6":  ("문이 벽 밖(>12px)", 12, "중"),
}
NAME = {k: v[0] for k, v in INV.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--plans", nargs="*", default=[])
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()

    gp = json.load(open(GOLD, encoding="utf-8"))
    gold = [x["plan_id"] for x in gp["승인"]]
    unapp = gp["미승인"]["목록"]

    if a.gold:
        for name, grp in (("승인 14장 (기준)", gold), ("미승인 10장 (검증)", unapp)):
            print("=" * 78)
            print(name)
            print("=" * 78)
            agg = collections.Counter()
            nplan = collections.Counter()
            for p in grp:
                f = facts(p)
                if f.get("err"):
                    print("%-30s 읽기실패 %s" % (p[7:], f["err"]))
                    continue
                vs = collections.Counter(v["inv"] for v in f["v"])
                agg.update(vs)
                for k in vs:
                    nplan[k] += 1
                print("%-30s 방%2d 문%2d 창%2d 엣지%2d | %s | %s"
                      % (p[7:], f["n_rooms"], f["n_doors"], f["n_windows"],
                         f["n_edges"], f.get("ent_state"), dict(vs) or "위반 0"))
                for v in f["v"]:
                    print("      %-4s %-24s %-26s %s" % (v["inv"], v["target"],
                                                         v["meas"], v["why"][:58]))
            print("-- 건수 합계:", dict(agg))
            print("-- 도면 수   :", dict(nplan))
        return

    plans = a.plans or ([x[:-5] for x in sorted(os.listdir(EDITS))
                         if x.endswith(".json")] if a.all else gold)
    if a.jobs > 1 and len(plans) > 50:
        import multiprocessing as mp
        with mp.Pool(a.jobs) as pool:
            res = pool.map(_work, plans, chunksize=64)
    else:
        res = [_work(p) for p in plans]

    errs = [r for r in res if r.get("err")]
    ok = [r for r in res if not r.get("err")]
    inv_plans = collections.Counter()
    inv_items = collections.Counter()
    inv_conf = collections.Counter()
    ent_state = collections.Counter()
    bal = collections.Counter()
    offs = []
    light_only = 0
    rows = []
    d3kind = collections.Counter()
    bulk = collections.Counter()
    why = {}
    tot_doors = nobox = nowidth = tot_win = 0
    for r in ok:
        tot_doors += r.get("n_doors") or 0
        tot_win += r.get("n_windows") or 0
        nobox += r.get("door_nobox") or 0
        nowidth += r.get("door_nowidth") or 0
    for r in ok:
        seen = set()
        for v in r["v"]:
            inv_items[v["inv"]] += 1
            inv_conf[(v["inv"], v["conf"])] += 1
            seen.add(v["inv"])
            why.setdefault(v["inv"], v["why"])
            if v["inv"] == "D3":
                d3kind[v["meas"]] += 1
            g = INV.get(v["inv"], ("", 0, "약"))[2]
            if g.startswith("약·"):
                # 대량 스키마 문제는 행으로 적지 않는다 — 도면당 개수만 센다
                bulk[(r["plan"], v["inv"])] += 1
                continue
            rows.append([r["plan"], v["inv"], str(v["target"]),
                         str(v["meas"]), v["conf"]])
        for s in seen:
            inv_plans[s] += 1
        ent_state[r.get("ent_state")] += 1
        for k, v in (r.get("bal") or {}).items():
            bal[k] += v
        offs.extend(r.get("door_off_px") or [])
        light_only += r.get("light_only_balcony") or 0

    print("도면 %d (읽기 실패 %d)" % (len(ok), len(errs)))
    for e in errs[:20]:
        print("  실패 %s %s" % (e["plan"], e["err"]))
    print()
    print("현관 상태:", dict(ent_state))
    print()
    print("%-5s %-9s %9s %9s  %-22s %s"
          % ("불변식", "기준14장", "위반도면", "위반건수", "기계/사람", "이름"))
    order = ["강", "중", "약", "약·스키마", "약·측정용"]
    for k in sorted(inv_items, key=lambda x: (order.index(INV.get(x, ("", 0, "약"))[2])
                                              if INV.get(x, ("", 0, "약"))[2] in order else 9,
                                              -inv_items[x])):
        ok14, grade = INV.get(k, ("", 0, "?"))[1], INV.get(k, ("", 0, "?"))[2]
        print("%-5s %2d/14 %-5s %9d %9d  %-22s %s"
              % (k, ok14, grade, inv_plans[k], inv_items[k],
                 "기계 %d / 사람 %d" % (inv_conf[(k, "기계")], inv_conf[(k, "사람")]),
                 NAME.get(k, "")))
    mach = sum(inv_conf[(k, "기계")] for k in inv_items)
    human = sum(inv_conf[(k, "사람")] for k in inv_items)
    print("합계: 기계 %d · 사람 %d" % (mach, human))
    strong_h = sum(inv_conf[(k, "사람")] for k in inv_items
                   if INV.get(k, ("", 0, "약"))[2] == "강")
    print("강 등급만 세면: 사람 %d 건" % strong_h)
    print()
    print("문 %d · 창 %d | bbox 없는 문 %d (%.1f%%) · width_m 없는 문 %d (%.1f%%)"
          % (tot_doors, tot_win, nobox, 100.0 * nobox / max(1, tot_doors),
             nowidth, 100.0 * nowidth / max(1, tot_doors)))
    print("D3 금지쌍 내역:", dict(d3kind))
    print("방-발코니 엣지 종류:", dict(bal))
    print("채광 근거가 방-발코니 창 하나뿐인 방:", light_only)
    if offs:
        offs.sort()

        def q(p):
            return offs[min(len(offs) - 1, int(len(offs) * p))]
        print("문-벽 거리 px: n=%d 중앙 %.1f p75 %.1f p90 %.1f p99 %.1f 최대 %.1f"
              % (len(offs), q(.5), q(.75), q(.9), q(.99), offs[-1]))
        print("  >12px %.2f%% · >30px %.2f%% · >60px %.2f%%"
              % (100.0 * sum(1 for v in offs if v > 12) / len(offs),
                 100.0 * sum(1 for v in offs if v > 30) / len(offs),
                 100.0 * sum(1 for v in offs if v > 60) / len(offs)))
    if a.write:
        bl = collections.defaultdict(dict)
        for (p, k), n in bulk.items():
            bl[k][p] = n
        doc = {
            "_무엇": "현관·문·창 전수 조사 결과. 고쳐야 할 것의 목록이다(고치지 않았다).",
            "_기준": "data/gold_plans.json 승인 14장에서 뽑은 불변식. "
                     "등급은 승인 14장에서 깨끗한 장수로만 매겼다(14/14 만 '강').",
            "_만든것": "scripts/opening_worklist.py --all --write",
            "_신뢰도": {"기계": "규칙이 결정적이라 자동 보정 가능",
                        "사람": "도면을 봐야 한다"},
            "_읽는법": "항목 = [plan_id, 불변식, 대상, 측정값, 신뢰도]. "
                       "등급이 '약·'로 시작하는 불변식(S5·E6·D6b)은 건수가 10만 단위라 "
                       "행으로 적지 않고 _대량 에 도면별 개수만 적었다.",
            "_도면수": len(ok), "_읽기실패": len(errs),
            "_불변식": {k: {"이름": NAME.get(k, ""),
                            "기준14장_성립": "%d/14" % INV.get(k, ("", 0, "?"))[1],
                            "등급": INV.get(k, ("", 0, "?"))[2],
                            "위반도면": inv_plans[k],
                            "위반건수": inv_items[k],
                            "기계": inv_conf[(k, "기계")],
                            "사람": inv_conf[(k, "사람")],
                            "사유": why.get(k, "")}
                        for k in sorted(inv_items, key=lambda x: -inv_items[x])},
            "_현관상태": dict(ent_state),
            "_방발코니": dict(bal),
            "_D3내역": dict(d3kind),
            "_대량": {k: v for k, v in bl.items()},
            "_열": ["plan_id", "inv", "target", "meas", "conf"],
            "항목": rows,
        }
        with open(OUT, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
        print("\n-> %s (%d 행 · 대량 %d 도면·항목)"
              % (OUT, len(rows), len(bulk)))


if __name__ == "__main__":
    main()

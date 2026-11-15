"""알바 보정 클로징 — 세 상태(parsed / 알바 종료 기준선 / 현재 edits)를 같은 지표로 잰다.

왜. 2026-11-13~14 에 우리가 edits/ 를 전수로 덮었으므로(§8.16.9·§8.16.10) 지금
edits/ 로 §8.2 를 재현하면 '알바+우리 기계' 가 나온다. 기준선은
`scripts/alba_baseline_index.py` 가 만든 가상 인덱스(각 도면의 가장 이른
사후-컷오프 백업본)로 읽는다. 어떤 파일도 쓰지 않는다(산출 JSON 제외).

지표: §8.2(IoU 매칭 역할·기하) + §8.3(축척) + §8.4(도면화 필드) + 기하 총량
(방 수·꼭짓점·bbox 채움·엣지)·역할 분포. 축: 전체 / 사람 직접(전파본 제외) /
gated / gated∩직접. 전파 여부는 **기준선 파일의 meta.propagated** 로 가른다
(현재 파일 기준도 따로 센다).

사용:
  python -I scripts/alba_closing_measure.py --arm baseline --out data/alba_closing_baseline.json
  python -I scripts/alba_closing_measure.py --arm current  --out data/alba_closing_current.json
"""
from __future__ import annotations
import argparse, json, os, collections
from multiprocessing import Pool

ROOT = "/home/ju/plan2graph"
PARSED = os.path.join(ROOT, "data/staging/parsed/graphs")
EDITS = os.path.join(ROOT, "data/staging/corrected/edits")
INDEX = os.path.join(ROOT, "data/alba_closing_baseline_index.json")
GATED_V8 = os.path.join(ROOT, "data/staging/korean_gated_ids.json.bak_20261113_115353")
CUTOFF_DIR = "20261113_190530"   # 알바 종료 상태가 온전히 담긴 마지막 전 코퍼스 스냅샷
IOU_SAME, IOU_IDENT = 0.5, 0.98

from shapely.geometry import Polygon

PAIRK = ("plans", "rooms_p", "rooms_c", "matched", "role_ok", "role_chg",
         "geom_ident", "geom_chg", "absorbed", "created", "role_chg_on_ident")
STDK = ("plans", "rooms", "verts", "fill_den", "fill_ge98", "has_scale",
        "doors", "d_width", "d_swing", "d_hinge", "wins", "w_width",
        "edges", "zero_doors", "full_door", "full_win", "realizable")


def poly(p):
    if not p or len(p) < 3:
        return None
    try:
        g = Polygon(p)
        if not g.is_valid:
            g = g.buffer(0)
        return g if (g.area > 1e-6 and not g.is_empty) else None
    except Exception:
        return None


def role_of(r):
    return r.get("role") or r.get("base")


def std_feats(g):
    rooms = (g.get("rooms") or {})
    verts = 0
    fill_den = fill_ge98 = 0
    roles = collections.Counter()
    for r in rooms.values():
        pg = r.get("polygon") or []
        verts += len(pg)
        roles[role_of(r) or "?"] += 1
        q = poly(pg)
        if q is not None:
            b = q.bounds
            ba = (b[2] - b[0]) * (b[3] - b[1])
            if ba > 0:
                fill_den += 1
                if q.area / ba >= 0.98:
                    fill_ge98 += 1
    doors = g.get("doors") or []
    wins = g.get("windows") or []
    d_width = sum(1 for d in doors if d.get("width_px"))
    d_swing = sum(1 for d in doors if (d.get("orientation") or {}).get("swing_dir_deg") is not None)
    d_hinge = sum(1 for d in doors if (d.get("orientation") or {}).get("hinge"))
    w_width = sum(1 for w in wins if w.get("width_px"))
    edges = g.get("edges") or []
    via = collections.Counter((e.get("via") or "?") for e in edges)
    has_scale = bool(g.get("scale_mm_per_px"))
    full_door = (len(doors) > 0 and d_width == len(doors) and d_swing == len(doors))
    full_win = (len(wins) == 0 or w_width == len(wins))
    meta = g.get("meta") or {}
    rec = {"plans": 1, "rooms": len(rooms), "verts": verts, "fill_den": fill_den,
           "fill_ge98": fill_ge98, "has_scale": int(has_scale), "doors": len(doors),
           "d_width": d_width, "d_swing": d_swing, "d_hinge": d_hinge,
           "wins": len(wins), "w_width": w_width, "edges": len(edges),
           "zero_doors": int(len(doors) == 0), "full_door": int(full_door),
           "full_win": int(full_win),
           "realizable": int(full_door and full_win and has_scale)}
    return rec, roles, via, str(meta.get("scale_source") or ("-" if not has_scale else "미기록"))


def pair_feats(gp, ge):
    RP = [(v, poly(v.get("polygon"))) for v in (gp.get("rooms") or {}).values()]
    RC = [(v, poly(v.get("polygon"))) for v in (ge.get("rooms") or {}).values()]
    RP = [x for x in RP if x[1] is not None]
    RC = [x for x in RC if x[1] is not None]
    cand = []
    for i, (_, ga) in enumerate(RP):
        ba = ga.bounds
        for j, (_, gb) in enumerate(RC):
            bb = gb.bounds
            if ba[2] < bb[0] or bb[2] < ba[0] or ba[3] < bb[1] or bb[3] < ba[1]:
                continue
            try:
                inter = ga.intersection(gb).area
            except Exception:
                continue
            if inter <= 0:
                continue
            u = ga.area + gb.area - inter
            iou = inter / u if u > 0 else 0.0
            if iou >= IOU_SAME:
                cand.append((iou, i, j))
    cand.sort(reverse=True)
    usedP, usedC, mt = set(), set(), []
    for iou, i, j in cand:
        if i in usedP or j in usedC:
            continue
        usedP.add(i); usedC.add(j); mt.append((iou, i, j))
    rok = rchg = gid = gchg = rchg_ident = 0
    chg = collections.Counter()
    for iou, i, j in mt:
        a, b = role_of(RP[i][0]), role_of(RC[j][0])
        if a == b:
            rok += 1
        else:
            rchg += 1
            chg[(a, b)] += 1
            if iou >= IOU_IDENT:
                rchg_ident += 1
        if iou >= IOU_IDENT:
            gid += 1
        else:
            gchg += 1
    rec = {"plans": 1, "rooms_p": len(RP), "rooms_c": len(RC), "matched": len(mt),
           "role_ok": rok, "role_chg": rchg, "geom_ident": gid, "geom_chg": gchg,
           "absorbed": len(RP) - len(mt), "created": len(RC) - len(mt),
           "role_chg_on_ident": rchg_ident}
    if rec["absorbed"] or rec["created"]:
        kind = "구조변경"
    elif gchg:
        kind = "기하수정"
    elif rchg:
        kind = "라벨수정"
    else:
        kind = "전면확인"
    return rec, chg, kind


JOB = {}


def init(arm, index):
    JOB["arm"] = arm
    JOB["index"] = index


def work(pid):
    arm = JOB["arm"]
    try:
        gp = json.load(open("%s/%s.json" % (PARSED, pid), encoding="utf-8"))
    except Exception:
        return None
    bsrc = JOB["index"][pid]
    try:
        gb = json.load(open(os.path.join(ROOT, bsrc), encoding="utf-8"))
    except Exception:
        return None
    if arm == "baseline":
        ge = gb
    else:
        try:
            ge = json.load(open("%s/%s.json" % (EDITS, pid), encoding="utf-8"))
        except Exception:
            return None
    prop_base = bool((gb.get("meta") or {}).get("propagated"))
    prop_cur = bool((ge.get("meta") or {}).get("propagated"))
    prec, chg, kind = pair_feats(gp, ge)
    srec, roles, via, ssrc = std_feats(ge)
    prec_std, proles, pvia, pssrc = std_feats(gp)
    return (pid, prop_base, prop_cur, prec, dict(chg), kind, srec, dict(roles),
            dict(via), ssrc, prec_std, dict(proles), dict(pvia))


def add(acc, rec, keys):
    for k in keys:
        acc[k] = acc.get(k, 0) + rec[k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=["baseline", "current"], required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=0)
    ap.add_argument("--procs", type=int, default=12)
    ap.add_argument("--gated", default=GATED_V8)
    a = ap.parse_args()

    idx = json.load(open(INDEX, encoding="utf-8"))
    pool_ids = sorted(p for p, v in idx.items() if v["dir"][:15] <= CUTOFF_DIR)
    parsed_ids = set(e.name[:-5] for e in os.scandir(PARSED) if e.name.endswith(".json"))
    pool_ids = [p for p in pool_ids if p in parsed_ids]
    if a.n:
        pool_ids = pool_ids[:a.n]
    gd = json.load(open(a.gated, encoding="utf-8"))
    gated = set(gd["ids"] if isinstance(gd, dict) else gd)
    src = {p: idx[p]["src"] for p in pool_ids}
    print("[pool] %d (arm=%s · gated list=%s · gated∩pool=%d)"
          % (len(pool_ids), a.arm, os.path.basename(a.gated), len(gated & set(pool_ids))), flush=True)

    AX = {k: {kk: 0 for kk in PAIRK} for k in ("all", "direct", "gated", "gated_direct")}
    SD = {k: {kk: 0 for kk in STDK} for k in ("all", "direct", "gated", "gated_direct")}
    SP = {k: {kk: 0 for kk in STDK} for k in ("all", "direct", "gated", "gated_direct")}
    roles_arm = collections.Counter(); roles_par = collections.Counter()
    via_arm = collections.Counter(); via_par = collections.Counter()
    scale_src = collections.Counter()
    chg_all = collections.Counter()
    kinds = collections.Counter(); kinds_d = collections.Counter()
    n_prop_base = n_prop_cur = 0
    done = skipped = 0

    with Pool(a.procs, initializer=init, initargs=(a.arm, src)) as pl:
        for r in pl.imap_unordered(work, pool_ids, chunksize=64):
            if r is None:
                skipped += 1
                continue
            (pid, pb, pc, prec, chg, kind, srec, roles, via, ssrc,
             prec_std, proles, pvia) = r
            done += 1
            n_prop_base += int(pb); n_prop_cur += int(pc)
            direct = not pb
            ax = ["all"] + (["direct"] if direct else [])
            if pid in gated:
                ax.append("gated")
                if direct:
                    ax.append("gated_direct")
            for k in ax:
                add(AX[k], prec, PAIRK)
                add(SD[k], srec, STDK)
                add(SP[k], prec_std, STDK)
            for kk, vv in chg.items():
                chg_all[kk] += vv
            kinds[kind] += 1
            if direct:
                kinds_d[kind] += 1
            roles_arm.update(roles); roles_par.update(proles)
            via_arm.update(via); via_par.update(pvia)
            if srec["has_scale"]:
                scale_src[ssrc] += 1
            if done % 5000 == 0:
                print("  ...%d/%d" % (done, len(pool_ids)), flush=True)

    out = {"arm": a.arm, "cutoff_dir": CUTOFF_DIR, "pool": len(pool_ids),
           "measured": done, "skipped": skipped,
           "gated_list": os.path.basename(a.gated),
           "propagated_in_baseline_meta": n_prop_base,
           "propagated_in_arm_meta": n_prop_cur,
           "pair": AX, "std_arm": SD, "std_parsed": SP,
           "plan_kind": dict(kinds), "plan_kind_direct": dict(kinds_d),
           "roles_arm": dict(roles_arm.most_common()),
           "roles_parsed": dict(roles_par.most_common()),
           "via_arm": dict(via_arm), "via_parsed": dict(via_par),
           "scale_source": dict(scale_src.most_common()),
           "top_role_changes": [{"from": k[0], "to": k[1], "n": v}
                                for k, v in chg_all.most_common(30)]}
    json.dump(out, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def show(tag, A):
        R = A["rooms_p"] or 1; M = A["matched"] or 1
        print("-" * 76)
        print("%s: 도면 %d · parsed 방 %d → %s 방 %d (%+d, %+.1f%%)"
              % (tag, A["plans"], A["rooms_p"], a.arm, A["rooms_c"],
                 A["rooms_c"] - A["rooms_p"], 100.0 * (A["rooms_c"] - A["rooms_p"]) / R))
        print("  짝 %d (%.1f%%) | 흡수·삭제 %d 신설 %d" % (A["matched"], 100.*A["matched"]/R,
                                                     A["absorbed"], A["created"]))
        print("  역할 ✅확인 %d (%.1f%%)  ✏수정 %d (%.1f%%)"
              % (A["role_ok"], 100.*A["role_ok"]/M, A["role_chg"], 100.*A["role_chg"]/M))
        print("  기하 ✅동일 %d (%.1f%%)  ✏수정 %d (%.1f%%)"
              % (A["geom_ident"], 100.*A["geom_ident"]/M, A["geom_chg"], 100.*A["geom_chg"]/M))
        print("  기하 동일한데 라벨만 %d" % A["role_chg_on_ident"])

    print("=" * 76)
    for tag, key in (("전체", "all"), ("사람 직접(기준선 meta 기준)", "direct"),
                     ("gated", "gated"), ("gated∩직접", "gated_direct")):
        show(tag, AX[key])
    print("-" * 76)
    for key in ("all", "direct"):
        S, P = SD[key], SP[key]
        print("[%s] 축척 %.1f%% (parsed %.1f%%) · 문 %d(폭 %.1f%% 스윙 %.1f%%) · 창 %d(폭 %.1f%%)"
              % (key, 100.*S["has_scale"]/(S["plans"] or 1), 100.*P["has_scale"]/(P["plans"] or 1),
                 S["doors"], 100.*S["d_width"]/(S["doors"] or 1), 100.*S["d_swing"]/(S["doors"] or 1),
                 S["wins"], 100.*S["w_width"]/(S["wins"] or 1)))
        print("      꼭짓점 %d (parsed %d) · bbox≥98%% %.1f%% (parsed %.1f%%) · 엣지 %d (parsed %d) · 도면화가능 %.1f%% (parsed %.1f%%)"
              % (S["verts"], P["verts"], 100.*S["fill_ge98"]/(S["fill_den"] or 1),
                 100.*P["fill_ge98"]/(P["fill_den"] or 1), S["edges"], P["edges"],
                 100.*S["realizable"]/(S["plans"] or 1), 100.*P["realizable"]/(P["plans"] or 1)))
    print("도면 분류:", json.dumps(dict(kinds), ensure_ascii=False))
    print("도면 분류(직접):", json.dumps(dict(kinds_d), ensure_ascii=False))
    print("전파본: 기준선 meta %d · arm meta %d" % (n_prop_base, n_prop_cur))
    print("[json]", a.out)


if __name__ == "__main__":
    main()

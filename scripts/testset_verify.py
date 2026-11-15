#!/usr/bin/env python3
"""testset_verify — 평가셋 작업표 도면에 **기계가 무엇을 했는지** 한 장씩 적는다.

왜: 전수 보정(표기통일·기타 재판정·삭제·안방복원·직사각형복원·턱메우기·
글자판독·벽선세우기)이 corrected/edits 를 도면 구분 없이 고쳤다. 평가셋도
들어 있다. 사용자 결정(2026-11-15): **되돌리지 않는다 — 사람이 전부 검증한다.**

**기계 몫만 가리는 방법.** room.polygon_parsed 는 *파싱 원본*이라 거기서 지금까지의
차이에는 사람 작업이 섞인다(처음에 그렇게 쟀고 틀렸다). 대신 오늘 폴리곤을 민
단계마다 **직전 전수 백업**이 있으므로 그 스냅샷을 연쇄로 비교한다:

  17:08 170810_rectify  →(직사각형 복원)→ 17:10 s4_notch
  17:10 s4_notch        →(턱 메우기)→     19:25 ws_wallsnap
  19:25 ws_wallsnap     →(벽선 세우기)→   20:38 200250_links
  20:38 200250_links    →(rebuild_links: 폴리곤 미접촉)→ 지금

벽선 구간(19:25~20:38)은 그 사이 아무것도 안 돌았으니 **정확히 기계 몫**이다.
턱 구간(17:10~19:25)에는 역할 단계와 사람 작업이 섞일 수 있어 사람 작업이 있었던
도면은 따로 표시한다(_manual_backup 의 한 장짜리 백업 시각으로 판별).

역할·삭제는 방에 박힌 도장으로 가린다(role_before/role_src · meta.deleted_rooms).

읽기 전용. 산출물 두 개만 쓴다.
"""
from __future__ import annotations

import csv
import json
import os
import re

from shapely.geometry import Polygon

ROOT = "/home/ju/plan2graph"
E = os.path.join(ROOT, "data/staging/corrected/edits")
BK = os.path.join(ROOT, "data/staging/corrected/_manual_backup")
CSVP = os.path.join(ROOT, "data/staging/testset_worklist.csv")
GOLD = os.path.join(ROOT, "data/gold_plans.json")
OUT_CSV = os.path.join(ROOT, "data/staging/testset_verify.csv")
OUT_MD = os.path.join(ROOT, "docs/TESTSET_VERIFY.md")

# (단계 이름, 직전 스냅샷, 직후 스냅샷) — 직후가 None 이면 현재 edits/
STEPS = [
    ("직사각형복원", "20261115_170810_rectify", "20261115_s4_notch_notch", True),
    ("턱메우기", "20261115_s4_notch_notch", "20261115_ws_wallsnap", False),
    ("벽선세우기", "20261115_ws_wallsnap", "20261115_200250_links", True),
]
# 턱 구간에 사람 작업이 끼었는지 볼 시각 창
HUMAN_WIN = ("20261115_171000", "20261115_192514")

SRC_KO = {
    "ocr_label": "글자판독",
    "machine_normalize": "표기통일",
    "machine_rule": "기계추론",
    "human": "사람",
}
BIG_MM = 250.0        # 내벽 한 장. 이보다 밀렸으면 눈으로 봐야 한다
BIG_PX = 15.0         # 축척 없는 도면용(코퍼스 중앙 축척 ~17mm/px)


def poly_of(p):
    if not p or len(p) < 3:
        return None
    try:
        q = Polygon([(float(x), float(y)) for x, y in p])
        if not q.is_valid:
            q = q.buffer(0)
    except Exception:
        return None
    if q.is_empty or q.geom_type != "Polygon":
        return None
    return q


def shift(a, b):
    """하우스도르프 거리(px) 와 대칭차 면적(px²).

    = 옛 테두리의 어느 점에서 새 테두리까지 가장 먼 거리. 꼭짓점 수가 달라지니
    점끼리 짝지을 수 없고, 대칭차 조각의 bbox 로 재면 대각선 직선화가 만든
    가늘고 긴 삼각형 때문에 1,689mm 같은 허수가 나온다(실제 면적 0.15m²)."""
    qa, qb = poly_of(a), poly_of(b)
    if qa is None or qb is None:
        return None, None
    try:
        return (float(qa.exterior.hausdorff_distance(qb.exterior)),
                qa.symmetric_difference(qb).area)
    except Exception:
        return None, None


def load(dirname, pid):
    p = os.path.join(BK, dirname, pid + ".json") if dirname else \
        os.path.join(E, pid + ".json")
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return None


def human_touched():
    """한 장짜리 백업 디렉터리로 '사람이 손댄 도면 + 시각' 을 모은다."""
    out = {}
    if not os.path.isdir(BK):
        return out
    for d in os.listdir(BK):
        m = re.match(r"^(\d{8}_\d{6})_", d)
        if not m:
            continue
        full = os.path.join(BK, d)
        try:
            fs = os.listdir(full)
        except OSError:
            continue
        if len(fs) > 5:                    # 전수 백업은 사람 흔적이 아니다
            continue
        for f in fs:
            if f.endswith(".json"):
                out.setdefault(f[:-5], []).append(m.group(1))
    return out


def main():
    rows = list(csv.DictReader(open(CSVP, encoding="utf-8")))
    meta_of = {}
    ids = []
    for r in rows:
        for v in r.values():
            if v and v.startswith(("APT_FP_", "ROW_FP_", "DEH_FP_")):
                for x in v.split("|"):
                    x = x.strip()
                    if x.startswith(("APT_FP_", "ROW_FP_", "DEH_FP_")) and x not in meta_of:
                        ids.append(x)
                        meta_of[x] = {"prio": r.get("prio", ""),
                                      "할일": r.get("할일", ""),
                                      "group": r.get("group", ""),
                                      "test장수": r.get("test장수", "")}
    gj = json.load(open(GOLD, encoding="utf-8")).get("승인") or []
    gold = {(e.get("plan_id") if isinstance(e, dict) else e) for e in gj}
    ht = human_touched()

    recs = []
    for pid in sorted(ids):
        rec = dict(meta_of[pid])
        rec["plan_id"] = pid
        rec["승인"] = "O" if pid in gold else ""
        g = load(None, pid)
        if g is None:
            rec.update({"상태": "미보정", "점수": 0})
            recs.append(rec)
            continue
        m = g.get("meta") or {}
        pv = g.get("provenance") or {}
        rooms = {str(k): v for k, v in (g.get("rooms") or {}).items()}
        sc = m.get("scale_mm_per_px") or g.get("scale_mm_per_px")
        try:
            sc = float(sc) if sc else None
        except Exception:
            sc = None
        m2 = (sc / 1000.0) ** 2 if sc else None

        def mm(px):
            return round(px * sc) if (sc and px is not None) else None

        def ar(pxa):
            return round(pxa * m2, 3) if (m2 and pxa is not None) else None

        # ---- 1. 역할 (도장)
        role_ch = []
        for rid, r in rooms.items():
            if "role_before" not in r:
                continue
            src = r.get("role_src") or "?"
            role_ch.append({"방": rid, "전": r.get("role_before"), "후": r.get("role"),
                            "근거": SRC_KO.get(src, src),
                            "규칙": (r.get("role_rule") or "")[:90]})
        infer = sum(1 for c in role_ch if c["근거"] in ("기계추론", "?"))
        uni = sum(1 for c in role_ch if c["근거"] == "표기통일")
        ocr = sum(1 for c in role_ch if c["근거"] == "글자판독")

        # ---- 2. 삭제·복원 (도장)
        dels = [{"방": d.get("id"), "역할": d.get("role"), "면적_m2": d.get("area_m2"),
                 "이유": (d.get("why") or "")[:80]} for d in (m.get("deleted_rooms") or [])]
        rests = [{"방": d.get("id") or d.get("room_id"), "이유": (d.get("why") or "")[:60]}
                 for d in (m.get("restored_rooms") or [])]

        # ---- 3. 폴리곤: 단계별 스냅샷 연쇄 비교 (기계 몫)
        steps = []
        for name, before, after, exact in STEPS:
            gb = load(before, pid)
            if gb is None:
                continue
            ga = load(after, pid) if after else g
            if ga is None:
                ga = g
            rb = {str(k): v for k, v in (gb.get("rooms") or {}).items()}
            ra = {str(k): v for k, v in (ga.get("rooms") or {}).items()}
            det = []
            for rid in sorted(set(rb) & set(ra)):
                h, a = shift(rb[rid].get("polygon"), ra[rid].get("polygon"))
                if h is None or h < 0.5:
                    continue
                det.append({"방": rid, "역할": ra[rid].get("role"),
                            "px": round(h, 1), "mm": mm(h),
                            "면적px": round(a) if a is not None else None,
                            "면적m2": ar(a)})
            det.sort(key=lambda d: -(d["mm"] if d["mm"] is not None else d["px"]))
            if det:
                steps.append({"단계": name, "정확": exact, "방수": len(det),
                              "큰것": sum(1 for d in det if big(d)), "상세": det})
        poly_big = sum(s["큰것"] for s in steps)
        poly_n = sum(s["방수"] for s in steps)
        maxd = None
        for s in steps:
            d = s["상세"][0]
            if maxd is None or (d["mm"] or d["px"]) > (maxd["mm"] or maxd["px"]):
                maxd = d

        # 턱 구간에 사람 작업이 끼었나
        mixed = [t for t in ht.get(pid, []) if HUMAN_WIN[0] <= t <= HUMAN_WIN[1]]

        # ---- 4. 남은 문제: 내외벽을 넘은 자리
        ovp = []
        polys = {}
        for rid, r in rooms.items():
            q = poly_of(r.get("polygon"))
            if q is not None:
                polys[rid] = q
        keys = sorted(polys)
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                try:
                    inter = polys[keys[i]].intersection(polys[keys[j]])
                except Exception:
                    continue
                if inter.is_empty or inter.area <= 0:
                    continue
                a2 = ar(inter.area)
                if a2 is not None and a2 >= 0.3:
                    ovp.append({"방쌍": "%s/%s" % (keys[i], keys[j]),
                                "역할": "%s-%s" % (rooms[keys[i]].get("role"),
                                                   rooms[keys[j]].get("role")),
                                "겹침_m2": round(a2, 2)})
                elif a2 is None and inter.area >= 1500:   # 축척 없는 도면
                    ovp.append({"방쌍": "%s/%s" % (keys[i], keys[j]),
                                "역할": "%s-%s" % (rooms[keys[i]].get("role"),
                                                   rooms[keys[j]].get("role")),
                                "겹침_m2": None,
                                "겹침_px": round(inter.area)})
        ovp.sort(key=lambda d: -(d.get("겹침_m2") or 0))

        human = []
        if m.get("scale_source") == "measured":
            human.append("축척")
        if pv.get("tags"):
            human.append("태그판독")
        if pv.get("door_pos"):
            human.append("문위치")
        if m.get("propagated"):
            human.append("전파본<-%s" % (m.get("propagated_from") or "?"))
        if ht.get(pid):
            t = max(ht[pid])          # 20261115_144659
            human.append("에디터 %s-%s %s:%s" % (t[4:6], t[6:8], t[9:11], t[11:13]))

        score = (infer * 5 + uni * 1 + len(dels) * 5 + len(ovp) * 2
                 + poly_big * 2 + (3 if mixed else 0))
        rec.update({"상태": "보정됨", "방수": len(rooms), "사람흔적": "·".join(human),
                    "역할바뀜": len(role_ch), "기계추론": infer, "표기통일": uni,
                    "글자판독": ocr, "삭제": len(dels), "복원": len(rests),
                    "기계가민방": poly_n, "그중250mm이상": poly_big,
                    "최대밀림_mm": (maxd or {}).get("mm"),
                    "최대밀림_px": (maxd or {}).get("px"),
                    "사람작업섞인구간": "O" if mixed else "",
                    "겹침쌍": len(ovp),
                    "최대겹침_m2": ovp[0].get("겹침_m2") if ovp else 0,
                    "점수": score, "_role_ch": role_ch, "_steps": steps,
                    "_dels": dels, "_rests": rests, "_ovp": ovp, "_mixed": mixed})
        recs.append(rec)

    recs.sort(key=lambda r: (-r["점수"], r["plan_id"]))
    write(recs)


def big(d):
    if d["mm"] is not None:
        return d["mm"] >= BIG_MM
    return (d["px"] or 0) >= BIG_PX


def dist(d):
    return "%smm" % d["mm"] if d["mm"] is not None else "%spx" % d["px"]


def area(d):
    return "%sm²" % d["면적m2"] if d["면적m2"] is not None else "%spx²" % d["면적px"]


def write(recs):
    cols = ["점수", "prio", "상태", "승인", "plan_id", "방수", "사람흔적", "역할바뀜",
            "기계추론", "표기통일", "글자판독", "삭제", "복원", "기계가민방",
            "그중250mm이상", "최대밀림_mm", "최대밀림_px", "사람작업섞인구간",
            "겹침쌍", "최대겹침_m2", "test장수", "group", "할일"]
    with open(OUT_CSV, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in recs:
            w.writerow(r)

    done = [r for r in recs if r["상태"] == "보정됨"]
    todo = [r for r in recs if r["상태"] == "미보정"]
    S = lambda k: sum(r.get(k) or 0 for r in done)
    P = lambda k: sum(1 for r in done if r.get(k))
    L = []
    L.append("# 평가셋 검증표 — 기계가 무엇을 했나")
    L.append("")
    L.append("`scripts/testset_verify.py` 산출. 사용자 결정(2026-11-15): 되돌리지 않는다,")
    L.append("사람이 전부 검증한다. 이 표는 **어디를 봐야 하는지**만 짚는다.")
    L.append("")
    L.append("## 어떻게 기계 몫만 가렸나")
    L.append("")
    L.append("`room.polygon_parsed` 는 파싱 원본이라 거기서 지금까지의 차이에는 **사람")
    L.append("작업이 섞인다**(처음에 그렇게 쟀고 틀렸다). 대신 오늘 폴리곤을 민 단계마다")
    L.append("직전 전수 백업이 있어 스냅샷을 연쇄로 비교했다:")
    L.append("")
    L.append("| 구간 | 돌아간 것 | 기계 몫인가 |")
    L.append("|---|---|---|")
    L.append("| 17:08 → 17:10 | 직사각형 복원 | 정확 |")
    L.append("| 17:10 → 19:25 | 턱 메우기 (+역할 단계) | 사람 작업이 끼었을 수 있다 → 표시 |")
    L.append("| 19:25 → 20:38 | **벽선 세우기** | 정확 (그 사이 다른 것 없음) |")
    L.append("| 20:38 → 지금 | `rebuild_links` | 폴리곤 미접촉 |")
    L.append("")
    L.append("거리는 **하우스도르프 거리**다 — 옛 테두리에서 새 테두리까지 가장 먼 거리.")
    L.append("기준선은 **250mm(내벽 한 장)**, 축척 없는 도면은 15px.")
    L.append("역할·삭제는 방에 박힌 도장(`role_before`/`role_src`/`meta.deleted_rooms`)이다.")
    L.append("")
    L.append("## 한눈에")
    L.append("")
    L.append("| | 도면 | 방 |")
    L.append("|---|---|---|")
    L.append("| 전체 | %d | |" % len(recs))
    L.append("| 보정됨 | %d | |" % len(done))
    L.append("| **미보정 — 당신 몫** | **%d** | |" % len(todo))
    L.append("| 기계가 역할을 **추론**해 바꿈 | %d | %d |" % (P("기계추론"), S("기계추론")))
    L.append("| 표기통일 (화장실→욕실 등, 당신 지시) | %d | %d |" % (P("표기통일"), S("표기통일")))
    L.append("| 글자판독 (도면 인쇄 글자) | %d | %d |" % (P("글자판독"), S("글자판독")))
    L.append("| 방 삭제 | %d | %d |" % (P("삭제"), S("삭제")))
    L.append("| 기계가 폴리곤을 민 방 | %d | %d |" % (P("기계가민방"), S("기계가민방")))
    L.append("| 그중 250mm 이상 | %d | %d |" % (P("그중250mm이상"), S("그중250mm이상")))
    L.append("| 겹침 0.3m² 이상 남음 | %d | |" % P("겹침쌍"))
    L.append("| 턱 구간에 당신 작업이 섞임 | %d | |" % P("사람작업섞인구간"))
    L.append("")
    L.append("## 1. 미보정 %d장 — 당신이 할 일" % len(todo))
    L.append("")
    L.append("기계가 손댄 적 없다(`edits/` 파일 자체가 없다). P2 남은 몫이다.")
    L.append("")
    for r in todo:
        L.append("- %s%s" % (r["plan_id"], " · 승인" if r["승인"] else ""))
    L.append("")
    L.append("## 2. 눈으로 봐야 하는 것 (점수 높은 것부터)")
    L.append("")
    L.append("점수 = 기계추론 역할×5 + 삭제×5 + 겹침쌍×2 + 250mm 이상 밀린 방×2")
    L.append("+ 표기통일×1 + (당신 작업이 섞인 구간이면 3).")
    L.append("")
    for r in done:
        if r["점수"] <= 0:
            continue
        L.append("### %s · %s%s" % (r["점수"], r["plan_id"],
                 " · **승인본**" if r["승인"] else ""))
        L.append("")
        bits = ["방 %d" % r["방수"]]
        if r["사람흔적"]:
            bits.append("사람 흔적 %s" % r["사람흔적"])
        L.append(" · ".join(bits))
        L.append("")
        for c in r["_role_ch"]:
            L.append(("- 역할 **방%s %s → %s** (%s) %s" % (c["방"], c["전"], c["후"],
                      c["근거"], c["규칙"])).rstrip())
        for c in r["_dels"]:
            L.append("- 삭제 **방%s %s%s** — %s" % (c["방"], c["역할"],
                     " %sm²" % c["면적_m2"] if c["면적_m2"] is not None else "", c["이유"]))
        for c in r["_rests"]:
            L.append("- 복원 방%s — %s" % (c["방"], c["이유"]))
        for c in r["_ovp"][:5]:
            v = "%sm²" % c["겹침_m2"] if c.get("겹침_m2") is not None \
                else "%spx²" % c.get("겹침_px")
            L.append("- 겹침 방%s (%s) **%s**" % (c["방쌍"], c["역할"], v))
        for s in r["_steps"]:
            tag = "" if s["정확"] else " ⚠ 이 구간엔 당신 작업이 끼었을 수 있다"
            bigs = [d for d in s["상세"] if big(d)]
            if bigs:
                L.append("- **%s** — 250mm 이상 %d방%s" % (s["단계"], len(bigs), tag))
                for d in bigs[:5]:
                    L.append("    - 방%s %s **%s** (%s)" % (d["방"], d["역할"],
                             dist(d), area(d)))
                if len(s["상세"]) > len(bigs):
                    L.append("    - 나머지 %d방은 250mm 미만" % (len(s["상세"]) - len(bigs)))
            else:
                L.append("- %s — %d방, 전부 250mm 미만%s" % (s["단계"], s["방수"], tag))
        if r["_mixed"]:
            L.append("- ⚠ 당신이 17:10~19:25 에 이 도면을 열었다(%s) — 턱 구간 수치에"
                     " 당신 작업이 섞여 있다" % ", ".join(r["_mixed"]))
        L.append("")
    L.append("## 3. 점수 0 — 작게만 움직인 도면")
    L.append("")
    L.append("| plan_id | 승인 | 방 | 기계가민방 | 최대밀림 | 겹침쌍 |")
    L.append("|---|---|---|---|---|---|")
    for r in done:
        if r["점수"] > 0:
            continue
        mx = "-"
        if r["최대밀림_mm"] is not None:
            mx = "%smm" % r["최대밀림_mm"]
        elif r["최대밀림_px"] is not None:
            mx = "%spx" % r["최대밀림_px"]
        L.append("| %s | %s | %d | %d | %s | %d |" % (r["plan_id"], r["승인"] or "",
                 r["방수"], r["기계가민방"], mx, r["겹침쌍"]))
    L.append("")
    open(OUT_MD, "w", encoding="utf-8").write("\n".join(L) + "\n")

    print("도면 %d · 보정됨 %d · 미보정 %d" % (len(recs), len(done), len(todo)))
    print("기계추론 역할 %d장/%d방 · 표기통일 %d/%d · 글자판독 %d/%d · 삭제 %d/%d"
          % (P("기계추론"), S("기계추론"), P("표기통일"), S("표기통일"),
             P("글자판독"), S("글자판독"), P("삭제"), S("삭제")))
    print("기계가 민 방 %d장/%d방 · 250mm 이상 %d장/%d방 · 겹침 남은 도면 %d"
          % (P("기계가민방"), S("기계가민방"), P("그중250mm이상"),
             S("그중250mm이상"), P("겹침쌍")))
    print("당신 작업이 섞인 구간 있는 도면 %d" % P("사람작업섞인구간"))
    print(OUT_CSV)
    print(OUT_MD)


if __name__ == "__main__":
    main()

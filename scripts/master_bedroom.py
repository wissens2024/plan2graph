#!/usr/bin/env python3
"""master_bedroom — **안방을 복원한다.** 침실 중 전용 욕실을 가진 방이 안방이다.

사용자(2026-11-15): *"안방도 없는 것이 있어. 침실1이고 드레스룸·파우더룸을 통해
욕실을 가지고 있으면 안방이야. 이게 한국 문화에서는 중요한 포인트거든."*
그리고 *"욕실 하나가 공용으로 사용하는 작은 집"* 은 안방 개념을 넣지 않는다.

규칙 (승인 도면으로 검증했다 — 아래 --gold)
    안방 = 침실 중 전용 욕실을 가진 방. 단 집에 욕실이 2개 이상이어야 한다.
    전용 = 그 침실을 막고 BFS 했을 때, 욕실이 든 조각이 공용부에 닿지 않는다.
           공용부 = {거실, 복도, 현관, 주방, 전실, 계단실, 엘리베이터홀, 엘리베이터}
           중간방의 역할은 묻지 않는다(드레스룸·파우더룸·알파룸 무엇이든).
    욕실계 = {욕실, 화장실, 전용욕실, 전용화장실}  (①단계 통일 뒤에는 욕실로 모인다)
    엣지는 via in {door, open, None} 만 쓴다 — 창은 통로가 아니다.

⚠ **역할 열거로 중간방을 박는 방식은 틀렸다.** 그 방식은 162ceade_u1(중간방이
알파룸)과 1314cee9_u0(욕실 뒤에 드레스룸)을 놓쳤다. 위의 BFS 정의가 둘 다 잡는다.

적용 범위 — 세 축으로만 가른다
  자동 승격   안방 0 + 전용욕실 침실이 **1개** -> 그 침실을 안방으로
  보류·보고   후보가 여럿 · 층평면도(현관 != 1) · 문 2개 이하(연결층이 비어 판정 불가)
  금지        강등. "욕실 1개인데 안방 있음" 을 침실로 내리는 것. 사용자가 샘플을
              직접 열어 확인한 결과 강등 건이 아니라 **공용 욕실이 데이터에서 빠진 것**
              이었다. 그래서 욕실 누락 의심 목록으로만 뽑는다.

출처 도장(§8.12): role_src="machine_master" · role_before="침실" ·
  meta.role_fix_at · provenance.roles="machine_normalize"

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

BATH = {"욕실", "화장실", "전용욕실", "전용화장실"}
PUBLIC = {"거실", "복도", "현관", "주방", "전실", "계단실", "엘리베이터홀", "엘리베이터"}
BEDS = ("침실", "안방")


def load(pid):
    g = json.load(open(os.path.join(EDITS, pid + ".json"), encoding="utf-8"))
    R = {str(k): v for k, v in (g.get("rooms") or {}).items()}
    adj = collections.defaultdict(set)
    for e in (g.get("edges") or []):
        a, b = str(e.get("from")), str(e.get("to"))
        if a in R and b in R and e.get("via") in ("door", "open", None):
            adj[a].add(b)
            adj[b].add(a)
    return g, R, adj


def role(R, x):
    return (R[x].get("role") or "")


def private_baths(R, adj, bed):
    """bed 를 막고 BFS. 공용부에 못 닿는 조각 안의 욕실 = 전용."""
    out = []
    for s in adj[bed]:
        seen = {bed, s}
        st = [s]
        pub = False
        baths = []
        while st:
            x = st.pop()
            if role(R, x) in PUBLIC:
                pub = True
                break
            if role(R, x) in BATH:
                baths.append(x)
            for y in adj[x]:
                if y not in seen:
                    seen.add(y)
                    st.append(y)
        if not pub and baths:
            how = "직접" if role(R, s) in BATH else "%s 경유" % role(R, s)
            out += [(b, how) for b in baths]
    return out


def judge(R, adj):
    """-> (hit | None, 욕실 개수, 욕실 id). hit=None 이면 욕실<2 로 안방 개념 없음."""
    baths = [x for x in R if role(R, x) in BATH]
    beds = [x for x in R if role(R, x) in BEDS]
    if len(baths) < 2:
        return None, len(baths), baths
    hit = [(b, private_baths(R, adj, b)) for b in beds]
    return [(b, c) for b, c in hit if c], len(baths), baths


def classify(pid):
    """한 도면 -> (축, 상세dict)"""
    g, R, adj = load(pid)
    ne = sum(1 for r in R.values() if (r.get("role") or "") == "현관")
    ndoor = len(g.get("doors") or [])
    mas = sorted(x for x in R if role(R, x) == "안방")
    hit, nb, baths = judge(R, adj)
    d = {"plan_id": pid, "n_bath": nb, "n_entrance": ne, "n_door": ndoor,
         "master_now": mas, "cand": [], "why": {}}
    if hit is None:
        if mas:
            pb = {m: private_baths(R, adj, m) for m in mas}
            others = [x for x in R if role(R, x) == "침실"]
            only_master = (nb == 1 and any(pb.values())
                           and not any(private_baths(R, adj, o) for o in others))
            d["why"] = {m: (c[0][1] if c else "-") for m, c in pb.items()}
            d["n_other_bed"] = len(others)
            return ("욕실누락의심" if only_master else "욕실1개인데안방있음"), d
        return "욕실1개이하", d
    pick = sorted(b for b, _ in hit)
    d["cand"] = pick
    d["why"] = {b: c[0][1] for b, c in hit}
    if mas and pick == mas:
        return "일치", d
    if ne != 1:
        return "보류:층평면도", d
    if not mas:
        if len(pick) == 1:
            # 연결층이 비면 "공용부에 안 닿는다"가 근거가 아니라 **기록 누락**이 된다.
            # 실측(2026-11-15 전수 385건): 문 3~4개뿐인 도면 32건이 그 꼴이다.
            if ndoor <= 2:
                return "보류:문2개이하", d
            if ndoor <= 4:
                return "보류:문4개이하", d
            # 발코니·기타를 거쳐 욕실에 닿는 것은 전용 욕실 구조가 아니다
            # (발코니는 사적 통로가 아니고, 기타는 벽·샤프트일 수 있다). 실측 4건.
            if d["why"].get(pick[0], "").split()[0] in ("발코니", "기타"):
                return "보류:경유가발코니·기타", d
            return "자동승격", d
        if pick:
            return "보류:후보여럿", d
        return "안방0·전용욕실없음", d
    ex = [b for b in pick if role(R, b) == "침실"]
    ms = [m for m in mas if m not in pick]
    if ex and not ms:
        return "보류:안방외전용침실", d
    if ms and not ex:
        return "보류:안방에전용욕실없음", d
    return "보류:둘다어긋남", d


def promote(pid, rid, stamp, bk=None):
    p = os.path.join(EDITS, pid + ".json")
    g = json.load(open(p, encoding="utf-8"))
    rooms = g.get("rooms") or {}
    k = rid if rid in rooms else (int(rid) if str(rid).isdigit() else rid)
    r = rooms[k]
    if (r.get("role") or "") != "침실":
        return False
    if bk:
        os.makedirs(bk, exist_ok=True)
        shutil.copy(p, os.path.join(bk, pid + ".json"))
    if "role_before" not in r:
        r["role_before"] = r["role"]
    r["role"] = "안방"
    r["role_src"] = "machine_master"
    r["privacy"] = "private"
    r["is_connector"] = False
    g.setdefault("meta", {})["role_fix_at"] = stamp
    g.setdefault("provenance", {})["roles"] = "machine_normalize"
    tmp = p + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(g, f, ensure_ascii=False)
    os.replace(tmp, p)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", action="store_true", help="승인 도면으로 규칙을 검사만 한다")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--out-dir", default=None, help="축별 목록 JSON 을 여기 쓴다")
    a = ap.parse_args()

    if a.gold:
        G = [x["plan_id"] for x in json.load(
            open(os.path.join(ROOT, "data", "gold_plans.json"), encoding="utf-8"))["승인"]]
        bad = 0
        for pid in G:
            axis, d = classify(pid)
            ok = axis in ("일치", "욕실1개이하", "안방0·전용욕실없음")
            bad += not ok
            print(" %-34s 욕실%2d 현관%d 안방%-8s 후보%-8s %-18s %s"
                  % (pid, d["n_bath"], d["n_entrance"], ",".join(d["master_now"]) or "-",
                     ",".join(d["cand"]) or "-", axis, "" if ok else "<= 어긋남"))
        print("\n승인 %d장 중 어긋남 %d장" % (len(G), bad))
        return

    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    pool = sorted(f[:-5] for f in os.listdir(EDITS) if f.endswith(".json"))
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_master") if a.apply else None

    T = collections.Counter()
    buckets = collections.defaultdict(list)
    fail = []
    for pid in pool:
        try:
            axis, d = classify(pid)
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
            continue
        if pid in ex and axis == "자동승격":
            axis = "보류:승인·보호도면"
        T[axis] += 1
        if axis != "일치":
            buckets[axis].append(d)
        if axis == "자동승격" and a.apply:
            try:
                if promote(pid, d["cand"][0], stamp, bk):
                    T["  실제 승격"] += 1
                else:
                    T["  승격 실패(역할이 침실 아님)"] += 1
            except Exception as exc:
                fail.append((pid, type(exc).__name__, str(exc)[:160]))
    print("전수 %d장" % len(pool))
    for k, v in T.most_common():
        print("   %-26s %7d  (%.1f%%)" % (k, v, 100 * v / len(pool)))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    if a.out_dir:
        os.makedirs(a.out_dir, exist_ok=True)
        for k, v in buckets.items():
            json.dump(v, open(os.path.join(a.out_dir, k.replace(":", "_") + ".json"),
                              "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("   목록 -> %s" % a.out_dir)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

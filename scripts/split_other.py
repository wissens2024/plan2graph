#!/usr/bin/env python3
"""split_other — **기타 중 문이 있는 것**을 알파룸·펜트리로 가른다.

사용자 규칙(2026-11-15): *"기타라고 표시한 것 중 **문이 있으면 알파룸 내지는
펜트리**다. 만약 **문/창이 없다면 삭제**해야 한다."*

판별자는 기존 라벨에서 뽑았다(전수 실측 2026-11-15):
  | | n | 중앙 면적 | p90 | 창 없음 | 이웃 상위 |
  | 펜트리 | 27,906 | 2.0 m2 | 4.2 | **97.7%** | 복도 28 · 현관 28 · 주방 13 |
  | 알파룸 |  7,986 | 4.8 m2 | 11.4 | 30.7% | 복도 27 · 발코니 20 · 침실 12 |

규칙: **기타 + 문 있음** -> 창이 있거나 실면적 >= 3.5 m2 면 **알파룸**, 아니면 **펜트리**.
  "문 있음" = 문 레코드가 있거나 via=door 엣지가 있다(§8.16.10 — 문 레코드 없음 != 문 없음).

이 규칙의 정확도는 재 보았다. 라벨이 있는 **문 있는 펜트리·알파룸 18,336개**로 채점:
  **맞춤 85.3%** (펜트리 재현 82.4% · 알파룸 재현 91.2%)
  비교 — 전부 펜트리 66.2% · 전부 알파룸 33.8%
  ⚠ 창 항을 빼고 면적만 쓰면 86.4%(펜트리 84.3 · 알파룸 90.5) 로 **조금 더 낫다**.
     차이가 1.1pp 라 지시받은 규칙을 그대로 쓰되, 이 측정은 남긴다.
  즉 **일곱 개 중 하나는 둘 중 틀린 쪽**이다. 그래서 방마다 `role_conf` 와
  `role_rule` 을 박아 되돌릴 수 있게 한다.

건드리지 않는 것 (목록만 뽑는다 — `--out-holds`)
  · 기타 + 문 없고 창만        -> **실외기실 또는 대피공간**. 면적·이웃이 거의 일치해
                                그래프로 못 가린다(실외기실 2.1/발코니 64% ·
                                대피공간 1.9/발코니 54% · 이 묶음 2.0/발코니 44%).
  · 기타 + 개구부 0 · 엣지 있음 -> 중앙 2.0 m2 로 펜트리와 같고 이웃이 섞여 있다.
  · 기타 + 문0 창0 엣지0        -> 삭제 대상이지만 남은 것은 면적 >= 5 m2 또는 축척
                                미상이라 ②단계 보류 목록에 이미 있다.

출처 도장: role_src="machine_normalize" · role_before="기타" · role_rule · role_conf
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

CUT = 3.5
RULE = "기타+문있음 -> 창있음 또는 실면적>=3.5m2 ? 알파룸 : 펜트리"
CONF = 0.853


def feats(g):
    R = {str(k): v for k, v in (g.get("rooms") or {}).items()}
    dw = collections.Counter()
    ww = collections.Counter()
    deg = collections.Counter()
    for e in (g.get("edges") or []):
        a, b = str(e.get("from")), str(e.get("to"))
        if a not in R or b not in R:
            continue
        deg[a] += 1
        deg[b] += 1
        for x in (a, b):
            if e.get("via") == "door":
                dw[x] += 1
            elif e.get("via") == "window":
                ww[x] += 1
    for d in (g.get("doors") or []):
        for x in (d.get("connects") or []):
            dw[str(x)] += 1
    for w in (g.get("windows") or []):
        ww[str(w.get("belongs_to"))] += 1
    return R, dw, ww, deg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", default=None)
    ap.add_argument("--exclude-file", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--out-holds", default=None)
    a = ap.parse_args()
    ex = set()
    if a.exclude_file and os.path.exists(a.exclude_file):
        ex = {l.strip() for l in open(a.exclude_file, encoding="utf-8") if l.strip()}
    stamp = a.stamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bk = os.path.join(BK, stamp + "_splitother") if a.apply else None

    T = collections.Counter()
    done, holds = [], []
    fail = []
    for f in sorted(os.listdir(EDITS)):
        if not f.endswith(".json"):
            continue
        pid = f[:-5]
        p = os.path.join(EDITS, f)
        try:
            g = json.load(open(p, encoding="utf-8"))
            R, dw, ww, deg = feats(g)
        except Exception as exc:
            fail.append((pid, type(exc).__name__, str(exc)[:160]))
            continue
        hit = []
        for rid, r in R.items():
            if (r.get("role") or "") != "기타":
                continue
            ar = r.get("area_m2")
            base = {"plan_id": pid, "room": rid, "area_m2": ar,
                    "n_door": dw[rid], "n_win": ww[rid], "n_edge": deg[rid]}
            if dw[rid]:
                new = "알파룸" if (ww[rid] or (ar or 0) >= CUT) else "펜트리"
                base.update({"to": new, "rule": RULE, "conf": CONF,
                             "why": "문 %d개 -> %s (창 %d · 면적 %s)"
                                    % (dw[rid], new, ww[rid], ar)})
                if pid in ex:
                    base["hold"] = "승인(gold)·보호 도면"
                    holds.append(base)
                    T["보류:승인·보호"] += 1
                    continue
                if ar is None and not ww[rid]:
                    base["hold"] = "축척 없어 실면적 미상 + 창도 없다 — 면적 기준을 못 건다"
                    holds.append(base)
                    T["보류:면적미상"] += 1
                    continue
                hit.append((rid, new))
                T["기타 -> " + new] += 1
                done.append(base)
            elif ww[rid]:
                base["hold"] = "문 없고 창만 — 실외기실 또는 대피공간. 그래프로 못 가린다"
                holds.append(base)
                T["보류:문없고창만"] += 1
            elif deg[rid]:
                base["hold"] = "개구부 0 인데 엣지 있음 — 펜트리와 면적이 같고 이웃이 섞인다"
                holds.append(base)
                T["보류:개구부0엣지있음"] += 1
            else:
                base["hold"] = "문0 창0 엣지0 — 삭제 대상이나 ②단계 보류 사유(면적·축척)가 걸려 있다"
                holds.append(base)
                T["보류:문0창0엣지0"] += 1
        if hit and a.apply:
            os.makedirs(bk, exist_ok=True)
            shutil.copy(p, os.path.join(bk, f))
            rooms = g["rooms"]
            for rid, new in hit:
                k = rid if rid in rooms else (int(rid) if rid.isdigit() else rid)
                r = rooms[k]
                if "role_before" not in r:
                    r["role_before"] = r.get("role")
                r["role"] = new
                r["role_src"] = "machine_normalize"
                r["role_rule"] = RULE
                r["role_conf"] = CONF
                r["privacy"] = PRIVACY.get(new, "other")
                r["is_connector"] = new in CONNECTOR_ROLES
            g.setdefault("meta", {})["role_fix_at"] = stamp
            g.setdefault("provenance", {})["roles"] = "machine_normalize"
            tmp = p + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(g, fh, ensure_ascii=False)
            os.replace(tmp, p)
    for k, v in T.most_common():
        print("   %-24s %6d" % (k, v))
    print("   실패 %d건" % len(fail))
    for t in fail[:10]:
        print("      %s %s %s" % t)
    if a.out:
        json.dump(done, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if a.out_holds:
        json.dump(holds, open(a.out_holds, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    print("[드라이런] --apply 로 적용" if not a.apply else "적용 완료 · 백업 -> %s" % bk)


if __name__ == "__main__":
    main()

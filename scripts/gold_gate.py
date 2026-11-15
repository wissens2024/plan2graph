#!/usr/bin/env python3
"""gold_gate — 승인 43장의 **확정값이 지금도 파일에 살아 있나**를 전수 대조한다.

개수가 아니라 내용이다(다른 세션 요청): forbid 쌍은 엣지가 없어야 하고, force 쌍은
그 종류로 있어야 하고, 확정 문은 그 자리에 그 방 쌍을 이어야 한다.

읽기 전용.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = "/home/ju/plan2graph"
E = os.path.join(ROOT, "data/staging/corrected/edits")
OVR = os.path.join(ROOT, "data/link_overrides.json")
GOLD = os.path.join(ROOT, "data/gold_plans.json")
TOL = 40.0   # px - 문 자리 일치 허용. 벽 두께(250mm ~ 15px) 보다 넉넉히


def main():
    o = json.load(open(OVR, encoding="utf-8"))
    gj = json.load(open(GOLD, encoding="utf-8")).get("승인") or []
    gold = [(e.get("plan_id") if isinstance(e, dict) else e) for e in gj]

    bad = []
    tally = {"forbid": [0, 0], "force": [0, 0], "doors": [0, 0],
             "drop_doors": [0, 0], "windows": [0, 0]}
    for pid in gold:
        ov = o.get(pid)
        f = os.path.join(E, pid + ".json")
        if ov is None:
            bad.append((pid, "override 없음", ""))
            continue
        if not os.path.exists(f):
            bad.append((pid, "edits 파일 없음", ""))
            continue
        g = json.load(open(f, encoding="utf-8"))
        rooms = {str(k) for k in (g.get("rooms") or {})}
        edges = g.get("edges") or []
        ev = {}
        for e in edges:
            a, b = str(e.get("from")), str(e.get("to"))
            ev[(a, b)] = ev[(b, a)] = e.get("via")
        doors = g.get("doors") or []
        wins = g.get("windows") or []

        for pair in (ov.get("forbid") or []):
            a, b = str(pair[0]), str(pair[1])
            tally["forbid"][1] += 1
            if a not in rooms or b not in rooms:
                continue          # 방이 삭제됐으면 금지도 성립한다
            if (a, b) in ev:
                bad.append((pid, "forbid 인데 엣지 있음", "%s-%s via=%s" % (a, b, ev[(a, b)])))
            else:
                tally["forbid"][0] += 1

        for t in (ov.get("force") or []):
            a, b = str(t[0]), str(t[1])
            via = t[2] if len(t) > 2 else None
            tally["force"][1] += 1
            if a not in rooms or b not in rooms:
                bad.append((pid, "force 인데 방이 없음", "%s-%s" % (a, b)))
                continue
            if (a, b) not in ev:
                bad.append((pid, "force 인데 엣지 없음", "%s-%s(%s)" % (a, b, via)))
            elif via and ev[(a, b)] != via:
                bad.append((pid, "force 종류 다름", "%s-%s %s!=%s" % (a, b, ev[(a, b)], via)))
            else:
                tally["force"][0] += 1

        for d in (ov.get("doors") or []):
            tally["doors"][1] += 1
            px, py = (d.get("pos") or [None, None])[:2]
            want = [str(x) for x in (d.get("rooms") or [])]
            hit = None
            for dd in doors:                      # id 가 먼저다 - 보존되는 값이다
                if str(dd.get("id")) == str(d.get("id")):
                    hit = dd
                    break
            if hit is None:
                for dd in doors:
                    p = dd.get("position") or dd.get("pos") or []
                    if len(p) < 2 or px is None:
                        continue
                    if abs(float(p[0]) - px) <= TOL and abs(float(p[1]) - py) <= TOL:
                        hit = dd
                        break
            if hit is None:
                bad.append((pid, "확정 문이 그 자리에 없음",
                            "%s pos=%s" % (d.get("id"), d.get("pos"))))
                continue
            got = [str(x) for x in (hit.get("connects") or []) if x is not None]
            if d.get("to_outside"):
                ok = (sorted(got) == sorted(want)) or hit.get("to_outside") \
                    or ("outside" in [str(x) for x in (hit.get("connects") or [])])
            else:
                ok = sorted(got) == sorted(want)
            if not ok:
                bad.append((pid, "확정 문 connects 다름",
                            "%s 원함%s 실제%s" % (d.get("id"), want, got)))
            else:
                tally["doors"][0] += 1

        for did in (ov.get("drop_doors") or []):
            tally["drop_doors"][1] += 1
            still = [dd for dd in doors if str(dd.get("id")) == str(did)]
            if still:
                bad.append((pid, "지우라 한 문이 아직 있음", str(did)))
            else:
                tally["drop_doors"][0] += 1

        for w in (ov.get("windows") or []):
            tally["windows"][1] += 1
            px, py = (w.get("pos") or [None, None])[:2]
            want = [str(x) for x in (w.get("rooms") or [])]
            hit = None
            for ww in wins:
                if str(ww.get("id")) == str(w.get("id")):
                    hit = ww
                    break
            if hit is None:
                for ww in wins:
                    p = ww.get("position") or ww.get("pos") or []
                    if len(p) < 2 or px is None:
                        continue
                    if abs(float(p[0]) - px) <= TOL and abs(float(p[1]) - py) <= TOL:
                        hit = ww
                        break
            if hit is None:
                bad.append((pid, "확정 창이 그 자리에 없음", str(w.get("id"))))
                continue
            got = [str(hit.get("belongs_to"))] if hit.get("belongs_to") is not None else []
            if want and got and got[0] not in want:
                bad.append((pid, "확정 창 belongs_to 다름",
                            "%s 원함%s 실제%s" % (w.get("id"), want, got)))
            else:
                tally["windows"][0] += 1

    print("승인 %d장 확정값 전수 대조" % len(gold))
    for k, (ok, n) in tally.items():
        print("   %-12s %d/%d" % (k, ok, n))
    print("\n어긋남 %d건" % len(bad))
    for pid, why, det in bad:
        print("   %s · %s · %s" % (pid, why, det))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

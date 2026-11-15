"""알바 보정 클로징 — 기준선(알바 종료 시점 edits/) 가상 인덱스를 만든다.

왜 필요한가. 2026-11-13~14 에 우리가 edits/ 를 전수로 덮었다(snap_axis ·
rebuild_links · snap_doors · fix_openings). 그래서 지금 edits/ 로 §8.2 표를
재현하면 알바 몫이 아니라 알바+우리 기계 가 나온다.

다행히 우리 스크립트는 파일을 고치기 전에 원본을 _manual_backup/<ts>_<op>/ 로
복사한다(전파 도구는 _dedup_backup/<ts>_<group>/). 따라서 **각 도면의 가장 이른
사후-컷오프 백업본 = 우리가 그 도면을 처음 건드리기 직전 상태 = 알바 종료 상태**다.

컷오프 = 2026-11-09 (§8 회계를 측정한 커밋 1e332e23c 가 2026-11-08 19:04).
그 이전 백업은 알바 작업 도중의 상태라 쓰면 알바 작업을 되돌리게 된다.

산출: data/alba_closing_baseline_index.json
  { "plan_id": {"src": "<상대경로>", "dir": "<백업 디렉터리명>"} , ... }
읽기 전용. 복사/이동 없음 — 경로만 가리킨다.
"""
from __future__ import annotations
import json, os, sys, collections

ROOT = "/home/ju/plan2graph"
CORR = os.path.join(ROOT, "data/staging/corrected")
EDITS = os.path.join(CORR, "edits")
CUTOFF = "20261109"
OUT = os.path.join(ROOT, "data/alba_closing_baseline_index.json")

def scan(parent):
    dirs = []
    for e in os.scandir(parent):
        if e.is_dir() and e.name[:8] >= CUTOFF and e.name[:4] == "2026":
            dirs.append(e.name)
    return sorted(dirs)

best = {}            # plan -> (dirname, relpath)
dir_first = collections.Counter()   # dirname -> plans for which it is earliest
dir_size = {}
for parent, tag in ((os.path.join(CORR, "_manual_backup"), "_manual_backup"),
                    (os.path.join(CORR, "_dedup_backup"), "_dedup_backup")):
    for d in scan(parent):
        files = [f.name for f in os.scandir(os.path.join(parent, d)) if f.name.endswith(".json")]
        dir_size["%s/%s" % (tag, d)] = len(files)
        for f in files:
            pid = f[:-5]
            key = (d, "%s/%s/%s" % (tag, d, f))
            if pid not in best or d < best[pid][0]:
                best[pid] = key

pid_e = sorted(e.name[:-5] for e in os.scandir(EDITS) if e.name.endswith(".json"))
missing = [p for p in pid_e if p not in best]
extra = [p for p in best if p not in set(pid_e)]

index = {}
for p in pid_e:
    if p in best:
        d, rel = best[p]
        index[p] = {"src": "data/staging/corrected/" + rel, "dir": d}
    else:
        index[p] = {"src": "data/staging/corrected/edits/%s.json" % p, "dir": "CURRENT(no-backup)"}
    dir_first[index[p]["dir"]] += 1

json.dump(index, open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
print("edits 파일 %d · 기준선 백업에서 %d · 백업 없음(현재본 사용) %d"
      % (len(pid_e), len(pid_e) - len(missing), len(missing)))
print("백업에만 있고 지금 edits 에 없는 plan: %d" % len(extra))
print("-- 기준선 출처 디렉터리 상위 20 --")
for d, n in dir_first.most_common(20):
    print("  %-34s %6d" % (d, n))
print("-- 백업 없는 plan (최대 40개) --")
for p in missing[:40]:
    print("   ", p)
print("[json]", OUT)

"""알바 보정 클로징 — §8.9 IAA 를 '알바 종료 기준선'에서 다시 잰다.

`scripts/iaa_duplicates.py` 는 `corrected/edits` 를 직접 읽는다. 그 디렉터리는
2026-11-13~14 우리 전수 작업으로 덮였으므로, 지금 돌리면 §8.9(2026-11-09 측정)와
같은 값이 나올 수 없다. 이 래퍼는 같은 로직을 **기준선 파일**(alba_baseline_index)
로 돌린다. 원 스크립트를 수정하지 않는다.

usage:
  python -I scripts/alba_closing_iaa.py              # 기준선(알바 종료)
  python -I scripts/alba_closing_iaa.py --arm current  # 현재 edits (대조)
"""
from __future__ import annotations
import importlib.util, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "scripts", "iaa_duplicates.py")
INDEX = os.path.join(ROOT, "data", "alba_closing_baseline_index.json")
SENT = "<<BASELINE>>"

argv = sys.argv[1:]
arm = "baseline"
if "--arm" in argv:
    i = argv.index("--arm")
    arm = argv[i + 1]
    del argv[i:i + 2]

spec = importlib.util.spec_from_file_location("iaa_src", SRC)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

if arm == "baseline":
    idx = json.load(open(INDEX, encoding="utf-8"))
    orig = mod.jread

    def jread(path):
        if path.startswith(SENT):
            pid = os.path.basename(path)[:-5]
            e = idx.get(pid)
            return orig(os.path.join(ROOT, e["src"])) if e else None
        return orig(path)

    mod.EDITS = SENT
    mod.jread = jread
    # §8 회계와 같은 gated 목록(오매칭 171장 제외 전)
    old = os.path.join(ROOT, "data/staging/korean_gated_ids.json.bak_20261113_115353")
    if os.path.exists(old):
        mod.GATED = old

print("[arm] %s  (edits=%s)" % (arm, mod.EDITS), flush=True)
sys.argv = ["iaa_duplicates.py"] + argv
mod.main()

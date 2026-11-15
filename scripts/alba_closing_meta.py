"""알바 보정 클로징 — 메타 전용 측정(§8.1 커버리지 · §8.3 축척 분포 · 주거형태 · 전파 시각).

무거운 기하를 건드리지 않고 meta 만 읽는다. 기준선(알바 종료)과 현재 edits 를
같은 기준으로 센다. 읽기 전용.

산출: data/alba_closing_meta.json
"""
from __future__ import annotations
import json, os, collections

ROOT = "/home/ju/plan2graph"
PARSED = os.path.join(ROOT, "data/staging/parsed/graphs")
EDITS = os.path.join(ROOT, "data/staging/corrected/edits")
INDEX = os.path.join(ROOT, "data/alba_closing_baseline_index.json")
CUTOFF_DIR = "20261113_190530"
OUT = os.path.join(ROOT, "data/alba_closing_meta.json")


def ids(path, key="ids"):
    d = json.load(open(path, encoding="utf-8"))
    return set(d[key] if isinstance(d, dict) else d)


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def q(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 2)


def scan(paths, gated):
    acc = {"n": 0, "scale": 0, "prop": 0, "direct": 0,
           "house": collections.Counter(), "house_direct": collections.Counter(),
           "scale_source": collections.Counter(), "scope": collections.Counter(),
           "prop_at": collections.Counter(), "notes": 0, "review": 0}
    sc_all, sc_gated_unit = [], []
    for pid, p in paths.items():
        try:
            g = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        m = g.get("meta") or {}
        acc["n"] += 1
        s = g.get("scale_mm_per_px") or m.get("scale_mm_per_px")
        prop = bool(m.get("propagated"))
        acc["prop"] += int(prop)
        acc["direct"] += int(not prop)
        acc["house"][m.get("house_type") or "?"] += 1
        if not prop:
            acc["house_direct"][m.get("house_type") or "?"] += 1
        acc["scope"][m.get("plan_scope") or "?"] += 1
        if m.get("notes"):
            acc["notes"] += 1
        if m.get("review_status"):
            acc["review"] += 1
        if s:
            acc["scale"] += 1
            acc["scale_source"][str(m.get("scale_source") or "미기록")] += 1
            sc_all.append(float(s))
            if pid in gated and (m.get("plan_scope") == "unit"):
                sc_gated_unit.append(float(s))
        if m.get("propagated_at"):
            acc["prop_at"][str(m["propagated_at"])[:6]] += 1
    out = {k: (dict(v.most_common()) if isinstance(v, collections.Counter) else v)
           for k, v in acc.items()}
    out["pct_scale"] = pct(acc["scale"], acc["n"])
    out["scale_all"] = {"n": len(sc_all), "p5": q(sc_all, .05), "median": q(sc_all, .5),
                        "p95": q(sc_all, .95)}
    out["scale_gated_unit"] = {"n": len(sc_gated_unit), "p5": q(sc_gated_unit, .05),
                               "median": q(sc_gated_unit, .5), "p95": q(sc_gated_unit, .95)}
    return out


idx = json.load(open(INDEX, encoding="utf-8"))
pool = sorted(p for p, v in idx.items() if v["dir"][:15] <= CUTOFF_DIR)
late = sorted(p for p, v in idx.items() if v["dir"][:15] > CUTOFF_DIR)
parsed_all = set(e.name[:-5] for e in os.scandir(PARSED) if e.name.endswith(".json"))
pool = [p for p in pool if p in parsed_all]

G8 = ids(os.path.join(ROOT, "data/staging/korean_gated_ids.json.bak_20261113_115353"))
C8 = ids(os.path.join(ROOT, "data/staging/korean_clean_ids.json.bak_20261113_115353"))
G_now = ids(os.path.join(ROOT, "data/staging/korean_gated_ids.json"))
C_now = ids(os.path.join(ROOT, "data/staging/korean_clean_ids.json"))

base_paths = {p: os.path.join(ROOT, idx[p]["src"]) for p in pool}
cur_paths = {p: "%s/%s.json" % (EDITS, p) for p in pool}

base = scan(base_paths, G8)
cur = scan(cur_paths, G_now)

poolset = set(pool)
direct_base = set(p for p in pool
                  if not (json.load(open(base_paths[p], encoding="utf-8")).get("meta") or {}).get("propagated"))

cov = {
    "parsed_total": len(parsed_all),
    "baseline_pool": len(pool),
    "baseline_direct": len(direct_base),
    "unedited": len(parsed_all) - len(pool),
    "clean_v8": {"total": len(C8), "edited": len(C8 & poolset),
                 "pct": pct(len(C8 & poolset), len(C8))},
    "gated_v8": {"total": len(G8), "edited": len(G8 & poolset),
                 "pct": pct(len(G8 & poolset), len(G8)),
                 "direct": len(G8 & direct_base),
                 "pct_direct": pct(len(G8 & direct_base), len(G8))},
    "clean_now": {"total": len(C_now), "edited": len(C_now & poolset),
                  "pct": pct(len(C_now & poolset), len(C_now))},
    "gated_now": {"total": len(G_now), "edited": len(G_now & poolset),
                  "pct": pct(len(G_now & poolset), len(G_now)),
                  "direct": len(G_now & direct_base),
                  "pct_direct": pct(len(G_now & direct_base), len(G_now))},
    "files_after_cutoff": late,
}

out = {"cutoff_dir": CUTOFF_DIR, "coverage": cov, "baseline": base, "current": cur}
json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(json.dumps(cov, ensure_ascii=False, indent=1))
for tag, a in (("기준선", base), ("현재", cur)):
    print("[%s] n=%d 축척 %s%% (source %s) 전파 %d 직접 %d" %
          (tag, a["n"], a["pct_scale"], a["scale_source"], a["prop"], a["direct"]))
    print("    주거형태 %s / 직접 %s" % (a["house"], a["house_direct"]))
    print("    scope %s" % a["scope"])
    print("    축척 전체 %s · gated·unit %s" % (a["scale_all"], a["scale_gated_unit"]))
    print("    전파 시각(연월) %s · notes %d · review_status %d" % (a["prop_at"], a["notes"], a["review"]))
print("[json]", OUT)

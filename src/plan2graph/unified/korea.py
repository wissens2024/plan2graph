"""Korean corrected plans (g-0.4, data/staging/corrected/edits) → unified schema u-0.1.  READ-ONLY on edits.

Re-runnable by design: staff correction is still going on, so this reads the live edits every time and rewrites
data/staging/unified/korea/ from scratch — no manual step is ever repeated.
Units: px × scale_mm_per_px / 1000 → m. Plans without a scale keep pixel coordinates (meta.units = "px").
Duplicates: meta.dup_group = representative plan in data/staging/same_drawing_groups.csv (fixed same-drawing
criterion, DATA.md §8.21). Excluded plans (meta.excluded) are skipped.
AI-Hub derived data: internal use; redistribution only under AI-Hub/NIA approval.

Usage: python -m plan2graph.unified.korea [--limit N] [--out DIR]
"""
import argparse, csv, datetime, json, os, shutil
from collections import Counter, defaultdict

from plan2graph.unified import SCHEMA_VERSION
from plan2graph.unified.roles import unify

ROOT = os.path.expanduser("~/plan2graph")
EDITS = os.path.join(ROOT, "data/staging/corrected/edits")
GROUPS = os.path.join(ROOT, "data/staging/same_drawing_groups.csv")
GATED = os.path.join(ROOT, "data/staging/korean_gated_ids.json")
GOLD = os.path.join(ROOT, "data/gold_plans.json")
OUT = os.path.join(ROOT, "data/staging/unified/korea")


def _pt(p, k):
    return [round(p[0] * k, 3), round(p[1] * k, 3)]


def _ring(poly, k):
    c = [tuple(q) for q in poly]
    if len(c) > 1 and c[0] == c[-1]:
        c = c[:-1]
    return [_pt(q, k) for q in c]


def convert(g, k, units, dup_group, gated, gold):
    notes = Counter()
    rooms = []
    for rid, r in (g.get("rooms") or {}).items():
        if not r.get("polygon") or len(r["polygon"]) < 3:
            notes["room_without_polygon"] += 1
            continue
        role, family, conf = unify("korea", r.get("role"))
        if conf != "mapped":
            notes["role_unmapped"] += 1
        rr = {"id": str(rid), "role_native": r.get("role"), "role": role, "family": family,
              "polygon": _ring(r["polygon"], k), "shape_source": r.get("shape_source"),
              "edited_by": "human" if r.get("shape_source") == "human_vertex" else "machine"}
        if units == "m" and r.get("area_m2") is not None:
            rr["area_m2"] = r["area_m2"]
        rooms.append(rr)
    walls = []
    for w in g.get("walls") or []:
        tm = w.get("thickness_mm_measured")
        walls.append({"id": w["id"], "segment": [_pt(q, k) for q in w["segment"]], "kind": w.get("type"),
                      "thickness_m": round(tm / 1000, 3) if tm else None,
                      "thickness_source": w.get("thickness_source", "default"),
                      "thickness_default_m": (w.get("thickness_mm") or 0) / 1000,
                      "rooms": [str(x) for x in w.get("rooms") or []]})
    openings = []
    for d in g.get("doors") or []:
        o = {"id": d["id"], "type": "entrance" if d.get("is_entrance") else "door",
             "position": _pt(d["position"], k), "rooms": [str(x) for x in d.get("connects") or []],
             "wall_id": d.get("on_wall"), "source": d.get("source")}
        if d.get("polygon"):
            o["polygon"] = _ring(d["polygon"], k)
        if d.get("width_px"):
            o["width_m" if units == "m" else "width_px"] = round(d["width_px"] * k, 3)
        ori = d.get("orientation") or {}
        if ori.get("hinge") and not d.get("needs_orientation_review"):
            o["hinge"] = _pt(ori["hinge"], k)
            o["swing_dir_deg"] = ori.get("swing_dir_deg")
            o["swing_confidence"] = ori.get("confidence")
            notes["door_with_swing"] += 1
        notes["doors"] += 1
        openings.append(o)
    for w in g.get("windows") or []:
        o = {"id": w["id"], "type": "window", "position": _pt(w["position"], k), "wall_id": w.get("on_wall"),
             "rooms": [str(w["belongs_to"])] if w.get("belongs_to") is not None else []}
        if w.get("width_px"):
            o["width_m" if units == "m" else "width_px"] = round(w["width_px"] * k, 3)
        openings.append(o)
    edges = [{"from": str(e["from"]), "to": str(e["to"]), "via": e.get("boundary") or e.get("via"),
              **({"opening": e["door_id"]} if e.get("door_id") else {})} for e in g.get("edges") or []]
    fixtures = [{"id": f.get("id"), "type": f.get("name"), "category": f.get("category"),
                 "position": _pt(f["position"], k), "room": str(f.get("room_id")), "source": f.get("source")}
                for f in g.get("fixtures") or [] if f.get("position")]
    m = g.get("meta") or {}
    pid = g.get("plan_id") or g.get("unit_id")
    n_h = sum(1 for r in rooms if r["edited_by"] == "human")
    rec = {
        "schema_version": SCHEMA_VERSION,
        "meta": {"dataset": "AIHub-71465-corrected", "source_id": pid, "source_sheet_id": m.get("source_sheet_id"),
                 "country": "KR", "housing_type": m.get("housing_type"), "house_type": m.get("house_type"),
                 "label_schema": "korean-g0.4", "unit": "dwelling", "plan_scope": m.get("plan_scope"),
                 "units": units, "m_per_px": k if units == "m" else None, "scale_source": m.get("scale_source"),
                 "license": "AI-Hub usage policy (NIA) — internal; redistribution only with approval",
                 "attribution": "Source images/labels: AI-Hub dataset 71465, National Information Society Agency (NIA); "
                                "vector correction: this project",
                 "dup_group": dup_group, "in_gated": gated, "gold": gold,
                 "corrected": bool(g.get("corrected")), "review_status": m.get("review_status")},
        "rooms": rooms, "walls": walls, "openings": openings, "edges": edges, "fixtures": fixtures,
        "availability": {"room_polygon": "machine+human", "role": "machine+human", "wall_geometry": "machine",
                         "wall_kind": "machine", "wall_thickness": "measured_partial", "door": "source+machine",
                         "door_swing": "partial", "window": "source+machine", "window_height": "absent",
                         "scale": "human" if units == "m" else "absent", "fixtures": "partial",
                         "edges": "machine+human", "dedup": "grouped"},
        "provenance": {"converter": "plan2graph.unified.korea", "schema": SCHEMA_VERSION,
                       "date": datetime.date.today().isoformat(), "source_file": f"data/staging/corrected/edits/{pid}.json",
                       "source_provenance": g.get("provenance"), "rooms_human_edited": n_h, "notes": dict(notes)},
    }
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    rep_of = {}
    with open(GROUPS, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            rep_of[r["소속도면"]] = r["대표도면"]
    gated = set(json.load(open(GATED))["ids"])
    gold = {e["plan_id"] for e in json.load(open(GOLD))["승인"]}
    fs = sorted(f for f in os.listdir(EDITS) if f.endswith(".json"))
    if a.limit:
        fs = fs[:a.limit]
    tmp = a.out + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    stat, notes, roles, groups = Counter(), Counter(), Counter(), defaultdict(list)
    rows = ["source_id,units,n_rooms,n_human_rooms,n_openings,n_edges,dup_group,in_gated,gold"]
    for f in fs:
        pid = f[:-5]
        try:
            g = json.load(open(os.path.join(EDITS, f), encoding="utf-8"))
        except Exception:
            stat["unreadable"] += 1
            continue
        if (g.get("meta") or {}).get("excluded"):
            stat["skipped_excluded"] += 1
            continue
        s = g.get("scale_mm_per_px") or (g.get("meta") or {}).get("scale_mm_per_px")
        k, units = (float(s) / 1000, "m") if s else (1.0, "px")
        grp = rep_of.get(pid)
        if grp is None:
            stat["no_group_row"] += 1
            grp = pid
        rec = convert(g, k, units, grp, pid in gated, pid in gold)
        stat["converted"] += 1; stat[f"units_{units}"] += 1
        notes.update(rec["provenance"]["notes"])
        for r in rec["rooms"]:
            roles[r["role"]] += 1
        groups[grp].append(pid)
        with open(os.path.join(tmp, f"korea_{pid}.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        rows.append(f"{pid},{units},{len(rec['rooms'])},{rec['provenance']['rooms_human_edited']},"
                    f"{len(rec['openings'])},{len(rec['edges'])},{grp},{int(pid in gated)},{int(pid in gold)}")
    with open(os.path.join(tmp, "_manifest.csv"), "w") as fh:
        fh.write("\n".join(rows) + "\n")
    gated_groups = {grp for grp, ms in groups.items() if any(m in gated for m in ms)}
    rep = {"date": datetime.date.today().isoformat(), **stat, "dup_groups": len(groups),
           "gated_plans": sum(1 for ms in groups.values() for m in ms if m in gated), "gated_groups": len(gated_groups),
           "group_size_hist_top": dict(sorted(Counter(len(v) for v in groups.values()).items())[:12]),
           "notes": dict(notes), "roles": dict(roles.most_common())}
    with open(os.path.join(tmp, "_report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    shutil.rmtree(a.out, ignore_errors=True)
    os.replace(tmp, a.out)
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

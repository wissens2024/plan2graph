"""ResPlan → unified schema u-0.1.  READS data/raw/external/resplan/ResPlan.zip (never modified).

Units: ResPlan coordinates are pixels on a per-plan canvas. Metres per pixel = sqrt(area / inner.area); checked
2026-12-08 on 3,000 plans: door length median 0.99 m (p10 0.90, p90 1.12), wall 0.24 m — net_area gave implausible
bedrooms (7-36 m²) and is not used.
The pickle is loaded with a restricted Unpickler (shapely/numpy/networkx only).

Usage: python -m plan2graph.unified.resplan [--limit N] [--out DIR]
"""
import argparse, datetime, hashlib, io, json, math, os, pickle, sys, zipfile
from collections import Counter

from plan2graph.unified import SCHEMA_VERSION
from plan2graph.unified.roles import unify

ROOT = os.path.expanduser("~/plan2graph")
SRC = os.path.join(ROOT, "data/raw/external/resplan/ResPlan.zip")
OUT = os.path.join(ROOT, "data/staging/unified/resplan")
VIA = {"via_door": "door", "direct": "open", "adjacency": "wall", "via_window": "window"}
ROOM_KEYS = ("living", "bedroom", "bathroom", "kitchen", "balcony", "storage", "veranda", "stair",
             "garden", "parking", "pool")
MIN_EXTRA_M2 = 1.0   # category polygons missing from the graph: keep if >= this, else count as sliver
OPENING_KEYS = {"door": "door", "window": "window", "front_door": "entrance"}
_OK = ("shapely", "numpy", "networkx", "collections", "builtins", "copyreg", "_codecs")
_BAD = {"eval", "exec", "open", "__import__", "getattr", "compile", "input", "breakpoint", "globals", "vars"}


class _Safe(pickle.Unpickler):
    def find_class(self, module, name):
        if module.split(".")[0] in _OK and not (module == "builtins" and name in _BAD):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"blocked global {module}.{name}")


def load(path=SRC):
    with zipfile.ZipFile(path) as z, z.open("ResPlan.pkl") as fh:
        d = _Safe(io.BufferedReader(fh)).load()
    return d if isinstance(d, list) else list(d.values())


def _parts(g):
    if g is None or g.is_empty:
        return []
    return [p for p in getattr(g, "geoms", [g]) if not p.is_empty and p.geom_type == "Polygon"]


def _ring(coords, s):
    c = list(coords)
    if len(c) > 1 and c[0] == c[-1]:
        c = c[:-1]
    return [[round(x * s, 3), round(y * s, 3)] for x, y in c]


def _poly(p, s):
    d = {"polygon": _ring(p.exterior.coords, s)}
    holes = [_ring(i.coords, s) for i in p.interiors]
    if holes:
        d["holes"] = holes
    return d


def _width(p, s):
    r = p.minimum_rotated_rectangle
    c = list(r.exterior.coords)
    a, b = math.dist(c[0], c[1]), math.dist(c[1], c[2])
    return round(max(a, b) * s, 3), round(min(a, b) * s, 3)


def convert(x, src_sha):
    """One ResPlan plan dict → (record, None) or (None, reason)."""
    inner = x.get("inner")
    if inner is None or inner.is_empty or not x.get("area"):
        return None, "no_inner_or_area"
    s = math.sqrt(float(x["area"]) / inner.area)
    G = x.get("graph")
    if G is None:
        return None, "no_graph"
    rooms, notes, alias, seen = [], Counter(), {}, {}
    for n, d in G.nodes(data=True):
        t = d.get("type") or str(n).rsplit("_", 1)[0]
        if t in OPENING_KEYS:
            continue
        ps = _parts(d.get("geometry"))
        if not ps:
            notes["room_without_geometry"] += 1
            continue
        if len(ps) > 1:
            notes["room_multipart_kept_largest"] += 1
        p = max(ps, key=lambda q: q.area)
        key = (t, p.wkb)
        if key in seen:   # source repeats the identical room (seen in bathrooms, 28% of plans): keep one
            alias[str(n)] = seen[key]
            notes["duplicate_room_dropped"] += 1
            continue
        seen[key] = str(n)
        role, family, conf = unify("resplan", t)
        if conf != "mapped":
            notes["role_unmapped"] += 1
        rooms.append({"id": str(n), "role_native": t, "role": role, "family": family, **_poly(p, s),
                      "area_m2": round(p.area * s * s, 2)})
    # The source graph omits some category polygons (veranda/stair/storage/garden/parking mostly, plus small
    # living slivers). Add them as rooms without edges, marked in_graph=False.
    from shapely.geometry import Polygon as _P
    graph_polys = [q if q.is_valid else q.buffer(0) for q in (_P(r["polygon"]) for r in rooms)]
    for key in ROOM_KEYS:
        k = 0
        for p in _parts(x.get(key)):
            pm = _P([(a * s, b * s) for a, b in p.exterior.coords])
            pm = pm if pm.is_valid else pm.buffer(0)
            if any(pm.intersection(q).area > 0.5 * pm.area for q in graph_polys):
                continue
            if pm.area < MIN_EXTRA_M2:
                notes["category_sliver_dropped"] += 1
                continue
            role, family, conf = unify("resplan", key)
            rooms.append({"id": f"{key}_x{k}", "role_native": key, "role": role, "family": family, **_poly(p, s),
                          "area_m2": round(pm.area, 2), "in_graph": False})
            notes["room_added_from_category"] += 1
            k += 1
    room_ids = {r["id"] for r in rooms}
    edges, opening_rooms = [], {}
    seen_e = set()
    for u, v, d in G.edges(data=True):
        u, v = alias.get(str(u), str(u)), alias.get(str(v), str(v))
        if u in room_ids and v in room_ids:
            k = (min(u, v), max(u, v), d.get("type"))
            if u == v or k in seen_e:
                continue
            seen_e.add(k)
            edges.append({"from": u, "to": v, "via": VIA.get(d.get("type"), d.get("type")), "via_native": d.get("type")})
        else:   # room ↔ front_door node: remember which room the entrance opens into
            for a, b in ((u, v), (v, u)):
                if a in room_ids and b not in room_ids:
                    opening_rooms.setdefault(b, []).append(a)
    openings = []
    for key, typ in OPENING_KEYS.items():
        for i, p in enumerate(_parts(x.get(key))):
            w, depth = _width(p, s)
            c = p.centroid
            o = {"id": f"{key}_{i}", "type": typ, **_poly(p, s), "position": [round(c.x * s, 3), round(c.y * s, 3)],
                 "width_m": w, "depth_m": depth}
            if key == "front_door" and f"front_door_{i}" in opening_rooms:
                o["rooms"] = opening_rooms[f"front_door_{i}"]
            openings.append(o)
    dw = sorted(o["width_m"] for o in openings if o["type"] == "door")
    door_med = dw[len(dw) // 2] if dw else None
    scale_check = "no_doors" if door_med is None else ("ok" if 0.6 <= door_med <= 1.3 else "scale_suspect")
    t_m = round(float(x["wall_depth"]) * s, 3) if x.get("wall_depth") else None
    walls = [{"id": f"wall_{i}", **_poly(p, s), "thickness_m": t_m, "kind": None}
             for i, p in enumerate(_parts(x.get("wall")))]
    rec = {
        "schema_version": SCHEMA_VERSION,
        "meta": {"dataset": "ResPlan", "source_id": str(x.get("id")), "country": None,
                 "housing_type": (x.get("unitType") or "").lower() or None, "label_schema": "resplan",
                 "unit": "dwelling", "units": "m", "license": "CC-BY-4.0",
                 "attribution": "ResPlan dataset, https://github.com/m-agour/ResPlan (CC BY 4.0)",
                 "area_m2_source": round(float(x["area"]), 2),
                 "net_area_m2_source": round(float(x["net_area"]), 2) if x.get("net_area") is not None else None},
        "rooms": rooms, "walls": walls, "openings": openings, "edges": edges, "fixtures": [],
        "availability": {"room_polygon": "source", "role": "source", "corridor": "absent", "entrance_room": "absent",
                         "dressroom": "absent", "wall_geometry": "source", "wall_kind": "absent",
                         "wall_thickness": "source_uniform", "door": "source", "door_swing": "absent",
                         "window": "source", "window_height": "absent", "scale": "derived", "fixtures": "absent",
                         "edges": "source_partial", "dedup": "absent"},
        "provenance": {"converter": "plan2graph.unified.resplan", "schema": SCHEMA_VERSION,
                       "date": datetime.date.today().isoformat(), "source_file": "ResPlan.zip/ResPlan.pkl",
                       "source_sha256": src_sha, "scale": "m_per_px = sqrt(area / inner.area)",
                       "m_per_px": round(s, 6), "door_median_m": door_med, "scale_check": scale_check,
                       "scale_check_rule": "median door width within 0.6-1.3 m", "notes": dict(notes),
                       "dropped_duplicates": alias},
    }
    return rec, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    sha = hashlib.sha256(open(SRC, "rb").read()).hexdigest()
    plans = load()
    if a.limit:
        plans = plans[:a.limit]
    os.makedirs(a.out, exist_ok=True)
    stat, notes, roles, fams = Counter(), Counter(), Counter(), Counter()
    rows = ["source_id,status,reason,n_rooms,n_openings,n_edges,m_per_px,scale_check"]
    for x in plans:
        rec, why = convert(x, sha)
        sid = str(x.get("id"))
        if rec is None:
            stat["skipped"] += 1; rows.append(f"{sid},skipped,{why},,,,,")
            continue
        stat["converted"] += 1
        notes.update(rec["provenance"]["notes"])
        stat["scale_" + rec["provenance"]["scale_check"]] += 1
        for r in rec["rooms"]:
            roles[r["role"]] += 1; fams[r["family"]] += 1
        with open(os.path.join(a.out, f"resplan_{sid}.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        rows.append(f"{sid},ok,,{len(rec['rooms'])},{len(rec['openings'])},{len(rec['edges'])},{rec['provenance']['m_per_px']},{rec['provenance']['scale_check']}")
    with open(os.path.join(a.out, "_manifest.csv"), "w") as fh:
        fh.write("\n".join(rows) + "\n")
    rep = {"date": datetime.date.today().isoformat(), "source_sha256": sha, "plans": len(plans), **stat,
           "notes": dict(notes), "roles": dict(roles.most_common()), "families": dict(fams.most_common())}
    with open(os.path.join(a.out, "_report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

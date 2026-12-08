"""Swiss Dwellings v3.0.0 → unified schema u-0.1.  READS data/raw/external/swiss/swiss-dwellings-v3.0.0.zip.

Unit of conversion = apartment_id (residential only). Coordinates are already metres (WKT). Walls are polygons, so
each wall's thickness is measured from its own geometry (short side of the minimum rotated rectangle).
Edges are not in the source: door→room links are derived from geometry (door polygon touching rooms) and marked
machine. Duplicates are recorded, not dropped: meta.dup_group = hash of the apartment's exact area geometry
(stacked floors that reuse one plan share a group) — use it to keep a group on one side of a train/test split.

Usage: python -m plan2graph.unified.swiss [--limit N] [--out DIR]
"""
import argparse, datetime, hashlib, json, os, zipfile
from collections import Counter, defaultdict

import pandas as pd
import shapely
from shapely.strtree import STRtree

from plan2graph.unified import SCHEMA_VERSION
from plan2graph.unified.roles import unify

ROOT = os.path.expanduser("~/plan2graph")
SRC = os.path.join(ROOT, "data/raw/external/swiss/swiss-dwellings-v3.0.0.zip")
MEMBER = "swiss-dwellings-v3.0.0/geometries.csv"
OUT = os.path.join(ROOT, "data/staging/unified/swiss")
OPEN_T = {"DOOR": "door", "ENTRANCE_DOOR": "entrance", "WINDOW": "window"}
TOUCH_M = 0.05   # door polygon buffer when finding the rooms it connects


def _ring(c):
    c = list(c)
    if len(c) > 1 and c[0] == c[-1]:
        c = c[:-1]
    return [[round(x, 3), round(y, 3)] for x, y in c]


def _poly(g):
    if g.geom_type == "MultiPolygon":
        g = max(g.geoms, key=lambda p: p.area)
    d = {"polygon": _ring(g.exterior.coords)}
    if len(g.interiors):
        d["holes"] = [_ring(i.coords) for i in g.interiors]
    return d


def _rect(g):
    r = g.minimum_rotated_rectangle
    if r.geom_type != "Polygon":
        return 0.0, 0.0
    c = list(r.exterior.coords)
    a, b = shapely.distance(shapely.Point(c[0]), shapely.Point(c[1])), shapely.distance(shapely.Point(c[1]), shapely.Point(c[2]))
    return round(max(a, b), 3), round(min(a, b), 3)


def _f(v):
    return None if pd.isna(v) else round(float(v), 3)


def convert(aid, t):
    notes = Counter()
    geoms = shapely.from_wkt(t.geometry.values)
    rooms, room_geo, room_ids = [], [], []
    walls, openings, fixtures = [], [], []
    k = Counter()
    for row, g in zip(t.itertuples(index=False), geoms):
        if g is None or g.is_empty:
            notes["empty_geometry"] += 1
            continue
        if not g.is_valid:
            g = g.buffer(0); notes["invalid_fixed_buffer0"] += 1
        et, st = row.entity_type, row.entity_subtype
        lvl = {"floor_id": int(row.floor_id), "unit_id": int(row.unit_id)}
        if et == "area":
            role, family, conf = unify("swiss", st)
            rid = f"r{k['r']}"; k["r"] += 1
            r = {"id": rid, "role_native": st, "role": role, "family": family, **_poly(g),
                 "area_m2": round(g.area, 2), **lvl, "source_area_id": _f(row.area_id)}
            if conf != "mapped":
                r["role_confidence"] = conf; notes[f"role_{conf}"] += 1
            rooms.append(r); room_geo.append(g); room_ids.append(rid)
        elif et == "separator":
            L, T = _rect(g)
            walls.append({"id": f"w{k['w']}", **_poly(g), "kind": st.lower(), "thickness_m": T if st == "WALL" else None,
                          "length_m": L, **lvl})
            k["w"] += 1
        elif et == "opening":
            L, T = _rect(g)
            c = g.centroid
            o = {"id": f"o{k['o']}", "type": OPEN_T.get(st, st.lower()), **_poly(g),
                 "position": [round(c.x, 3), round(c.y, 3)], "width_m": L, "depth_m": T, **lvl}
            if st == "WINDOW":
                o["sill_m"], o["height_m"] = _f(row.elevation), _f(row.height)
            openings.append(o); k["o"] += 1
        elif et == "feature":
            fixtures.append({"id": f"f{k['f']}", "type": st.lower(), **_poly(g), **lvl}); k["f"] += 1
    # Swiss ROOM = "a room, use not given" (Swiss counts the living room as a Zimmer). Verified 2026-12-08:
    # in flats that also carry a living label, ROOM matches BEDROOM (median 14.4 vs 14.0 m², windows 92 vs 94%);
    # in flats with no living label the living room is one of the ROOMs and geometry cannot tell which.
    has_living = any(r["role_native"] in ("LIVING_ROOM", "LIVING_DINING") for r in rooms)
    if not has_living:
        for r in rooms:
            if r["role_native"] == "ROOM":
                r["role"], r["family"], r["role_confidence"] = "room_unspecified", "HABITABLE", "unspecified"
                notes["room_unspecified"] += 1
                notes["role_inferred"] -= 1
    # door → room links from geometry
    edges = []
    if room_geo:
        tree = STRtree(room_geo)
        seen = set()
        for o in openings:
            if o["type"] not in ("door", "entrance"):
                continue
            g = shapely.Polygon(o["polygon"]).buffer(TOUCH_M)
            hit = sorted({room_ids[i] for i in tree.query(g, predicate="intersects")
                          if rooms[i]["floor_id"] == o["floor_id"]})
            o["rooms"] = hit
            if o["type"] == "door" and len(hit) == 2:
                key = (hit[0], hit[1], o["id"])
                if key not in seen:
                    seen.add(key); edges.append({"from": hit[0], "to": hit[1], "via": "door", "opening": o["id"]})
            elif o["type"] == "door":
                notes[f"door_touches_{min(len(hit), 3)}_rooms"] += 1
    sig = hashlib.md5("|".join(sorted(f"{r['role_native']}:{r['polygon']}" for r in rooms)).encode()).hexdigest()[:16]
    first = t.iloc[0]
    floors = sorted({int(x) for x in t.floor_id})
    rec = {
        "schema_version": SCHEMA_VERSION,
        "meta": {"dataset": "SwissDwellings-v3.0.0", "source_id": aid, "country": "CH",
                 "housing_type": "apartment", "label_schema": "swiss-dwellings-v3", "unit": "dwelling", "units": "m",
                 "license": "CC-BY-4.0",
                 "attribution": "Swiss Dwellings v3.0.0, Archilyse AG, Zenodo record 7788422 (CC BY 4.0)",
                 "site_id": int(first.site_id), "building_id": int(first.building_id), "plan_ids": sorted({int(x) for x in t.plan_id}),
                 "living_label": has_living, "floor_ids": floors, "unit_ids": sorted({int(x) for x in t.unit_id}), "n_levels": len(floors),
                 "dup_group": sig},
        "rooms": rooms, "walls": walls, "openings": openings, "edges": edges, "fixtures": fixtures,
        "availability": {"room_polygon": "source", "role": "source", "role_ROOM_use": "bedroom_if_living_labelled_else_unspecified",
                         "wall_geometry": "source", "wall_kind": "source", "wall_thickness": "source_geometry",
                         "door": "source", "door_swing": "absent", "window": "source", "window_height": "source",
                         "scale": "source", "fixtures": "source", "edges": "machine_doors_only",
                         "dedup": "grouped"},
        "provenance": {"converter": "plan2graph.unified.swiss", "schema": SCHEMA_VERSION,
                       "date": datetime.date.today().isoformat(), "source_file": "swiss-dwellings-v3.0.0.zip/" + MEMBER,
                       "source_md5": "3b7915ecd5bf8e492a3e78c598b74123",
                       "edges_rule": f"door polygon buffered {TOUCH_M} m intersects exactly 2 rooms on its floor",
                       "notes": dict(notes)},
    }
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    with zipfile.ZipFile(SRC) as z, z.open(MEMBER) as fh:
        df = pd.read_csv(fh)
    df = df[df.apartment_id.notna() & (df.unit_usage == "RESIDENTIAL")]
    os.makedirs(a.out, exist_ok=True)
    stat, notes, roles, groups = Counter(), Counter(), Counter(), defaultdict(list)
    rows = ["apartment_id,n_rooms,n_walls,n_openings,n_edges,n_fixtures,n_levels,dup_group"]
    for i, (aid, t) in enumerate(df.groupby("apartment_id", sort=True)):
        if a.limit and i >= a.limit:
            break
        rec = convert(aid, t)
        stat["converted"] += 1
        notes.update(rec["provenance"]["notes"])
        for r in rec["rooms"]:
            roles[r["role"]] += 1
        groups[rec["meta"]["dup_group"]].append(aid)
        with open(os.path.join(a.out, f"swiss_{aid}.json"), "w", encoding="utf-8") as fh:
            json.dump(rec, fh, ensure_ascii=False)
        m = rec["meta"]
        rows.append(f"{aid},{len(rec['rooms'])},{len(rec['walls'])},{len(rec['openings'])},{len(rec['edges'])},"
                    f"{len(rec['fixtures'])},{m['n_levels']},{m['dup_group']}")
    with open(os.path.join(a.out, "_manifest.csv"), "w") as fh:
        fh.write("\n".join(rows) + "\n")
    sizes = Counter(len(v) for v in groups.values())
    rep = {"date": datetime.date.today().isoformat(), "apartments": stat["converted"], "dup_groups": len(groups),
           "group_size_hist": dict(sorted(sizes.items())), "notes": dict(notes), "roles": dict(roles.most_common())}
    with open(os.path.join(a.out, "_report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

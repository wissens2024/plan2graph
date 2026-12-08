#!/usr/bin/env python3
"""edit_server — AI-Hub 그래프 '정보 보정' 웹 주석 에디터 (ADR-0008).

SVG 폐기. 편집 대상 = 그래프 JSON 그 자체(= 최종 산출 스키마). 원본 PNG를 불변 배경으로
깔고([[inspect-original-first]]), 그 위 추출 폴리곤에 **의미**만 보정한다:
  · 역할(role) 지정     · 과분할 노드 합치기(merge)     · 노드 나누기(split)
  · 잘못된 노드 삭제     · 현관 지정
위상(방-방 연결)은 사람이 편집하지 않는다 — 기하·탐지문에서 자동 도출(인접 편집·연결선 제거됨).
문/치수/여닫이는 배경 PNG에 이미 그려져 있으므로 오버레이로 다시 그리지 않는다.
모든 편집은 브라우저에서 즉시 반영(역할/삭제=서버 왕복 0, 합치기만 shapely 1콜),
도면당 1회 저장. 알바용이라 '조작 지연 0'이 설계 기준.

폴더 분리(ADR-0008):
  data/staging/corrected/graphs/    = 원본(자동변환) · 읽기전용
  data/staging/corrected/edits/ = 작업(사람 편집) · 저장 위치 (graphs/ 밖 = 회계캐시 무효화 회피)
  data/staging/corrected/png/       = 원본 PNG 추출 캐시
  data/staging/corrected/_png_index.json = sig→(zip,entry) 캐시(1회 빌드)

실행:  PYTHONPATH=src python scripts/edit_server.py --port 8600
보기:  nginx /editor/ 또는  ssh -fN -L 8600:localhost:8600 ju@sse.aines.kr → http://localhost:8600
"""
import argparse
import json
import os
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

try:
    from plan2graph import topoedit
    GRAPHS = str(topoedit.GRAPHS_DIR)
    ROLES = list(topoedit.ROLES)
    ROLE_COLOR = dict(topoedit.ROLE_COLOR)
except Exception:  # noqa: BLE001
    GRAPHS = os.path.expanduser("~/plan2graph/data/staging/parsed/graphs")
    ROLES = ["거실", "주방", "현관", "침실", "안방", "욕실", "파우더룸", "발코니",
             "드레스룸", "다목적공간", "복도", "펜트리", "기타", "알파룸"]
    ROLE_COLOR = {}

# 시험용 별도 인스턴스(2026-12-09, LH 평면도 편집시간 측정): P2G_GRAPHS 를 주면 그 폴더 기준으로
# 모든 경로(edits·png·인덱스)가 따라간다. 지정 안 하면 기존과 완전히 같다(직원용 8600 불변).
GRAPHS = os.environ.get("P2G_GRAPHS") or GRAPHS
# 편집 시간 기록(선택): P2G_TIMING_LOG 경로를 주면 도면 열기·저장 시각만 남긴다(작업자 식별 정보 없음).
TIMING_LOG = os.environ.get("P2G_TIMING_LOG")


def _log_timing(event, gid, **extra):
    if not TIMING_LOG:
        return
    import time
    rec = {"t": round(time.time(), 3), "event": event, "plan": gid, **extra}
    with open(TIMING_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


_BASE = os.path.dirname(GRAPHS)                 # data/staging/parsed (graphs 위치)
EDITS = os.path.join(os.path.dirname(_BASE), "corrected", "edits")    # 사람 편집본 = staging/corrected/edits(고정)
PNG_CACHE = os.path.join(_BASE, "png")          # PNG 추출 캐시
PNG_INDEX = os.path.join(_BASE, "_png_index.json")
for d in (EDITS, PNG_CACHE):
    os.makedirs(d, exist_ok=True)


def _write_json(path, obj):
    """원자적 저장(tmp→os.replace). 스레드 서버라 같은 파일에 두 요청이 겹칠 수 있다 —
    open('w') 두 개가 겹치면 짧은 쪽이 긴 쪽 꼬리를 남겨 JSON이 깨진다(2026-08·10 edits 36건)."""
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)

# ── 역할 팔레트(키보드 단축키 1..0,a..) — 자주 쓰는 순. ──
#    앞부분=자주 쓰는 순 고정, 그 뒤에 ROLES의 누락분을 자동 append(canonical 어휘
#    확장 시 에디터 팔레트가 자동 동기화 — 대피공간/테라스 등 신규 역할 드리프트 방지,
#    [[editor-conforms-to-representation-schema]]).
PALETTE = ["거실", "안방", "침실", "주방", "욕실", "현관", "발코니",
           "드레스룸", "알파룸", "다목적공간", "복도", "펜트리", "실외기실", "파우더룸", "기타"]
PALETTE = ([r for r in PALETTE if r in ROLES] + [r for r in ROLES if r not in PALETTE]) or PALETTE

# ── 거주형태(주거 형태) — 파일명 접두는 원본 라벨일 뿐, 실물과 다를 수 있어 메타를 사람이 보정 ──
#    house_type 코드 → 한글 라벨 / 정규화 housing_type (geomgraph.HOUSING_TYPE 미러, ADR-0013 조건메타).
HOUSES = ["APT", "DEH", "ROW"]
HOUSE_KO = {"APT": "APT(아파트)", "DEH": "DEH(단독주택)", "ROW": "ROW(연립주택)"}
HOUSING_NORM = {"APT": "apartment", "DEH": "detached", "ROW": "rowhouse"}


def _apply_house(g, code):
    """house_type 코드(APT/DEH/ROW)를 그래프 3곳에 일관 적용: g.house · meta.house_type · meta.housing_type."""
    if not g or code not in HOUSING_NORM:
        return g
    g["house"] = code
    meta = g.get("meta")
    if isinstance(meta, dict):
        meta["house_type"] = code
        meta["housing_type"] = HOUSING_NORM[code]
    return g


# ── 생성 단위(평면도 구분) + 세대수 — ADR-0016 정합(canonical, codec 토큰). 현관 수에서 기본값 ──
#    plan_scope=unit|floor (생성 조건 토큰), units(unit=항상1, floor=N), n_entrance(분리실패 신호).
#    geomgraph/wallcycle_codec와 동일 필드를 써야 사람 보정이 모델 조건에 반영됨.
SCOPES = [["unit", "단위세대"], ["floor", "층평면도"]]   # 코드값, 한글 라벨
SCOPE_VALS = [s[0] for s in SCOPES]


def _n_entrance(g):
    """현관 역할 방 개수 = 세대수 추정 신호([[derive-dont-duplicate-known-info]], ADR-0016 §5)."""
    rooms = (g or {}).get("rooms") or {}
    return sum(1 for r in rooms.values() if r.get("role") == "현관")


def _scope_default(n):
    return "unit" if (n or 1) <= 1 else "floor"


def _meta_of(g):
    meta = g.get("meta")
    if not isinstance(meta, dict):
        meta = g["meta"] = {}
    return meta


def _derive_unit_meta(g):
    """meta.plan_scope·units·n_entrance 채움(비파괴). ADR-0016: unit이면 units=1 강제.
    옛 에디터 필드(plan_kind/n_households)는 1회 마이그레이션."""
    if not g:
        return g
    meta = _meta_of(g)
    ent = _n_entrance(g)
    if not isinstance(meta.get("n_entrance"), int):
        meta["n_entrance"] = ent
    # 마이그레이션: 옛 plan_kind/n_households → plan_scope/units
    if meta.get("plan_scope") not in SCOPE_VALS and meta.get("plan_kind"):
        meta["plan_scope"] = "unit" if meta.pop("plan_kind") == "단위세대" else "floor"
    if not isinstance(meta.get("units"), int) and isinstance(meta.get("n_households"), int):
        meta["units"] = meta.pop("n_households")
    if not isinstance(meta.get("units"), int):
        meta["units"] = max(1, ent)
    if meta.get("plan_scope") not in SCOPE_VALS:
        meta["plan_scope"] = _scope_default(meta["units"])
    if meta["plan_scope"] == "unit":      # ADR-0016 §2: 단위세대는 항상 1
        meta["units"] = 1
    return g


def _scope_of(ent, meta=None):
    """필터용: 사람보정(plan_scope) 우선, 없으면 세대수/현관수로 도출."""
    if meta and meta.get("plan_scope") in SCOPE_VALS:
        return meta["plan_scope"]
    n = (meta or {}).get("units")
    if not isinstance(n, int):
        n = max(1, ent)
    return _scope_default(n)


# ── 스케일(축척) — mm/px. 수동(치수선 2점+실측 mm) 우선, 문폭 900mm 자동 폴백 ──
DOOR_STD_MM = 900.0


def _apply_scale(g, mm_per_px, source):
    if not g or not mm_per_px or mm_per_px <= 0:
        return g
    v = round(float(mm_per_px), 4)
    g["scale_mm_per_px"] = v
    meta = _meta_of(g)
    meta["scale_mm_per_px"] = v
    meta["scale_source"] = source           # measured | door_est | default
    return g


def _scale_from_door(g):
    """문 폭 ≈ 900mm 가정 → mm/px 추정(문 bbox 최장변의 중앙값)."""
    import statistics
    spans = []
    for d in ((g or {}).get("doors") or []):
        poly = d.get("polygon")
        if poly and len(poly) >= 2:
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            s = max(max(xs) - min(xs), max(ys) - min(ys))
            if s > 1:
                spans.append(s)
    if not spans:
        return None
    px = statistics.median(spans)
    return round(DOOR_STD_MM / px, 4) if px > 0 else None


# ─────────────────────────────────────────────────────────────────────────────
# 원본 PNG 인덱스 (sig → (zip, entry)) — 1회 빌드 후 디스크 캐시. 백그라운드 로드.
# ─────────────────────────────────────────────────────────────────────────────
_PNG_IDX = None            # dict sig -> [zip, entry] ; None=미빌드
_PNG_IDX_STATE = "idle"    # idle|building|ready|error


def _build_png_index():
    global _PNG_IDX, _PNG_IDX_STATE
    _PNG_IDX_STATE = "building"
    try:
        if os.path.exists(PNG_INDEX):
            with open(PNG_INDEX, encoding="utf-8") as f:
                _PNG_IDX = json.load(f)
            _PNG_IDX_STATE = "ready"
            return
        from plan2graph import aihub_source as A
        idx = {}
        for r in A.scan():
            zp, entry = r["png"]
            idx[r["sig"]] = [zp, entry]
        _PNG_IDX = idx
        with open(PNG_INDEX, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False)
        _PNG_IDX_STATE = "ready"
    except Exception as e:  # noqa: BLE001
        _PNG_IDX = {}
        _PNG_IDX_STATE = "error"
        print(f"[png-index] 빌드 실패: {e}")


# ── 필터 인덱스(gid → {house, 현관수}) — 도면찾기 주거형태·단위/층 필터용. 1회 빌드·캐시 ──
META_INDEX = os.path.join(_BASE, "_meta_index.json")
_META_IDX = None
_META_IDX_STATE = "idle"


def _build_meta_index():
    global _META_IDX, _META_IDX_STATE
    _META_IDX_STATE = "building"
    try:
        if os.path.exists(META_INDEX):
            with open(META_INDEX, encoding="utf-8") as f:
                _META_IDX = json.load(f)
            _META_IDX_STATE = "ready"
            return
        idx = {}
        with os.scandir(GRAPHS) as it:
            for e in it:
                nm = e.name
                if not (nm.startswith(("APT_", "DEH_", "ROW_", "LH_")) and nm.endswith(".json")):
                    continue
                gid = nm[:-5]
                try:
                    g = json.load(open(e.path, encoding="utf-8"))
                    house = (g.get("meta") or {}).get("house_type") or g.get("house") or gid.split("_")[0]
                    idx[gid] = {"house": house, "ent": _n_entrance(g)}
                except Exception:  # noqa: BLE001
                    idx[gid] = {"house": gid.split("_")[0], "ent": 1}
        _META_IDX = idx
        with open(META_INDEX, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False)
        _META_IDX_STATE = "ready"
    except Exception as e:  # noqa: BLE001
        _META_IDX = {}
        _META_IDX_STATE = "error"
        print(f"[meta-index] 빌드 실패: {e}")


def _sig_of(plan_id):
    """{HOUSE}_FP_<sig>_u<n> → sig. sig는 '_' 포함(crc_size). '_FP_'와 '_u<n>' 사이 전체."""
    import re
    m = re.search(r"_FP_(.+?)_u\d+$", plan_id)
    if m:
        return m.group(1)
    m = re.search(r"_FP_(.+)$", plan_id)
    return m.group(1) if m else None


def _png_bytes(plan_id):
    """plan_id → 원본 sheet PNG bytes (디스크 캐시). 없으면 None."""
    sig = _sig_of(plan_id)
    if not sig:
        return None
    cache = os.path.join(PNG_CACHE, sig + ".png")
    if os.path.exists(cache):
        return open(cache, "rb").read()
    if not _PNG_IDX or sig not in _PNG_IDX:
        return None
    zp, entry = _PNG_IDX[sig]
    try:
        with zipfile.ZipFile(zp) as zf:
            data = zf.read(entry)
        with open(cache, "wb") as f:
            f.write(data)
        return data
    except Exception:  # noqa: BLE001
        return None


# ─────────────────────────────────────────────────────────────────────────────
# 그래프 로드/보강/판정
# ─────────────────────────────────────────────────────────────────────────────
def _graph_path(gid):
    cp = os.path.join(EDITS, gid + ".json")
    return cp if os.path.exists(cp) else os.path.join(GRAPHS, gid + ".json")


def _enrich_doors(g):
    """문 orientation 없으면 polygon(arc)에서 추론(geomgraph 재사용)."""
    try:
        from plan2graph import geomgraph
        from shapely.geometry import Polygon
    except Exception:  # noqa: BLE001
        return g
    for d in (g.get("doors") or []):
        if d.get("orientation"):
            continue
        poly = d.get("polygon")
        if not poly or len(poly) < 5:
            continue
        try:
            o = geomgraph._door_orientation(Polygon([tuple(p) for p in poly]))
        except Exception:  # noqa: BLE001
            o = None
        if o:
            d["orientation"] = o
    return g


def _status(g):
    """plan_quality.classify (= convert_plan GATE-0) → {clean, reasons}. 변환가능 지표."""
    try:
        from plan2graph.plan_quality import classify
        clean, reasons = classify(g)
        return {"clean": bool(clean), "reasons": list(reasons)}
    except Exception as e:  # noqa: BLE001
        return {"clean": None, "reasons": [f"판정불가: {e}"]}


# ── 보정본 meta 캐시 ─────────────────────────────────────────────────────────
#   목록 조회는 edits 전체의 meta(보류 여부·주거형태)를 봐야 한다. 그런데 파일이
#   7,700건·408MB라 매 요청 전량 파싱하면 6.6초가 걸리고(재시작 직후 첫 요청은 수 분)
#   화면이 죽은 것처럼 보인다. 그래서 **meta만** mtime 캐시에 담고 바뀐 파일만 다시 읽는다.
#   (전량 stat 는 남지만 1만 건이라도 수십 ms 수준)
_REVIEW_CACHE = {}          # gid -> (mtime, meta)  ※ 값이 meta 전체로 바뀜
_META_LOCK = threading.Lock()
_EDIT_META_STATE = "idle"   # idle | warming | ready


def _edit_meta_overlay():
    """{gid: meta} — edits 의 meta 캐시. 바뀐 파일만 재파싱한다."""
    global _EDIT_META_STATE
    try:
        names = [f for f in os.listdir(EDITS) if f.endswith(".json")]
    except OSError:
        return {}
    with _META_LOCK:
        cur = set()
        for f in names:
            gid = f[:-5]
            cur.add(gid)
            p = os.path.join(EDITS, f)
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            c = _REVIEW_CACHE.get(gid)
            if c and c[0] == mt:
                continue
            try:
                with open(p, encoding="utf-8") as fh:
                    meta = json.load(fh).get("meta") or {}
            except Exception:  # noqa: BLE001
                meta = {}
            _REVIEW_CACHE[gid] = (mt, meta)
        stale = [g for g in _REVIEW_CACHE if g not in cur]
        for g in stale:                                          # 삭제된 보정본 정리
            del _REVIEW_CACHE[g]
        _EDIT_META_STATE = "ready"
        return {g: v[1] for g, v in _REVIEW_CACHE.items()}


def _warm_edit_meta():
    global _EDIT_META_STATE
    _EDIT_META_STATE = "warming"
    try:
        n = len(_edit_meta_overlay())
        print(f"[edit-meta] ready ({n} gids)")
    except Exception as e:  # noqa: BLE001
        print(f"[edit-meta] 실패: {e}")


def _review_status(gid):
    """edits/<gid>.json 의 meta.review_status('모호' 등). meta 캐시 위에서 조회."""
    p = os.path.join(EDITS, gid + ".json")
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return None
    c = _REVIEW_CACHE.get(gid)
    if not (c and c[0] == mt):
        try:
            with open(p, encoding="utf-8") as fh:
                meta = json.load(fh).get("meta") or {}
        except Exception:  # noqa: BLE001
            meta = {}
        with _META_LOCK:
            _REVIEW_CACHE[gid] = (mt, meta)
        c = (mt, meta)
    return (c[1] or {}).get("review_status")


# ─────────────────────────────────────────────────────────────────────────────
# 노드 합치기 — 순수함수: (graph, ids) → 합쳐진 graph. shapely unary_union.
#   과분할(한 공간이 N개 노드로 쪼개짐)을 1개로. 첫 id의 역할/속성을 기준(keep)으로 유지.
# ─────────────────────────────────────────────────────────────────────────────
def _merge_nodes(g, ids):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    rooms = g.get("rooms") or {}
    ids = [str(i) for i in ids if str(i) in rooms]
    # 순서 보존 dedup
    seen, uids = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uids.append(i)
    ids = uids
    if len(ids) < 2:
        return g, "노드 2개 이상을 선택하세요"

    keep = ids[0]                       # 기준 노드(역할·privacy 등 유지)
    drop = set(ids[1:])
    kept = rooms[keep]

    # 폴리곤 union (buffer(0)로 자가교차 정리)
    polys = []
    for i in ids:
        pg = rooms[i].get("polygon")
        if pg and len(pg) >= 3:
            try:
                polys.append(Polygon([tuple(p) for p in pg]).buffer(0))
            except Exception:  # noqa: BLE001
                pass
    if polys:
        merged = unary_union(polys)
        # 과분할 조각은 벽선 두께만큼(보통 1~8px) 떨어져 union이 MultiPolygon이 되곤 한다.
        # 모폴로지 클로징(buffer +g→ -g)으로 머리카락 갭만 메워 단일 폴리곤으로 만든다.
        if merged.geom_type != "Polygon":
            span = max(merged.bounds[2] - merged.bounds[0], merged.bounds[3] - merged.bounds[1], 1)
            for gpx in (1.5, 3, 6, 12, max(span * 0.03, 12)):
                closed = merged.buffer(gpx, join_style=2).buffer(-gpx, join_style=2)
                if closed.geom_type == "Polygon" and not closed.is_empty:
                    merged = closed
                    break
            else:
                merged = max(merged.geoms, key=lambda p: p.area)   # 끝내 분리면 최대 조각
        if merged.geom_type == "Polygon" and not merged.is_empty:
            kept["polygon"] = [[round(x, 1), round(y, 1)] for x, y in merged.exterior.coords]
            c = merged.centroid
            kept["centroid"] = [round(c.x, 1), round(c.y, 1)]
            kept["area_px"] = round(merged.area, 1)
            minx, miny, maxx, maxy = merged.bounds
            kept["bbox_px"] = [round(minx, 1), round(miny, 1),
                               round(maxx - minx, 1), round(maxy - miny, 1)]
            kept["perimeter_px"] = round(merged.length, 1)

    # 리스트 속성 병합(순서 보존 dedup)
    for fld in ("fixtures", "door_ids", "window_ids", "wall_ids"):
        out, s = [], set()
        for i in ids:
            for v in (rooms[i].get(fld) or []):
                if v not in s:
                    s.add(v)
                    out.append(v)
        kept[fld] = out
    kept["n_windows"] = len(kept.get("window_ids") or [])
    kept["has_window"] = bool(kept.get("window_ids"))

    # 드롭 노드 제거
    for i in drop:
        rooms.pop(i, None)

    # 엣지 재연결: drop→keep, self-loop 제거, 무방향 중복 제거(via는 door 우선)
    keep_val = int(keep) if keep.lstrip("-").isdigit() else keep

    def remap(x):
        return keep_val if str(x) in drop else x

    best = {}   # frozenset({a,b}) -> edge
    for e in (g.get("edges") or []):
        f, t = remap(e.get("from")), remap(e.get("to"))
        if str(f) == str(t):
            continue
        e = dict(e)
        e["from"], e["to"] = f, t
        k = frozenset((str(f), str(t)))
        prev = best.get(k)
        if prev is None or (e.get("via") == "door" and prev.get("via") != "door"):
            best[k] = e
    g["edges"] = list(best.values())

    g["n_rooms"] = len(rooms)
    g["n_edges"] = len(g["edges"])
    return g, None


# ─────────────────────────────────────────────────────────────────────────────
# HTML (의미주석 UI — PNG 배경 + 폴리곤 오버레이, 전부 클라이언트 사이드)
# ─────────────────────────────────────────────────────────────────────────────
_WD = None


def _wall_dirs(gid, g):
    """도면의 벽 방향(도, mod 90) — 꼭짓점 편집 스냅용. meta.wall_dirs 우선,
    없으면 data/staging/wall_dirs.csv(orient2: 원본 벽선 각도 봉우리), 없으면 [0]."""
    m = (g.get("meta") or {}).get("wall_dirs")
    if m:
        return _merge_dirs([float(x) for x in m])
    global _WD
    if _WD is None:
        _WD = {}
        fp = os.path.join(os.path.dirname(_BASE), "wall_dirs.csv")
        if os.path.exists(fp):
            import csv as _csv
            for r in _csv.DictReader(open(fp, encoding="utf-8-sig")):
                pk = [float(x.split(":")[0]) for x in (r.get("방향") or "").split() if x]
                _WD[r["도면"]] = sorted(set(round(a % 90, 1) for a in [0.0] + pk))
    return _merge_dirs(_WD.get(gid, [0.0]))


def _merge_dirs(F, tol=2.0):
    """축에서 2° 안 방향은 축(0°)으로, 서로 2° 안 방향은 하나로 — 0.5° 같은 잡음 방향에 스냅되어
    살짝 비뚤어진 선이 생기지 않게."""
    out = [0.0]
    for a in sorted(float(x) % 90 for x in F):
        if min(a, 90 - a) <= tol:
            continue
        if all(min(abs(a - b), 90 - abs(a - b)) > tol for b in out):
            out.append(round(a, 1))
    return out


def _html():
    pal = json.dumps(PALETTE, ensure_ascii=False)
    col = json.dumps(ROLE_COLOR, ensure_ascii=False)
    hk = json.dumps([[h, HOUSE_KO[h]] for h in HOUSES], ensure_ascii=False)
    sc = json.dumps(SCOPES, ensure_ascii=False)
    return (_HTML.replace("__PAL__", pal).replace("__COL__", col)
            .replace("__HOUSE__", hk).replace("__SCOPES__", sc))


_HTML = r"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>정보 보정 에디터</title>
<style>
.gtag{color:#8fc3ff;font-size:11px}
.opt .cp{color:#ffb454;font-size:11px;margin-left:4px}
.sibbox{margin:4px 0;padding:6px 8px;border-radius:6px;background:#24303f;
  font-size:12px;line-height:1.5;display:none}
.sibbox b{color:#ffb454}
.sibbox button{width:100%;margin-top:5px;padding:5px;border-radius:6px;cursor:pointer;
  background:#1d4ed8;border:1px solid #1d4ed8;color:#fff;font:inherit}
.sibbox button:disabled{opacity:.45;cursor:not-allowed}
a.dedup{display:block;text-align:center;margin:4px 0;padding:5px;border-radius:6px;
  background:#243044;color:#8fc3ff;text-decoration:none;font-size:12px}
a.dedup:hover{background:#2c3d58}
 :root{
   --bg:#0f1115; --panel:#171a21; --panel2:#1e222b; --line:#2a2f3a; --line2:#363c49;
   --txt:#e6e8ee; --muted:#9aa3b2; --accent:#3b82f6; --accent2:#22d3ee;
   --ok-bg:#0f3a25; --ok-fg:#4ade80; --bad-bg:#3a1620; --bad-fg:#fb7185; --na-bg:#23272f; --na-fg:#9aa3b2;
   --sel:#f59e0b; --adj:#a855f7; --merge:#22d3ee; --del:#ef4444; --split:#84cc16; --scale:#38bdf8;
 }
 *{box-sizing:border-box} html,body{margin:0;height:100%}
 body{font-family:"Pretendard",system-ui,-apple-system,"Segoe UI",sans-serif;
   background:var(--bg);color:var(--txt);display:flex;height:100vh;overflow:hidden;font-size:13px}

 /* ── Sidebar ── */
 #side{width:360px;flex-shrink:0;background:var(--panel);border-right:1px solid var(--line);
   display:flex;flex-direction:column;height:100vh}
 #side .scroll{flex:1;overflow:auto;padding:10px 12px;display:flex;flex-direction:column;min-height:0}
 .brand{display:flex;align-items:center;gap:8px;font-size:15px;font-weight:800;letter-spacing:-.2px;
   padding:9px 14px 7px;border-bottom:1px solid var(--line)}
 .brand .dot{width:9px;height:9px;border-radius:50%;background:var(--accent2);box-shadow:0 0 10px var(--accent2)}

 /* plan_id 복사 바 */
 .idbar{display:flex;align-items:center;gap:6px;margin:2px 0 7px;background:var(--panel2);
   border:1px solid var(--line);border-radius:8px;padding:6px 8px}
 .idbar code{flex:1;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11.5px;color:var(--accent2);
   user-select:all;white-space:nowrap;overflow:auto;scrollbar-width:none}
 .idbar code::-webkit-scrollbar{display:none}
 .icobtn{border:1px solid var(--line2);background:#222733;color:var(--txt);border-radius:6px;
   padding:4px 7px;cursor:pointer;font-size:12px;line-height:1;flex-shrink:0}
 .icobtn:hover{background:#2c3340;border-color:var(--accent)}
 .icobtn:active{transform:scale(.94)}

 /* 거주형태 보정 바 */
 .housebar{display:flex;align-items:center;gap:7px;margin:0 0 6px;background:var(--panel2);
   border:1px solid var(--line);border-radius:8px;padding:5px 8px}
 .housebar .hl{font-size:11.5px;font-weight:700;color:var(--muted);flex-shrink:0}
 .housebar select{flex:1;background:#222733;color:var(--txt);border:1px solid var(--line2);
   border-radius:6px;padding:5px 7px;font-size:12px;font-weight:600;outline:none;cursor:pointer}
 .housebar select:focus{border-color:var(--accent)}
 .housebar .hwarn{display:none;color:var(--sel);font-size:14px;flex-shrink:0}
 .housebar.mismatch .hwarn{display:inline}
 .housebar.mismatch select{border-color:var(--sel)}

 /* 진행도 */
 .prog{margin:3px 0 8px}
 .prog .row{display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted);margin-bottom:5px}
 .prog .row b{color:var(--txt)}
 .bar{height:6px;background:var(--panel2);border-radius:99px;overflow:hidden}
 .bar>i{display:block;height:100%;background:linear-gradient(90deg,var(--accent),var(--accent2));width:0%}

 /* 검색 + 리스트 */
 .lbl{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.4px;margin:9px 0 5px}
 #search{width:100%;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);
   color:var(--txt);font-size:12.5px;outline:none}
 #search:focus{border-color:var(--accent)}
 #list{margin-top:6px;border:1px solid var(--line);border-radius:8px;overflow-y:auto;background:var(--panel2);flex:1 1 0;min-height:130px}
 #list .opt{padding:7px 10px;cursor:pointer;border-bottom:1px solid var(--line);font-size:12px;
   white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:flex;align-items:center;gap:6px}
 #list .opt:last-child{border-bottom:none}
 #list .opt:hover{background:#222733}
 #list .opt.on{background:#1d3a5c;color:#fff}
 #list .opt .ck{flex-shrink:0;width:14px;text-align:center;font-size:11px}
 #list .opt .ix{flex-shrink:0;color:var(--muted);font-variant-numeric:tabular-nums;min-width:30px;text-align:right}
 #list .opt.done .ck{color:var(--ok-fg)}
 .nav{display:flex;gap:8px;margin-top:8px}
 .nav button{flex:1;padding:8px;border-radius:8px;border:1px solid var(--line2);background:var(--panel2);
   color:var(--txt);cursor:pointer;font-size:12.5px;font-weight:600}
 .nav button:hover{background:#2a303c;border-color:var(--accent)}
 .nav.pager button{flex:0 0 auto;min-width:34px;padding:8px 6px}
 .nav.pager #pageinfo{flex:1;display:flex;align-items:center;justify-content:center;gap:5px;
   font-size:12px;font-weight:600;color:var(--accent2);white-space:nowrap}
 .nav.pager #pagenum{width:46px;text-align:center;background:var(--panel);color:var(--accent2);
   border:1px solid var(--line2);border-radius:6px;padding:5px 3px;font-size:12px;font-weight:700;
   outline:none;font-variant-numeric:tabular-nums;-moz-appearance:textfield}
 .nav.pager #pagenum:focus{border-color:var(--accent)}
 .nav.pager #pagenum::-webkit-inner-spin-button,.nav.pager #pagenum::-webkit-outer-spin-button{-webkit-appearance:none;margin:0}

 /* 상태 pill */
 #stat{display:none}   /* 보정필요 정보창 숨김 — 공간 확보(JS는 계속 참조 가능) */
 #stat.ok{background:var(--ok-bg);color:var(--ok-fg)}
 #stat.bad{background:var(--bad-bg);color:var(--bad-fg)}
 #stat.na{background:var(--na-bg);color:var(--na-fg)}
 #stat .why{font-weight:500;font-size:11.5px;margin-top:4px;opacity:.92}

 /* 모드 세그먼트 */
 .seg{display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;margin:5px 0 8px}
 .seg button{padding:8px 3px;border-radius:8px;border:1px solid var(--line2);background:var(--panel2);
   color:var(--txt);cursor:pointer;font-size:11.5px;font-weight:700;display:flex;align-items:center;
   justify-content:center;gap:3px;transition:.12s;white-space:nowrap}
 .seg button .k{font-size:10px;opacity:.55;font-weight:600}
 .seg button:hover{border-color:var(--accent)}
 .seg button.on{color:#0b0d12}
 .seg button[data-m=role].on{background:var(--sel);border-color:var(--sel)}
 .seg button[data-m=adj].on{background:var(--adj);border-color:var(--adj);color:#fff}
 .seg button[data-m=merge].on{background:var(--merge);border-color:var(--merge)}
 .seg button[data-m=del].on{background:var(--del);border-color:var(--del);color:#fff}
 .seg button[data-m=split].on{background:var(--split);border-color:var(--split);color:#0b0d12}
 .seg button[data-m=scale].on{background:var(--scale);border-color:var(--scale);color:#0b0d12}
 .seg button[data-m=add].on{background:var(--accent2);border-color:var(--accent2);color:#0b0d12}

 /* 도면찾기 필터 */
 .filters{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-bottom:7px}
 .filters select{background:var(--panel2);color:var(--txt);border:1px solid var(--line);
   border-radius:8px;padding:7px 8px;font-size:12px;outline:none;cursor:pointer}
 .filters select:focus{border-color:var(--accent)}
 .fcount{font-size:11px;color:var(--accent2);margin:5px 0 0;min-height:13px}

 /* 스케일 측정 오버레이 */
 .ruler{pointer-events:none}
 .ruler .line{stroke:var(--scale);stroke-width:3.5;stroke-linecap:round}
 .ruler .prev{stroke:var(--scale);stroke-width:2.5;stroke-dasharray:6 6;opacity:.85}
 .ruler .pt{fill:#fff;stroke:var(--scale);stroke-width:2.5}
 .ruler .tick{stroke:var(--scale);stroke-width:2}
 .ruler .lbl{font-size:16px;font-weight:800;fill:#fff;text-anchor:middle;dominant-baseline:central;
   paint-order:stroke;stroke:#0b0d12;stroke-width:4;stroke-linejoin:round}

 /* 모드별 동적 패널 */
 #ctx{background:var(--panel2);border:1px solid var(--line);border-radius:9px;padding:9px;margin-bottom:7px;min-height:0;flex-shrink:0}
 #ctx .ctitle{font-size:11px;font-weight:700;color:var(--muted);margin-bottom:7px}
 .pal{display:grid;grid-template-columns:1fr 1fr 1fr;gap:5px}
 .pal .chip{display:flex;align-items:center;gap:5px;padding:5px 6px;border-radius:7px;overflow:hidden;
   border:1px solid var(--line2);background:#222733;cursor:pointer;font-size:11px;font-weight:600;user-select:none;white-space:nowrap}
 .pal .chip:hover{border-color:#fff}
 .pal .chip .sw{width:11px;height:11px;border-radius:3px;flex-shrink:0}
 .pal .chip .k{font-size:9.5px;color:var(--muted);font-weight:700}
 .bigbtn{width:100%;padding:10px;border-radius:9px;border:none;cursor:pointer;font-size:13px;font-weight:800;margin-top:8px}
 .bigbtn.go{background:var(--merge);color:#0b0d12}
 .bigbtn.go:disabled{opacity:.4;cursor:not-allowed}
 .bigbtn.ghost{background:#222733;color:var(--txt);border:1px solid var(--line2);font-weight:600;margin-top:6px}
 .chiprow{display:flex;flex-wrap:wrap;gap:5px;margin:4px 0}
 .chiprow .t{padding:3px 8px;border-radius:6px;background:#0e2630;border:1px solid var(--merge);
   color:var(--merge);font-size:11px;font-weight:700}
 .chiprow .t.keep{background:var(--merge);color:#0b0d12}

 .help{font-size:11px;color:var(--muted);line-height:1.7;margin-top:6px}
 .help kbd{background:#222733;border:1px solid var(--line2);border-radius:4px;padding:1px 5px;
   font-family:ui-monospace,monospace;font-size:10.5px;color:var(--txt)}
 details.legend{margin-top:10px}
 details.legend summary{cursor:pointer;font-size:11.5px;color:var(--muted);font-weight:700;list-style:none}
 details.legend summary::-webkit-details-marker{display:none}
 details.legend summary:before{content:"▸ ";color:var(--accent)}
 details.legend[open] summary:before{content:"▾ "}

 /* 저장 바(고정) */
 .savebar{padding:12px 14px;border-top:1px solid var(--line);display:flex;gap:8px;background:var(--panel)}
 .memobar{padding:8px 14px 0;display:flex;flex-direction:column;gap:6px;background:var(--panel)}
 .memobar textarea{width:100%;box-sizing:border-box;resize:vertical;min-height:30px;font-size:12px;
   background:#0e1117;color:var(--txt);border:1px solid var(--line2);border-radius:8px;padding:7px 9px;outline:none}
 .memobar textarea:focus{border-color:var(--accent)}
 #hold{padding:9px;border-radius:8px;border:1px solid #b78a2e;background:#3a2e10;color:#fcd34d;
   cursor:pointer;font-size:12.5px;font-weight:700}
 #hold:hover{border-color:#fcd34d}
 .holdchk{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--txt);margin-bottom:7px;cursor:pointer}
 .opt.held .ck{color:#fcd34d}
 #save{flex:1;padding:11px;border-radius:9px;border:none;cursor:pointer;font-size:13.5px;font-weight:800;
   background:var(--accent);color:#fff}
 #save.dirty{background:var(--sel);color:#0b0d12;animation:pulse 1.6s infinite}
 @keyframes pulse{0%,100%{box-shadow:0 0 0 0 rgba(245,158,11,.4)}50%{box-shadow:0 0 0 6px rgba(245,158,11,0)}}
 #undo{padding:11px 13px;border-radius:9px;border:1px solid var(--line2);background:var(--panel2);
   color:var(--txt);cursor:pointer;font-size:13px}
 #undo:disabled{opacity:.35;cursor:not-allowed}

 /* ── Canvas ── */
 #main{flex:1;position:relative;background:
   radial-gradient(circle at 1px 1px,#1c2027 1px,transparent 0) 0 0/22px 22px,#0b0d12}
 svg{width:100%;height:100vh;display:block;cursor:grab}
 svg.panning{cursor:grabbing}
 image{opacity:.95}
 .room{stroke-width:2;cursor:pointer;transition:fill-opacity .08s}
 .room{fill-opacity:.26;stroke:#0b0d12;stroke-opacity:.55}
 .room:hover{fill-opacity:.44}
 .room.sel{stroke:var(--sel);stroke-width:5;stroke-opacity:1;fill-opacity:.5}
 .room.vsel{stroke:#e11d48;stroke-width:3;stroke-opacity:1;fill-opacity:.18}
 .vh{fill:#fff;stroke:#e11d48;stroke-width:2;vector-effect:non-scaling-stroke;cursor:move}
 .vh:hover{fill:#fecdd3}
 .vdraw{fill:none;stroke:#e11d48;stroke-width:3;vector-effect:non-scaling-stroke;stroke-dasharray:6 4}
 .vdpt{fill:#e11d48;stroke:#fff;stroke-width:2;vector-effect:non-scaling-stroke}
 .vtools{display:flex;gap:4px;margin:6px 0}
 .vtools button{flex:1;padding:9px 0;font-size:14px;font-weight:700;border-radius:8px;border:2px solid #334155;background:#1e293b;color:#e2e8f0;cursor:pointer}
 .vtools button.on{border-color:#e11d48;background:#e11d48;color:#fff}
 .vbox{fill:#e11d48;fill-opacity:.12;stroke:#e11d48;stroke-width:1.5;vector-effect:non-scaling-stroke;stroke-dasharray:4 3}
 .vmid{fill:#e11d48;fill-opacity:.55;stroke:#fff;stroke-width:1;vector-effect:non-scaling-stroke;cursor:copy}
 .room.adjA{stroke:var(--adj);stroke-width:5;stroke-opacity:1;stroke-dasharray:9 5;fill-opacity:.5}
 .room.msel{stroke:var(--merge);stroke-width:5;stroke-opacity:1;fill-opacity:.5}
 .room.mkeep{stroke:var(--merge);stroke-width:6;stroke-opacity:1;fill-opacity:.58;stroke-dasharray:none}
 .room.delhover:hover{stroke:var(--del);stroke-width:5;stroke-opacity:1;fill:var(--del);fill-opacity:.4}
 .room.ssel{stroke:var(--split);stroke-width:5;stroke-opacity:1;fill-opacity:.5}
 .cut{pointer-events:none}
 .cut .line{stroke:var(--split);stroke-width:3.5;stroke-linecap:round}
 .cut .ext{stroke:var(--split);stroke-width:1.5;stroke-dasharray:7 7;opacity:.55}
 .cut .prev{stroke:var(--split);stroke-width:2.5;stroke-dasharray:6 6;opacity:.85}
 .cut .pt{fill:#fff;stroke:var(--split);stroke-width:2.5}
 .cut .swatch{stroke:#0b0d12;stroke-width:2.5}
 .cut .sl{font-size:17px;font-weight:800;fill:#fff;text-anchor:middle;dominant-baseline:central;
   paint-order:stroke;stroke:#0b0d12;stroke-width:4;stroke-linejoin:round}
 .gcon line{pointer-events:none}
 .gcon .door{stroke:#16a34a;stroke-width:3}
 .gcon .open{stroke:#2563eb;stroke-width:2.5;stroke-dasharray:9 7}
 .gcon circle.openpt{fill:#2563eb;stroke:#fff;stroke-width:1.4}
 .gcon text.tlab{font-size:11px;font-weight:700;fill:#b45309;stroke-width:3px}
 .gcon .tagln{stroke:#f59e0b;stroke-width:2.2;opacity:.95}
 .gcon .tagref{stroke:#fcd34d;stroke-width:1.2;stroke-dasharray:2 3}
 .gcon polygon.tagpt{fill:#f59e0b;stroke:#78350f;stroke-width:1.4}
 .gcon .outstub{stroke:#64748b;stroke-width:2;stroke-dasharray:4 3}
 .gcon rect.nopos{fill:none;stroke:#94a3b8;stroke-width:2;stroke-dasharray:3 2}
 .gcon text.olab{font-size:11px;font-weight:700;fill:#475569;stroke-width:3px}
 .gcon text.dlab{font-size:11px;font-weight:700;fill:#166534;stroke-width:3px}
 .gcon .win{stroke:#9333ea;stroke-width:2.5;stroke-dasharray:2 5;stroke-linecap:round}
 .gcon .winout{stroke:#9333ea;stroke-width:2;stroke-dasharray:2 4;opacity:.9}
 .gcon rect.winout{fill:#9333ea;stroke:#fff;stroke-width:1.2}
 .gcon text.wout{font-size:11px;font-weight:700;fill:#6b21a8;stroke-width:3px}
 .gcon .bad{stroke:#dc2626;stroke-width:4}
 .gcon rect{fill:#16a34a;stroke:#fff;stroke-width:1.5;pointer-events:none}
 .gcon rect.bad{fill:#dc2626}
 .gcon text.wlab{font-size:12px;font-weight:800;fill:#9333ea;stroke-width:3px}
 .gcon text{font-size:14px;font-weight:800;fill:#dc2626;paint-order:stroke;stroke:#fff;stroke-width:4px;pointer-events:none;text-anchor:middle}
 #gctog.off{opacity:.45}
 .rlabel{font-size:19px;fill:#fff;font-weight:800;pointer-events:none;
   paint-order:stroke;stroke:#0b0d12;stroke-width:4.5;stroke-linejoin:round}
 .rbadge{pointer-events:none}
 .rbadge circle{fill:var(--merge);stroke:#0b0d12;stroke-width:2}
 .rbadge text{fill:#0b0d12;font-size:15px;font-weight:800;text-anchor:middle;dominant-baseline:central}
 .edge{pointer-events:none}
 /* 오버레이 끄기(H) — 주석을 숨겨 원본 도면만 본다. svg 요소에 .noov 토글(재렌더에도 유지) */
 svg.noov .room,svg.noov .rlabel,svg.noov .edge,svg.noov .rbadge{display:none}

 #toast{position:absolute;top:16px;left:50%;transform:translateX(-50%) translateY(-8px);
   background:#0b0d12;color:#fff;padding:9px 16px;border-radius:9px;font-size:13px;font-weight:600;
   border:1px solid var(--line2);opacity:0;transition:.18s;pointer-events:none;box-shadow:0 8px 28px rgba(0,0,0,.5)}
 #toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
 #pngwarn{position:absolute;bottom:14px;left:14px;background:#3a2e10;color:#fcd34d;padding:6px 11px;
   border-radius:7px;font-size:12px;display:none;border:1px solid #6b5616}
 #hud{position:absolute;bottom:14px;right:14px;display:flex;gap:8px}
 #hud button{background:var(--panel);border:1px solid var(--line2);color:var(--txt);border-radius:8px;
   padding:7px 11px;cursor:pointer;font-size:12px;font-weight:600}
 #hud button:hover{border-color:var(--accent)}
 #hud button.off{background:var(--accent2);color:#0b0d12;border-color:var(--accent2)}
 .modetag{position:absolute;top:14px;left:14px;padding:6px 12px;border-radius:99px;font-size:12px;
   font-weight:800;background:var(--panel);border:1px solid var(--line2)}
</style></head><body>
<div id="side">
 <div class="brand"><span class="dot"></span>정보 보정 에디터</div>
 <div class="scroll">
   <div class="idbar">
     <code id="pid" title="현재 도면 ID — 클릭하면 전체 선택">—</code>
     <button class="icobtn" id="copyId" title="ID 복사">📋</button>
   </div>
   <div class="housebar" title="파일명 접두는 원본 라벨 — 실물과 다르면 여기서 바로잡으세요">
     <span class="hl">🏠 거주형태</span>
     <select id="house"></select>
     <span class="hwarn" id="housewarn" title="파일명 접두와 거주형태가 다름">⚠</span>
   </div>
   <div class="housebar" title="평면도 구분(단위세대/층평면도)과 세대수 — 현관 수에서 기본값. ADR-0016 생성조건">
     <span class="hl">📐 평면도</span>
     <select id="scope"></select>
     <input id="units" type="number" min="1" max="99" title="세대수(층평면도일 때 N, 단위세대=1)" style="width:46px">
     <span class="hl" style="flex-shrink:0">세대</span>
   </div>
   <div class="prog">
     <div class="row"><span>보정 완료 (전체 중)</span><span><b id="pdone">0</b> / <span id="ptot">0</span></span></div>
     <div class="bar"><i id="pbar"></i></div>
   </div>

   <div id="stat" class="na">—</div>

   <div class="lbl">편집 모드</div>
   <div class="seg">
     <button data-m="role" class="on">🎨 역할 <span class="k">R</span></button>
     <button data-m="merge">⛓ 합치기 <span class="k">M</span></button>
     <button data-m="del">🗑 삭제 <span class="k">D</span></button>
     <button data-m="split">✂ 나누기 <span class="k">S</span></button>
     <button data-m="add">➕ 신규 <span class="k">N</span></button>
     <button data-m="vertex">✋ 꼭짓점 <span class="k">V</span></button>
     <button data-m="scale">📏 스케일 <span class="k">L</span></button>
   </div>
   <div id="ctx"></div>

   <div class="filters">
     <select id="fHouse" title="주거형태로 거르기"><option value="">주거형태 전체</option></select>
     <select id="fScope" title="단위세대/층평면도로 거르기"><option value="">단위/층 전체</option></select>
   </div>
   <label class="holdchk"><input type="checkbox" id="fGroup" checked>
     🔁 같은 도면 묶기 <span id="grpinfo" class="gtag"></span></label>
   <label class="holdchk"><input type="checkbox" id="fHold"> 🔖 모호(보류)만 보기</label>
   <div id="sibbox" class="sibbox"></div>
   <a class="dedup" href="dedup" target="_blank"
      title="같은 도면 사본을 묶어 비교·전파">🔁 중복 검수</a>
   <input id="search" placeholder="ID 일부로 검색 (예: cb4a)">
   <div class="nav pager">
     <button id="pprev" title="이전 100개">◀◀</button>
     <button id="prev" title="이전">◀</button>
     <span id="pageinfo" title="페이지 번호 입력 후 Enter로 바로 이동">
       <input id="pagenum" type="number" min="1" value="1" title="페이지 번호 입력 후 Enter">
       <span>/ <b id="pagetot">1</b></span>
     </span>
     <button id="next" title="다음">▶</button>
     <button id="pnext" title="다음 100개">▶▶</button>
   </div>
   <div id="listcount" class="fcount"></div>
   <div id="list"></div>

   <details class="legend"><summary>범례 · 조작</summary>
   <div class="help">
     <span style="color:var(--sel)">●</span> 선택 ·
     <span style="color:var(--merge)">●</span> 합치기 ·
     <span style="color:var(--del)">●</span> 삭제 ·
     <span style="color:var(--split)">●</span> 나누기 ·
     <span style="color:var(--scale)">●</span> 스케일<br>
     <kbd>휠</kbd> 확대 · <kbd>드래그</kbd> 이동 · <kbd>F</kbd> 맞춤 · <kbd>H</kbd> 오버레이 끄기(원본만)<br>
     <kbd>R</kbd><kbd>M</kbd><kbd>D</kbd><kbd>S</kbd><kbd>N</kbd><kbd>V</kbd><kbd>L</kbd> 모드 · <kbd>Ctrl+Z</kbd> 되돌리기 · <kbd>Ctrl+S</kbd> 저장<br>
     <b>배경 = 원본 도면</b> — 라벨에 가려 안 보이면 <kbd>H</kbd>로 주석을 끄세요.
   </div></details>
 </div>
 <div class="memobar">
   <textarea id="memo" placeholder="📝 메모 — 애매한 점 기록 (예: 치수선 안 보임 · 복도 경계 애매)"></textarea>
   <button id="hold" title="모호로 표시하고 다음 도면으로 넘어가기">🔖 보류(모호) — 저장하고 다음</button>
 </div>
 <div class="savebar">
   <button id="undo" disabled title="되돌리기 (Ctrl+Z)">↶</button>
   <button id="save">💾 저장</button>
 </div>
</div>
<div id="main">
  <svg id="svg"></svg>
  <div class="modetag" id="modetag">🎨 역할</div>
  <div id="toast"></div>
  <div id="pngwarn">⚠ 원본 PNG 없음(인덱싱중일 수 있음) — 해석만 표시</div>
  <div id="hud"><button id="ovtog" title="주석 겹쳐보기 끄기/켜기 — 원본 도면만 보기 (H)">👁 오버레이</button><button id="gctog" title="기하 연결 보기 — 초록 실선=문, 파란 긴점선=개방공간, 보라 짧은점선=창, 보라 네모=외벽창(belongs_to 방 이름 표시), 빨강=끊어짐 (G)">🔗 기하연결</button><button id="fit">맞춤 (F)</button></div>
</div>
<script>
const NS='http://www.w3.org/2000/svg', svg=document.getElementById('svg');
const PALETTE=__PAL__, ROLE_COLOR=__COL__, HOUSES=__HOUSE__, SCOPES=__SCOPES__;
const SCOPE_KO=Object.fromEntries(SCOPES), SCOPE_VALS=SCOPES.map(s=>s[0]);
const HOUSING_NORM={APT:'apartment',DEH:'detached',ROW:'rowhouse'};
const MODES={role:'🎨 역할',merge:'⛓ 합치기',del:'🗑 삭제',split:'✂ 나누기',add:'➕ 신규',vertex:'✋ 꼭짓점',scale:'📏 스케일'};
// 역할 단축키 — 모드/전역 핫키와 충돌하지 않게 숫자 1..0 후 '안전한' 문자만 순서대로 배정.
//   칩 라벨(renderCtx)과 키 핸들러가 같은 배열(PKEYS/PKEY2I)을 공유 → "라벨=실제동작".
//   기존 버그: 파우더룸=d(삭제모드), 기타=e(현관), 구조물=f(맞춤), 엘리베이터홀=h(오버레이) 등이
//   전역 핫키에 가려 무반응. 예약키를 배정 풀에서 빼서 근본 차단.
const RESERVED_KEYS=new Set(['f','h','n','r','m','d','s','l','o','v']);   // 모드/전역 단일문자 핫키
const _SAFE_LETTERS=[];for(let _c=97;_c<=122;_c++){const _ch=String.fromCharCode(_c);if(!RESERVED_KEYS.has(_ch))_SAFE_LETTERS.push(_ch);}
const _DIGITS=['1','2','3','4','5','6','7','8','9','0'];
const PKEYS=PALETTE.map((r,i)=> i<10 ? _DIGITS[i] : (_SAFE_LETTERS[i-10]||''));   // 팔레트 index→키
const PKEY2I={};PKEYS.forEach((k,i)=>{if(k)PKEY2I[k]=i;});                          // 키→index(역인덱스)
let G=null,GID=null,dirty=false,mode='role',sel=null,adjA=null,mergeSel=[],vb=null;
let splitSel=null,cutPts=[],splitRoles=null,snapOrtho=true;
let rulerPts=[];                              // 스케일 측정 2점
let vSel=null,vDrag=null,vSnap=true,WALLDIRS=[0];
let vDraw=null,vTool='move',vBox=null;   // 도구: move 이동 · add 추가 · del 삭제 / 삭제 상자   // 새로 그리기: {pts:[], target: 방 id 또는 null(새 방)}   // 꼭짓점 편집: 선택 방·끌기 중·스냅·도면 벽 방향
let addPts=[],addRole='실외기실',addSnap=true;  // 신규 노드: 사각형 대각 2점 + 기본 역할 + 코너 스냅
let overlayOn=true;                           // 주석 겹쳐보기(H로 토글)
let geomOn=false;                             // 기하 연결 보기(G) — 문/개방 연결선
let LIST=[],undoStack=[];
let OFFSET=0,MATCHED=0;const NPP=100;   // 페이지네이션: 현재 페이지 시작인덱스 / 결과셋 총개수 / 페이지당 개수
function evToUser(ev){const pt=svg.createSVGPoint();pt.x=ev.clientX;pt.y=ev.clientY;
  const u=pt.matrixTransform(svg.getScreenCTM().inverse());return [u.x,u.y];}
// 컷 직각 스냅: 시작점 p0 기준, 우세축으로 끝점을 수평/수직 정렬(박스형). Shift=자유각.
function snapPt(p0,p1,ev){
  if(!snapOrtho||(ev&&ev.shiftKey))return p1;
  const dx=p1[0]-p0[0],dy=p1[1]-p0[1];
  return Math.abs(dx)>=Math.abs(dy)?[p1[0],p0[1]]:[p0[0],p1[1]];}
function defaultRoles(role){role=role||'';
  if(role.indexOf('거실')>=0)return['거실','복도'];
  if(role.indexOf('드레스')>=0)return['드레스룸','파우더룸'];
  return[role||'기타','복도'];}

function el(t,a,p){const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e;}
function toast(s){const t=document.getElementById('toast');t.textContent=s;t.classList.add('show');
  clearTimeout(t._);t._=setTimeout(()=>t.classList.remove('show'),1500);}
function colorOf(r){return ROLE_COLOR[r]||'#9aa3b2';}
function setDirty(d){dirty=d;const b=document.getElementById('save');
  b.classList.toggle('dirty',d);b.textContent=d?'💾 저장 *':'💾 저장';}
function pushUndo(){try{undoStack.push(JSON.stringify(G));if(undoStack.length>40)undoStack.shift();
  document.getElementById('undo').disabled=false;}catch(e){}}
function undo(){if(!undoStack.length)return;G=JSON.parse(undoStack.pop());
  document.getElementById('undo').disabled=!undoStack.length;sel=null;adjA=null;mergeSel=[];
  setDirty(true);render();showStatusLocal();toast('되돌림');}
function showStatusLocal(){/* 로컬 변경 후엔 게이트 재판정은 저장 시 — 표시는 유지 */}
// 오버레이(주석) 끄기/켜기 — 라벨·채움이 원본을 가릴 때 원본만 본다. svg에 .noov 토글(재렌더 유지).
function toggleGeom(){geomOn=!geomOn;
  const b=document.getElementById('gctog');if(b)b.classList.toggle('off',!geomOn);
  render();toast('기하 연결 '+(geomOn?'켜짐 — 실선=문, 점선=개방, 빨강=끊어짐':'꺼짐'));}

function toggleOverlay(){overlayOn=!overlayOn;svg.classList.toggle('noov',!overlayOn);
  const b=document.getElementById('ovtog');if(b)b.classList.toggle('off',!overlayOn);
  toast('주석 겹쳐보기 '+(overlayOn?'켜짐':'꺼짐 — 원본만'));}

// ── 목록/검색 ───────────────────────────────────────────────────────────────
async function loadList(q,off){
  OFFSET=(off==null?0:off);
  const fh=document.getElementById('fHouse').value, fk=document.getElementById('fScope').value;
  const hold=document.getElementById('fHold')&&document.getElementById('fHold').checked;
  const grp=document.getElementById('fGroup')&&document.getElementById('fGroup').checked;
  let url='api/graphs?n='+NPP+'&offset='+OFFSET+(grp?'&group=1':'')+(q?'&q='+encodeURIComponent(q):'')
    +(fh?'&house='+encodeURIComponent(fh):'')+(fk?'&scope='+encodeURIComponent(fk):'')+(hold?'&hold=1':'');
  const r=await(await fetch(url)).json();
  LIST=r.items;
  MATCHED=(r.matched!=null?r.matched:r.total);
  if(r.offset!=null)OFFSET=r.offset;                 // 서버가 마지막 페이지로 클램프했을 수 있음
  document.getElementById('pdone').textContent=r.corrected;
  document.getElementById('ptot').textContent=r.total;
  document.getElementById('pbar').style.width=(r.total?100*r.corrected/r.total:0).toFixed(1)+'%';
  // 필터 결과 개수 표시(전체와 다를 때만)
  const lbl=document.getElementById('listcount');
  const extra=(r.held)?(' · 🔖 보류 '+r.held):'';
  if(lbl)lbl.textContent=((r.filtered!=null&&(fh||fk||hold))?('검색결과 '+r.filtered+'개'+(r.indexing?' · 인덱싱중…':'')):'')+extra;
  const gi=document.getElementById('grpinfo');
  if(gi)gi.textContent=r.grouped?('고유 '+MATCHED.toLocaleString()+'건'):(r.dedup?'':'(인덱스 없음)');
  renderList();updatePageInfo();
  if(!GID&&LIST.length)loadGraph(LIST[0].id);
}
function renderList(){
  const box=document.getElementById('list');box.innerHTML='';
  LIST.forEach((o,i)=>{const gi=OFFSET+i+1;const d=document.createElement('div');   // gi = 전체 기준 번호
    d.className='opt'+(o.held?' held':o.corrected?' done':'')+(o.id===GID?' on':'');
    d.innerHTML='<span class="ck">'+(o.held?'🔖':o.corrected?'✔':'·')+'</span>'
      +'<span class="ix">'+gi+'.</span>'+o.id.replace(/^(APT|DEH|ROW)_FP_/,'')
      +(o.copies>1?'<span class="cp">×'+o.copies+'</span>':'');
    d.title='#'+gi+'  '+o.id+(o.copies>1?('\n같은 도면 '+o.copies+'장 (미보정 '+o.pending+')'):'');d.onclick=()=>{vb=null;loadGraph(o.id);};box.appendChild(d);});
}
function updatePageInfo(){
  const pi=document.getElementById('pageinfo');
  const pp=document.getElementById('pprev'),pn=document.getElementById('pnext');
  const pages=Math.max(1,Math.ceil(MATCHED/NPP)),cur=Math.floor(OFFSET/NPP)+1;
  const inp=document.getElementById('pagenum'),tot=document.getElementById('pagetot');
  if(inp&&document.activeElement!==inp){inp.value=cur;}   // 편집 중이면 덮어쓰지 않음
  if(inp)inp.max=pages;
  if(tot)tot.textContent=pages;
  if(pi)pi.title=MATCHED?((OFFSET+1)+'–'+Math.min(OFFSET+NPP,MATCHED)+' / '+MATCHED):'';
  if(pp)pp.disabled=(OFFSET<=0);
  if(pn)pn.disabled=(OFFSET+NPP>=MATCHED);
}
function markInList(id,kind){   // 저장/보류 후 재조회(필터 재판정으로 항목이 사라짐) 대신 현재 항목 상태만 제자리 갱신
  const it=LIST.find(o=>o.id===id); if(!it){renderList();return;}
  const wasDone=it.corrected&&!it.held;
  if(kind==='held'){it.held=true;it.corrected=false;} else {it.held=false;it.corrected=true;}
  const nowDone=it.corrected&&!it.held;
  if(nowDone!==wasDone){       // 보정 완료 카운트/진행바 로컬 반영
    const pd=document.getElementById('pdone');
    if(pd){const v=Math.max(0,(parseInt(pd.textContent,10)||0)+(nowDone?1:-1));pd.textContent=v;
      const tot=parseInt(document.getElementById('ptot').textContent,10)||0;
      const pb=document.getElementById('pbar');if(pb&&tot)pb.style.width=(100*v/tot).toFixed(1)+'%';}}
  renderList();
}
async function loadGraph(id){
  const r=await(await fetch('api/graph/'+id)).json();
  if(r.error){toast('로드 실패: '+r.error);return;}
  G=r.graph;GID=id;sel=null;vSel=null;vDrag=null;vDraw=null;WALLDIRS=r.wall_dirs||[0];adjA=null;mergeSel=[];rulerPts=[];undoStack=[];
  EDITED=!!r.edited;
  showSiblings(id);
  document.getElementById('undo').disabled=true;setDirty(false);
  document.getElementById('pid').textContent=id;
  document.getElementById('memo').value=(G.meta&&G.meta.notes)||'';
  syncHouse();syncUnit();showStatus(r.status);renderList();render();
}

// ── 거주형태 보정 ────────────────────────────────────────────────────────────
function curHouse(){const m=(G&&G.meta)||{};return m.house_type||(G&&G.house)||'';}
function syncHouse(){                       // 로드/변경 후 select·경고 동기화
  const hsel=document.getElementById('house');const cur=curHouse();
  hsel.value=HOUSES.some(h=>h[0]===cur)?cur:'';
  const prefix=(GID||'').split('_')[0];     // 파일명 접두(원본 라벨)
  document.querySelector('.housebar').classList.toggle('mismatch',!!cur&&!!prefix&&cur!==prefix);
}
function setHouse(code){                     // g.house · meta.house_type · meta.housing_type 일관 적용
  if(!G||curHouse()===code)return;
  pushUndo();G.house=code;G.meta=G.meta||{};
  G.meta.house_type=code;G.meta.housing_type=HOUSING_NORM[code]||code;
  setDirty(true);syncHouse();
  toast('거주형태 → '+code+(code===(GID||'').split('_')[0]?'':' (파일명 접두와 다름 — 메타만 보정)'));
}

// ── 생성 단위(평면도 구분)+세대수 — ADR-0016 plan_scope/units, 현관 수 기본 ───────
function nEntrance(){return Object.values((G&&G.rooms)||{}).filter(r=>r.role==='현관').length;}
function curUnits(){const m=(G&&G.meta)||{};
  return Number.isInteger(m.units)?m.units:Math.max(1,nEntrance());}
function curScope(){const m=(G&&G.meta)||{};
  return SCOPE_VALS.includes(m.plan_scope)?m.plan_scope:(curUnits()<=1?'unit':'floor');}
function syncUnit(){
  const sc=curScope();
  document.getElementById('scope').value=sc;
  const u=document.getElementById('units');
  u.value=sc==='unit'?1:curUnits();u.disabled=(sc==='unit');   // 단위세대=항상 1
}
function setScope(s){if(!G||!SCOPE_VALS.includes(s)||curScope()===s)return;
  pushUndo();G.meta=G.meta||{};G.meta.plan_scope=s;
  G.meta.units=(s==='unit')?1:Math.max(1,curUnits());          // unit→1, floor→현재값
  setDirty(true);syncUnit();toast('평면도 → '+SCOPE_KO[s]);}
function setUnits(n){n=Math.max(1,Math.min(99,parseInt(n,10)||1));if(!G||curUnits()===n)return;
  pushUndo();G.meta=G.meta||{};G.meta.units=n;
  if(n>1)G.meta.plan_scope='floor';                            // 2세대+ = 층평면도
  else if(!SCOPE_VALS.includes(G.meta.plan_scope))G.meta.plan_scope='unit';
  setDirty(true);syncUnit();toast('세대수 → '+n);}

function showStatus(st){
  const e=document.getElementById('stat');
  if(!st||st.clean===null){e.className='na';e.textContent='판정 불가';return;}
  if(st.clean){e.className='ok';e.innerHTML='✅ 변환 통과 — 사용가능';}
  else{e.className='bad';e.innerHTML='❌ 보정 필요<div class="why">'+(st.reasons||[]).join(' · ')+'</div>';}
}

// ── 형제 도면(같은 도면 사본) 전파 ──────────────────────────────────────────
//    보정 1건 → 나머지 사본에 좌표 변환으로 복사. 기존 보정은 안 건드림(fill 모드).
let SIB=null,EDITED=false;
async function showSiblings(id){
  const box=document.getElementById('sibbox');if(!box)return;
  SIB=null;box.style.display='none';box.innerHTML='';
  const it=LIST.find(o=>o.id===id);
  let sig=it&&it.sig;
  if(!sig){try{sig=(await(await fetch('api/dedup/find/'+encodeURIComponent(id))).json()).sig;}
           catch(e){return;}}
  if(!sig)return;
  let g;try{g=await(await fetch('api/dedup/group/'+sig)).json();}catch(e){return;}
  if(!g||g.error||!g.n||g.n<2)return;
  SIB={sig,pending:g.pending};
  box.style.display='block';
  // 전파는 '저장된 보정'을 복사하는 것 — 이 도면이 아직 미보정이면 원본이 없다.
  const ready=EDITED, n=g.pending;
  box.innerHTML='🔁 같은 도면 <b>'+g.n+'장</b> · 미보정 <b>'+n+'</b>건'
    +(ready?'':'<div style="color:#ffb454;margin-top:3px">이 도면을 먼저 보정·저장하세요</div>')
    +'<button id="sibgo"'+(ready&&n?'':' disabled')+'>'
    +(!ready?'저장 후 복사 가능':(n?('이 보정을 형제 '+n+'건에 복사'):'미보정 형제 없음'))
    +'</button>';
  const b=document.getElementById('sibgo');
  if(b&&ready&&n)b.onclick=()=>propagateSiblings();
}
async function propagateSiblings(){
  if(!SIB||!GID)return;
  if(dirty){toast('먼저 저장하세요 — 저장된 보정만 복사됩니다');return;}
  if(!confirm('아직 보정 안 된 같은 도면 '+SIB.pending+'건에 이 보정을 복사합니다.\n'
             +'다른 사람이 이미 보정한 건 건드리지 않습니다.\n진행할까요?'))return;
  const b=document.getElementById('sibgo');if(b){b.disabled=true;b.textContent='복사 중…';}
  const r=await(await fetch('api/dedup/propagate',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({sig:SIB.sig,source:GID,mode:'fill'})})).json();
  if(r.error){toast('❌ '+r.error);if(b){b.disabled=false;}return;}
  toast('✅ 형제 '+r.written+'건에 복사'+(r.n_skipped?(' · 스킵 '+r.n_skipped):''));
  showSiblings(GID);
}

// ── 캔버스 ──────────────────────────────────────────────────────────────────
function bbox(){const b=G.bbox_px||[0,0,1000,1000];const pad=Math.max(b[2],b[3])*0.06;
  return [b[0]-pad,b[1]-pad,b[2]+2*pad,b[3]+2*pad];}
function ctrOf(id){const r=(G.rooms||{})[id];if(!r)return null;
  if(r.centroid)return r.centroid;
  if(r.polygon&&r.polygon.length)return r.polygon[0];return null;}

// 기하 연결 — **도면처럼 읽히게.** 방 중심까지 긴 선을 긋지 않는다.
// 사용자(2026-11-13): 중심으로 선이 모여 거미줄이 됐다 → "완전 별로다".
//   · 개구부는 **벽 위 제자리**에 서고, 거기서 **양쪽으로 짧은 꼬리**만 낸다.
//     꼬리가 들어가는 방이 곧 연결이다. 긴 선이 필요 없다.
//   · 한쪽이 외부면 꼬리가 하나뿐이고 끝에 '외부' 라고 적는다.
//   · 개방 경계도 **맞닿은 자리**에 표시한다(방 중심끼리 잇지 않는다).
function drawGeomLinks(){
  const g=el('g',{class:'gcon'},svg);
  const R=G.rooms||{};
  let nBad=0,nOut=0,nNoPos=0;
  const TAIL=26;


  function ctrP(id){const c=ctrOf(id);return c?{x:c[0],y:c[1]}:null;}

  // 개구부 하나: 벽 위 마커 + 방 쪽으로 짧은 꼬리
  function mark(p,rooms,kind,outside,label,bad,shape){
    const cls=bad?'bad':(kind==='window'?'win':(kind==='tag'?'tagln':'door'));
    const dirs=[];
    for(const rid of rooms){
      const c=ctrP(rid); if(!c)continue;
      let dx=c.x-p[0],dy=c.y-p[1];const L=Math.hypot(dx,dy)||1;dx/=L;dy/=L;
      dirs.push([dx,dy]);
      // 방 중심까지 **전체 선**. 짧은 꼬리는 무엇과 무엇이 이어지는지 안 보였다.
      el('line',{x1:p[0],y1:p[1],x2:c.x,y2:c.y,class:cls},g);
    }
    if(outside||rooms.length===0){
      let dx=0,dy=0;
      for(const d of dirs){dx-=d[0];dy-=d[1];}
      if(!dirs.length){dx=0;dy=-1;}
      const L=Math.hypot(dx,dy)||1;
      const ex=p[0]+dx/L*TAIL, ey=p[1]+dy/L*TAIL;
      el('line',{x1:p[0],y1:p[1],x2:ex,y2:ey,class:'outstub'},g);
      const t=el('text',{x:ex+dx/L*8,y:ey+dy/L*8,class:'olab'},g);t.textContent='외부';
      nOut++;
    }
    if(shape==='diamond'){
      const d=7;
      el('polygon',{points:[[p[0],p[1]-d],[p[0]+d,p[1]],[p[0],p[1]+d],[p[0]-d,p[1]]]
        .map(v=>v.join(',')).join(' '),class:'tagpt'},g);
    }else{
      const s=kind==='window'?5:6;
      el('rect',{x:p[0]-s,y:p[1]-s,width:s*2,height:s*2,
                 class:(bad?'bad':(kind==='window'?'winout':''))},g);
    }
    if(label){
      const t=el('text',{x:p[0],y:p[1]-11,
        class:bad?'bad':(kind==='window'?'wout':(kind==='tag'?'tlab':'dlab'))},g);
      t.textContent=label;
    }
  }

  // ① 개방 경계 — 맞닿은 자리에 표시한다(중심끼리 잇지 않는다)
  for(const e of (G.edges||[])){
    if(e.via!=='open')continue;
    const a=ctrP(e.from),b=ctrP(e.to);
    if(!a||!b){nBad++;continue;}
    // 두 방 경계의 대략 중점 = 두 중심의 중간을 가까운 폴리곤 변에 투영하지 않고
    // 중간점으로 둔다(개방은 면이지 점이 아니다).
    // 맞닿은 자리 — rebuild_links 가 계산해 넣은 pos 를 쓴다.
    // 없으면 중심의 중간(옛 방식, 방 한가운데 떠 보인다)
    const m=e.pos?[e.pos[0],e.pos[1]]:[(a.x+b.x)/2,(a.y+b.y)/2];
    for(const c of [a,b]){
      let dx=c.x-m[0],dy=c.y-m[1];const L=Math.hypot(dx,dy)||1;
      el('line',{x1:m[0],y1:m[1],x2:c.x,y2:c.y,class:'open'},g);
    }
    el('circle',{cx:m[0],cy:m[1],r:5,class:'openpt'},g);
  }

  // ② 문
  for(const d of (G.doors||[])){
    const cn=(d.connects||[]).map(String).filter(x=>R[x]);
    const miss=(d.connects||[]).map(String).filter(x=>!R[x]);
    const p=d.position||(d.bbox_px?[d.bbox_px[0]+d.bbox_px[2]/2,d.bbox_px[1]+d.bbox_px[3]/2]:null);
    if(!p){nNoPos++;continue;}
    const ra=cn[0]?R[cn[0]]:null, rb=cn[1]?R[cn[1]]:null;
    const bad=(ra&&rb&&ra.role===rb.role&&ra.role!=='발코니')||miss.length>0;
    if(bad)nBad++;
    mark(p,cn,'door',!!d.to_outside,miss.length?('없는 방 '+miss.join(',')):'',bad);
  }

  // ③ 창
  for(const w of (G.windows||[])){
    const bt=String(w.belongs_to);
    const p=w.position||(w.bbox_px?[w.bbox_px[0]+w.bbox_px[2]/2,w.bbox_px[1]+w.bbox_px[3]/2]:null);
    if(!p)continue;
    let rooms=R[bt]?[bt]:[];
    for(const e of (G.edges||[])){
      if(e.via!=='window'||e.window_id!==w.id)continue;
      const a=String(e.from),b=String(e.to);
      if(a===bt&&R[b]&&rooms.indexOf(b)<0)rooms.push(b);
      else if(b===bt&&R[a]&&rooms.indexOf(a)<0)rooms.push(a);
    }
    const bad=!R[bt];
    if(bad)nBad++;
    mark(p,rooms,'window',rooms.length<2,bad?('없는 방 '+bt):'',bad);
  }

  const tag=document.getElementById('gctog');
  if(tag)tag.textContent=(nBad?('🔗 기하연결 ⚠'+nBad):'🔗 기하연결')
    +(nOut?(' · 외부 '+nOut):'')
    +(nNoPos?(' · 위치미상 '+nNoPos):'');
}

function render(){
  while(svg.firstChild)svg.removeChild(svg.firstChild);
  if(!vb)vb=bbox();
  svg.setAttribute('viewBox',vb.join(' '));
  const img=el('image',{href:'api/png/'+GID,x:0,y:0,preserveAspectRatio:'none'},svg);
  const probe=new Image();
  probe.onload=()=>{img.setAttribute('width',probe.naturalWidth);img.setAttribute('height',probe.naturalHeight);
    document.getElementById('pngwarn').style.display='none';};
  probe.onerror=()=>{document.getElementById('pngwarn').style.display='block';};
  probe.src='api/png/'+GID;

  // 기하 연결(G) — 문/개방 연결을 눈으로 확인한다. 이 정보가 화면에 없던 탓에
  // '방 보정은 맞는데 문 배정은 파싱 시점 그대로'인 도면을 아무도 못 잡았다.
  if(geomOn)drawGeomLinks();

  // 방: 큰 것 먼저 → 작은 것이 위에(겹침/중첩서 작은방 클릭 보장)
  const entries=Object.entries(G.rooms||{}).filter(([id,r])=>r.polygon&&r.polygon.length>=3);
  entries.sort((x,y)=>(y[1].area_px||0)-(x[1].area_px||0));
  for(const [id,r] of entries){
    let cls='room';
    if(mode==='role'&&sel===id)cls+=' sel';
    if(mode==='merge'){const i=mergeSel.indexOf(id);if(i===0)cls+=' mkeep';else if(i>0)cls+=' msel';}
    if(mode==='del')cls+=' delhover';
    if(mode==='split'&&splitSel===id)cls+=' ssel';
    if(mode==='vertex'&&vSel===id)cls+=' vsel';
    const po=el('polygon',{points:r.polygon.map(p=>p[0]+','+p[1]).join(' '),class:cls,
      fill:colorOf(r.role),'data-id':id},svg);
    po.addEventListener('click',ev=>{ev.stopPropagation();if(justPanned)return;onRoom(id,ev);});
  }
  // 라벨(맨 위, 비상호작용)
  for(const [id,r] of entries){const c=r.centroid||r.polygon[0];
    const t=el('text',{x:c[0],y:c[1],'text-anchor':'middle',class:'rlabel'},svg);t.textContent=r.role||'?';
    if(mode==='merge'){const i=mergeSel.indexOf(id);if(i>=0){
      const g=el('g',{class:'rbadge'},svg);el('circle',{cx:c[0]+30,cy:c[1]-20,r:13},g);
      const bt=el('text',{x:c[0]+30,y:c[1]-20},g);bt.textContent=(i+1);}}
  }
  if(mode==='split')drawCut();
  if(mode==='scale')drawRuler();
  if(mode==='add')drawAddRect();
  if(mode==='vertex'){if(vDraw)drawPreview();else drawVertexHandles();}
  document.getElementById('modetag').textContent=MODES[mode];
}
// 스케일 측정 오버레이(2점 + 미리보기 선). pointer-events:none.
function drawRuler(){
  if(!rulerPts.length)return;
  const g=el('g',{class:'ruler'},svg);
  const sz=Math.max((vb&&vb[2])||1000,(vb&&vb[3])||1000),tick=sz*0.012;
  if(rulerPts.length===1){const p=rulerPts[0];
    el('line',{class:'prev',id:'rulerprev',x1:p[0],y1:p[1],x2:p[0],y2:p[1]},g);}
  if(rulerPts.length===2){const[p0,p1]=rulerPts;
    el('line',{class:'line',x1:p0[0],y1:p0[1],x2:p1[0],y2:p1[1]},g);
    const dx=p1[0]-p0[0],dy=p1[1]-p0[1],L=Math.hypot(dx,dy)||1,nx=-dy/L,ny=dx/L;
    [p0,p1].forEach(p=>el('line',{class:'tick',x1:p[0]-nx*tick,y1:p[1]-ny*tick,x2:p[0]+nx*tick,y2:p[1]+ny*tick},g));
    const mx=(p0[0]+p1[0])/2,my=(p0[1]+p1[1])/2;
    const t=el('text',{class:'lbl',x:mx+nx*tick*1.6,y:my+ny*tick*1.6},g);
    t.textContent=Math.round(L)+'px';}
  rulerPts.forEach(p=>el('circle',{class:'pt',cx:p[0],cy:p[1],r:6},g));
}
// 컷 오버레이(선택방·점·컷선·연장·좌우 역할 스와치). 전부 pointer-events:none.
function drawCut(){
  if(!splitSel||!cutPts.length)return;
  const g=el('g',{class:'cut'},svg);
  const span=Math.max((vb&&vb[2])||1000,(vb&&vb[3])||1000);
  if(cutPts.length===1){
    const p=cutPts[0];
    el('line',{class:'prev',id:'cutprev',x1:p[0],y1:p[1],x2:p[0],y2:p[1]},g);
  }
  if(cutPts.length===2){
    const [p0,p1]=cutPts;let dx=p1[0]-p0[0],dy=p1[1]-p0[1];const L=Math.hypot(dx,dy)||1;
    const ux=dx/L,uy=dy/L,ext=span*0.5;
    el('line',{class:'ext',x1:p0[0]-ux*ext,y1:p0[1]-uy*ext,x2:p1[0]+ux*ext,y2:p1[1]+uy*ext},g);
    el('line',{class:'line',x1:p0[0],y1:p0[1],x2:p1[0],y2:p1[1]},g);
    // 좌(roles[0], _side>0): 오프셋(-dy,dx) ↔ 서버 _side와 일치. 우(roles[1]): (dy,-dx).
    const roles=splitRoles||defaultRoles(G.rooms[splitSel].role);
    const off=Math.max(L*0.32,span*0.06),mx=(p0[0]+p1[0])/2,my=(p0[1]+p1[1])/2;
    const sides=[[-uy,ux,roles[0],'좌'],[uy,-ux,roles[1],'우']];
    sides.forEach(([nx,ny,role,tag])=>{const cx=mx+nx*off,cy=my+ny*off;
      el('circle',{class:'swatch',cx,cy,r:16,fill:colorOf(role)},g);
      const t=el('text',{class:'sl',x:cx,y:cy},g);t.textContent=tag;});
  }
  cutPts.forEach(p=>el('circle',{class:'pt',cx:p[0],cy:p[1],r:6},g));
}

// ── 방 클릭 디스패치 ─────────────────────────────────────────────────────────
function onRoom(id,ev){
  if(mode==='scale'){if(ev)addRulerPt(ev);return;}   // 스케일=좌표만(방 무관)
  if(mode==='add'){if(ev)addPoint(ev);return;}        // 신규=좌표만(기존 방 위에서도 점 찍기)
  if(mode==='vertex'){if(vDraw){drawClick(ev);return;}
    if(vTool==='add'&&vSel&&addOnEdge(ev))return;
    if(id!==vSel)vRoom(id);else if(vTool==='add')toast('변 가까이 클릭하세요');return;}   // 꼭짓점=방 고르면 손잡이 · 그리기 중엔 점
  if(!G.rooms[id])return;
  if(mode==='split'){
    if(!splitSel){splitSel=id;cutPts=[];splitRoles=null;render();renderCtx();
      toast('컷 시작점→끝점을 클릭(방을 가로지르게)');}
    else if(cutPts.length<2&&ev){const u=evToUser(ev);
      cutPts.push(cutPts.length===1?snapPt(cutPts[0],u,ev):u);
      if(cutPts.length===2)splitRoles=defaultRoles(G.rooms[splitSel].role);
      render();renderCtx();}
    return;
  }
  if(mode==='role'){sel=id;render();
    toast('선택: '+(G.rooms[id].role||id)+' — 역할 클릭/숫자키');}
  else if(mode==='merge'){
    const i=mergeSel.indexOf(id);
    if(i>=0)mergeSel.splice(i,1);else mergeSel.push(id);
    render();renderCtx();
  }else if(mode==='del'){
    pushUndo();const role=G.rooms[id].role||id;delete G.rooms[id];
    G.edges=(G.edges||[]).filter(e=>String(e.from)!==id&&String(e.to)!==id);
    setDirty(true);render();toast('삭제: '+role);
  }
}
function setRole(role){if(!sel){toast('먼저 방을 클릭하세요');return;}
  pushUndo();G.rooms[sel].role=role;setDirty(true);render();toast('역할 → '+role);}

async function doMerge(){
  if(mergeSel.length<2){toast('합칠 노드를 2개 이상 선택');return;}
  pushUndo();
  const r=await(await fetch('api/merge',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({graph:G,ids:mergeSel})})).json();
  if(r.error){toast('합치기 실패: '+r.error);undoStack.pop();return;}
  const n=mergeSel.length;G=r.graph;mergeSel=[];setDirty(true);render();renderCtx();
  toast(n+'개 → 1개로 합침');
}

async function doSplit(){
  if(!splitSel||cutPts.length!==2){toast('방 선택 후 컷 2점을 찍으세요');return;}
  const roles=splitRoles||defaultRoles(G.rooms[splitSel].role);
  pushUndo();
  const r=await(await fetch('api/split',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({graph:G,room_id:splitSel,cut:cutPts,roles})})).json();
  if(r.error){toast('나누기 실패: '+r.error);undoStack.pop();return;}
  G=r.graph;if(r.status)showStatus(r.status);
  splitSel=null;cutPts=[];splitRoles=null;setDirty(true);render();renderCtx();
  toast('나눔: '+roles[0]+' / '+roles[1]);
}
function resetSplit(){splitSel=null;cutPts=[];splitRoles=null;render();renderCtx();}

// ── 신규 노드(검출 누락 방 직접 추가) ────────────────────────────────────────
//   대각 모서리 2점 → 사각형 방 생성. 분할(기존 방 자르기)과 달리 *없던 노드*를 만든다.
//   실외기실·다용도실 등 작은 방이 V2V/OBJ에서 누락된 경우를 사람이 보충.
// ── ✋ 꼭짓점 편집 (2026-11-21) ─────────────────────────────────────────────
// 꼭짓점을 끌면 붙은 두 변이 이 도면의 벽 방향(0°·90°·날개 각)에 맞춰진다. Shift=자유, O=스냅 토글.
// 변 가운데 점을 끌면 꼭짓점 추가 · Alt+클릭 = 꼭짓점 지우기. 방 번호·역할·문 연결은 그대로, 모양만 바뀐다.
function wallDirs(){const s=new Set();for(const f of (WALLDIRS||[0])){
  s.add(Math.round((((f%180)+180)%180)*10)/10);s.add(Math.round(((((f+90)%180)+180)%180)*10)/10);}return [...s];}
function scr(){return (vb&&svg.clientWidth)?vb[2]/svg.clientWidth:1;}
function _dir(a){const r=a*Math.PI/180;return [Math.cos(r),Math.sin(r)];}
function lineInt(p,a1,q,a2){const d1=_dir(a1),d2=_dir(a2),det=d1[0]*d2[1]-d1[1]*d2[0];
  if(Math.abs(det)<1e-6)return null;const t=((q[0]-p[0])*d2[1]-(q[1]-p[1])*d2[0])/det;
  return [p[0]+t*d1[0],p[1]+t*d1[1]];}
function projDir(p,a,u){const d=_dir(a),t=(u[0]-p[0])*d[0]+(u[1]-p[1])*d[1];return [p[0]+t*d[0],p[1]+t*d[1]];}
function snapVertex(q,i,u,ev){
  if(!vSnap||(ev&&ev.shiftKey))return u;
  const sc=scr(),n=q.length,pv=q[(i-1+n)%n],nx=q[(i+1)%n],D=wallDirs();
  let best=null,bd=10*sc;                                   // ① 이웃 방 꼭짓점에 붙기
  for(const [id,r] of Object.entries(G.rooms||{})){if(id===vSel||!r.polygon)continue;
    for(const v of r.polygon){const d=Math.hypot(v[0]-u[0],v[1]-u[1]);if(d<bd){bd=d;best=[v[0],v[1]];}}}
  if(best)return best;
  bd=25*sc;                                                 // ② 붙은 두 변 모두 벽 방향
  for(const a1 of D)for(const a2 of D){const p=lineInt(pv,a1,nx,a2);if(!p)continue;
    const d=Math.hypot(p[0]-u[0],p[1]-u[1]);if(d<bd){bd=d;best=p;}}
  if(best)return best;
  bd=12*sc;                                                 // ③ 한 변만 벽 방향
  for(const a of D)for(const o of [pv,nx]){const p=projDir(o,a,u);
    const d=Math.hypot(p[0]-u[0],p[1]-u[1]);if(d<bd){bd=d;best=p;}}
  return best||u;}
function openRing(q){q=q.map(p=>[p[0],p[1]]);
  if(q.length>1&&q[0][0]===q[q.length-1][0]&&q[0][1]===q[q.length-1][1])q.pop();return q;}
function refreshDerived(r){const q=r.polygon,n=q.length,r1=v=>Math.round(v*10)/10;let a=0,cx=0,cy=0,per=0;
  let x0=1e18,y0=1e18,x1=-1e18,y1=-1e18;
  for(let i=0;i<n;i++){const p=q[i],o=q[(i+1)%n],c=p[0]*o[1]-o[0]*p[1];a+=c;cx+=(p[0]+o[0])*c;cy+=(p[1]+o[1])*c;
    per+=Math.hypot(o[0]-p[0],o[1]-p[1]);x0=Math.min(x0,p[0]);y0=Math.min(y0,p[1]);x1=Math.max(x1,p[0]);y1=Math.max(y1,p[1]);}
  a/=2;if(Math.abs(a)>1e-9){cx/=(6*a);cy/=(6*a);}else{cx=(x0+x1)/2;cy=(y0+y1)/2;}
  r.area_px=r1(Math.abs(a));r.centroid=[r1(cx),r1(cy)];r.bbox_px=[r1(x0),r1(y0),r1(x1-x0),r1(y1-y0)];r.perimeter_px=r1(per);
  r.shape_source='human_vertex';}
function segX(a,b,c,d){const o=(p,q,r)=>Math.sign((q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0]));
  return o(a,b,c)*o(a,b,d)<0&&o(c,d,a)*o(c,d,b)<0;}
function selfCross(q){const n=q.length;for(let i=0;i<n;i++)for(let j=i+2;j<n;j++){if(i===0&&j===n-1)continue;
  if(segX(q[i],q[(i+1)%n],q[j],q[(j+1)%n]))return true;}return false;}
function vRoom(id){if(!G.rooms[id]||!G.rooms[id].polygon)return;vSel=id;
  G.rooms[id].polygon=openRing(G.rooms[id].polygon);render();renderCtx();}
function startVDrag(ev,i,mid){ev.stopPropagation();ev.preventDefault();if(!vSel)return;
  if(vTool==='del'&&!mid){boxStart(ev);vBox.single=i;return;}
  if(vTool==='add'){addOnEdge(ev);return;}
  const r=G.rooms[vSel];pushUndo();
  if(ev.altKey&&!mid){if(r.polygon.length<=3){toast('꼭짓점이 3개뿐 — 더 못 지웁니다');undoStack.pop();return;}
    r.polygon.splice(i,1);refreshDerived(r);setDirty(true);render();renderCtx();return;}
  if(mid){const a=r.polygon[i],b=r.polygon[(i+1)%r.polygon.length];
    r.polygon.splice(i+1,0,[(a[0]+b[0])/2,(a[1]+b[1])/2]);i=i+1;render();}
  vDrag={i:i,moved:false};}
function vMove(ev){if(!vDrag||!vSel)return;const r=G.rooms[vSel],q=r.polygon;
  const p=snapVertex(q,vDrag.i,evToUser(ev),ev);q[vDrag.i]=[Math.round(p[0]*10)/10,Math.round(p[1]*10)/10];vDrag.moved=true;
  const po=svg.querySelector('polygon[data-id="'+vSel+'"]');if(po)po.setAttribute('points',q.map(v=>v[0]+','+v[1]).join(' '));
  const c=svg.querySelector('circle.vh[data-i="'+vDrag.i+'"]');if(c){c.setAttribute('cx',q[vDrag.i][0]);c.setAttribute('cy',q[vDrag.i][1]);}}
function vUp(){if(!vDrag)return;const r=G.rooms[vSel];const moved=vDrag.moved;vDrag=null;
  justPanned=true;setTimeout(()=>justPanned=false,0);
  if(!moved){render();return;}
  if(selfCross(r.polygon)){undo();toast('변이 꼬였습니다 — 되돌림');return;}
  refreshDerived(r);setDirty(true);render();renderCtx();}
function drawVertexHandles(){if(!vSel||!G.rooms[vSel])return;const q=G.rooms[vSel].polygon,sc=scr(),n=q.length;
  const g=el('g',{id:'vhandles'},svg);
  if(false)q.forEach((p,i)=>{const b=q[(i+1)%n],s=5*sc;   // 변 가운데 네모 숨김 — 꼭짓점으로 보여 헷갈림(추가는 ➕ 도구)
    const m=el('rect',{class:'vmid',x:(p[0]+b[0])/2-s,y:(p[1]+b[1])/2-s,width:2*s,height:2*s,'data-i':i},g);
    m.addEventListener('mousedown',ev=>startVDrag(ev,i,true));m.addEventListener('click',ev=>ev.stopPropagation());});
  q.forEach((p,i)=>{const c=el('circle',{class:'vh',cx:p[0],cy:p[1],r:7*sc,'data-i':i},g);
    c.addEventListener('mousedown',ev=>startVDrag(ev,i,false));c.addEventListener('click',ev=>ev.stopPropagation());});}
// 네모로 단순화: 거의 일직선인 꼭짓점을 지우고(계단 펴기) 각 변을 가장 가까운 벽 방향 직선으로 맞춘다.
function snapPoly(q,D){const n=q.length,L=[];
  for(let i=0;i<n;i++){const a=q[i],b=q[(i+1)%n],len=Math.hypot(b[0]-a[0],b[1]-a[1]);if(len<1e-6)continue;
    let ea=((Math.atan2(b[1]-a[1],b[0]-a[0])*180/Math.PI)%180+180)%180;
    let t=D[0],bd=1e9;for(const d of D){let x=Math.abs(ea-d)%180;x=Math.min(x,180-x);if(x<bd){bd=x;t=d;}}
    const nn=[-Math.sin(t*Math.PI/180),Math.cos(t*Math.PI/180)],m=[(a[0]+b[0])/2,(a[1]+b[1])/2];
    L.push({t:t,c:nn[0]*m[0]+nn[1]*m[1],w:len,v:b});}
  let ch=true;while(ch&&L.length>2){ch=false;for(let i=0;i<L.length;i++){const j=(i+1)%L.length;
    if(L[i].t===L[j].t&&Math.abs(L[i].c-L[j].c)<=4){const w=L[i].w+L[j].w;
      L[i]={t:L[i].t,c:(L[i].c*L[i].w+L[j].c*L[j].w)/w,w:w,v:L[j].v};L.splice(j,1);ch=true;break;}}}
  if(L.length<3)return null;const out=[];
  for(let i=0;i<L.length;i++){const A=L[i],B=L[(i+1)%L.length];
    const n1=[-Math.sin(A.t*Math.PI/180),Math.cos(A.t*Math.PI/180)],n2=[-Math.sin(B.t*Math.PI/180),Math.cos(B.t*Math.PI/180)];
    const det=n1[0]*n2[1]-n1[1]*n2[0];
    if(Math.abs(det)>1e-6)out.push([(A.c*n2[1]-n1[1]*B.c)/det,(n1[0]*B.c-A.c*n2[0])/det]);
    else for(const [nn,cc] of [[n1,A.c],[n2,B.c]]){const d=nn[0]*A.v[0]+nn[1]*A.v[1]-cc;out.push([A.v[0]-d*nn[0],A.v[1]-d*nn[1]]);}}
  const o2=[];for(const p of out){const r=[Math.round(p[0]*10)/10,Math.round(p[1]*10)/10];
    if(!o2.length||o2[o2.length-1][0]!==r[0]||o2[o2.length-1][1]!==r[1])o2.push(r);}
  if(o2.length>1&&o2[0][0]===o2[o2.length-1][0]&&o2[0][1]===o2[o2.length-1][1])o2.pop();
  return o2.length>=3?o2:null;}
function thin(q,tol){q=q.slice();let ch=true;while(ch&&q.length>3){ch=false;let bi=-1,bd=tol;
  for(let i=0;i<q.length;i++){const a=q[(i-1+q.length)%q.length],b=q[i],c=q[(i+1)%q.length];
    const L=Math.hypot(c[0]-a[0],c[1]-a[1])||1,d=Math.abs((c[0]-a[0])*(a[1]-b[1])-(a[0]-b[0])*(c[1]-a[1]))/L;
    if(d<bd){bd=d;bi=i;}}
  if(bi>=0){q.splice(bi,1);ch=true;}}return q;}
function vSimplify(tol){if(!vSel)return;const r=G.rooms[vSel];
  const nq=snapPoly(thin(r.polygon,tol),wallDirs());
  if(!nq||selfCross(nq)){toast('단순화 실패 — 손으로 고쳐 주세요');return;}
  pushUndo();const n0=r.polygon.length;r.polygon=nq;refreshDerived(r);setDirty(true);render();renderCtx();
  toast('꼭짓점 '+n0+' → '+nq.length);}

// ── ✏ 모양 새로 그리기: 벽 모서리를 차례로 클릭(각 선 벽 방향 스냅) → Enter.
//    3점 + Enter = 직사각형(넷째 점 자동). 4점 이상 = 마지막 모서리 자동으로 닫음. 첫 점 클릭도 닫기.
function nearVertex(u,skip){const sc=scr();let best=null,bd=10*sc;
  for(const [id,r] of Object.entries(G.rooms||{})){if(id===skip||!r.polygon)continue;
    for(const v of r.polygon){const d=Math.hypot(v[0]-u[0],v[1]-u[1]);if(d<bd){bd=d;best=[v[0],v[1]];}}}
  return best;}
function drawSnap(u,ev){if(!vDraw)return u;const P=vDraw.pts;
  if(!vSnap||(ev&&ev.shiftKey))return u;
  const nv=nearVertex(u,vDraw.target);if(nv)return nv;
  if(!P.length)return u;const a=P[P.length-1],D=wallDirs();
  let ea=((Math.atan2(u[1]-a[1],u[0]-a[0])*180/Math.PI)%180+180)%180,t=D[0],bd=1e9;
  for(const d of D){let x=Math.abs(ea-d)%180;x=Math.min(x,180-x);if(x<bd){bd=x;t=d;}}
  return projDir(a,t,u);}
function startDraw(newRoom){pushUndo();undoStack.pop();   // 그리기 중엔 G 안 바꿈 — 끝날 때 기록
  vDraw={pts:[],target:newRoom?null:vSel};render();renderCtx();
  toast(newRoom?'새 방: 모서리를 차례로 클릭 → Enter':'모양 새로 그리기: 모서리를 차례로 클릭 → Enter (3점=직사각형)');}
function drawClick(ev){const u=drawSnap(evToUser(ev),ev),P=vDraw.pts,sc=scr();
  if(P.length>=3&&Math.hypot(u[0]-P[0][0],u[1]-P[0][1])<10*sc){finishDraw();return;}
  P.push([Math.round(u[0]*10)/10,Math.round(u[1]*10)/10]);render();renderCtx();}
function _ang(a,b){return ((Math.atan2(b[1]-a[1],b[0]-a[0])*180/Math.PI)%180+180)%180;}
function _same(x,y){let d=Math.abs(x-y)%180;return Math.min(d,180-d)<=1;}
function closeCorner(L,F,Lp,Fn){const D=wallDirs();   // Lp=L 앞 점, Fn=F 다음 점 — 같은 직선 되짚기 금지
  let ea=((Math.atan2(F[1]-L[1],F[0]-L[0])*180/Math.PI)%180+180)%180;
  for(const d of D){let x=Math.abs(ea-d)%180;if(Math.min(x,180-x)<=1)return null;}   // 이미 벽 방향 — 모서리 불필요
  let best=null,bd=1e18;
  const dl=Lp?_ang(Lp,L):null,df=Fn?_ang(F,Fn):null;
  for(const a1 of D)for(const a2 of D){if(dl!==null&&_same(a1,dl))continue;if(df!==null&&_same(a2,df))continue;
    const c=lineInt(L,a1,F,a2);if(!c)continue;
    const d=Math.hypot(c[0]-L[0],c[1]-L[1])+Math.hypot(c[0]-F[0],c[1]-F[1]);if(d<bd){bd=d;best=c;}}
  return best;}
function finishDraw(){if(!vDraw)return;let P=vDraw.pts.slice();
  if(P.length<3){toast('점이 3개 이상 필요합니다');return;}
  if(P.length===3){const[a,b,c]=P;P.push([a[0]+c[0]-b[0],a[1]+c[1]-b[1]]);}
  else{const cc=closeCorner(P[P.length-1],P[0],P[P.length-2],P[1]);if(cc)P.push(cc);}
  P=thin(P.map(v=>[Math.round(v[0]*10)/10,Math.round(v[1]*10)/10]),0.6);   // 일직선·되짚는 점 제거
  if(selfCross(P)){toast('선이 꼬였습니다 — 다시 그리세요');vDraw.pts=[];render();renderCtx();return;}
  pushUndo();let id=vDraw.target;
  if(id&&G.rooms[id]){G.rooms[id].polygon=P;refreshDerived(G.rooms[id]);toast('모양 교체: '+(G.rooms[id].role||'?')+' · 꼭짓점 '+P.length);}
  else{id=newRoomId();G.rooms=G.rooms||{};
    G.rooms[id]={role:addRole,base:addRole,polygon:P,fixtures:[],door_ids:[],window_ids:[],wall_ids:[],n_windows:0,has_window:false};
    refreshDerived(G.rooms[id]);toast('새 방 추가: '+addRole);}
  vDraw=null;vSel=id;setDirty(true);render();renderCtx();}
function drawPreview(){if(!vDraw)return;const g=el('g',{id:'vdrawg'},svg),P=vDraw.pts,sc=scr();
  if(P.length)el('polyline',{class:'vdraw',id:'vdrawline',points:P.map(v=>v[0]+','+v[1]).join(' ')},g);
  P.forEach((v,i)=>el('circle',{class:'vdpt',cx:v[0],cy:v[1],r:(i?5:8)*sc},g));
  el('line',{class:'vdraw',id:'vrubber',x1:P.length?P[P.length-1][0]:0,y1:P.length?P[P.length-1][1]:0,x2:0,y2:0,visibility:P.length?'visible':'hidden'},g);}

// ── 도구: 추가(변 위 클릭) · 삭제(꼭짓점 클릭 / 상자로 여러 개) ──────────────
function setVTool(t){vTool=t;vBox=null;render();renderCtx();}
function addOnEdge(ev){if(!vSel||!G.rooms[vSel])return false;const q=G.rooms[vSel].polygon,u=evToUser(ev),sc=scr();
  let bi=-1,bd=15*sc,bp=null;
  for(let i=0;i<q.length;i++){const a=q[i],b=q[(i+1)%q.length],dx=b[0]-a[0],dy=b[1]-a[1],L2=dx*dx+dy*dy||1;
    let t=((u[0]-a[0])*dx+(u[1]-a[1])*dy)/L2;t=Math.max(0,Math.min(1,t));const p=[a[0]+t*dx,a[1]+t*dy];
    const d=Math.hypot(p[0]-u[0],p[1]-u[1]);if(d<bd){bd=d;bi=i;bp=p;}}
  if(bi<0)return false;
  pushUndo();q.splice(bi+1,0,[Math.round(bp[0]*10)/10,Math.round(bp[1]*10)/10]);
  refreshDerived(G.rooms[vSel]);setDirty(true);render();renderCtx();return true;}
function delVertices(idx){const r=G.rooms[vSel];if(!r)return;const keep=r.polygon.filter((v,i)=>idx.indexOf(i)<0);
  if(keep.length<3){toast('꼭짓점은 3개 이상 남아야 합니다');return;}
  if(selfCross(keep)){toast('지우면 선이 꼬입니다 — 조금씩 지우세요');return;}
  pushUndo();r.polygon=keep;refreshDerived(r);setDirty(true);render();renderCtx();
  toast('꼭짓점 '+idx.length+'개 지움 → '+keep.length+'개');}
function boxStart(ev){vBox={a:evToUser(ev),b:evToUser(ev)};}
function boxMove(ev){if(!vBox)return;vBox.b=evToUser(ev);let r=document.getElementById('vboxr');
  if(!r)r=el('rect',{id:'vboxr',class:'vbox'},svg);
  r.setAttribute('x',Math.min(vBox.a[0],vBox.b[0]));r.setAttribute('y',Math.min(vBox.a[1],vBox.b[1]));
  r.setAttribute('width',Math.abs(vBox.b[0]-vBox.a[0]));r.setAttribute('height',Math.abs(vBox.b[1]-vBox.a[1]));}
function boxEnd(){if(!vBox)return;const a=vBox.a,b=vBox.b,single=vBox.single;vBox=null;
  justPanned=true;setTimeout(()=>justPanned=false,0);
  const x0=Math.min(a[0],b[0]),x1=Math.max(a[0],b[0]),y0=Math.min(a[1],b[1]),y1=Math.max(a[1],b[1]);
  if(x1-x0<3*scr()&&y1-y0<3*scr()){if(single!=null)delVertices([single]);else render();return;}
  const q=G.rooms[vSel].polygon,idx=[];q.forEach((v,i)=>{if(v[0]>=x0&&v[0]<=x1&&v[1]>=y0&&v[1]<=y1)idx.push(i);});
  if(!idx.length){render();toast('상자 안에 꼭짓점이 없습니다');return;}
  delVertices(idx);}

function newRoomId(){let mx=-1;for(const k in (G.rooms||{})){const n=parseInt(k,10);
  if(!isNaN(n)&&n>mx)mx=n;}return String(mx+1);}
// 코너 스냅: 클릭점의 x·y를 각각 인접 방 폴리곤 꼭짓점 좌표 중 화면 14px 이내 가장 가까운 값에
// 독립 정렬 → 새 사각형이 이웃 벽선에 딱 붙어 흰 빈공간을 메운다. Shift=스냅 무시(자유), O=토글.
function snapAdd(p,ev){
  if(!addSnap||(ev&&ev.shiftKey))return p;
  const sc=(vb&&svg.clientWidth)?vb[2]/svg.clientWidth:1, T=14*sc;
  let bx=p[0],by=p[1],dbx=T,dby=T;
  for(const r of Object.values((G&&G.rooms)||{})){
    const pg=r.polygon;if(!pg)continue;
    for(const v of pg){
      const ddx=Math.abs(v[0]-p[0]);if(ddx<dbx){dbx=ddx;bx=v[0];}
      const ddy=Math.abs(v[1]-p[1]);if(ddy<dby){dby=ddy;by=v[1];}
    }
  }
  return [bx,by];
}
function addPoint(ev){if(!G)return;addPts.push(snapAdd(evToUser(ev),ev));
  if(addPts.length>=2)commitAdd();else{render();renderCtx();}}
function commitAdd(){
  const[a,b]=addPts;const x0=Math.min(a[0],b[0]),y0=Math.min(a[1],b[1]),
    x1=Math.max(a[0],b[0]),y1=Math.max(a[1],b[1]),w=x1-x0,h=y1-y0;
  if(w<3||h<3){addPts=[];toast('너무 작습니다 — 다시 그리세요');render();renderCtx();return;}
  const r1=v=>Math.round(v*10)/10;
  pushUndo();const id=newRoomId();
  G.rooms=G.rooms||{};
  G.rooms[id]={role:addRole,
    polygon:[[r1(x0),r1(y0)],[r1(x1),r1(y0)],[r1(x1),r1(y1)],[r1(x0),r1(y1)],[r1(x0),r1(y0)]],
    centroid:[r1((x0+x1)/2),r1((y0+y1)/2)],
    area_px:r1(w*h),bbox_px:[r1(x0),r1(y0),r1(w),r1(h)],perimeter_px:r1(2*(w+h)),
    fixtures:[],door_ids:[],window_ids:[],wall_ids:[],n_windows:0,has_window:false};
  addPts=[];setDirty(true);
  setMode('role');sel=id;render();renderCtx();      // 새 방 선택 → 역할 미세조정
  toast('신규 노드 추가: '+addRole);
}
function drawAddRect(){
  if(!addPts.length)return;const g=el('g',{class:'cut'},svg);
  if(addPts.length===1){const p=addPts[0];
    el('rect',{class:'prev',id:'addprev',x:p[0],y:p[1],width:0,height:0,fill:'none'},g);}
  addPts.forEach(p=>el('circle',{class:'pt',cx:p[0],cy:p[1],r:6},g));
}

// ── 스케일(축척) 보정 ────────────────────────────────────────────────────────
function addRulerPt(ev){if(rulerPts.length>=2)rulerPts=[];
  rulerPts.push(evToUser(ev));render();renderCtx();
  if(rulerPts.length===2)toast('두 점 거리 = '+rulerPx().toFixed(0)+'px — 실제 길이(mm) 입력');}
function rulerPx(){if(rulerPts.length!==2)return 0;
  return Math.hypot(rulerPts[1][0]-rulerPts[0][0],rulerPts[1][1]-rulerPts[0][1]);}
function curScale(){return (G&&(G.scale_mm_per_px||(G.meta&&G.meta.scale_mm_per_px)))||null;}
function totalAreaM2(s){if(!s)return null;let a=0;
  for(const r of Object.values((G&&G.rooms)||{}))a+=(r.area_px||0);
  return a*(s/1000)*(s/1000);}
async function applyScaleVal(mmpp,src,note){if(!G||!mmpp||mmpp<=0)return;
  pushUndo();G.scale_mm_per_px=Math.round(mmpp*1e4)/1e4;G.meta=G.meta||{};
  G.meta.scale_mm_per_px=G.scale_mm_per_px;G.meta.scale_source=src;
  const a=totalAreaM2(G.scale_mm_per_px);
  const r=await(await fetch('api/graph/'+GID,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(G)})).json();          // B: 적용 즉시 저장(edits/)
  setDirty(false);if(r.status)showStatus(r.status);renderCtx();
  EDITED=true;showSiblings(GID);   // 저장됐으니 전파 가능 — 미보정 건수도 다시 센다
  toast('스케일 '+G.scale_mm_per_px+' mm/px 저장됨'+(note?(' · '+note):'')+(a?(' · 전용 ≈'+a.toFixed(1)+'㎡'):''));}
function applyRuler(){const mm=parseFloat(document.getElementById('rmm').value);
  const px=rulerPx();
  if(!(mm>0)){toast('실제 길이(mm)를 입력');return;}
  if(!(px>0)){toast('도면 위에 2점을 찍으세요');return;}
  applyScaleVal(mm/px,'measured');}
async function autoScale(){
  const r=await(await fetch('api/scale_auto',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({graph:G})})).json();
  if(r.error||!r.scale){toast('자동 추정 실패(문 데이터 없음) — 치수선 2점으로 입력');return;}
  applyScaleVal(r.scale,'door_est','문폭 추정(검증 필요)');}
async function batchScale(){const s=curScale();if(!s){toast('먼저 스케일을 정하세요');return;}
  const r=await(await fetch('api/scale_batch',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({gid:GID,scale:s})})).json();
  if(r.error){toast('일괄 적용 실패: '+r.error);return;}
  toast('같은 단지 '+r.count+'개 도면에 스케일 적용됨');}
function resetRuler(){rulerPts=[];render();renderCtx();}

// ── 모드별 컨텍스트 패널 ────────────────────────────────────────────────────
function renderCtx(){
  const c=document.getElementById('ctx');
  if(mode==='role'){
    let h='<div class="ctitle">방 선택 후 역할 지정 (숫자/문자키 가능)</div><div class="pal">';
    PALETTE.forEach((r,i)=>{const key=PKEYS[i]||'';
      h+='<span class="chip" data-r="'+r+'"><span class="sw" style="background:'+colorOf(r)+'"></span>'
        +r+(key?' <span class="k">'+key+'</span>':'')+'</span>';});
    h+='</div><div class="help">방 클릭 후 칩의 <b>키</b>(숫자·문자)로 바로 지정</div>';
    c.innerHTML=h;
    c.querySelectorAll('.chip').forEach(ch=>ch.onclick=()=>setRole(ch.dataset.r));
  }else if(mode==='merge'){
    let h='<div class="ctitle">과분할 노드 합치기 — 클릭으로 다중 선택</div>';
    if(mergeSel.length){h+='<div class="chiprow">';
      mergeSel.forEach((id,i)=>h+='<span class="t'+(i===0?' keep':'')+'">'+(i+1)+'. '+(G.rooms[id]?.role||id)+'</span>');
      h+='</div><div class="help">①번 노드의 역할/속성을 유지합니다.</div>';}
    else h+='<div class="help">합칠 노드들을 클릭하세요(2개 이상). 첫 선택이 기준.</div>';
    h+='<button class="bigbtn go" id="mgo"'+(mergeSel.length<2?' disabled':'')+'>⛓ '+mergeSel.length+'개 합치기 (Enter)</button>';
    if(mergeSel.length)h+='<button class="bigbtn ghost" id="mclr">선택 해제 (Esc)</button>';
    c.innerHTML=h;
    const go=document.getElementById('mgo');if(go)go.onclick=doMerge;
    const cl=document.getElementById('mclr');if(cl)cl.onclick=()=>{mergeSel=[];render();renderCtx();};
  }else if(mode==='del'){
    c.innerHTML='<div class="ctitle">잘못된 노드 삭제</div>'
      +'<div class="help">삭제할 방을 클릭하면 노드와 연결 엣지가 제거됩니다.<br>'
      +'실수 시 <kbd>Ctrl+Z</kbd>로 되돌리기.</div>';
  }else if(mode==='split'){
    let h='<div class="ctitle">방 나누기 — 컷으로 연결공간(복도/파우더룸) 복원</div>';
    if(!splitSel){h+='<div class="help">길쭉한 방(거실·드레스룸 등)을 클릭해 선택하세요.<br>'
      +'문·엣지는 컷 후 기하로 자동 재분배됩니다.</div>';}
    else if(cutPts.length<2){h+='<div class="help">선택: <b style="color:var(--split)">'
      +(G.rooms[splitSel]?.role||splitSel)+'</b><br>방을 가로지르도록 <b>'+cutPts.length+'/2</b> 점 클릭.<br>'
      +'(선분은 자동 연장 — 양 끝이 경계 근처면 OK)<br>'
      +'직각 스냅(박스형) <b style="color:var(--split)">'+(snapOrtho?'켜짐':'꺼짐')+'</b> — <kbd>O</kbd> 토글 · <kbd>Shift</kbd> 누르면 자유각</div>'
      +'<button class="bigbtn ghost" id="sclr">선택 취소 (Esc)</button>';}
    else{const roles=splitRoles||defaultRoles(G.rooms[splitSel].role);
      const opt=(sel)=>PALETTE.map(r=>'<option value="'+r+'"'+(r===sel?' selected':'')+'>'+r+'</option>').join('');
      h+='<div class="help">컷 방향 기준 좌/우 역할을 지정하세요. · 좌우 교체 <kbd>Tab</kbd></div>'
        +'<div style="display:flex;gap:6px;align-items:center;margin:6px 0">'
        +'<span class="cut-sw" style="display:inline-block;width:13px;height:13px;border-radius:3px;background:'+colorOf(roles[0])+'"></span>'
        +'<b style="color:var(--split);width:16px">좌</b><select id="sL" style="flex:1">'+opt(roles[0])+'</select></div>'
        +'<div style="display:flex;gap:6px;align-items:center;margin:6px 0">'
        +'<span class="cut-sw" style="display:inline-block;width:13px;height:13px;border-radius:3px;background:'+colorOf(roles[1])+'"></span>'
        +'<b style="color:var(--split);width:16px">우</b><select id="sR" style="flex:1">'+opt(roles[1])+'</select></div>'
        +'<button class="bigbtn go" id="sgo" style="background:var(--split)">✂ 나누기 실행 (Enter)</button>'
        +'<button class="bigbtn ghost" id="sclr">다시 (Esc)</button>';}
    c.innerHTML=h;
    const sL=document.getElementById('sL'),sR=document.getElementById('sR');
    if(sL)sL.onchange=()=>{splitRoles=[sL.value,sR.value];render();renderCtx();};
    if(sR)sR.onchange=()=>{splitRoles=[sL.value,sR.value];render();renderCtx();};
    const sgo=document.getElementById('sgo');if(sgo)sgo.onclick=doSplit;
    const scl=document.getElementById('sclr');if(scl)scl.onclick=resetSplit;
  }else if(mode==='add'){
    const opt=PALETTE.map(r=>'<option value="'+r+'"'+(r===addRole?' selected':'')+'>'+r+'</option>').join('');
    let h='<div class="ctitle">신규 노드 — 검출 누락된 방 직접 추가</div>'
      +'<div style="display:flex;gap:6px;align-items:center;margin:6px 0">'
      +'<span class="cut-sw" style="display:inline-block;width:13px;height:13px;border-radius:3px;background:'+colorOf(addRole)+'"></span>'
      +'<b style="width:30px">역할</b><select id="aR" style="flex:1">'+opt+'</select></div>'
      +'<div class="help">방이 빠진 자리에 <b>사각형</b>을 그리세요: 대각 모서리 <b>'+addPts.length+'/2</b>점 클릭.<br>'
      +'코너 스냅(이웃 벽선에 자동 정렬) <b style="color:var(--accent2)">'+(addSnap?'켜짐':'꺼짐')+'</b> — <kbd>O</kbd> 토글 · <kbd>Shift</kbd> 누르면 자유.<br>'
      +'실외기실·다용도실 등 작은 방에 적합. <span style="color:var(--muted)">신발장 같은 가구는 노드가 아니라 별도 가구 레이어 대상</span></div>';
    if(addPts.length)h+='<button class="bigbtn ghost" id="aclr">다시 (Esc)</button>';
    c.innerHTML=h;
    const aR=document.getElementById('aR');if(aR)aR.onchange=()=>{addRole=aR.value;renderCtx();};
    const ac=document.getElementById('aclr');if(ac)ac.onclick=()=>{addPts=[];render();renderCtx();};
  }else if(mode==='vertex'){
    const dirs=wallDirs().map(d=>d+'°').join(' · ');
    const TIP={move:'꼭짓점(흰 원)을 끌어 옮기기 · 벽 방향 스냅',add:'변 위를 클릭 → 그 자리에 꼭짓점 추가',
      del:'꼭짓점 클릭 → 지우기 · <b>드래그로 상자</b> → 안의 꼭짓점 한꺼번에 지우기'};
    let h='<div class="ctitle">✋ 꼭짓점 — 방 모양 고치기</div>'
      +'<div class="vtools">'
      +'<button data-t="move"'+(vTool==='move'?' class="on"':'')+'>✋ 이동 1</button>'
      +'<button data-t="add"'+(vTool==='add'?' class="on"':'')+'>➕ 추가 2</button>'
      +'<button data-t="del"'+(vTool==='del'?' class="on"':'')+'>➖ 삭제 3</button></div>'
      +'<div class="help">'+(vSel?TIP[vTool]:'먼저 <b>방을 클릭</b>하세요')+'<br>'
      +'<kbd>Ctrl+Z</kbd> 되돌리기 · <kbd>Ctrl+S</kbd> 저장 · <kbd>Esc</kbd> 선택 해제</div>';
    if(vDraw){
      h+='<div style="margin:6px 0;color:#e11d48"><b>✏ '+(vDraw.target?'모양 새로 그리기 — '+(G.rooms[vDraw.target].role||'?')+' #'+vDraw.target:'새 방 그리기 — '+addRole)+'</b><br>'
        +'벽 모서리를 차례로 클릭 · 찍은 점 <b>'+vDraw.pts.length+'</b>개<br>'
        +'<b>3점 + Enter = 직사각형</b>(사선도) · 4점 이상 + Enter = 마지막 모서리 자동으로 닫음 · 첫 점 클릭도 닫기<br>'
        +'<kbd>Backspace</kbd> 마지막 점 지우기 · <kbd>Esc</kbd> 취소</div>'
        +'<button class="bigbtn" id="vfin">✔ 완료 (Enter)</button>';
    }else if(vSel&&G.rooms[vSel]){const r=G.rooms[vSel];
      h+='<div style="margin:6px 0">선택: <b>'+(r.role||'?')+'</b> #'+vSel+' · 꼭짓점 '+r.polygon.length+'개</div>'
        +'<details style="margin-top:8px"><summary style="cursor:pointer;color:var(--muted)">더 보기 — 새로 그리기·단순화·스냅</summary>'
        +'<button class="bigbtn ghost" id="vdraw" style="margin-top:6px">✏ 모양 새로 그리기 (E) — 모서리만 클릭, 3점=직사각형</button>'
        +'<button class="bigbtn ghost" id="vsimp" style="margin-top:4px">▭ 네모로 단순화 (계단 펴기)</button>'
        +'<button class="bigbtn ghost" id="vsimp2" style="margin-top:4px">변만 벽 방향으로 맞추기</button>'
        +'<div class="help" style="margin-top:4px">벽 방향 스냅 <b>'+(vSnap?'켜짐':'꺼짐')+'</b> ('+dirs+') — <kbd>O</kbd> 토글 · <kbd>Shift</kbd> 자유</div></details>';
    }else{
      const opt=PALETTE.map(x=>'<option value="'+x+'"'+(x===addRole?' selected':'')+'>'+x+'</option>').join('');
      h+='<div style="display:flex;gap:6px;align-items:center;margin:6px 0"><b>새 방 역할</b><select id="vR" style="flex:1">'+opt+'</select></div>'
        +'<button class="bigbtn" id="vdraw">✏ 새 방 그리기 (E)</button>';}
    c.innerHTML=h;
    c.querySelectorAll('.vtools button').forEach(b=>b.onclick=()=>setVTool(b.dataset.t));
    const bd=document.getElementById('vdraw');if(bd)bd.onclick=()=>startDraw(!vSel);
    const bf=document.getElementById('vfin');if(bf)bf.onclick=finishDraw;
    const vr=document.getElementById('vR');if(vr)vr.onchange=()=>{addRole=vr.value;};
    const b1=document.getElementById('vsimp');if(b1)b1.onclick=()=>vSimplify(Math.max(8,12*scr()));
    const b2=document.getElementById('vsimp2');if(b2)b2.onclick=()=>vSimplify(1.5);
  }else if(mode==='scale'){
    const s=curScale(),src=(G.meta&&G.meta.scale_source)||(s?'default':null);
    const a=totalAreaM2(s);
    let h='<div class="ctitle">스케일(축척) 보정 — 도면 1장당 실측 mm/px</div>';
    h+='<div class="help">현재: <b style="color:var(--scale)">'+(s?(s+' mm/px'):'없음')+'</b>'
      +(src?(' <b style="color:'+({measured:'#22c55e',door_est:'#eab308',default:'#ef4444'}[src]||'#94a3b8')+'">'+({measured:'✓ 내가 보정(측정)',door_est:'△ 문폭 추정·검증요',default:'✗ 기본값(전 도면 동일·미보정)'}[src]||src)+'</b>'):'')
      +(a?('<br>전용면적 검산 ≈ <b>'+a.toFixed(1)+'㎡</b>'):'')+'</div>';
    h+='<div class="help" style="margin-top:6px"><b>① 치수선 2점 측정(정확)</b><br>'
      +'원본의 인쇄된 치수선 양 끝을 클릭 ('+rulerPts.length+'/2)';
    if(rulerPts.length===2)h+=' · <b style="color:var(--scale)">'+rulerPx().toFixed(0)+'px</b>';
    h+='</div>'
      +'<div style="display:flex;gap:6px;align-items:center;margin:6px 0">'
      +'<input id="rmm" type="number" min="1" placeholder="실제 mm (예 3600)" style="flex:1">'
      +'<button class="bigbtn go" id="rgo" style="margin:0;width:auto;padding:9px 12px;background:var(--scale)">적용</button></div>';
    if(rulerPts.length)h+='<button class="bigbtn ghost" id="rclr">측정 다시 (Esc)</button>';
    h+='<div class="help" style="margin-top:8px"><b>② 자동 추정(폴백)</b> — 치수선이 없을 때</div>'
      +'<button class="bigbtn ghost" id="rauto">📏 문폭 900mm로 자동 추정</button>';
    if(s)h+='<button class="bigbtn ghost" id="rbatch">같은 단지 전체에 이 스케일 적용</button>';
    c.innerHTML=h;
    const rgo=document.getElementById('rgo');if(rgo)rgo.onclick=applyRuler;
    const rmm=document.getElementById('rmm');if(rmm)rmm.onkeydown=(e)=>{if(e.key==='Enter')applyRuler();};
    const rcl=document.getElementById('rclr');if(rcl)rcl.onclick=resetRuler;
    const rau=document.getElementById('rauto');if(rau)rau.onclick=autoScale;
    const rba=document.getElementById('rbatch');if(rba)rba.onclick=batchScale;
  }
}
function setMode(m){mode=m;sel=null;vSel=null;vDrag=null;vDraw=null;vBox=null;adjA=null;mergeSel=[];splitSel=null;cutPts=[];splitRoles=null;rulerPts=[];addPts=[];
  document.querySelectorAll('.seg button').forEach(b=>b.classList.toggle('on',b.dataset.m===m));
  renderCtx();render();}
document.querySelectorAll('.seg button').forEach(b=>b.onclick=()=>setMode(b.dataset.m));

// ── 키보드 ──────────────────────────────────────────────────────────────────
document.addEventListener('keydown',ev=>{
  // 나누기(S) 좌↔우 역할 즉시 교체 — Tab. 거실/복도처럼 좌우만 바꾸면 될 때 클릭 없이 한 번에.
  // (역할 select 포커스 상태에서도 되도록 입력창 early-return 앞에서 처리. 텍스트 입력 중엔 제외.)
  if(ev.key==='Tab'&&mode==='split'&&splitSel&&cutPts.length===2
     &&ev.target.tagName!=='INPUT'&&ev.target.tagName!=='TEXTAREA'){
    ev.preventDefault();
    const cur=splitRoles||defaultRoles(G.rooms[splitSel].role);
    splitRoles=[cur[1],cur[0]];render();renderCtx();
    toast('좌우 교체 → 좌 '+splitRoles[0]+' / 우 '+splitRoles[1]);return;
  }
  const tag=ev.target.tagName;if(tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT')return;
  if((ev.ctrlKey||ev.metaKey)&&ev.key.toLowerCase()==='z'){ev.preventDefault();undo();return;}
  if((ev.ctrlKey||ev.metaKey)&&ev.key.toLowerCase()==='s'){ev.preventDefault();save();return;}
  if(ev.ctrlKey||ev.metaKey||ev.altKey)return;
  const k=ev.key.toLowerCase();
  if(k==='f'){fit();return;}
  if(k==='h'){toggleOverlay();return;}
  if(k==='g'){toggleGeom();return;}
  if(k==='n'){setMode('add');return;}
  if(k==='v'){setMode('vertex');return;}
  if(mode==='vertex'){
    if(vDraw){if(ev.key==='Enter'){finishDraw();return;}
      if(ev.key==='Escape'){vDraw=null;render();renderCtx();toast('그리기 취소');return;}
      if(ev.key==='Backspace'){vDraw.pts.pop();render();renderCtx();return;}}
    if(k==='e'){startDraw(!vSel);return;}
    if(k==='1'){setVTool('move');return;} if(k==='2'){setVTool('add');return;} if(k==='3'){setVTool('del');return;}
    if(ev.key==='Escape'){vSel=null;render();renderCtx();return;}
    if(k==='o'){vSnap=!vSnap;renderCtx();toast('벽 방향 스냅 '+(vSnap?'켜짐':'꺼짐'));return;}}
  if(k==='r'){setMode('role');return;} if(k==='m'){setMode('merge');return;} if(k==='d'){setMode('del');return;}
  if(k==='s'){setMode('split');return;} if(k==='l'){setMode('scale');return;}
  if(mode==='merge'){if(ev.key==='Enter'){doMerge();return;}if(ev.key==='Escape'){mergeSel=[];render();renderCtx();return;}}
  if(mode==='split'){if(ev.key==='Enter'){doSplit();return;}if(ev.key==='Escape'){resetSplit();return;}
    if(k==='o'){snapOrtho=!snapOrtho;renderCtx();toast('직각 스냅 '+(snapOrtho?'켜짐':'꺼짐'));return;}}
  if(mode==='scale'){if(ev.key==='Escape'){resetRuler();return;}}
  if(mode==='add'){if(ev.key==='Escape'){addPts=[];render();renderCtx();return;}
    if(k==='o'){addSnap=!addSnap;renderCtx();toast('코너 스냅 '+(addSnap?'켜짐':'꺼짐'));return;}}
  if(mode==='role'){
    const kk=(ev.key&&ev.key.length===1)?ev.key.toLowerCase():'';   // 칩과 동일한 통합 매핑
    if(kk&&(kk in PKEY2I)){setRole(PALETTE[PKEY2I[kk]]);return;}
  }
});

// ── prev/next/페이지/검색/복사/저장 ──────────────────────────────────────────
async function move(d){const i=LIST.findIndex(o=>o.id===GID);const n=i+d;
  if(n>=0&&n<LIST.length){vb=null;loadGraph(LIST[n].id);return;}
  // 현재 페이지 끝을 넘으면 다음/이전 페이지로 이어서 이동
  const q=document.getElementById('search').value.trim();
  if(d>0&&OFFSET+NPP<MATCHED){await loadList(q,OFFSET+NPP);if(LIST.length){vb=null;loadGraph(LIST[0].id);}}
  else if(d<0&&OFFSET>0){await loadList(q,OFFSET-NPP);if(LIST.length){vb=null;loadGraph(LIST[LIST.length-1].id);}}}
async function pageMove(dir){const off=OFFSET+dir*NPP;
  if(off<0||off>=MATCHED)return;
  await loadList(document.getElementById('search').value.trim(),off);
  if(LIST.length){vb=null;loadGraph(LIST[0].id);}}
// 페이지 번호 직접 이동 — 입력값을 [1..pages]로 클램프 후 해당 페이지 첫 도면 로드.
async function gotoPage(p){
  const pages=Math.max(1,Math.ceil(MATCHED/NPP));
  p=Math.max(1,Math.min(pages,parseInt(p,10)||1));
  await loadList(document.getElementById('search').value.trim(),(p-1)*NPP);
  if(LIST.length){vb=null;loadGraph(LIST[0].id);}}
document.getElementById('prev').onclick=()=>move(-1);
document.getElementById('next').onclick=()=>move(1);
document.getElementById('pprev').onclick=()=>pageMove(-1);
document.getElementById('pnext').onclick=()=>pageMove(1);
(function(){const pg=document.getElementById('pagenum');if(!pg)return;
  pg.onkeydown=(e)=>{if(e.key==='Enter'){e.preventDefault();gotoPage(pg.value);pg.blur();}};
  pg.onfocus=()=>pg.select();})();
let st;document.getElementById('search').oninput=e=>{clearTimeout(st);
  st=setTimeout(()=>loadList(e.target.value.trim()),220);};
document.getElementById('copyId').onclick=async()=>{
  try{await navigator.clipboard.writeText(GID);toast('복사됨: '+GID);}
  catch(e){const r=document.createRange();r.selectNode(document.getElementById('pid'));
    getSelection().removeAllRanges();getSelection().addRange(r);
    try{document.execCommand('copy');toast('복사됨');}catch(_){toast('복사 실패 — 수동 선택하세요');}}
};
async function save(){if(!G)return;
  G.meta=G.meta||{};G.meta.notes=document.getElementById('memo').value.trim();
  delete G.meta.review_status;                       // 일반 저장 = 보정완료(보류 해제)
  const r=await(await fetch('api/graph/'+GID,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(G)})).json();
  setDirty(false);if(r.status)showStatus(r.status);toast('저장됨 → edits/');
  markInList(GID,'done');}                                                 // 재조회 없이 제자리 ✔ (필터 탈락 방지)
async function hold(){if(!G){toast('도면 없음');return;}
  G.meta=G.meta||{};G.meta.notes=document.getElementById('memo').value.trim();
  G.meta.review_status='모호';
  await fetch('api/graph/'+GID,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(G)});
  setDirty(false);toast('🔖 보류(모호) 저장 → 다음 도면');
  markInList(GID,'held');                                                  // 제자리 🔖 (재조회로 사라지지 않게)
  await move(1);}                                                          // 다음 도면으로(페이지 경계도 넘김)
document.getElementById('hold').onclick=hold;
document.getElementById('save').onclick=save;
document.getElementById('undo').onclick=undo;

// 거주형태 select 채우기 + 변경 핸들러
(function(){const hsel=document.getElementById('house');
  hsel.innerHTML=HOUSES.map(h=>'<option value="'+h[0]+'">'+h[1]+'</option>').join('');
  hsel.onchange=()=>setHouse(hsel.value);})();
// 평면도 구분/세대수 + 도면찾기 필터 채우기
(function(){
  const scOpt=SCOPES.map(s=>'<option value="'+s[0]+'">'+s[1]+'</option>').join('');
  const ssel=document.getElementById('scope');
  ssel.innerHTML=scOpt;ssel.onchange=()=>setScope(ssel.value);
  document.getElementById('units').onchange=(e)=>setUnits(e.target.value);
  const fh=document.getElementById('fHouse');
  fh.innerHTML='<option value="">주거형태 전체</option>'+HOUSES.map(h=>'<option value="'+h[0]+'">'+h[1]+'</option>').join('');
  const fk=document.getElementById('fScope');
  fk.innerHTML='<option value="">단위/층 전체</option>'+scOpt;
  fh.value='APT';fk.value='unit';        // 기본 = APT·단위세대 (필터로 전환 가능)
  const _reload=()=>loadList(document.getElementById('search').value.trim());
  fh.onchange=fk.onchange=_reload;
  const _fGrp=document.getElementById('fGroup');if(_fGrp)_fGrp.onchange=_reload;
  const _fHold=document.getElementById('fHold');if(_fHold)_fHold.onchange=_reload;   // 모호 체크박스도 즉시 반영
})();

// ── 팬/줌 ──────────────────────────────────────────────────────────────────
function fit(){vb=bbox();svg.setAttribute('viewBox',vb.join(' '));}
document.getElementById('fit').onclick=fit;
document.getElementById('ovtog').onclick=toggleOverlay;
let down=null,justPanned=false;
svg.addEventListener('mousedown',ev=>{if(!vb)return;
  if(mode==='vertex'&&vTool==='del'&&vSel&&!vDraw&&!(ev.target.classList&&ev.target.classList.contains('vh'))){boxStart(ev);return;}
  down=[ev.clientX,ev.clientY,vb.slice()];justPanned=false;});
window.addEventListener('mousemove',ev=>{if(!down)return;const dx=ev.clientX-down[0],dy=ev.clientY-down[1];
  if(!justPanned&&Math.abs(dx)+Math.abs(dy)<6)return;   // 클릭 중 손떨림(<6px)은 팬 아님justPanned=true;svg.classList.add('panning');
  const sc=down[2][2]/svg.clientWidth;vb[0]=down[2][0]-dx*sc;vb[1]=down[2][1]-dy*sc;
  svg.setAttribute('viewBox',vb.join(' '));});
window.addEventListener('mousemove',vMove);
window.addEventListener('mousemove',boxMove);
window.addEventListener('mouseup',boxEnd);
window.addEventListener('mouseup',vUp);
window.addEventListener('mouseup',()=>{down=null;svg.classList.remove('panning');
  if(justPanned)setTimeout(()=>justPanned=false,0);});
svg.addEventListener('wheel',ev=>{ev.preventDefault();if(!vb)return;const f=ev.deltaY>0?1.1:0.9;
  const mx=vb[0]+vb[2]*ev.offsetX/svg.clientWidth,my=vb[1]+vb[3]*ev.offsetY/svg.clientHeight;
  vb[0]=mx-(mx-vb[0])*f;vb[1]=my-(my-vb[1])*f;vb[2]*=f;vb[3]*=f;svg.setAttribute('viewBox',vb.join(' '));},{passive:false});

// 나누기·스케일: 배경(PNG/빈 곳) 클릭으로도 점 찍기(폴리곤은 onRoom 처리) + 미리보기 선
svg.addEventListener('click',ev=>{
  if(justPanned||ev.target.tagName==='polygon')return;
  if(mode==='scale'){addRulerPt(ev);return;}
  if(mode==='add'){addPoint(ev);return;}
  if(mode==='vertex'&&!vDraw&&!vSel){startDraw(true);drawClick(ev);return;}   // 방 선택 없이 빈 곳 클릭 = 새 방 그리기 시작
  if(mode==='vertex'&&vDraw){drawClick(ev);return;}
  if(mode==='vertex'&&vTool==='add'&&vSel){if(!addOnEdge(ev))toast('변 가까이 클릭하세요');return;}
  if(mode!=='split'||!splitSel||cutPts.length>=2)return;
  const u=evToUser(ev);
  cutPts.push(cutPts.length===1?snapPt(cutPts[0],u,ev):u);
  if(cutPts.length===2)splitRoles=defaultRoles(G.rooms[splitSel].role);
  render();renderCtx();});
svg.addEventListener('mousemove',ev=>{
  if(mode==='split'&&splitSel&&cutPts.length===1){
    const ln=document.getElementById('cutprev');if(!ln)return;
    const u=snapPt(cutPts[0],evToUser(ev),ev);ln.setAttribute('x2',u[0]);ln.setAttribute('y2',u[1]);return;}
  if(mode==='scale'&&rulerPts.length===1){
    const ln=document.getElementById('rulerprev');if(!ln)return;
    const u=evToUser(ev);ln.setAttribute('x2',u[0]);ln.setAttribute('y2',u[1]);return;}
  if(mode==='vertex'&&vDraw&&vDraw.pts.length){const ln=document.getElementById('vrubber');
    if(ln){const u=drawSnap(evToUser(ev),ev);ln.setAttribute('x2',u[0]);ln.setAttribute('y2',u[1]);}return;}
  if(mode==='add'&&addPts.length===1){
    const r=document.getElementById('addprev');if(!r)return;
    const u=snapAdd(evToUser(ev),ev),p=addPts[0];
    r.setAttribute('x',Math.min(p[0],u[0]));r.setAttribute('y',Math.min(p[1],u[1]));
    r.setAttribute('width',Math.abs(u[0]-p[0]));r.setAttribute('height',Math.abs(u[1]-p[1]));}});

document.getElementById('gctog').onclick=toggleGeom;
renderCtx();
(async()=>{const _g=new URLSearchParams(location.search).get('gid');
  if(_g){document.getElementById('search').value=_g;await loadList(_g);loadGraph(_g);}
  else{await loadList('');}})();
</script></body></html>"""


# ─────────────────────────────────────────────────────────────────────────────
# 중복 검수(🔁) — 같은 도면 사본을 묶어 비교·전파. 자립 모듈(plan2graph.dedup_review)에
#   위임해 기존 에디터 화면/저장 경로는 손대지 않는다(에디터 회귀 위험 차단).
#   인덱스는 scripts/dedup_index.py 가 만든 data/staging/dedup_index.json.
# ─────────────────────────────────────────────────────────────────────────────
DEDUP_INDEX = os.path.join(os.path.dirname(_BASE), "dedup_index.json")


def _dedup_ctx():
    return {"GRAPHS": GRAPHS, "EDITS": EDITS, "INDEX": DEDUP_INDEX,
            "ROLE_COLOR": ROLE_COLOR, "PNG": _png_bytes}


def _dedup_group_of():
    """dedup 인덱스 → (sig_of, groups). 없으면 (None, None) — 그러면 큐는 옛 동작 그대로."""
    try:
        from plan2graph import dedup_review
        idx = dedup_review.load_index(_dedup_ctx())
        if not idx:
            return None, None
        return idx.get("sig_of") or {}, idx.get("groups") or {}
    except Exception:  # noqa: BLE001
        return None, None


def _dedup_route(kind, *a):
    try:
        from plan2graph import dedup_review
        fn = dedup_review.handle_get if kind == "get" else dedup_review.handle_post
        return fn(*a, _dedup_ctx())
    except Exception as e:  # noqa: BLE001
        return 500, json.dumps({"error": f"dedup: {e}"}, ensure_ascii=False), "application/json"


def _ss_route(kind, *a):
    """대표도면 슬라이드쇼(plan2graph.slideshow) — 2026-11-18. 매 요청 reload(서버 재시작 없이 고침)."""
    try:
        import importlib
        from plan2graph import slideshow
        importlib.reload(slideshow)
        fn = slideshow.handle_get if kind == "get" else slideshow.handle_post
        return fn(*a, _dedup_ctx())
    except Exception as e:  # noqa: BLE001
        return 500, json.dumps({"error": f"slideshow: {e}"}, ensure_ascii=False), "application/json"


# ─────────────────────────────────────────────────────────────────────────────
class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p.startswith("/slideshow") or p.startswith("/api/slides"):
            r = _ss_route("get", p, parse_qs(u.query))
            if r:
                return self._send(r[0], r[1], r[2])
        if p == "/dedup" or p.startswith("/api/dedup"):
            r = _dedup_route("get", p, parse_qs(u.query))
            if r:
                return self._send(r[0], r[1], r[2])
        if p in ("/", "/index.html"):
            return self._send(200, _html(), "text/html; charset=utf-8")
        if p == "/api/graphs":
            qs = parse_qs(u.query)
            n = int(qs.get("n", ["100"])[0])
            offset = int(qs.get("offset", ["0"])[0])
            q = (qs.get("q", [""])[0] or "").lower()
            house_f = qs.get("house", [""])[0]
            scope_f = qs.get("scope", [""])[0]
            hold_f = qs.get("hold", [""])[0]
            group_f = qs.get("group", [""])[0]
            sig_of, grp_of = _dedup_group_of()
            done = set()
            if os.path.isdir(EDITS):
                done = {f[:-5] for f in os.listdir(EDITS) if f.endswith(".json")}
            meta_all = _edit_meta_overlay()          # 캐시(바뀐 파일만 재파싱)
            held = {i for i, m in meta_all.items()
                    if (m or {}).get("review_status") == "모호"}
            ids = []
            try:
                with os.scandir(GRAPHS) as it:
                    for e in it:
                        nm = e.name
                        if nm.startswith(("APT_", "DEH_", "ROW_", "LH_")) and nm.endswith(".json"):
                            ids.append(nm[:-5])
            except FileNotFoundError:
                pass
            total = len(ids)
            if q:
                ids = [i for i in ids if q in i.lower()]
            indexing = False
            filtered = None
            if house_f or scope_f:
                # 사람보정(edits) 메타를 인덱스 위에 오버레이해 필터링 (캐시 재사용)
                overlay = meta_all
                idx = _META_IDX or {}
                indexing = _META_IDX_STATE != "ready"

                def _passes(gid):
                    base = idx.get(gid, {})
                    m = overlay.get(gid)
                    house = (m or {}).get("house_type") or base.get("house") or gid.split("_")[0]
                    if house_f and house != house_f:
                        return False
                    if scope_f:
                        # 평면 구분은 dedup 인덱스가 단일 진실. 옛 _scope_of 는 현관 수만 보는데
                        # 전실이 현관으로 오라벨돼 있어 parsed 현관=2 중 절반 이상이 실은
                        # 단위세대였다(실측). 인덱스가 없을 때만 옛 규칙으로 폴백.
                        sc = None
                        if sig_of is not None:
                            g0 = grp_of.get(sig_of.get(gid) or "")
                            sc = (g0 or {}).get("scope")
                        if sc is None:
                            sc = _scope_of(base.get("ent", 1), m)
                        if sc != scope_f:
                            return False
                    return True

                ids = [i for i in ids if _passes(i)]
                filtered = len(ids)
            if hold_f:
                ids = [i for i in ids if i in held]
                filtered = len(ids)
            copies = {}
            if group_f and sig_of:
                # 같은 도면 사본을 1줄로 접는다. 대표 = 아직 보정 안 한 사본 우선
                # (알바가 이미 끝난 걸 또 열지 않게). 사본 수·미보정 수는 그룹 전체 기준.
                buckets = {}
                for i in ids:
                    buckets.setdefault(sig_of.get(i) or ("~" + i), []).append(i)
                ids = []
                for sg, ms in buckets.items():
                    ms.sort()
                    rep = next((m for m in ms if m not in done), ms[0])
                    ids.append(rep)
                    g0 = grp_of.get(sg) or {}
                    copies[rep] = (g0.get("n") or len(ms), g0.get("pending", 0), sg)
            ids.sort()
            matched = len(ids)                         # 검색·필터 적용 후 결과셋 전체 크기 = 페이지 계산 기준
            if offset < 0:
                offset = 0
            if matched and offset >= matched:          # 범위 밖이면 마지막 페이지로 클램프
                offset = (matched - 1) // n * n
            page = ids[offset:offset + n]
            items = [{"id": i, "corrected": (i in done and i not in held),
                      "held": i in held,
                      "copies": copies.get(i, (1, 0, None))[0],
                      "pending": copies.get(i, (1, 0, None))[1],
                      "sig": copies.get(i, (1, 0, None))[2]} for i in page]
            out = {"total": total, "corrected": len(done) - len(held), "held": len(held),
                   "items": items, "filtered": filtered, "matched": matched,
                   "offset": offset, "n": n, "indexing": indexing,
                   "grouped": bool(group_f and sig_of), "dedup": sig_of is not None}
            return self._send(200, json.dumps(out, ensure_ascii=False))
        if p.startswith("/api/graph/"):
            gid = p[len("/api/graph/"):]
            gp = _graph_path(gid)
            if not os.path.exists(gp):
                return self._send(404, json.dumps({"error": "not found"}))
            g = json.load(open(gp, encoding="utf-8"))
            g = _enrich_doors(g)
            _derive_unit_meta(g)   # 평면도 구분·세대수 기본값(현관 수) 채워 표시
            edited = os.path.exists(os.path.join(EDITS, gid + ".json"))
            _log_timing("open", gid, n_rooms=len(g.get("rooms") or {}))
            return self._send(200, json.dumps({"graph": g, "status": _status(g),
                                               "edited": edited, "wall_dirs": _wall_dirs(gid, g)},
                                              ensure_ascii=False))
        if p.startswith("/api/png/"):
            gid = p[len("/api/png/"):]
            data = _png_bytes(gid)
            if data is None:
                return self._send(404, b"", "image/png")
            return self._send(200, data, "image/png")
        return self._send(404, json.dumps({"error": "404"}))

    def do_POST(self):
        u = urlparse(self.path)
        ln = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(ln).decode("utf-8") if ln else "{}"
        if u.path.startswith("/api/slides"):
            r = _ss_route("post", u.path, raw)
            if r:
                return self._send(r[0], r[1], r[2])
        if u.path.startswith("/api/dedup"):
            r = _dedup_route("post", u.path, raw)
            if r:
                return self._send(r[0], r[1], r[2])
        if u.path == "/api/merge":
            try:
                body = json.loads(raw)
                g, err = _merge_nodes(body.get("graph") or {}, body.get("ids") or [])
                if err:
                    return self._send(200, json.dumps({"error": err}, ensure_ascii=False))
                return self._send(200, json.dumps({"graph": g, "status": _status(g)}, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                return self._send(200, json.dumps({"error": f"merge: {e}"}, ensure_ascii=False))
        if u.path == "/api/split":
            try:
                body = json.loads(raw)
                from plan2graph.graph_edit import split_room
                g, err = split_room(body.get("graph") or {}, body.get("room_id"),
                                    body.get("cut") or [], body.get("roles") or [])
                if err:
                    return self._send(200, json.dumps({"error": err}, ensure_ascii=False))
                return self._send(200, json.dumps({"graph": g, "status": _status(g)}, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                return self._send(200, json.dumps({"error": f"split: {e}"}, ensure_ascii=False))
        if u.path == "/api/scale_auto":
            try:
                body = json.loads(raw)
                sc = _scale_from_door(body.get("graph") or {})
                return self._send(200, json.dumps({"scale": sc}, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                return self._send(200, json.dumps({"error": f"scale_auto: {e}"}, ensure_ascii=False))
        if u.path == "/api/scale_batch":
            try:
                body = json.loads(raw)
                sig = _sig_of(body.get("gid") or "")
                sc = body.get("scale")
                if not sig or not sc:
                    return self._send(200, json.dumps({"error": "sig/scale 없음"}, ensure_ascii=False))
                marker = "_FP_%s_u" % sig
                seen, count = set(), 0
                for src in (EDITS, GRAPHS):                     # edits 우선(이미 보정된 건 그 위에)
                    if not os.path.isdir(src):
                        continue
                    for fn in os.listdir(src):
                        if not (fn.endswith(".json") and marker in fn):
                            continue
                        g2id = fn[:-5]
                        if g2id in seen:
                            continue
                        seen.add(g2id)
                        try:
                            g2 = json.load(open(_graph_path(g2id), encoding="utf-8"))
                            _apply_scale(g2, sc, "measured")
                            g2["corrected"] = True
                            _write_json(os.path.join(EDITS, g2id + ".json"), g2)
                            count += 1
                        except Exception:  # noqa: BLE001
                            pass
                return self._send(200, json.dumps({"count": count}, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                return self._send(200, json.dumps({"error": f"scale_batch: {e}"}, ensure_ascii=False))
        if u.path.startswith("/api/graph/"):
            gid = u.path[len("/api/graph/"):].replace("/", "_")
            g = json.loads(raw)
            _held = ((g.get("meta") or {}).get("review_status") == "모호")
            g["corrected"] = (not _held)   # 보류(모호)=미완(검토대기), 일반 저장=완료
            # 거주형태 3곳 일관성 보장(프런트가 house_type만 바꿔도 housing_type/house 동기화)
            _hc = (g.get("meta") or {}).get("house_type") or g.get("house")
            if _hc in HOUSING_NORM:
                _apply_house(g, _hc)
            _derive_unit_meta(g)   # 평면도 구분·세대수 기본값 확정 저장(필터 일관)
            _write_json(os.path.join(EDITS, gid + ".json"), g)
            _log_timing("save", gid, n_rooms=len(g.get("rooms") or {}), held=_held,
                        scale=g.get("scale_mm_per_px"))
            with _META_LOCK:
                _REVIEW_CACHE.pop(gid, None)     # 다음 조회에서 새 meta 로 갱신
            return self._send(200, json.dumps({"ok": True, "held": _held, "status": _status(g)}, ensure_ascii=False))
        return self._send(404, json.dumps({"error": "404"}))

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8600)
    ap.add_argument("--build-png-index", action="store_true", help="PNG 인덱스만 빌드하고 종료")
    ap.add_argument("--build-meta-index", action="store_true", help="필터 인덱스만 빌드하고 종료")
    a = ap.parse_args()
    if a.build_png_index:
        _build_png_index()
        print(f"[png-index] {_PNG_IDX_STATE} ({len(_PNG_IDX or {})} sigs) → {PNG_INDEX}")
        return
    if a.build_meta_index:
        _build_meta_index()
        print(f"[meta-index] {_META_IDX_STATE} ({len(_META_IDX or {})} gids) → {META_INDEX}")
        return
    threading.Thread(target=_build_png_index, daemon=True).start()   # 백그라운드 인덱스
    threading.Thread(target=_build_meta_index, daemon=True).start()  # 필터 인덱스(주거형태·단위/층)
    threading.Thread(target=_warm_edit_meta, daemon=True).start()    # 보정본 meta 예열(첫 조회 지연 제거)
    print(f"정보 보정 에디터 → http://localhost:{a.port}")
    print(f"  원본={GRAPHS}\n  작업={EDITS}\n  PNG캐시={PNG_CACHE}")
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()

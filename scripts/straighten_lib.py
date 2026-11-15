#!/usr/bin/env python3
"""straighten_lib — 방 폴리곤의 **축정렬된 홈(notch)** 을 찾고 메우는 기하 핵심.

사용자(2026-11-14): *"박스 라인이 비툴배툴해. 직선이 아님, 사선은 거의 없고. 우둘투둘함"*
(2026-11-15): *"역할의 영역이 직선이 아닌 부분은 모두 찾아서 직선화를 해야 한다."*

`snap_axis` 가 좌표를 축선에 모았고 `rectify_rooms` 가 bbox 를 거의 채우는 방을
직사각형으로 되돌렸다. 그래서 **남은 것은 사선이 아니라 축정렬된 홈**이다 —
마스크가 창호·문 기호를 피해 돌면서 생긴 들어갔다 나오는 턱.

꺾임(jog) 정의 — 연속 네 점 a,b,c,d 에서
  · 세 변 모두 축정렬(x 또는 y 성분이 `axis_tol` 이내)
  · a→b 와 c→d 가 **평행·같은 방향**(외적 0 · 내적 > 0)
  · b→c 가 두 변에 수직이고 길이 = **깊이**
홈 하나는 양쪽 턱에서 **두 번** 잡힌다(들어가는 턱 · 나오는 턱).

메우기 — 턱을 없애려면 b→c 의 어긋남(깊이)을 지워야 한다. 방법은 둘뿐이다:
  fwd: 변 (c,d) 를 −(c−b) 만큼 민다    bwd: 변 (a,b) 를 +(c−b) 만큼 민다
둘 다 **모든 변의 축정렬을 유지한다**(민 벡터가 이웃 변과 평행하므로 길이만 변한다).
어느 쪽을 미느냐는 **짧은 변을 민다(최소 변경)** 로 정한다. 실측 근거:
`APT_FP_1314cee9_17438443_u1` 거실(8) — 창 양끝 벽 기둥 자리에서 마스크가 벽을
뚫고 나간 16px 짜리 귀 두 개가 달려 있다(도면 대조 확인). 면적이 커지는 쪽을
고르면 방 전체를 창 바깥선까지 밀어 버리고, 짧은 변(귀 33px)을 밀면 귀만
사라져 밑변이 창 안쪽선에서 **직선**이 된다 — 후자가 도면과 맞다.
그래서 홈은 메워지고 혹은 깎이는데, 둘 다 같은 규칙 하나에서 나온다.
"""
from __future__ import annotations

import math

from shapely.geometry import Polygon

AXIS_TOL = 1.2          # 축정렬 허용(px) — snap_axis 뒤 85.0%의 변은 잔차 0 이다
AXIS_REL = 0.08         # 긴 변은 잔차를 길이 비율로도 봐준다(약 4.6도)
PARA_TOL = 0.12         # 평행 판정(정규화 외적, 약 7도) — 축정렬 검사가 이미 걸러 준다
PERP_TOL = 0.12         # 수직 판정(정규화 내적)


def poly_of(pts):
    if not pts or len(pts) < 3:
        return None
    try:
        q = Polygon([(float(x), float(y)) for x, y in pts])
        if not q.is_valid:
            q = q.buffer(0)
    except Exception:
        return None
    if q.is_empty or q.geom_type != "Polygon" or q.area <= 0:
        return None
    return q


def ring_of(pts):
    """폴리곤 → CCW 꼭짓점 목록(마지막 중복점 없음). 못 만들면 None."""
    q = poly_of(pts)
    if q is None:
        return None
    r = [(round(x, 2), round(y, 2)) for x, y in list(q.exterior.coords)[:-1]]
    if len(r) < 3:
        return None
    if _signed_area(r) < 0:
        r = r[::-1]
    return r


def _signed_area(r):
    s = 0.0
    n = len(r)
    for i in range(n):
        x1, y1 = r[i]
        x2, y2 = r[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def _axis(e, tol=AXIS_TOL):
    res = min(abs(e[0]), abs(e[1]))
    return res <= tol or res <= AXIS_REL * math.hypot(e[0], e[1])


def find_jogs(ring, axis_tol=AXIS_TOL):
    """[(i, depth)] — ring[i+1]→ring[i+2] 가 턱. i 는 a 의 색인."""
    out = []
    n = len(ring)
    if n < 6:                      # 직사각형(4점)에는 턱이 없다
        return out
    for i in range(n):
        ia, ib, ic, idx = i, (i + 1) % n, (i + 2) % n, (i + 3) % n
        if len({ia, ib, ic, idx}) < 4:
            continue
        a, b, c, d = ring[ia], ring[ib], ring[ic], ring[idx]
        e0 = (b[0] - a[0], b[1] - a[1])
        e1 = (c[0] - b[0], c[1] - b[1])
        e2 = (d[0] - c[0], d[1] - c[1])
        if not (_axis(e0, axis_tol) and _axis(e1, axis_tol) and _axis(e2, axis_tol)):
            continue
        l0, l1, l2 = math.hypot(*e0), math.hypot(*e1), math.hypot(*e2)
        if min(l0, l1, l2) < 1e-6:
            continue
        if abs(e0[0] * e2[1] - e0[1] * e2[0]) / (l0 * l2) > PARA_TOL:
            continue                                   # 평행이 아니다
        if (e0[0] * e2[0] + e0[1] * e2[1]) <= 0:
            continue                                   # 같은 방향이 아니다
        if abs(e0[0] * e1[0] + e0[1] * e1[1]) / (l0 * l1) > PERP_TOL:
            continue                                   # 수직이 아니다
        out.append((i, l1))
    return out


def drop_collinear(pts, eps=0.05):
    """같은 직선 위 가운데 점 제거(snap_axis 와 같은 규칙, 무손실)."""
    if len(pts) < 4:
        return list(pts)
    out = list(pts)
    changed = True
    while changed and len(out) > 3:
        changed = False
        n = len(out)
        for i in range(n):
            a, b, c = out[(i - 1) % n], out[i], out[(i + 1) % n]
            cross = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
            base = max(abs(c[0] - a[0]), abs(c[1] - a[1]), 1e-9)
            if cross / base <= eps:
                del out[i]
                changed = True
                break
    return out


def _clean(pts):
    """중복점 제거 → 동일선상 제거 → 유효한 단일 Polygon 만 통과."""
    ded = []
    for p in pts:
        if not ded or (abs(ded[-1][0] - p[0]) > 0.05 or abs(ded[-1][1] - p[1]) > 0.05):
            ded.append(p)
    while len(ded) > 1 and abs(ded[0][0] - ded[-1][0]) <= 0.05 \
            and abs(ded[0][1] - ded[-1][1]) <= 0.05:
        ded.pop()
    if len(ded) < 3:
        return None, None
    lean = drop_collinear(ded)
    if len(lean) < 3:
        return None, None
    try:
        q = Polygon(lean)
    except Exception:
        return None, None
    if not q.is_valid or q.is_empty or q.geom_type != "Polygon" or q.interiors:
        return None, None
    if q.area <= 0:
        return None, None
    # buffer(0) 없이 그대로 유효해야 한다(자기교차면 버린다)
    return [(round(x, 2), round(y, 2)) for x, y in list(q.exterior.coords)[:-1]], q


def _slide(ring, i, mode):
    """턱을 지운다. **미는 변은 반드시 두 변 중 짧은 쪽**이어야 한다 —
    아니면 긴 벽 전체가 밖으로 밀려 방이 혹(tab)만큼 커진다(합성 반례로 확인)."""
    n = len(ring)
    a, b, c, d = ring[i % n], ring[(i + 1) % n], ring[(i + 2) % n], ring[(i + 3) % n]
    e1 = (c[0] - b[0], c[1] - b[1])
    l_prev = math.hypot(b[0] - a[0], b[1] - a[1])     # bwd 가 미는 변
    l_next = math.hypot(d[0] - c[0], d[1] - c[1])     # fwd 가 미는 변
    if mode == "fwd" and l_next > l_prev + 1e-9:
        return None, None
    if mode == "bwd" and l_prev > l_next + 1e-9:
        return None, None
    new = list(ring)
    if mode == "fwd":
        for k in ((i + 2) % n, (i + 3) % n):
            new[k] = (new[k][0] - e1[0], new[k][1] - e1[1])
    else:
        for k in (i % n, (i + 1) % n):
            new[k] = (new[k][0] + e1[0], new[k][1] + e1[1])
    return _clean(new)


def straighten(ring, max_depth, max_rel=0.5, only_fill=False,
               max_area_pct=8.0, axis_tol=AXIS_TOL, max_iter=60):
    """홈만 메운다. (새 ring, 기록) 를 돌려준다. 바뀐 게 없으면 (None, 기록).

    max_depth : 이 깊이(px) 이하의 턱만 건드린다
    max_rel   : 턱 깊이가 방 bbox 짧은 변의 이 비율을 넘으면 건드리지 않는다
    """
    info = {"filled": [], "tabs": [], "deep": [], "blocked": [], "iters": 0}
    cur = list(ring)
    q0 = Polygon(cur)
    base = min(q0.bounds[2] - q0.bounds[0], q0.bounds[3] - q0.bounds[1])
    rel_cap = max_rel * base
    area_cap = max_area_pct / 100.0 * q0.area
    for _ in range(max_iter):
        info["iters"] += 1
        info["tabs"] = []
        info["blocked"] = []
        js = [(d, i) for i, d in find_jogs(cur, axis_tol)]
        js = [(d, i) for d, i in js if d <= max_depth + 1e-9]
        deep = [d for i, d in find_jogs(cur, axis_tol) if d > max_depth + 1e-9]
        info["deep"] = sorted(deep)
        if not js:
            break
        js.sort()                      # 얕은 턱부터 — 가장 확실한 것이 먼저
        hit = False
        for d, i in js:
            if d > rel_cap:
                info["blocked"].append(["rel", round(d, 1)])
                continue
            cands = []
            a0 = Polygon(cur).area
            for mode in ("fwd", "bwd"):
                r, q = _slide(cur, i, mode)
                if r is None:
                    continue
                cands.append((q.area - a0, mode, r))
            cands.sort(reverse=True)
            if not cands:
                info["blocked"].append(["invalid", round(d, 1)])
                continue
            da, mode, r = cands[0]        # 둘 다 가능하면(변 길이 같음) 메우는 쪽
            if only_fill and da < -1e-6:
                info["tabs"].append(round(d, 1))
                continue
            if abs(da) > area_cap:
                info["blocked"].append(["area", round(d, 1), round(da, 1)])
                continue
            cur = r
            info["filled"].append([round(d, 1), round(da, 1), mode])
            hit = True
            break
        if not hit:
            break
    if not info["filled"]:
        return None, info
    return cur, info

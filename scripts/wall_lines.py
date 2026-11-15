#!/usr/bin/env python3
"""wall_lines — 도면 전체에서 **벽 선**(x=c · y=c)을 유도하고 방 폴리곤을 그 선 위로 민다.

사용자(2026-11-15): *"직선화와 직선의 아래위 조정을 통해 내외벽의 경계에 맞게
역할박스를 제대로 밀어 넣는 것이 좋다. 창틀과 문틀은 그냥 직선이 나을 수도 있다.
무리해서 선을 긋지 말자."*

§8.17.8 이 막힌 이유는 방 하나씩 폈기 때문이다 — **홈은 빈 공간이 아니라 이웃 방의
혹**이어서, X 의 홈을 메우면 Y 의 혹과 겹친다(bbox 교체 98.7% 차단). 여기서는 선을
**도면 단위로** 먼저 세우고 두 방이 같은 선을 쓰게 한다. X 의 홈면과 Y 의 혹면은
같은 좌표이므로 같은 클러스터가 되고, 그 클러스터를 버리면 **두 방이 같은 선으로
동시에** 이동한다 → 새 겹침이 원리적으로 생기지 않는다.

깊이 임계값은 쓰지 않는다. §8.17.8 실측에서 창·문 700mm 이내 요철(중앙 156mm)과
그 밖(중앙 310mm)의 분포가 거의 겹쳐 깊이로는 창호 자리와 진짜 꺾임을 못 가린다.
대신 **그 방의 그 면을 얼마나 차지하는가(extent share)** 로 가린다.
"""
from __future__ import annotations

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from scripts.straighten_lib import AXIS_REL, AXIS_TOL, _clean, ring_of  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

CLUS_MM = 50.0      # 클러스터 허용오차 — 벽 두께(내벽 150mm)보다 충분히 작게
CLUS_PX = 4.0
PUSH_MM = 400.0     # 약한 선을 자기 방 강한 선으로 밀 수 있는 최대 거리
PUSH_PX = 30.0
MIN_SHARE = 0.55    # 그 방 그 면의 이 비율 이상을 차지하면 '강한 선'


def axis_of(p, q):
    """변 하나 → ('V'|'H'|None, 좌표, 연장)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return None, 0.0, 0.0
    tol = max(AXIS_TOL, AXIS_REL * L)
    if abs(dx) <= tol and abs(dy) > abs(dx):
        return "V", (p[0] + q[0]) / 2.0, abs(dy)
    if abs(dy) <= tol and abs(dx) > abs(dy):
        return "H", (p[1] + q[1]) / 2.0, abs(dx)
    return None, 0.0, 0.0


def cluster(vals, tol):
    """[(좌표, 연장)] → [(대표좌표, 총연장)] · 단일연결 + 폭 2*tol 상한(연쇄 방지)."""
    if not vals:
        return []
    vals = sorted(vals)
    groups, cur = [], [vals[0]]
    for c, w in vals[1:]:
        if c - cur[-1][0] <= tol and c - cur[0][0] <= 2 * tol:
            cur.append((c, w))
        else:
            groups.append(cur)
            cur = [(c, w)]
    groups.append(cur)
    out = []
    for g in groups:
        tw = sum(w for _, w in g) or 1e-9
        # 연장 가중 중앙값 — 짧은 꼬리가 대표좌표를 끌지 않게
        acc, rep = 0.0, g[0][0]
        for c, w in g:
            acc += w
            if acc >= tw / 2.0:
                rep = c
                break
        out.append((rep, sum(w for _, w in g)))
    return out


def plan_lines(rings, clus_tol):
    """도면 전체 선 집합. ({'V':[(rep,w)],'H':...}, 방별 {axis: {rep: 연장}})"""
    raw = {"V": [], "H": []}
    per = {}
    for rid, ring in rings.items():
        n = len(ring)
        for i in range(n):
            ax, c, w = axis_of(ring[i], ring[(i + 1) % n])
            if ax:
                raw[ax].append((c, w))
    lines = {ax: cluster(raw[ax], clus_tol) for ax in ("V", "H")}
    reps = {ax: [c for c, _ in lines[ax]] for ax in ("V", "H")}
    for rid, ring in rings.items():
        d = {"V": {}, "H": {}}
        n = len(ring)
        for i in range(n):
            ax, c, w = axis_of(ring[i], ring[(i + 1) % n])
            if not ax:
                continue
            r = nearest(reps[ax], c)
            d[ax][r] = d[ax].get(r, 0.0) + w
        per[rid] = d
    return lines, reps, per


def nearest(reps, c):
    best, bd = None, 1e18
    for r in reps:
        d = abs(r - c)
        if d < bd:
            best, bd = r, d
    return best


def shares_of(ring, d_ax):
    """방 하나의 선별 extent share — 그 선이 그 면의 몇 %를 차지하나."""
    q = Polygon(ring)
    x0, y0, x1, y1 = q.bounds
    span = {"V": max(y1 - y0, 1e-9), "H": max(x1 - x0, 1e-9)}
    return {ax: {c: w / span[ax] for c, w in d_ax[ax].items()} for ax in ("V", "H")}


def strong_of(ring, d_ax, min_share):
    """그 방의 강한 선 — 연장 상위 2개(붕괴 방지) + share >= min_share."""
    sh = shares_of(ring, d_ax)
    out = {}
    for ax in ("V", "H"):
        items = sorted(d_ax[ax].items(), key=lambda t: -t[1])
        keep = {c for c, _ in items[:2]}
        keep |= {c for c in sh[ax] if sh[ax][c] >= min_share}
        out[ax] = keep
    return out


def snap_room(ring, d_ax, strong, clus_tol, push):
    """약한 좌표를 **자기 방의 강한 선**으로만 민다(이웃 영역으로 뛰지 않게)."""
    reps_v = sorted(strong["V"])
    reps_h = sorted(strong["H"])
    if not reps_v or not reps_h:
        return None, {}
    xs = sorted({p[0] for p in ring})
    ys = sorted({p[1] for p in ring})
    mv, moved = {}, []
    for ax, vals, reps in (("V", xs, reps_v), ("H", ys, reps_h)):
        m = {}
        for v in vals:
            own = nearest(list(d_ax[ax].keys()), v)
            if own is not None and own in strong[ax] and abs(own - v) <= clus_tol:
                m[v] = own                      # 이미 강한 선 위 — 대표좌표로 정렬
                if abs(own - v) > 1e-6:
                    moved.append(abs(own - v))
                continue
            t = nearest(reps, v)
            if t is not None and abs(t - v) <= push:
                m[v] = t
                if abs(t - v) > 1e-6:
                    moved.append(abs(t - v))
            else:
                m[v] = v
        mv[ax] = m
    new = [(mv["V"][p[0]], mv["H"][p[1]]) for p in ring]
    r, q = _clean(new)
    if r is None:
        return None, {}
    return r, {"moved": moved}

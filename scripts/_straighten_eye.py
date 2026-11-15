#!/usr/bin/env python3
"""_straighten_eye — 직선화 전/후를 **원본 도면 이미지 위에** 겹쳐 그려 눈으로 본다.

파랑 = 지금 폴리곤 · 빨강 = 직선화 결과 · 노랑 점 = 메운 턱.
usage: python scripts/_straighten_eye.py PLAN [--thr 22] [--rooms 20 13] [--out p.png]
"""
import argparse, io, json, os, sys
sys.path.insert(0, "/home/ju/plan2graph")
from PIL import Image, ImageDraw
import scripts.edit_server as es
from scripts.straighten_lib import ring_of, find_jogs, straighten

E = "/home/ju/plan2graph/data/staging/corrected/edits"

ap = argparse.ArgumentParser()
ap.add_argument("plan"); ap.add_argument("--thr", type=float, default=22.0)
ap.add_argument("--rooms", nargs="*", default=None)
ap.add_argument("--out", default=None)
ap.add_argument("--crop", action="store_true")
a = ap.parse_args()

g = json.load(open(os.path.join(E, a.plan + ".json"), encoding="utf-8"))
es._build_png_index()
b = es._png_bytes(a.plan)
im = Image.open(io.BytesIO(b)).convert("RGB") if b else Image.new("RGB", (2400, 2400), "white")
d = ImageDraw.Draw(im)
boxes = []
for rid, r in (g.get("rooms") or {}).items():
    if a.rooms and str(rid) not in a.rooms:
        continue
    ring = ring_of(r.get("polygon") or [])
    if ring is None:
        continue
    out, info = straighten(ring, a.thr)
    d.line([tuple(p) for p in ring] + [tuple(ring[0])], fill=(0, 90, 255), width=3)
    if out:
        d.line([tuple(p) for p in out] + [tuple(out[0])], fill=(255, 0, 0), width=2)
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
        print("  %-10s(%-3s) 점 %d->%d  메운 턱 %s  남은 깊은 턱 %s"
              % (r.get("role"), rid, len(ring), len(out),
                 [x[0] for x in info["filled"]], [round(x) for x in info["deep"]]))
    else:
        print("  %-10s(%-3s) 점 %d  그대로 — 깊은 턱 %s 혹 %s"
              % (r.get("role"), rid, len(ring), [round(x) for x in info["deep"]], info["tabs"]))
op = a.out or ("/tmp/eye_%s.png" % a.plan)
if a.crop and boxes:
    x0 = min(b0[0] for b0 in boxes) - 60; y0 = min(b0[1] for b0 in boxes) - 60
    x1 = max(b0[2] for b0 in boxes) + 60; y1 = max(b0[3] for b0 in boxes) + 60
    im = im.crop((max(0, int(x0)), max(0, int(y0)), int(x1), int(y1)))
im.save(op)
print("->", op, im.size)

#!/usr/bin/env python3
"""_wall_snap_eye — wall_snap 전/후를 원본 도면 이미지 위에 겹쳐 눈으로 본다.

파랑 = 지금 폴리곤 · 빨강 = wall_snap 결과.
usage: python scripts/_wall_snap_eye.py PLAN [--out p.png] [--crop]
"""
import argparse, io, json, os, sys
sys.path.insert(0, "/home/ju/plan2graph")
from PIL import Image, ImageDraw
import scripts.edit_server as es
from scripts.wall_snap import plan_snap

E = "/home/ju/plan2graph/data/staging/corrected/edits"

ap = argparse.ArgumentParser()
ap.add_argument("plan")
ap.add_argument("--out", default=None)
ap.add_argument("--crop", action="store_true")
ap.add_argument("--min-share", type=float, default=0.55)
ap.add_argument("--push-mm", type=float, default=300.0)
ap.add_argument("--long-push-mm", type=float, default=0.0)
ap.add_argument("--long-share", type=float, default=0.15)
a = ap.parse_args()

g = json.load(open(os.path.join(E, a.plan + ".json"), encoding="utf-8"))
cand, rep = plan_snap(g, 50.0, 4.0, a.push_mm, 22.0, a.min_share, 12.0, 2.0, 12, a.long_push_mm, a.long_push_mm / 13.6, a.long_share)
es._build_png_index()
b = es._png_bytes(a.plan)
im = Image.open(io.BytesIO(b)).convert("RGB") if b else Image.new("RGB", (2400, 2400), "white")
d = ImageDraw.Draw(im)
boxes = []
for rid, r in (g.get("rooms") or {}).items():
    p = r.get("polygon") or []
    if len(p) < 3:
        continue
    pts = [(float(x), float(y)) for x, y in p]
    d.line(pts + [pts[0]], fill=(0, 90, 255), width=3)
for rid, t in cand.items():
    out = t[0]
    d.line([tuple(q) for q in out] + [tuple(out[0])], fill=(255, 0, 0), width=2)
    xs = [q[0] for q in out]; ys = [q[1] for q in out]
    boxes.append((min(xs), min(ys), max(xs), max(ys)))
    rr = g["rooms"].get(rid) or g["rooms"].get(int(rid))
    print("  %-10s(%-3s) 점 %d->%d  최대민거리 %.1fpx"
          % (rr.get("role"), rid, t[3], len(out), max(t[2] or [0])))
print("되돌림", rep["reverted"], "막힘", dict(rep["blocked"]),
      "겹침 %.0f->%.0f" % (rep.get("ov0", 0), rep.get("ov1", 0)))
op = a.out or ("/tmp/wseye_%s.png" % a.plan)
if a.crop and boxes:
    x0 = min(c[0] for c in boxes) - 60; y0 = min(c[1] for c in boxes) - 60
    x1 = max(c[2] for c in boxes) + 60; y1 = max(c[3] for c in boxes) + 60
    im = im.crop((max(0, int(x0)), max(0, int(y0)), int(x1), int(y1)))
im.save(op)
print("->", op, im.size)

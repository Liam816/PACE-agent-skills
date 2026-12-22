"""Fuse one rigid plane from at least two upright sRGB frames with OpenCV and NumPy.

python fuse_plane.py INPUT.json OUTPUT.png
{"size":[800,400],"views":[{"image":"01.png","corners":[[10,20],[810,22],[806,420],[8,422]]},
{"image":"02.png","corners":[[63,41],[802,62],[815,406],[60,470]],"mask":"02-mask.png"}]}

Use the same physical corners in top-left, top-right, bottom-right, bottom-left order.
Paths are relative to INPUT.json. The first view anchors alignment and exposure.
Optional source-sized masks use white for valid pixels, black for occlusion.
Pixels missing in every view stay transparent. Save a fresh output for each run.
"""
import argparse
import hashlib
import json
from pathlib import Path

import cv2 as cv
import numpy as np


def rectify(view, root, size, seen):
    path = root / view["image"]
    src = cv.imread(str(path), cv.IMREAD_UNCHANGED)
    if src is None or src.dtype != np.uint8:
        raise ValueError(f"Expected a readable 8-bit frame: {path}")
    if src.ndim == 2:
        src = cv.cvtColor(src, cv.COLOR_GRAY2BGR)
    valid = np.ones(src.shape[:2], np.float32)
    if src.shape[2] == 4:
        valid[src[..., 3] < 255] = 0
        src = src[..., :3].copy()
    key = hashlib.blake2b(memoryview(src), digest_size=16).digest()
    if key in seen:
        raise ValueError(f"Duplicate frame: {path}")
    seen.add(key)
    if view.get("mask"):
        mask = cv.imread(str(root / view["mask"]), cv.IMREAD_UNCHANGED)
        if mask is None or mask.shape != valid.shape:
            raise ValueError(f"Expected a source-sized grayscale mask for {path}")
        valid[mask == 0] = 0
    q = np.asarray(view["corners"], np.float32)
    if (q.shape != (4, 2) or not np.isfinite(q).all() or
            not cv.isContourConvex(q) or cv.contourArea(q, oriented=True) <= 0):
        raise ValueError(f"Expected convex corners in TL TR BR BL order for {path}")
    w, h = size
    target = np.float32([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1]])
    matrix = cv.getPerspectiveTransform(q, target)
    # Reject bilinear footprints crossing an occlusion or the sensor boundary.
    ok = cv.warpPerspective(valid, matrix, size, flags=cv.INTER_LINEAR) >= 1.
    if not ok.any():
        raise ValueError(f"No visible plane pixels in {path}")
    return cv.warpPerspective(src, matrix, size, flags=cv.INTER_LINEAR).astype("f"), ok


def blur(a, sigma):
    return cv.GaussianBlur(a, (0, 0), sigma)


def align(ref, ref_ok, src, ok):
    gray = cv.cvtColor(src, cv.COLOR_BGR2GRAY)
    both = ref_ok & ok
    mid = both & (ref > 12) & (ref < 238) & (gray > 12) & (gray < 238)
    if mid.any():
        src *= np.clip(np.median(ref[mid] / gray[mid]), .65, 1.55)
    h, w = ref.shape
    scale = min(1., 1024 / max(w, h))
    if min(w, h) * scale < 32 or not both.any():
        return src, ok
    a = np.uint8(np.where(both, ref, 128))
    b = np.uint8(np.where(both, cv.cvtColor(src, cv.COLOR_BGR2GRAY).clip(0, 255), 128))
    small = (round(w*scale), round(h*scale))
    dis = cv.DISOpticalFlow_create(cv.DISOPTICAL_FLOW_PRESET_MEDIUM)
    flow = dis.calc(cv.resize(a, small), cv.resize(b, small), None)
    flow = cv.resize(blur(flow, 2.), (w, h)) / scale
    # A homography should already explain large motion. Do not bend across gaps.
    flow[~both | (np.max(np.abs(flow), axis=2) > .04 * min(w, h))] = 0
    flow[..., 0] += np.arange(w, dtype="f")
    flow[..., 1] += np.arange(h, dtype="f")[:, None]
    valid = cv.remap(ok.astype("f"), flow, None, cv.INTER_LINEAR) >= 1.
    return cv.remap(src, flow, None, cv.INTER_LINEAR), valid


def fuse(path, output):
    data = json.loads(path.read_text(encoding="utf-8"))
    size, views = data["size"], data["views"]
    if len(size) != 2 or not all(type(n) is int and 2 <= n < 32767 for n in size):
        raise ValueError("Expected size [width, height] in pixels, each 2..32766")
    if not isinstance(views, list) or len(views) < 2:
        raise ValueError("At least two different frames are required")
    if output.suffix.lower() != ".png":
        raise ValueError("Output must be a PNG")
    seen = set()
    anchor, anchor_ok = rectify(views[0], path.parent, size, seen)
    ref = cv.cvtColor(anchor, cv.COLOR_BGR2GRAY)
    ref[~anchor_ok] = 0
    sharp = blur(np.abs(ref - blur(ref, 1.5)), 2.) + 2
    weight = anchor_ok.astype("f") * 1.6
    total = anchor * weight[..., None]
    for view in views[1:]:
        src, ok = rectify(view, path.parent, size, seen)
        src, ok = align(ref, anchor_ok, src, ok)
        gray = cv.cvtColor(src, cv.COLOR_BGR2GRAY)
        # Suppress view-dependent glints and residual misalignment, favor crisp detail.
        gray[~ok] = ref[~ok]
        delta = blur(np.where(anchor_ok, np.abs(gray - ref), 0), 1.2)
        detail = (blur(np.abs(gray - blur(gray, 1.5)), 2.) + 2) / sharp
        score = np.exp(-(delta/19.)**2) * np.clip(detail**2, .15, 2.)
        score[~anchor_ok] = 1.
        score[~ok] = 0.
        total += src * score[..., None]
        weight += score
    color = np.uint8(np.clip(total / np.maximum(weight, 1.)[..., None] + .5, 0, 255))
    holes = weight == 0
    if holes.any():
        color = np.dstack((color, np.uint8(~holes) * 255))
    success, png = cv.imencode(".png", color)
    if not success:
        raise ValueError("PNG encoding failed")
    with output.open("xb") as f:
        f.write(png)
    print(f"{output}  {len(views)} views  {holes.sum()} unobserved pixels")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("input", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    try:
        fuse(args.input, args.output)
    except (ValueError, KeyError, TypeError, OSError, cv.error) as exc:
        cli.error(str(exc))

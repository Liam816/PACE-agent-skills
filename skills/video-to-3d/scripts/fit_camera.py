#!/usr/bin/env python3
"""Fit a fixed OpenCV world-to-camera pose from known intrinsics and surveyed points."""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np


def check(condition, message):
    if not condition:
        raise ValueError(message)


def numbers(data):
    a = np.asarray(data)
    check(a.dtype.kind in "iuf" and np.isfinite(a).all(), "Expected finite numeric values")
    return np.ascontiguousarray(a, dtype=np.float64)


def solve(data):
    check(isinstance(data, dict), "Expected a JSON object")
    model = data["model"]
    check(model in ("pinhole", "fisheye"), "Unsupported projection model")
    fisheye = model == "fisheye"
    w, h = data["size_wh"]
    check(all(type(v) is int and v > 0 for v in (w, h)), "Invalid image size")
    K, D = numbers(data["K"]), numbers(data["D"])
    check(K.shape == (3, 3) and K[0, 0] > 0 and K[1, 1] > 0
          and K[0, 1] == K[1, 0] == 0 and np.array_equal(K[2], [0, 0, 1]),
          "Expected standard zero-skew OpenCV K")
    check(D.ndim == 1 and len(D) in ((4,) if fisheye else (4, 5, 8, 12, 14)),
          "Unexpected distortion coefficient count")
    fit, test = numbers(data["fit"]), numbers(data["holdout"])
    for rows, minimum in ((fit, 6), (test, 1)):
        check(rows.ndim == 2 and rows.shape[1] == 5 and len(rows) >= minimum,
              "Need >=6 fit and >=1 holdout rows of [X_m,Y_m,Z_m,u_px,v_px]")
    n = len(fit)
    anchors = np.vstack([fit, test])
    xyz = np.ascontiguousarray(anchors[:, :3])
    uv = np.ascontiguousarray(anchors[:, 3:])
    check(((uv >= 0) & (uv < [w, h])).all(), "Pixels outside image")
    check(all(len(np.unique(a, axis=0)) == len(a) for a in (xyz, uv)),
          "Duplicate 3D points or pixels across anchors")
    p = xyz[:n]
    singular = np.linalg.svd(p - p.mean(axis=0), compute_uv=False)
    check(singular[-1] > 1e-3 * singular[0], "Fit points are collinear or nearly coplanar")
    lens = cv2.fisheye if fisheye else cv2
    rays = lens.undistortPoints(uv[:n, None], K, D).reshape(n, 2)
    check(np.isfinite(rays).all(), "Cannot invert lens projection")
    # Reject noninvertible edge rays before solving a positive-depth perspective pose.
    unit_z = np.column_stack([rays, np.ones(n)])[:, None]
    zero = np.zeros(3)
    back = lens.projectPoints(unit_z, zero, zero, K, D)[0].reshape(n, 2)
    check(np.max(np.linalg.norm(back - uv[:n], axis=1)) < 0.5,
          "Lens inversion error >=0.5 px on fit points. Check calibration and field of view")
    ok, r, t = cv2.solvePnP(p, rays, np.eye(3), None, flags=cv2.SOLVEPNP_ITERATIVE)
    check(ok, "Pose estimation failed")
    R = cv2.Rodrigues(r)[0]
    depth = xyz @ R[2] + t[2, 0]
    check(np.all(depth > 0), "Non-positive camera depth. Check correspondences or lens model")
    uv_hat = lens.projectPoints(xyz[:, None], r, t, K, D)[0].reshape(-1, 2)
    residual = np.linalg.norm(uv_hat - uv, axis=1)
    check(np.isfinite(residual).all(), "Invalid projection")

    def report(section):
        err = residual[section]
        return dict(count=len(err), median_px=np.median(err), p95_px=np.percentile(err, 95),
                    rmse_px=np.sqrt(np.mean(err**2)), errors_px=err.tolist(),
                    projected_uv_px=uv_hat[section].tolist(), depth_m=depth[section].tolist())

    T = np.eye(4)
    T[:3] = np.column_stack([R, t])
    return dict(model=model, size_wh=[w, h], K=K.tolist(), D=D.tolist(),
                camera_axes="OpenCV +X right, +Y down, +Z forward", translation_unit="m",
                T_cam_from_world=T.tolist(), fit=report(slice(n)), holdout=report(slice(n, None)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("anchors", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = solve(json.loads(args.anchors.read_text(encoding="utf-8")))
    payload = json.dumps(result, indent=2, allow_nan=False)
    with args.out.open("x", encoding="utf-8") as out:
        out.write(payload + "\n")
    for name in ("fit", "holdout"):
        stats = result[name]
        print(f"{name}: n={stats['count']} median={stats['median_px']:.3f} px "
              f"P95={stats['p95_px']:.3f} px")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, OverflowError, cv2.error, np.linalg.LinAlgError) as exc:
        sys.exit(f"Camera fit failed: {exc}")

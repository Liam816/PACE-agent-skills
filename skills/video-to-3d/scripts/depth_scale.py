#!/usr/bin/env python3
"""Estimate metres per scene unit from registered camera-Z observations.

Use calibrate() with any reconstruction. The CLI implements the special case of a
centred cuboid already fitted to RGB views, using co-registered phone depth PNGs.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import cv2 as cv
import numpy as np


def calibrate(samples, min_pixels=32, min_frames=3, max_spread=.10):
    """Consume tuples (frame, observed_Z_m, predicted_Z, valid, surface_masks).
    Only include training frames. All arrays are in the same ray grid.
    'floor' is optional and can never establish the scale alone.
    """
    by_surface = defaultdict(list)
    counts = defaultdict(int)
    records = []
    seen = set()
    for frame, obs, pred, valid, masks in samples:
        if frame in seen:
            raise ValueError('Duplicate observation')
        seen.add(frame)
        if not (obs.shape == pred.shape == valid.shape):
            raise ValueError('Depth grids are not aligned')
        ok = valid.astype(bool) & np.isfinite(obs) & np.isfinite(pred) & (obs > 0) & (pred > 0)
        item = {}
        for name, region in masks.items():
            if region.shape != ok.shape:
                raise ValueError('Surface masks must use the depth grid')
            take = ok & region.astype(bool)
            count = int(take.sum())
            if count < min_pixels:
                continue
            s = float(np.median(obs[take] / pred[take]))
            counts[name] += count
            by_surface[name].append(s)
            item[name] = s
        records.append(dict(rgb=int(frame), ratios=item))
    centers = {k:float(np.median(v)) for k,v in by_surface.items() if len(v) >= min_frames}
    if not set(centers).difference({'floor'}):
        raise ValueError('Insufficient measured foreground depth for a multi-view scale')
    scale = float(np.median(list(centers.values())))
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError('Invalid scale')
    stats = {}
    for key, value in centers.items():
        q10,q90 = np.percentile(by_surface[key], [10,90])
        stats[key] = dict(views=len(by_surface[key]), p10=float(q10), p90=float(q90))
        if max(abs(value/scale - 1), (q90-q10)/scale) > max_spread:
            raise ValueError(f'Inconsistent scale on {key}. Inspect registration, units and pose drift')
    return dict(metres_per_scene_unit=scale, surface_ratios=centers, surface_stats=stats,
                valid_pixels=dict(counts), per_view=records)


def trajectory_ratio(centers, poses):
    """An independent scale check from well-separated camera centres, never a depth substitute."""
    i,j = np.triu_indices(len(centers), 1)
    a = np.linalg.norm(centers[i]-centers[j], axis=1)
    b = np.linalg.norm(poses[i]-poses[j], axis=1)
    good = (a > np.median(a)) & (b > .01)
    if good.sum() < 3:
        return None
    ratios = b[good]/a[good]
    q10,mid,q90 = np.percentile(ratios, [10,50,90])
    return float(mid) if q90-q10 < .15*mid else None


def intersections(e, c, R, rays, floor):
    """Nearest ray/box hit in the RGB fit's arbitrary units, optical-axis Z convention."""
    vec = rays @ R
    with np.errstate(divide='ignore', invalid='ignore'):
        a, b = (-e/2-c)/vec, (e/2-c)/vec
        near = np.minimum(a,b)
        z = near.max(axis=-1)
        hit = (z > 0) & (z <= np.maximum(a,b).min(axis=-1))
        p = c + z[...,None]*vec
        face = near.argmax(axis=-1)
        # Omit fuzzy depth discontinuities at corners and seams.
        interior = hit & ((e/2-abs(p) > .06*min(e[0], e[2])).sum(-1) == 2)
        masks = {'horizontal':interior & (face==1), 'walls':interior & (face!=1)}
        if floor:
            ground = (-e[1]/2-c[1])/vec[...,1]
            q = c + ground[...,None]*vec
            border = (abs(q[...,[0,2]])-e[[0,2]]/2).max(-1)
            around = (~hit) & (ground>0) & (border>.14*max(e)) & (border<.7*max(e))
            masks['floor'] = around
            z = np.where(around, ground, z)
    return z, masks


def phone_depth(root, sync, p, unit):
    W,H = sync['native_wh']
    d = cv.imread(str(root/p['depth']), cv.IMREAD_UNCHANGED)
    if d is None or d.ndim != 2 or d.dtype != np.uint16:
        raise ValueError('Expected single-channel uint16 PNG depth. Check storage format and units')
    h,w = d.shape
    if abs((w/h)/(W/H)-1) > .01:
        raise ValueError('Co-registration requires the same field of view. Resolve cropping first')
    K = np.array(p['K'], dtype=float)
    K[0] *= w/W
    K[1] *= h/H
    y,x = np.indices(d.shape)
    rays = np.stack([(x+.5-K[0,2])/K[0,0], (y+.5-K[1,2])/K[1,1], np.ones_like(x)], -1)
    axial = d.astype(float)*unit
    from_range = axial / np.linalg.norm(rays,axis=-1)
    valid = (d>0) & (d!=65535)
    if p.get('confidence'):
        conf = cv.imread(str(root/p['confidence']), cv.IMREAD_UNCHANGED)
        if conf is None or conf.shape != d.shape or conf.dtype != np.uint8 or conf.max()>2:
            raise ValueError('Expected a co-registered 0/1/2 confidence map')
        valid &= conf==2
    return rays,axial,from_range,valid


def check_box(root, sync, check, result):
    """Test fixed metric geometry on held-out RGB poses in the original scene units."""
    pairs = {p['rgb']:p for p in sync['pairs'] if p['holdout']}
    names = [int(i) for i in check['names']]
    if len(names) != len(set(names)) or not set(names).issubset(sync['holdout']):
        raise ValueError('Check poses must be distinct reserved RGB frames')
    s = result['metres_per_scene_unit']
    e = np.array(result['body_xyz_m'])
    C, R = check['C']*s, check['R']
    if C.shape != (len(names),3) or R.shape != (len(names),3,3):
        raise ValueError('Invalid held-out poses')
    errors, ids = [], []
    for j,i in enumerate(names):
        if i not in pairs:
            continue
        rays,axial,from_range,valid = phone_depth(root,sync,pairs[i],result['metres_per_depth_count'])
        obs = from_range if result['depth_kind'] == 'ray_distance' else axial
        z,masks = intersections(e,C[j],R[j],rays,False)
        take = valid & (masks['horizontal'] | masks['walls']) & np.isfinite(z)
        if take.sum() >= 32:
            errors.append(np.abs(z[take]-obs[take])*1000)
            ids.append(i)
    if not errors:
        raise ValueError('No usable held-out depth observations')
    values = np.concatenate(errors)
    return dict(rgb=ids, valid_pixels=int(values.size), median_abs_z_mm=float(np.median(values)),
                p90_abs_z_mm=float(np.percentile(values,90)), skipped_rgb=sorted(set(names)-set(ids)))


def box_scale(root, sync, fit, unit=None, floor=False, radial=False):
    if sync['status'] != 'paired':
        raise ValueError('Resolve RGB/depth registration first')
    if sync.get('odometry_sha256') != hashlib.sha256((root/'odometry.csv').read_bytes()).hexdigest():
        raise ValueError('Pair the frames again with this recording and its odometry')
    if sync.get('rotation') and any(int(s.get('rotation',0))%360 for s in sync['rotation']):
        raise ValueError('Transform the camera poses to the native sensor orientation first')
    if unit is not None and (not np.isfinite(unit) or unit <= 0):
        raise ValueError('Depth conversion must be positive')
    names = [int(n) for n in fit['names']]
    e, C, R = (np.asarray(fit[k], dtype=float) for k in ('e','C','R'))
    if (e.shape != (3,) or np.any(e <= 0) or C.shape != (len(names),3)
            or R.shape != (len(names),3,3) or not all(np.isfinite(a).all() for a in (C,R,e))
            or not np.allclose(R @ R.transpose(0,2,1), np.eye(3), atol=.0001)
            or (np.linalg.det(R)<0).any()):
        raise ValueError('Expected positive XYZ span and OpenCV world-to-camera rotations')
    pairs = {p['rgb']:p for p in sync['pairs']}
    if len(set(names)) != len(names) or len(pairs) != len(sync['pairs']):
        raise ValueError('Duplicate RGB IDs')
    if set(names).intersection(sync['holdout']) or any(pairs[i]['holdout'] for i in names if i in pairs):
        raise ValueError('Rebuild the fit without held-out frames')
    use = [(j,pairs[i]) for j,i in enumerate(names) if i in pairs]
    if len(use) < 3 or len({p['sensor'] for j,p in use}) != len(use):
        raise ValueError('Need distinct registered training observations')
    prior = trajectory_ratio(C[[j for j,p in use]], np.array([p['center'] for j,p in use]))
    auto = unit is None
    if auto:
        if prior is None or not (root/'camera_matrix.csv').is_file() or not (root/'imu.csv').is_file():
            raise ValueError('Cannot verify native depth units. Use the capture metadata or metric reference')
        unit = .001  # Phone profile candidate, verified against the camera trajectory below.
    deviations = defaultdict(list)
    def samples():
        for j,p in use:
            rays,axial,from_range,valid = phone_depth(root, sync, p, unit)
            z, masks = intersections(e,C[j],R[j],rays,floor)
            # Check which convention better explains a planar surface within each view.
            for key,mask in masks.items():
                take = mask & valid & np.isfinite(z) & (z > 0)
                if take.sum() >= 32:
                    values = np.stack((axial[take],from_range[take])) / z[take]
                    error = np.abs(values / np.median(values,axis=1,keepdims=True) - 1)
                    deviations[key].append(np.median(error,axis=1))
            yield p['rgb'],from_range if radial else axial,z,valid,masks
    result = calibrate(samples())
    s = result['metres_per_scene_unit']
    if prior is not None and abs(s/prior - 1) > .15:
        raise ValueError('Depth scale conflicts with trajectory. Check timestamps, units and intrinsics')
    mad = {k:dict(zip(('optical_z','ray_distance'), np.median(deviations[k], axis=0).tolist()))
           for k in result['surface_ratios']}
    chosen,other = ('ray_distance','optical_z') if radial else ('optical_z','ray_distance')
    if all(m[other] < .7*m[chosen] for m in mad.values()):
        raise ValueError(f'{other} fits better than {chosen}. Verify geometry and capture convention')
    result.update(unit='m', source=sync['source'], surface_relative_mad=mad,
                  body_xyz_m=(e*s).tolist(), length_depth_height_mm=(e[[0,2,1]]*s*1000).tolist(),
                  trajectory_metres_per_unit=prior, metres_per_depth_count=unit,
                  unit_source='phone_mm_candidate_checked_against_metric_trajectory' if auto else 'specified',
                  depth_kind=chosen, aligned_views=len(use),
                  skipped_rgb=sorted(set(names)-set(pairs)))
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('recording', type=Path)
    ap.add_argument('sync', type=Path, help='rgbd.json from select_frames.py')
    ap.add_argument('fit', type=Path, help='NPZ containing names, e, C, R and optional P, K')
    ap.add_argument('out', type=Path, help='new output directory')
    ap.add_argument('--check-fit', type=Path, help='optional separate NPZ with held-out names, C and R in fit units')
    ap.add_argument('--metres-per-count', type=float)
    ap.add_argument('--floor', action='store_true', help='include a verified flat support at Y=-e[1]/2')
    ap.add_argument('--range', action='store_true', help='radial distance rather than camera Z')
    args = ap.parse_args()
    sync = json.loads(args.sync.read_text(encoding='utf-8'))
    with np.load(args.fit,allow_pickle=False) as fit:
        result = box_scale(args.recording, sync, fit, args.metres_per_count, args.floor, args.range)
        s = result['metres_per_scene_unit']
        arrays = {k:fit[k] for k in ('names','K','R') if k in fit}
        arrays.update({k:fit[k]*s for k in ('C','P','e') if k in fit})
    if args.check_fit:
        with np.load(args.check_fit,allow_pickle=False) as check:
            result['holdout'] = check_box(args.recording,sync,check,result)
    text = json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
    args.out.mkdir(parents=True,exist_ok=False)
    np.savez(args.out/'metric.npz',**arrays)
    (args.out/'scale.json').write_text(text+'\n',encoding='utf-8')
    print('Length, depth, height (mm):', *np.round(result['length_depth_height_mm'],2))
    print('Matched views:',result['aligned_views'],'Unit:',result['unit_source'])


if __name__=='__main__':
    main()

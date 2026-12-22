"""Discover RGB-D sidecars and pair the phone CSV/PNG layout in display order."""
import argparse
import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np


def movie_path(path):
    path = Path(path)
    if path.is_dir():
        candidates = [p for p in path.iterdir() if p.stem.lower() in ('rgb', 'color', 'colour')
                      and p.suffix.lower() in ('.mp4', '.mov', '.mkv', '.avi', '.m4v')]
        if len(candidates) != 1:
            raise ValueError('Choose the RGB video explicitly for this directory')
        path = candidates[0]
    if not path.is_file():
        raise ValueError('RGB video not found')
    return path.absolute()


def match_times(video, sensor):
    """Map packet indices to sensor rows for near-synchronous streams with sparse drops."""
    video, sensor = (np.asarray(x, float) for x in (video, sensor))
    for t in (video, sensor):
        if len(t) < 3 or not np.isfinite(t).all() or np.any(np.diff(t) <= 0):
            raise ValueError('Missing, repeated or unordered timestamps')
    a, b = sorted((video, sensor), key=len)
    gap = len(b) - len(a)
    if gap > 24:
        raise ValueError('Different capture rates or large gaps require a recording-specific time map')
    tol = .35 * min(np.diff(a).min(), np.diff(b).min())
    a, b = a - a[0], b - b[0]
    good = []
    for start in range(gap + 1):
        for end in range(start + len(a) - 1, len(b)):
            rate, offset = (b[end] - b[start]) / a[-1], b[start]
            if abs(rate - 1) > .01:
                continue
            x = a * rate + offset
            right = np.searchsorted(b, x).clip(1, len(b)-1)
            ix = np.where(abs(x-b[right-1]) < abs(x-b[right]), right-1, right)
            if (ix[0], ix[-1]) != (start, end) or np.any(np.diff(ix) <= 0):
                continue
            rate, offset = np.polyfit(a, b[ix], 1)
            err = max(abs(a*rate + offset - b[ix]))
            if abs(rate - 1) < .01 and err < tol:
                good.append((ix, float(err)))
    if len(good) != 1:
        raise ValueError('No unique time mapping. Check offsets and synchronization metadata')
    ix, error = good[0]
    ids = np.arange(len(ix))
    if len(video) > len(sensor):
        ix, ids = ids, ix
    return dict(zip(ids.tolist(), ix.tolist())), error


def pair(movie, manifest, depth, confidence):
    with (movie.parent/'odometry.csv').open(encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f, skipinitialspace=True))
    keys = [int(r['frame']) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError('Duplicate odometry frame ID')
    raw = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
            '-show_entries', 'stream=time_base:packet=pts,flags:frame=best_effort_timestamp',
            '-of', 'json', str(movie)])
    data = json.loads(raw)
    stream = data['streams'][0]
    tick = float(Fraction(stream['time_base']))
    packets = sorted((int(p['pts']), p['flags']) for p in data['packets_and_frames']
                     if p['type'] == 'packet')
    decoded = [int(p['best_effort_timestamp']) for p in data['packets_and_frames']
               if p['type'] == 'frame']
    shown = [j for j, (_, flags) in enumerate(packets) if 'D' not in flags]
    if [packets[j][0] for j in shown] != decoded or len(decoded) != manifest['decoded_frames']:
        raise ValueError('Packet display order does not match decoded frames')
    times = np.array([pts*tick for pts, _ in packets])
    mapping, err = match_times(times, [float(r['timestamp']) for r in rows])
    def numbered(folder):
        paths = [p for p in folder.iterdir() if p.suffix.lower()=='.png' and p.stem.isdecimal()]
        lookup = {int(p.stem):str(p.relative_to(movie.parent)) for p in paths}
        if len(lookup) != len(paths):
            raise ValueError('Duplicate numeric PNG IDs')
        return lookup
    depths = numbered(depth)
    conf = numbered(confidence) if confidence else {}
    w, h = [manifest['stream'][k] for k in ('width', 'height')]
    pairs, skipped = [], []
    for item in manifest['frames']:
        i = int(item['frame'])
        j = mapping.get(shown[i])
        if j is None or keys[j] not in depths or (confidence and keys[j] not in conf):
            skipped.append(i)
            continue
        r = rows[j]
        fx, fy, cx, cy = [float(r[k]) for k in ('fx','fy','cx','cy')]
        center = [float(r[k]) for k in ('x','y','z')]
        if not np.isfinite([fx,fy,cx,cy,*center]).all() or min(fx,fy)<=0 or not (0<cx<w and 0<cy<h):
            raise ValueError('Invalid native camera intrinsics or pose')
        pairs.append(dict(rgb=i, holdout=bool(item['holdout'] or i in manifest['holdout']),
                          sensor=keys[j], depth=depths[keys[j]], confidence=conf.get(keys[j]),
                          pts_s=decoded[i]*tick, timestamp=float(r['timestamp']),
                          K=[[fx,0,cx],[0,fy,cy],[0,0,1]], center=center))
    if not any(not p['holdout'] for p in pairs):
        raise ValueError('No matched training depth frames')
    return dict(status='paired', native_wh=[w,h], rotation=manifest['stream'].get('side_data_list',[]),
                odometry_sha256=hashlib.sha256((movie.parent/'odometry.csv').read_bytes()).hexdigest(),
                holdout=manifest['holdout'],
                discarded_packets=len(packets)-len(shown), max_time_error_s=err,
                skipped_rgb=skipped, pairs=pairs)


def discover(movie, manifest):
    movie = movie_path(movie)
    if manifest['source'] != movie.name:
        raise ValueError('Selection and recording do not match')
    files = {p.name.lower():p for p in movie.parent.iterdir()}
    depth = files.get(movie.stem.lower()+'_depth', files.get('depth'))
    tags = {'depth','depths','depth_map','depth_maps','disparity','lidar','scenedepth','深度'}
    names = tags | {movie.stem.lower()+sep+t for sep in ('_', '.', '-') for t in tags}
    hints = sorted(p.name for p in files.values() if p != movie and
                   (p.stem.lower() in names or p.stem.lower().startswith(('depth_', 'disparity_'))))
    tracks = manifest['stream'].get('depth_tracks', [])
    auxiliary = manifest['stream'].get('other_video_tracks', [])
    if not hints and not tracks and not auxiliary:
        return None
    result = dict(source=movie.name, candidates=hints, depth_tracks=tracks)
    if auxiliary:
        result['other_video_tracks'] = auxiliary
    try:
        if not depth or not depth.is_dir() or not (movie.parent/'odometry.csv').is_file():
            raise ValueError('Read native depth stream, calibration and timestamps with the capture adapter')
        if depth.name.lower() == 'depth' and movie.stem.lower() not in ('rgb', 'color', 'colour'):
            raise ValueError('Confirm which recording owns the shared depth directory')
        result.update(pair(movie, manifest, depth, files.get('confidence')))
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.CalledProcessError) as exc:
        result.update(status='needs_registration', reason=str(exc))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('movie', type=Path)
    parser.add_argument('frames', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    report = discover(args.movie, json.loads(args.frames.read_text(encoding='utf-8')))
    if report is None:
        print('No depth sidecars detected')
    else:
        with args.out.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        print(report['status'], report.get('reason', ''), len(report.get('pairs', [])), args.out)

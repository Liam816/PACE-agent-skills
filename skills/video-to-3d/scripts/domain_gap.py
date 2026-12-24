#!/usr/bin/env python3
"""Compare three already synchronized SDR video streams on identical pixels."""
import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np


def probe(path):
    result = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=width,height,avg_frame_rate,color_space,color_range,color_transfer:frame=best_effort_timestamp_time',
        '-of', 'json', str(path.resolve(strict=True))])
    data = json.loads(result)
    if not data.get('streams') or not data.get('frames'):
        raise ValueError(f'No video frames in {path}')
    info = data['streams'][0]
    if info.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
        raise ValueError(f'Convert HDR to a common SDR working space first: {path}')
    pts = np.array([float(f.get('best_effort_timestamp_time', 'nan')) for f in data['frames']])
    if not np.all(np.isfinite(pts)) or not np.all(np.diff(pts) > 0):
        raise ValueError(f'Missing or non-monotonic presentation times: {path}')
    return info, pts


@contextmanager
def decoder(path):
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-threads', '2',
               '-noautorotate', '-i', str(path.resolve()), '-map', '0:v:0', '-an',
               '-filter_threads', '1', '-fps_mode', 'passthrough', '-pix_fmt', 'rgb24',
               '-f', 'rawvideo', 'pipe:1']
    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        try:
            yield proc.stdout
            if proc.stdout.read(1) or proc.wait():
                raise ValueError(f'Unexpected frame count or decoder error: {path}')
        finally:
            if proc.poll() is None:
                proc.terminate()


def read_rgb(stream, w, h, frame):
    data = stream.read(w * h * 3)
    if len(data) != w * h * 3:
        raise ValueError(f'Unexpected end of stream at frame {frame}')
    return np.frombuffer(data, np.uint8).reshape(h, w, 3)


def regions(args, n, h, w):
    items = {'full': (None, False, False)}
    for kind in ('roi', 'mask', 'packed_mask'):
        for spec in getattr(args, kind):
            name, sep, source = spec.partition('=')
            if not sep or not name or not source or name in items:
                raise ValueError(f'Expected unique region name=value: {spec}')
            packed = kind == 'packed_mask'
            if kind == 'roi':
                x, y, rw, rh = map(int, source.split(','))
                if min(x, y) < 0 or min(rw, rh) <= 0 or x + rw > w or y + rh > h:
                    raise ValueError(f'ROI out of bounds: {spec}')
                a = np.zeros((h, w), np.uint8)
                a[y:y+rh, x:x+rw] = 1
            else:
                a = np.load(source, mmap_mode='r', allow_pickle=False)
                shape = (h, (w + 7) // 8 if packed else w)
                if (not isinstance(a, np.ndarray) or a.shape not in (shape, (n, *shape))
                        or a.dtype not in ((np.uint8,) if packed else (np.uint8, np.bool_))):
                    raise ValueError(f'Expected a binary NPY mask of shape {shape} or {(n, *shape)}: {spec}')
            items[name] = (a, packed, kind != 'roi')
    return items


def compare(args):
    paths = [args.real, args.baseline, args.candidate]
    streams, timestamps = zip(*(probe(p) for p in paths))
    w, h = streams[0]['width'], streams[0]['height']
    n = len(timestamps[0])
    for p, info, pts in zip(paths[1:], streams[1:], timestamps[1:]):
        if (info['width'], info['height'], len(pts)) != (w, h, n):
            raise ValueError(f'Resolution or frame count mismatch: {p}')
        if np.max(np.abs(pts - timestamps[0])) > 0.001:
            raise ValueError(f'PTS mismatch over 1 ms: {p}. Supply pre-paired clips.')
    if not 0 <= args.erode < min(w, h) / 2:
        raise ValueError('Invalid mask erosion radius')
    diameter = 2 * args.erode + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (diameter, diameter))
    areas = regions(args, n, h, w)
    # Per frame, per region, baseline/candidate, grayscale/RGB. Sum before division.
    errors = np.zeros((n, len(areas), 2, 2), np.float64)
    counts = np.zeros((n, len(areas)), np.int64)
    with ExitStack() as stack:
        pipes = [stack.enter_context(decoder(p)) for p in paths]
        for i in range(n):
            rgb = [read_rgb(pipe, w, h, i) for pipe in pipes]
            gray = [cv2.cvtColor(im, cv2.COLOR_RGB2GRAY) for im in rgb]
            for j, (a, packed, erodible) in enumerate(areas.values()):
                mask = None
                if a is not None:
                    raw = a[i] if a.ndim == 3 else a
                    mask = (np.unpackbits(raw, axis=-1, count=w) if packed
                            else np.ascontiguousarray(raw, dtype=np.uint8))
                    if args.erode and erodible:
                        mask = cv2.erode(mask, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0)
                counts[i, j] = w*h if mask is None else cv2.countNonZero(mask)
                for k in (1, 2):
                    errors[i, j, k-1, 0] = cv2.norm(gray[0], gray[k], cv2.NORM_L1, mask)
                    errors[i, j, k-1, 1] = cv2.norm(rgb[0], rgb[k], cv2.NORM_L1, mask) / 3
    output = {}
    for j, name in enumerate(areas):
        valid = counts[:, j] > 0
        pixels = int(counts[:, j].sum())
        if not pixels:
            raise ValueError(f'No valid pixels for {name}')
        stats = {'pixels': pixels, 'frames': int(valid.sum())}
        for m, metric in enumerate(('gray_mae', 'rgb_mae')):
            baseline, candidate = errors[:, j, :, m].sum(axis=0) / pixels
            delta = np.diff(errors[valid, j, :, m], axis=1)[:, 0] / counts[valid, j]
            worst = int(np.flatnonzero(valid)[np.argmax(delta)])
            stats[metric] = dict(baseline=baseline, candidate=candidate,
                                 reduction_pct=100*(1-candidate/baseline) if baseline else None,
                                 worse_frames=int((delta > 0).sum()),
                                 worst_regression_index0=worst if delta.max() > 0 else None)
        output[name] = stats
    return dict(scene=args.scene, camera=args.camera, split=args.split, frames=n,
                first_pts_s=timestamps[0][0], last_pts_s=timestamps[0][-1],
                inputs={key: dict(file=str(path), **info) for key, path, info in
                        zip(('real', 'baseline', 'candidate'), paths, streams)},
                definition='Pixel-weighted FFmpeg RGB24 and OpenCV RGB2GRAY MAE (0-255). PTS alone cannot verify content alignment.',
                roi=args.roi, mask=args.mask, packed_mask=args.packed_mask,
                mask_erode_px=args.erode, regions=output)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ('real', 'baseline', 'candidate', 'out'):
        cli.add_argument('--' + key, type=Path, required=True)
    cli.add_argument('--scene', required=True)
    cli.add_argument('--camera', required=True)
    cli.add_argument('--split', choices=['fit', 'internal', 'held-out'], default='internal')
    cli.add_argument('--roi', action='append', default=[], metavar='NAME=X,Y,W,H')
    cli.add_argument('--mask', action='append', default=[], metavar='NAME=MASK.npy')
    cli.add_argument('--packed-mask', action='append', default=[], metavar='NAME=PACKBITS.npy')
    cli.add_argument('--erode', type=int, default=0, help='Mask erosion radius in pixels (excludes ROIs)')
    args = cli.parse_args()
    if args.out.exists():
        cli.error('Choose a new output file')
    report = compare(args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps(report['regions'], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, cv2.error) as exc:
        sys.exit(str(exc))

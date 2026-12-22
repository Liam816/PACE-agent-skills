#!/usr/bin/env python3
"""Plan a comparison sheet without rendering. Import write_movie for optional MP4 output."""
import argparse
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile


def plan(targets, views, *, width=1920, height=1080, columns=None, rows=None,
         view_columns=None, aspect=1.25, per_page=None, min_side=0):
    """Grid of targets, each containing its own views. All rects are x,y,w,h pixels."""
    counts = [views] * targets if isinstance(views, int) else list(views)
    dims = [targets, width, height, *counts]
    dims.extend(v for v in (columns, rows, view_columns, per_page) if v is not None)
    if len(counts) != targets or not all(isinstance(v, int) and v > 0 for v in dims):
        raise ValueError("Provide positive dimensions and one view count per target")
    if width % 2 or height % 2 or not math.isfinite(aspect) or aspect <= 0 or min_side < 0:
        raise ValueError("Expected even canvas, positive view aspect and nonnegative min_side")
    gap = max(2, round(min(width, height) / 280))

    def grids(n, cols, lines=None):
        if cols or lines:
            yield cols or math.ceil(n / lines), lines or math.ceil(n / cols)
        else:
            for c in range(1, n + 1):
                yield c, math.ceil(n / c)

    @lru_cache(None)
    def inside(w, h, n):
        best = None
        for c, r in grids(n, min(view_columns, n) if view_columns else None):
            pw = (w - (c - 1) * gap) // c
            ph = (h - (r - 1) * gap) // r
            title = max(16, min(round(min(width, height) * .048), round(ph * .14)))
            ph -= title
            # Maximize the visible subject, with a modest preference for one comparison row.
            fit = min(ph, pw / aspect)
            if min(pw, ph) < 16:
                continue
            short = int(fit * min(1, aspect))
            if short < min_side:
                continue
            score = fit * (1 if r == 1 else .94) * (n / (c * r)) ** .15
            if best is None or score > best[0]:
                best = (score, short, c, pw, ph, title)
        return best

    unique_counts = set(counts)

    @lru_cache(None)
    def choose(n):
        best = None
        for cols, lines in grids(n, columns, rows):
            w = (width - 2 * gap * (cols + 1)) // cols
            h = (height - 2 * gap * (lines + 1)) // lines
            opts = [inside(w, h, m) for m in unique_counts]
            if not all(opts):
                continue
            score = min(o[0] for o in opts) * (n / (cols * lines)) ** .12
            if best is None or score > best[0]:
                best = (score, cols, lines, w, h)
        return best

    cap = min(targets, per_page or targets)
    if rows and columns:
        cap = min(cap, rows * columns)
    if not choose(cap):
        lo, hi = 0, cap
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if choose(mid):
                lo = mid
            else:
                hi = mid
        cap = lo
    if not cap:
        raise ValueError("Layout too small. Revise canvas, grid or min_side")
    # Balance page sizes and use one stable grid throughout the movie.
    pages = math.ceil(targets / cap)
    largest = math.ceil(targets / pages)
    _, cols, lines, w, h = choose(largest)
    result = dict(width=width, height=height, columns=cols, rows=lines, pages=[],
                  min_subject_side_px=min(inside(w, h, n)[1] for n in counts))
    first = 0
    for page in range(pages):
        size = targets // pages + (page < targets % pages)
        tiles = []
        for i in range(size):
            row, col = divmod(i, cols)
            n = counts[first + i]
            x = 2 * gap + col * (w + 2 * gap)
            y = 2 * gap + row * (h + 2 * gap)
            if not columns:
                x += (cols - min(cols, size - row * cols)) * (w + 2 * gap) // 2
            _, _, vc, pw, ph, title = inside(w, h, n)
            rects = []
            for j in range(n):
                vr, vi = divmod(j, vc)
                left = x + vi * (pw + gap)
                left += (vc - min(vc, n - vr * vc)) * (pw + gap) // 2
                top = y + vr * (ph + title + gap)
                rects.append([left, top + title, pw, ph])
            tiles.append(dict(target=first + i, title_px=title, views=rects))
        result['pages'].append(tiles)
        first += size
    return result


def camera_track(frame_pts, pose_pts, R, t):
    """Build a sampler for one continuous shot, with world-to-camera extrinsics."""
    import numpy as np
    from scipy.interpolate import PchipInterpolator
    from scipy.spatial.transform import Rotation, Slerp

    frames, times, R, t = [np.asarray(a, dtype=float) for a in (frame_pts, pose_pts, R, t)]
    for a in (frames, times):
        if a.ndim != 1 or len(a) < 2 or not np.isfinite(a).all() or not (np.diff(a) > 0).all():
            raise ValueError("Expected strictly increasing frame and camera timestamps")
    if times[0] > frames[0] or times[-1] < frames[-1]:
        raise ValueError("Camera poses must cover the selected source interval")
    if R.shape != (len(times), 3, 3) or t.shape != (len(times), 3) or not np.isfinite(t).all():
        raise ValueError("Expected world-to-camera R[N,3,3], t[N,3]")
    if not np.allclose(R @ R.transpose(0, 2, 1), np.eye(3), atol=1e-4) or (np.linalg.det(R) < 0).any():
        raise ValueError("Invalid camera rotation")
    rotations = Slerp(times, Rotation.from_matrix(R))
    centers = PchipInterpolator(times, -np.einsum('nji,nj->ni', R, t), axis=0)

    def sample(u):
        if not 0 <= u <= 1:
            raise ValueError("Expected normalized time between zero and one")
        at = (1 - u) * frames[0] + u * frames[-1]
        right = min(len(frames) - 1, max(1, int(np.searchsorted(frames, at))))
        i = right - 1 if at - frames[right - 1] <= frames[right] - at else right
        r = rotations(at).as_matrix()
        return i, r, -r @ centers(at)
    return sample


def write_movie(output, groups, draw, *, font, seconds, fps=25, max_mb=None, **layout):
    """groups: [(ID, labels)]. draw(index, phase, list_of_BGR_buffers) fills all views.
    seconds is the total duration across pages. font must cover the requested labels.
    """
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    grid = plan(len(groups), [len(labels) for _, labels in groups], **layout)
    w, h = grid['width'], grid['height']
    pages = grid['pages']
    total = round(seconds * fps)
    if seconds <= 0 or fps <= 0 or total < 2 * len(pages):
        raise ValueError("Need at least two frames per page for a rotating comparison")
    args = ['ffmpeg', '-v', 'error', '-nostdin', '-n', '-f', 'rawvideo', '-pix_fmt', 'bgr24',
            '-s', f'{w}x{h}', '-r', str(fps), '-i', 'pipe:0', '-an', '-vf',
            'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p', '-c:v', 'libx264',
            '-preset', 'fast', '-crf', '17', '-colorspace', 'bt709', '-color_trc', 'bt709',
            '-color_primaries', 'bt709', '-movflags', '+faststart']
    if max_mb is not None:
        # Decimal MB. Reserve muxing overhead and up to one second of VBV buffer.
        rate = int(.90 * max_mb * 8000 / (total / fps + 1))
        if rate < 1:
            raise ValueError("Video size budget too small")
        args.extend(['-maxrate', f'{rate}k', '-bufsize', f'{rate}k'])
    out = Path(output).resolve()
    if out.exists():
        raise FileExistsError(out)
    if out.suffix.lower() != '.mp4':
        raise ValueError('Choose an MP4 destination')
    # Publish only after success, never clobber an existing file or strand a partial movie.
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        tmp = Path(folder) / 'sheet.mp4'
        with subprocess.Popen(args + [str(tmp)], stdin=subprocess.PIPE) as ff:
            for p, tiles in enumerate(pages):
                board = Image.new('RGB', (w, h), '#132231')
                painter = ImageDraw.Draw(board)
                for tile in tiles:
                    name, labels = groups[tile['target']]
                    title = tile['title_px']
                    for label, (x, y, pw, ph) in zip(labels, tile['views']):
                        text = f'{name} · {label}' if name else label
                        for size in range(round(.66 * title), 7, -1):
                            face = ImageFont.truetype(str(font), size)
                            l, t, r, b = painter.textbbox((0, 0), text, font=face)
                            if r - l <= pw - 8 and b - t <= title - 2:
                                break
                        else:
                            raise ValueError(f'Shorten label or fit fewer tiles per page: {text}')
                        painter.text((x + (pw - r - l) // 2, y - (title + b + t) // 2),
                                     text, fill='#f3f7fa', font=face)
                template = np.asarray(board)[:, :, ::-1].copy()
                frames = total // len(pages) + (p < total % len(pages))
                for k in range(frames):
                    img = template.copy()
                    for tile in tiles:
                        panels = [img[y:y+ph, x:x+pw] for x, y, pw, ph in tile['views']]
                        draw(tile['target'], k / (frames - 1), panels)
                    ff.stdin.write(memoryview(img))
            ff.stdin.close()
            if ff.wait():
                raise RuntimeError('FFmpeg failed, check the log and discard incomplete output')
        if max_mb is not None and tmp.stat().st_size > max_mb * 1_000_000:
            raise ValueError('MP4 exceeds size limit. Lower bitrate or resolution and re-encode')
        os.link(tmp, out)
    return grid


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('targets', type=int)
    parser.add_argument('views', type=int, help='views per target')
    parser.add_argument('--width', type=int, default=1920)
    parser.add_argument('--height', type=int, default=1080)
    parser.add_argument('--aspect', type=float, default=1.25, help='desired width / height of a single view')
    for key in ('columns', 'rows', 'view-columns', 'per-page', 'min-side'):
        parser.add_argument('--' + key, type=int, default=0 if key == 'min-side' else None)
    print(json.dumps(plan(**vars(parser.parse_args())), indent=2))

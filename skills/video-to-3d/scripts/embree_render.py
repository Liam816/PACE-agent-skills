#!/usr/bin/env python3
"""Render a self-contained static GLB with the optional Embree 3 CPU backend."""
import argparse
import ctypes as ct
from functools import lru_cache
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image
import trimesh
from glb_check import require, unpack, view

# glTF world (Y up) to the original renderer (Z up).
AXES = np.array([[1., 0, 0], [0, 0, -1], [0, 1, 0]])
PTR, INT = ct.c_void_p, ct.c_int


class Map(ct.Structure):
    _fields_ = [('data', PTR), ('w', INT), ('h', INT), ('wrapS', INT), ('wrapT', INT)]


def compile_backend(root):
    """Build in a private temporary directory only when this backend is selected."""
    mac = sys.platform == 'darwin'
    cmd = [os.environ.get('CXX', 'c++'), '-std=c++17', '-O3', '-pthread',
           '-dynamiclib' if mac else '-shared', '-fPIC', str(Path(__file__).with_name('embree_trace.cpp'))]
    if root:
        root = Path(root).expanduser().resolve()
        require((root / 'include/embree3/rtcore.h').is_file(), 'Missing Embree 3 headers')
        name = 'libembree3.dylib' if mac else 'libembree3.so'
        lib = next((d for d in (root, root/'lib', root/'lib64') if (d / name).is_file()), None)
        require(lib is not None, f'Missing {name} under {root}')
        cmd += ['-I', str(root/'include'), '-L', str(lib), '-Wl,-rpath,' + str(lib)]
    with tempfile.TemporaryDirectory(prefix='video3d-') as tmp:
        out = Path(tmp) / ('trace.dylib' if mac else 'trace.so')
        subprocess.run(cmd + ['-lembree3', '-o', str(out)], check=True)
        dll = ct.CDLL(str(out))
    dll.init.argtypes = dll.commit.argtypes = dll.finish.argtypes = []
    dll.add.argtypes = [PTR, PTR, INT, PTR, INT, PTR, PTR, ct.POINTER(Map)]
    dll.render.argtypes = [INT, INT, PTR, PTR, INT, INT, INT]
    dll.render.restype = dll.finish.restype = None
    return dll


def primitives(g, buf):
    """Walk the active scene. Use original UVs (glTF and PIL both start at top)."""
    require(not {'KHR_draco_mesh_compression', 'EXT_meshopt_compression', 'EXT_mesh_gpu_instancing',
                 'KHR_mesh_quantization'}.intersection(g.get('extensionsUsed', [])),
            'Export uncompressed static geometry with instances realized')

    def read(index, kind):
        a = g['accessors'][index]
        require(a['type'] == kind and 'sparse' not in a, f'Expected dense {kind}')
        bv = g['bufferViews'][a['bufferView']]
        dt = np.dtype({5121: 'u1', 5123: '<u2', 5125: '<u4', 5126: '<f4'}[a['componentType']])
        dim = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3}[kind]
        offset, stride = a.get('byteOffset', 0), bv.get('byteStride', dim*dt.itemsize)
        n = a['count']
        require(bv['buffer'] == 0 and n > 0 and offset >= 0 and stride >= dim*dt.itemsize
                and offset+(n-1)*stride+dim*dt.itemsize <= bv['byteLength'], 'Invalid GLB buffer')
        arr = np.ndarray((n, dim), dtype=dt, buffer=buf, offset=bv.get('byteOffset', 0)+offset,
                         strides=(stride, dt.itemsize))
        if kind == 'SCALAR':
            require(dt.kind == 'u', 'Expected unsigned indices')
            return arr.ravel()
        if dt.kind == 'u':
            require(kind == 'VEC2' and a.get('normalized'), 'Unsupported vertex format')
            arr = arr.astype(float) / np.iinfo(dt).max
        require(np.isfinite(arr).all(), 'Nonfinite GLB attribute')
        return arr

    def walk(i, parent, ancestors):
        require(i not in ancestors, 'Cycle in scene graph')
        node = g['nodes'][i]
        if 'matrix' in node:
            local = np.array(node['matrix'], float).reshape(4, 4).T
        else:
            q = node.get('rotation', [0, 0, 0, 1])
            local = trimesh.transformations.quaternion_matrix(np.roll(q, 1))
            local[:3, :3] *= node.get('scale', [1, 1, 1])
            local[:3, 3] = node.get('translation', [0, 0, 0])
        world = parent @ local
        A = world[:3, :3]
        if 'mesh' in node:
            for p in g['meshes'][node['mesh']]['primitives']:
                attrs = p['attributes']
                xyz = read(attrs['POSITION'], 'VEC3') @ A.T + world[:3, 3]
                ids = read(p['indices'], 'SCALAR') if 'indices' in p else np.arange(len(xyz))
                require(0 < len(ids) < 2**31 and ids.max() < len(xyz) < 2**31, 'Invalid indices')
                faces = ids.reshape(-1, 3)
                if np.linalg.det(A) < 0:
                    faces = faces[:, ::-1]
                if 'NORMAL' in attrs:
                    normals = read(attrs['NORMAL'], 'VEC3') @ np.linalg.inv(A)
                    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1.e-15)
                else:
                    normals = trimesh.Trimesh(xyz, faces, process=False).vertex_normals
                uv = read(attrs['TEXCOORD_0'], 'VEC2') if 'TEXCOORD_0' in attrs else None
                require(normals.shape == xyz.shape and (uv is None or len(uv) == len(xyz)),
                        'Vertex attribute count mismatch')
                mat = g['materials'][p['material']] if 'material' in p else {}
                yield xyz, normals, faces, uv, mat, 'COLOR_0' in attrs
        for child in node.get('children', []):
            yield from walk(child, world, ancestors | {i})

    for root in g['scenes'][g.get('scene', 0)]['nodes']:
        yield from walk(root, np.eye(4), set())


def material(g, mat, uv, colored, image, mode, srgb, omitted):
    maps = (Map * 4)()
    if mode == 'clay':
        return [.62, .65, .68, 0., .55, 0., 0., 0., 1., 1.], maps
    pbr = mat.get('pbrMetallicRoughness', {})
    base = np.array(pbr.get('baseColorFactor', [1]*4)[:3], float)
    if srgb:  # Only for known legacy exporters that stored sRGB in glTF factors.
        base = np.where(base <= .04045, base/12.92, ((base+.055)/1.055)**2.4)
    omitted.update(mat.get('extensions', {}))
    if mat.get('alphaMode', 'OPAQUE') != 'OPAQUE':
        omitted.add('alphaMode=' + mat['alphaMode'])
    if colored:
        omitted.add('COLOR_0')
    if 'emissiveTexture' in mat:
        omitted.add('emissiveTexture')
    for i, info in enumerate([pbr.get('baseColorTexture'), pbr.get('metallicRoughnessTexture'),
                              mat.get('normalTexture'), mat.get('occlusionTexture')]):
        if info is None:
            continue
        if uv is None or info.get('texCoord', 0) != 0 or info.get('extensions'):
            omitted.add('missing, alternate or transformed UVs')
            continue
        tex = g['textures'][info['index']]
        sampler = g['samplers'][tex['sampler']] if 'sampler' in tex else {}
        rgb = image(tex['source'])
        maps[i] = Map(rgb.ctypes.data, rgb.shape[1], rgb.shape[0],
                      sampler.get('wrapS', 10497), sampler.get('wrapT', 10497))
    values = [*base, pbr.get('metallicFactor', 1.), pbr.get('roughnessFactor', 1.),
              *mat.get('emissiveFactor', [0.]*3), mat.get('normalTexture', {}).get('scale', 1.),
              mat.get('occlusionTexture', {}).get('strength', 1.)]
    require(len(values) == 10 and np.isfinite(values).all(), 'Invalid material')
    return values, maps


class Renderer:
    """Keep a single compiled scene and its array owners alive for multiple views."""
    def __init__(self, model, root=None, mode='standard', srgb=False):
        require(mode in ('standard', 'clay', 'approximate'), 'Unknown material mode')
        g, buf = unpack(Path(model).read_bytes())
        self.buffers = []
        self.images = []
        self.omitted = set()
        self.lib = None

        @lru_cache(None)
        def image(idx):
            with Image.open(BytesIO(view(g, buf, g['images'][idx]['bufferView']))) as im:
                data = np.ascontiguousarray(im.convert('RGB'), dtype=np.uint8)
                self.images.append(data)
                return data

        parts = list(primitives(g, buf))
        require(parts, 'No active product mesh')
        lo = np.min([p[0].min(axis=0) for p in parts], axis=0)
        hi = np.max([p[0].max(axis=0) for p in parts], axis=0)
        self.center = (hi+lo)/2
        self.span = float(np.max(hi-lo))
        require(np.isfinite(self.span) and self.span > 0, 'Invalid bounds')
        # Preserve the original ray bias and AO ranges across product sizes.
        self.scale = 2000./self.span
        self.triangles = 0
        for pos, norm, faces, uv, mat, colored in parts:
            values, maps = material(g, mat, uv, colored, image, mode, srgb, self.omitted)
            if uv is not None:
                require(np.abs(uv).max() < 2**30 / max(max(m.w, m.h, 1) for m in maps), 'Extreme UV')
            # Embree may read 16 bytes from the final float3 vertex.
            xyz = np.empty((len(pos)+1, 3), dtype='f4')
            xyz[:-1] = (pos-self.center) @ AXES.T * self.scale
            args = [xyz, np.ascontiguousarray(norm @ AXES.T, 'f4'), np.ascontiguousarray(faces, 'i4'),
                    None if uv is None else np.ascontiguousarray(uv, 'f4'), np.array(values, 'f4'), maps]
            self.buffers.append(args)
            self.triangles += len(faces)
        if self.omitted and mode == 'standard':
            raise ValueError('Unsupported material features: ' + ', '.join(sorted(self.omitted)) +
                             '. Use a full material renderer, or --clay / --approximate for inspection.')
        self.lib = compile_backend(root or os.environ.get('EMBREE_ROOT'))
        try:
            require(self.lib.init() == 0, 'Embree device initialization failed')
            for p, n, f, uv, values, maps in self.buffers:
                require(self.lib.add(p.ctypes.data, n.ctypes.data, len(n), f.ctypes.data, len(f),
                                     uv.ctypes.data if uv is not None else None, values.ctypes.data, maps) == 0,
                        'Embree triangle upload failed')
            require(self.lib.commit() == 0, 'Embree scene commit failed')
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.lib is not None:
            self.lib.finish()
            self.lib = None
            self.buffers.clear()
            self.images.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def studio(self, width=960, height=720, azimuth=32., elevation=18.):
        require(min(width, height) > 0, 'Invalid studio size')
        a, e = np.radians([azimuth, elevation])
        look = np.array([-np.sin(a)*np.cos(e), -np.sin(e), -np.cos(a)*np.cos(e)])
        right = np.array([np.cos(a), 0., -np.sin(a)])
        R = np.array([right, np.cross(look, right), look])
        f = 1.8*max(width, height)
        # Fit projected vertices with 7% margins. Use one shared camera for comparisons.
        distance = 0.
        for p, *_ in self.buffers:
            x, y, z = (R @ AXES.T @ p[:-1].T) / self.scale
            distance = max(distance, np.max(f/.43*np.maximum(abs(x)/width, abs(y)/height)-z))
        distance += .01*self.span
        t = -R @ (self.center-look*distance)
        return dict(width=width, height=height, K=[[f,0,width/2],[0,f,height/2],[0,0,1]],
                    R=R.tolist(), t=t.tolist())

    def draw(self, camera, samples=4, rays=4, transparent=False):
        require(self.lib is not None, 'Scene already closed')
        w, h = camera['width'], camera['height']
        require(all(type(x) is int and x > 0 for x in (w, h, samples, rays))
                and w*h < 2**29 and max(samples, rays) < 2**31, 'Invalid image or sample count')
        R, t, K = (np.asarray(camera[key], float) for key in ('R', 't', 'K'))
        require(R.shape == K.shape == (3,3) and t.shape == (3,) and np.linalg.det(R) > 0
                and np.allclose(R@R.T, np.eye(3), atol=1.e-5), 'Expected world-to-camera R, t')
        require(K[0,0] > 0 and K[1,1] > 0 and K[0,1] == K[1,0] == 0
                and np.allclose(K[2], [0,0,1]), 'Expected zero-skew pinhole K')
        origin = AXES @ (-R.T @ t-self.center) * self.scale
        cam = np.array([*origin, *(R @ AXES.T).ravel(), K[0,0], K[1,1], K[0,2], K[1,2],
                        camera.get('k1', 0.)], 'f4')
        require(cam.shape == (17,) and np.isfinite(cam).all(), 'Invalid camera')
        rgba = np.empty((h,w,4), dtype='u1')
        self.lib.render(w, h, cam.ctypes.data, rgba.ctypes.data, samples, rays, int(not transparent))
        return Image.fromarray(rgba)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model', type=Path)
    parser.add_argument('--out', type=Path, required=True, help='New PNG')
    parser.add_argument('--embree-root', type=Path, help='Embree 3 prefix (default EMBREE_ROOT or system)')
    parser.add_argument('--camera', type=Path, help='JSON with width, height, K, R, t, optional k1')
    parser.add_argument('--size', type=int, nargs=2, metavar=('WIDTH', 'HEIGHT'), help='Studio only')
    parser.add_argument('--samples', type=int, default=4)
    parser.add_argument('--rays', type=int, default=4)
    parser.add_argument('--transparent', action='store_true', help='Transparent background')
    parser.add_argument('--srgb-factors', action='store_true', help='Legacy sRGB factors such as Marvin')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--clay', action='store_true', help='Opaque neutral geometry check')
    modes.add_argument('--approximate', action='store_true', help='Allow simplified opaque preview')
    args = parser.parse_args()
    if args.camera and args.size:
        parser.error('Camera JSON provides the image size')
    if args.out.suffix.lower() != '.png' or args.out.exists():
        parser.error('Expected a new .png path')
    mode = 'clay' if args.clay else 'approximate' if args.approximate else 'standard'
    with Renderer(args.model, args.embree_root, mode, args.srgb_factors) as renderer:
        camera = json.loads(args.camera.read_text()) if args.camera else renderer.studio(*(args.size or (960,720)))
        result = renderer.draw(camera, args.samples, args.rays, args.transparent)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open('xb') as fp:
            result.save(fp, format='PNG')
        print(json.dumps(dict(backend='Embree 3', mode=mode, omitted=sorted(renderer.omitted),
                              triangles=renderer.triangles, camera=camera, out=str(args.out),
                              srgb_factors=args.srgb_factors, samples=args.samples, rays=args.rays,
                              transparent_background=args.transparent), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'Embree: {error}')

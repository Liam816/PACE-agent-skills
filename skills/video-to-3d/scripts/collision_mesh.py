#!/usr/bin/env python3
"""Export one rigid body or link from a simplified GLB/OBJ as a closed triangle OBJ."""
import argparse
import json
from pathlib import Path

import numpy as np
import trimesh

from glb_check import require, unpack


def load_surface(path, nodes):
    require(path.suffix.lower() in (".glb", ".obj"), "Expected GLB or OBJ")
    if path.suffix.lower() == ".glb":
        gltf, _ = unpack(path.read_bytes())  # Require a static self-contained triangle scene.
        require("EXT_mesh_gpu_instancing" not in gltf.get("extensionsUsed", []),
                "Bake GPU instances to ordinary scene nodes before exporting")
    scene = trimesh.load_scene(path, process=False, skip_materials=True)
    available = list(scene.graph.nodes_geometry)
    names = nodes or available
    require(names and set(names) <= set(available) and len(names) == len(set(names)),
            f"Select distinct geometry nodes from {available}")
    parts = []
    for name in names:
        matrix, key = scene.graph[name]
        src = scene.geometry[key]
        require(isinstance(src, trimesh.Trimesh) and len(src.faces), f"Empty or non-mesh node {name}")
        require(src.faces.min() >= 0 and src.faces.max() < len(src.vertices), "Bad triangle index")
        require(np.isfinite(src.vertices).all() and np.isfinite(matrix).all()
                and np.linalg.det(matrix[:3, :3]) != 0, f"Invalid geometry or transform for {name}")
        part = trimesh.Trimesh(src.vertices.copy(), src.faces.copy(), process=False)
        parts.append(part.apply_transform(matrix))  # Include hierarchy, instances and reflections.
    return trimesh.util.concatenate(parts), names


def convert(args):
    require(args.out.suffix.lower() == ".obj", "Output must be an OBJ")
    scale = 1.0 if args.relative else args.metres_per_unit
    require(np.isfinite(scale) and scale > 0, "Expected a positive finite scale")
    transform = np.eye(4)
    if args.object_from_source:
        transform = np.asarray(json.loads(args.object_from_source.read_text()), dtype=float)
    require(transform.shape == (4, 4) and np.isfinite(transform).all(), "Expected a finite 4x4 matrix")
    r = transform[:3, :3]
    require(np.allclose(transform[3], [0, 0, 0, 1], atol=1e-9, rtol=0)
            and np.allclose(r.T @ r, np.eye(3), atol=1e-6, rtol=0) and np.linalg.det(r) > 0,
            "Expected a rigid 4x4 object-from-source matrix")
    src, nodes = load_surface(args.surface, args.node)
    # Weld only exactly coincident seam positions. No smoothing, filling or hull generation.
    v, idx = np.unique(src.triangles.reshape(-1, 3), axis=0, return_inverse=True)
    v = (v * scale) @ r.T + transform[:3, 3]
    require(np.isfinite(v).all(), "Non-finite output coordinates")
    f = idx.reshape(-1, 3)
    mesh = trimesh.Trimesh(v, f, process=False)
    require((mesh.area_faces > 0).all() and mesh.unique_faces().all(), "Degenerate or duplicate triangle")
    require(mesh.is_watertight and mesh.is_winding_consistent, "Open, non-manifold or inconsistent edges")
    shells = mesh.split(only_watertight=False, repair=False)
    require(len(shells) and all(s.is_volume for s in shells), "Check shell orientation and signed volumes")
    if args.expected_m is not None or args.atol_m is not None:
        require(not args.relative and args.expected_m is not None and args.atol_m is not None
                and np.isfinite(args.atol_m) and args.atol_m >= 0
                and np.isfinite(args.expected_m).all() and min(args.expected_m) > 0,
                "Provide positive metric extents and an absolute tolerance in metres")
        require(np.allclose(mesh.extents, args.expected_m, atol=args.atol_m, rtol=0),
                f"Extent mismatch: measured {mesh.extents} m")
    unit = "relative" if args.relative else "m"
    with args.out.open("x", encoding="ascii") as out:
        out.write(f"# units: {unit}\n")
        np.savetxt(out, v, fmt="v %.17g %.17g %.17g")
        np.savetxt(out, f + 1, fmt="f %d %d %d")
    check = trimesh.load_mesh(args.out, process=False, maintain_order=True)
    require(np.array_equal(check.vertices, v) and np.array_equal(check.faces, f),
            "OBJ readback mismatch, discard this output")
    return dict(source=str(args.surface), nodes=nodes, output=str(args.out), unit=unit,
                metres_per_unit=args.metres_per_unit, object_from_source=transform.tolist(),
                bounds_xyz=check.bounds.tolist(), extents_xyz=check.extents.tolist(),
                expected_m=args.expected_m, atol_m=args.atol_m,
                vertices=len(v), triangles=len(f), closed_shells=len(shells),
                signed_volumes=[float(s.volume) for s in shells], readback_match=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("surface", type=Path)
    p.add_argument("out", type=Path)
    units = p.add_mutually_exclusive_group(required=True)
    units.add_argument("--metres-per-unit", type=float, help="Verified scale, 1 for metric inputs")
    units.add_argument("--relative", action="store_true", help="Unscaled preview only")
    p.add_argument("--node", action="append", help="Geometry node of this link (repeatable, default all)")
    p.add_argument("--object-from-source", type=Path, help="Rigid 4x4 JSON matrix applied after scaling")
    p.add_argument("--expected-m", nargs=3, type=float, metavar=("X", "Y", "Z"))
    p.add_argument("--atol-m", type=float, help="Absolute tolerance for --expected-m")
    args = p.parse_args()
    try:
        print(json.dumps(convert(args), ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()

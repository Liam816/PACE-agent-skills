"""Reopen a static product in Blender, optionally render it and compare a fresh GLB import.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P blender_check.py -- \
    --blend scene.blend --collection Product --glb product.glb --out report.json [--render preview.png]
"""
import argparse
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
import numpy as np


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("blend", "glb", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--render", type=Path, help="New Cycles preview PNG")
    parser.add_argument("--camera", help="Exact camera name (default: scene camera)")
    parser.add_argument("--samples", type=int, default=8)
    parser.add_argument("--percent", type=int, default=25)
    parser.add_argument("--tolerance-m", type=float, default=1e-6)
    parser.add_argument("--strict-parts", action="store_true", help="Require matching part names and bounds")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if not math.isfinite(args.tolerance_m) or args.tolerance_m < 0:
        parser.error("--tolerance-m must be finite and nonnegative")
    if args.samples < 1 or not 1 <= args.percent <= 100:
        parser.error("Use positive samples and 1–100 percent")
    if args.camera and not args.render:
        parser.error("--camera requires --render")
    if args.render and (args.render.suffix.lower() != ".png" or args.render.resolve() == args.out.resolve()):
        parser.error("Use a separate .png path for --render")
    for path in (args.blend, args.glb):
        if not path.is_file():
            parser.error(f"Missing input file: {path}")
    for path in filter(None, (args.out, args.render)):
        if path.exists() or path.is_symlink():
            parser.error(f"Refusing to overwrite {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
    return args


def images():
    result = []
    for image in bpy.data.images:
        if not image.users or image.source not in {"FILE", "MOVIE", "SEQUENCE", "TILED"}:
            continue
        packed = bool(image.packed_files)
        path = None if packed else image.filepath_from_user()
        size = list(image.size)
        missing = min(size) == 0 or (not packed and not Path(path).is_file())
        result.append(dict(name=image.name, size_px=size, packed=packed, external=path,
                           missing_or_unreadable=missing, color_space=image.colorspace_settings.name))
    return result


def inspect(objects):
    scene = bpy.context.scene
    scale = scene.unit_settings.scale_length
    graph = bpy.context.evaluated_depsgraph_get()
    parts = {}
    for obj in objects:
        if obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}:
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            # Work only on the disposable copy, including repairs attempted by validate().
            if not mesh or not mesh.polygons or mesh.validate(clean_customdata=False):
                raise ValueError(f"Empty or invalid mesh: {obj.name}")
            mesh.transform(evaluated.matrix_world)
            vertices = np.empty((len(mesh.vertices), 3), dtype=np.float32)
            mesh.vertices.foreach_get("co", vertices.ravel())
            areas = np.empty(len(mesh.loop_triangles), dtype=np.float32)
            mesh.loop_triangles.foreach_get("area", areas)
            if not np.isfinite(vertices).all() or not np.isfinite(areas).all() or not (areas > 0).any():
                raise ValueError(f"Non-finite or collapsed surface: {obj.name}")
            bounds = np.array([vertices.min(axis=0), vertices.max(axis=0)], dtype=float) * scale
            parts[obj.name] = dict(vertices=len(vertices), triangles=len(areas), bounds_m=bounds.tolist(),
                                   zero_area_triangles=int((areas == 0).sum()),
                                   materials=[s.material.name if s.material else None for s in evaluated.material_slots])
        finally:
            evaluated.to_mesh_clear()
    if not parts:
        raise ValueError("No product meshes found")
    boxes = np.array([part["bounds_m"] for part in parts.values()])
    low, high = boxes[:, 0].min(axis=0), boxes[:, 1].max(axis=0)
    return dict(unit_system=scene.unit_settings.system, scale_length=scale, parts=parts,
                bounds_m=[low.tolist(), high.tolist()], extents_m=(high - low).tolist(), images=images())


def preview(args):
    scene = bpy.context.scene
    camera = scene.objects.get(args.camera) if args.camera else scene.camera
    if not camera or camera.type != "CAMERA":
        raise ValueError(f"Camera unavailable: {args.camera or 'scene camera'}")
    scene.camera = camera
    render = scene.render
    render.engine = "CYCLES"
    scene.cycles.samples = args.samples
    render.resolution_percentage = args.percent
    render.image_settings.file_format = "PNG"
    # Render the camera only. Disable project compositor file outputs and video strips.
    render.use_compositing = render.use_sequencer = render.use_multiview = False
    with TemporaryDirectory(dir=args.render.parent.resolve()) as folder:
        path = Path(folder) / "preview.png"
        render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        args.render.hardlink_to(path)  # Atomic publication without replacing an existing file.
    return dict(path=str(args.render), camera=camera.name, engine=render.engine,
                samples=scene.cycles.samples, percent=render.resolution_percentage)


def compare(native, imported, args):
    def error(a, b):
        return float(np.abs(np.array(a["bounds_m"]) - b["bounds_m"]).max())

    a, b = native["parts"], imported["parts"]
    errors = {name: error(a[name], b[name]) for name in sorted(a.keys() & b.keys())}
    whole = error(native, imported)
    parts_match = a.keys() == b.keys() and all(e <= args.tolerance_m for e in errors.values())
    if not parts_match:
        print("Warning: GLB part names or bounds differ. Check the comparison in the report.")
    return dict(tolerance_m=args.tolerance_m, max_bounds_error_m=whole, part_bounds_error_m=errors,
                missing_parts=sorted(a.keys() - b.keys()), extra_parts=sorted(b.keys() - a.keys()),
                parts_match=parts_match, strict_parts=args.strict_parts,
                passed=whole <= args.tolerance_m and (parts_match or not args.strict_parts))


def main():
    args = arguments()
    report = dict(passed=False, blender=bpy.app.version_string, axes="Blender world XYZ (Z up)",
                  blend=str(args.blend), glb=str(args.glb), collection=args.collection)
    try:
        bpy.ops.wm.open_mainfile(filepath=str(args.blend.resolve(strict=True)), load_ui=False, use_scripts=False)
        root = bpy.context.scene.collection
        collection = next((c for c in [root, *root.children_recursive] if c.name == args.collection), None)
        if not collection:
            raise ValueError(f"Collection not in active scene: {args.collection}")
        report["native"] = inspect(collection.all_objects)
        if args.render:
            report["render"] = preview(args)
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(args.glb.resolve(strict=True)), import_pack_images=False)
        report["imported"] = inspect(bpy.context.scene.objects)
        report["comparison"] = compare(report["native"], report["imported"], args)
        for source in ("native", "imported"):
            missing = [i["name"] for i in report[source]["images"] if i["missing_or_unreadable"]]
            if missing:
                raise ValueError(f"{source} missing or unreadable images: {missing}")
        if not report["comparison"]["passed"]:
            raise ValueError("GLB part names or bounds differ from the native product")
        report["passed"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        with args.out.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)
    print(f"Verified {len(report['native']['parts'])} parts. Report: {args.out}")


if __name__ == "__main__":
    main()

"""Import from a per-object build script running inside Blender. Use metres, Z up."""
from math import cos, dist, isfinite, sin, tau
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


# Fitted world (+Y up, +Z front) to Blender (+Z up, -Y front).
WORLD = Matrix(((1, 0, 0), (0, 0, -1), (0, 1, 0)))


def cv_camera(name, K, R, C, size):
    """Activate a pinhole camera. p = R @ (X - C). Supply rectified, upright intrinsics.

    Coordinates are measured from the top left image corner. Resolution and pixel
    aspect are scene properties, so all cameras in one setup should share them.
    """
    width, height = size
    K, R, C = Matrix(K), Matrix(R), Vector(C)
    fx, fy = K[0][0], K[1][1]
    if (not all(isfinite(v) for row in [*K, *R, C] for v in row)
            or min(width, height, fx, fy) <= 0
            or max(abs(K[0][1]), abs(K[1][0]), dist(K[2], (0, 0, 1))) > 1e-6
            or not R.is_orthogonal or R.determinant() < 0):
        raise ValueError("Expected a zero-skew pinhole K, a proper rotation and a finite camera centre")
    scene = bpy.context.scene
    render = scene.render
    render.resolution_x, render.resolution_y = int(width), int(height)
    render.resolution_percentage = 100
    aspect = fx / fy
    render.pixel_aspect_x = max(1, 1 / aspect)
    render.pixel_aspect_y = max(1, aspect)
    data = bpy.data.cameras.new(name)
    data.sensor_fit = 'HORIZONTAL'
    data.lens = data.sensor_width * fx / width
    data.shift_x = (width / 2 - K[0][2]) / width
    data.shift_y = (K[1][2] - height / 2) * aspect / width
    data.clip_start = 0.001
    camera = bpy.data.objects.new(name, data)
    scene.collection.objects.link(camera)
    camera.matrix_world = (WORLD @ R.transposed() @ Matrix.Diagonal((1, -1, -1))).to_4x4()
    camera.location = WORLD @ C
    scene.camera = camera
    bpy.context.view_layer.update()
    return camera


def lathe(name, profile, collection, *, segments=128, closed=False):
    """Revolve (radius, height) about Blender Z with a UV seam at the back.

    Trace the outside upwards, then the inside downwards. For a closed cross
    section omit the repeated last point. Use positive radii, no poles or caps.
    """
    points = [(float(r), float(z)) for r, z in profile]
    if (segments < 3 or len(points) < (3 if closed else 2)
            or any(r <= 0 or not (isfinite(r) and isfinite(z)) for r, z in points)):
        raise ValueError("Expected a finite profile with positive radii and at least three segments")
    length = [0.0]
    for a, b in zip(points, points[1:] + (points[:1] if closed else [])):
        if a == b:
            raise ValueError("Duplicate profile points create zero-area faces")
        length.append(length[-1] + dist(a, b))
    verts = [(-r * sin(tau * j / segments), r * cos(tau * j / segments), z)
             for r, z in points for j in range(segments)]
    faces, uv = [], []
    for i in range(len(length) - 1):
        row, nxt = i * segments, ((i + 1) % len(points)) * segments
        v0, v1 = length[i] / length[-1], length[i + 1] / length[-1]
        for j in range(segments):
            k = (j + 1) % segments
            faces.append((row + j, row + k, nxt + k, nxt + j))
            u0, u1 = j / segments, (j + 1) / segments
            uv.extend((u0, v0, u1, v0, u1, v1, u0, v1))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    if mesh.validate():
        raise ValueError(f"Invalid surface: {name}")
    mesh.uv_layers.new(name='UVMap').data.foreach_set('uv', uv)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    return obj


def _new_output(path, extension):
    path = Path(path).absolute()
    if path.suffix.lower() != extension or path.exists() or path.is_symlink():
        raise ValueError(f"Expected a new {extension} path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def export_product(collection, path):
    """Export only the product meshes and curves, leaving editable modifiers intact."""
    target = _new_output(path, '.glb')
    if bpy.context.scene.unit_settings.scale_length != 1:
        raise ValueError("Use metres and scene scale 1 for glTF export")
    bpy.context.view_layer.update()
    parts = [obj for obj in collection.all_objects if obj.type in {'MESH', 'CURVE', 'SURFACE', 'FONT'}]
    if not parts or any(not obj.visible_get() or obj.hide_select for obj in parts):
        raise ValueError("Use a nonempty product collection with visible, selectable geometry")
    bpy.ops.object.select_all(action='DESELECT')
    for obj in parts:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    if set(bpy.context.selected_objects) != set(parts):
        raise ValueError("Product selection mismatch")
    result = bpy.ops.export_scene.gltf(
        filepath=target, export_format='GLB', use_selection=True, export_apply=True,
        export_yup=True, export_cameras=False, export_lights=False, export_animations=False)
    if 'FINISHED' not in result:
        raise RuntimeError(f"Could not export {target}")


def save_scene(path):
    """Save the complete editable scene, including its lights and packed resources."""
    target = _new_output(path, '.blend')
    if 'FINISHED' not in bpy.ops.file.pack_all():
        raise RuntimeError("Packing resources failed")
    if 'FINISHED' not in bpy.ops.wm.save_as_mainfile(filepath=target, compress=True):
        raise RuntimeError(f"Could not save {target}")

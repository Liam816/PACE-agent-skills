# blender

用本机 Blender 的 Python API 从测量结果生成可编辑部件、UV 和材质节点，在同一工程布光、架设相机，原生渲染默认使用 Cycles。适合需要调整部件、截面、材质、灯光或机位的重建。方案短名固定为 `blender`。

选用 [Embree](embree.md) 时保留 Blender 原生建模、工程保存、回读和 GLB 核验。用产品 GLB 出图，标注后端。只需 Embree 时省去 Cycles 试片和下方检查命令中的 `--render`，无需重复出图。GLB 不携带整个棚拍工程，涉及透射、复杂节点等效果时按目标复核。

## 分工与输入

- 外部工具可做解码、分割、位姿、[RGB-D 定标](rgbd.md)、轮廓拟合、从建模帧提取纹理、数值验收及拼版。向 Blender 传入尺寸、截面采样、关键点、相机、纹理等。旧网格或扫描可供测量参考，最终几何由 Blender 脚本建立。无需先跑其他方案。报告实际使用的辅助步骤，区分原生建模渲染与全流程只用 Blender。
- 沿用[选帧与标定](input.md)的 `SKILL`、`PY`、`JOB`。为每件物体在作业目录保存独立的建模脚本、参数、纹理及重跑命令。优先用用户指定的 `BLENDER` 或 PATH 中的 `blender`。macOS 也检查 `/Applications/mineApp/Blender.app/Contents/MacOS/Blender` 和 `/Applications/Blender.app/Contents/MacOS/Blender`。以实际可执行文件为准，运行 `"$BLENDER" --version`。若不可用，说明缺少的运行环境，保留已完成的测量与脚本，仅从现有 GLB 渲染时注明模型来源和实际后端。
- 建模帧用于拟合尺寸、截面、转角、分件、遮挡关系和印刷定位。固定几何、相机内参和尺度后，只为留出帧求外参。透明、镜面区域用可靠的不透明表面定标，再以多视角边缘约束外形。几何与相机中心同步换算米，场景单位比例为 1。无绝对依据时明确标记相对尺度。

## 在 Blender 内建模

1. 新建空场景。产品放在独立的 `Product` 集合及子集合中，按可编辑部件命名。分离台面、灯、相机、定位标记和布尔工具。用 `bpy`、`bmesh`、曲线、几何节点或修改器建形。控制尺寸写在脚本参数或自定义属性中，保留需要调整的修改器。
2. 旋转体用实测外壁和内壁截面，异形壳按高度或轴向放样，盒体按面板和折边建形。真实孔洞、管口和厚度用几何表达。检查剖面、法线、退化面、部件相交与接触点。底部和内腔等不可见结构单列推断。检查结果和导出时使用相同的修改器细分级别。
3. 用实拍纹理时按可见性、锐度和入射角融合，去除遮挡与固定高光。检查正反字向、UV 接缝和局部拉伸。用 Principled BSDF 分开控制底色、粗糙度、金属度、透射、折射率和微表面。底色图读 sRGB，粗糙度、法线等数据图用 Non-Color。透明件结合壁厚与折射检查，不把环境倒影画死在底色上。
4. 设置独立的同机位相机和棚拍机位。用面光源或已打包环境光检视高光、开口、接地和印刷。固定曝光及色彩变换，先低采样试片，再按画面噪声调整采样、降噪和透射反弹次数。GPU 可用时先试渲染，必要时用 CPU 跑 Cycles。免渲染或只要几何时按要求省去相应步骤。

## 脚本接入

在作业目录编写 `build.py`。下列是初始化片段，须按物体补齐建模和场景代码。[blender_native.py](../scripts/blender_native.py) 由 Blender 内置 Python 导入。

~~~python
import sys, bpy, bmesh
from pathlib import Path
from mathutils import Vector
sys.dont_write_bytecode = True
skill, job = map(Path, sys.argv[sys.argv.index("--") + 1:])
sys.path.insert(0, str(skill / "scripts"))
from blender_native import WORLD, lathe, cv_camera, export_product, save_scene

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.unit_settings.system = "METRIC"
scene.unit_settings.scale_length = 1.0
scene.render.engine = "CYCLES"
product = bpy.data.collections.new("Product")
scene.collection.children.link(product)
~~~

- `lathe("Shell", profile, product, closed=True)` 返回带 UV 的旋转网格。截面为米制 `(半径, 高度)`，沿外壁向上、内壁向下，闭合时省略重复末点。只接受正半径。`closed` 连接截面首尾，轴心封底、孔与非对称细节另建。U 缝位于背面，V 沿截面弧长，按实际印刷区域重映射。
- `cv_camera(name, K, R, C, (width, height))` 新建并激活相机。输入已去畸变、转正和裁切后的零斜切针孔参数，`p = R (X − C)`。图像坐标从左上角起算，若首像素中心为 (0, 0)，主点各加 0.5。图像旋转时同步更新相机轴与内参。`WORLD @ Vector((x, y, z))` 将 Y 向上、+Z 为正面的拟合坐标变成 Blender 的 `(x, −z, y)`，函数已对相机做此变换。直接按 Blender 轴建模时别再转一次。分辨率和像素宽高比属于场景，切换不同画幅时同步恢复。以已知点投影和实拍轮廓叠图复核。
- 产品集合中仅放可导出的可选实体。将集合实例和几何节点实例实现为实网格，必要时保留单独的可编辑源集合并排除重复渲染。调用 `export_product(product, job / "blender.glb")` 导出产品，灯光、相机、地面留在工程。GLB 不支持的节点先烘焙或提供兼容材质，导出后恢复完整 Cycles 节点。记录折射、程序纹理等差异。
- 需要渲染时设好默认相机。调用 `save_scene(job / "blender.blend")` 打包资源并保存。若用户指定其他格式，按实际交付物调整导出与验收。重跑时用新输出路径。

## 执行与验收

~~~sh
"$BLENDER" -b --factory-startup --disable-autoexec --python-exit-code 1 \
  -P "$JOB/build.py" -- "$SKILL" "$JOB"
"$BLENDER" -b --factory-startup --disable-autoexec --python-exit-code 1 \
  -P "$SKILL/scripts/blender_check.py" -- \
  --blend "$JOB/blender.blend" --collection Product --glb "$JOB/blender.glb" \
  --out "$JOB/check.json" --render "$JOB/preview.png" --samples 8 --percent 25
"$PY" "$SKILL/scripts/glb_check.py" "$JOB/blender.glb"
~~~

[blender_check.py](../scripts/blender_check.py) 重新打开工程，递归检查指定集合的求值网格、材质槽和图像，再在空场景导入 GLB。核对 `passed`、部件差异、退化面和外链图像。缺图、无效网格或总外包偏差超限会失败。默认容差 `1e-6` 米只用于比较导出前后的坐标。需要逐件同名同外包时加 `--strict-parts`。报告是 Blender 世界 XYZ，Z 向上，GLB 工具报告为 Y 向上。

`--camera` 可指定工程内的相机全名，省略时使用活动相机。免渲染时去掉 `--render` 和相机、采样参数。预览仅用于回读检查。正式 Cycles 渲染从已保存工程按目标分辨率用 `bpy.ops.render.render(write_still=True)` 出图。多机位批量渲染时只需打开一次工程。

按[验收与交付](quality.md)复核几何和实物尺寸。默认交付打包好的 .blend、产品 GLB、脚本与重跑输入、尺寸依据及局限。视觉交付另附同机位对照并检查换光表现。可参考[饮料杯工程](cases.md#blender-饮料杯)。

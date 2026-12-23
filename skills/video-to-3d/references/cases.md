# 实测案例与源码索引

有本地 Robotics-Sim 工程时，优先在当前工作区查找下列目录。本机原工程候选根目录为 `~/Documents/ChatGPT/Robotics-Sim`。路径失效时按本技能的通用步骤实施。可在项目副本复用函数，别在样例原目录运行会覆盖结果的脚本。工程中的旧文件名仅用于定位，交付与交流用方案短名。调用旧流程前检查批处理循环、文件名和依赖，剔除已弃用的单帧分支。

## Marvin 双臂机器人

精细建模的[机械建模分支](mechanical.md)。参考根目录的 `01_手机视频到机器人精细建模.md` 和 `dual_arm/`。原片只覆盖约 78°，转盘至顶板 1,200 mm 为假设尺度。历史五个对照机位均有标注参与拟合，只能做内部核查。

- `reconstruct.py` 恢复相机，`measure.py` 三角化标注并优化对称坐标系。重做时更新帧号、特征、姿态与尺度，排除视差不足的点，另留验证机位。
- `chassis.py`、`mast.py`、`arms.py`、`gripper.py` 保存人工调整后的部件参数，`geom.py` 提供几何和材质，`build.py` 装配导出。只重算点云不会更新这些参数。历史 GLB 按部件组和材质合并，细改螺栓等需回源码。
- `render.py` 和 `trace.cpp` 复现原工程出图。历史缓存的气管走线可能早于最终 GLB 版本，比对时用同一版几何重渲染。跨工程选用 Embree 时读[通用后端](embree.md)。`verify.py` 检查导出和特征投影。后续仿真另有 URDF、CAD 和标定资料，吸盘手复用前要重核工具坐标和接触面。

## blender 饮料杯

参考 `misc_desktop_objects/cup_blender/src/`。外部脚本 `calibration.py`、`fit_parts.py` 和 `print_texture.py` 处理 RGB-D 尺度、部件尺寸与纸套实拍纹理。Blender 内的 `build.py` 从截面、曲线与局部开孔建出杯体、杯盖、吸管等，导出产品 GLB，完善折射、微表面、棚灯和相机后保存工程。`render.py` 重新打开工程用 Cycles 渲染，`reopen.py` 和 `check_model.py` 核验导出结果、轮廓与深度。

透明外壳和吸管的深度易失真，此例用纸套定标，以多视角轮廓约束透明部件。分别报告主体高度、带附件总高和最大外径。换物体重测尺寸并重建截面，勿复用此例的坐标偏移、竖屏旋转、帧号和材质参数。可见外形与推断的内部结构分开记录。

## RGB-D 纸箱

工程 `lidar_box_7b9120db66/src/` 中，`align.py` 对齐 SfM 与手机轨迹，`fit.py` 拟合箱面和支撑面，`calibrate.py` 统计分面深度比，`check_pose.py` 和 `check.py` 核验预留机位。复用时按 [RGB-D 定标](rgbd.md) 重新配对时间和确定单位。此例的首个视频包未显示，不能沿用源码里的固定帧偏移、分辨率、尺度或遮罩。外观按所选方案制作。

## 纸箱

以 `carton_twin/scan3108/` 为基准。上级的 `CARTON_ASSET_PIPELINE.md` 可查尺度和仿真约定。换箱时不沿用旧坐标、长边、选帧表或破损遮罩。

| 环节 | 参考实现 | 迁移要点 |
| --- | --- | --- |
| 几何 | `src/extract.py`、`annotations.json`、`src/fit_views.py` | 原片为 1080 × 1920 转正 HLG。修改解码规格、主点、帧号、留出集、焦距初值与长度单位。 |
| 多帧贴图 | `src/fuse.py`、`src/mesh.py` | 更新逐面锚点和四角，重排图集。轻量壳体为 12 个三角形。 |
| 精细建模 | `sfm/reconstruct.py`、`sfm/measure.py`、`src/relief.py`、`src/label.py`、`src/materials.py`、`src/mesh.py` | 更新点云尺度、面板边界、胶带与翘签掩膜。已按米定标的新点云要去掉旧的 0.530 比例修正。 |
| 苹果扫描 | `photogrammetry/README.md`、`photogrammetry/compare/align.py` | 旧准备和重跑脚本绑定帧号及参考场景。新片优先用本技能的 Swift 工具。 |
| 验收 | `src/studio.py`、`src/compare.py`、`src/verify.py` | 重设现场光照、裁切、验收条件与物理参数。 |

样例以包装标称 530 mm 为尺度，拟合约 530 × 345 × 293 mm。顶部和四侧有实拍，底部补色。四个相同机位下，多帧贴图、精细建模、苹果扫描的平均 RGB 误差分别为 19.77、19.45、20.90。苹果扫描捕捉到破角挤压，精细建模在标签和印刷处更清楚。估深扫描及实拍融合尚未在这只纸箱上验证。

## 黑色面霜罐

以 `bottle_twin/` 为基准。原视频为 960 × 544，626 帧，覆盖约 280°。外宽假设为 65 mm。小字、内腔、底部、螺纹和光学参数都有不确定性。

| 环节 | 参考实现 | 迁移要点 |
| --- | --- | --- |
| 多帧贴图 | `src/fit.py`、`src/shape.py`、`src/surface.py`、`src/fuse.py`、`print/fuse_print.py`、`print/reconstruct.py` | 重新定义轮廓搜索区、阈值、初始方位、口沿椭圆、印刷四角和帧号。原例用 31 帧拟合，正背各 45 帧配准。 |
| 精细建模 | `src/paint.py`、`src/model.py`、`src/gltf.py` | 替换截面、口沿、壁厚、螺纹和标签布局。样例套用了特定圆角方罐的结构先验。 |
| 苹果扫描 | `apple/README.md`、`apple/markers.py`、`apple/box.swift`、`apple/capture.swift` | 无定位条的扫描仅覆盖局部。加入外部定位条并在估姿后做三维裁切，83 帧均注册，侧壁仍有缺面。 |
| 估深扫描 | `apple/depth/visual_hull.py`、`apple/depth/volume.cpp`、`apple/cameras.py`、`src/reproject.py` | 临时三维斑点生成器按 `makeplus` 函数查找。重设体素尺度、相机、裁切、位姿参考、可见性和深度单位。96 帧辅助扫描生成闭合外壳，但封住了开口。 |
| 实拍融合 | `src/transfer.py`、`src/fusion.py` | 先恢复供色网格坐标，再用径向求交。正面由 17 个配准机位重新定位，背标独立贴图。重新标定局部变换、去高光阈值及材质槽。 |
| 验收 | `src/fusion_check.py`、`src/detail_check.py`、`src/verify.py` | 按新片重画检查区域，检查相机顺序及几何一致性。 |

精细建模与实拍融合的 107,392 个三角形及其法线、UV、索引一致。原五帧平均误差由 22.53 降到 19.25，另取五帧由 24.11 降到 21.70。实拍融合在十帧中有七帧更低，部分侧面仍是精细建模更接近原片。两组渲染采样设置不同。上述结果仅用于选择起点，不能当作新视频的验收阈值。

# PACE-agent-skills

PACE 团队的 Agent Skill 库。每个 Skill 放在 `skills/` 下的独立目录中，可以单独安装和使用。

## Skills

| Skill | 用途 |
| --- | --- |
| [oss-ssh-upload](skills/oss-ssh-upload/SKILL.md) | 将 SSH 可访问的服务器文件或目录直传到阿里云 OSS，支持分片续传和 CRC64 校验。 |
| [video-to-3d](skills/video-to-3d/SKILL.md) | 从环拍视频、转台视频或 RGB-D 录制目录重建日常物品、机器人和机械装配体的静态模型。支持用实测深度恢复真实尺寸，导出带贴图的 GLB、可编辑的 Blender 工程或碰撞网格，并按需制作同机位对照和展示视频。 |

## 安装单个 Skill

在仓库根目录执行以下命令。将 `skill` 设为上表中要安装的目录名。

```bash
skill=video-to-3d
mkdir -p "$HOME/.agents/skills"
ln -s "$(pwd)/skills/$skill" "$HOME/.agents/skills/"
```

新开 Codex 会话后，用 `$video-to-3d` 或 `$oss-ssh-upload` 调用已安装的 Skill。

## 使用说明

### video-to-3d

提供一段从多个角度拍摄同一件实物的视频，或包含彩色视频和深度数据的 RGB-D 录制目录。

技能会检查视频轨道和配套文件中的 LiDAR 等实测深度。确认单位、时间同步和空间配准后，六种建模方案都能用多帧深度恢复真实尺寸，无需额外参照物。若深度不可用，可提供一条实测边长或直径来定标。没有可靠尺度依据时，模型只保留相对比例。

> 用 `$video-to-3d` 对 `recording/` 里的纸箱做精细建模。用实测深度定标，按长、深、高报告毫米尺寸，并用预留帧核验。

[RGB-D 定标指南](skills/video-to-3d/references/rgbd.md) 介绍了支持的录制格式和核验方法。选帧时发现候选深度数据后，[配对工具](skills/video-to-3d/scripts/rgbd_input.py) 会生成 `rgbd.json`。`paired` 仅表示时间配对成功。确认空间配准和深度单位后，再用 [depth_scale.py](skills/video-to-3d/scripts/depth_scale.py) 计算米制比例。

> 用 `$video-to-3d` 对 `box.mov` 做精细建模。纸箱长边实测 530 mm。导出带贴图的 GLB，预留 5 帧做同机位对照，并标出没拍到的区域。

可以让 Agent 根据素材选方案，也可以直接指定以下六种方案之一。指定“全部方案”时会包含 `blender`，指定“原来五种”时只运行前五种。

| 方案 | 适用场景 |
| --- | --- |
| [多帧贴图](skills/video-to-3d/references/modeling.md#多帧贴图) | 将多帧实拍融合到简化网格上，适合批量处理和轻量仿真。 |
| [精细建模](skills/video-to-3d/references/modeling.md#精细建模) | 适合近看开口、螺纹和翘起的标签，也可用[机械建模](skills/video-to-3d/references/mechanical.md)分支按轴线和安装面装配零件。 |
| [苹果扫描](skills/video-to-3d/references/scanning.md#苹果扫描) | 用 Apple Object Capture 自动重建不规则外形。 |
| [估深扫描](skills/video-to-3d/references/scanning.md#估深扫描) | 反光或弱纹理导致扫描缺面时，用多视角轮廓估计深度，辅助扫描。 |
| [实拍融合](skills/video-to-3d/references/fusion.md) | 把实拍纹理转移到精细网格上，兼顾瓶罐开口、真实色泽和标签印刷。 |
| [blender](skills/video-to-3d/references/blender.md) | 在 Blender 中用 Python 创建可编辑部件和材质，默认用 Cycles 渲染。适合后续调整几何、材质或机位。 |

> 用 `$video-to-3d` 的 `blender` 方案重建 `cup.mov` 里的饮料杯。杯体、杯盖和吸管分别建模，交付可编辑的 `.blend`、产品 GLB、建模脚本和同机位对照图。

`blender` 方案需要本机安装 Blender。[建模工具](skills/video-to-3d/scripts/blender_native.py) 提供旋转体建模、相机设置和导出功能。[验收工具](skills/video-to-3d/scripts/blender_check.py) 会重新打开工程并导入 GLB，核对部件、外包尺寸和贴图。如果只需渲染或转换已有模型，可直接提供模型文件。

[选帧](skills/video-to-3d/references/input.md) 需要 FFmpeg、ffprobe、NumPy 和 OpenCV。[检查 GLB](skills/video-to-3d/references/quality.md) 还需 Pillow 和 trimesh。运行 Apple Object Capture 需要支持 RealityKit 摄影测量的 Mac 和 Swift 编译器。

如果只需要几何形状或碰撞网格，可以明确要求省去贴图和渲染。

#### 机械建模与渲染

重建机器人、夹具或工具时，可以点名“机械建模”。它属于精细建模，按一个指定姿态装配零件并保留可编辑参数。用于可动仿真前，还需核对关节、限位、惯量和碰撞体。详见 [Marvin 双臂机器人案例](skills/video-to-3d/references/cases.md#marvin-双臂机器人)。

> 用 `$video-to-3d` 对 `robot.mov` 做机械建模，保留各连杆和夹爪的参数。用 Embree 渲染白模，与预留帧对照轮廓和轴心位置。

六种重建方案都可以选用 [Embree CPU 渲染后端](skills/video-to-3d/references/embree.md)，默认关闭。它读取导出的静态 GLB，适合检查不透明部件的装配、轮廓和多机位预览。启用时需要 NumPy、Pillow、trimesh、C++17 编译器和 Embree 3 的头文件及动态库。需要保留折射、透射或复杂材质节点时，优先使用 Cycles 等支持这些效果的渲染器。

#### 可选的展示视频

需要旋转演示或动态对比时，请在请求中说明。可以复用已有模型和原片机位，也可以把多个物体分组排版。每组的实拍画面和模型视图共用时间与姿态。原片与全部六种方案同屏对照时，每件物体有七个视图。普通重建和静态对照默认不生成视频。

> 用 `$video-to-3d` 把这 12 个纸箱的重建结果做成一段 4K 视频。按 2 列 × 6 行同屏展示，每箱从左到右依次放原片、精细建模、苹果扫描和碰撞网格。

[showcase.py](skills/video-to-3d/scripts/showcase.py) 的命令行只输出 JSON 布局。项目提供各视图画面后，可调用 `write_movie` 合成无声 MP4。编码需要 NumPy、Pillow 和支持 libx264 的 FFmpeg，使用 `camera_track` 插值机位还需要 SciPy。详见[展示视频指南](skills/video-to-3d/references/showcase.md)。

### oss-ssh-upload

可以在仓库根目录用 Python 查看脚本参数。

```bash
python3 skills/oss-ssh-upload/scripts/upload.py --help
```

运行上传时，请使用自己的 SSH 访问权限和 `ossutil` 配置。源服务器需有 Python 3.9+，并能通过 HTTPS 访问目标 OSS。

## 添加 Skill

1. 新建 `skills/<skill-name>/SKILL.md`，在 YAML front matter 中填写 `name` 和 `description`，并让 `name` 与目录名一致。
2. 将 Skill 使用的脚本或参考文件放进同一目录，在 `SKILL.md` 中使用相对路径引用。
3. 在上面的表格添加 Skill 条目。SSH 私钥、OSS 配置和上传状态文件应留在各自本机。

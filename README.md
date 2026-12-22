# PACE-agent-skills

PACE 团队的 Agent Skill 库。每个 Skill 放在 `skills/` 下的独立目录中，可以单独安装和使用。

## Skills

| Skill | 用途 |
| --- | --- |
| [oss-ssh-upload](skills/oss-ssh-upload/SKILL.md) | 将 SSH 可访问的服务器文件或目录直传到阿里云 OSS，支持分片续传和 CRC64 校验。 |
| [video-to-3d](skills/video-to-3d/SKILL.md) | 从环拍或转台视频重建纸箱、瓶罐等单件实物，导出带实拍纹理的 GLB 模型，并与原片做同机位对照。 |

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

提供一段从多个角度拍摄同一件实物的视频。如果需要模型还原实际尺寸，请一并提供至少一条实测边长或直径。

> 用 $video-to-3d 对 `box.mov` 做精细建模。纸箱长边实测 530 mm。导出带贴图的 GLB，预留 5 帧做同机位对照，并标出没拍到的区域。

可以让 Agent 根据素材选方案，也可以直接指定以下五种方案之一。

| 方案 | 适用场景 |
| --- | --- |
| [多帧贴图](skills/video-to-3d/references/modeling.md#多帧贴图) | 将多帧实拍融合到简化网格上，适合批量处理和轻量仿真。 |
| [精细建模](skills/video-to-3d/references/modeling.md#精细建模) | 需要近看开口、螺纹、翘起的标签等细节，或在不同光照下渲染。 |
| [苹果扫描](skills/video-to-3d/references/scanning.md#苹果扫描) | 用 Apple Object Capture 自动重建不规则外形。 |
| [估深扫描](skills/video-to-3d/references/scanning.md#估深扫描) | 反光或弱纹理导致扫描缺面时，用多视角轮廓估计深度，辅助扫描。 |
| [实拍融合](skills/video-to-3d/references/fusion.md) | 把实拍纹理转移到精细网格上，兼顾瓶罐开口、真实色泽和标签印刷。 |

[选帧](skills/video-to-3d/references/input.md)需要 FFmpeg、ffprobe、NumPy 和 OpenCV。[检查 GLB](skills/video-to-3d/references/quality.md) 还需 Pillow 和 trimesh。运行 Apple Object Capture 需要支持 RealityKit 摄影测量的 Mac 和 Swift 编译器。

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

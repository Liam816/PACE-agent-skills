# PACE-agent-skills

PACE 团队的 Agent Skill 库。每个 Skill 放在 `skills/` 下的独立目录中，可以单独安装和使用。

## Skills

| Skill | 用途 |
| --- | --- |
| [oss-ssh-upload](skills/oss-ssh-upload/SKILL.md) | 将 SSH 可访问的服务器文件或目录直传到阿里云 OSS，支持分片续传和 CRC64 校验。 |

## 安装单个 Skill

在仓库根目录执行以下命令，将 `oss-ssh-upload` 链接到本机共享 Skill 目录。

```bash
mkdir -p "$HOME/.agents/skills"
ln -s "$(pwd)/skills/oss-ssh-upload" "$HOME/.agents/skills/"
```

新开 Codex 会话后，使用 `$oss-ssh-upload` 调用。也可以在仓库根目录用 Python 查看脚本参数。

```bash
python3 skills/oss-ssh-upload/scripts/upload.py --help
```

运行上传时，请使用自己的 SSH 访问权限和 `ossutil` 配置。源服务器需有 Python 3.9+，并能通过 HTTPS 访问目标 OSS。

## 添加 Skill

1. 新建 `skills/<skill-name>/SKILL.md`，在 YAML front matter 中填写 `name` 和 `description`，并让 `name` 与目录名一致。
2. 将 Skill 使用的脚本或参考文件放进同一目录，在 `SKILL.md` 中使用相对路径引用。
3. 在上面的表格添加 Skill 条目。SSH 私钥、OSS 配置和上传状态文件应留在各自本机。

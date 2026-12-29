# Personal Aesthetic AI

[English](README.en.md) · [Agent 接入说明](AGENTS.md) · [版本记录](CHANGELOG.md)

让 AI 助手从你收藏的图片、写过的备注和做过的项目中找参考，和你一起选片、策划拍摄、比较修改前后的效果。

比如，你记得有张图拍在车站，收藏时写的是「像是刚刚错过」。助手可以分别按场景和你的原话找图。你指着第二张说「只借这个回头的动作」，它可以回到同一张图，读完整备注，把这个动作放到明天的拍摄条件里再想一遍。

## 把仓库链接发给你的助手

```text
https://github.com/refelo/personal-aesthetic-ai
看看这个项目对我现在的工作有什么用。先用我给的图试一次，需要额外工具时再告诉我。
```

想在项目里长期使用，可以直接说：

```text
请读 https://github.com/refelo/personal-aesthetic-ai 的 README 和 AGENTS.md。
只在当前项目安装主 Skill，检查能否加载。需要从图库找图时再接工具。
```

**只装主 Skill 就能用自己的图片练习，不会自动接入图库。** 在网页聊天里，可以直接把 [Skill 的正文](skills/personal-aesthetic-ai/SKILL.md) 和图片发给能看图的模型。要找电脑里的旧图，再让有本机权限的助手接入检索工具。

## 仓库里有什么

**Skills** 是给助手的工作方法。每个文件都能单独用，不依赖 Python 或图库软件。

| Skill | 适合做什么 |
| --- | --- |
| [Personal Aesthetic AI](skills/personal-aesthetic-ai/SKILL.md) | 找出参考里值得借的细节，比较方案，按你的反馈修改 |
| [筛选参考图](skills/reference-selection/SKILL.md) | 按用途找图，保留值得比较但这次不用的选择 |
| [拍摄策划](skills/shoot-planning/SKILL.md) | 把参考变成站位、机位、快门时机和备选拍法 |
| [选片与复盘](skills/photo-review/SKILL.md) | 比较照片和修图版本，把确认过的经验留给下一次 |

**本地工具** 可按需要单独接入。基础检索只用 Python 3.11+ 标准库。

| 功能 | 支持范围 |
| --- | --- |
| [找回收藏](docs/sources.md) | 普通目录按文件名、相对路径和项目备注找图；Eagle 和 Billfish 还能查图库标签和备注。Billfish 为实验性只读适配，使用关闭客户端后复制的本地库 |
| [按画面找图](docs/similarity.md) | 离线配色与构图相似度、本机 CLIP 或 Chinese CLIP 图文检索、可选的 Voyage 在线向量 |
| [预览与图册](docs/gallery.md) | 编号联系表、按 ID 核对原图、可带到现场的离线图册 |
| [图片备注](docs/notes.md) | 分开保存你的原话与助手的观察。Eagle 可经单独确认追加备注 |
| [项目经验](docs/knowledge.md) | 检索方法卡、获准的 Markdown 文档和明确保存的选图反馈 |
| [视频笔记](docs/moments.md) | 按作品、批注和时间码查找，支持普通录屏笔记、部分 Hex 圈画和可选取帧 |
| [Lightroom 对照](docs/lightroom.md) | 读取 JPEG 或 XMP 的调整参数，并排对比两份导出 |

## 安装与数据

- [项目安装器](docs/install.md)可把 Skill 放入 OpenCode、Codex 或 Claude Code 项目。OpenCode 与 Codex 已通过[客户端发现测试](https://github.com/refelo/personal-aesthetic-ai/actions/runs/52493445555)。本地工具可直接用命令行，也可以接入 [MCP 服务](docs/commands.md)。
- 默认不扫描图库、不发图片、不购买服务。登记来源、共享预览、付费调用和写回各自授权。项目数据保存在 `.personal-aesthetic-ai/`。如果助手运行在云端，它收到的内容仍可能离开本机。
- 附带五张原创示例卡。收藏、个人笔记和反馈由你自己提供。星级的含义和哪些结论值得长期保留，也由你决定。

[实际用法](docs/methods.md) · [项目提醒](examples/reminder.md) · [交接示例](examples/brief.md) · [开发与测试](CONTRIBUTING.md) · [下载](https://github.com/refelo/personal-aesthetic-ai/releases)

代码、Skills 和原创文档采用 [MIT](LICENSE)，示例知识卡采用 [CC BY 4.0](NOTICE.md)。

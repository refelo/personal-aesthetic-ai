# 项目安装、更新和卸载

先确认用户指定的**创作项目**和客户端。首次问：「要启用可选作者观点吗？」仓库只附原创方法卡，观点由使用者另行提供。没答复就保持关闭，升级时沿用已有选择。

## 只装主 Skill，无需 Python

1. 从[正式版](https://github.com/refelo/personal-aesthetic-ai/releases/latest)下载 `personal-aesthetic-ai.skill` 和同版 `SHA256SUMS`。核对仓库、版本和文件名，计算 `.skill` 的 SHA-256，与校验表对应行逐字比较。不匹配就停止。
2. `.skill` 是 ZIP。只接受其中唯一的普通文件 `personal-aesthetic-ai/SKILL.md`。使用系统解压库或将副本改名为 `.zip`，在项目外核对原文第一行 `---`、文件头 `name: personal-aesthetic-ai` 和中文描述。
3. 只在指定项目新建缺少的目录和下面的一份文件。跳过符号链接、目录联接和其他重解析点。检查其他客户端目录，遇到同名 Skill 或手改内容先保留，别覆盖。

| 客户端 | 项目内最终路径 |
| --- | --- |
| OpenCode、Codex 或两端共用 | `.agents/skills/personal-aesthetic-ai/SKILL.md` |
| Claude Code | `.claude/skills/personal-aesthetic-ai/SKILL.md` |

4. 回读副本，与包内文件逐字节比较。重新打开项目，验证客户端能否发现对应名称。没有客户端时只报告已复制和校验。到此即完成，不需要再跑安装器。

手动副本不登记图库、不启用作者观点、不创建安装记录。更新或移除前先比对原版，保留手改。要切换到受管安装，先确认如何保留或移走手动副本。

## 使用项目安装器

需要受管升级、按记录卸载、保存观点选择或安装本地程序时使用。未答复观点选择时省略 `--opinions`，首次记录为 `unanswered`。明确同意加 `--opinions enable`，拒绝加 `--opinions disable`。这个选择不下载任何内容。

在已核对来源的 [Personal Aesthetic AI](https://github.com/refelo/personal-aesthetic-ai) 本地副本中，使用 Python 3.11+。把 `PATH` 换成已存在的项目绝对路径，`codex` 换成用户的客户端。不要把图库、主目录或安装包本身当项目。不要直接运行远端脚本。

```sh
python -I -B install.py --project "PATH" --client codex
python -I -B install.py --project "PATH" --client codex --apply
python -I -B install.py --project "PATH" --client codex --status
```

先运行第一行，核对项目路径、目标文件和观点选择。用户已明确授权这些改动就继续执行第二行；范围不清时才询问。第三行只读检查项目内全部受管文件。再到客户端确认能否发现和加载 Skill，分开报告文件校验和实际加载结果。

| `--client` | 项目内目录 |
| --- | --- |
| `opencode` | `.opencode/skills/` |
| `codex` 或 `shared` | `.agents/skills/`，共用一份 |
| `claude` | `.claude/skills/` |

默认只复制 `personal-aesthetic-ai/SKILL.md`。指定 `--skill` 后只处理点名的项，例如 `--skill personal-aesthetic-ai --skill photo-review`。其他客户端目录已有同名 Skill 时先停下，让用户决定保留哪份。

**客户端实测**：[Linux 隔离测试](https://github.com/refelo/personal-aesthetic-ai/actions/runs/52498072303)里，OpenCode 2.6.7 分别从 `.opencode/skills/` 和 `.agents/skills/` 发现四份 Skill，Codex 0.180.0 从受信项目的 `.agents/skills/` 发现四份。两个客户端均完成 MCP 初始化并拿到六个默认工具。这里测试了名称、描述和工具发现，未发送模型对话。Claude Code 仅验证了项目文件和配置。

也可在已获准联网的 OpenCode V2 项目中使用 [HTTP Skill 目录](https://opencode.ai/docs/skills)。先核对版本和 [index.json](../skills/index.json)，把 `https://raw.githubusercontent.com/refelo/personal-aesthetic-ai/v0.1.0/skills/` 追加到项目配置的 `skills` 数组。这会提供四个 Skill。需要固定内容时，用核过的完整提交号替换版本标签。不要和本地同名副本重复安装。移除时只撤下该项。

## 可选本地工具

用户明确需要项目内工具时，在预览和应用命令中都加 `--tools`。需要带 `RELEASE_MANIFEST.json` 的发布包。安装器按清单核对 SHA-256，把 `run.py`、`personal_aesthetic_ai/` 程序包、`LICENSE` 和 `NOTICE.md` 放入项目的 `.personal-aesthetic-ai/runtime/`。清单用于核对文件内容，下载来源仍需单独确认。

在创作项目根目录检查入口：

```sh
python -I -B .personal-aesthetic-ai/runtime/run.py --project . --help
```

工具使用本机 Python。已单独安装 CLI 时可跳过 `--tools`。安装器不联网、不调用 pip 或 npm，不改 MCP、全局设置或 `config.json`。接入图库和预览图片需要另行授权。

## MCP 连接与断开

需要 MCP 时，按[命令行与 MCP](commands.md)预览并连接。生成的启动参数以 `--project "PATH" serve --bound` 结尾，沿用客户端提供的工作目录。请从指定项目启动客户端，核对 `library_status` 的项目路径。不要将含本机绝对路径的配置提交或复制到另一项目，也不要设置 `cwd` 强行指向旧项目。旧版受管启动命令缺少 `--bound` 时，先断开再重新连接。

卸载工具前，逐个断开使用它的客户端。在创作项目根目录执行下例；把 `codex` 换成对应的 `opencode`、`codex` 或 `claude`。`shared` 只用于安装 Skill。若使用源码或独立 CLI，改用相应入口，仍须明确指定该项目。

```sh
python -I -B .personal-aesthetic-ai/runtime/run.py --project . connect --client codex --remove
python -I -B .personal-aesthetic-ai/runtime/run.py --project . connect --client codex --remove --apply
```

先核对第一行返回的 `target` 和 `action`，确认后再执行第二行。断开后请在客户端停止或重新加载服务。

- `remove`：移除本项目自动创建且未手改的配置和对应连接记录。
- `cleanup_receipt`：配置文件已不存在，只删除 `receipt` 指向的本项目连接记录。之后可重新连接。
- `unmanaged`：没有本项目的管理记录，文件保持原状。手动接入的服务须自行核对并撤下对应项。
- 配置已手改、记录异常或项目不符时会停止。请保留原文件，核实服务项及项目归属，避免删除其他配置。

## 更新、卸载与冲突

**卸载保留项目资料及来源授权。** 用户要一起撤销图库访问时，在卸载程序之前用 `status` 查看已登记的来源，逐个核对。下面的 `refs` 替换为实际名称，`codex` 换成原客户端：

```sh
python -I -B run.py --project "PATH" source preview refs off
python -I -B run.py --project "PATH" source remove refs
python -I -B run.py --project "PATH" status
```

断开来源不删除图库、已有导出、备注或向量。另行登记的[文档](knowledge.md)使用 `record unlink "DOCUMENT_ID"` 断开；要保留文字并撤销某条[视频笔记](moments.md)的取帧授权，先预览 `moment unbind "MOMENT_ID"`，再按授权加 `--apply`。完成所需撤权及 MCP 断开后，再预览和执行卸载：

```sh
python -I -B install.py --project "PATH" --client codex --uninstall
python -I -B install.py --project "PATH" --client codex --uninstall --apply
python -I -B install.py --project "PATH" --client codex --status
```

- `--opinions` 只用于安装或更新，不要带入 `--status` 和 `--uninstall`。也要移除受管程序时，在两行 `--uninstall` 命令上都加 `--tools`。安装过多份 Skill 时用 `--skill` 逐项点名。
- 更新时从新版副本重新预览，沿用原客户端和选项。省略 `--opinions` 保留原选择；要改选择，显式指定新值。
- 仅删除记录中选定且未手改的文件。工具由首次安装它的客户端管理。项目仍有受管 MCP 连接记录时会先提示断开；只卸载 Skill 不受影响。保留用户文件、空目录、`.personal-aesthetic-ai/install.json` 中的选择及 `.gitignore`。
- 首次安装会在 `.personal-aesthetic-ai/` 新建内容为 `*` 的 `.gitignore`。已有规则会保留；若无法确认能排除私有文件，先停下。已被 Git 跟踪的文件需另行检查。
- 遇到手工资源、修改冲突、项目搬迁、链接或重解析点，不要强制覆盖。请核对实体路径和备份。不要同时运行多个安装器。写入失败或按 Ctrl+C 时会尝试回滚；断电或强制结束后，先用 `--status` 和原命令预览核对残留文件，保留未登记的内容。

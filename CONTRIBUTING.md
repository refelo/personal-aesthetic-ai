# 开发和验证

建议使用 Python 3.11 或更新的独立环境。基础命令只依赖标准库；运行完整测试需要 MCP SDK、Pillow。以下命令在仓库根目录执行，第一行需要访问软件源或本机缓存。

```sh
python -m pip install ".[mcp]" ruff
python -I -B tools/verify.py --tracked
python -m ruff check .
python -B -m unittest discover -s tests -t .
```

下载 ZIP 时没有 Git 索引，校验时省略 `--tracked`。`tools/verify.py` 检查已登记文件、仓内链接、版本和 `skills/index.json`，只能证明内容一致。安装前仍要确认下载来源和版本。

另有手动触发的 [Client discovery](.github/workflows/clients.yml) 工作流。构建阶段下载并核对指定版本的 Linux 客户端。在没有外网和宿主目录挂载的临时容器里，分别安装四个 Skill，检查 Codex 与 OpenCode 能否发现它们、完成 MCP 握手并取到默认工具清单。Codex 使用受信任的空白项目和临时线程。OpenCode 还会从容器内的回环地址取一次 HTTP Skill 目录。全程不发送模型提示。通过此项也不能替代实际对话和图片展示验收。

## 修改方式

1. 用临时目录、合成图片、临时 SQLite 和模拟响应复现问题，禁止测试访问真实用户图库和付费服务。不要提交本机路径、个人偏好、运行记录、实际图片或模型权重。
2. 优先补行为测试。手改冲突、重命名、换图、删除、撤销预览和离线状态都要考虑。检索结果、图片字节、客户端是否显示图片分别验证。
3. `personal_aesthetic_ai/sources.py` 只读取经授权的资料。`catalog.py` 统一图片身份；`search.py` 与 `index.py` 负责检索，CLI、MCP 共用这些实现。新来源必须能在用户继续指图时核对同一张图片。
4. 只改了现有文件时用 `python -I -B tools/verify.py --refresh` 更新元数据。增删文件先人工审查，再在 `RELEASE_MANIFEST.json` 的 `files` 中增删相对路径（新值先填空字符串）。工具不会自动收入新文件。暂存本次改动后重跑 `--tracked`。

## 报告问题

提供操作系统、Python 与客户端版本、最小步骤、期望和实际结果。附图、错误消息和路径先脱敏。不要上传图库数据库、配置文件或密钥。涉及私有数据泄露或安全问题时，避免在公开 issue 中附上敏感细节。

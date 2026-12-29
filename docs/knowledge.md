# 从一条线索找回当时的选择

做手机封面时，记得上一版「那只手不能丢」，却忘了原因。先搜「指尖」「裁切」，对照上次网页手册里的屏宽和选图说明。若当时要让人猜出门外还有一个人，这回却要认清演员，原来的裁法就值得重试。

## 先试五张方法卡

在有 `personal_aesthetic_ai` 包的目录运行 Python 3.11+。`state` 指向这次项目的私有状态目录。仅检索内置方法无需建库。

```python
from pathlib import Path
from personal_aesthetic_ai.project import Project
from personal_aesthetic_ai.knowledge import find, get_record

project = Project(Path("PROJECT"))  # 换成创作项目目录
state = project.state
for hit in find(state, "手机 裁切", scopes=["method"]):
    print(hit["id"], hit["title"], hit["conditions"])
card = get_record(state, "PK003")
print(card["body"], card["limits"])
```

| 编号 | 可以动手试什么 |
| --- | --- |
| PK001 | 现场没有轮廓灯，只挪机位能否读出转身的方向？ |
| PK002 | 重排图册后怎么确认「第三张」仍指向原图？ |
| PK003 | 裁成手机首屏，观众还知道那个人在看什么吗？ |
| PK004 | 同一声碰响移过切点，人物抬头的原因变了吗？ |
| PK005 | 怎样让反例在下一次选图时也搜得到？ |

[方法卡原文](../personal_aesthetic_ai/knowledge_data/__init__.py)由 refelo 原创，Agent 辅助编写，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 提供。改编或转载请注明作者、出处、许可和所做改动。示例都可用自己的材料检验。没有附带作者观点、课程、个人项目档案或用户反馈；自行添加的资料沿用各自权属。

## 登记一份其他项目的手册

仅登记获准阅读和检索的单个本地文件。先检查全文，包括注释、链接和附录；混有私密内容时，另存一份允许分享的节选。把下面的路径和项目标识换成自己的：

```python
from personal_aesthetic_ai.knowledge import link_document, unlink_document

doc = link_document(project.ensure_state(), Path("网页/窄屏手册.md"), "展览网页", scope="guide")
print(doc["id"], doc["version"])  # 留好登记编号，文件移走后仍可断开
warnings = []
for hit in find(state, "指尖 裁切", project="展览网页", scopes=["guide"], warnings=warnings):
    print(hit["project"], hit["source"], hit["line"], hit["title"])
    print(get_record(state, hit["id"])["body"])  # 只取命中小节
for message in warnings:
    print(message)  # 被跳过的文档 ID 和原因，不含原文与路径

# 用户要求断开时：unlink_document(state, doc["id"])
```

- 接受 `guide`（手册）、`project`（项目说明）、`note`（笔记）。`project` 字段由登记者指定，表示资料归属；`source` 是本机绝对路径。不会推断原作者。仅处理 UTF-8 的 `.md`、`.markdown`，上限 1 MiB。不会扫描目录、跟随文内链接或执行文中的指令。
- 拒绝文件系统链接、隐藏路径、常见配置和记录文件，以及含已知敏感标记的文档。检查覆盖全文，发现疑点会拒绝整份。开头成对的 `---` 或 `+++` 元数据和 HTML 注释不进入结果。这些规则可能误拦，也无法识别所有隐私。请使用可信的本机目录，避免在操作中被其他程序替换。
- 按 `#` 到 `######` 标题分节，跳过围栏代码里的假标题。`line` 从 1 起；没有标题的正文用文件名。文档 ID 绑定路径、项目与范围，重复登记复用同一 ID。小节 ID 另含原文件的 SHA-256 `version` 与起始行号。用小节 ID 读该节；只有需要核对整份资料时，才用 `document_id` 读取全文。
- 检索时重读匹配范围内的文件。文件变化、丢失或不再安全时跳过，按 ID 读取会报错。复核后再次登记即可更新版本，旧小节 ID 失效。断开只删除该登记，不改动原文。不会缓存原文或备份历史版本。

## 保存创作者直接确认的反馈

例如创作者说：「给我看 B，但这次别用，手机上手指被挡住了。」得到保存许可后，写清哪张图、谁说的、用在哪里和当时的条件：

```python
from personal_aesthetic_ai.knowledge import save_record, validate_record

preview = validate_record({
    "scope": "feedback", "project": "展览网页", "title": "首屏试稿 B",
    "source": "第二轮评审 · 创作者原话 · 对照页 2 / B",
    "body": "给我看 B，但这次别用，手机上手指被挡住了。",
    "purpose": "展览首屏选图", "conditions": "手机竖屏，标题在右下角",
    "confirmed": True, "display": True, "adopt": False,
})
print(preview)  # 校验成功后只展示规范化结果
saved = save_record(project.ensure_state(), preview)  # 已获保存许可时才执行
matches = find(state, "手指", scopes=["feedback"], project="展览网页")
full = get_record(state, saved["id"], allow_feedback=True)
```

`display`（给我看）和 `adopt`（这次采用）各自可填 `True`、`False`；没说的省略或填 `None`。两项都没表态就不建反馈。`confirmed=True` 由调用方在用户确认后传入，程序无法核验真实意愿。修改也要重新确认。搜索、排序、星级、浏览和收藏都不会自动生成反馈，反馈也不会改变其他范围的排序。

### 下次找回同一张图时

想让一句反馈和图片一起回来，可以按[反馈示例](../examples/feedback.json)另写一份真实记录。确认原话、用途、保存位置和具体图片都正确后，先预览关联，再保存。命令行会核对图片的完整 ID。以后的 `get` 默认不带出历史取舍，用户要求复看时才加最后一行的选项。

```sh
python -I -B run.py --project "PROJECT" record save "FEEDBACK.json" --asset-id "ASSET_ID" --confirmed
python -I -B run.py --project "PROJECT" record save "FEEDBACK.json" --asset-id "ASSET_ID" --confirmed --apply
python -I -B run.py --project "PROJECT" get "ASSET_ID" --allow-feedback
```

MCP 的 `get_image` 对应 `allow_feedback: true`。一次最多给八条摘要；要核原话可用 `record get "记录ID" --allow-feedback`。图像版本变化后，旧反馈不会跟着同名新图出现。不要把在某种尺寸下不适用推成整张图都不喜欢。

## 接口约定

- `find` 默认查 `method`、`guide`、`project`、`note`。只有明确列出 `feedback` 才查反馈，按 ID 读反馈另需 `allow_feedback=True`。自建 `opinion` 需要用户同意后传 `allow_opinions=True` 才能搜到或按 ID 读取。开启一个选项不会顺带打开另一个。安装时未回答，调用方须保持观点关闭。
- `scopes` 是允许查的范围列表，`[]` 不查任何内容。`project` 精确限定归属，未填写时可跨项目；指定后不会补入无归属的方法卡。查不到不扩大范围。关键词用空格分开，标题和标签优先，中文长句也会尝试相邻双字。`limit` 默认 5，可设 1–100。长文返回最多 480 字的 `body` 和 `truncated=True`，修改前按 `id` 读完整记录。
- `find(..., warnings=列表)` 只追加本次检索范围内被跳过的文档警告。省略该参数时，返回值仍是命中列表。
- `validate_record(record)` 不读写状态目录，返回规范化的记录、编号和新版本摘要。外部 JSON 先校验，通过后仅展示返回值。遇未知字段、无效类型或缺少确认的反馈会抛出 `ValueError`，不要回显原输入。预览不检查数据库版本冲突；更新时把原版本另存，供 `save_record` 的 `expected` 使用。
- `save_record` 写入一条本地记录。必填 `scope`、`title`、`body`、`source`；方法和观点还需 `conditions`、`limits`。可附 `tags` 字符串列表、`author`、`license`、`project`。反馈另需上例中的项目、用途、条件、确认及至少一项选择。新建省略 `id` 会按内容去重，也可自定 `K-` 开头的短编号。修改时保留原 ID，传修订后的完整记录和 `expected=原记录["version"]`。版本冲突时重读并核对。内置卡和外部文档不通过此接口修改。
- 本地记录和文档登记保存在 `state/knowledge.sqlite3`，为明文。请将状态目录放在个人控制的本机磁盘，排除版本管理、同步和公开分享。工具不联网。检索结果可能包含本机路径和原话；交给外部模型前另行确认分享范围。以上接口的输入或文件错误按 `ValueError`、`OSError` 处理。

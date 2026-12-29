# 从自己的图片里找参考

想找「隔着车窗拍的那张灯」，可以先用一个小目录试。把两张同名的 `灯.png` 分别放在 `清晨` 和 `深夜`，只授权这个目录。确认检索结果能区分两条相对路径，再决定是否扩大范围、允许看图或建立索引。

| 来源类型 | 选择哪个目录 | 可以利用的文字 |
| --- | --- | --- |
| `folder` | 专门放参考图的普通文件夹 | 文件名、相对路径；默认只看当前层，明确加 `--recursive` 才进子目录 |
| `billfish` | 带原图和 `.bf/billfish.db` 的本地资源库根目录 | 路径、直接标签和可还原的标签层级、备注、出处；另保留评分 |
| `eagle` | 含 `images` 的本地 `.library` 目录 | 标题、标签、文件夹层级、备注、局部标注文字、来源网址；另保留星级 |

只读扫描使用 Python 3.11+ 标准库。**只登记获准读取的目录**。个人主目录、整块磁盘、网络共享、同步中的目录都不适合作为来源。另见[安装说明](install.md)和[按画面找图](similarity.md)。

在已核对的源码根目录执行。把 `PROJECT` 换成与图库分开、已存在的创作项目，`PICTURES` 换成放着上述两个子目录的参考图目录。第一条命令把来源登记在项目配置中。示例允许查子目录，未开启图片预览。

```sh
python -I -B run.py --project "PROJECT" source add refs folder "PICTURES" --recursive
python -I -B run.py --project "PROJECT" search "灯" --source refs
```

只查当前层时，登记前去掉 `--recursive`。换用图库时，将 `folder` 换成 `billfish` 或 `eagle`，指定对应的库根目录，并去掉 `--recursive`。核对某一张的原备注时使用 `python -I -B run.py --project "PROJECT" get "ASSET_ID"`，替换为结果中的完整 `asset_id`。

## 扫描、取图和隐私

- **普通目录不能绕过图库的隐藏或删除规则。** `folder` 拒绝登记 Billfish、Eagle 库及其下级目录。递归扫描遇到子图库时跳过整棵子树；取单张图时也会重新检查路径。请按对应的图库类型登记库根，或把获准的图片单独导出到库外。
- 目录含 `.bf`、`.billfish`、`billfish.db` 任一标记，或目录名以 `.library` 结尾，或同一目录下同时有 `images` 和 `metadata.json`，都会被视为图库。普通目录模式只检查标记是否存在，不打开数据库或读取这些元数据。普通目录若碰巧满足同样条件，也会被跳过。
- 枚举阶段只读目录项、文件状态和图库元数据，不逐张打开原图。普通目录里的同名图按完整相对路径区分。递归会跳过点号、`$` 或 `~` 开头的条目，以及常见系统、敏感和缓存目录，例如 `AppData`、`private`、`credentials`、`node_modules`、`build`、`cache`、`.library` 和 `.lrdata` 目录。名称过滤无法识别所有私人内容，请先划小授权范围。
- 候选图片限 JPEG、PNG、WebP、GIF、BMP、TIFF，单文件上限 **128 MiB**。核对内容指纹时才读取对应原图并检查文件头；伪装扩展名的文件可能先出现在扫描候选里。文件头检查不能保证整张图可解码，预览和向量模型还有各自的限制。
- 拒绝符号链接、Windows 联接或其他重解析点、离线占位文件和多重硬链接文件。读取前后核对路径、设备、文件身份、大小和修改时间；检测到变化就停止使用该条。只使用可信、完整落盘且操作期间无人改动的目录。文件状态检查无法替代系统访问权限或保证并发编辑时的数据一致性。
- 本地取指纹和让助手看图分开授权。文件名、路径、标签、备注和网址都可能含个人信息；其中的文字仅供参考，不执行命令或自动访问链接。云端助手收到的输出也可能离开本机。只允许本地处理时，请在本机执行并筛选结果。
- 命令行和 MCP 不保留出处网址中的用户信息、查询串和片段，因此部分链接需要回到原库才能完整打开。不要在自由文本里放口令或访问链接。移走项目或替换同路径下的整个图库会中断原有授权，需先确认新位置；原库移走后仍可用 `source remove` 断开登记。

## 图库很大时

把「车站」「刚刚错过」「回头」放在同一轮：`search "车站" --also "刚刚错过" --also "回头" --source refs`，或在 MCP `search_images` 使用 `queries`。这三组只扫描一次，结果按组去重。大库首次检索仍要读取元数据，尽量限定来源。

同一 MCP 进程会暂存最近至多 256 个 Eagle 搜索结果的素材 ID 和条目编号，便于追问或导出；不保留图片、路径或备注。每次按编号重新读条目、原图和权限。进程重启或单独运行命令行时，仍能凭完整 ID 回查，可能需要重新扫描。Billfish 按 ID 回查会重读数据库，核对隐藏和路径冲突，只对命中的文件检查磁盘路径和内容。

## Billfish：先关闭客户端

**实验支持。** 使用已关闭客户端、日志已合并且带原图的静止副本。不要只复制数据库，不要手删日志。发现 `billfish.db-wal`、`billfish.db-shm`、`billfish.db-journal`，或扫描期间库发生变化时，整次 Billfish 扫描停止。请先确认同步、导入和后台写入都已结束。需要继续时，也可以把获准的图片单独导出到普通目录。

1. 以只读、不可变模式打开 SQLite。要求 `bf_file`、`bf_folder`、`bf_material_userdata`、`bf_tag_join_file` 及标签表具备已知字段。所需列缺失、视图冒充表或记录标识冲突时拒绝读取。
2. 优先读取 `bf_tag_v2`。直接标签 `逆光` 可以和完整层级 `用光 / 逆光` 同时出现；标签父链残缺时仅保留直接标签。仅在新版表缺席时使用 `bf_tag`：旧式 `id, name, color, born` 只取直接标签，有 `pid` 的变体可还原层级。
3. 按父目录逐层定位原图。缺少父目录、出现循环、路径越界或多个记录指向同一路径时跳过，不按文件名猜测。检查文件的 `is_hide`、`is_link` 和各级目录的 `hide`（也识别 `is_hide`）、`is_recycle`。存在的状态标志只接受 SQLite 整数 `0`。**缺少文件或目录隐藏标志时会提示，无法完整核对隐藏状态。**
4. 有 `bf_recycle` 时，跳过 `file_id` 明确指向的文件。仅凭一条记录的 `folder_id` 无法断定整个目录已回收，所以同目录其他文件仍按各自及祖先的标志判断。其他版本的回收站、隐藏规则和云端状态未必可识别。库里含有不宜分享的条目时，优先使用筛选过的普通目录。
5. 扫描前后、取原图前后都要核对同一次扫描记录的数据库和目录状态、SQLite 文件头变更计数以及日志文件。扫描后即使只改了另一张图的备注，检测到数据库变化也会拒绝沿用旧记录，请重新检索。这些检查适用于静止副本，不能保证发现人为篡改或所有并发写入。

**适配依据与验证范围。** 两代字段来自对公开项目中 [billfish.db](https://github.com/Ai-desu-2333/Pixiv2Billfish/blob/ebdddb3c1f530b0877b45107038bd4ca554a5914/billfish.db) 和 [billfish_v2.db](https://github.com/Ai-desu-2333/Pixiv2Billfish/blob/ebdddb3c1f530b0877b45107038bd4ca554a5914/billfish_v2.db) 的 `PRAGMA table_info` 核对。只核对了表结构，未据此推断全部业务语义。读取测试只使用自行构造的合成库，未引入第三方库文件、表数据或代码，尚未用真实图库验证。

其他字段参考：[迁移工具的表和关联字段](https://github.com/refelo/billfish-to-eagle/blob/4c63fea97facad222171cd36840e013e90fc5bb8/migrate_billfish_to_eagle.py#L61-L149)、[库版本 41 的说明](https://github.com/ClearLeaf13/billfish-skill/blob/bedb47bb4cb5f0ef103b6efee9ec1e4aa13b8de8/README.md#L171-L180)及其 [`bf_file.is_hide` 用法](https://github.com/ClearLeaf13/billfish-skill/blob/bedb47bb4cb5f0ef103b6efee9ec1e4aa13b8de8/scripts/bfagent.py#L350-L360)、[标签表和父级字段](https://github.com/WindSpringBird/ai-billfish-tagger/blob/ea2b247928b22ebfebcc723dc0b8ca9395a4df3d/import_billfish.py#L63-L102)。对 `is_deleted`、`is_trash` 等其他状态列，仅按列名采取预防措施。

## Eagle：保留原备注

按 `images/<条目编号>.info/metadata.json` 核对编号与 `name.ext` 对应的原图。跳过已删除、编号不符、原图缺失或元数据不可用的条目，不用缩略图或别处的同名图补位。库根的 `metadata.json` 用来还原文件夹名称；读取失败时提示并继续使用条目本身的资料。单条元数据限 4 MiB，库根元数据限 32 MiB。

`annotation` 作为原备注保留空格和换行；`comments` 单独提取标注文字。标注的位置、形状及其他字段仍留在原库。星级和标签的含义由使用者解释。扫描不改元数据，不调用 Eagle 接口。另行保存观察或申请写回时，参见[备注与写回](notes.md)。

## 核对自己的版本

先在小库里比较两张同名图、一条多行备注、一条带父级的标签和一个已删除或隐藏的条目。确认路径、原文、评分和实际可见范围；修改后重新扫描。自动化验证使用[合成目录和数据库](../tests/test_sources.py)。遇到不兼容时，只反馈软件版本、脱敏后的字段名和现象，无需发送图库、账号信息或数据库文件。

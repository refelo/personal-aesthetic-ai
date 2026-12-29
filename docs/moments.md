# 从一句批注回到作品中的那一刻

先记下自己指的是哪里：例如“桥墩左边露出一点白色”。另写一句自己的判断：“我想等船尾被完全遮住再切。”如果只剩截图，再补一句限制：“无法判断停顿多久合适。”这样，下一次搜“桥墩 遮住”，就能分清看见了什么、谁提出这个剪法、还要检验什么。

## 先用纯文本试一次

在仓库根目录用 Python 3.11+ 运行以下代码。[示例笔记](../examples/moment.json)为虚构练习。临时目录退出时清空；要保留时，把 `state` 换成个人控制、不会提交或同步的本地目录。

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from personal_aesthetic_ai.moments import validate_moment, save_moment, find_moments, get_moment

record = json.loads(Path("examples/moment.json").read_text(encoding="utf-8"))
checked = validate_moment(record)
with TemporaryDirectory() as tmp:
    state = Path(tmp).resolve()
    saved = save_moment(state, checked)
    warnings = []
    hits = find_moments(state, "桥墩 遮住", project="剪点练习", warnings=warnings)
    assert not warnings
    assert hits[0]["id"] == saved["id"]
    print(get_moment(state, saved["id"])["limitations"])
```

空格分词，所有词都要命中，观点命中优先；英文忽略大小写，项目名精确匹配。空查询列出笔记，`limit` 默认 5，可选 1–100。逐条读取 `state/moments` 内的笔记，适合小型个人库。

`find_moments(..., warnings=warnings)` 传入列表时会跳过损坏或无法读取的单条记录，并在列表末尾追加一条计数告警，不含内容、路径或 ID。这个数量按扫描时遇到的异常记录统计，无法确定它们是否符合查询。省略 `warnings` 时遇错即停。查询参数错误、目录访问失败及通过 `get_moment` 按 ID 回读损坏记录仍会报错。

例如，对着暂停的播放器讲了五秒，录屏从 01:07.020 走到 01:12.020，原片一直停在 00:12.480。可以这样找：

| 搜索内容 | 查哪条时间轴 |
| --- | --- |
| `纸船 00:12.480` | 原片，等同于 `纸船 source_s=12.48`。只有录屏时间的笔记不会命中。 |
| `recording_s=01:07.020` | 录屏里的位置。 |
| `source_s=12.48 recording_s=67.02` | 两个时间都要相符。 |
| `capture_s=1.2` | 圈画工具记录的笔画起点。 |

## 笔记字段

| 字段 | 写法 |
| --- | --- |
| `work`、`note` | 必填非空文本：作品名、这一次的观点。建议每人每个观点单独存一条。 |
| `author`、`source`、`project` | 作品作者、来源和版本说明、项目名。来源只作文字记录，不会打开链接。 |
| `speaker`、`mark` | 观点说话人、圈注位置。只有圈画时可写 `note` 为“仅圈选，意图待问”，别代填偏好。 |
| `evidence`、`limitations`、`keyframe` | 可观察依据、局限与待验证项、自己能找回的截图编号或关键帧引用。引用只作文本，不打开文件。 |
| `source_s`、`recording_s` | 从源片开头、从录屏开头分别计时。填非负秒数或 `MM:SS.sss`、`HH:MM:SS.sss`，小数可省略。 |
| `capture_s`、`capture_end_s` | 圈画工具自身时钟上的笔画开始与结束。 |
| `source_path`、`preview` | 仅供 Python 调用方在确认绑定时一起传入本机绝对路径和布尔值 `true`，同时必填 `source_s`。CLI 导入文件中不写这两项，获准后另用 `--bind` 选片。 |

`validate_moment(record)` 返回一份新字典，去除文本首尾空白、换算时码，拒绝未知字段、无效值和过大记录。即使传入绑定参数，也只检查路径写法，不探测文件、计算源片摘要或写入状态。它不会授予权限；真正绑定时仍需独立核实授权、磁盘与文件。

未知的可选字段直接省略。手写时间戳先确认对应哪条时间轴；若只能确定录屏时间，只填 `recording_s`。遇到暂停、回拖、变速，重新核对播放器上的原片位置。时间统一到微秒；`HH:MM:SS:帧号` 需要先在原工程按正确帧率和时间基准换算。截图可在作品和观点外只填 `keyframe` 和可见细节。不要把路径、账号或保密内容写进可搜索文本。

每条记录最多 128 KiB。`id` 是 `moment:` 加规范化内容的 SHA-256。重复保存相同内容复用 ID，修改后另存版本会保留旧记录；明确[解除绑定](#撤销一条笔记的取帧授权)时会移除指定的旧记录。`expected` 可传之前的 ID 来验证此次重存内容一致；不一致则报错。回读结果含派生字段，重新编辑请从输入记录开始。没有自动清理、加密或访问控制：仅在可信的本地文件系统和个人独占的状态目录使用。

## 只读 Hex 圈画

`hex_marks(path: Path)` 只读明确指定的 `annotation.json` 或 `scrawl.json`（本机绝对路径，最大 8 MiB）。不会查找目录、跟随里面的媒体引用或保存笔记。支持顶层 `strokes` 或 `annotation.json` 中的 `annotation.strokes`。每笔按原顺序返回一个字典 `fragment`。从干净的新笔记开始，例如 `record = {"work": "练习第二版", "note": "仅圈选，意图待问", **fragment}`，避免沿用上一条的源片时码。

按毫秒读取 `t0/t1`；有 `videoOffsetMs` 且笔画不早于录屏起点时，以 `(t0 - videoOffsetMs) / 1000` 得到 `recording_s`。`pts` 按平铺三元组取前两项，保留捕获区域万分比外框；它可能覆盖播放器界面。不会推算源片时码、识别语音或从未知字段猜测文本。未验证的版本请手填。

## 可选：核对本机源片

仅在用户明确选片并允许预览后，给笔记写上核准的 `source_s`，保存时用 `--bind "SOURCE.mp4"` 指定源片。命令行拒绝由输入 JSON 自行指定源路径或授权。直接调用 Python 接口时才由调用方在审阅后附加 `source_path`、`preview=True`。只用可信本机磁盘上的独立文件；避免网络挂载、链接、重定向或云占位符。绑定时读全片计算 SHA-256；路径保存在私有 JSON 内，检索和回读隐藏该字段。移走文件仍能查文字。

调用方每次确认仍有预览权限后，可用 `frame_bytes(state, saved["id"])` 取得一张 RGB PNG 的字节，最长边 1280 像素。需要可信本地 PATH 中支持 `fd:`、`showinfo` 的 FFmpeg。仅接收 MP4、MOV、M4V、MKV、WebM；固定容器解析器，输入协议只开放 `fd`，向子进程传入已经核验的打开文件。取帧前后重新校验全片，长片耗时。

**Windows 上命令行能运行 FFmpeg，但这里找不到？** WinGet 的 `Links` 目录可能只放了 `ffmpeg.exe` 的符号链接。请核对已安装程序的来源和实际位置，把可信 `ffmpeg.exe` 所在的本机实体目录（通常为 `bin`）加到启动工具的终端或客户端的 `PATH` 前面，再从该环境重新启动工具。程序和上级目录都不能是符号链接、目录联接或其他重解析点。无需修改全局配置；不确定实际位置时继续使用文字笔记。

以容器起点为零，检查第一条普通视频流的显示时间戳（PTS）。当请求位置恰好落在两帧之间、无法核准唯一返回帧的微秒时间戳、文件变化或进程超时（30 秒），会抛出 `ValueError` 或 `OSError`。保留文字，回原工程读取准确时码后再试。**时间相符只能证明该源片在此刻有这一帧**；录屏内容是否真的对应它，仍要对照画面和版本。模块不下载、不生成视频、不保存预览；是否把图片交给模型另行授权。

自动测试使用合成 JSON、单像素 PNG 和模拟进程。另在 Windows、FFmpeg 8.1 上用只含一张合成静态图的 MKV 与 MOV 验证过零时刻取帧、像素和图册 ID。未验证真实 Hex 版本、复杂时间轴和各平台的解码兼容性。

## 撤销一条笔记的取帧授权

立即停止用这条笔记取帧或导出。核对当前项目和要解绑的完整 `moment:` ID。下面在源码根目录运行，`PROJECT` 换成创作项目路径，`OLD_ID` 换成该笔记 ID。**先只运行第一行**；核对结果、确认用户要解除这条绑定后，再运行第二行。

```sh
python -I -B run.py --project "PROJECT" moment unbind "OLD_ID"
python -I -B run.py --project "PROJECT" moment unbind "OLD_ID" --apply
```

两次成功都只返回 `applied`、`old_id` 和 `new_id`。预览时 `applied` 为 `false`，不写文件。应用时先保存并回读纯文字版本，已有完全相同的记录就复用，再移除这条旧绑定。全程不打开源片，源片搬走也能操作。

`applied` 为 `true` 后，用 `moment get "NEW_ID"` 回读返回的 `new_id`，核对原话、圈注和各条时间轴。新记录没有源片路径、源片摘要和取帧许可。旧笔记 ID 和由它生成的帧 ID 随绑定失效。其他笔记（包括绑定同一源片的笔记）、源片和已导出的预览或图册都保留。

只在个人独占的项目目录操作，避免同时写入。纯文字 ID、已失效的旧 ID、项目归属不符、手改或写入冲突都会报错。若文字已保存而旧绑定移除失败，两份记录可能同时存在。此时继续停用取帧，按两个 ID 核对状态，勿自动重试或手删文件。

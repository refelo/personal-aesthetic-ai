# Personal Aesthetic AI · 按画面或文字找图

想找“左侧一大片红，右侧是冷色”，先给一张构图相近的图，用 `visual`。想找“打伞的人走过路口”，图库里又没人写过这句话，可以试图文模型。搜文件名、标签和备注时，选 `metadata` 就够了，无需建立向量索引。

| `provider` | 输入与输出 | 运行条件 |
| --- | --- | --- |
| `visual` | 图片 → 256 维；比较配色和色块位置，不识别人物、动作或故事 | 本地 CPU、Pillow，无需权重 |
| `clip` | 图片或短句 → 同一模型的向量；维度由模型决定 | 本地 CPU、Pillow、PyTorch、Transformers、已有 CLIP 或 Chinese CLIP 模型目录 |
| `voyage` | 图片或短句 → `voyage-multimodal-3` 的 1024 维向量 | 联网、单独授权、请求上限、用户自己的服务账户；图片另需 Pillow |

## 先在本机试一对图

Python 3.11+。在独立环境里按需要安装依赖。以下命令从源码根目录运行；安装包需要访问软件源，也可以改用已备好的本地 wheel。把 `a.jpg`、`b.jpg` 换成两张有权读取的本地图。第二条命令只算两张图的余弦相似度，不写索引。

```sh
python -m pip install "Pillow>=11.3,<14"
python -c "from pathlib import Path; from personal_aesthetic_ai.vectors import make_encoder; e=make_encoder('visual'); a,b=[e.image(Path(p).read_bytes()) for p in ('a.jpg','b.jpg')]; print(sum(x*y for x,y in zip(a,b)))"
```

`visual` 把画面缩成 64×64，计算 64 格 RGB 直方图和 8×8 区域的平均颜色，二者等权。合成图实测：左红右蓝与自身为 1.000，交换左右后约 0.504，换成纯绿约 0.004。这组数只解释算法，不能当成选片阈值。小物件、明暗层次、长宽比和颜色分格边界都可能影响判断。

三种编码器都接受静态 JPEG、PNG、WebP、BMP、GIF、TIFF，具体取决于 Pillow 解码支持。单图最多 32 MiB、4000 万像素，单边最多 16384 像素，长短边之比不超过 64。按 EXIF 方向转正，长边缩到最多 1024 像素，透明处铺白，不做 ICC 色彩管理。动图、多页图、损坏或超限的图片请先另存所需画面。

## 用本地 CLIP 找语义相近的图

不需要显卡。推荐先在 Python 3.11 或 3.12 的独立环境安装适合本机的 [PyTorch CPU 版](https://pytorch.org/get-started/locally/)，再安装其余依赖。已有符合条件的 CPU 版 PyTorch 可跳过第一行。

```sh
python -m pip install "torch>=2.7,<3" --index-url https://download.pytorch.org/whl/cpu
python -m pip install "Pillow>=11.3,<14" "transformers>=4.55,<5" "safetensors>=0.5"
```

### 先用九张小图确认查询语言

在 Windows、Python 3.12、PyTorch 2.16.0 CPU 和 Transformers 4.57.6 下，用三种颜色和三种形状的组合做了离线测试。每张图片只用数字命名，直接按文本向量查找。例：「白底蓝色三角形」与「a blue triangle on a white background」。下面记录目标排在第一位的题数。

| 本地模型 | 中文 | 英文 |
| --- | --- | --- |
| LAION CLIP ViT-B/32 | 2/9 | 9/9 |
| Chinese CLIP ViT-B/16 | 9/9 | 9/9 |

这组测试可检查安装和模型对简单描述的反应。它不衡量摄影审美、复杂关系或其他图库的检索质量。换模型时用相同的几张已知图片分别验证。可用 `python -I -B tools/check_clip.py "LOCAL_MODEL"` [复跑](../tools/check_clip.py)，不访问用户图库，不下载模型。

**模型由使用者自行准备和授权。** `model_path` 指向已完整落盘、可信的 Transformers 模型目录。程序不接收下载地址，不自动补文件，不执行模型仓库的自定义代码。加载时指定 `local_files_only=True`、`token=False`，只用单文件 Safetensors。选择普通本机目录，不用网络共享、链接、云占位文件或指向其他模型的适配器。

- 两种模型都用 `--provider clip`。`config.json` 的 `model_type` 为 `clip` 或 `chinese_clip`，权重名为 `model.safetensors`。不支持 `.bin`、分片权重、`open_clip_model.safetensors` 或单独的视觉模型。
- 图像配置为 `preprocessor_config.json`。普通 CLIP 需 `tokenizer.json` 或成套的 `vocab.json`、`merges.txt`，Chinese CLIP 需 `vocab.txt`。同时保留模型提供的分词设置和特殊标记文件。
- 研究小样可参考 [LAION 的 ViT-B/32 文件清单](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/tree/1a25a446712ba5ee05982a381eed697ef9b435cf)。选其中的 Transformers 文件，权重约 605 MB，输出 512 维；给运行时和模型预留数 GB 内存。[模型卡](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) 标注 MIT，以英语研究为主，并提示先在固定任务和自己的样本中充分验证。请另核使用范围，勿据此推定适合生产或中文查询。本项目不附权重。

- 中文小样用 [OFA-Sys 的模型配置](https://huggingface.co/OFA-Sys/chinese-clip-vit-base-patch16/tree/36e679e65c2a2fead755ae21162091293ad37834)及 [SFconvertbot 转换快照](https://huggingface.co/OFA-Sys/chinese-clip-vit-base-patch16/tree/f4a64596bbcf9a2a94591b74b9dc39b2e4e77e3e)中的 `model.safetensors`（约 753 MB）。后者来自未合并的转换提案，非上游默认分支；使用前请自行核实来源与权利。没有可信权重时保留文字搜索即可。

在已获准的本地文件上试一次。把目录替换为自己的路径；超过模型上限的文字会截断。先用短句，检查排在前面的图是否真的符合动作和场景。

```python
from pathlib import Path
from personal_aesthetic_ai.vectors import make_encoder

encoder = make_encoder("clip", model_path="models/clip")
image = encoder.image(Path("a.jpg").read_bytes())
text = encoder.text("a pedestrian crossing the street with an umbrella")
print(len(image), sum(a * b for a, b in zip(image, text)))
```

## 只在明确同意时使用 Voyage

先确认可发送的图片、具体查询词、账户费用和本次请求上限。请账户持有人在终端环境自行配置 `VOYAGE_API_KEY`，不要把值写进命令参数、配置、聊天或日志。仅创建编码器不会联网或读取此变量。以下示例调用 `.text()` 时会向 Voyage **发送这句文字一次**，可能计费。

```python
from personal_aesthetic_ai.vectors import make_encoder

encoder = make_encoder("voyage", allow_online=True, max_requests=1)
vector = encoder.text("a pedestrian crossing the street with an umbrella")
```

- `allow_online=True` 和 `max_requests=1…10000` 缺一不可。每个实例共享同一个请求计数；一次 `.image()` 或 `.text()` 最多发一次 HTTPS POST，不重试、不跟随重定向。请求前扣额度，超时、返回错误或向量无效也计一次。重新创建实例会重新计数；这不是账户总消费上限。
- 图片只发送从像素重新生成的 JPEG（质量 90），不发送原文件、路径、EXIF、GPS、ICC、图库标签或备注。脸、地标、文字和画面里的水印依然可见。文本调用发送查询内容。请先核对服务条款、数据处理约定和素材授权。
- [官方接口](https://docs.voyageai.com/reference/multimodal-embeddings-api)使用 `POST https://api.voyageai.com/v1/multimodalembeddings`，每次一个 `inputs[].content`，类型为 `text` 或 `image_base64`。按[模型说明](https://docs.voyageai.com/docs/multimodal-embeddings)使用默认无前缀编码，同一张图可用作图库图片或参考图。
- 按[官方价格页](https://docs.voyageai.com/docs/pricing)列出的超额单价，文字每百万 token 0.12 美元、图片每十亿像素 0.60 美元，单图至少按 5 万像素计算。1000 张 1024×1024 图片仅像素项约 0.63 美元。可用赠额、地区和实际账单以账户当时规则为准。本项目用假服务核对请求格式和额度，未用真实账户验收。

## 接入来源与查询

先指定获准的项目和一个已登记的来源。下例在项目私有目录建立 `visual` 索引，最多新编码 10 张，再用外部参考图找相近图片。索引可能只覆盖部分图库。

```python
from pathlib import Path
from personal_aesthetic_ai.catalog import Catalog
from personal_aesthetic_ai.index import build_index
from personal_aesthetic_ai.project import Project
from personal_aesthetic_ai.search import Search

project = Project("my-project")
options = {"provider": "visual"}
print(build_index(project, "refs", limit=10, **options))
search = Search(Catalog(project, ["refs"]))
print(search.query(image=Path("a.jpg").absolute(), route="vector", **options))
```

- `clip`：建库和新查询都传 `provider="clip", model_path="models/clip"`。可把 `image=…` 换成 `query="a person with an umbrella"`。`route="hybrid"` 还会参考本地文字命中。
- `voyage`：建库和查询**分别**给出 `provider="voyage", allow_online=True, max_requests=…`。建库每张新编码的图片最多一次；查询时外部参考图一次，正向查询文字一次，两者一起需授权两次。仅用已索引的 `reference_ids` 找相似图，可在本机比较，无需再次发送。普通文字检索无需选择供应商。
- 在线建库会在项目私有 `vectors/` 目录逐条缓存已核对的向量。服务中断后，重新核对范围和费用再续做，同一来源、模型和图片内容复用已成功的结果。遇到超时不自动重试；已经发送但未收到结果的请求可能计费。`--rebuild` 重建索引，保留可复用的在线缓存。
- `similarity` 是本次向量查询中与最相近输入的余弦相似度。多张参考先分别排序，再融合名次。索引只有部分图片时，混合查询优先展示文字条件齐全的候选。`effective_route` 与 `warnings` 表示实际用到哪些资料、何处需要复查。
- 编码器只返回有限、非零、单位长度的浮点向量。文本接口上限 4096 字符，搜索入口另限 500 字符。`identity` 包含编码版本；本地 CLIP 另含 Transformers 版本和配置、分词、权重的内容摘要，首次加载要读取权重。模型或编码方式变化后先核对范围与费用，再明确重建索引。不要跨模型比较分数。索引含素材衍生信息，请留在可信本地目录。

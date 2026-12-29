# Lightroom 导出对照

想看压低高光后，白衬衫上的褶皱还在不在？从同一张照片导出两份 sRGB JPEG，保留相同的裁切、尺寸和锐化，只动高光滑块。打开对照页，把分界线拖过衬衫，再看脸部有没有一起变暗。整张图的高光占比可以辅助判断，无法回答纹理留在了哪里。

## 用自己的文件试一次

需要 Python 3.11+ 和 Pillow。只传入已获准读取的文件，不会寻找邻近的同名文件。若要比较参数，两次导出都要包含 Camera Raw 设置；只保留版权信息的 JPEG 仍可比较画面。

```python
from pathlib import Path
from personal_aesthetic_ai.lightroom import analyze, compare

a = Path("before.jpg")
b = Path("after.jpg")
print(analyze(a)["metrics"])
result = compare(a, b, Path("highlights.html"))
print(result["changes"])
```

用浏览器在本地打开新建的 `highlights.html`，拖动滑块或按左右键。左 A、右 B 来自两份实际导出，按 EXIF 方向转正后尺寸须一致。支持 1–8 八种方向（包括镜像）；缺少 EXIF 方向时按存储顺序显示，不根据 XMP 文本旋转。请自行核对内容是否对齐。预览长边最多 1600 像素，重新编码为 JPEG；检查细微噪点、锐度和色彩时请看原导出。

## 返回值与限制

- `analyze(path: Path) -> dict` 返回 `kind`（`jpeg` 或 `xmp`）和 `settings`。JPEG 另有转正后的 `width`、`height` 和 `metrics`。单独读取参数可用 `analyze(Path("edit.xmp"))["settings"]`。
- `compare(before: Path, after: Path, output: Path) -> dict` 返回 `before`、`after` 两份分析及 `changes`。每个变化字段对应 `[A 值, B 值]`，`None` 表示未记录。两边都没有可读设置时也会生成对照页。
- 只取标准主 XMP 包或 UTF-8 XMP 中顶层 RDF 描述的 `crs` 白名单字段：常见白平衡模式、基本影调、HSL、部分颜色分级及裁切数值。忽略扩展包、其他资源、自由文本、局部蒙版和历史。拒绝多个主包、参数冲突、超过 64 层的 XML。不推算缺失值，不渲染 RAW 或模拟 Lightroom。
- 全分辨率统计按 8 位 sRGB 解释，不做 ICC 转换。`luma` 的 `p5`、`p50`、`p95` 是灰度分位数，灰度约为 `0.299 R + 0.587 G + 0.114 B`。`shadow_pct`、`highlight_pct`、`near_white_pct` 分别统计灰度 ≤31、≥224、≥250 的百分比。近白区域包含在高光内。百分比四舍五入到小数点后四位，极小的高光可看精确像素数 `highlight_pixels`。
- `channel_255_pct` 统计任一通道达到 255 的像素百分比。例如饱和品红可能红通道已到顶，整体灰度仍低于 224。这个值无法证明原始文件过曝。`red_minus_green` 和 `blue_minus_green` 是通道均值之差，受场景本色影响，不能直接换算为白平衡修正量。
- 输入限 `.jpg` / `.jpeg`（RGB 或灰度，≤64 MiB、≤4000 万像素）及 `.xmp`（≤1 MiB，不含 DTD）。在可信本地目录中操作；拒绝链接、`..` 和已有输出。输出目录须已存在，只新建 `.html`。输入不支持、解析失败或文件访问失败时捕获 `ValueError` / `OSError`。

页面无需联网。两张预览都从转正后的 RGB 像素重新生成，不复制 EXIF（含 GPS）、XMP 包、ICC、IPTC、注释和源路径。页面另列转正后的尺寸、亮度统计和支持的调整差异。**页面内含两张可提取的预览**；画面中的人脸、地标和水印仍然可见，分享前单独确认授权。

"""Optional encoders for Personal Aesthetic AI. No model or network at import."""

import base64
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import stat
import threading
import warnings


class UnsupportedImage(ValueError):
    """An individual input can be skipped without retrying any external service."""


def _unit(values, dimension):
    try:
        if (
            not isinstance(values, list)
            or len(values) != dimension
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in values)
        ):
            raise ValueError
        norm = math.hypot(*values)
        if not norm or not math.isfinite(norm):
            raise ValueError
        return [v / norm for v in values]
    except (ValueError, OverflowError):
        raise ValueError("向量维度、数值或长度无效") from None


def _query(text):
    if (
        not isinstance(text, str)
        or len(text) > 4096
        or not text.strip()
        or any("\ud800" <= c <= "\udfff" for c in text)
    ):
        raise ValueError("请输入有效的非空文本，最多 4096 个字符")
    return text.strip()


def _pixels(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= 32 * 1024**2:
        raise UnsupportedImage("图片应为非空字节，最大 32 MiB")
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("图片编码需要安装 Pillow") from None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            Image.init()
            allowed = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")
            formats = [fmt for fmt in allowed if fmt in Image.OPEN]
            # Pillow can decode all pixels even when the last chunks are missing.
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                if not data.endswith(b"\0\0\0\0IEND\xaeB`\x82"):
                    raise ValueError
                with Image.open(io.BytesIO(data), formats=["PNG"]) as check:
                    check.verify()
            if data.startswith((b"GIF87a", b"GIF89a")) and not data.endswith(b";"):
                raise ValueError
            with Image.open(io.BytesIO(data), formats=formats) as src:
                if (
                    max(src.size) > 16384
                    or src.width * src.height > 40_000_000
                    or max(src.size) > 64 * min(src.size)
                    or getattr(src, "is_animated", False)
                ):
                    raise ValueError
                src.load()
                ImageOps.exif_transpose(src, in_place=True)
                src.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                rgba = src.convert("RGBA")
                clean = Image.new("RGB", src.size, "white")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                return clean
    except Exception:
        raise UnsupportedImage("图片损坏、尺寸超限或格式不支持") from None


class _Visual:
    identity = "visual:rgb64-grid8:v1"
    supports_text = online = False
    dimension = 256

    def image(self, data: bytes) -> list[float]:
        image = _pixels(data)
        from PIL import Image

        thumb = image.resize((64, 64), Image.Resampling.BOX)
        hist = [0] * 64
        raw = iter(thumb.tobytes())
        for r, g, b in zip(raw, raw, raw):
            hist[(r // 64) * 16 + (g // 64) * 4 + b // 64] += 1
        # Equal energy for the palette and spatial layout, including solid black.
        palette = [math.sqrt(n / 4096) for n in hist]
        grid = thumb.resize((8, 8), Image.Resampling.BOX)
        layout = _unit([v + 1 for v in grid.tobytes()], 192)
        return _unit(palette + layout, self.dimension)

    def text(self, query: str) -> list[float]:
        raise ValueError("visual 仅支持图片")


def _local_file(path):
    """Check before opening: links and cloud placeholders can fetch remote content."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    forbidden = (
        stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE | 0x40000 | 0x400000
    )  # Windows recall on open / data access
    if (
        not stat.S_ISREG(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & forbidden
        or info.st_nlink != 1
    ):
        raise ValueError
    return True


def _clip_files(model_path):
    from .project import local_path

    if not isinstance(model_path, (str, Path)) or not str(model_path).strip():
        raise ValueError
    name = str(model_path).replace("\\", "/")
    if name.startswith("//") or "://" in name:
        raise ValueError
    folder = local_path(model_path, directory=True)
    if _local_file(folder / "adapter_config.json"):
        raise ValueError
    files = [
        name
        for name in (
            "config.json",
            "preprocessor_config.json",
            "processor_config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "added_tokens.json",
            "vocab.json",
            "vocab.txt",
            "merges.txt",
            "model.safetensors",
        )
        if _local_file(folder / name)
    ]
    if not {"config.json", "model.safetensors"} <= set(files) or not {
        "preprocessor_config.json",
        "processor_config.json",
    }.intersection(files):
        raise ValueError
    # Keep the files read by Transformers identical to the ones fingerprinted here.
    for name in ("config.json", "tokenizer_config.json"):
        if name in files:
            config = json.loads((folder / name).read_bytes())
            if name == "config.json":
                kind = config.get("model_type")
                if kind == "clip":
                    if "tokenizer.json" not in files and not {"vocab.json", "merges.txt"} <= set(
                        files
                    ):
                        raise ValueError
                elif kind == "chinese_clip":
                    if "vocab.txt" not in files:
                        raise ValueError
                else:
                    raise ValueError
            if any(
                config.get(k)
                for k in (
                    "transformers_weights",
                    "configuration_files",
                    "quantization_config",
                    "auto_map",
                    "fast_tokenizer_files",
                    "tokenizer_file",
                    "merges_file",
                    "vocab_file",
                )
            ):
                raise ValueError
    digest = hashlib.sha256()
    for name in files:
        with (folder / name).open("rb") as f:
            digest.update(name.encode() + b"\0" + hashlib.file_digest(f, "sha256").digest())
    return folder, digest.hexdigest()


class _Clip:
    supports_text = True
    online = False

    def __init__(self, model_path):
        try:
            folder, fingerprint = _clip_files(model_path)
        except Exception:
            raise ValueError("请指定完整的本地 CLIP 实体目录，含单文件 model.safetensors") from None
        try:
            import torch
            from transformers import __version__

            kind = json.loads((folder / "config.json").read_bytes())["model_type"]
            if kind == "chinese_clip":
                from transformers import BertTokenizerFast as Tokenizer
                from transformers import ChineseCLIPImageProcessor as Processor
                from transformers import ChineseCLIPModel as Model
            else:
                from transformers import CLIPModel as Model

                try:
                    from transformers import CLIPImageProcessorPil as Processor
                    from transformers import CLIPTokenizer as Tokenizer
                except ImportError:
                    from transformers import CLIPImageProcessor as Processor
                    from transformers import CLIPTokenizerFast as Tokenizer

            self.torch = torch
            local = dict(local_files_only=True, token=False)
            self.processor = Processor.from_pretrained(folder, **local)
            self.tokenizer = Tokenizer.from_pretrained(folder, trust_remote_code=False, **local)
            model, info = Model.from_pretrained(
                folder,
                use_safetensors=True,
                output_loading_info=True,
                **local,
            )
            if info.get("missing_keys") or info.get("mismatched_keys"):
                raise ValueError
            self.model = model.to("cpu").eval()
            self.dimension = self.model.config.projection_dim
            if type(self.dimension) is not int or not 1 <= self.dimension <= 8192:
                raise ValueError
        except Exception:
            raise ValueError(
                "无法加载本地 CLIP，请检查模型、torch、transformers 和 Pillow"
            ) from None
        self.kind = kind
        self.identity = f"{kind}:transformers-{__version__}-cpu:v1:{fingerprint}"

    def _encode(self, value, text):
        try:
            with self.torch.inference_mode():
                if text:
                    batch = self.tokenizer(
                        value,
                        return_tensors="pt",
                        truncation=True,
                        max_length=self.model.config.text_config.max_position_embeddings,
                    )
                    if self.kind == "chinese_clip":
                        # The Chinese CLIP tower has no pooling layer. Use the
                        # projected CLS token, as in the paired forward pass.
                        hidden = self.model.text_model(
                            input_ids=batch["input_ids"],
                            attention_mask=batch.get("attention_mask"),
                            token_type_ids=batch.get("token_type_ids"),
                            return_dict=True,
                        ).last_hidden_state
                        output = self.model.text_projection(hidden[:, 0, :])
                    else:
                        output = self.model.get_text_features(
                            input_ids=batch["input_ids"],
                            attention_mask=batch.get("attention_mask"),
                        )
                else:
                    batch = self.processor(images=value, return_tensors="pt")
                    output = self.model.get_image_features(pixel_values=batch["pixel_values"])
                # Transformers 4 returns the projected tensor directly; 5 wraps it.
                feature = getattr(output, "pooler_output", output)
                (row,) = feature.float().tolist()
                return _unit(row, self.dimension)
        except Exception:
            raise ValueError("本地 CLIP 编码失败，请检查模型与输入") from None

    def image(self, data: bytes) -> list[float]:
        return self._encode(_pixels(data), False)

    def text(self, query: str) -> list[float]:
        return self._encode(_query(query), True)


class _Voyage:
    model = "voyage-multimodal-3"
    identity = f"voyage:{model}:jpeg1024:v1"
    online = supports_text = True
    dimension = 1024

    def __init__(self, limit):
        self._remaining = limit
        self._lock = threading.Lock()

    def image(self, data: bytes) -> list[float]:
        buffer = io.BytesIO()
        image = _pixels(data)
        try:
            image.save(buffer, format="JPEG", quality=90)
        except Exception:
            raise ValueError("无法将图片编码为 JPEG") from None
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return self._send(
            {"type": "image_base64", "image_base64": "data:image/jpeg;base64," + encoded}
        )

    def text(self, query: str) -> list[float]:
        return self._send({"type": "text", "text": _query(query)})

    def _send(self, item):
        body = json.dumps({"model": self.model, "inputs": [{"content": [item]}]}).encode()
        with self._lock:
            if self._remaining <= 0:
                raise ValueError("Voyage 请求额度已用完")
            key = os.getenv("VOYAGE_API_KEY")
            if not key or not key.isascii() or not key.isprintable() or " " in key:
                raise ValueError("请在本地配置 VOYAGE_API_KEY")
            self._remaining -= 1
        try:
            return self._post(body, key)
        except Exception:
            # Drop the original transport exception, which may contain request data.
            pass
        del key, body, item
        raise ValueError("Voyage 请求失败或响应无效，已计一次请求")

    def _post(self, body, key):
        conn = http.client.HTTPSConnection("api.voyageai.com", timeout=30)
        try:
            conn.set_debuglevel(0)
            conn.request(
                "POST",
                "/v1/multimodalembeddings",
                body,
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + key,
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError
            raw = response.read(131073)
            if len(raw) > 131072:
                raise ValueError
            result = json.loads(raw)
            (row,) = result["data"]
            if result.get("model", self.model) != self.model or row.get("index", 0) != 0:
                raise ValueError
            return _unit(row["embedding"], self.dimension)
        finally:
            conn.close()


def make_encoder(
    provider: str,
    *,
    model_path: str | None = None,
    allow_online: bool = False,
    max_requests: int = 0,
):
    """Create a local encoder or a separately authorized, bounded online client."""
    if provider == "visual":
        return _Visual()
    if provider == "clip":
        return _Clip(model_path)
    if provider == "voyage":
        if (
            allow_online is not True
            or type(max_requests) is not int
            or not 1 <= max_requests <= 10_000
        ):
            raise ValueError("Voyage 需要明确联网许可和 1–10000 的整数请求额度")
        return _Voyage(max_requests)
    raise ValueError("请选择 visual、clip 或 voyage")

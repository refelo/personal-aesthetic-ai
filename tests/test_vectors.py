import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from personal_aesthetic_ai import vectors

try:
    from PIL import Image, PngImagePlugin
except ImportError:
    Image = None


def picture(colors=("red", "blue"), size=(64, 32)):
    image = Image.new("RGB", size, colors[0])
    image.paste(colors[1], (size[0] // 2, 0, *size))
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "PRIVATE-CAPTION")
    exif = Image.Exif()
    exif[315] = "PRIVATE-ARTIST"
    out = io.BytesIO()
    image.save(out, "PNG", pnginfo=info, exif=exif)
    return out.getvalue()


class VectorTests(unittest.TestCase):
    def test_factory(self):
        for name in ("unknown", "clip", "voyage"):
            with self.assertRaises(ValueError):
                vectors.make_encoder(name)
        for limit in (-1, 0, True, 2.5, math.inf, 10001):
            with self.assertRaises(ValueError):
                vectors.make_encoder("voyage", allow_online=True, max_requests=limit)
        for consent in (False, 1, "True"):
            with self.assertRaises(ValueError):
                vectors.make_encoder("voyage", allow_online=consent, max_requests=1)
        local = vectors.make_encoder("visual")
        self.assertFalse(local.online or local.supports_text)
        with self.assertRaises(ValueError):
            local.text("海边")

    @unittest.skipUnless(Image, "Pillow")
    def test_layout_and_palette(self):
        enc = vectors.make_encoder("visual")
        a = enc.image(picture())
        b = enc.image(picture(size=(256, 128)))
        c = enc.image(picture(("blue", "red")))
        d = enc.image(picture(("lime", "lime")))
        self.assertAlmostEqual(math.hypot(*a), 1)
        self.assertEqual(len(a), 256)
        self.assertEqual(a, b)
        self.assertGreater(math.dist(a, c), 0.5)
        self.assertGreater(math.dist(a, d), math.dist(a, c))

    @unittest.skipUnless(Image, "Pillow")
    def test_invalid_images(self):
        enc = vectors.make_encoder("visual")
        animation = io.BytesIO()
        Image.new("RGB", (16, 16), "red").save(
            animation,
            "GIF",
            save_all=True,
            append_images=[Image.new("RGB", (16, 16), "blue")],
        )
        for data in (
            b"",
            b"invalid",
            picture()[:20],
            picture()[:-1],
            picture(size=(16385, 1)),
            animation.getvalue(),
            picture(size=(1024, 1)),
        ):
            with self.assertRaises(ValueError):
                enc.image(data)

    def test_vector_checks(self):
        for bad in ([], [0], [False], [math.nan], [math.inf], ["1"], [10**400]):
            with self.assertRaises(ValueError):
                vectors._unit(bad, 1)


class ClipTests(unittest.TestCase):
    def setUp(self):
        self.files = {
            "config.json": b'{"model_type":"clip"}',
            "preprocessor_config.json": b"{}",
            "model.safetensors": b"weights",
            "tokenizer.json": b"{}",
        }
        self.request = self.enterContext(patch("socket.create_connection"))
        self.request.side_effect = AssertionError("offline")
        self.enterContext(
            patch.object(
                vectors,
                "_local_file",
                side_effect=lambda path: path.name in self.files,
            )
        )
        self.enterContext(
            patch.object(
                vectors.Path,
                "open",
                autospec=True,
                side_effect=lambda path, *a, **kw: io.BytesIO(self.files[path.name]),
            )
        )

    def tearDown(self):
        self.request.assert_not_called()

    def test_model_files(self):
        _, original = vectors._clip_files(".")
        for name in ("model.safetensors", "tokenizer.json", "preprocessor_config.json"):
            with patch.dict(self.files, {name: b"changed"}):
                self.assertNotEqual(original, vectors._clip_files(".")[1])
        with patch.dict(self.files, {"processor_config.json": b"{}"}):
            self.assertNotEqual(original, vectors._clip_files(".")[1])
        del self.files["model.safetensors"]
        self.files["pytorch_model.bin"] = b"weights"
        with self.assertRaises(ValueError):
            vectors.make_encoder("clip", model_path=".")

    def test_no_redirects(self):
        for path in ("https://example.invalid/clip", r"\\example.invalid\clip", ""):
            with self.assertRaises(ValueError):
                vectors.make_encoder("clip", model_path=path)
        for extra in (
            {"adapter_config.json": b"{}"},
            {"config.json": b'{"model_type":"clip","transformers_weights":"other.bin"}'},
            {"tokenizer_config.json": b'{"fast_tokenizer_files":["other.json"]}'},
        ):
            with patch.dict(self.files, extra), self.assertRaises(ValueError):
                vectors._clip_files(".")

    def test_v4_and_v5(self):
        for version in ("4.57.3", "5.7.0"):
            with self.subTest(version=version):
                processor, tokenizer, model = MagicMock(), MagicMock(), MagicMock()
                model.to.return_value.eval.return_value = model
                model.config.projection_dim = 2
                model.config.text_config.max_position_embeddings = 77
                tensor = MagicMock(spec=["float"])
                tensor.float.return_value.tolist.return_value = [[3, 4]]
                if version.startswith("4"):
                    classes = dict(CLIPImageProcessor=processor, CLIPTokenizerFast=tokenizer)
                    output = tensor
                else:
                    classes = dict(CLIPImageProcessorPil=processor, CLIPTokenizer=tokenizer)
                    output = SimpleNamespace(pooler_output=tensor)
                model.get_text_features.return_value = model.get_image_features.return_value = (
                    output
                )
                transformers = SimpleNamespace(
                    CLIPModel=MagicMock(), __version__=version, **classes
                )
                transformers.CLIPModel.from_pretrained.return_value = (model, {})
                with patch.dict("sys.modules", torch=MagicMock(), transformers=transformers):
                    enc = vectors.make_encoder("clip", model_path=".")
                    self.assertEqual(enc.text("red"), [0.6, 0.8])
                    self.assertIn(version, enc.identity)
                    if Image:
                        self.assertEqual(enc.image(picture()), [0.6, 0.8])
                    model.to.assert_called_with("cpu")
                    for cls in (processor, tokenizer, transformers.CLIPModel):
                        kw = cls.from_pretrained.call_args.kwargs
                        self.assertIs(kw["local_files_only"], True)
                        self.assertIs(kw["token"], False)
                    self.assertIs(kw["use_safetensors"], True)
                    tensor.float.return_value.tolist.return_value = [[1, 2, 3]]
                    with self.assertRaises(ValueError):
                        enc.text("red")

    def test_chinese_clip_needs_its_own_tokenizer_and_index(self):
        classic = vectors._clip_files(".")[1]
        self.files["config.json"] = b'{"model_type":"chinese_clip"}'
        del self.files["tokenizer.json"]
        with self.assertRaises(ValueError):
            vectors._clip_files(".")
        self.files["vocab.txt"] = b"[PAD]\n[UNK]\n"
        original = vectors._clip_files(".")[1]
        self.assertNotEqual(classic, original)
        self.files["vocab.txt"] += b"[CLS]\n"
        self.assertNotEqual(original, vectors._clip_files(".")[1])
        model = MagicMock()
        model.to.return_value.eval.return_value = model
        model.config.projection_dim = 2
        model.config.text_config.max_position_embeddings = 512
        tensor = MagicMock(spec=["float"])
        tensor.float.return_value.tolist.return_value = [[3, 4]]
        model.get_text_features.side_effect = AssertionError("no pooling layer")
        model.text_projection.return_value = tensor
        transformers = SimpleNamespace(
            ChineseCLIPModel=MagicMock(),
            ChineseCLIPImageProcessor=MagicMock(),
            BertTokenizerFast=MagicMock(),
            __version__="4.57.6",
        )
        transformers.ChineseCLIPModel.from_pretrained.return_value = (model, {})
        with patch.dict("sys.modules", torch=MagicMock(), transformers=transformers):
            enc = vectors.make_encoder("clip", model_path=".")
            self.assertIn("chinese_clip", enc.identity)
            self.assertEqual(enc.text("窗外的蓝色雨伞"), [0.6, 0.8])
            model.text_projection.assert_called_once_with(
                model.text_model.return_value.last_hidden_state[:, 0, :]
            )
            kw = transformers.ChineseCLIPModel.from_pretrained.call_args.kwargs
            self.assertTrue(kw["local_files_only"] and kw["use_safetensors"])
            self.assertFalse(kw["token"])


class LocalPathTests(unittest.TestCase):
    def test_skip_links_and_cloud_files(self):
        for mode, flags in ((stat.S_IFLNK, 0), (stat.S_IFREG, stat.FILE_ATTRIBUTE_OFFLINE)):
            path = MagicMock()
            path.lstat.return_value = SimpleNamespace(st_mode=mode, st_file_attributes=flags)
            with self.assertRaises(ValueError):
                vectors._local_file(path)


class VoyageTests(unittest.TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.object(vectors, "os"))
        self.env.getenv.return_value = "synthetic-only"
        self.connection = self.enterContext(patch.object(vectors.http.client, "HTTPSConnection"))
        self.client = self.connection.return_value
        self.response = self.client.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps({"data": [{"embedding": [1] * 1024}]}).encode()
        self.enc = vectors.make_encoder("voyage", allow_online=True, max_requests=1)
        self.env.getenv.assert_not_called()

    def payload(self):
        method, path, body, headers = self.client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/multimodalembeddings"))
        self.assertEqual(headers["Authorization"], "Bearer synthetic-only")
        payload = json.loads(body)
        self.assertEqual(payload["model"], "voyage-multimodal-3")
        return payload["inputs"][0]["content"][0]

    @unittest.skipUnless(Image, "Pillow")
    def test_clean_upload(self):
        self.enc.image(picture(size=(2048, 1024)))
        item = self.payload()
        self.assertEqual(item["type"], "image_base64")
        prefix, encoded = item["image_base64"].split(",")
        self.assertEqual(prefix, "data:image/jpeg;base64")
        raw = base64.b64decode(encoded)
        self.assertNotIn(b"PRIVATE-", raw)
        with Image.open(io.BytesIO(raw)) as img:
            self.assertFalse(img.getexif())
            self.assertEqual(img.size, (1024, 512))
        with self.assertRaises(ValueError):
            self.enc.text("again")
        self.client.request.assert_called_once()

    def test_text(self):
        for bad in (" ", "a" * 4097, "\ud800"):
            with self.assertRaises(ValueError):
                self.enc.text(bad)
        with self.assertRaises(ValueError):
            self.enc.image(b"broken")
        self.env.getenv.assert_not_called()
        self.connection.assert_not_called()
        self.assertAlmostEqual(math.hypot(*self.enc.text("海边")), 1)
        self.assertEqual(self.payload(), {"type": "text", "text": "海边"})

    def test_no_key(self):
        self.env.getenv.return_value = None
        with self.assertRaises(ValueError):
            self.enc.text("red")
        self.connection.assert_not_called()

    def test_redirect_counts(self):
        self.response.status = 307
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.enc.text("red")
        self.client.request.assert_called_once()

    def test_private_failure(self):
        self.client.request.side_effect = TimeoutError("synthetic-only PRIVATE-QUERY")
        with self.assertRaises(ValueError) as error:
            self.enc.text("PRIVATE-QUERY")
        self.assertNotIn("synthetic-only", str(error.exception))
        self.assertNotIn("PRIVATE-QUERY", str(error.exception))
        self.assertIsNone(error.exception.__context__)
        with self.assertRaises(ValueError):
            self.enc.text("again")
        self.client.request.assert_called_once()
        self.client.close.assert_called_once()

    def test_shared_limit(self):
        enc = vectors.make_encoder("voyage", allow_online=True, max_requests=3)

        def attempt(i):
            try:
                enc.text(str(i))
                return 1
            except ValueError:
                return 0

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(12))), 3)
        self.assertEqual(self.client.request.call_count, 3)
        self.assertEqual(self.env.getenv.call_count, 3)

    def test_invalid_response(self):
        for data in (
            b'{"data":[{"embedding":[1]}]}',
            b"x" * 131073,
            b"invalid",
            json.dumps({"data": [{"embedding": [math.nan] * 1024}]}).encode(),
            json.dumps({"data": [{"embedding": [0] * 1024}]}).encode(),
            json.dumps({"model": "other", "data": [{"embedding": [1] * 1024}]}).encode(),
        ):
            self.response.read.return_value = data
            with self.assertRaises(ValueError):
                vectors.make_encoder("voyage", allow_online=True, max_requests=1).text("red")

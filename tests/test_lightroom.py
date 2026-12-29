import base64
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from personal_aesthetic_ai.lightroom import analyze, compare


def packet(attrs="", children=""):
    return f"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
    <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description xmlns:c="http://ns.adobe.com/camera-raw-settings/1.0/"
        xmlns:p="urn:private" p:Tint="67" c:CameraProfile="PRIVATE" {attrs}>
        <p:author>PRIVATE</p:author>{children}
        <c:Mask><rdf:Description c:Tint="23"/></c:Mask>
    </rdf:Description></rdf:RDF></x:xmpmeta>""".encode()


def jpeg(path, color, xmp=None, size=(32, 16), orientation=1):
    exif = Image.Exif()
    exif[315] = "PRIVATE"
    exif[274] = orientation
    Image.new("RGB", size, color).save(path, exif=exif, quality=100)
    if xmp is not None:
        embed_xmp(path, xmp)


def segment(path, marker, payload):
    raw = path.read_bytes()
    length = (len(payload) + 2).to_bytes(2, "big")
    path.write_bytes(raw[:2] + marker + length + payload + raw[2:])


def embed_xmp(path, xmp):
    segment(path, b"\xff\xe1", b"http://ns.adobe.com/xap/1.0/\0" + xmp)


def previews(page):
    matches = re.findall('data:image/jpeg;base64,([^"]+)', page)
    return [base64.b64decode(match, validate=True) for match in matches]


class LightroomTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.a = self.root / "PRIVATE-A.jpg"
        self.b = self.root / "PRIVATE-B.jpeg"
        self.xmp = self.a.with_suffix(".xmp")
        self.out = self.root / "compare.html"

    def test_sidecar_namespace_and_privacy(self):
        self.xmp.write_bytes(
            packet(
                'c:WhiteBalance="As Shot" c:Exposure2012="+0.30"',
                "<c:HueAdjustmentOrange>-10</c:HueAdjustmentOrange>",
            )
        )
        self.assertEqual(
            analyze(self.xmp),
            {
                "kind": "xmp",
                "settings": {
                    "WhiteBalance": "As Shot",
                    "Exposure2012": 0.3,
                    "HueAdjustmentOrange": -10,
                },
            },
        )
        jpeg(self.a, "black")
        result = analyze(self.a)
        self.assertEqual(result["settings"], {})
        self.assertEqual(result["metrics"]["shadow_pct"], 100)

    def test_distribution(self):
        image = Image.new("RGB", (32, 16), "black")
        image.paste("white", (16, 0, 32, 16))
        image.save(self.a, quality=100)
        metrics = analyze(self.a)["metrics"]
        self.assertEqual(metrics["luma"], {"p5": 0, "p50": 0, "p95": 255})
        for name in (
            "near_white_pct",
            "highlight_pct",
            "channel_255_pct",
            "shadow_pct",
        ):
            self.assertEqual(metrics[name], 50)
        jpeg(self.a, "red")
        self.assertGreater(analyze(self.a)["metrics"]["red_minus_green"], 250)

    def test_thresholds_and_saturated_colors(self):
        bands = Image.new("L", (64, 8))
        for i, level in enumerate((31, 32, 223, 224, 249, 250, 254, 255)):
            bands.paste(level, (i * 8, 0, i * 8 + 8, 8))
        bands.save(self.a, quality=100)
        metrics = analyze(self.a)["metrics"]
        self.assertEqual(metrics["shadow_pct"], 12.5)
        self.assertEqual(metrics["highlight_pixels"], 320)
        self.assertEqual(metrics["highlight_pct"], 62.5)
        self.assertEqual(metrics["near_white_pct"], 37.5)
        self.assertEqual(metrics["channel_255_pct"], 12.5)
        # A channel can hit its ceiling even where overall luma is low.
        jpeg(self.a, "magenta")
        metrics = analyze(self.a)["metrics"]
        self.assertEqual(metrics["channel_255_pct"], 100)
        self.assertEqual(metrics["highlight_pixels"], 0)
        self.assertEqual(metrics["near_white_pct"], 0)

    def test_orientation_pixels(self):
        image = Image.new("L", (48, 32))
        for i in range(6):
            x, y = (i % 3) * 16, (i // 3) * 16
            image.paste(20 + 40 * i, (x, y, x + 16, y + 16))
        # Expected row order for the six distinct tiles, including mirrors.
        cases = (
            "123456",
            "321654",
            "654321",
            "456123",
            "142536",
            "415263",
            "635241",
            "362514",
        )
        for orientation, order in enumerate(cases, 1):
            with self.subTest(orientation=orientation):
                exif = Image.Exif()
                exif[274] = orientation
                image.save(self.a, quality=100, exif=exif)
                size = (48, 32) if orientation <= 4 else (32, 48)
                jpeg(self.b, "black", size=size)
                out = self.root / f"{orientation}.html"
                compare(self.a, self.b, out)
                left = previews(out.read_text(encoding="utf-8"))[1]
                with Image.open(io.BytesIO(left)) as preview:
                    self.assertEqual(preview.size, size)
                    self.assertFalse(preview.getexif())
                    colors = [
                        preview.getpixel((x, y))[0]
                        for y in range(8, size[1], 16)
                        for x in range(8, size[0], 16)
                    ]
                    self.assertEqual(colors, [40 * int(i) - 20 for i in order])

    def test_orientation_only_from_exif(self):
        Image.new("RGB", (32, 16)).save(self.a)
        embed_xmp(self.a, packet('xmlns:tiff="urn:irrelevant" tiff:Orientation="6"'))
        self.assertEqual(analyze(self.a)["width"], 32)
        for orientation in (0, 9):
            jpeg(self.a, "white", orientation=orientation)
            with self.assertRaises(ValueError):
                analyze(self.a)

    def test_comparison(self):
        jpeg(self.a, "black", packet('c:Exposure2012="0" c:Tint="1"'))
        jpeg(self.b, "white", packet('c:Exposure2012="+1"'), (16, 32), 6)
        original = self.a.read_bytes()
        result = compare(self.a, self.b, self.out)
        self.assertEqual(result["changes"], {"Tint": [1, None], "Exposure2012": [0, 1]})
        self.assertEqual(self.a.read_bytes(), original)
        page = self.out.read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE", page + json.dumps(result))
        self.assertNotIn(str(self.root), page)
        self.assertIn('type="range"', page)
        self.assertIn("未记录", page)
        self.assertIn("Exposure2012", page)
        self.assertNotIn("http", page.replace("http-equiv", ""))
        images = previews(page)
        self.assertEqual(len(images), 2)
        colors = []
        for preview in images:
            with Image.open(io.BytesIO(preview)) as image:
                self.assertEqual(image.size, (32, 16))
                self.assertFalse({"xmp", "exif", "icc_profile", "comment"} & image.info.keys())
                colors.append(image.getpixel((0, 0))[0])
        self.assertEqual(sorted(colors), [0, 255])
        with self.assertRaises(FileExistsError):
            compare(self.a, self.b, self.out)
        self.assertEqual(self.out.read_text(encoding="utf-8"), page)

    def test_metadata_not_forwarded(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "PRIVATE-EXIF"
        exif[34853] = {1: "N", 2: (12, 34, 56), 3: "E", 4: (78, 23, 45)}
        Image.new("RGB", (16, 32), "white").save(
            self.a, exif=exif, icc_profile=b"PRIVATE-ICC", dpi=(321, 321)
        )
        segment(self.a, b"\xff\xfe", b"PRIVATE-COMMENT")
        segment(self.a, b"\xff\xed", b"Photoshop 3.0\0PRIVATE-IPTC")
        segment(self.a, b"\xff\xec", b"PRIVATE-APP12")
        embed_xmp(self.a, packet('c:WhiteBalance="PRIVATE-WB" c:Vibrance="+3"'))
        with Image.open(self.a) as source:
            self.assertIn(34853, source.getexif())
            self.assertEqual(source.info["icc_profile"], b"PRIVATE-ICC")
            self.assertEqual(source.info["comment"], b"PRIVATE-COMMENT")
        Image.new("RGB", (32, 16), "white").save(self.b)
        result = compare(self.a, self.b, self.out)
        page = self.out.read_text(encoding="utf-8")
        self.assertEqual(result["changes"], {"Vibrance": [3, None]})
        self.assertNotIn("PRIVATE", page + json.dumps(result))
        images = previews(page)
        self.assertEqual(len(images), 2)
        self.assertEqual(images[0], images[1])
        for raw in images:
            self.assertNotIn(b"PRIVATE", raw)
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual([kind for kind, _ in image.applist], ["APP0"])
                self.assertEqual(image.info["jfif_density"], (1, 1))
                self.assertFalse(image.getexif())

    def test_xmp_scope_and_packaging(self):
        for resource in ('rdf:about="other"', 'rdf:nodeID="other"', 'rdf:ID="other"'):
            self.xmp.write_bytes(packet(f'{resource} c:Tint="25"'))
            self.assertEqual(analyze(self.xmp)["settings"], {})
        value = packet(
            'c:Exposure2012="0.5"',
            '<c:Tint>25<p:author>99</p:author></c:Tint><c:Vibrance rdf:resource="private"/>',
        )
        self.xmp.write_bytes(b'\xef\xbb\xbf<?xpacket begin=""?>' + value + b'<?xpacket end="w"?>')
        self.assertEqual(analyze(self.xmp)["settings"], {"Exposure2012": 0.5})
        jpeg(self.a, "white", value)
        segment(
            self.a,
            b"\xff\xe1",
            b"http://ns.adobe.com/xmp/extension/\0" + packet('c:Tint="72"'),
        )
        self.assertEqual(analyze(self.a)["settings"], {"Exposure2012": 0.5})
        embed_xmp(self.a, packet('c:Tint="72"'))
        with self.assertRaises(ValueError):
            analyze(self.a)

    def test_reject_bad_inputs(self):
        for bad in (
            b"<!DOCTYPE x [<!ENTITY x '1'>]>" + packet('c:Tint="&x;"'),
            packet().decode().encode("utf-16"),
            packet('c:Tint="NaN"'),
            packet('c:Tint="1"', "<c:Tint>2</c:Tint>"),
            packet("", "<p:n>" * 80 + "</p:n>" * 80),
            packet().replace(
                b"</x:xmpmeta>",
                b'<r:RDF xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/></x:xmpmeta>',
            ),
            packet('xmlns:long="' + "x" * 513 + '"'),
            packet('c:Tint="&lt;script&gt;"'),
            b"<wrong/>",
            b"<broken",
            b"x" * (1024**2 + 1),
        ):
            self.xmp.write_bytes(bad)
            with self.assertRaises(ValueError):
                analyze(self.xmp)
        jpeg(self.a, "black", b"<broken")
        with self.assertRaises(ValueError):
            analyze(self.a)
        self.a.write_bytes(b"fake\xff\xd9")
        with self.assertRaises(ValueError):
            analyze(self.a)
        jpeg(self.a, "black")
        jpeg(self.b, "black", size=(1, 1))
        with self.assertRaises(ValueError):
            compare(self.a, self.b, self.out)
        self.assertFalse(self.out.exists())

    def test_hardlink(self):
        jpeg(self.a, "red")
        self.b.hardlink_to(self.a)
        with self.assertRaises(ValueError):
            analyze(self.b)

    def test_symlinks(self):
        jpeg(self.a, "red")
        try:
            self.out.symlink_to(self.root / "absent")
        except OSError:
            self.skipTest("Symlink creation unavailable")
        with self.assertRaises(FileExistsError):
            compare(self.a, self.a, self.out)
        self.assertFalse((self.root / "absent").exists())
        linked = self.root / "linked"
        linked.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            compare(self.a, self.a, linked / "other.html")

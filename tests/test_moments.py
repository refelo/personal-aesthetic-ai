import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

from personal_aesthetic_ai import moments as m


def _chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


# A one-pixel RGB PNG and a synthetic FFmpeg diagnostic. No media or real processes.
PNG = (
    b"\x89PNG\r\n\x1a\n"
    + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    + _chunk(b"IDAT", zlib.compress(b"\0\x12\x34\x56"))
    + _chunk(b"IEND", b"")
)
PTS = (
    b"[Parsed_showinfo_2 @ 0000abcd] config in time_base: 1/1000000, frame_rate: 24/1\n"
    b"[Parsed_showinfo_2 @ 0000abcd] n:   0 pts:1125000 pts_time:1.125 fmt:rgb24\n"
)


class Moments(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(m.subprocess, "run", side_effect=AssertionError("no real process"))
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        example = Path(__file__).resolve().parents[1] / "examples" / "moment.json"
        self.row = json.loads(example.read_text(encoding="utf8"))

    def test_text(self):
        self.assertEqual(m.find_moments(self.state, ""), [])
        self.assertFalse(self.state.exists())
        item = m.save_moment(self.state, self.row)
        self.assertEqual((item["source_s"], item["recording_s"]), (12.48, 67.02))
        self.assertEqual(m.get_moment(self.state, item["id"]), item)
        self.assertEqual(m.find_moments(self.state, "纸船 00:12.480"), [item])
        self.assertEqual(m.save_moment(self.state, self.row, expected=item["id"]), item)
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(self.row, note="另一版"), expected=item["id"])
        m.save_moment(self.state, dict(self.row, project="其他"))
        self.assertEqual(m.find_moments(self.state, "船 复看者", project="剪点练习"), [item])
        self.assertEqual(len(m.find_moments(self.state, "桥", limit=1)), 1)
        with self.assertRaises(ValueError):
            m.frame_bytes(self.state, item["id"])

    def test_input(self):
        for value in [
            True,
            -1,
            float("nan"),
            float("inf"),
            "00:60",
            "1:2",
            "00:00:10:04",
            {},
            10**100,
        ]:
            with self.assertRaises(ValueError):
                m.save_moment(self.state, dict(self.row, source_s=value))
        for name in ["https://example.invalid/a.mov", "../bad.mp4", "//host/bad.mp4"]:
            with self.assertRaises(ValueError):
                m.save_moment(self.state, dict(self.row, source_path=name, preview=True))
        for mid in ["../bad", "moment:" + "../" * 22, None]:
            with self.assertRaises(ValueError):
                m.get_moment(self.state, mid)
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(self.row, preview=1))
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(self.row, source_path="bad.mp4"))
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(self.row, note="一" * 100_000))
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(self.row, capture_s=1, capture_end_s=0))
        with self.assertRaises(ValueError):
            m.save_moment(self.state / "..", self.row)
        with self.assertRaises(ValueError):
            m.save_moment(
                self.state,
                dict(self.row, preview=True, source_path="x.mp4", source_sha256="0" * 64),
            )
        self.assertFalse(self.state.exists())

    def test_no_implicit_file_access(self):
        # The same strings are inert as text; file access needs a valid path and explicit consent.
        item = m.save_moment(
            self.state,
            dict(self.row, source="https://example.invalid", keyframe="//host/shared/image.png"),
        )
        with patch.object(m.os, "open", wraps=os.open) as opened:
            self.assertEqual(m.find_moments(self.state, "example.invalid"), [item])
            with self.assertRaises(ValueError):
                m.frame_bytes(self.state, item["id"])
            self.assertEqual(opened.call_count, 2)
            for call in opened.call_args_list:
                self.assertEqual(call.args[0].parent, self.state / "moments")
        with patch.object(m.os, "open", side_effect=AssertionError("unexpected file read")):
            for path in (
                r"\\host\share\clip.mp4",
                "file:///tmp/file.mp4",
                str(self.root / "a.mp4:extra.mp4"),
                str(self.root / ".." / "outside.mov"),
                str(self.root / "a.m3u8"),
            ):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    m.save_moment(self.state, dict(self.row, preview=True, source_path=path))
            with self.assertRaises(ValueError):
                m.save_moment(self.state, dict(self.row, source_path=str(self.root / "file.mov")))
            with self.assertRaises(ValueError):
                m.hex_marks(Path("//server/share/annotation.json"))

    def test_changed(self):
        item = m.save_moment(self.state, self.row)
        path = next((self.state / "moments").glob("*.json"))
        path.write_text('{"work":"x","note":"x"}', encoding="utf8")
        with self.assertRaises(ValueError):
            m.get_moment(self.state, item["id"])

    def test_search_reports_only_count_and_keeps_valid_notes(self):
        good = m.save_moment(self.state, self.row)
        warnings = ["已有告警"]
        self.assertEqual(m.find_moments(self.state, "", warnings=warnings), [good])
        self.assertEqual(warnings, ["已有告警"])
        for i, payload in enumerate((b"{", b'{"work":"private","note":"changed"}')):
            bad = m.save_moment(self.state, dict(self.row, work=f"private-{i}"))
            path = self.state / "moments" / (bad["id"].split(":")[1] + ".json")
            path.write_bytes(payload)
            with self.assertRaises(ValueError):
                m.get_moment(self.state, bad["id"])
        self.assertEqual(m.find_moments(self.state, "纸船", warnings=warnings, limit=1), [good])
        self.assertEqual(warnings, ["已有告警", "已跳过 2 条无法读取或校验的时码笔记。"])
        with self.assertRaises(ValueError):
            m.find_moments(self.state, "")
        with self.assertRaises(ValueError):
            m.find_moments(self.state, "source_s=1:80", warnings=warnings)

    def test_search_distinguishes_one_unreadable_note_from_directory_failure(self):
        m.save_moment(self.state, self.row)
        warnings = []
        with patch.object(m, "get_moment", side_effect=OSError("private")):
            self.assertEqual(m.find_moments(self.state, "", warnings=warnings), [])
        self.assertEqual(warnings, ["已跳过 1 条无法读取或校验的时码笔记。"])
        with (
            patch.object(Path, "iterdir", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            m.find_moments(self.state, "", warnings=warnings)

    def test_validate_normalizes_without_file_access(self):
        record = dict(
            self.row, work="  作品  ", source_path=str(self.root / "missing.mov"), preview=True
        )
        original = record.copy()
        with (
            patch.object(m.os, "open", side_effect=AssertionError("no open")),
            patch.object(Path, "open", side_effect=AssertionError("no open")),
            patch.object(Path, "stat", side_effect=AssertionError("no stat")),
            patch.object(Path, "lstat", side_effect=AssertionError("no lstat")),
            patch.object(m, "_local", side_effect=AssertionError("no local disk probe")),
        ):
            normalized = m.validate_moment(record)
            self.assertEqual(
                normalized, dict(record, work="作品", source_s=12.48, recording_s=67.02)
            )
            self.assertEqual(record, original)
            for extra in (
                {"unexpected": "private"},
                {"id": "moment:" + "0" * 64},
                {"source_sha256": "1" * 64},
                {"source_s": -1},
                {"note": "x" * 131072},
                {"source_path": "//server/share/a.mov"},
                {"source_path": "relative.mov"},
                {"source_path": "https://example.invalid/a.mov"},
            ):
                with self.assertRaises(ValueError):
                    m.validate_moment(dict(record, **extra))
        self.assertFalse(self.state.exists())

    def test_ffmpeg_rejects_winget_style_link_with_safe_path_hint(self):
        links = self.root / "WinGet" / "Links"
        real = self.root / "bin"
        links.mkdir(parents=True)
        real.mkdir()
        name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        (real / name).write_bytes(b"mock only")
        try:
            (links / name).symlink_to(real / name)
        except OSError:
            self.skipTest("no symlinks")
        with (
            patch.object(m.os, "get_exec_path", return_value=[str(links)]) as search,
            patch.object(m.os, "access", return_value=True) as access,
            patch.object(Path, "resolve", side_effect=AssertionError("no redirect")),
        ):
            with self.assertRaises(OSError) as error:
                m._ffmpeg()
            message = str(error.exception)
            self.assertIn("符号链接", message)
            self.assertIn("实体目录", message)
            self.assertIn("PATH", message)
            if os.name == "nt":
                self.assertIn("WinGet", message)
            self.assertNotIn(str(self.root), message)
            access.assert_not_called()
            search.return_value.append(str(real))
            self.assertEqual(m._ffmpeg(), real / name)

    def test_tampered_target_is_not_opened(self):
        item = m.save_moment(self.state, self.row)
        path = next((self.state / "moments").glob("*.json"))
        row = json.loads(path.read_text(encoding="utf8"))
        row.update(
            preview=True, source_sha256="1" * 64, source_path=str(self.root / "unexpected.mp4")
        )
        path.write_text(json.dumps(row), encoding="utf8")
        with patch.object(m.os, "open", wraps=os.open) as opened:
            with self.assertRaisesRegex(ValueError, "笔记摘要"):
                m.frame_bytes(self.state, item["id"])
            self.assertEqual(opened.call_count, 1)
            self.assertEqual(opened.call_args.args[0], path)

    def test_clock_search_does_not_substitute_recording_for_source(self):
        playback = m.save_moment(self.state, self.row)
        paused = m.save_moment(self.state, dict(self.row, recording_s=12.48, source_s=5))
        rec_only = m.save_moment(
            self.state, {"work": "录屏", "note": "原时间未知", "recording_s": 12.48}
        )
        self.assertEqual(m.find_moments(self.state, "00:12.480"), [playback])
        self.assertEqual(m.find_moments(self.state, "source_s=00:05 recording_s=12.48"), [paused])
        self.assertEqual(m.find_moments(self.state, "录屏 recording_s=00:12.480"), [rec_only])
        self.assertNotIn("source_s", rec_only)
        with self.assertRaises(ValueError):
            m.find_moments(self.state, "source_s=1:80")

    @patch.object(m, "_ffmpeg", return_value=Path("ffmpeg"))
    @patch.object(m.subprocess, "run")
    def test_no_frame_without_matching_pts(self, run, executable):
        source = self.root / "fake.mp4"
        source.write_bytes(b"not a media file")
        item = m.save_moment(
            self.state, dict(self.row, source_path=str(source), preview=True, source_s=1.125)
        )
        for log in (
            b"",
            PTS.replace(b"1125000", b"1125001"),
            PTS.replace(b"1125000", b"NOPTS"),
            PTS.replace(b"1/1000000", b"1/1000"),
            PTS * 2,
        ):
            run.return_value = subprocess.CompletedProcess([], 0, PNG, log)
            with self.subTest(log=log), self.assertRaises(ValueError):
                m.frame_bytes(self.state, item["id"])
        self.assertEqual(run.call_count, 5)

    def test_link(self):
        self.state.mkdir()
        try:
            (self.state / "moments").symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("no symlinks")
        with self.assertRaises(ValueError):
            m.save_moment(self.state, self.row)

    def test_linked_sources(self):
        source, target = self.root / "pick.mov", self.root / "other.mov"
        target.write_bytes(b"mock")
        record = dict(self.row, source_path=str(source), preview=True)
        try:
            source.hardlink_to(target)
        except OSError:
            self.skipTest("no hardlinks")
        with self.assertRaises(ValueError):
            m.save_moment(self.state, record)
        source.unlink()
        source.write_bytes(b"mock")
        item = m.save_moment(self.state, record)
        source.unlink()
        try:
            source.symlink_to(target)
        except OSError:
            self.skipTest("no symlinks")
        with patch.object(m.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                m.frame_bytes(self.state, item["id"])
            run.assert_not_called()

    @patch.object(m, "_ffmpeg", return_value=Path("ffmpeg"))
    @patch.object(m.subprocess, "run")
    def test_fake_frame(self, run, executable):
        source = self.root / "fake.mp4"
        source.write_bytes(b"mock input")
        record = dict(self.row, source_path=str(source), preview=True)
        del record["source_s"]
        with self.assertRaises(ValueError):
            m.save_moment(self.state, record)
        item = m.save_moment(self.state, dict(record, source_s=1.125))
        self.assertNotIn("source_path", item)
        run.assert_not_called()

        def extract(args, **options):
            self.assertEqual(options["stdin"].read(), b"mock input")
            self.assertNotIn("FFREPORT", options["env"])
            self.assertNotIn(str(source), args)
            self.assertNotIn(f"{item['recording_s']:.6f}", args)
            self.assertIn("settb=AVTB,select='eq(pts,1125000)'", args[args.index("-vf") + 1])
            png = PNG[:-12] + _chunk(b"tEXt", b"comment\0private") + PNG[-12:]
            return subprocess.CompletedProcess([], 0, png, PTS)

        run.side_effect = extract
        self.assertEqual(m.frame_bytes(self.state, item["id"]), PNG)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("-ss") + 1], "1.125000")
        self.assertIn("-copyts", args)
        self.assertIn("-start_at_zero", args)
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "fd")
        self.assertEqual(args[args.index("-enable_drefs") + 1], "0")
        self.assertEqual(args[args.index("-use_absolute_path") + 1], "0")
        self.assertEqual(args[args.index("-i") + 1], "fd:")
        self.assertEqual(args[args.index("-frames:v") + 1], "1")
        before = source.stat()
        source.write_bytes(b"mock other")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(source.stat().st_size, before.st_size)
        with self.assertRaises(ValueError):
            m.frame_bytes(self.state, item["id"])
        run.assert_called_once()
        with self.assertRaises(ValueError):
            m.save_moment(self.state, dict(record, source_s=1.125), expected=item["id"])
        new = m.save_moment(self.state, dict(record, source_s=1.125))
        self.assertNotEqual(new["id"], item["id"])
        source.unlink()
        self.assertEqual(m.get_moment(self.state, item["id"]), item)
        self.assertNotIn(str(source), json.dumps(m.find_moments(self.state, "")))
        with self.assertRaises(OSError):
            m.frame_bytes(self.state, new["id"])
        run.assert_called_once()

    @patch.object(m, "_ffmpeg", return_value=Path("ffmpeg"))
    @patch.object(m.subprocess, "run")
    def test_change_during_read(self, run, executable):
        source = self.root / "fake.webm"
        source.write_bytes(b"first")
        item = m.save_moment(
            self.state, dict(self.row, source_path=str(source), preview=True, source_s=1.125)
        )

        def change(args, **options):
            self.assertEqual(args[args.index("-f") + 1], "matroska")
            source.write_bytes(b"other")
            return subprocess.CompletedProcess([], 0, PNG, PTS)

        run.side_effect = change
        with self.assertRaisesRegex(ValueError, "源片已变化"):
            m.frame_bytes(self.state, item["id"])

    @patch.object(m, "_ffmpeg", return_value=Path("ffmpeg"))
    @patch.object(m.subprocess, "run")
    def test_extraction_fails_closed_and_hides_logs(self, run, executable):
        source = self.root / "fake.mov"
        source.write_bytes(b"mock input")
        item = m.save_moment(
            self.state, dict(self.row, source_path=str(source), preview=True, source_s=1.125)
        )
        for code, output in [
            (1, PNG),
            (0, b""),
            (0, PNG[:-1]),
            (0, PNG * 2),
            (0, PNG[:-2] + b"xx"),
        ]:
            run.return_value = subprocess.CompletedProcess(
                [], code, output, PTS + b"private detail"
            )
            with self.assertRaises(ValueError) as error:
                m.frame_bytes(self.state, item["id"])
            self.assertNotIn("private", str(error.exception))
        for error in [subprocess.TimeoutExpired("private", 30), OSError("private")]:
            run.side_effect = error
            with self.assertRaises(OSError) as raised:
                m.frame_bytes(self.state, item["id"])
            self.assertNotIn("private", str(raised.exception))

    def test_hex(self):
        path = self.root / "annotation.json"
        data = {
            "strokes": [{"t0": 1200, "t1": 1300, "pts": [12, 34, 5, 23, 8, 10]}],
            "videoOffsetMs": 500,
            "video": "//host/share/recording.mp4",
            "audio": "../not-a-permission.wav",
            "transcript": "unknown field",
        }
        original = json.dumps({"annotation": data})
        path.write_text(original)
        with (
            patch.object(Path, "iterdir", side_effect=AssertionError("no directory scans")),
            patch.object(m.os, "open", wraps=os.open) as opened,
        ):
            (mark,) = m.hex_marks(path)
            self.assertEqual(opened.call_count, 1)
            self.assertEqual(opened.call_args.args[0], path)
        self.assertEqual(mark["capture_s"], 1.2)
        self.assertEqual(mark["recording_s"], 0.7)
        self.assertNotIn("source_s", mark)
        self.assertNotIn("note", mark)
        self.assertIn("12,8,23,34", mark["mark"])
        self.assertEqual(path.read_text(), original)
        self.assertFalse(self.state.exists())
        del data["videoOffsetMs"]
        path = self.root / "scrawl.json"
        path.write_text(json.dumps(data))
        self.assertNotIn("recording_s", m.hex_marks(path)[0])
        data["strokes"][0]["pts"] = [1]
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            m.hex_marks(path)

    def test_hex_no_clamping_or_guessing(self):
        path = self.root / "annotation.json"
        strokes = [{"t0": 100, "t1": 200}, {"t0": 500, "t1": 510}]
        path.write_text(json.dumps({"strokes": strokes, "videoOffsetMs": 500}))
        early, zero = m.hex_marks(path)
        self.assertEqual(early["capture_s"], 0.1)
        self.assertNotIn("recording_s", early)
        self.assertEqual(zero["recording_s"], 0)
        record = dict(zero, work="测试", speaker="甲", note="暂停时标出")
        item = m.save_moment(self.state, record)
        self.assertNotIn("source_s", item)
        self.assertEqual(m.find_moments(self.state, "00:00"), [])
        self.assertEqual(m.find_moments(self.state, "recording_s=0"), [item])
        with self.assertRaises(ValueError):
            m.save_moment(
                self.state, dict(record, source_path=str(self.root / "unused.mp4"), preview=True)
            )
        path.write_text('{"strokes": [], "strokes": []}')
        with self.assertRaises(ValueError):
            m.hex_marks(path)

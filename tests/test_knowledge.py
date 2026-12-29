import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from personal_aesthetic_ai import knowledge
from personal_aesthetic_ai.knowledge import (
    find,
    get_record,
    link_document,
    save_record,
    unlink_document,
)


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.note = dict(scope="note", title="封面", body="白伞", source="道具表")

    def test_starter_pack_and_read_only_search(self):
        for query, rid in [
            ("轮廓灯", "PK001"),
            ("ＡＳＳＥＴ＿ＩＤ", "PK002"),
            ("手机封面怎么裁", "PK003"),
            ("音画", "PK004"),
            ("反馈", "PK005"),
        ]:
            row = find(self.state, query, limit=1)[0]
            self.assertEqual(row["id"], rid)
            self.assertEqual(row, get_record(self.state, rid))
            self.assertEqual((row["author"], row["license"]), ("refelo", "CC BY 4.0"))
            self.assertTrue(row["conditions"] and row["limits"] and "Agent" in row["source"])
        self.assertFalse(self.state.exists())

    def test_create_deduplicate_and_guard_revision(self):
        row = save_record(self.state, self.note)
        self.assertEqual(save_record(self.state, self.note), row)
        self.assertEqual(find(self.state, "白伞"), [row])
        changed = dict(row, body="红伞")
        with self.assertRaises(ValueError):
            save_record(self.state, changed)
        new = save_record(self.state, changed, expected=row["version"])
        self.assertNotEqual(row["version"], new["version"])
        with self.assertRaises(ValueError):
            save_record(self.state, row, expected=row["version"])
        self.assertEqual(get_record(self.state, row["id"]), new)

    def test_preview_does_not_access_state_and_matches_the_saved_record(self):
        draft = dict(self.note, title=" 封面 ", tags=["白伞", " 白伞 ", "雨天"])
        with patch.object(knowledge, "_store") as store:
            preview = knowledge.validate_record(draft)
            self.assertEqual(preview, knowledge.validate_record(preview))
            store.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertEqual(draft["title"], " 封面 ")
        self.assertEqual(preview["title"], "封面")
        self.assertEqual(preview["tags"], ["白伞", "雨天"])
        self.assertEqual(save_record(self.state, draft), preview)
        revised = knowledge.validate_record(dict(preview, body="蓝伞"))
        self.assertNotEqual(revised["version"], preview["version"])
        self.assertEqual(save_record(self.state, revised, expected=preview["version"]), revised)

    def test_preview_rejects_unknown_fields_without_echoing_input(self):
        for extra in (
            {"unknown_example": "不应回显"},
            {"adopt": True},
            {"confirmed": True},
            {"version": {"unknown_example": "不应回显"}},
            {"tags": [{"unknown_example": "不应回显"}]},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError) as caught:
                knowledge.validate_record(dict(self.note, **extra))
            self.assertNotIn("unknown_example", str(caught.exception))
            self.assertNotIn("不应回显", str(caught.exception))
        self.assertFalse(self.state.exists())

    def test_feedback_confirmation_required_even_for_preview(self):
        feedback = dict(
            self.note,
            scope="feedback",
            project="海报",
            purpose="选图",
            conditions="雨天",
            display=False,
        )
        for extra in ({}, {"confirmed": "true"}, {"confirmed": 1}, {"confirmed": False}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                knowledge.validate_record(dict(feedback, **extra))
        preview = knowledge.validate_record(dict(feedback, confirmed=True))
        self.assertIs(preview["display"], False)
        self.assertIsNone(preview["adopt"])
        self.assertFalse(self.state.exists())

    def test_excerpt_includes_the_matching_chinese_pair(self):
        path = self.root / "story.md"
        path.write_text("# 远景\n" + "浪" * 920 + "小舟", encoding="utf-8")
        link_document(self.state, path, "分镜")
        (row,) = find(self.state, "小舟向西", scopes=["guide"])
        self.assertTrue(row["truncated"])
        self.assertIn("小舟", row["body"])
        self.assertLessEqual(len(row["body"]), 480)

    def test_excerpt_uses_original_offsets_after_unicode_normalization(self):
        for prefix, original, query in [
            ("ﬃ" * 700, "小舟", "小舟"),
            ("㍿" * 700, "Ｓｔｒａße", "STRASSE"),
            ("e\u0301" * 850, "小舟", "小舟向西"),
            ("ß" * 700, "㍿", "株式会社"),
        ]:
            with self.subTest(prefix=prefix[:2], query=query):
                text = prefix + original + "波" * 600
                save_record(self.state, dict(self.note, project=query + prefix[0], body=text))
                (row,) = find(self.state, query, project=query + prefix[0])
                self.assertTrue(row["truncated"])
                self.assertIn(original, row["body"])
                self.assertIn(row["body"], text)
                self.assertLessEqual(len(row["body"]), 480)
                self.assertEqual(get_record(self.state, row["id"])["body"], text)

    def test_original_cards_require_provenance_and_cannot_replace_examples(self):
        for scope in ("method", "opinion"):
            card = dict(self.note, scope=scope, conditions="阴天", limits="仅外景")
            for field in ("conditions", "limits", "source"):
                with self.subTest(scope=scope, field=field), self.assertRaises(ValueError):
                    save_record(self.state, {k: v for k, v in card.items() if k != field})
            with self.assertRaises(ValueError):
                save_record(self.state, dict(card, id="PK001"))
        self.assertFalse(self.state.exists())

    def test_feedback_does_not_predict(self):
        feedback = dict(
            self.note,
            scope="feedback",
            project="插画",
            purpose="构图比较",
            display=True,
            conditions="无雨",
            confirmed=True,
        )
        for key in feedback:
            with self.subTest(key=key), self.assertRaises(ValueError):
                save_record(self.state, {k: v for k, v in feedback.items() if k != key})
        row = save_record(self.state, feedback)
        self.assertIsNone(row["adopt"])
        self.assertFalse(find(self.state, "白伞"))
        self.assertFalse(find(self.state, row["id"], allow_opinions=True))
        with self.assertRaises(ValueError):
            get_record(self.state, row["id"], allow_opinions=True)
        self.assertEqual(get_record(self.state, row["id"], allow_feedback=True), row)
        both = save_record(self.state, dict(row, adopt=False), expected=row["version"])
        self.assertIs(both["display"], True)
        self.assertIs(both["adopt"], False)
        self.assertEqual(find(self.state, "白伞", scopes=["feedback"]), [both])
        self.assertFalse(find(self.state, "白伞", scopes=["feedback"], project="海报"))
        negative = save_record(self.state, dict(feedback, display=None, adopt=False))
        self.assertIsNone(negative["display"])
        self.assertIs(negative["adopt"], False)
        for invalid in [
            {"confirmed": "true"},
            {"confirmed": 1},
            {"confirmed": False},
            {"adopt": 0},
            {"display": "false"},
            {"display": None, "adopt": None},
            {"source": " "},
            {"project": ""},
            {"conditions": ""},
            {"purpose": ""},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                save_record(self.state, dict(feedback, **invalid))

    def test_opinions_require_explicit_enablement(self):
        card = dict(self.note, scope="opinion", conditions="雨季", limits="这次拍摄")
        row = save_record(self.state, card)
        for disabled in (False, None, 1, "true"):
            self.assertFalse(find(self.state, "白伞", allow_opinions=disabled))
            self.assertFalse(
                find(self.state, row["id"], scopes=["opinion"], allow_opinions=disabled)
            )
            with self.assertRaises(ValueError):
                get_record(self.state, row["id"], allow_opinions=disabled, allow_feedback=True)
        self.assertEqual(find(self.state, "白伞", allow_opinions=True), [row])
        self.assertEqual(get_record(self.state, row["id"], allow_opinions=True), row)
        self.assertFalse(find(self.state, "白伞", scopes=["note"], allow_opinions=True))
        self.assertFalse(find(self.state, "白伞", scopes=["feedback"], allow_opinions=True))

    def test_filters_never_broaden_an_empty_scope(self):
        note = save_record(self.state, dict(self.note, project="插画"))
        path = self.root / "outline.md"
        path.write_text("# 取景\n白伞", encoding="utf-8")
        link_document(self.state, path, "电影")
        with patch("personal_aesthetic_ai.knowledge._read_document") as reader:
            self.assertFalse(find(self.state, "白伞", scopes=[]))
            self.assertFalse(find(self.state, "白伞", scopes=["opinion"]))
            self.assertFalse(find(self.state, "白伞", project="未知项目"))
            self.assertFalse(find(self.state, "轮廓灯", project="插画"))
            self.assertFalse(find(self.state, "轮廓灯", scopes=["note"]))
            self.assertEqual(find(self.state, "白伞", scopes=["note", "opinion"]), [note])
            self.assertEqual(find(self.state, "白伞", project="插画"), [note])
            for bad in (
                {"project": " "},
                {"scopes": "note"},
                {"scopes": ["note", "all"]},
                {"limit": 0},
                {"limit": True},
            ):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    find(self.state, "白伞", **bad)
            reader.assert_not_called()

    def test_document_origin_version_and_detach(self):
        path = self.root / "plan.md"
        text = "# 首页\n```\n## 示例\n```\n## 雨天\n" + "甲" * 700 + "白伞"
        path.write_text(text, encoding="utf-8")
        doc = link_document(self.state, path, "网页")
        self.assertEqual(link_document(self.state, path, "网页"), doc)
        link_document(self.state, path, "短片", scope="project")
        self.assertEqual(len(find(self.state, "白伞")), 2)
        (row,) = find(self.state, "白伞", project="网页")
        self.assertEqual((row["title"], row["line"], row["version"]), ("雨天", 5, doc["version"]))
        self.assertIn("白伞", row["body"])
        self.assertTrue(row["truncated"])
        self.assertIn("甲" * 700, get_record(self.state, row["id"])["body"])
        self.assertEqual(get_record(self.state, doc["id"])["body"], text)
        path.write_text("# 新稿\n红伞", encoding="utf-8")
        self.assertFalse(find(self.state, "红伞"))
        with self.assertRaises(ValueError):
            get_record(self.state, doc["id"])
        self.assertEqual(link_document(self.state, path, "网页")["id"], doc["id"])
        with self.assertRaises(ValueError):
            get_record(self.state, row["id"])
        with self.assertRaises(ValueError):
            unlink_document(self.state, row["id"])
        unlink_document(self.state, doc["id"])
        self.assertEqual(path.read_text(encoding="utf-8"), "# 新稿\n红伞")
        self.assertFalse(find(self.state, "红伞"))

    def test_warnings_only_for_requested_documents_and_without_source_text(self):
        note = save_record(self.state, dict(self.note, project="甲"))
        path = self.root / "plan.md"
        path.write_text("白伞", encoding="utf-8")
        doc = link_document(self.state, path, "甲")
        other = link_document(self.state, path, "乙")
        warnings = ["先前警告"]
        path.write_text("# 私密\n更改后的内容", encoding="utf-8")
        self.assertEqual(find(self.state, "白伞", scopes=["note"], warnings=warnings), [note])
        self.assertEqual(warnings, ["先前警告"])
        self.assertEqual(find(self.state, "白伞", project="甲", warnings=warnings), [note])
        self.assertEqual(len(warnings), 2)
        self.assertIn(doc["id"], warnings[1])
        self.assertIn("版本", warnings[1])
        self.assertNotIn(other["id"], warnings[1])
        self.assertNotIn("更改后的内容", warnings[1])
        self.assertNotIn(str(path), warnings[1])
        path.unlink()
        self.assertFalse(find(self.state, "白伞", project="乙", warnings=warnings))
        self.assertIn(other["id"], warnings[-1])
        self.assertNotIn(str(path), warnings[-1])
        self.assertEqual(find(self.state, "白伞"), [note])
        with self.assertRaises(OSError):
            get_record(self.state, doc["id"])

    def test_invalid_registration_does_not_open_a_substituted_path(self):
        path = self.root / "plan.md"
        path.write_text("白伞", encoding="utf-8")
        doc = link_document(self.state, path, "网页")
        with closing(sqlite3.connect(self.state / "knowledge.sqlite3")) as db, db:
            db.execute("UPDATE entries SET data=replace(data, 'plan.md', 'other.md')")
        warnings = []
        with patch.object(knowledge, "_read_document") as reader:
            self.assertFalse(find(self.state, "白伞", warnings=warnings))
            self.assertIn(doc["id"], warnings[0])
            with self.assertRaises(ValueError):
                get_record(self.state, doc["id"])
            reader.assert_not_called()

    def test_only_macos_system_temp_prefix_is_exempt(self):
        base = PurePosixPath("/private/var/folders/ab/1234567890/T")
        # Simulate the macOS path shape without touching any system directories.
        with patch.object(knowledge, "_check_path", side_effect=FileNotFoundError):
            with patch("sys.platform", "darwin"):
                with self.assertRaises(FileNotFoundError):
                    knowledge._read_document(base / "example" / "guide.md")
                for path in (
                    base / "private" / "guide.md",
                    base / "private.md",
                    base / ".hidden" / "guide.md",
                    base.parent / "C" / "guide.md",
                    PurePosixPath("/private/var/other/ab/1234567890/T/guide.md"),
                    PurePosixPath("/other/private/var/folders/ab/1234567890/T/guide.md"),
                ):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        knowledge._read_document(path)
            with patch("sys.platform", "linux"), self.assertRaises(ValueError):
                knowledge._read_document(base / "guide.md")

    def test_read_wal_mode_database_without_creating_sidecars(self):
        row = save_record(self.state, self.note)
        path = self.state / "knowledge.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        before = path.read_bytes()
        self.assertEqual(list(self.state.iterdir()), [path])
        self.assertEqual(find(self.state, "白伞"), [row])
        self.assertEqual(get_record(self.state, row["id"]), row)
        self.assertEqual(list(self.state.iterdir()), [path])
        self.assertEqual(path.read_bytes(), before)

    def test_sqlite_restricts_schema_and_queries(self):
        save_record(self.state, self.note)
        for write in (True, False):
            with self.subTest(write=write), knowledge._store(self.state, write=write) as db:
                self.assertEqual(db.execute("PRAGMA trusted_schema").fetchone(), (0,))
                if not write:
                    self.assertEqual(db.execute("PRAGMA query_only").fetchone(), (1,))

    def test_read_does_not_ignore_uncheckpointed_changes(self):
        save_record(self.state, self.note)
        with closing(sqlite3.connect(self.state / "knowledge.sqlite3")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("DELETE FROM entries")
            db.commit()
            with self.assertRaises(OSError):
                find(self.state, "白伞")
        self.assertFalse(find(self.state, "白伞"))

    def test_invalid_sources(self):
        for name, data in [
            ("AGENTS.md", "资料"),
            ("a.txt", "字"),
            ("private.md", "资料"),
            ("credentials.md", "资料"),
            ("隐私资料.md", "资料"),
            ("课程讲义.md", "资料"),
            ("SKILL.md", "资料"),
            ("logs.md", "资料"),
            (".hidden.md", "资料"),
            ("a.md", "\x00"),
            ("b.md", "token: fake"),
            ("c.md", "a" * 1048577),
        ]:
            path = self.root / name
            path.write_text(data, encoding="utf-8")
            with self.subTest(name=name), self.assertRaises(ValueError):
                link_document(self.state, path, "测试")
        self.assertFalse(self.state.exists())

    def test_private_fragments_reject_the_whole_document(self):
        path = self.root / "guide.md"
        for fragment in [
            "## 私密记录\n样例",
            "## 不公开\n样例",
            "## 联系方式\n样例",
            "## Private notes\nsample",
            "## 直接反馈\n样例",
            "## 作者观点\n样例",
            "**API Key**：synthetic-example",
            '```json\n{"password": "test-only-synthetic-example"}\n```',
            "Authorization: Bearer synthetic-example",
            "contact@example.invalid",
            "https://example.invalid/?token=synthetic-example",
            "---\nprivate: true\n---",
        ]:
            path.write_text("# 拍摄计划\n白伞\n\n" + fragment, encoding="utf-8")
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                link_document(self.state, path, "网页")
        self.assertFalse(self.state.exists())

    def test_html_comments_and_metadata_not_returned(self):
        path = self.root / "guide.md"
        text = "---\neditor: 隐藏甲\n---\n# 雨景\n白伞<!-- 隐藏乙\n## 隐藏丙\n-->\n## 置景\n蓝布\n"
        path.write_text(text, encoding="utf-8")
        doc = link_document(self.state, path, "网页")
        self.assertFalse(find(self.state, "隐藏", scopes=["guide"]))
        (row,) = find(self.state, "白伞", scopes=["guide"])
        self.assertEqual((row["line"], row["title"]), (4, "雨景"))
        self.assertNotIn("隐藏", str(row))
        self.assertNotIn("蓝布", get_record(self.state, row["id"])["body"])
        self.assertNotIn("隐藏", get_record(self.state, doc["id"])["body"])
        self.assertEqual(find(self.state, "蓝布", scopes=["guide"])[0]["line"], 8)
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertNotIn("白伞".encode(), (self.state / "knowledge.sqlite3").read_bytes())
        path.write_text(text + "\n## 隐私\n隐藏丁", encoding="utf-8")
        self.assertFalse(find(self.state, "白伞", scopes=["guide"]))
        with self.assertRaises(ValueError):
            get_record(self.state, doc["id"])
        with self.assertRaises(ValueError):
            link_document(self.state, path, "网页")
        unlink_document(self.state, row["id"])

    def test_path_names_do_not_match_unrelated_sections(self):
        folder = self.root / "琥珀伞"
        folder.mkdir()
        path = folder / "guide.md"
        path.write_text("# 服装\n琥珀伞\n## 置景\n海报", encoding="utf-8")
        link_document(self.state, path, "琥珀伞", scope="project")
        (row,) = find(self.state, "琥珀伞", scopes=["project"])
        self.assertEqual(row["title"], "服装")
        self.assertNotIn("海报", row["body"])
        path.unlink()
        self.assertFalse(find(self.state, "琥珀伞", scopes=["project"]))
        unlink_document(self.state, row["id"])

    def test_state_hardlink_is_not_opened(self):
        self.state.mkdir()
        unrelated = self.root / "unrelated"
        unrelated.write_bytes(b"unchanged")
        (self.state / "knowledge.sqlite3").hardlink_to(unrelated)
        with self.assertRaises(ValueError):
            save_record(self.state, self.note)
        self.assertEqual(unrelated.read_bytes(), b"unchanged")

    def test_replaced_with_hardlink(self):
        path = self.root / "brief.md"
        path.write_text("白伞", encoding="utf-8")
        doc = link_document(self.state, path, "网页")
        (self.root / "other.md").hardlink_to(path)
        with self.assertRaises(ValueError):
            get_record(self.state, doc["id"])
        self.assertFalse(find(self.state, "白伞"))
        unlink_document(self.state, doc["id"])

"""Queries never use stale votes or send data when no live candidate can match."""

from contextlib import closing
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from personal_aesthetic_ai import index, notes, sources, vectors
from personal_aesthetic_ai.catalog import Catalog
from personal_aesthetic_ai.project import Project
from personal_aesthetic_ai.search import Search
from tests.test_workflow import jpeg


class RankingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.lib = self.root / "library"
        self.a = self.lib / "a_lamp.jpg"
        self.b = self.lib / "b_lamp_night.jpg"
        jpeg(self.a, "red")
        jpeg(self.b, "blue")
        self.red = self.root / "reference.jpg"
        jpeg(self.red, "red")
        self.project = Project(self.root)
        self.main = self.project.add("main", "folder", self.lib)
        self.paid = {"provider": "voyage", "allow_online": True, "max_requests": 4}

    def query(self, *args, **kwargs):
        return Search(Catalog(self.project)).query(*args, **kwargs)

    def test_old_annotations_cannot_change_exclusions_or_order(self):
        old = self.query("a_lamp")["results"][0]["asset_id"]
        notes.save_note(self.project.state, old, text="lamp night moon")
        jpeg(self.a, "green")
        self.assertEqual(self.query("lamp night", limit=1)["results"][0]["path"], self.b.name)
        self.assertEqual(len(self.query("lamp -moon")["results"]), 2)
        self.assertFalse(self.query("moon")["results"])

    def test_equal_notes_only_verify_the_winning_prefix(self):
        for i in range(34):
            jpeg(self.lib / f"extra{i:02d}.jpg", "green")
        rows = Catalog(self.project).pending(limit=40)["results"]
        for row in rows:
            notes.save_note(self.project.state, row["asset_id"], text="窗边")
        with patch.object(sources, "_read", wraps=sources._read) as read:
            result = self.query("窗边", limit=2)
        self.assertEqual(
            [r["asset_id"] for r in result["results"]], [r["asset_id"] for r in rows[:2]]
        )
        self.assertEqual(read.call_count, 2)
        # Exclusions still require the current identity of every possible match.
        jpeg(self.b, "green")
        (self.lib / "extra01.jpg").write_bytes(b"broken image")
        remaining = self.query("jpg -窗边")["results"]
        self.assertEqual([r["path"] for r in remaining], [self.b.name])
        self.assertNotEqual(remaining[0]["asset_id"], rows[1]["asset_id"])

    def test_single_word_limit_respects_stale_notes_exclusions_and_later_stronger_hits(self):
        jpeg(self.lib / "c.jpg", "purple")
        jpeg(self.lib / "d.jpg", "yellow")
        a, b, c, d = [row["asset_id"] for row in Catalog(self.project).pending()["results"]]
        for ref, text in ((a, "光" * 8), (b, "光" * 7), (c, "光"), (d, "光光")):
            notes.save_note(self.project.state, ref, text=text)
        jpeg(self.a, "green")
        current = self.query("a_lamp")["results"][0]["asset_id"]
        notes.save_note(self.project.state, current, text="光", author="user")
        best = self.query("光", limit=1, exclude_ids=[b])["results"]
        self.assertEqual([r["asset_id"] for r in best], [d])
        tied = self.query("光", limit=2, exclude_ids=[b])["results"]
        self.assertEqual([r["asset_id"] for r in tied], [d, current])

    def test_later_note_and_filename_both_count_towards_the_bound(self):
        jpeg(self.lib / "z_lamp_lamp.jpg", "purple")
        rows = Catalog(self.project).pending()["results"]
        notes.save_note(self.project.state, rows[0]["asset_id"], text="lamp lamp")
        notes.save_note(self.project.state, rows[2]["asset_id"], text="ＬＡＭＰ")
        self.assertEqual(self.query("lamp", limit=1)["results"][0]["path"], "z_lamp_lamp.jpg")

    def test_multi_term_match_reuses_only_this_querys_verified_identity(self):
        ref = self.query("a_lamp")["results"][0]["asset_id"]
        notes.save_note(self.project.state, ref, text="门框 倒影")
        search = Search(Catalog(self.project))
        with patch.object(sources, "_read", wraps=sources._read) as read:
            rows = search.query("倒影|窗边 门框")["results"]
        self.assertEqual([r["asset_id"] for r in rows], [ref])
        self.assertEqual(read.call_count, 1)
        jpeg(self.a, "purple")
        self.assertFalse(search.query("倒影|窗边 门框")["results"])
        self.assertEqual(len(search.query("lamp -门框")["results"]), 2)

    def test_scoped_notes_do_not_open_other_or_revoked_originals(self):
        other = self.root / "other"
        jpeg(other / "lamp.jpg", "red")
        self.project.add("alt", "folder", other)
        for name in ("main", "alt"):
            ref = Catalog(self.project, [name]).pending(limit=1)["results"][0]["asset_id"]
            notes.save_note(self.project.state, ref, text="窗边")
        search = Search(Catalog(self.project, ["main"]))
        with patch.object(sources, "_read", wraps=sources._read) as read:
            self.assertEqual(search.query("窗边")["results"][0]["source"], "main")
            self.assertEqual([c.args[0] for c in read.call_args_list], [self.a])
        self.project.change("main", preview=None)
        with patch.object(sources, "_read", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                search.query("窗边")

    def test_revocation_during_note_verification_stops_results(self):
        ref = self.query("a_lamp")["results"][0]["asset_id"]
        notes.save_note(self.project.state, ref, text="窗边")
        read = sources._read

        def revoke(*args, **kwargs):
            data = read(*args, **kwargs)
            self.project.change("main", preview=None)
            return data

        with patch.object(sources, "_read", side_effect=revoke):
            with self.assertRaisesRegex(ValueError, "许可已更改"):
                self.query("窗边")

    def test_partial_index_does_not_bury_the_only_complete_text_match(self):
        index.build_index(self.project, "main", limit=1)
        for change in (True, False):
            if change:
                jpeg(self.a, "green")
            else:
                index.build_index(self.project, "main", limit=1, rebuild=True)
            res = self.query("lamp night", image=self.red)
            self.assertEqual(res["results"][0]["path"], self.b.name)
            self.assertEqual(res["effective_route"], "metadata" if change else "hybrid")
            self.assertTrue(res["warnings"])

    def test_full_index_retracts_stale_rank_before_fusion(self):
        index.build_index(self.project, "main")
        jpeg(self.a, "green")
        rows = self.query("lamp night", image=self.red, limit=1)["results"]
        self.assertEqual(rows[0]["path"], self.b.name)
        self.assertIn("similarity", rows[0])
        self.assertFalse(self.query("-night", image=self.red)["results"])

    def test_nonparticipating_model_not_loaded(self):
        alt = self.root / "alt"
        jpeg(alt / "skip.jpg", "green")
        self.project.add("other", "folder", alt)

        def model(provider, *, model_path, **kwargs):
            return SimpleNamespace(
                identity=f"clip:{model_path}", image=lambda _: [1.0, 0.0], text=lambda _: [1.0, 0.0]
            )

        with patch.object(vectors, "make_encoder", model):
            index.build_index(self.project, "main", provider="clip", model_path="A")
            index.build_index(self.project, "other", provider="clip", model_path="B")
            with self.assertRaises(ValueError):
                self.query("lamp", provider="clip", model_path="A")
            self.assertTrue(self.query("lamp -skip", provider="clip", model_path="A")["results"])
            alt.rename(self.root / "unmounted")
            self.assertTrue(self.query("lamp", provider="clip", model_path="A")["results"])

    def test_no_paid_queries_for_absent_uncovered_or_corrupt_candidates(self):
        with patch.object(vectors._Voyage, "_send", return_value=[1.0] + [0.0] * 1023) as post:
            index.build_index(self.project, "main", limit=1, **self.paid)
            post.reset_mock()
            self.assertFalse(
                self.query("lamp", tags=["absent"], image=self.red, **self.paid)["results"]
            )
            res = self.query("lamp -a_lamp", **self.paid)
            self.assertEqual(res["effective_route"], "metadata")
            path = index._path(self.project, self.main, "voyage")
            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE images SET embedding = zeroblob(length(embedding))")
                db.commit()
            with self.assertRaises(ValueError):
                self.query("lamp", **self.paid)
            post.assert_not_called()

    def test_interrupted_paid_index_reuses_prior_success(self):
        value = [1.0] + [0.0] * 1023
        with patch.object(
            vectors._Voyage, "_send", side_effect=[value, ValueError("service unavailable")]
        ) as post:
            with self.assertRaises(ValueError):
                index.build_index(self.project, "main", **self.paid)
            self.assertEqual(post.call_count, 2)
        with patch.object(vectors._Voyage, "_send", return_value=value) as post:
            result = index.build_index(self.project, "main", **self.paid)
            post.assert_called_once()
            self.assertEqual(result["reused"], 1)
            self.assertEqual(result["indexed"], 2)

    def test_revocation_during_online_search_blocks_the_next_call(self):
        vector = [1.0] + [0.0] * 1023
        with patch.object(vectors._Voyage, "_send", return_value=vector):
            index.build_index(self.project, "main", **self.paid)

        def revoke(*args):
            self.project.change("main", preview=None)
            return vector

        with patch.object(vectors._Voyage, "_send", side_effect=revoke) as post:
            with self.assertRaisesRegex(ValueError, "许可已更改"):
                self.query("lamp", image=self.red, **self.paid)
            self.assertEqual(post.call_count, 1)

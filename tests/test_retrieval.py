"""Queries never use stale votes or send data when no live candidate can match."""

from contextlib import closing
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from personal_aesthetic_ai import index, notes, vectors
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

"""Offline tests for the monthly page-view refresh (no Commons access needed).

    py -m unittest tests.test_refresh_views
"""
import asyncio
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_snapshot  # noqa: E402
import refresh_views  # noqa: E402


def make_snap():
    pool = [{"title": f"File:Img{i}.jpg", "country": "Kenya"} for i in range(30)]
    pool += [{"title": "File:Clip.webm", "country": "Ghana"}, {"title": "File:Img0.jpg", "country": "Ghana"}]
    return {
        "year": 2020, "generated_at": "2026-12-11T00:00:00+00:00", "sample_total_views": 1000,
        "contributors_count": 7, "contributors": ["A", "B"], "winners": [{"title": "File:Img3.jpg", "thumb": "w3", "author": "Ann", "license": "CC0", "prize": "1st", "usage": [], "core_usage_count": 0},
                    {"title": "File:Img5.jpg", "prize": "2nd", "usage": [], "core_usage_count": 0}],
        "countries": [{"name": "Kenya", "count": 30}], "usage": {"files_used_count": 4, "total_usage_entries": 2, "legacy_key": "kept"}, "total_submissions": 31,
        "top_viewed": [{"title": "File:Img1.jpg", "thumb": "t1", "author": "Bob", "license": "CC BY-SA 4.0", "total_views": 50}],
        "sample_pool": pool,
    }


class FakeClient(fetch_snapshot.CommonsClient):
    views = {}
    fail = set()
    calls = 0

    async def pageviews(self, title, year):
        FakeClient.calls += 1
        if title in self.fail:
            self.failed_commons.add(title)
            return 0
        self.cache[f"u|{title}"] = self.views[title]
        return self.views[title]

    async def globalusage_detailed_bulk(self, titles):
        return {"File:Img5.jpg": [{"wiki": "enwiki", "title": "X"}], "File:Img0.jpg": [{"wiki": "frwiki", "title": "Y"}]}

    async def thumbnails_bulk(self, titles, width=400):
        return {t: "new-thumb" for t in titles}

    async def metadata_bulk(self, titles):
        return {t: {"author": "Fetched", "license": "CC BY 4.0"} for t in titles}


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "2020.json"
        self.path.write_text(json.dumps(make_snap()), encoding="utf-8")
        FakeClient.views = {f"File:Img{i}.jpg": 100 + i for i in range(30)}
        FakeClient.views["File:Clip.webm"] = 7
        FakeClient.fail = set()
        FakeClient.calls = 0
        refresh_views.CommonsClient = FakeClient
        refresh_views.asyncio.sleep = self._nosleep

    @staticmethod
    async def _nosleep(_):
        return None

    def run_refresh(self):
        args = Namespace(cache_dir=self.tmp / "cache", concurrency=2, max_fail=0.001)
        return asyncio.run(refresh_views.refresh_one(self.path, None, args))

    def test_only_view_and_usage_fields_change(self):
        before = json.loads(self.path.read_text())
        self.assertTrue(self.run_refresh())
        after = json.loads(self.path.read_text())
        expected_total = sum(100 + i for i in range(30)) + 7  # Img0 counted once
        self.assertEqual(after["sample_total_views"], expected_total)
        self.assertEqual(after["top_viewed"][0]["title"], "File:Img29.jpg")
        self.assertEqual(len(after["top_viewed"]), 20)
        self.assertEqual([r["title"] for r in after["top_viewed_useful"]], ["File:Img5.jpg", "File:Img0.jpg"])
        self.assertEqual(after["top_media"]["video"][0]["title"], "File:Clip.webm")
        self.assertIn("views_refreshed_at", after)
        for k in ("generated_at", "contributors", "contributors_count", "countries", "sample_pool", "total_submissions"):
            self.assertEqual(after[k], before[k], k)
        # usage summary refreshed (Img0 on frwiki, Img5 on enwiki), unknown keys kept
        self.assertEqual(after["usage"]["files_used_count"], 2)
        self.assertEqual(after["usage"]["total_usage_entries"], 2)
        self.assertEqual(after["usage"]["files_used_percentage"], round(2 / 31 * 100, 2))
        self.assertEqual(after["usage"]["legacy_key"], "kept")
        self.assertIn("usage_refreshed_at", after)
        # winners: same list and details, only their usage refreshed
        self.assertEqual([(w["title"], w["prize"]) for w in after["winners"]], [(w["title"], w["prize"]) for w in before["winners"]])
        self.assertEqual(after["winners"][0]["thumb"], "w3")
        self.assertEqual(after["winners"][1]["usage"], [{"wiki": "enwiki", "title": "X"}])
        self.assertEqual(after["winners"][1]["core_usage_count"], 1)
        self.assertEqual(after["winners"][0]["core_usage_count"], 0)

    def test_reuses_stored_details(self):
        FakeClient.views["File:Img1.jpg"] = 10_000
        FakeClient.views["File:Img3.jpg"] = 9_000
        self.run_refresh()
        after = json.loads(self.path.read_text())
        top = {r["title"]: r for r in after["top_viewed"]}
        self.assertEqual((top["File:Img1.jpg"]["thumb"], top["File:Img1.jpg"]["author"]), ("t1", "Bob"))
        self.assertEqual(top["File:Img3.jpg"]["license"], "CC0")
        self.assertEqual((top["File:Img29.jpg"]["thumb"], top["File:Img29.jpg"]["author"]), ("new-thumb", "Fetched"))

    def test_failures_leave_file_untouched(self):
        FakeClient.fail = {"File:Img2.jpg"}
        before = self.path.read_text()
        self.assertFalse(self.run_refresh())
        self.assertEqual(self.path.read_text(), before)

    def test_drop_in_total_is_rejected(self):
        snap = make_snap()
        snap["sample_total_views"] = 10_000_000
        self.path.write_text(json.dumps(snap))
        self.assertFalse(self.run_refresh())
        self.assertEqual(json.loads(self.path.read_text())["sample_total_views"], 10_000_000)

    def test_big_usage_drop_is_rejected(self):
        snap = make_snap()
        snap["usage"]["total_usage_entries"] = 500
        self.path.write_text(json.dumps(snap))
        self.assertFalse(self.run_refresh())
        self.assertEqual(json.loads(self.path.read_text())["usage"]["total_usage_entries"], 500)

    def test_rerun_resumes_from_cache(self):
        FakeClient.fail = {"File:Img2.jpg"}
        self.run_refresh()
        FakeClient.fail = set()
        FakeClient.calls = 0
        self.assertTrue(self.run_refresh())
        self.assertEqual(FakeClient.calls, 1)  # only the file that failed is looked up again


if __name__ == "__main__":
    unittest.main()

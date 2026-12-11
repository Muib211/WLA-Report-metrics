"""Offline tests for original-uploader attribution (no Commons access needed).

    py -m unittest tests.test_uploaders
"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from datetime import datetime  # noqa: E402
from fetch_snapshot import CommonsClient, first_upload, split_late_uploads  # noqa: E402


class FakeClient(CommonsClient):
    """CommonsClient whose get_json returns canned API responses, recording each request."""

    def __init__(self, responses):
        super().__init__(session=None, concurrency=2)
        self.responses = responses
        self.calls = []

    async def get_json(self, params, base=None):
        self.calls.append(dict(params))
        return self.responses(params)


class FirstUploadTest(unittest.TestCase):
    def test_oldest_version_wins(self):
        infos = [  # API order: newest first
            {"user": "Atibrarian", "timestamp": "2021-03-01T10:00:00Z"},
            {"user": "Photographer", "timestamp": "2015-10-05T09:00:00Z"},
        ]
        r = first_upload(infos)
        self.assertEqual(r["user"], "Photographer")
        self.assertEqual(r["timestamp"], "2015-10-05T09:00:00Z")
        self.assertEqual(r["latest_user"], "Atibrarian")

    def test_hidden_user_skipped(self):
        infos = [{"user": "B", "timestamp": "2020-01-01T00:00:00Z"},
                 {"userhidden": "", "timestamp": "2015-01-01T00:00:00Z"}]
        self.assertEqual(first_upload(infos)["user"], "B")

    def test_empty(self):
        self.assertIsNone(first_upload([]))
        self.assertIsNone(first_upload(None))


class UploadersBulkTest(unittest.TestCase):
    def test_batch_and_continuation(self):
        def responses(p):
            self.assertEqual(p["prop"], "imageinfo")
            self.assertEqual(p["iilimit"], "max")
            if "iicontinue" not in p:
                return {
                    "continue": {"iicontinue": "File:A.jpg|20190101000000", "continue": "||"},
                    "query": {"pages": {
                        "1": {"title": "File:A.jpg", "imageinfo": [
                            {"user": "Atibrarian", "timestamp": "2021-03-01T10:00:00Z"}]},
                        "2": {"title": "File:B.jpg", "imageinfo": [
                            {"user": "Solo", "timestamp": "2016-09-01T10:00:00Z"}]},
                        "3": {"title": "File:Missing.jpg", "missing": ""},
                    }},
                }
            self.assertEqual(p["continue"], "||")
            return {"query": {"pages": {
                "1": {"title": "File:A.jpg", "imageinfo": [
                    {"user": "Original", "timestamp": "2015-10-05T09:00:00Z"}]},
            }}}

        c = FakeClient(responses)
        out = asyncio.run(c.uploaders_bulk(["File:A.jpg", "File:B.jpg", "File:Missing.jpg"]))
        self.assertEqual(out["File:A.jpg"]["user"], "Original")
        self.assertEqual(out["File:A.jpg"]["timestamp"], "2015-10-05T09:00:00Z")
        self.assertEqual(out["File:A.jpg"]["latest_user"], "Atibrarian")
        self.assertEqual(out["File:B.jpg"]["user"], "Solo")
        self.assertNotIn("File:Missing.jpg", out)
        self.assertEqual(len(c.calls), 2)

    def test_batches_of_50(self):
        titles = [f"File:{i}.jpg" for i in range(120)]

        def responses(p):
            return {"query": {"pages": {t: {"title": t, "imageinfo": [{"user": "U", "timestamp": "2016-01-01T00:00:00Z"}]}
                                        for t in p["titles"].split("|")}}}
        c = FakeClient(responses)
        out = asyncio.run(c.uploaders_bulk(titles))
        self.assertEqual(len(out), 120)
        self.assertEqual(len(c.calls), 3)

    def test_failed_request_gives_nothing(self):
        c = FakeClient(lambda p: {})
        self.assertEqual(asyncio.run(c.uploaders_bulk(["File:A.jpg"])), {})


class LateUploadsTest(unittest.TestCase):
    def test_late_files_not_credited(self):
        # Real case: 2015 Nigeria files first uploaded by Atibrarian in January 2022.
        info = {
            "File:Chizi.jpg": {"user": "Thompson success", "timestamp": "2015-10-02T07:55:55Z"},
            "File:Kwara Mall.JPG": {"user": "Jamie Tubers", "timestamp": "2015-09-20T18:12:21Z"},
            "File:Late judge upload.jpg": {"user": "X", "timestamp": "2016-01-15T00:00:00Z"},
            "File:Abia state-contingent.jpg": {"user": "Atibrarian", "timestamp": "2022-01-07T09:02:06Z"},
            "File:No date.jpg": {"user": "Y"},
        }
        end = datetime(2015, 11, 30, 23, 59, 59)
        credited, late = split_late_uploads(info, end)
        self.assertEqual(set(late), {"File:Abia state-contingent.jpg"})
        self.assertIn("File:Late judge upload.jpg", credited)  # within the 60-day grace
        self.assertIn("File:Kwara Mall.JPG", credited)  # before the start is fine
        self.assertIn("File:No date.jpg", credited)

    def test_no_window_keeps_everything(self):
        info = {"File:A.jpg": {"user": "A", "timestamp": "2030-01-01T00:00:00Z"}}
        self.assertEqual(split_late_uploads(info, None), (info, {}))


if __name__ == "__main__":
    unittest.main()

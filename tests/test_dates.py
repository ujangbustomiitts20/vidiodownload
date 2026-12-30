from copy import deepcopy
from datetime import datetime
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from media import date_filters, matches_date
from worker import entry, instagram_entries, scan


class DatesTest(unittest.TestCase):
    def test_validation_and_inclusive_boundaries(self):
        config = date_filters({"date_from": "2026-10-01", "date_to": "2026-10-31"})
        self.assertTrue(config["include_dates"])
        for day in ["2026-10-01", "2026-10-31"]:
            self.assertTrue(matches_date({"upload_date": day}, config))
        for day in [None, "2026-09-30", "2026-11-01"]:
            self.assertFalse(matches_date({"upload_date": day}, config))
        for payload in [{"date_from": "2026-02-30"}, {"date_to": "20261001"}, {"date_from": []},
                        {"date_from": "2026-11-01", "date_to": "2026-10-01"}, {"include_dates": "yes"}]:
            with self.assertRaises(ValueError):
                date_filters(payload)

    def test_upload_dates_come_from_platform_metadata(self):
        base = {"id": "video", "url": "https://youtu.be/video", "title": "Clip"}
        self.assertEqual(entry({**base, "upload_date": "20261005"}, "YouTube")["upload_date"], "2026-10-05")
        self.assertIsNone(entry({**base, "upload_date": "20260230"}, "YouTube")["upload_date"])
        self.assertIsNone(entry(base, "YouTube")["upload_date"])
        post = SimpleNamespace(date_utc=datetime(2025, 3, 2, 12), is_video=True, url="https://cdn.example/thumb.jpg", shortcode="ABC", caption="Clip")
        self.assertEqual(next(instagram_entries(post, "test"))["upload_date"], "2025-03-02")

    def test_filtered_scan_reads_past_new_videos_and_limit_counts_matches(self):
        config = {"operation": "scan", "url": "https://youtube.com/playlist?list=TEST", "platform": "YouTube", "limit": 2,
                  "mode": "auto", **date_filters({"date_to": "2025-12-31"})}
        raw = [{"id": "new", "url": "new", "upload_date": "20261001"}, {"id": "old1", "url": "old1", "upload_date": "20251001"},
               {"id": "unknown", "url": "unknown"}, {"id": "old2", "url": "old2", "upload_date": "20241001"}, {"id": "old3", "url": "old3", "upload_date": "20231001"}]
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            ydl = factory.return_value.__enter__.return_value
            ydl.params = {"noplaylist": False}
            ydl.extract_info.side_effect = [{"title": "Playlist", "entries": iter(raw)}, {"id": "unknown", "formats": []}]
            scan(config)
            self.assertNotIn("playlistend", factory.call_args.args[0])
            items = [call.kwargs["item"] for call in emit.call_args_list if call.args[0] == "item"]
            self.assertEqual([item["media_id"] for item in items], ["old1", "old2"])
            self.assertTrue(any(call.args[0] == "warning" for call in emit.call_args_list))
            self.assertFalse(ydl.params["noplaylist"])

    def test_missing_flat_dates_are_enriched_without_downloading_video(self):
        config = {"url": "https://youtube.com/playlist?list=TEST", "platform": "YouTube", "limit": 50, "include_dates": True}
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            ydl = factory.return_value.__enter__.return_value
            ydl.params = {}
            ydl.extract_info.side_effect = [{"entries": [{"id": "clip", "url": "clip"}]}, {"id": "clip", "upload_date": "20261101"}]
            scan(config)
            item = next(call.kwargs["item"] for call in emit.call_args_list if call.args[0] == "item")
            self.assertEqual(item["upload_date"], "2026-11-01")
            self.assertTrue(all(call.kwargs.get("download") is False for call in ydl.extract_info.call_args_list))


    def test_playlist_items_are_published_before_optional_date_requests(self):
        config = {"url": "https://youtube.com/watch?v=first&list=PLexample", "platform": "YouTube", "limit": 0, "include_dates": True}
        events = []
        def observe(name, **data):
            events.append((name, deepcopy(data)))
        def extract(url, download=False):
            if "playlist?" in url:
                return {"title": "Playlist", "entries": [{"id": "first", "url": "first"}, {"id": "second", "url": "second"}]}
            published = [event[1]["item"]["media_id"] for event in events if event[0] == "item"]
            self.assertEqual(published, ["first", "second"], "Flat results must be available before the first full video request")
            return {"upload_date": "20261101"}
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit", side_effect=observe):
            ydl = factory.return_value.__enter__.return_value
            ydl.params = {}
            ydl.extract_info.side_effect = extract
            scan(config)
        items = [data["item"] for name, data in events if name == "item"]
        self.assertTrue(all(item["upload_date"] is None for item in items))
        updates = [data for name, data in events if name == "item_update"]
        self.assertEqual(len(updates), 2)
        self.assertTrue(all(update["upload_date"] == "2026-11-01" for update in updates))
        self.assertEqual(events[-1][0], "done")

    def test_fast_playlist_scan_does_not_request_each_video(self):
        config = {"url": "https://youtube.com/playlist?list=PLexample", "platform": "YouTube", "limit": 0}
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            ydl = factory.return_value.__enter__.return_value
            ydl.extract_info.return_value = {"entries": [{"id": "one", "url": "one"}, {"id": "two", "url": "two"}]}
            scan(config)
            self.assertEqual(ydl.extract_info.call_count, 1)
            self.assertEqual(sum(c.args[0] == "item" for c in emit.call_args_list), 2)


if __name__ == "__main__":
    unittest.main()

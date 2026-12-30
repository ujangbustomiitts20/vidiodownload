from pathlib import Path
import shutil
import tempfile
import time
import unittest

from server import Manager, create_app


class PlaylistTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manager = Manager(self.root / "data", self.root / "downloads")
        self.app = create_app(manager=self.manager)
        self.client = self.app.test_client()
        self.token = self.client.get("/api/state").get_json()["token"]
        media = {"id": "video", "title": "Judul dari sumber", "url": "https://youtu.be/test", "platform": "YouTube", "available": True}
        self.manager.scans["scan"] = {"id": "scan", "status": "completed", "created": time.time(), "items": [media], "auth": {"path": "private-cookie-reference"}}
        self.source = self.manager.download_dir / "folder" / "clip.mp4"
        self.source.parent.mkdir()
        shutil.copyfile(Path(__file__).parent / "assets" / "preview.mp4", self.source)
        self.manager.jobs["job"] = {"id": "job", "status": "completed", "created": time.time(), "items": [{**media, "status": "completed", "files": ["folder/clip.mp4"]}]}
        self.refs = [{"kind": "source", "scan_id": "scan", "item_id": "video"}, {"kind": "local", "job_id": "job", "item_id": "video", "index": 0}]

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def post(self, path, payload):
        return self.client.post(path, json=payload, headers={"X-App-Token": self.token})

    def create(self):
        response = self.post("/api/playlists", {"name": "Belajar", "entries": self.refs})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def test_mixed_playlist_persists_deduplicates_and_keeps_server_metadata(self):
        record = self.create()
        key = record["id"]
        response = self.post(f"/api/playlists/{key}/edit", {"entries": [{**self.refs[0], "media": {"title": "Forged", "auth": "secret"}}]})
        self.assertEqual(len(response.get_json()["entries"]), 2)
        self.assertEqual(response.get_json()["entries"][0]["media"]["title"], "Judul dari sumber")
        public = self.client.get("/api/state").get_json()
        self.assertEqual(len(public["playlists"]), 1)
        self.assertNotIn("private-cookie-reference", str(public))
        other = Manager(self.manager.data_dir, self.manager.download_dir)
        try:
            self.assertEqual(other.playlists.all()[0]["id"], key)
            self.assertEqual(len(other.playlists.all()[0]["entries"]), 2)
        finally:
            other.close()

    def test_rename_reorder_remove_and_delete_preserve_video_files(self):
        record = self.create()
        key = record["id"]
        ids = [entry["id"] for entry in record["entries"]]
        updated = self.post(f"/api/playlists/{key}/order", {"ids": ids[::-1]}).get_json()
        self.assertEqual(updated["entries"][0]["kind"], "local")
        self.assertEqual(self.post(f"/api/playlists/{key}/order", {"ids": [ids[0], ids[0]]}).status_code, 400)
        renamed = self.post(f"/api/playlists/{key}/edit", {"name": "Urutan baru"}).get_json()
        self.assertEqual(renamed["name"], "Urutan baru")
        removed = self.post(f"/api/playlists/{key}/items/{ids[0]}/remove", {}).get_json()
        self.assertEqual(len(removed["entries"]), 1)
        self.assertEqual(self.post(f"/api/playlists/{key}/delete", {}).status_code, 200)
        self.assertEqual(self.manager.playlists.all(), [])
        self.assertTrue(self.source.is_file())

    def test_validation_and_csrf_reject_untrusted_entries_without_partial_save(self):
        self.assertEqual(self.client.post("/api/playlists", json={"name": "Bad"}).status_code, 403)
        for payload in [{"name": ""}, {"name": "X", "entries": [{"kind": "source", "scan_id": "missing", "item_id": "video"}]},
                        {"name": "X", "entries": [{**self.refs[1], "index": -1}]}, {"name": "X", "entries": [None]}]:
            self.assertEqual(self.post("/api/playlists", payload).status_code, 400)
        self.assertEqual(self.manager.playlists.all(), [])

    def test_old_windows_relative_media_paths_play_after_moving_to_posix(self):
        self.manager.jobs["job"]["items"][0]["files"] = ["folder\\clip.mp4"]
        response = self.client.get("/api/jobs/job/items/video/media/0", headers={"Range": "bytes=0-15"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, self.source.read_bytes()[:16])
        response.close()


if __name__ == "__main__":
    unittest.main()

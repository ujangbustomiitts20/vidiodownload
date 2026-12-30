import json
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from playback import validate_media_url
from server import Manager, create_app

ASSET = Path(__file__).parent / "assets" / "preview.mp4"
FIXTURE = Path(__file__).parent / "fixture_worker.py"


class PlaybackTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manager = Manager(self.root / "data", self.root / "downloads", FIXTURE)
        self.app = create_app(manager=self.manager)
        self.client = self.app.test_client()
        self.token = self.client.get("/api/state").get_json()["token"]
        self.youtube = {"id":"yt-item", "media_id":"M7lc1UVf-VE", "title":"YouTube test", "platform":"YouTube", "url":"https://www.youtube.com/watch?v=M7lc1UVf-VE", "available":True}
        self.social = {"id":"social-item", "media_id":"123", "title":"Social test", "platform":"TikTok", "url":"https://www.tiktok.com/@creator/video/123", "available":True}
        self.manager.scans["scan"] = {"id":"scan", "title":"Test scan", "platform":"YouTube", "url":self.youtube["url"], "status":"completed", "created":time.time(), "auth":{"browser":"none"}, "items":[self.youtube,self.social]}

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def post(self, path, payload=None):
        return self.client.post(path,json=payload or {},headers={"X-App-Token":self.token})

    def preview(self, item):
        response=self.post("/api/previews",{"scan_id":"scan","item_id":item["id"]})
        self.assertEqual(response.status_code,201,response.get_json())
        record=response.get_json()
        deadline=time.monotonic()+5
        while record["status"]=="resolving" and time.monotonic()<deadline:
            time.sleep(.025)
            record=self.client.get(f'/api/previews/{record["id"]}').get_json()
        self.assertEqual(record["status"],"ready",record)
        return record

    def local_job(self, item=None):
        item=item or self.youtube
        path=self.manager.download_dir / "test.mp4"
        shutil.copyfile(ASSET,path)
        self.manager.jobs["job"]={"id":"job","created":time.time(),"title":"Job", "platform":item["platform"],"status":"completed", "items":[{**item,"status":"completed","files":[path.name]}]}
        return path

    def test_before_download_youtube_uses_embedded_player(self):
        preview=self.preview(self.youtube)
        self.assertEqual(preview["kind"],"embed")
        self.assertTrue(preview["embed_url"].startswith("https://www.youtube-nocookie.com/embed/M7lc1UVf-VE?"))
        self.assertEqual(list(self.manager.download_dir.iterdir()),[])
        self.assertEqual(self.manager.jobs,{})

    def test_social_preview_keeps_signed_urls_and_cookies_private(self):
        preview=self.preview(self.social)
        self.assertEqual(preview["kind"],"stream")
        self.assertTrue(preview["stream_url"].startswith("/api/previews/"))
        public=json.dumps(preview)+json.dumps(self.client.get("/api/state").get_json())
        self.assertNotIn("private-test-token",public)
        self.assertNotIn("private-session",public)
        self.assertNotIn(b"private-test-token",self.manager.db_path.read_bytes())
        self.assertEqual(list(self.manager.download_dir.iterdir()),[])

    def test_downloaded_video_plays_inline_and_supports_seeking(self):
        path=self.local_job()
        url="/api/jobs/job/items/yt-item/media/0"
        response=self.client.get(url,headers={"Range":"bytes=100-199"})
        self.assertEqual(response.status_code,206)
        self.assertEqual(response.data,path.read_bytes()[100:200])
        self.assertEqual(response.headers["Content-Type"],"video/mp4")
        self.assertIn("inline",response.headers["Content-Disposition"])
        self.assertEqual(response.headers["Content-Range"],f"bytes 100-199/{path.stat().st_size}")
        response.close()
        download=self.client.get(url+"?download=1")
        self.assertIn("attachment",download.headers["Content-Disposition"])
        download.close()

    def test_source_preview_reuses_existing_local_file(self):
        self.local_job()
        preview=self.preview(self.youtube)
        self.assertEqual(preview["kind"],"local")
        self.assertEqual(preview["stream_url"],"/api/jobs/job/items/yt-item/media/0")
        self.assertEqual(self.manager.playback.processes,{})

    def test_proxy_forwards_byte_ranges_without_saving_video(self):
        preview=self.preview(self.social)
        payload=ASSET.read_bytes()[100:200]
        upstream=MagicMock()
        upstream.status_code=206
        upstream.headers={"Content-Type":"video/mp4","Content-Length":"100","Content-Range":f"bytes 100-199/{ASSET.stat().st_size}","Accept-Ranges":"bytes"}
        upstream.raw.stream.return_value=iter([payload])
        with patch("playback.validate_media_url"),patch("requests.get",return_value=upstream) as get:
            response=self.client.get(preview["stream_url"],headers={"Range":"bytes=100-199"})
            self.assertEqual(response.status_code,206)
            self.assertEqual(response.data,payload)
            self.assertEqual(get.call_args.kwargs["headers"]["Range"],"bytes=100-199")
            self.assertIn("private-session",get.call_args.kwargs["headers"]["Cookie"])
            self.assertNotIn("private-session",str(response.headers))
            response.close()
        self.assertTrue(upstream.close.called)
        self.assertEqual(list(self.manager.download_dir.iterdir()),[])

    def test_redirect_does_not_forward_cookies_to_another_host(self):
        preview=self.preview(self.social)
        redirect=MagicMock(status_code=302,headers={"Location":"https://other.example.net/video.mp4"})
        video=MagicMock(status_code=200,headers={"Content-Type":"video/mp4"})
        video.raw.stream.return_value=iter([ASSET.read_bytes()])
        with patch("playback.validate_media_url"),patch("requests.get",side_effect=[redirect,video]) as get:
            response=self.client.get(preview["stream_url"])
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.data)
            self.assertIn("Cookie",get.call_args_list[0].kwargs["headers"])
            self.assertNotIn("Cookie",get.call_args_list[1].kwargs["headers"])
            response.close()
        redirect.close.assert_called_once()

    def test_invalid_ranges_do_not_reach_upstream(self):
        preview=self.preview(self.social)
        with patch("requests.get") as get:
            self.assertEqual(self.client.get(preview["stream_url"],headers={"Range":"not-a-range"}).status_code,416)
            get.assert_not_called()

    def test_preview_requires_scan_membership_and_csrf(self):
        self.assertEqual(self.client.post("/api/previews",json={"scan_id":"scan","item_id":self.social["id"]}).status_code,403)
        self.assertEqual(self.post("/api/previews",{"scan_id":"scan","item_id":"unknown","url":"https://127.0.0.1/private"}).status_code,400)

    def test_closing_player_invalidates_stream_and_clears_secrets(self):
        preview=self.preview(self.social)
        self.assertEqual(self.post(f'/api/previews/{preview["id"]}/cancel').status_code,200)
        self.assertEqual(self.client.get(preview["stream_url"]).status_code,400)
        self.assertNotIn("media",self.manager.playback.records[preview["id"]])

    def test_closing_player_stops_an_in_progress_resolver(self):
        slow={**self.social,"id":"slow"}
        self.manager.scans["scan"]["items"].append(slow)
        response=self.post("/api/previews",{"scan_id":"scan","item_id":"slow"})
        key=response.get_json()["id"]
        deadline=time.monotonic()+2
        while key not in self.manager.playback.processes and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertIn(key,self.manager.playback.processes)
        self.assertEqual(self.post(f"/api/previews/{key}/cancel").status_code,200)
        deadline=time.monotonic()+2
        while key in self.manager.playback.processes and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertNotIn(key,self.manager.playback.processes)
        self.assertEqual(self.manager.playback.records[key]["status"],"cancelled")

    def test_local_player_rejects_path_escape_and_missing_files(self):
        path=self.local_job()
        secret=self.root / "secret.mp4"
        secret.write_bytes(b"private")
        self.manager.jobs["job"]["items"][0]["files"]=["../secret.mp4"]
        self.assertEqual(self.client.get("/api/jobs/job/items/yt-item/media/0").status_code,400)
        self.manager.jobs["job"]["items"][0]["files"]=[path.name]
        path.unlink()
        self.assertEqual(self.client.get("/api/jobs/job/items/yt-item/media/0").status_code,400)

    def test_private_network_media_is_rejected(self):
        for url in ["https://127.0.0.1/video", "https://[::1]/video", "http://cdn.example.com/video", "https://localhost/video", "https://user:pass@cdn.example.com/video"]:
            with self.subTest(url=url),self.assertRaises(ValueError):
                validate_media_url(url)
        with patch("playback.socket.getaddrinfo",return_value=[(None,None,None,None,("192.168.1.2",443))]),self.assertRaises(ValueError):
            validate_media_url("https://cdn.example.com/video",resolve=True)


if __name__ == "__main__":
    unittest.main()

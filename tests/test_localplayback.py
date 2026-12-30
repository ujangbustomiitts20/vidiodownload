import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from localplayback import LocalPlayback, browser_compatible, probe_media
from server import Manager, create_app

ASSETS=Path(__file__).parent / "assets"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg and ffprobe are required")
class LocalPlaybackTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.manager=Manager(self.root / "data",self.root / "downloads")
        self.app=create_app(manager=self.manager)
        self.client=self.app.test_client()
        self.token=self.client.get("/api/state").get_json()["token"]
        self.source=self.manager.download_dir / "download.mp4"
        self.manager.jobs["job"]={"id":"job","created":time.time(),"status":"completed","items":[{"id":"video","status":"completed","files":[self.source.name]}]}

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def post(self,path,payload=None):
        return self.client.post(path,json=payload or {},headers={"X-App-Token":self.token})

    def prepare(self,asset="preview-av1.mp4",force=False):
        if not self.source.is_file():shutil.copyfile(ASSETS / asset,self.source)
        response=self.post("/api/jobs/job/items/video/playback",{"index":0,"force":force})
        self.assertEqual(response.status_code,200,response.get_json())
        return self.wait(response.get_json())

    def wait(self,record):
        deadline=time.monotonic()+15
        while record["status"] in {"queued","preparing","converting"} and time.monotonic()<deadline:
            time.sleep(.025)
            record=self.client.get(f'/api/local-playback/{record["id"]}').get_json()
        self.assertEqual(record["status"],"ready",record)
        return record

    def test_av1_opus_download_gets_h264_aac_copy_and_original_is_preserved(self):
        shutil.copyfile(ASSETS / "preview-av1.mp4",self.source)
        before=hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.assertFalse(browser_compatible(probe_media(self.source),self.source))
        record=self.prepare()
        self.assertTrue(record["converted"])
        target=self.manager.localplayback.media(record["id"])
        info=probe_media(target)
        self.assertEqual([s["codec_name"] for s in info["streams"]],["h264","aac"])
        self.assertTrue(browser_compatible(info,target))
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),before)
        self.assertNotEqual(target,self.source)
        data=target.read_bytes()
        self.assertLess(data.index(b"moov"),data.index(b"mdat"),"MP4 header must precede media for browser playback")
        response=self.client.get(record["stream_url"],headers={"Range":"bytes=20-119"})
        self.assertEqual(response.status_code,206)
        self.assertEqual(response.data,data[20:120])
        self.assertEqual(response.headers["Content-Type"],"video/mp4")
        response.close()

    def test_h264_aac_can_play_without_conversion(self):
        record=self.prepare("preview.mp4")
        self.assertFalse(record["converted"])
        self.assertEqual(self.manager.localplayback.media(record["id"]),self.source)

    def test_direct_play_starts_av1_without_probe_or_conversion_and_can_fallback(self):
        shutil.copyfile(ASSETS / "preview-av1.mp4", self.source)
        with patch("localplayback.probe_media") as probe, patch("localplayback.subprocess.Popen") as convert:
            response = self.post("/api/jobs/job/items/video/playback", {"direct": True})
            record = response.get_json()
            self.assertEqual(record["status"], "ready")
            self.assertFalse(record["converted"])
            probe.assert_not_called()
            convert.assert_not_called()
            self.assertEqual(self.manager.localplayback.media(record["id"]), self.source)
        fallback = self.prepare(force=True)
        self.assertTrue(fallback["converted"])

    def test_direct_play_prefers_an_existing_compatible_cache(self):
        first = self.prepare()
        response = self.post("/api/jobs/job/items/video/playback", {"direct": True})
        self.assertEqual(response.get_json()["id"], first["id"])
        self.assertTrue(response.get_json()["converted"])

    def test_force_fallback_prepares_even_an_already_compatible_file(self):
        original=self.prepare("preview.mp4")
        self.assertFalse(original["converted"])
        fallback=self.prepare(force=True)
        self.assertTrue(fallback["converted"])
        self.assertNotEqual(fallback["id"],original["id"])

    def test_completed_cache_is_reused_after_reopening_manager(self):
        first=self.prepare()
        target=self.manager.localplayback.media(first["id"])
        self.manager.localplayback.close()
        self.manager.localplayback=LocalPlayback(self.manager)
        with patch("localplayback.probe_media") as probe,patch("localplayback.subprocess.Popen") as convert:
            second=self.prepare()
            self.assertTrue(second["converted"])
            probe.assert_not_called()
            convert.assert_not_called()
        self.assertEqual(self.manager.localplayback.media(second["id"]),target)

    def test_cache_can_move_with_downloads_to_another_directory(self):
        first = self.prepare()
        self.assertTrue(first["converted"])
        new_root = self.root / "moved"
        shutil.copytree(self.manager.download_dir, new_root / "downloads", copy_function=shutil.copy2)
        shutil.copytree(self.manager.data_dir, new_root / "data", copy_function=shutil.copy2)
        other = Manager(new_root / "data", new_root / "downloads")
        other.jobs = self.manager.jobs
        player = LocalPlayback(other)
        try:
            with patch("localplayback.probe_media") as probe, patch("localplayback.subprocess.Popen") as convert:
                moved = player.prepare("job", "video", direct=True)
                self.assertEqual(moved["status"], "ready")
                self.assertTrue(moved["converted"])
                probe.assert_not_called()
                convert.assert_not_called()
            self.assertEqual(player.media(moved["id"]).parent, (new_root / "data" / "playback").resolve())
        finally:
            player.close()
            other.close()

    def test_legacy_cache_is_migrated_without_encoding_again(self):
        first = self.prepare()
        target = self.manager.localplayback.media(first["id"])
        stat = self.source.stat()
        old_key = hashlib.sha256(f"h264-aac-720-v1:{self.source}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
        legacy = target.parent / (old_key + ".mp4")
        target.rename(legacy)
        self.manager.localplayback.close()
        self.manager.localplayback = LocalPlayback(self.manager)
        with patch("localplayback.probe_media") as probe:
            migrated = self.manager.localplayback.prepare("job", "video", direct=True)
            self.assertTrue(migrated["converted"])
            probe.assert_not_called()
        self.assertTrue(target.is_file())
        self.assertFalse(legacy.exists())

    def test_changed_source_does_not_serve_an_old_copy(self):
        record=self.prepare()
        with self.source.open("ab") as file:file.write(b"changed")
        self.assertEqual(self.client.get(record["stream_url"]).status_code,400)

    def test_preparation_requires_valid_item_and_csrf(self):
        shutil.copyfile(ASSETS / "preview-av1.mp4",self.source)
        self.assertEqual(self.client.post("/api/jobs/job/items/video/playback",json={"index":0}).status_code,403)
        self.assertEqual(self.post("/api/jobs/job/items/missing/playback",{}).status_code,400)
        self.assertEqual(self.post("/api/jobs/job/items/video/playback",{"index":-1}).status_code,400)
        self.assertEqual(self.post("/api/jobs/job/items/video/playback",{"force":"yes"}).status_code,400)

    def test_cancelled_conversion_cannot_publish_partial_file(self):
        shutil.copyfile(ASSETS / "preview-av1.mp4",self.source)
        entered=threading.Event(); stopped=threading.Event()
        process=MagicMock()
        process.poll.side_effect=lambda:0 if stopped.is_set() else None
        process.wait.side_effect=lambda *a,**kw: -9

        def lines():
            entered.set()
            stopped.wait(timeout=5)
            yield "out_time_us=1000\n"

        process.stdout.__iter__.side_effect=lines
        info=probe_media(self.source)
        with patch("localplayback.probe_media",return_value=info),patch("localplayback.subprocess.Popen",return_value=process),patch.object(self.manager,"stop_process",side_effect=lambda p:stopped.set()):
            response=self.post("/api/jobs/job/items/video/playback",{})
            record=response.get_json()
            self.assertTrue(entered.wait(timeout=3))
            self.post(f'/api/local-playback/{record["id"]}/cancel')
            deadline=time.monotonic()+3
            while self.manager.localplayback.processes and time.monotonic()<deadline:time.sleep(.01)
            status=self.client.get(f'/api/local-playback/{record["id"]}').get_json()
            self.assertEqual(status["status"],"cancelled")
            self.assertEqual(list((self.manager.data_dir / "playback").glob("*.mp4")),[])


if __name__ == "__main__":unittest.main()

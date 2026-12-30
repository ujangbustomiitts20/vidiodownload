import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from media import instagram_profile, readable_error, source_url, scan_url
from server import Manager, create_app
from worker import completed_files, entry, finalize_files, options

FIXTURE = Path(__file__).parent / "fixture_worker.py"


class RulesTest(unittest.TestCase):
    def test_supported_sources_and_tracking(self):
        url, platform = source_url("www.youtube.com/watch?v=abc&list=PL123&si=track&utm_source=app")
        self.assertEqual(platform, "YouTube")
        self.assertIn("v=abc", url)
        self.assertIn("list=PL123", url)
        self.assertNotIn("track", url)
        self.assertEqual(source_url("https://vm.tiktok.com/abc")[1], "TikTok")

    def test_rejects_local_and_lookalike_hosts(self):
        for url in ["file:///etc/passwd", "http://127.0.0.1/a", "https://youtube.com.evil.test/a",
                    "https://user:pass@youtube.com/a", "https://youtube.com:8080/a", "https://youtube.com:bad/a"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                source_url(url)

    def test_youtube_scan_url_keeps_playlist_and_video_intents_separate(self):
        url="https://www.youtube.com/watch?v=kEYD7_TBmfk&list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG&index=3"
        self.assertEqual(scan_url(url)[0],"https://www.youtube.com/playlist?list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG")
        self.assertEqual(scan_url(url,"single")[0],"https://www.youtube.com/watch?v=kEYD7_TBmfk")
        mix="https://www.youtube.com/watch?v=seed&list=RDseed"
        self.assertEqual(scan_url(mix)[0],mix)
        with self.assertRaisesRegex(ValueError,"berisi playlist"):
            scan_url("https://www.youtube.com/playlist?list=PLexample","single")
        with self.assertRaises(ValueError):
            scan_url("https://youtube.com.evil.invalid/watch?v=abc&list=PLexample")

    def test_instagram_profile_and_reels(self):
        self.assertEqual(instagram_profile("https://www.instagram.com/mindtrap.id/"), "mindtrap.id")
        self.assertEqual(instagram_profile("https://instagram.com/mindtrap.id/reels/"), "mindtrap.id")
        self.assertIsNone(instagram_profile("https://instagram.com/reel/ABC/"))
        self.assertIsNone(instagram_profile("https://notinstagram.com/mindtrap.id/"))

    def test_youtube_flat_entry_builds_a_video_url(self):
        item = entry({"id":"abc123", "url":"abc123", "title":"Title"}, "YouTube")
        self.assertEqual(item["url"], "https://www.youtube.com/watch?v=abc123")
        self.assertTrue(item["available"])
        self.assertFalse(entry({"id":"abc", "title":"[Private video]"}, "YouTube")["available"])

    def test_error_messages_do_not_expose_secrets(self):
        self.assertIn("sesi login", readable_error("ERROR 403 cookies=session-secret"))
        self.assertNotIn("session-secret", readable_error("ERROR 403 cookies=session-secret"))
        self.assertIn("membatasi", readable_error("429 too many requests"))

    def test_completion_marker_excludes_unmerged_streams(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "clip.f137.mp4").write_bytes(b"partial stream")
            (folder / "clip.mp4.part").write_bytes(b"partial")
            self.assertEqual(finalize_files(folder), [])
            self.assertEqual(completed_files(folder), [])
            final = folder / "clip.mp4"
            final.write_bytes(b"final video")
            self.assertEqual(finalize_files(folder), [final])
            self.assertEqual(completed_files(folder), [final])
            final.unlink()
            self.assertEqual(completed_files(folder), [])

    def test_cookie_copies_are_private_and_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "source.txt"
            original.write_text("# Netscape HTTP Cookie File\n")
            first = options({"auth":{"browser":"file","path":str(original)},"temp_dir":directory})
            second = options({"auth":{"browser":"file","path":str(original)},"temp_dir":directory})
            self.assertNotEqual(first["cookiefile"], second["cookiefile"])
            if os.name == "posix":
                self.assertEqual(os.stat(first["cookiefile"]).st_mode & 0o777, 0o600)


class AppTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manager = Manager(self.root / "data", self.root / "downloads", FIXTURE)
        self.app = create_app(manager=self.manager)
        self.client = self.app.test_client()
        self.token = self.client.get("/api/state").get_json()["token"]

    def tearDown(self):
        self.manager.close()
        deadline = time.monotonic() + 3
        while self.manager.processes and time.monotonic() < deadline:
            time.sleep(.02)
        self.temp.cleanup()

    def post(self, path, payload=None):
        return self.client.post(path, json=payload or {}, headers={"X-App-Token":self.token})

    def wait_for(self, collection, key, status=None):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.manager.lock:
                record = collection[key]
                if (status and record["status"] == status) or (not status and record["status"] in {"completed","partial","failed","cancelled"}):
                    return record
            time.sleep(.025)
        self.fail(f"Record did not settle: {record}")

    def scan(self):
        response = self.post("/api/scans", {"url":"https://www.youtube.com/playlist?list=PLTEST", "limit":50})
        self.assertEqual(response.status_code, 201, response.get_json())
        return self.wait_for(self.manager.scans,response.get_json()["id"])

    def job(self, scan, keys=None):
        response = self.post("/api/jobs", {"scan_id":scan["id"], "item_ids":keys or [i["id"] for i in scan["items"]], "quality":"720"})
        self.assertEqual(response.status_code,201,response.get_json())
        return response.get_json()

    def test_index_static_and_local_headers(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Simpan videonya",response.data)
        response.close()
        response = self.client.get("/static/app.js")
        self.assertEqual(response.status_code,200)
        self.assertIn("frame-ancestors 'none'",response.headers["Content-Security-Policy"])
        response.close()
        self.assertEqual(self.client.get("/api/state",headers={"Host":"evil.test"}).status_code,403)

    def test_csrf_and_origin(self):
        self.assertEqual(self.client.post("/api/scans",json={"url":"https://youtu.be/test"}).status_code,403)
        response=self.client.post("/api/scans",json={"url":"https://youtu.be/test"},headers={"X-App-Token":self.token,"Origin":"https://evil.test"})
        self.assertEqual(response.status_code,403)

    def test_ui_health_remains_ready_during_engine_installation(self):
        path=self.manager.data_dir / "setup-status.json"
        path.write_text(json.dumps({"status":"installing","message":"Sedang memasang mesin","updated":time.time()}))
        health=self.client.get("/api/health").get_json()
        self.assertEqual(health["app"],"ambil")
        self.assertEqual(health["status"],"ready")
        self.assertTrue(health["local_playback"])
        self.assertEqual(self.client.get("/api/state").get_json()["engine"]["setup"]["status"],"installing")
        response=self.post("/api/scans",{"url":"https://youtu.be/test"})
        self.assertEqual(response.status_code,400)
        self.assertIn("sedang dipasang",response.get_json()["error"])
        self.assertEqual(self.manager.scans,{})
        path.write_text(json.dumps({"status":"failed","message":"Pemasangan gagal","updated":time.time()}))
        page=self.client.get("/")
        self.assertEqual(page.status_code,200)
        page.close()
        self.assertEqual(self.client.get("/api/state").get_json()["engine"]["setup"]["status"],"failed")

    def test_validation_does_not_start_process(self):
        for payload in [{"url":"http://127.0.0.1/"},{"url":"https://youtu.be/test","limit":-1},{"url":"https://youtu.be/test","browser":"unknown"}]:
            self.assertEqual(self.post("/api/scans",payload).status_code,400)
        self.assertEqual(self.manager.scans,{})

    def test_scan_and_partial_download_zip_and_retry(self):
        scan=self.scan()
        self.assertEqual(len(scan["items"]),3)
        self.assertEqual(scan["status"],"completed")
        job=self.wait_for(self.manager.jobs,self.job(scan)["id"])
        self.assertEqual(job["status"],"partial")
        self.assertEqual([i["status"] for i in job["items"]],["completed","failed","completed"])
        response=self.client.get(f'/api/jobs/{job["id"]}/zip')
        self.assertEqual(response.status_code,200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as bundle:
            self.assertEqual(set(bundle.namelist()),{"test0.mp4","test2.mp4"})
        response.close()
        response=self.client.get(f'/api/jobs/{job["id"]}/files/0')
        self.assertEqual(response.data,b"TEST FIXTURE VIDEO\x00\x01")
        response.close()
        retry=self.post(f'/api/jobs/{job["id"]}/retry',{"browser":"firefox"})
        self.assertEqual(retry.status_code,201)
        retried=self.wait_for(self.manager.jobs,retry.get_json()["id"])
        self.assertEqual(retried["status"],"completed")
        self.assertEqual([i["id"] for i in retried["items"]],["test1"])

    def test_cancel_active_and_queued_jobs(self):
        scan=self.scan()
        scan["auth"]={"browser":"safari"}
        first=self.job(scan,["test0"])
        self.wait_for(self.manager.jobs,first["id"],"downloading")
        second=self.job(scan,["test2"])
        self.assertEqual(second["status"],"queued")
        self.assertEqual(self.post(f'/api/jobs/{second["id"]}/cancel').status_code,200)
        self.assertEqual(self.post(f'/api/jobs/{first["id"]}/cancel').status_code,200)
        self.assertEqual(self.manager.jobs[first["id"]]["status"],"cancelled")
        self.assertEqual(self.manager.jobs[second["id"]]["status"],"cancelled")
        time.sleep(.1)
        self.assertEqual(list((self.root / "downloads").iterdir()),[])

    def test_youtube_scan_timeout_reports_failure_instead_of_spinning(self):
        with patch("server.SCAN_IDLE_TIMEOUT", .3):
            record=self.post("/api/scans",{"url":"https://youtube.com/watch?v=scan-slow"}).get_json()
            result=self.wait_for(self.manager.scans,record["id"])
            self.assertEqual(result["status"],"failed")
            self.assertIn("tidak merespons",result["error"])

    def test_youtube_scan_timeout_preserves_partial_playlist(self):
        with patch("server.SCAN_IDLE_TIMEOUT", .3):
            record=self.post("/api/scans",{"url":"https://youtube.com/watch?v=scan-idle"}).get_json()
            result=self.wait_for(self.manager.scans,record["id"])
            self.assertEqual(result["status"],"partial")
            self.assertEqual(len(result["items"]),1)
            self.assertIn("tidak merespons",result["error"])

    def test_scan_progress_and_date_updates_preserve_item_selection_identity(self):
        record=self.scan()
        key=record["id"];item=record["items"][0]
        self.manager.event("scan",key,{"event":"scan_progress","phase":"dates","message":"Melengkapi tanggal","checked":1,"total":3})
        self.manager.event("scan",key,{"event":"item_update","item_id":item["id"],"upload_date":"2026-11-01"})
        self.manager.event("scan",key,{"event":"item_update","item_id":item["id"],"upload_date":"2026-02-30"})
        self.assertEqual(record["phase"],"dates")
        self.assertEqual(item["upload_date"],"2026-11-01")
        self.assertEqual(len(record["items"]),3)

    def test_untrusted_item_ids_and_quality_rejected(self):
        scan=self.scan()
        self.assertEqual(self.post("/api/jobs",{"scan_id":scan["id"],"item_ids":["not-in-scan"]}).status_code,400)
        self.assertEqual(self.post("/api/jobs",{"scan_id":scan["id"],"item_ids":["test0"],"quality":"; rm -rf"}).status_code,400)

    def test_cookie_validation_permissions_and_redaction(self):
        self.assertEqual(self.post("/api/cookies",{"content":"{\"cookie\":\"secret\"}"}).status_code,400)
        cookie="# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2147483647\tSESSION\tsecret-value\n"
        response=self.post("/api/cookies",{"content":cookie})
        self.assertEqual(response.status_code,201)
        key=response.get_json()["cookie_id"]
        path=self.manager.data_dir / "cookies" / (key+".txt")
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
        scan=self.post("/api/scans",{"url":"https://youtu.be/test","browser":"file","cookie_id":key})
        self.assertEqual(scan.status_code,201)
        self.wait_for(self.manager.scans,scan.get_json()["id"])
        public=self.client.get("/api/state").data.decode()
        self.assertNotIn("secret-value",public)
        self.assertNotIn('"auth"',public)
        self.assertNotIn(str(path),public)

    def test_restart_recovers_interrupted_job(self):
        scan=self.scan()
        job=self.wait_for(self.manager.jobs,self.job(scan,["test0"])["id"])
        job["status"]="downloading"
        job["items"][0]["status"]="downloading"
        self.manager.persist("job",job)
        self.manager.close()
        self.manager=Manager(self.root / "data",self.root / "downloads",FIXTURE)
        restored=self.manager.jobs[job["id"]]
        self.assertEqual(restored["status"],"paused")
        self.assertEqual(restored["items"][0]["status"],"paused")

    def test_file_paths_cannot_escape_download_root(self):
        scan=self.scan()
        job=self.wait_for(self.manager.jobs,self.job(scan,["test0"])["id"])
        secret=self.root / "private.txt"
        secret.write_text("DO NOT SERVE")
        job["items"][0]["files"]=["../private.txt"]
        self.assertEqual(self.client.get(f'/api/jobs/{job["id"]}/files/0').status_code,400)
        self.assertEqual(self.client.get(f'/api/jobs/{job["id"]}/zip').status_code,400)

    def test_delete_failed_job_and_clear_failed_history(self):
        scan=self.scan()
        failed_scan={"id":"scan_failed","title":"Gagal","platform":"YouTube","url":"https://youtu.be/bad",
                     "created":1,"status":"failed","items":[],"auth":{"browser":"none"},"error":"Gagal"}
        self.manager.scans["scan_failed"]=failed_scan
        self.manager.persist("scan",failed_scan)
        failed_job={"id":"job_failed","scan_id":scan["id"],"title":"Gagal","platform":"YouTube","created":1,
                    "status":"failed","items":[{"id":"test0","title":"Clip","url":"https://youtu.be/0","platform":"YouTube",
                    "status":"failed","files":[],"error":"Gagal"}],"quality":"720","auth":{"browser":"none"}}
        self.manager.jobs["job_failed"]=failed_job
        self.manager.persist("job",failed_job)
        # Completed job with files cannot be deleted from history without deleting files first.
        done_job=self.wait_for(self.manager.jobs,self.job(scan,["test0"])["id"])
        self.assertEqual(self.post(f'/api/jobs/{done_job["id"]}/delete').status_code,400)
        # Failed job without files can be deleted individually or via clear-failed.
        res=self.post("/api/history/clear-failed")
        self.assertEqual(res.status_code,200)
        self.assertEqual(res.get_json(),{"deleted_jobs":1,"deleted_scans":1})
        self.assertNotIn("job_failed",self.manager.jobs)
        self.assertNotIn("scan_failed",self.manager.scans)
        self.assertIn(done_job["id"],self.manager.jobs)

    def test_engine_update_endpoint_rejects_active_download_and_runs_when_idle(self):
        scan=self.scan()
        scan["auth"]={"browser":"safari"}
        active=self.job(scan,["test0"])
        self.wait_for(self.manager.jobs,active["id"],"downloading")
        self.assertEqual(self.post("/api/engine/update").status_code,400)
        self.post(f'/api/jobs/{active["id"]}/cancel')
        mock_proc=unittest.mock.MagicMock()
        mock_proc.wait.return_value=0
        mock_proc.poll.return_value=0
        with patch("server.subprocess.Popen",return_value=mock_proc):
            res=self.post("/api/engine/update")
            self.assertEqual(res.status_code,202)
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                status=self.client.get("/api/state").get_json()["engine"]["setup"].get("status")
                if status=="ready":
                    break
                time.sleep(.02)
            self.assertEqual(status,"ready")

    def test_compact_state_and_scan_detail(self):
        first=self.scan()
        second=self.scan()
        compact=self.client.get(f'/api/state?compact=1&scan_id={second["id"]}').get_json()
        by_id={s["id"]:s for s in compact["scans"]}
        self.assertEqual(len(by_id[second["id"]]["items"]),3)
        self.assertEqual(by_id[first["id"]]["items"],[])
        self.assertTrue(by_id[first["id"]]["compact"])
        self.assertEqual(by_id[first["id"]]["item_count"],3)
        full=self.client.get(f'/api/scans/{first["id"]}').get_json()
        self.assertEqual(len(full["items"]),3)

    def test_batch_scan_validation(self):
        self.assertEqual(self.post("/api/scans/batch",{"urls":[]}).status_code,400)
        self.assertEqual(self.post("/api/scans/batch",{"urls":["http://127.0.0.1/bad"]}).status_code,400)
        self.assertEqual(self.post("/api/scans/batch",{"urls":["https://youtu.be/a"]*51}).status_code,400)

    def test_subtitles_srt_to_vtt_and_reveal_and_clip_export(self):
        import shutil
        video_asset=Path(__file__).parent / "assets" / "preview.mp4"
        folder=self.manager.download_dir / "YouTube" / "clip0-best"
        folder.mkdir(parents=True)
        media=folder / "sample.mp4"
        shutil.copyfile(video_asset,media)
        (folder / "sample.id.srt").write_text("1\n00:00:00,000 --> 00:00:00,900\nHalo dunia\n",encoding="utf-8")
        self.manager.jobs["job_sub"]={"id":"job_sub","scan_id":"s0","title":"Sub","platform":"YouTube","created":1,
                                      "status":"completed","quality":"best","auth":{"browser":"none"},
                                      "items":[{"id":"clip0","title":"Sample","url":"https://youtu.be/s","platform":"YouTube",
                                                "status":"completed","files":["YouTube/clip0-best/sample.mp4"]}]}
        listing=self.client.get("/api/jobs/job_sub/items/clip0/subtitles/0").get_json()["items"]
        self.assertEqual(len(listing),1)
        self.assertEqual(listing[0]["lang"],"id")
        vtt=self.client.get(listing[0]["url"])
        self.assertEqual(vtt.status_code,200)
        self.assertIn("WEBVTT",vtt.data.decode())
        self.assertIn("00:00:00.000 --> 00:00:00.900",vtt.data.decode())
        with patch("server.subprocess.Popen") as popen:
            rev=self.post("/api/jobs/job_sub/items/clip0/reveal",{"index":0})
            self.assertEqual(rev.status_code,200)
            popen.assert_called_once()
        if shutil.which("ffmpeg"):
            clip=self.post("/api/jobs/job_sub/items/clip0/clip",{"index":0,"mode":"clip","start":0,"end":0.8})
            self.assertEqual(clip.status_code,201,clip.get_json())
            dl=self.client.get(clip.get_json()["url"])
            self.assertEqual(dl.status_code,200)
            self.assertGreater(len(dl.data),0)
            dl.close()
            audio=self.post("/api/jobs/job_sub/items/clip0/clip",{"index":0,"mode":"audio"})
            self.assertEqual(audio.status_code,201,audio.get_json())
            self.assertTrue(audio.get_json()["filename"].endswith(".mp3"))
            self.assertEqual(self.client.get("/api/clips/../escape.mp4").status_code,404)
            self.assertEqual(self.client.get("/api/clips/bad;name.mp4").status_code,400)


if __name__ == "__main__":
    unittest.main()

from http.cookiejar import Cookie
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from worker import Logger, batch_scan, download, instagram_session, options, preview, safe_account_folder, scan, scan_instagram


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = {"url":"https://www.youtube.com/watch?v=abc&list=PLTEST", "platform":"YouTube",
                       "mode":"auto", "limit":50, "auth":{"browser":"none"}, "temp_dir":self.temp.name}

    def tearDown(self):
        self.temp.cleanup()

    def test_single_video_does_not_expand_playlist(self):
        self.config["mode"] = "single"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            factory.return_value.__enter__.return_value.extract_info.return_value = {
                "id":"abc", "title":"Single video", "webpage_url":"https://www.youtube.com/watch?v=abc"}
            scan(self.config)
            self.assertTrue(factory.call_args.args[0]["noplaylist"])
            self.assertTrue(factory.call_args.args[0]["skip_download"])
            self.assertEqual(sum(c.args[0] == "item" for c in emit.call_args_list),1)

    def test_playlist_scan_respects_limit_and_deduplicates(self):
        self.config["limit"] = 2
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            factory.return_value.__enter__.return_value.extract_info.return_value = {
                "title":"Playlist", "entries":iter([{"id":key,"url":key,"title":key} for key in ["one","one","two","three"]])}
            scan(self.config)
            self.assertFalse(factory.call_args.args[0]["noplaylist"])
            items=[c.kwargs["item"] for c in emit.call_args_list if c.args[0] == "item"]
            self.assertEqual([i["media_id"] for i in items],["one","two"])
            self.assertTrue(emit.call_args.kwargs["limited"])

    def test_download_quality_completion_and_duplicate_skip(self):
        self.config.update(download_dir=self.temp.name, quality="720", items=[{
            "id":"testvideo", "media_id":"abc", "title":"Clip", "platform":"YouTube", "url":"https://youtu.be/abc"}])
        target=Path(self.temp.name) / "YouTube" / "testvideo-720" / "Clip [abc].mp4"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit, patch("worker.shutil.which",return_value="/bin/test"):
            def save(url, download=True):
                target.write_bytes(b"downloaded test fixture")
                return {"id":"abc"}
            factory.return_value.__enter__.return_value.extract_info.side_effect=save
            download(self.config)
            opts=factory.call_args.args[0]
            self.assertIn("height<=720",opts["format"])
            self.assertTrue(opts["noplaylist"])
            files=[c for c in emit.call_args_list if c.args[0] == "file"]
            self.assertEqual(len(files),1)
            self.assertFalse(files[0].kwargs["skipped"])
            self.assertTrue((target.parent / ".complete.json").is_file())
            factory.reset_mock(); emit.reset_mock()
            download(self.config)
            factory.assert_not_called()
            self.assertTrue(next(c for c in emit.call_args_list if c.args[0] == "file").kwargs["skipped"])

    def test_instagram_cookie_login_initializes_full_session(self):
        loader=MagicMock()
        loader.test_login.return_value="my_account"
        cookies=[SimpleNamespace(name="sessionid",value="private",domain=".instagram.com"),
                 SimpleNamespace(name="csrftoken",value="csrf",domain=".instagram.com"),
                 SimpleNamespace(name="sessionid",value="wrong",domain=".notinstagram.com")]
        with patch("yt_dlp.YoutubeDL") as factory:
            factory.return_value.__enter__.return_value.cookiejar=cookies
            instagram_session(loader,{})
        self.assertEqual(loader.load_session.call_count,2)
        self.assertEqual(loader.load_session.call_args.args,("my_account",{"sessionid":"private","csrftoken":"csrf"}))

    def test_instagram_posts_reels_and_video_carousels_are_merged(self):
        post=SimpleNamespace(shortcode="ABC",is_video=True,url="https://cdn.example/thumb.jpg",caption="One",typename="GraphVideo")
        carousel=SimpleNamespace(shortcode="DEF",is_video=False,caption="Carousel",typename="GraphSidecar",get_sidecar_nodes=lambda:[
            SimpleNamespace(is_video=False,display_url="https://cdn.example/photo.jpg"),
            SimpleNamespace(is_video=True,display_url="https://cdn.example/video.jpg")])
        reel=SimpleNamespace(shortcode="GHI",is_video=True,url="https://cdn.example/reel.jpg",caption="Reel",typename="GraphVideo")
        profile=SimpleNamespace(username="mindtrap.id",get_posts=lambda:iter([post,carousel]),get_reels=lambda:iter([post,reel]))
        module=SimpleNamespace(RateController=type("RateController",(),{}),Instaloader=MagicMock(),Profile=SimpleNamespace(from_username=lambda *args:profile))
        self.config.update(url="https://www.instagram.com/mindtrap.id/",limit=0)
        with patch.dict("sys.modules",{"instaloader":module}), patch("worker.emit") as emit:
            scan_instagram(self.config)
        items=[c.kwargs["item"] for c in emit.call_args_list if c.args[0]=="item"]
        self.assertEqual([i["media_id"] for i in items],["ABC-0","DEF-2","GHI-0"])
        self.assertEqual(items[1]["sidecar_index"],2)
        self.assertFalse(emit.call_args.kwargs["limited"])

    def test_direct_instagram_reel_uses_post_metadata(self):
        post=SimpleNamespace(shortcode="ABC",is_video=True,url="https://cdn.example/thumb.jpg",caption="A reel",typename="GraphVideo",owner_username="creator")
        module=SimpleNamespace(RateController=type("RateController",(),{}),Instaloader=MagicMock(),Post=SimpleNamespace(from_shortcode=lambda *args:post))
        self.config.update(url="https://www.instagram.com/reel/ABC/",platform="Instagram",mode="single")
        with patch.dict("sys.modules",{"instaloader":module}), patch("worker.emit") as emit:
            scan(self.config)
        items=[c.kwargs["item"] for c in emit.call_args_list if c.args[0]=="item"]
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["instagram_shortcode"],"ABC")
        self.assertEqual(items[0]["uploader"],"creator")

    def test_preview_resolves_progressive_media_without_downloading(self):
        self.config["item"]={"url":"https://www.tiktok.com/@creator/video/123", "platform":"TikTok"}
        with patch("yt_dlp.YoutubeDL") as factory,patch("worker.emit") as emit:
            ydl=factory.return_value.__enter__.return_value
            ydl.extract_info.return_value={"url":"https://cdn.example.com/video.mp4", "ext":"mp4", "protocol":"https", "vcodec":"h264", "acodec":"aac", "http_headers":{"Referer":"https://www.tiktok.com/"}}
            ydl.cookiejar.get_cookie_header.return_value="SESSION=private"
            preview(self.config)
            ydl.extract_info.assert_called_once_with(self.config["item"]["url"],download=False)
            self.assertTrue(factory.call_args.args[0]["skip_download"])
            self.assertTrue(factory.call_args.args[0]["noplaylist"])
            self.assertEqual(emit.call_args.args,("preview",))
            self.assertEqual(emit.call_args.kwargs["headers"]["Cookie"],"SESSION=private")
            ydl.download.assert_not_called()

    def test_preview_refuses_separate_audio_and_video_streams(self):
        self.config["item"]={"url":"https://vimeo.com/123", "platform":"Vimeo"}
        with patch("yt_dlp.YoutubeDL") as factory,self.assertRaisesRegex(ValueError,"video dan audio"):
            factory.return_value.__enter__.return_value.extract_info.return_value={"url":"https://cdn.example.com/video.mp4", "protocol":"https", "vcodec":"h264", "acodec":"none"}
            preview(self.config)


    def test_watch_playlist_scan_uses_playlist_page_without_selected_video(self):
        self.config["url"] = "https://www.youtube.com/watch?v=kEYD7_TBmfk&list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit"):
            ydl = factory.return_value.__enter__.return_value
            ydl.extract_info.return_value = {"title": "Playlist", "entries": []}
            scan(self.config)
            ydl.extract_info.assert_called_once_with("https://www.youtube.com/playlist?list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG", download=False)
            self.assertFalse(factory.call_args.args[0]["noplaylist"])
            self.assertEqual(factory.call_args.args[0]["socket_timeout"], 10)


    def test_public_playlist_uses_api_first_then_falls_back_to_webpage(self):
        self.config["url"]="https://www.youtube.com/playlist?list=PLexample"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            ydl=factory.return_value.__enter__.return_value
            ydl.extract_info.side_effect=[None,{"title":"Playlist","entries":[{"id":"clip","url":"clip"}]}]
            scan(self.config)
            attempts=[c.args[0] for c in factory.call_args_list]
            self.assertEqual(len(attempts),2)
            self.assertEqual(attempts[0]["extractor_args"],{"youtubetab":{"skip":["webpage"]}})
            self.assertEqual(attempts[0]["source_address"],"0.0.0.0")
            self.assertNotIn("extractor_args",attempts[1])
            self.assertIsNone(attempts[1]["source_address"])
            item=next(c.kwargs["item"] for c in emit.call_args_list if c.args[0]=="item")
            self.assertEqual(item["youtube_network"],"auto")
            self.assertTrue(any(c.args[0]=="scan_progress" and "alternatif" in c.kwargs.get("message","") for c in emit.call_args_list))

    def test_authenticated_playlist_keeps_webpage_auth_checks(self):
        self.config.update(url="https://www.youtube.com/playlist?list=PLexample",auth={"browser":"chrome"})
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit"):
            factory.return_value.__enter__.return_value.extract_info.return_value={"entries":[]}
            scan(self.config)
            opts=factory.call_args.args[0]
            self.assertNotIn("extractor_args",opts)
            self.assertEqual(opts["cookiesfrombrowser"],("chrome",))

    def test_youtube_network_choice_applies_to_preview_and_download(self):
        video={"platform":"YouTube","youtube_network":"auto"}
        self.assertNotIn("source_address",options({"item":video}))
        self.assertNotIn("source_address",options({"items":[video]}))
        self.assertEqual(options({"items":[{"platform":"YouTube"}]})["source_address"],"0.0.0.0")
        self.assertNotIn("source_address",options({"platform":"Instagram"}))

    def test_safe_connection_stages_hide_urls_and_secrets(self):
        logger=Logger("scan")
        with patch("worker.emit") as emit:
            logger.debug("[youtube:tab] private-id: Downloading webpage https://youtube.com/?cookie=private-secret")
            logger.debug("[youtube:tab] private-id: Downloading webpage private-secret")
            self.assertEqual(emit.call_count,1)
            self.assertEqual(emit.call_args.kwargs["message"],"Memuat halaman YouTube…")
            self.assertNotIn("private",str(emit.call_args))
            logger.connecting=False
            logger.debug("Downloading player private-secret")
            self.assertEqual(emit.call_count,1,"Metadata enrichment must not overwrite the completed-list phase")

    def test_primary_network_exception_can_use_fallback(self):
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            factory.return_value.__enter__.return_value.extract_info.side_effect=[TimeoutError("TLS handshake timed out"),{"title":"Recovered","entries":[]}]
            scan(self.config)
            self.assertEqual(factory.call_count,2)
            self.assertTrue(any(c.args[0]=="meta" and c.kwargs["title"]=="Recovered" for c in emit.call_args_list))

    def test_download_youtube_network_fallback_and_subtitles(self):
        self.config.update(download_dir=self.temp.name, quality="1080", subtitles=True, data_dir=self.temp.name, items=[{
            "id":"ytfb", "media_id":"xyz", "title":"Clip", "platform":"YouTube", "url":"https://youtu.be/xyz"}])
        target = Path(self.temp.name) / "YouTube" / "ytfb-1080" / "Clip [xyz].mp4"
        calls = []
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit, patch("worker.shutil.which", return_value="/bin/ffmpeg"):
            def side_effect(url, download=True):
                calls.append(factory.call_args.args[0])
                if len(calls) == 1:
                    raise TimeoutError("connection timed out")
                target.write_bytes(b"video bytes")
                return {"id": "xyz"}
            factory.return_value.__enter__.return_value.extract_info.side_effect = side_effect
            download(self.config)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["source_address"], "0.0.0.0")
        self.assertIsNone(calls[1]["source_address"])
        self.assertTrue(calls[0]["writesubtitles"])
        self.assertTrue(any(c.args[0] == "file" for c in emit.call_args_list))
        self.assertTrue((Path(self.temp.name) / "worker.log").is_file())

    def test_download_audio_only_mp3_and_m4a(self):
        self.config.update(download_dir=self.temp.name, quality="audio_mp3", items=[{
            "id":"aud1", "media_id":"abc", "title":"Song", "platform":"YouTube", "url":"https://youtu.be/abc"}])
        target = Path(self.temp.name) / "YouTube" / "aud1-audio_mp3" / "Song [abc].mp3"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit, patch("worker.shutil.which", return_value="/bin/ffmpeg"):
            def save(url, download=True):
                target.write_bytes(b"fake mp3")
                return {"id": "abc"}
            factory.return_value.__enter__.return_value.extract_info.side_effect = save
            download(self.config)
            opts = factory.call_args.args[0]
            self.assertEqual(opts["format"], "bestaudio/best")
            self.assertEqual(opts["postprocessors"][0]["preferredcodec"], "mp3")
            self.assertTrue(any(c.args[0] == "file" and c.kwargs["files"][0].endswith(".mp3") for c in emit.call_args_list))

    def test_batch_scan_and_account_folder_sanitization(self):
        self.assertEqual(safe_account_folder("../evil/acc:name"), "_evil_acc_name")
        self.assertEqual(safe_account_folder(".."), "")
        cfg = {"operation": "batch_scan", "urls": ["https://youtu.be/aaa", "https://youtu.be/bbb"],
               "auth": {"browser": "none"}, "temp_dir": self.temp.name}
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit:
            factory.return_value.__enter__.return_value.extract_info.side_effect = [
                {"id": "aaa", "title": "First", "description": "Full caption line 1\nline 2", "webpage_url": "https://www.youtube.com/watch?v=aaa", "uploader": "CreatorA"},
                RuntimeError("unavailable"),
            ]
            batch_scan(cfg)
        items = [c.kwargs["item"] for c in emit.call_args_list if c.args[0] == "item"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["caption"], "Full caption line 1\nline 2")
        self.assertTrue(any(c.args[0] == "warning" for c in emit.call_args_list))

    def test_download_folder_by_account(self):
        self.config.update(download_dir=self.temp.name, quality="720", folder_by_account=True, items=[{
            "id": "acc1", "media_id": "abc", "title": "Clip", "uploader": "Mindtrap ID",
            "platform": "YouTube", "url": "https://youtu.be/abc"}])
        target = Path(self.temp.name) / "YouTube" / "Mindtrap ID" / "acc1-720" / "Clip [abc].mp4"
        with patch("yt_dlp.YoutubeDL") as factory, patch("worker.emit") as emit, patch("worker.shutil.which", return_value="/bin/ffmpeg"):
            def save(url, download=True):
                target.write_bytes(b"video")
                return {"id": "abc"}
            factory.return_value.__enter__.return_value.extract_info.side_effect = save
            download(self.config)
        file_event = next(c for c in emit.call_args_list if c.args[0] == "file")
        self.assertEqual(file_event.kwargs["files"], ["YouTube/Mindtrap ID/acc1-720/Clip [abc].mp4"])


if __name__ == "__main__":
    unittest.main()

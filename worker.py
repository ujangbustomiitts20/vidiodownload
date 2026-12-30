"""Isolated extractor process. Input: one JSON object on stdin; output: JSONL events."""
import hashlib
from contextlib import ExitStack
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from urllib.parse import urlparse

from media import AUDIO_QUALITIES, MEDIA_EXTENSIONS, instagram_profile, readable_error, source_url, scan_url, matches_date


def log_worker_error(config, stage, error):
    data_dir = config.get("data_dir")
    if not data_dir:
        return
    try:
        log_path = Path(data_dir) / "worker.log"
        if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.write_text("", encoding="utf-8")
        raw = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
        raw = re.sub(r"https?://\S+", "<url>", raw)
        raw = re.sub(r"(?i)(cookie|session|token|authorization|sig|signature|key)[=:\s]+\S+", r"\1=<redacted>", raw)
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{stage}] {type(error).__name__}: {raw[:400]}\n"
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def is_network_error(error):
    if isinstance(error, (OSError, TimeoutError)):
        return True
    lower = str(error).lower()
    return any(key in lower for key in (
        "timed out", "timeout", "connection", "network", "resolve",
        "nodename nor servname", "name or service not known", "unreachable",
        "reset by peer", "broken pipe", "eof occurred", "getaddrinfo",
    ))


def emit(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)


class Logger:
    def __init__(self, operation=None):
        self.last_error = None
        self.last_warning = None
        self.operation = operation
        self.last_stage = None
        self.connecting = True

    def debug(self, message):
        if self.operation != "scan" or not self.connecting:
            return
        lower = str(message).lower()
        stages = (("downloading api parameters", "Menghubungkan ke API playlist YouTube…"),
                  ("downloading api json", "Membaca daftar video dari API YouTube…"),
                  ("downloading webpage", "Memuat halaman YouTube…"),
                  ("downloading player", "Membaca informasi pemutar YouTube…"),
                  ("downloading android", "Membaca informasi video YouTube…"),
                  ("downloading ios", "Membaca informasi video YouTube…"))
        for match, safe in stages:
            if match in lower and safe != self.last_stage:
                self.last_stage = safe
                emit("scan_progress", phase="opening", message=safe)
                break

    def info(self, message):
        pass

    def warning(self, message):
        # Extractor logs can contain request URLs and authentication information.
        lower = str(message).lower()
        if any(key in lower for key in ("timed out", "timeout", "resolve", "connection", "sign in", "429", "javascript runtime", "challenge solver", "signature extraction failed")):
            safe = readable_error(message)
            if safe != self.last_warning:
                self.last_warning = safe
                emit("warning", message=safe)

    def error(self, message):
        self.last_error = message


def options(config):
    opts = {
        "quiet": True, "no_warnings": True, "logger": Logger(config.get("operation")),
        "socket_timeout": 25, "retries": 5, "extractor_retries": 2,
        "fragment_retries": 5, "nocheckcertificate": False,
        "retry_sleep_functions": {"http": lambda n: min(10, 2 ** n), "fragment": lambda n: min(10, 2 ** n)},
        "cachedir": False, "noprogress": True, "windowsfilenames": True,
        "js_runtimes": {},
        "ratelimit": config.get("rate_limit") or None,
    }
    platform = config.get("platform") or config.get("item", {}).get("platform")
    youtube = platform == "YouTube" or bool(config.get("items") and all(i.get("platform") == "YouTube" for i in config["items"]))
    first_item = (config.get("items") or [{}])[0]
    network = config.get("youtube_network", config.get("item", first_item).get("youtube_network", "ipv4"))
    if youtube and network == "ipv4":
        opts["source_address"] = "0.0.0.0"
    for runtime in ("deno", "node"):
        executable = shutil.which(runtime)
        if executable:
            opts["js_runtimes"][runtime] = {"path": executable}
            break
    auth = config.get("auth", {})
    if auth.get("browser") == "file":
        # yt-dlp writes its cookie jar on exit: use a per-worker copy to avoid races.
        import tempfile
        cookie_copy = tempfile.NamedTemporaryFile(prefix="cookies-", suffix=".txt", dir=config["temp_dir"], delete=False)
        cookie_copy.close()
        shutil.copyfile(auth["path"], cookie_copy.name)
        os.chmod(cookie_copy.name, 0o600)
        opts["cookiefile"] = cookie_copy.name
    elif auth.get("browser") not in (None, "none"):
        opts["cookiesfrombrowser"] = (auth["browser"],)
    return opts


def prepare_auth(config):
    """Read an explicitly selected browser once per operation, then use a private jar."""
    if config.get("auth", {}).get("browser") in (None, "none", "file"):
        return
    from yt_dlp import YoutubeDL
    path = Path(config["temp_dir"]) / "cookies-browser.txt"
    path.touch(mode=0o600)
    with YoutubeDL(options(config)) as ydl:
        ydl.cookiejar.save(str(path), ignore_discard=True, ignore_expires=True)
    os.chmod(path, 0o600)
    config["auth"] = {"browser": "file", "path": str(path)}


def instagram_session(loader, ydl_options):
    from yt_dlp import YoutubeDL
    with YoutubeDL(ydl_options) as ydl:
        cookies = {c.name: c.value for c in ydl.cookiejar
                   if c.domain.lstrip(".") in {"instagram.com", "www.instagram.com", "i.instagram.com"}}
    if not cookies.get("sessionid"):
        raise RuntimeError("login cookies missing")
    cookies.setdefault("csrftoken", "")
    # update_cookies alone does not mark Instaloader as logged in or set CSRF headers.
    loader.load_session("cookie-session", cookies)
    username = loader.test_login()
    if not username:
        raise RuntimeError("login session expired")
    loader.load_session(username, cookies)


def instagram_loader():
    import instaloader

    class FastRateController(instaloader.RateController):
        def sleep(self, secs):
            if secs > 30:
                raise RuntimeError("rate limit")
            super().sleep(secs)

    return instaloader.Instaloader(
        quiet=True, sleep=True, max_connection_attempts=1, request_timeout=25,
        rate_controller=lambda ctx: FastRateController(ctx),
    )


def instagram_entries(post, username):
    published = getattr(post, "date_utc", None)
    day = published.date().isoformat() if isinstance(published, datetime) else None
    if post.is_video:
        videos = [(0, post.url)]
    elif post.typename == "GraphSidecar":
        videos = [(i, node.display_url) for i, node in enumerate(post.get_sidecar_nodes(), 1) if node.is_video]
    else:
        return
    for index, thumbnail in videos:
        code = post.shortcode
        identity = f"{code}-{index}"
        raw_caption = (post.caption or "").strip()
        title = ((raw_caption or "Video " + code).split("\n")[0])[:200]
        yield {
            "id": hashlib.sha256(("Instagram:" + identity).encode()).hexdigest()[:20],
            "media_id": identity, "url": f"https://www.instagram.com/p/{code}/",
            "title": title, "caption": raw_caption[:4000] if raw_caption else "",
            "thumbnail": thumbnail, "duration": None,
            "uploader": username, "platform": "Instagram", "available": True,
            "instagram_shortcode": code, "sidecar_index": index,
            "upload_date": day,
        }


def scan_instagram_post(config, shortcode):
    import instaloader
    loader = instagram_loader()
    try:
        if config.get("auth", {}).get("browser") not in (None, "none"):
            instagram_session(loader, options(config))
        post = instaloader.Post.from_shortcode(loader.context, shortcode)
        username = post.owner_username
        emit("meta", title="@" + username, platform="Instagram", source=config["url"])
        count = 0
        for item in instagram_entries(post, username):
            if not matches_date(item, config):
                continue
            emit("item", item=item)
            count += 1
        emit("done", count=count, limited=False)
    finally:
        loader.close()


def upload_date(info):
    value = info.get("upload_date")
    if isinstance(value, str) and re.fullmatch(r"\d{8}", value):
        try:
            return date(int(value[:4]), int(value[4:6]), int(value[6:])).isoformat()
        except ValueError:
            pass
    stamp = info.get("timestamp")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        try:
            return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def entry(info, platform, fallback=None):
    identifier = str(info.get("id") or hashlib.sha256(str(info).encode()).hexdigest()[:16])
    url = info.get("webpage_url") or info.get("original_url") or info.get("url") or fallback
    if platform == "YouTube" and (not url or not str(url).startswith("http")):
        url = "https://www.youtube.com/watch?v=" + identifier
    try:
        url, _ = source_url(url)
    except (ValueError, TypeError):
        return None
    title = info.get("title") or info.get("description") or "Video " + identifier
    unavailable = title in {"[Private video]", "[Deleted video]"} or info.get("availability") in {"private", "premium_only", "subscriber_only", "needs_auth"}
    thumbs = info.get("thumbnails") or []
    thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
    if thumb and not str(thumb).startswith("https://"):
        thumb = None
    raw_caption = info.get("description") or ""
    if not isinstance(raw_caption, str):
        raw_caption = ""
    return {
        "id": hashlib.sha256((platform + ":" + identifier).encode()).hexdigest()[:20],
        "media_id": identifier, "url": url, "title": title[:300],
        "caption": raw_caption.strip()[:4000],
        "thumbnail": thumb, "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel") or "",
        "platform": platform, "available": not unavailable,
        "upload_date": upload_date(info),
    }


def scan_instagram(config):
    import instaloader
    username = instagram_profile(config["url"])
    loader = instagram_loader()
    try:
        if config.get("auth", {}).get("browser") not in (None, "none"):
            instagram_session(loader, options(config))
        profile = instaloader.Profile.from_username(loader.context, username)
        emit("meta", title="@" + profile.username, platform="Instagram", source=config["url"])
        seen = set()
        count = 0
        limit = config.get("limit", 50)
        errors = []
        # Reels and profile posts overlap. De-duplicate by shortcode/sidecar index.
        streams = [profile.get_reels, profile.get_posts]
        if not config["url"].rstrip("/").endswith("/reels"):
            streams.reverse()
        for get_stream in streams:
            if limit and count >= limit:
                break
            try:
                for post in get_stream():
                    if limit and count >= limit:
                        break
                    if post.shortcode in seen:
                        continue
                    seen.add(post.shortcode)
                    for item in instagram_entries(post, username):
                        if limit and count >= limit:
                            break
                        if not matches_date(item, config):
                            continue
                        emit("item", item=item)
                        count += 1
            except Exception as exc:
                errors.append(exc)
        if errors and not count:
            raise errors[-1]
        if errors:
            emit("warning", message="Sebagian daftar Instagram belum terbaca karena pembatasan akses. Video yang ditemukan tetap dapat dipilih.")
        emit("done", count=count, limited=bool(limit and count >= limit))
    finally:
        loader.close()


def scan(config):
    config = {**config, "operation": "scan", "url": scan_url(config["url"], config.get("mode", "auto"))[0]}
    if instagram_profile(config["url"]):
        if config.get("mode") == "single":
            raise ValueError("Gunakan tautan postingan atau reel untuk mode satu video.")
        return scan_instagram(config)
    if config["platform"] == "Instagram":
        post = re.match(r"/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?:/|$)", urlparse(config["url"]).path)
        if post:
            return scan_instagram_post(config, post.group(1))
    from yt_dlp import YoutubeDL
    opts = options(config)
    opts.update({"skip_download": True, "extract_flat": "in_playlist", "lazy_playlist": True,
                 "ignoreerrors": True, "noplaylist": config.get("mode") == "single"})
    if config["platform"] == "YouTube":
        opts.update(socket_timeout=10, retries=0, extractor_retries=0)
        public_playlist = urlparse(config["url"]).path.rstrip("/") == "/playlist" and config.get("auth", {}).get("browser") in {None, "none"}
        if public_playlist:
            # Use yt-dlp's documented playlist API path for anonymous playlists.
            # Authenticated/private playlists keep the webpage auth checks.
            opts["extractor_args"] = {"youtubetab": {"skip": ["webpage"]}}
    if config.get("limit") and not (config.get("date_from") or config.get("date_to")):
        opts["playlistend"] = config["limit"]
    count = 0
    missing_dates = 0
    seen = set()
    pending_dates = []
    scanned = 0
    filtered = bool(config.get("date_from") or config.get("date_to"))
    emit("scan_progress", phase="opening", message="Menyiapkan mesin pemindai…", checked=0, total=None)
    with ExitStack() as stack:
        ydl = stack.enter_context(YoutubeDL(opts))
        emit("scan_progress", phase="opening", message="Mesin siap. Menghubungkan ke API playlist YouTube…" if opts.get("extractor_args") else "Mesin siap. Menghubungi halaman sumber…")
        first_error = None
        try:
            info = ydl.extract_info(config["url"], download=False)
        except Exception as error:
            info, first_error = None, error
        if not info and config["platform"] == "YouTube":
            emit("scan_progress", phase="opening", message="Jalur pertama belum memberi hasil. Mencoba koneksi YouTube alternatif…")
            opts = {**opts, "logger": Logger("scan"), "source_address": None}
            opts.pop("extractor_args", None)
            ydl = stack.enter_context(YoutubeDL(opts))
            info = ydl.extract_info(config["url"], download=False)
        if not info:
            raise RuntimeError(opts["logger"].last_error or first_error or "Video unavailable")
        opts["logger"].connecting = False
        network = "ipv4" if opts.get("source_address") == "0.0.0.0" else "auto"
        emit("meta", title=(info.get("title") or info.get("uploader") or config["platform"]),
             platform=config["platform"], source=config["url"], youtube_network=network if config["platform"] == "YouTube" else None)
        emit("scan_progress", phase="listing", message="Mengumpulkan daftar video. File video belum diunduh.", checked=0, total=info.get("playlist_count"))
        entries = info.get("entries") if "entries" in info else [info]

        def enrich(item):
            previous = ydl.params.get("noplaylist")
            try:
                ydl.params["noplaylist"] = True
                details = ydl.extract_info(item["url"], download=False)
                item["upload_date"] = upload_date(details or {})
            except Exception:
                pass
            finally:
                ydl.params["noplaylist"] = previous

        for raw in entries or []:
            if not raw:
                continue
            if raw.get("_type") in {"playlist", "multi_video"} and "entries" in raw:
                emit("warning", message="Daftar ini berisi sub-playlist. Buka tautan playlist yang spesifik untuk memindainya.")
                continue
            item = entry(raw, config["platform"], config["url"])
            if item and config["platform"] == "YouTube":
                item["youtube_network"] = network
            scanned += 1
            needs_date = item and item["available"] and not item.get("upload_date") and config.get("include_dates") and "formats" not in raw
            if needs_date and filtered:
                emit("scan_progress", phase="filtering", message="Memeriksa tanggal unggah untuk filter…", checked=scanned, matched=count, total=info.get("playlist_count"))
                enrich(item)
            if item and not item.get("upload_date") and (filtered or not needs_date):
                missing_dates += 1
            if item and not matches_date(item, config):
                continue
            if item and item["id"] not in seen:
                emit("item", item=item)
                seen.add(item["id"])
                count += 1
                if needs_date and not filtered:
                    pending_dates.append(item)
            if config.get("limit") and count >= config["limit"]:
                break
        if pending_dates:
            # Publish the complete selectable list first. Optional dates must not
            # hold the first result behind full video/player extraction.
            for index, item in enumerate(pending_dates):
                emit("scan_progress", phase="dates", message="Daftar video siap diunduh. Melengkapi tanggal unggah…", checked=index, total=len(pending_dates))
                enrich(item)
                if item.get("upload_date"):
                    emit("item_update", item_id=item["id"], upload_date=item["upload_date"])
                else:
                    missing_dates += 1
            emit("scan_progress", phase="dates", message="Pembacaan tanggal selesai.", checked=len(pending_dates), total=len(pending_dates))
    if missing_dates and config.get("include_dates"):
        emit("warning", message=f"Tanggal unggahan {missing_dates} video belum tersedia dari sumber. Video tanpa tanggal tidak dimasukkan bila filter tanggal aktif.")
    emit("done", count=count, limited=bool(config.get("limit") and count >= config["limit"]))


def batch_scan(config):
    from yt_dlp import YoutubeDL
    urls = config.get("urls") or []
    emit("meta", title=f"Batch ({len(urls)} tautan)", platform="Multi", source=urls[0] if urls else "")
    seen = set()
    count = 0
    failed = 0
    loader = None
    try:
        for index, raw_url in enumerate(urls, 1):
            emit("scan_progress", phase="listing", message=f"Memeriksa tautan {index} dari {len(urls)}…", checked=index - 1, total=len(urls))
            try:
                normalized, platform = source_url(raw_url)
                if platform == "Instagram":
                    post_match = re.match(r"/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?:/|$)", urlparse(normalized).path)
                    if post_match:
                        import instaloader
                        if loader is None:
                            loader = instagram_loader()
                            if config.get("auth", {}).get("browser") not in (None, "none"):
                                instagram_session(loader, options(config))
                        post = instaloader.Post.from_shortcode(loader.context, post_match.group(1))
                        username = post.owner_username
                        for item in instagram_entries(post, username):
                            if item["id"] not in seen and matches_date(item, config):
                                emit("item", item=item)
                                seen.add(item["id"])
                                count += 1
                        continue
                item_cfg = {**config, "platform": platform}
                opts = options(item_cfg)
                opts.update({"skip_download": True, "noplaylist": True, "ignoreerrors": False})
                if platform == "YouTube":
                    opts.update(socket_timeout=12, retries=1, extractor_retries=1)
                with YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(normalized, download=False)
                if info and "entries" in info and info["entries"]:
                    info = next((e for e in info["entries"] if e), None)
                item = entry(info, platform, normalized) if info else None
                if item and item["id"] not in seen and matches_date(item, config):
                    emit("item", item=item)
                    seen.add(item["id"])
                    count += 1
                else:
                    failed += 1
            except Exception as exc:
                log_worker_error(config, "batch_scan", exc)
                failed += 1
        if failed and count:
            emit("warning", message=f"{failed} dari {len(urls)} tautan tidak dapat dibaca atau tidak sesuai filter. Video lain tetap bisa diunduh.")
        elif failed and not count:
            raise RuntimeError("Tidak ada video yang berhasil dibaca dari daftar tautan.")
        emit("done", count=count, limited=False)
    finally:
        if loader is not None:
            loader.close()


def safe_account_folder(name):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip()).strip(". ")
    return cleaned[:60] if cleaned and cleaned not in {".", ".."} else ""


def download(config):
    from yt_dlp import YoutubeDL
    root = Path(config["download_dir"])
    root.mkdir(parents=True, exist_ok=True)
    opts = options(config)
    quality = config.get("quality", "best")
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    if quality in AUDIO_QUALITIES:
        if quality == "audio_mp3":
            if not has_ffmpeg:
                raise ValueError("FFmpeg diperlukan untuk mengunduh audio MP3. Pilih Audio M4A atau pasang FFmpeg terlebih dahulu.")
            format_spec = "bestaudio/best"
            postprocessors = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
        else:
            format_spec = "bestaudio[ext=m4a]/bestaudio/best"
            postprocessors = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": "192"}] if has_ffmpeg else []
        opts.update({
            "format": format_spec,
            "noplaylist": True, "overwrites": False, "continuedl": True,
            "concurrent_fragment_downloads": 2, "restrictfilenames": False,
            "writethumbnail": False, "writeinfojson": False,
            "postprocessors": postprocessors,
        })
    else:
        height = "" if quality == "best" else f"[height<={int(quality)}]"
        if has_ffmpeg:
            format_spec = f"bv*{height}+ba/b{height}"
        else:
            format_spec = f"b{height}"
        opts.update({
            "format": format_spec, "merge_output_format": "mp4",
            # Keep resolution first; prefer browser-friendly codecs at that resolution.
            "format_sort": ["res", "vcodec:h264", "acodec:aac"],
            "noplaylist": True, "overwrites": False, "continuedl": True,
            "concurrent_fragment_downloads": 2, "restrictfilenames": False,
            "writethumbnail": False, "writeinfojson": False,
            "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}] if has_ffmpeg else [],
        })
    if config.get("subtitles"):
        opts.update({
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["id", "en", "en-orig"],
            "subtitlesformat": "srt/vtt/best",
        })
    for item in config["items"]:
        key = item["id"]
        emit("start", item_id=key)
        # One folder per identity/quality prevents collisions and duplicate downloads.
        platform_dir = root / item["platform"].split(" /")[0]
        account = safe_account_folder(item.get("uploader")) if config.get("folder_by_account") else ""
        folder = (platform_dir / account / f"{key}-{quality}") if account else (platform_dir / f"{key}-{quality}")
        folder.mkdir(parents=True, exist_ok=True)
        existing = completed_files(folder)
        if existing:
            emit("file", item_id=key, files=[p.relative_to(root).as_posix() for p in existing], skipped=True)
            continue
        last_emit = 0

        def hook(data):
            nonlocal last_emit
            now = time.monotonic()
            if now - last_emit < 0.4 and data.get("status") != "finished":
                return
            last_emit = now
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            emit("progress", item_id=key,
                 progress=min(98, round(downloaded / total * 98, 1)) if total else 0,
                 speed=data.get("speed") or 0, eta=data.get("eta"),
                 stage="processing" if data.get("status") == "finished" else "downloading")

        item_opts = {**opts, "progress_hooks": [hook],
                     "outtmpl": str(folder / "%(title).120B [%(id)s].%(ext)s")}
        try:
            # Profiles discovered through Instaloader are refreshed at download time;
            # signed CDN URLs are never persisted in the scan record.
            if item.get("instagram_shortcode"):
                import instaloader
                loader = instagram_loader()
                try:
                    if config.get("auth", {}).get("browser") not in (None, "none"):
                        instagram_session(loader, opts)
                    post = instaloader.Post.from_shortcode(loader.context, item["instagram_shortcode"])
                    index = item.get("sidecar_index", 0)
                    video = post.video_url if not index else list(post.get_sidecar_nodes())[index - 1].video_url
                    if not video:
                        raise RuntimeError("Video unavailable")
                    with YoutubeDL(item_opts) as ydl:
                        info = ydl.extract_info(video, download=False)
                        info.update({"title": item["title"], "id": item["media_id"]})
                        ydl.process_ie_result(info, download=True)
                finally:
                    loader.close()
            else:
                try:
                    with YoutubeDL(item_opts) as ydl:
                        ydl.extract_info(item["url"], download=True)
                except Exception as first_exc:
                    if item.get("platform") == "YouTube" and item_opts.get("source_address") == "0.0.0.0" and is_network_error(first_exc):
                        log_worker_error(config, "download-ipv4-fallback", first_exc)
                        fallback_opts = {**item_opts, "source_address": None, "logger": Logger("download")}
                        with YoutubeDL(fallback_opts) as ydl:
                            ydl.extract_info(item["url"], download=True)
                    else:
                        raise
            files = finalize_files(folder)
            if not files:
                raise RuntimeError("Tidak ada file media yang dihasilkan.")
            emit("file", item_id=key, files=[p.relative_to(root).as_posix() for p in files], skipped=False)
        except Exception as exc:
            log_worker_error(config, "download", exc)
            emit("item_error", item_id=key, message=readable_error(exc))
    emit("done")


def completed_files(folder):
    # The marker is written only after all streams have been merged/remuxed.
    marker = folder / ".complete.json"
    if marker.is_file():
        try:
            names = json.loads(marker.read_text())
            files = [folder / name for name in names if Path(name).name == name]
            if files and all(p.is_file() and p.stat().st_size > 0 for p in files):
                return files
        except (ValueError, OSError):
            pass
    return []


def finalize_files(folder):
    files = [p for p in folder.iterdir() if p.suffix.lower() in MEDIA_EXTENSIONS
             and p.is_file() and p.stat().st_size > 0
             and not re.search(r"\.f\d+\.[^.]+$", p.name)]
    if files:
        (folder / ".complete.json").write_text(json.dumps([p.name for p in files]))
    return files


def preview(config):
    from yt_dlp import YoutubeDL
    item = config["item"]
    opts = options(config)
    opts.update({"skip_download": True, "noplaylist": True,
                 "format": "best[ext=mp4][height<=720][protocol=https]/best[height<=720][protocol=https]/best[protocol=https]"})
    if item.get("instagram_shortcode"):
        import instaloader
        loader = instagram_loader()
        try:
            if config.get("auth", {}).get("browser") not in (None, "none"):
                instagram_session(loader, opts)
            post = instaloader.Post.from_shortcode(loader.context, item["instagram_shortcode"])
            index = item.get("sidecar_index", 0)
            url = post.video_url if not index else list(post.get_sidecar_nodes())[index - 1].video_url
            if not url:
                raise ValueError("Video tidak tersedia untuk pratinjau.")
            emit("preview", url=url, mime="video/mp4", headers={"Referer": "https://www.instagram.com/", "User-Agent": "Mozilla/5.0"})
        finally:
            loader.close()
        return
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(item["url"], download=False)
        if not info or info.get("entries") is not None or not info.get("url"):
            raise ValueError("Video ini belum menyediakan format pratinjau langsung. Buka video sumber atau unduh terlebih dahulu.")
        url = info["url"]
        protocol = info.get("protocol") or urlparse(url).scheme
        if protocol not in {"https", "http"} or info.get("vcodec") == "none" or info.get("acodec") == "none":
            raise ValueError("Format pratinjau dengan video dan audio belum tersedia. Buka sumber atau unduh video terlebih dahulu.")
        headers = dict(info.get("http_headers") or {})
        cookie = ydl.cookiejar.get_cookie_header(url)
        if cookie:
            headers["Cookie"] = cookie
        emit("preview", url=url, headers=headers, mime="video/webm" if info.get("ext") == "webm" else "video/mp4")


if __name__ == "__main__":
    config = json.load(sys.stdin)
    try:
        prepare_auth(config)
        if config["operation"] == "scan":
            scan(config)
        elif config["operation"] == "batch_scan":
            batch_scan(config)
        elif config["operation"] == "preview":
            preview(config)
        else:
            download(config)
    except ModuleNotFoundError:
        emit("error", message="Dependensi mesin belum lengkap. Jalankan Mulai.command untuk memasangnya, lalu coba lagi.")
        sys.exit(1)
    except Exception as exc:
        log_worker_error(config, config.get("operation", "worker"), exc)
        emit("error", message=str(exc) if isinstance(exc, ValueError) else readable_error(exc))
        sys.exit(1)
    finally:
        for file in Path(config["temp_dir"]).glob("cookies-*.txt"):
            file.unlink(missing_ok=True)

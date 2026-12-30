"""Prepare browser-compatible local playback copies without changing downloads."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid

from media import AUDIO_EXTENSIONS
from playback import item_media


def probe_media(path):
    executable = shutil.which("ffprobe")
    if not executable:
        return None
    result = subprocess.run([executable, "-v", "error", "-show_entries",
        "stream=codec_type,codec_name,pix_fmt:format=format_name,duration", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise ValueError("File video tidak dapat dibaca. File mungkin belum lengkap atau rusak.")
    return json.loads(result.stdout)


def browser_compatible(info, path):
    if path.suffix.lower() in AUDIO_EXTENSIONS:
        return True
    if not info or path.suffix.lower() not in {".mp4", ".m4v"}:
        return False
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    return bool(video and video.get("codec_name") == "h264" and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
                and all(s.get("codec_name") == "aac" for s in audio))


class LocalPlayback:
    def __init__(self, manager):
        self.manager = manager
        self.root = manager.data_dir / "playback"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-player")
        self.records = {}
        self.by_source = {}
        self.processes = {}
        self.closed = False

    @staticmethod
    def public(record):
        return {key: record[key] for key in ("id", "status", "progress", "message", "converted", "stream_url") if key in record}

    def fingerprint(self, path):
        stat = path.stat()
        relative = path.resolve().relative_to(self.manager.download_dir).as_posix()
        value = f"h264-aac-720-v2:{relative}:{stat.st_size}:{stat.st_mtime_ns}"
        return hashlib.sha256(value.encode()).hexdigest()

    def prepare(self, job_id, item_id, index=0, force=False, direct=False, background=False):
        direct = direct and not force
        path = item_media(self.manager, job_id, item_id, index)
        key = self.fingerprint(path)
        with self.lock:
            if self.closed:
                raise ValueError("Aplikasi sedang ditutup.")
            old = self.records.get(self.by_source.get(key))
            if old and old["status"] in {"preparing", "converting", "queued"}:
                old["active"] = old.get("active", False) or not background
                old["active_until"] = time.monotonic() + 180
                return self.public(old)
            if old and old["status"] == "ready" and (not force or old["converted"]):
                if old.get("media", path).is_file():
                    old["active"] = old.get("active", False) or not background
                    old["active_until"] = time.monotonic() + 180
                    return self.public(old)
            if not direct and sum(r["status"] in {"preparing", "converting", "queued"} for r in self.records.values()) >= 4:
                raise ValueError("Masih menyiapkan video lain. Tunggu atau tutup pemutar yang sedang disiapkan.")
            key_id = uuid.uuid4().hex
            target = self.root / (key + ".mp4")
            if not target.is_file():
                stat = path.stat()
                legacy_key = hashlib.sha256(f"h264-aac-720-v1:{path}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
                legacy = self.root / (legacy_key + ".mp4")
                if legacy.is_file() and legacy.stat().st_size > 0:
                    legacy.replace(target)
            record = {"id": key_id, "status": "queued", "progress": 0, "message": "Memeriksa format video…",
                      "converted": False, "source": path, "fingerprint": key, "target": target,
                      "active": not background,
                      "active_until": time.monotonic() + 180,
                      "item_id": item_id, "index": index,
                      "stream_url": f"/api/local-playback/{key_id}/stream"}
            if target.is_file() and target.stat().st_size > 0:
                record.update(status="ready", progress=100, converted=True, media=target,
                              message="Versi yang cocok untuk browser siap diputar.")
            elif direct and not force:
                # Let the actual browser decide which codecs it supports. AV1/Opus
                # works on many browsers; it must not trigger a full transcode first.
                record.update(status="ready", progress=100, media=path,
                              message="Memutar file lokal langsung.")
            self.records[key_id] = record
            self.by_source[key] = key_id
            if record["status"] != "ready":
                self.pool.submit(self.prepare_file, key_id, force)
            return self.public(record)

    def get(self, key):
        with self.lock:
            record = self.records.get(key)
            if not record:
                raise ValueError("Sesi pemutar tidak ditemukan. Tekan Play lagi.")
            return self.public(record)

    def cancel(self, key):
        with self.lock:
            record = self.records.get(key)
            if not record:
                return
            record["active"] = False
            if record["status"] in {"ready", "failed", "cancelled"}:
                return
            record.update(status="cancelled", message="Penyiapan video dihentikan.")
            process = self.processes.get(key)
            if process:
                self.manager.stop_process(process)

    def prepare_file(self, key, force):
        process = None
        temporary = self.root / (key + ".part.mp4")
        timer = None
        acquired = False
        try:
            with self.lock:
                record = self.records[key]
                if self.closed or record["status"] == "cancelled":
                    return
                record["status"] = "preparing"
            while not self.closed and record["status"] != "cancelled":
                acquired = self.manager.media_slots.acquire(timeout=.25)
                if acquired:
                    break
            if not acquired or self.closed or record["status"] == "cancelled":
                return
            info = probe_media(record["source"])
            with self.lock:
                if self.closed or record["status"] == "cancelled":
                    return
                if not force and browser_compatible(info, record["source"]):
                    record.update(status="ready", progress=100, media=record["source"], message="Video siap diputar.")
                    return
                executable = shutil.which("ffmpeg")
                if not executable:
                    raise ValueError("FFmpeg diperlukan untuk menyiapkan video ini agar cocok dengan browser. Pasang FFmpeg, lalu tekan Play lagi.")
                duration = float((info or {}).get("format", {}).get("duration") or 0)
                record.update(status="converting", message="Menyiapkan versi video yang cocok untuk browser…")
                threads = str(self.manager.collection.preferences["conversion_threads"])
                command = [executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_threads", "1", "-threads", threads, "-i", str(record["source"]),
                    "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
                    "-vf", "scale=w=min(1280\\,iw):h=min(720\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
                    "-c:v", "libx264", "-threads", threads, "-preset", "veryfast", "-crf", "22", "-profile:v", "high", "-level:v", "4.0", "-r", "30",
                    "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000", "-movflags", "+faststart",
                    "-progress", "pipe:1", "-nostats", str(temporary)]
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", start_new_session=os.name == "posix")
                self.processes[key] = process
            timer = threading.Timer(10800, self.manager.stop_process, [process])
            timer.daemon = True
            timer.start()
            for line in process.stdout:
                if line.startswith("out_time_us=") and duration:
                    try:
                        progress = min(99, max(0, round(float(line.strip().split("=", 1)[1]) / 1000000 / duration * 100)))
                    except ValueError:
                        continue
                    with self.lock:
                        record["progress"] = progress
            code = process.wait()
            with self.lock:
                if self.closed or record["status"] == "cancelled":
                    return
                if code != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
                    raise ValueError("Versi pemutar belum berhasil disiapkan. Coba lagi; file sumber mungkin tidak lengkap atau ruang penyimpanan tidak cukup.")
                # Publish only complete files. Range requests must never read a partial MP4.
                if self.fingerprint(record["source"]) != record["fingerprint"]:
                    raise ValueError("File sumber berubah selama penyiapan. Tekan Play lagi.")
                if os.name == "posix":
                    temporary.chmod(0o600)
                temporary.replace(record["target"])
                record.update(status="ready", progress=100, converted=True, media=record["target"],
                              active_until=time.monotonic() + 180, message="Versi yang cocok untuk browser siap diputar.")
            self.prune()
        except Exception as error:
            with self.lock:
                record = self.records.get(key)
                if record and record["status"] != "cancelled":
                    record.update(status="failed", message=str(error) if isinstance(error, ValueError) else "File belum berhasil disiapkan. Periksa FFmpeg dan ruang penyimpanan, lalu coba lagi.")
        finally:
            if timer:
                timer.cancel()
            if process:
                if process.poll() is None:
                    self.manager.stop_process(process)
                process.wait()
                if process.stdout:
                    process.stdout.close()
            temporary.unlink(missing_ok=True)
            if acquired:
                self.manager.media_slots.release()
            with self.lock:
                self.processes.pop(key, None)

    def media(self, key):
        with self.lock:
            record = self.records.get(key)
            if not record or record["status"] != "ready":
                raise ValueError("Video masih disiapkan atau sesi sudah berakhir.")
            source = record["source"].resolve()
            if not source.is_relative_to(self.manager.download_dir) or not source.is_file() or self.fingerprint(source) != record["fingerprint"]:
                raise ValueError("File unduhan sudah dipindahkan atau berubah. Tekan Play lagi.")
            path = record["media"].resolve()
            root = self.root if record["converted"] else self.manager.download_dir
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("File pemutar tidak ditemukan. Tekan Play lagi.")
            record["active"] = True
            record["active_until"] = time.monotonic() + 180
            if record["converted"]:
                path.touch()
            return path

    def in_use(self, path):
        with self.lock:
            return any(r["source"] == path and self.pinned(r) for r in self.records.values())

    @staticmethod
    def pinned(record):
        return (record.get("active") and record.get("active_until", 0) > time.monotonic()) or record["status"] in {"queued", "preparing", "converting"}

    def heartbeat(self, path):
        with self.lock:
            for record in self.records.values():
                if record["source"] == path and record.get("active"):
                    record["active_until"] = time.monotonic() + 180

    def heartbeat_item(self, item_id, index):
        with self.lock:
            for record in self.records.values():
                if record.get("item_id") == item_id and record.get("index") == index and record.get("active"):
                    record["active_until"] = time.monotonic() + 180

    def prune(self, clear=False):
        with self.lock:
            pinned = {r["target"] for r in self.records.values() if self.pinned(r)}
            files = sorted((p for p in self.root.glob("*.mp4") if ".part." not in p.name), key=lambda p: p.stat().st_mtime)
            total = sum(p.stat().st_size for p in files)
            limit = 0 if clear else self.manager.collection.preferences["cache_limit_mib"] * 1024 * 1024
            removed = 0
            for path in files:
                if total <= limit:
                    break
                if path not in pinned:
                    size = path.stat().st_size
                    path.unlink(missing_ok=True)
                    total -= size
                    removed += size
            return {"removed_bytes": removed, "remaining_bytes": total}

    def close(self):
        with self.lock:
            self.closed = True
            for process in self.processes.values():
                self.manager.stop_process(process)
        self.pool.shutdown(wait=True, cancel_futures=True)

"""Ambil — local video download manager. Start with: python3 server.py"""
import argparse
import atexit
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse
import uuid
import zipfile

from flask import Flask, Response, jsonify, request, send_file, send_from_directory, stream_with_context
from werkzeug.exceptions import HTTPException

from media import BROWSERS, QUALITY, TERMINAL, source_url, scan_url, date_filters
from playback import Playback, item_media
from localplayback import LocalPlayback
from playlists import Playlists
from collection import Collection
from backups import Backups, MAX_BYTES

BASE = Path(__file__).resolve().parent
SCAN_IDLE_TIMEOUT = 120


def uid():
    return uuid.uuid4().hex[:16]


class Manager:
    def __init__(self, data_dir, download_dir, worker_path=None):
        self.data_dir = Path(data_dir).resolve()
        self.download_dir = Path(download_dir).resolve()
        self.worker_path = Path(worker_path or BASE / "worker.py")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.download_condition = threading.Condition(self.lock)
        self.state_condition = threading.Condition(self.lock)
        self.state_version = 0
        self.active_downloads = 0
        self.closed = False
        self.processes = {}
        self.engine_process = None
        self.runs = {}
        self.media_slots = threading.Semaphore(1)
        self.last_persist = {}
        self.scanners = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scan")
        self.downloader = ThreadPoolExecutor(max_workers=3, thread_name_prefix="download")
        self.db_path = self.data_dir / "state.sqlite3"
        with sqlite3.connect(self.db_path, timeout=15) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA busy_timeout=15000")
            db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, kind TEXT, data TEXT)")
            records = db.execute("SELECT kind, data FROM records").fetchall()
        self.scans = {}
        self.jobs = {}
        for kind, data in records:
            record = json.loads(data)
            if record["status"] not in TERMINAL:
                record["status"] = "paused" if kind == "job" else "cancelled"
                record["error"] = "Aplikasi sebelumnya ditutup. Lanjutkan antrean atau pindai ulang sumber."
                for item in record.get("items", []):
                    if item.get("status") in {"queued", "downloading", "processing"}:
                        item["status"] = "paused" if kind == "job" else "cancelled"
                        item["speed"] = 0
            (self.scans if kind == "scan" else self.jobs)[record["id"]] = record
            self.persist(kind, record)
        self.playlists = Playlists(self)
        self.collection = Collection(self)

    def notify_state(self):
        with self.lock:
            self.state_version += 1
            self.state_condition.notify_all()

    def persist(self, kind, record):
        with sqlite3.connect(self.db_path, timeout=15) as db:
            db.execute("INSERT OR REPLACE INTO records VALUES (?, ?, ?)",
                       (record["id"], kind, json.dumps(record, ensure_ascii=False)))
        self.notify_state()

    def auth(self, payload):
        browser = payload.get("browser", "none")
        if browser not in BROWSERS:
            raise ValueError("Pilihan sesi browser tidak valid.")
        auth = {"browser": browser}
        if browser == "file":
            cookie_id = payload.get("cookie_id", "")
            if not isinstance(cookie_id, str) or not cookie_id.isalnum() or len(cookie_id) != 16:
                raise ValueError("Impor file cookies terlebih dahulu di Pengaturan.")
            path = self.data_dir / "cookies" / (cookie_id + ".txt")
            if not path.is_file():
                raise ValueError("File cookies sudah tidak tersedia. Impor ulang melalui Pengaturan.")
            auth.update(path=str(path), cookie_id=cookie_id)
        return auth

    def add_scan(self, payload):
        url, platform = source_url(payload.get("url"))
        try:
            limit = int(payload.get("limit", 50))
        except (ValueError, TypeError):
            raise ValueError("Batas video harus berupa angka.")
        if not 0 <= limit <= 10000:
            raise ValueError("Batas video harus 0 (semua) sampai 10.000.")
        mode = payload.get("mode", "auto")
        if mode not in {"auto", "single"}:
            raise ValueError("Mode pemindaian tidak valid.")
        url, platform = scan_url(url, mode)
        auth = self.auth(payload)
        dates = date_filters(payload)
        with self.lock:
            if sum(s["status"] not in TERMINAL for s in self.scans.values()) >= 2:
                raise ValueError("Masih ada pemindaian berjalan. Tunggu atau hentikan terlebih dahulu.")
            record = {"id": uid(), "url": url, "platform": platform, "title": platform,
                      "status": "queued", "items": [], "created": time.time(), "error": None,
                      "warning": None, "limited": False, "limit": limit, "mode": mode, "auth": auth, **dates}
            self.scans[record["id"]] = record
            self.persist("scan", record)
        config = {"operation": "scan", "url": url, "platform": platform,
                  "limit": limit, "mode": mode, "auth": auth, "data_dir": str(self.data_dir), **dates}
        self.scanners.submit(self.execute, "scan", record["id"], config)
        return self.public(record)

    def add_batch_scan(self, payload):
        raw_urls = payload.get("urls")
        if not isinstance(raw_urls, list) or not 1 <= len(raw_urls) <= 50:
            raise ValueError("Masukkan 1 sampai 50 tautan (satu tautan per baris).")
        cleaned = []
        seen = set()
        for value in raw_urls:
            if not isinstance(value, str) or not value.strip():
                continue
            normalized, _ = source_url(value)
            if normalized not in seen:
                seen.add(normalized)
                cleaned.append(normalized)
        if not cleaned:
            raise ValueError("Masukkan minimal satu tautan yang valid.")
        auth = self.auth(payload)
        dates = date_filters(payload)
        with self.lock:
            if sum(s["status"] not in TERMINAL for s in self.scans.values()) >= 2:
                raise ValueError("Masih ada pemindaian berjalan. Tunggu atau hentikan terlebih dahulu.")
            record = {"id": uid(), "url": cleaned[0], "platform": "Multi", "title": f"Batch ({len(cleaned)} tautan)",
                      "status": "queued", "items": [], "created": time.time(), "error": None,
                      "warning": None, "limited": False, "limit": len(cleaned), "mode": "batch", "auth": auth, **dates}
            self.scans[record["id"]] = record
            self.persist("scan", record)
        config = {"operation": "batch_scan", "urls": cleaned, "auth": auth, "data_dir": str(self.data_dir), **dates}
        self.scanners.submit(self.execute, "scan", record["id"], config)
        return self.public(record)

    def add_job(self, payload):
        quality = payload.get("quality", "best")
        if quality not in QUALITY:
            raise ValueError("Kualitas video tidak valid.")
        subtitles = payload.get("subtitles", False)
        if type(subtitles) is not bool:
            raise ValueError("Pilihan subtitle tidak valid.")
        keys = payload.get("item_ids")
        if not isinstance(keys, list) or not keys or not all(isinstance(x, str) for x in keys):
            raise ValueError("Pilih minimal satu video untuk diunduh.")
        with self.lock:
            scan = self.scans.get(payload.get("scan_id"))
            if not scan:
                raise ValueError("Pemindaian tidak ditemukan. Pindai tautan terlebih dahulu.")
            if sum(j["status"] not in TERMINAL for j in self.jobs.values()) >= 20:
                raise ValueError("Antrean penuh. Tunggu unduhan selesai sebelum menambah lagi.")
            found = {i["id"]: i for i in scan["items"] if i.get("available", True)}
            if not set(keys).issubset(found):
                raise ValueError("Ada video yang tidak tersedia dalam hasil pemindaian.")
            items = [{**deepcopy(found[key]), "status": "queued", "progress": 0, "files": [],
                      "error": None, "speed": 0, "eta": None} for key in dict.fromkeys(keys)]
            record = {"id": uid(), "scan_id": scan["id"], "title": scan["title"],
                      "platform": scan["platform"], "status": "queued", "items": items,
                      "youtube_network": scan.get("youtube_network", "ipv4"),
                      "quality": quality, "subtitles": subtitles, "created": time.time(), "error": None,
                      "auth": self.auth(payload) if "browser" in payload else deepcopy(scan["auth"])}
            self.jobs[record["id"]] = record
            self.persist("job", record)
        self.submit_job(record)
        self.collection.invalidate()
        return self.public(record)

    def submit_job(self, record):
        with self.lock:
            run = uid()
            self.runs[record["id"]] = run
            config = {"operation": "download", "items": deepcopy([i for i in record["items"] if i["status"] != "completed"]),
                      "quality": record["quality"], "subtitles": bool(record.get("subtitles", False)),
                      "auth": deepcopy(record["auth"]),
                      "platform": record["platform"], "youtube_network": record.get("youtube_network", "ipv4"),
                      "rate_limit": int(self.collection.preferences["download_rate_mib"] * 1024 * 1024),
                      "folder_by_account": bool(self.collection.preferences.get("folder_by_account", False)),
                      "download_dir": str(self.download_dir), "data_dir": str(self.data_dir)}
            self.downloader.submit(self.execute, "job", record["id"], config, run)

    def pause(self, key):
        with self.lock:
            record = self.jobs.get(key)
            if not record or record["status"] in TERMINAL:
                raise ValueError("Antrean ini tidak dapat dijeda.")
            self.runs[key] = uid()
            record.update(status="paused", error=None)
            for item in record["items"]:
                if item["status"] != "completed":
                    item.update(status="paused", speed=0, eta=None)
            process = self.processes.get(key)
            if process:
                self.stop_process(process)
            self.persist("job", record)
            self.download_condition.notify_all()
            return self.public(record)

    def resume(self, key):
        with self.lock:
            record = self.jobs.get(key)
            if not record or record["status"] != "paused":
                raise ValueError("Antrean ini tidak sedang dijeda.")
            record.update(status="queued", error=None)
            for item in record["items"]:
                if item["status"] != "completed":
                    item.update(status="queued", error=None, speed=0, eta=None)
            self.persist("job", record)
            self.submit_job(record)
            return self.public(record)

    def retry(self, key, payload):
        with self.lock:
            old = self.jobs.get(key)
            if not old or old["status"] not in TERMINAL:
                raise ValueError("Unduhan masih berjalan atau tidak ditemukan.")
            keys = [i["id"] for i in old["items"] if i["status"] != "completed"]
            if not keys:
                raise ValueError("Semua video dalam antrean ini sudah selesai.")
            scan = self.scans.get(old["scan_id"])
            if not scan:
                raise ValueError("Sumber pemindaian untuk antrean ini sudah dihapus. Pindai ulang tautannya.")
            # A fresh session may be chosen after a login/access failure.
            auth = self.auth(payload) if "browser" in payload else old["auth"]
            scan["auth"] = auth
            return self.add_job({"scan_id": old["scan_id"], "item_ids": keys,
                                 "quality": old["quality"], "subtitles": bool(old.get("subtitles", False))})

    def _job_has_files(self, job):
        for item in job.get("items", []):
            for name in item.get("files", []):
                path = (self.download_dir / name.replace("\\", "/")).resolve()
                if path.is_relative_to(self.download_dir) and path.is_file():
                    return True
        return False

    def _playlist_refs(self):
        job_refs, scan_refs = set(), set()
        for playlist in self.playlists.all():
            for entry in playlist.get("entries", []):
                if entry.get("kind") == "local" and entry.get("job_id"):
                    job_refs.add(entry["job_id"])
                elif entry.get("kind") == "source" and entry.get("scan_id"):
                    scan_refs.add(entry["scan_id"])
        return job_refs, scan_refs

    def delete_job(self, key):
        with self.lock:
            job = self.jobs.get(key)
            if not job:
                raise ValueError("Riwayat unduhan tidak ditemukan.")
            if job["status"] not in TERMINAL:
                raise ValueError("Hentikan unduhan yang sedang berjalan terlebih dahulu.")
            if self._job_has_files(job):
                raise ValueError("Riwayat ini masih memiliki file tersimpan. Hapus file melalui Perpustakaan terlebih dahulu.")
            job_refs, _ = self._playlist_refs()
            if key in job_refs:
                raise ValueError("Riwayat ini masih dipakai di Playlist saya.")
            self.jobs.pop(key, None)
            with sqlite3.connect(self.db_path, timeout=15) as db:
                db.execute("DELETE FROM records WHERE id=? AND kind='job'", (key,))
            self.collection.invalidate()
            return {"ok": True}

    def clear_failed_history(self):
        with self.lock:
            job_refs, scan_refs = self._playlist_refs()
            removed_jobs = []
            for key, job in list(self.jobs.items()):
                if job["status"] in {"failed", "cancelled"} and key not in job_refs and not self._job_has_files(job):
                    removed_jobs.append(key)
            for key in removed_jobs:
                self.jobs.pop(key, None)
            active_scan_refs = {j.get("scan_id") for j in self.jobs.values()} | scan_refs
            removed_scans = []
            for key, scan in list(self.scans.items()):
                if scan["status"] in {"failed", "cancelled"} and key not in active_scan_refs:
                    removed_scans.append(key)
            for key in removed_scans:
                self.scans.pop(key, None)
            if removed_jobs or removed_scans:
                with sqlite3.connect(self.db_path, timeout=15) as db:
                    for key in removed_jobs:
                        db.execute("DELETE FROM records WHERE id=? AND kind='job'", (key,))
                    for key in removed_scans:
                        db.execute("DELETE FROM records WHERE id=? AND kind='scan'", (key,))
                self.collection.invalidate()
            return {"deleted_jobs": len(removed_jobs), "deleted_scans": len(removed_scans)}

    @staticmethod
    def public(record):
        result = deepcopy(record)
        result.pop("auth", None)
        return result

    def state(self, compact=False, scan_id=None):
        with self.lock:
            ordered_scans = sorted(self.scans.values(), key=lambda s: s["created"], reverse=True)[:20]
            active_id = scan_id if (scan_id and any(s["id"] == scan_id for s in ordered_scans)) else (ordered_scans[0]["id"] if ordered_scans else None)
            scans = []
            for s in ordered_scans:
                pub = self.public(s)
                pub["item_count"] = len(s.get("items", []))
                if compact and s["id"] != active_id:
                    pub["items"] = []
                    pub["compact"] = True
                scans.append(pub)
            return {
                "scans": scans,
                "jobs": [self.public(j) for j in sorted(self.jobs.values(), key=lambda j: j["created"], reverse=True)],
                "download_dir": str(self.download_dir),
                "playlists": self.playlists.all(),
                "preferences": dict(self.collection.preferences),
                "favorites": self.collection.rows("favorites"),
                "watch": self.collection.watch_summary(),
                "meta": self.collection.meta_summary(),
                "downloaded_ids": sorted(self.collection.downloaded_ids()),
                "api_version": 5,
            }

    def cancel(self, kind, key):
        with self.lock:
            record = (self.scans if kind == "scan" else self.jobs).get(key)
            if not record:
                raise ValueError("Antrean tidak ditemukan.")
            if record["status"] in TERMINAL:
                return self.public(record)
            record["status"] = "cancelled"
            for item in record["items"]:
                if item.get("status") in {"queued", "downloading", "processing", "paused"}:
                    item["status"] = "cancelled"
                    item["speed"] = 0
            process = self.processes.get(key)
            if process:
                self.stop_process(process)
            self.persist(kind, record)
            self.download_condition.notify_all()
            return self.public(record)

    @staticmethod
    def stop_process(process):
        try:
            if process.poll() is not None:
                return
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, ProcessLookupError, subprocess.TimeoutExpired):
            pass

    def execute(self, kind, key, config, run=None):
        slot_acquired = False
        with self.lock:
            record = (self.scans if kind == "scan" else self.jobs)[key]
            if kind == "job":
                while True:
                    if record["status"] in {"cancelled", "paused"} or self.closed or (run and self.runs.get(key) != run):
                        return
                    limit = max(1, int(self.collection.preferences.get("max_concurrent_downloads", 1)))
                    if self.active_downloads < limit:
                        self.active_downloads += 1
                        slot_acquired = True
                        break
                    self.download_condition.wait(timeout=1.0)
            else:
                if record["status"] in {"cancelled", "paused"} or self.closed or (run and self.runs.get(key) != run):
                    return
            record["status"] = "scanning" if kind == "scan" else "downloading"
            self.persist(kind, record)
        process = None
        finished = threading.Event()
        last_activity = [time.monotonic()]
        # Each operation owns its own temp directory, including cookie copies.
        with tempfile.TemporaryDirectory(prefix="task-", dir=self.data_dir) as task_dir:
            config["temp_dir"] = task_dir
            try:
                process = subprocess.Popen([sys.executable, "-u", str(self.worker_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", start_new_session=os.name == "posix", cwd=BASE)
                with self.lock:
                    self.processes[key] = process
                    if record["status"] in {"cancelled", "paused"} or self.closed or (run and self.runs.get(key) != run):
                        self.stop_process(process)
                process.stdin.write(json.dumps(config))
                process.stdin.close()
                if kind == "scan" and config.get("platform") == "YouTube":
                    threading.Thread(target=self.watch_scan, args=(key, process, last_activity, finished),
                                     daemon=True, name="youtube-scan-timeout").start()
                # Scan deadlines prevent long extractor backoffs from trapping the UI.
                timer = threading.Timer(1800 if kind == "scan" else 86400, self.stop_process, [process])
                timer.daemon = True
                timer.start()
                try:
                    for line in process.stdout:
                        try:
                            event = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        last_activity[0] = time.monotonic()
                        self.event(kind, key, event, run)
                    code = process.wait()
                finally:
                    timer.cancel()
                with self.lock:
                    if record["status"] not in {"cancelled", "paused"} and not self.closed and (not run or self.runs.get(key) == run):
                        if kind == "scan":
                            if record.get("error") or code != 0:
                                record["status"] = "partial" if record["items"] else "failed"
                                record["error"] = record.get("error") or "Pemindaian terhenti. Periksa koneksi dan coba lagi."
                            elif record["items"]:
                                record["status"] = "completed"
                            else:
                                record["status"] = "failed"
                                record["error"] = ("Tidak ada video dengan tanggal unggahan yang cocok. Coba rentang lain; tanggal yang tidak tersedia tidak dimasukkan ke filter."
                                                   if record.get("date_from") or record.get("date_to") else "Tidak ada video yang ditemukan. Coba sesi login atau tautan video langsung.")
                        else:
                            for item in record["items"]:
                                if item["status"] not in {"completed", "failed"}:
                                    item["status"] = "failed"
                                    item["error"] = record.get("error") or "Proses unduhan terhenti. Gunakan Coba lagi untuk melanjutkan."
                            completed = sum(i["status"] == "completed" for i in record["items"])
                            record["status"] = "completed" if completed == len(record["items"]) else "partial" if completed else "failed"
                        self.persist(kind, record)
            except Exception:
                with self.lock:
                    if record["status"] not in {"cancelled", "paused"} and not self.closed and (not run or self.runs.get(key) == run):
                        record["status"] = "failed"
                        record["error"] = "Mesin unduhan gagal dimulai. Periksa instalasi dependensi di README."
                        self.persist(kind, record)
            finally:
                finished.set()
                if process:
                    if process.poll() is None:
                        self.stop_process(process)
                    process.wait()
                    if process.stdout:
                        process.stdout.close()
                with self.lock:
                    if self.processes.get(key) is process:
                        self.processes.pop(key, None)
                    if slot_acquired:
                        self.active_downloads = max(0, self.active_downloads - 1)
                        self.download_condition.notify_all()

    def watch_scan(self, key, process, last_activity, finished):
        while not finished.wait(min(5, SCAN_IDLE_TIMEOUT)):
            with self.lock:
                record = self.scans.get(key)
                if self.closed or not record or record["status"] in TERMINAL or process.poll() is not None:
                    return
                if time.monotonic() - last_activity[0] >= SCAN_IDLE_TIMEOUT:
                    record["error"] = "YouTube tidak merespons selama 2 menit. Periksa koneksi, lalu pindai ulang. Jika YouTube meminta login, pilih sesi browser di Pengaturan."
                    self.persist("scan", record)
                    self.stop_process(process)
                    return

    def event(self, kind, key, event, run=None):
        with self.lock:
            record = (self.scans if kind == "scan" else self.jobs)[key]
            if record["status"] in {"cancelled", "paused"} or (run and self.runs.get(key) != run):
                return
            name = event.get("event")
            if kind == "scan":
                if name == "item":
                    item = event["item"]
                    if not any(i["id"] == item["id"] for i in record["items"]):
                        record["items"].append(item)
                elif name == "item_update":
                    item = next((i for i in record["items"] if i["id"] == event.get("item_id")), None)
                    value = event.get("upload_date")
                    if item and isinstance(value, str):
                        try:
                            item["upload_date"] = date_filters({"date_from": value})["date_from"] or None
                        except ValueError:
                            pass
                elif name == "scan_progress":
                    if event.get("phase") in {"opening", "listing", "filtering", "dates"}:
                        record["phase"] = event["phase"]
                        record["message"] = str(event.get("message") or "Sedang memindai…")[:300]
                        for field in ("checked", "matched", "total"):
                            value = event.get(field)
                            record[field] = min(1000000, max(0, value)) if type(value) is int else None
                elif name == "meta":
                    record["title"] = str(event.get("title") or record["platform"])[:300]
                    if event.get("youtube_network") in {"ipv4", "auto"}:
                        record["youtube_network"] = event["youtube_network"]
                elif name == "warning":
                    record["warning"] = event.get("message")
                elif name == "done":
                    record["limited"] = bool(event.get("limited"))
                    record["phase"] = "done"
            else:
                item = next((i for i in record["items"] if i["id"] == event.get("item_id")), None)
                if item:
                    if name == "start":
                        item.update(status="downloading", speed=0, progress=0)
                    elif name == "progress":
                        item.update(progress=event.get("progress", 0), speed=event.get("speed", 0),
                                    eta=event.get("eta"), status=event.get("stage", "downloading"))
                    elif name == "file":
                        files = []
                        for path in event.get("files", []):
                            candidate = (self.download_dir / path.replace("\\", "/")).resolve()
                            if candidate.is_relative_to(self.download_dir) and candidate.is_file():
                                files.append(candidate.relative_to(self.download_dir).as_posix())
                        item.update(status="completed" if files else "failed", progress=100 if files else 0,
                                    speed=0, eta=None, files=files, skipped=bool(event.get("skipped")))
                        if not files:
                            item["error"] = "File hasil unduhan tidak ditemukan."
                    elif name == "item_error":
                        item.update(status="failed", error=event.get("message"), speed=0, eta=None)
            if name == "error":
                record["error"] = event.get("message", "Proses gagal.")
            now = time.monotonic()
            if name in {"item", "item_update", "file"}:
                self.collection.invalidate()
            if name == "progress":
                self.notify_state()
            # Persist growing scans periodically instead of rewriting a huge list for every item.
            if name not in {"progress", "item", "item_update", "scan_progress"} or (name in {"item", "item_update", "scan_progress"} and now - self.last_persist.get(key, 0) > 1):
                self.persist(kind, record)
                self.last_persist[key] = now
            elif name in {"item", "item_update", "scan_progress"}:
                self.notify_state()

    def close(self):
        with self.lock:
            self.closed = True
            for record in self.jobs.values():
                if record["status"] not in TERMINAL:
                    record["status"] = "paused"
                    for item in record["items"]:
                        if item["status"] != "completed":
                            item.update(status="paused", speed=0, eta=None)
                    self.persist("job", record)
            for process in self.processes.values():
                self.stop_process(process)
            if self.engine_process is not None:
                self.stop_process(self.engine_process)
            self.download_condition.notify_all()
            self.state_condition.notify_all()
        if hasattr(self, "playback"):
            self.playback.close()
        if hasattr(self, "localplayback"):
            self.localplayback.close()
        self.collection.close()
        if hasattr(self, "backups"):
            self.backups.close()
        self.scanners.shutdown(wait=False, cancel_futures=True)
        self.downloader.shutdown(wait=False, cancel_futures=True)


def create_app(data_dir=None, download_dir=None, manager=None):
    app = Flask(__name__, static_folder=str(BASE / "static"), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    manager = manager or Manager(data_dir or BASE / ".local", download_dir or BASE / "downloads")
    app.extensions["manager"] = manager
    if not hasattr(manager, "playback"):
        manager.playback = Playback(manager)
    if not hasattr(manager, "localplayback"):
        manager.localplayback = LocalPlayback(manager)
    if not hasattr(manager, "backups"):
        manager.backups = Backups(manager)
    token = secrets.token_urlsafe(32)

    @app.before_request
    def local_only():
        if (urlparse("//" + request.host).hostname or "").lower() not in app.config.get("ALLOWED_HOSTS", {"127.0.0.1", "localhost"}):
            return jsonify(error="Aplikasi ini hanya menerima akses lokal."), 403
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if not secrets.compare_digest(request.headers.get("X-App-Token", ""), token):
                return jsonify(error="Sesi aplikasi tidak valid. Muat ulang halaman."), 403
            origin = request.headers.get("Origin")
            if origin and urlparse(origin).netloc != request.host:
                return jsonify(error="Asal permintaan tidak diizinkan."), 403

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' https: data:; media-src 'self'; frame-src https://www.youtube-nocookie.com; style-src 'self'; script-src 'self' https://www.youtube.com; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api") else "no-cache"
        return response

    @app.errorhandler(ValueError)
    def value_error(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error="Permintaan tidak valid atau data terlalu besar." if error.code in {400, 413, 415} else "Halaman atau file tidak ditemukan."), error.code

    @app.get("/")
    def index():
        return send_from_directory(BASE / "static", "index.html")

    @app.get("/api/health")
    def health():
        return jsonify(app="ambil", status="ready", local_playback=True)

    def setup_state():
        try:
            status = json.loads((manager.data_dir / "setup-status.json").read_text())
            if not isinstance(status, dict):
                return {}
            if status.get("status") in {"pending", "installing"} and time.time() - float(status.get("updated", 0)) > 300:
                return {"status": "failed", "message": "Pemasangan mesin terhenti. Tutup dan buka kembali Ambil dari Terminal."}
            return {"status": status.get("status"), "message": str(status.get("message", ""))[:500]}
        except (OSError, ValueError, TypeError):
            return {}

    def engine_available():
        if setup_state().get("status") in {"pending", "installing"}:
            raise ValueError("Mesin unduhan sedang dipasang. Tunggu hingga pemasangan selesai sebelum memindai atau mengunduh.")

    engine_cache = {"data": None, "at": 0.0}
    engine_cache_lock = threading.Lock()
    can_update_engine = not (BASE / "bundle.json").is_file()

    def invalidate_engine_cache():
        with engine_cache_lock:
            engine_cache["data"] = None
            engine_cache["at"] = 0.0

    def cached_engine_info():
        now = time.monotonic()
        with engine_cache_lock:
            if engine_cache["data"] is not None and now - engine_cache["at"] < 30:
                return dict(engine_cache["data"])
        versions = {}
        for package in ("yt-dlp", "instaloader"):
            try:
                versions[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                versions[package] = None
        info = {
            "versions": versions,
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "javascript": bool(shutil.which("deno") or shutil.which("node")),
            "can_update": can_update_engine,
        }
        with engine_cache_lock:
            engine_cache["data"] = info
            engine_cache["at"] = now
        return dict(info)

    def write_setup_status(status, message):
        path = manager.data_dir / "setup-status.json"
        temporary = path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"status": status, "message": message, "updated": time.time()}, handle)
        temporary.replace(path)

    @app.get("/api/state")
    def state():
        info = cached_engine_info()
        info["setup"] = setup_state()
        compact = request.args.get("compact") == "1"
        scan_id = request.args.get("scan_id")
        return jsonify(**manager.state(compact=compact, scan_id=scan_id), token=token, engine=info)

    @app.get("/api/events")
    def events():
        def stream():
            deadline = time.monotonic() + 55
            with manager.lock:
                seen = manager.state_version
            yield f"data: {json.dumps({'version': seen})}\n\n"
            while not manager.closed and time.monotonic() < deadline:
                with manager.lock:
                    if manager.state_version == seen:
                        manager.state_condition.wait(timeout=15)
                    current = manager.state_version
                if manager.closed:
                    break
                if current != seen:
                    seen = current
                    yield f"data: {json.dumps({'version': seen})}\n\n"
                else:
                    yield ": ping\n\n"
        return Response(stream_with_context(stream()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/scans/<key>")
    def get_scan(key):
        with manager.lock:
            scan = manager.scans.get(key)
            if not scan:
                raise ValueError("Pemindaian tidak ditemukan.")
            return jsonify(manager.public(scan))

    @app.post("/api/scans/batch")
    def add_batch_scan():
        engine_available()
        return jsonify(manager.add_batch_scan(body())), 201

    @app.post("/api/engine/update")
    def update_engine():
        if not can_update_engine:
            raise ValueError("Paket offline tidak memperbarui mesin dari internet. Buat paket baru pada komputer online.")
        if setup_state().get("status") in {"pending", "installing"}:
            raise ValueError("Pembaruan atau pemasangan mesin sudah berjalan.")
        with manager.lock:
            if any(s["status"] not in TERMINAL for s in manager.scans.values()) or any(
                j["status"] not in TERMINAL | {"paused"} for j in manager.jobs.values()
            ):
                raise ValueError("Hentikan atau jeda pemindaian dan unduhan yang aktif sebelum memperbarui mesin.")
            if manager.engine_process and manager.engine_process.poll() is None:
                raise ValueError("Pembaruan mesin sedang berjalan.")
            req_file = BASE / "requirements-engines.txt"
            if not req_file.is_file():
                raise ValueError("Daftar dependensi mesin tidak ditemukan.")
            write_setup_status("installing", "Memperbarui mesin unduhan (yt-dlp & Instaloader)…")
            log_path = manager.data_dir / "setup.log"
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as log_handle:
                    process = subprocess.Popen(
                        [sys.executable, "-m", "pip", "install", "--upgrade",
                         "--disable-pip-version-check", "--retries", "1", "--timeout", "30",
                         "-r", str(req_file)],
                        cwd=BASE, stdout=log_handle, stderr=subprocess.STDOUT,
                        start_new_session=os.name == "posix",
                    )
                manager.engine_process = process
            except OSError:
                write_setup_status("failed", "Pembaruan mesin gagal dimulai. Periksa instalasi Python.")
                raise ValueError("Pembaruan mesin gagal dimulai.")

        def watch_update():
            try:
                while True:
                    try:
                        code = process.wait(timeout=15)
                        break
                    except subprocess.TimeoutExpired:
                        write_setup_status("installing", "Masih memperbarui mesin unduhan… Tunggu beberapa saat.")
                if code == 0:
                    stamp = BASE / ".venv" / ".ambil-engines"
                    if stamp.parent.is_dir():
                        try:
                            stamp.write_text(hashlib.sha256((BASE / "requirements-engines.txt").read_bytes()).hexdigest())
                        except OSError:
                            pass
                    invalidate_engine_cache()
                    write_setup_status("ready", "Mesin unduhan berhasil diperbarui.")
                    manager.notify_state()
                else:
                    write_setup_status("failed", "Pembaruan mesin belum berhasil. Periksa koneksi internet dan lihat .local/setup.log.")
                    manager.notify_state()
            finally:
                with manager.lock:
                    if manager.engine_process is process:
                        manager.engine_process = None

        threading.Thread(target=watch_update, daemon=True, name="engine-updater").start()
        return jsonify(status="installing", message="Memperbarui mesin unduhan…"), 202

    @app.get("/api/library")
    def library():
        return jsonify(manager.collection.library(request.args))

    @app.get("/api/library/thumbnails/<key>")
    def thumbnail(key):
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Gambar tidak ditemukan.")
        return send_from_directory(manager.collection.thumbnails, key + ".jpg", conditional=True)

    @app.post("/api/watch")
    def watch():
        payload = body()
        result = manager.collection.watch(payload, save="position" in payload or payload.get("reset") is True)
        manager.localplayback.heartbeat_item(payload.get("item_id"), payload.get("index", 0))
        return jsonify(result)

    @app.post("/api/preferences")
    def preferences():
        payload = body()
        previous_rate = manager.collection.preferences["download_rate_mib"]
        result = manager.collection.save_preferences(payload)
        if result["download_rate_mib"] != previous_rate:
            with manager.lock:
                for key in [k for k, j in manager.jobs.items() if j["status"] in {"queued", "downloading"}]:
                    manager.pause(key)
                    manager.resume(key)
        if "cache_limit_mib" in payload:
            manager.localplayback.prune()
        if "max_concurrent_downloads" in payload:
            with manager.download_condition:
                manager.download_condition.notify_all()
        return jsonify(result)

    @app.post("/api/favorites")
    def favorite():
        return jsonify(manager.collection.favorite(body())), 201

    @app.post("/api/favorites/<key>/delete")
    def delete_favorite(key):
        manager.collection.delete_favorite(key)
        return jsonify(ok=True)

    @app.post("/api/favorites/<key>/scan")
    def scan_favorite(key):
        engine_available()
        favorite = next((r for r in manager.collection.rows("favorites") if r["id"] == key), None)
        if not favorite:
            raise ValueError("Sumber favorit tidak ditemukan.")
        return jsonify(manager.add_scan({**body(), "url": favorite["url"]})), 201

    @app.get("/api/storage")
    def storage():
        return jsonify(manager.collection.storage())

    @app.post("/api/storage/clear-cache")
    def clear_cache():
        result = manager.localplayback.prune(clear=True)
        return jsonify(**result, thumbnails=manager.collection.clear_thumbnails())

    @app.post("/api/library/delete")
    def delete_videos():
        result = manager.collection.delete_videos(body().get("entries"))
        manager.notify_state()
        return jsonify(result)

    @app.post("/api/library/meta")
    def save_library_meta():
        payload = body()
        result = manager.collection.save_meta(payload.get("item_id"), payload)
        manager.notify_state()
        return jsonify(result)

    @app.post("/api/backups")
    def backup():
        return jsonify(manager.backups.start(body().get("include_videos", False))), 201

    @app.get("/api/backups")
    def backup_list():
        return jsonify(items=manager.backups.all())

    @app.post("/api/backups/import")
    def upload_backup():
        request.max_content_length = MAX_BYTES
        return jsonify(manager.backups.upload(request.stream, request.content_length)), 201

    @app.get("/api/backups/<key>")
    def backup_state(key):
        return jsonify(manager.backups.get(key))

    @app.get("/api/backups/<key>/download")
    def download_backup(key):
        record = manager.backups.get(key)
        if record["kind"] != "export" or record["status"] != "ready":
            raise ValueError("Backup belum siap disimpan.")
        return send_file(manager.backups.records[key]["path"], as_attachment=True, download_name=f"ambil-backup-{key[:8]}.zip", conditional=True)

    @app.post("/api/backups/<key>/cancel")
    def cancel_backup(key):
        manager.backups.cancel(key)
        return jsonify(ok=True)

    @app.post("/api/backups/<key>/apply")
    def apply_backup(key):
        value = body().get("restore_preferences", False)
        if type(value) is not bool:
            raise ValueError("Pilihan impor tidak valid.")
        return jsonify(manager.backups.apply(key, value))

    @app.post("/api/scans")
    def add_scan():
        engine_available()
        return jsonify(manager.add_scan(body())), 201

    @app.post("/api/playlists")
    def create_playlist():
        return jsonify(manager.playlists.change(None, body())), 201

    @app.post("/api/playlists/<key>/edit")
    def edit_playlist(key):
        return jsonify(manager.playlists.change(key, body()))

    @app.post("/api/playlists/<key>/order")
    def order_playlist(key):
        return jsonify(manager.playlists.order(key, body().get("ids")))

    @app.post("/api/playlists/<key>/delete")
    def delete_playlist(key):
        manager.playlists.remove(key)
        return jsonify(ok=True)

    @app.post("/api/playlists/<key>/items/<entry_id>/remove")
    def remove_playlist_item(key, entry_id):
        return jsonify(manager.playlists.remove(key, entry_id))

    @app.post("/api/scans/<key>/cancel")
    def cancel_scan(key):
        return jsonify(manager.cancel("scan", key))

    @app.post("/api/jobs")
    def add_job():
        engine_available()
        return jsonify(manager.add_job(body())), 201

    @app.post("/api/jobs/<key>/cancel")
    def cancel_job(key):
        return jsonify(manager.cancel("job", key))

    @app.post("/api/jobs/<key>/pause")
    def pause_job(key):
        return jsonify(manager.pause(key))

    @app.post("/api/jobs/<key>/resume")
    def resume_job(key):
        engine_available()
        return jsonify(manager.resume(key))

    @app.post("/api/jobs/<key>/retry")
    def retry_job(key):
        engine_available()
        return jsonify(manager.retry(key, body())), 201

    @app.post("/api/jobs/<key>/delete")
    def delete_job(key):
        result = manager.delete_job(key)
        manager.notify_state()
        return jsonify(result)

    @app.post("/api/history/clear-failed")
    def clear_failed_history():
        result = manager.clear_failed_history()
        manager.notify_state()
        return jsonify(result)

    def find_subtitles(media_path):
        folder = media_path.parent
        if folder == manager.download_dir:
            return []
        subs = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {".vtt", ".srt"})
        return subs

    def srt_to_vtt(text):
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
        converted = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", normalized)
        return "WEBVTT\n\n" + converted

    @app.get("/api/jobs/<key>/items/<item_id>/subtitles/<int:index>")
    def list_subtitles(key, item_id, index):
        path = item_media(manager, key, item_id, index)
        subs = find_subtitles(path)
        items = []
        for idx, sub in enumerate(subs):
            parts = sub.stem.split(".")
            lang = parts[-1] if len(parts) > 1 and 2 <= len(parts[-1]) <= 10 else "sub"
            items.append({"index": idx, "label": sub.name, "lang": lang,
                          "url": f"/api/jobs/{key}/items/{item_id}/subtitles/{index}/{idx}"})
        return jsonify(items=items)

    @app.get("/api/jobs/<key>/items/<item_id>/subtitles/<int:index>/<int:sub_index>")
    def serve_subtitle(key, item_id, index, sub_index):
        path = item_media(manager, key, item_id, index)
        subs = find_subtitles(path)
        if not 0 <= sub_index < len(subs):
            raise ValueError("Subtitle tidak ditemukan.")
        sub = subs[sub_index]
        raw = sub.read_text(encoding="utf-8", errors="replace")
        content = raw if sub.suffix.lower() == ".vtt" else srt_to_vtt(raw)
        return Response(content, mimetype="text/vtt; charset=utf-8")

    @app.post("/api/jobs/<key>/items/<item_id>/reveal")
    def reveal_item(key, item_id):
        payload = body()
        index = payload.get("index", 0)
        if type(index) is not int or index < 0:
            raise ValueError("Indeks file tidak valid.")
        path = item_media(manager, key, item_id, index)
        if sys.platform == "darwin":
            command = ["open", "-R", str(path)]
        elif sys.platform == "win32":
            command = ["explorer", "/select," + str(path)]
        else:
            command = ["xdg-open", str(path.parent)]
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            raise ValueError("Tidak dapat membuka file di pengelola file OS.")
        return jsonify(ok=True, path=str(path))

    @app.post("/api/jobs/<key>/items/<item_id>/clip")
    def export_clip(key, item_id):
        payload = body()
        index = payload.get("index", 0)
        mode = payload.get("mode", "clip")
        if type(index) is not int or index < 0 or mode not in {"clip", "audio"}:
            raise ValueError("Pilihan ekspor klip tidak valid.")
        source = item_media(manager, key, item_id, index)
        executable = shutil.which("ffmpeg")
        if not executable:
            raise ValueError("FFmpeg diperlukan untuk memotong klip atau mengekstrak audio.")
        try:
            raw_start = payload.get("start", 0)
            if isinstance(raw_start, bool):
                raise ValueError()
            start = float(raw_start or 0)
        except (TypeError, ValueError):
            raise ValueError("Waktu mulai tidak valid.")
        import math
        if not math.isfinite(start) or start < 0:
            raise ValueError("Waktu mulai tidak valid.")
        end = payload.get("end")
        if mode == "clip":
            if end is None or isinstance(end, bool) or not isinstance(end, (int, float)) or not math.isfinite(end) or end <= start or end - start > 7200:
                raise ValueError("Waktu selesai harus lebih besar dari waktu mulai (maksimal 2 jam).")
        clips_dir = manager.download_dir / "Clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        safe_stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", source.stem)[:60].strip(" .") or "clip"
        ext = "mp3" if mode == "audio" else "mp4"
        tag = f"{int(start)}-{int(end)}" if mode == "clip" else "audio"
        filename = f"{safe_stem}-{tag}-{uid()[:6]}.{ext}"
        target = clips_dir / filename
        temporary = clips_dir / (filename + ".part." + ext)
        threads = str(manager.collection.preferences.get("conversion_threads", 2))
        if mode == "audio":
            command = [executable, "-v", "error", "-nostdin", "-y", "-i", str(source),
                       "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(temporary)]
        else:
            command = [executable, "-v", "error", "-nostdin", "-y", "-ss", f"{start:.3f}",
                       "-to", f"{float(end):.3f}", "-i", str(source),
                       "-c:v", "libx264", "-threads", threads, "-preset", "veryfast", "-crf", "21",
                       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(temporary)]
        acquired = manager.media_slots.acquire(timeout=30)
        if not acquired:
            raise ValueError("Proses media lain sedang berjalan. Coba lagi sebentar.")
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=600)
            if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
                raise ValueError("Gagal membuat klip/audio. Periksa rentang waktu dan format video.")
            temporary.replace(target)
        except subprocess.TimeoutExpired:
            raise ValueError("Proses ekspor klip terlalu lama dan dihentikan.")
        finally:
            temporary.unlink(missing_ok=True)
            manager.media_slots.release()
        return jsonify(filename=filename, url=f"/api/clips/{filename}",
                       relative=target.relative_to(manager.download_dir).as_posix(),
                       bytes=target.stat().st_size), 201

    @app.get("/api/clips/<name>")
    def download_clip(name):
        if Path(name).name != name or not re.fullmatch(r"[A-Za-z0-9._ -]+\.(?:mp4|mp3)", name):
            raise ValueError("File klip tidak ditemukan.")
        path = (manager.download_dir / "Clips" / name).resolve()
        if not path.is_relative_to(manager.download_dir / "Clips") or not path.is_file():
            raise ValueError("File klip tidak ditemukan.")
        return send_file(path, as_attachment=True, download_name=path.name, conditional=True)

    @app.post("/api/previews")
    def create_preview():
        engine_available()
        return jsonify(manager.playback.start(body())), 201

    @app.get("/api/previews/<key>")
    def preview_state(key):
        return jsonify(manager.playback.get(key))

    @app.post("/api/previews/<key>/cancel")
    def cancel_preview(key):
        manager.playback.cancel(key)
        return jsonify(ok=True)

    @app.get("/api/previews/<key>/stream")
    def stream_preview(key):
        return manager.playback.stream(key, request.headers.get("Range"), head=request.method == "HEAD")

    @app.post("/api/cookies")
    def cookies():
        from http.cookiejar import MozillaCookieJar, LoadError
        content = body().get("content")
        if not isinstance(content, str) or not content.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File")):
            raise ValueError("Gunakan file cookies.txt berformat Netscape; file JSON tidak didukung.")
        folder = manager.data_dir / "cookies"
        folder.mkdir(mode=0o700, exist_ok=True)
        key = uid()
        path = folder / (key + ".txt")
        try:
            path.touch(mode=0o600)
            path.write_text(content, encoding="utf-8")
            jar = MozillaCookieJar(str(path))
            jar.load(ignore_discard=True, ignore_expires=True)
            if not len(jar):
                raise ValueError("File cookies kosong.")
        except (LoadError, ValueError, OSError):
            path.unlink(missing_ok=True)
            raise ValueError("File cookies kosong atau format Netscape tidak valid.")
        return jsonify(cookie_id=key, name="cookies.txt"), 201

    def files_for(key):
        with manager.lock:
            job = manager.jobs.get(key)
            if not job:
                raise ValueError("Unduhan tidak ditemukan.")
            files = []
            for item in job["items"]:
                for name in item.get("files", []):
                    path = (manager.download_dir / name.replace("\\", "/")).resolve()
                    if path.is_relative_to(manager.download_dir) and path.is_file():
                        files.append(path)
            return list(dict.fromkeys(files))

    @app.get("/api/jobs/<key>/zip")
    def archive(key):
        files = files_for(key)
        if not files:
            raise ValueError("Belum ada file selesai untuk disimpan.")
        # Spool large ZIP files to disk, never load a whole playlist into RAM.
        stream = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b", dir=manager.data_dir)
        try:
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle:
                for file in files:
                    bundle.write(file, str(file.relative_to(manager.download_dir)))
            stream.seek(0)
            response = send_file(stream, mimetype="application/zip", as_attachment=True,
                                 download_name=f"ambil-{key}.zip", conditional=False)
            response.call_on_close(stream.close)
            return response
        except Exception:
            stream.close()
            raise

    @app.get("/api/jobs/<key>/files/<int:index>")
    def file(key, index):
        files = files_for(key)
        if index >= len(files):
            raise ValueError("File tidak ditemukan.")
        return send_file(files[index], as_attachment=True, download_name=files[index].name, conditional=True)

    @app.get("/api/jobs/<key>/items/<item_id>/media/<int:index>")
    def play_file(key, item_id, index):
        path = item_media(manager, key, item_id, index)
        mime = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mp3": "audio/mpeg",
                ".m4a": "audio/mp4", ".opus": "audio/ogg", ".ogg": "audio/ogg"}.get(path.suffix.lower())
        return send_file(path, mimetype=mime, as_attachment=request.args.get("download") == "1", download_name=path.name, conditional=True)

    @app.post("/api/jobs/<key>/items/<item_id>/playback")
    def prepare_local_player(key, item_id):
        payload = body()
        index = payload.get("index", 0)
        if not isinstance(index, int) or index < 0 or not all(isinstance(payload.get(name, False), bool) for name in ("force", "direct")):
            raise ValueError("Pilihan file pemutar tidak valid.")
        if type(payload.get("background", False)) is not bool:
            raise ValueError("Pilihan penyiapan tidak valid.")
        return jsonify(manager.localplayback.prepare(key, item_id, index, payload.get("force", False), payload.get("direct", False), payload.get("background", False)))

    @app.get("/api/local-playback/<key>")
    def local_player_state(key):
        return jsonify(manager.localplayback.get(key))

    @app.post("/api/local-playback/<key>/cancel")
    def cancel_local_player(key):
        manager.localplayback.cancel(key)
        return jsonify(ok=True)

    @app.get("/api/local-playback/<key>/stream")
    def stream_local_player(key):
        return send_file(manager.localplayback.media(key), mimetype="video/mp4", conditional=True)

    @app.post("/api/folder")
    def reveal():
        if sys.platform == "darwin":
            command = ["open", str(manager.download_dir)]
        elif sys.platform == "win32":
            command = ["explorer", str(manager.download_dir)]
        else:
            command = ["xdg-open", str(manager.download_dir)]
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            raise ValueError("Folder tidak dapat dibuka otomatis. Buka lokasi unduhan yang ditampilkan di aplikasi.")
        return jsonify(ok=True)

    if manager.collection.preferences["auto_resume"]:
        try:
            engine_available()
            for key, job in list(manager.jobs.items()):
                if job["status"] == "paused":
                    manager.resume(key)
        except ValueError:
            pass
    return app


def body():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Data permintaan harus berupa objek JSON.")
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ambil — pengunduh video lokal")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=BASE / ".local")
    parser.add_argument("--download-dir", type=Path, default=BASE / "downloads")
    parser.add_argument("--dev-server", action="store_true", help="Gunakan server bawaan Flask")
    args = parser.parse_args()
    print(f"\n  Menjalankan Ambil di http://127.0.0.1:{args.port}\n  Hasil: {args.download_dir.resolve()}\n", flush=True)
    started = False
    if not args.dev_server:
        if sys.platform == "win32":
            try:
                from waitress import create_server
                app = create_app(args.data_dir, args.download_dir)
                atexit.register(app.extensions["manager"].close)
                server = create_server(app, host="127.0.0.1", port=args.port, threads=8, max_request_body_size=MAX_BYTES)
                started = True
                try:
                    server.run()
                finally:
                    server.close()
                    app.extensions["manager"].close()
            except ModuleNotFoundError:
                pass
        else:
            try:
                from gunicorn.app.base import BaseApplication

                def close_worker(server, worker):
                    wsgi_app = getattr(worker, "wsgi", None)
                    if wsgi_app is not None:
                        wsgi_app.extensions["manager"].close()

                class LocalApplication(BaseApplication):
                    def load_config(self):
                        for key, value in {
                            "bind": f"127.0.0.1:{args.port}", "workers": 1, "threads": 8,
                            "worker_class": "gthread", "timeout": 120, "graceful_timeout": 15,
                            "accesslog": None, "errorlog": "-", "preload_app": False,
                            "worker_exit": close_worker,
                        }.items():
                            self.cfg.set(key, value)

                    def load(self):
                        return create_app(args.data_dir, args.download_dir)

                started = True
                LocalApplication().run()
            except ModuleNotFoundError:
                pass
    if not started:
        app = create_app(args.data_dir, args.download_dir)
        atexit.register(app.extensions["manager"].close)

        def shutdown(signum, frame):
            # Stop subprocesses before Python waits for ThreadPoolExecutor threads.
            app.extensions["manager"].close()
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)
        app.run(host="127.0.0.1", port=args.port, threaded=True, debug=False, use_reloader=False)

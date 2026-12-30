"""Collection, viewing progress, preferences and offline thumbnails."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid

from media import AUDIO_EXTENSIONS, MEDIA_EXTENSIONS, source_url, date_filters
from playback import item_media

DEFAULTS = {"download_rate_mib": 0, "auto_resume": False, "preload_next": True,
            "cache_limit_mib": 2048, "conversion_threads": 2, "max_concurrent_downloads": 1,
            "folder_by_account": False, "theme": "system",
            "player_rate": 1, "player_volume": 1}


def finite(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} harus antara {minimum} dan {maximum}.")
    return value


class Collection:
    def __init__(self, manager):
        self.manager = manager
        self.thumbnails = manager.data_dir / "thumbnails"
        self.thumbnails.mkdir(mode=0o700, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="thumbnail")
        self.pending = set()
        self.processes = {}
        self.closed = False
        self.epoch = 0
        self.revision = 0
        self.cached_index = None
        self.index_time = 0
        self.lock = threading.RLock()
        with sqlite3.connect(manager.db_path, timeout=15) as db:
            db.execute("CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS watch_progress (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS favorites (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS video_meta (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            row = db.execute("SELECT data FROM preferences WHERE key='app'").fetchone()
        self.preferences = {**DEFAULTS, **(json.loads(row[0]) if row else {})}

    def invalidate(self):
        with self.lock:
            self.cached_index = None
            self.revision += 1

    def save_preferences(self, payload):
        with self.lock:
            values = dict(self.preferences)
            if set(payload) - set(DEFAULTS):
                raise ValueError("Pengaturan tidak dikenal.")
            for key, value in payload.items():
                if key in {"auto_resume", "preload_next", "folder_by_account"}:
                    if type(value) is not bool:
                        raise ValueError("Pilihan pengaturan tidak valid.")
                elif key == "theme":
                    if value not in {"system", "light", "dark"}:
                        raise ValueError("Pilihan tema tidak valid.")
                else:
                    low, high = {"download_rate_mib": (0, 1024), "cache_limit_mib": (128, 102400),
                                 "conversion_threads": (1, 2), "max_concurrent_downloads": (1, 3),
                                 "player_rate": (.5, 2), "player_volume": (0, 1)}[key]
                    finite(value, key, low, high)
                    if key == "conversion_threads" and type(value) is not int:
                        raise ValueError("Batas CPU harus 1 atau 2 thread.")
                    if key == "max_concurrent_downloads" and type(value) is not int:
                        raise ValueError("Unduhan bersamaan harus 1 sampai 3.")
                values[key] = value
            with sqlite3.connect(self.manager.db_path, timeout=15) as db:
                db.execute("INSERT OR REPLACE INTO preferences VALUES ('app',?)", (json.dumps(values),))
            self.preferences = values
            return dict(values)

    def rows(self, table):
        if table not in {"watch_progress", "favorites", "video_meta"}:
            raise ValueError("Data tidak valid.")
        with sqlite3.connect(self.manager.db_path, timeout=15) as db:
            return [json.loads(row[0]) for row in db.execute(f"SELECT data FROM {table}")]

    def meta_summary(self):
        return {row["id"]: {"starred": bool(row.get("starred")), "tags": list(row.get("tags", [])), "note": str(row.get("note", ""))}
                for row in self.rows("video_meta")}

    def save_meta(self, item_id, payload):
        if not isinstance(item_id, str) or not 1 <= len(item_id) <= 160:
            raise ValueError("Identitas video tidak valid.")
        with self.lock, sqlite3.connect(self.manager.db_path, timeout=15) as db:
            row = db.execute("SELECT data FROM video_meta WHERE id=?", (item_id,)).fetchone()
            record = json.loads(row[0]) if row else {"id": item_id, "starred": False, "tags": [], "note": ""}
            if "starred" in payload:
                if type(payload["starred"]) is not bool:
                    raise ValueError("Status bintang tidak valid.")
                record["starred"] = payload["starred"]
            if "tags" in payload:
                raw_tags = payload["tags"]
                if not isinstance(raw_tags, list) or len(raw_tags) > 20:
                    raise ValueError("Maksimal 20 tag per video.")
                cleaned = []
                for tag in raw_tags:
                    if not isinstance(tag, str):
                        raise ValueError("Tag harus berupa teks.")
                    value = " ".join(tag.strip().split())
                    if not value:
                        continue
                    if len(value) > 40:
                        raise ValueError("Panjang setiap tag maksimal 40 karakter.")
                    if value.casefold() not in {t.casefold() for t in cleaned}:
                        cleaned.append(value)
                record["tags"] = cleaned
            if "note" in payload:
                if not isinstance(payload["note"], str) or len(payload["note"]) > 1000:
                    raise ValueError("Catatan maksimal 1.000 karakter.")
                record["note"] = payload["note"].strip()
            record["updated"] = time.time()
            db.execute("INSERT OR REPLACE INTO video_meta VALUES (?,?)", (item_id, json.dumps(record, ensure_ascii=False)))
            self.revision += 1
            return record

    def reference(self, payload):
        kind = payload.get("kind")
        if kind not in {"local", "source"}:
            raise ValueError("Jenis video tidak valid.")
        field = "job_id" if kind == "local" else "scan_id"
        key, item_id = payload.get(field), payload.get("item_id")
        if not isinstance(key, str) or not isinstance(item_id, str):
            raise ValueError("Video tidak ditemukan.")
        with self.manager.lock:
            parent = (self.manager.jobs if kind == "local" else self.manager.scans).get(key)
            item = next((i for i in parent.get("items", []) if i["id"] == item_id), None) if parent else None
            index = payload.get("index", 0)
            if not item or type(index) is not int or index < 0 or (kind == "local" and index >= len(item.get("files", []))):
                raise ValueError("Video tidak ditemukan.")
            ref = {"kind": kind, field: key, "item_id": item_id, "index": index}
            return item, ref, f"{item_id}:{index}"

    def watch(self, payload, save=False):
        item, ref, key = self.reference(payload)
        with self.lock, sqlite3.connect(self.manager.db_path, timeout=15) as db:
            row = db.execute("SELECT data FROM watch_progress WHERE id=?", (key,)).fetchone()
            previous = json.loads(row[0]) if row else {"id": key, "position": 0, "duration": item.get("duration") or 0, "status": "unwatched"}
            if not save:
                return previous
            session, sequence = payload.get("session", ""), payload.get("sequence", 0)
            if not isinstance(session, str) or len(session) > 80 or type(sequence) is not int or sequence < 0:
                raise ValueError("Urutan progres pemutaran tidak valid.")
            if session and session == previous.get("session") and sequence <= previous.get("sequence", -1):
                return previous
            if payload.get("reset") is True:
                position, duration, status = 0, previous.get("duration", 0), "unwatched"
            else:
                position = finite(payload.get("position", 0), "Posisi", 0, 60 * 60 * 24 * 30)
                duration = finite(payload.get("duration", 0), "Durasi", 0, 60 * 60 * 24 * 30)
                if duration:
                    position = min(position, duration)
                completed = payload.get("completed", False)
                if type(completed) is not bool:
                    raise ValueError("Status tontonan tidak valid.")
                status = "completed" if completed or (duration > 0 and position / duration >= .95) else "in_progress" if position > 0 else "unwatched"
            record = {"id": key, "position": position, "duration": duration, "status": status, "updated": time.time(),
                      "session": session, "sequence": sequence, "ref": ref, "title": str(item.get("title", "Video"))[:300]}
            db.execute("INSERT OR REPLACE INTO watch_progress VALUES (?,?)", (key, json.dumps(record)))
            self.revision += 1
            return record

    def watch_summary(self):
        return {row["id"]: {key: row[key] for key in ("position", "duration", "status")} for row in self.rows("watch_progress")}

    def favorite(self, payload, key=None):
        url, platform = source_url(payload.get("url"))
        name = payload.get("name") or url
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 150:
            raise ValueError("Nama sumber favorit harus 1–150 karakter.")
        with self.lock:
            old = next((r for r in self.rows("favorites") if r["url"] == url), None)
            record = {"id": key or (old["id"] if old else uuid.uuid4().hex[:16]), "name": name.strip(), "url": url,
                      "platform": platform, "created": old.get("created", time.time()) if old else time.time()}
            with sqlite3.connect(self.manager.db_path, timeout=15) as db:
                db.execute("INSERT OR REPLACE INTO favorites VALUES (?,?)", (record["id"], json.dumps(record)))
            return record

    def delete_favorite(self, key):
        with sqlite3.connect(self.manager.db_path, timeout=15) as db:
            db.execute("DELETE FROM favorites WHERE id=?", (key,))

    def index(self):
        now = time.monotonic()
        with self.lock:
            if self.cached_index is not None and now - self.index_time < 5:
                return self.cached_index
        found = {}
        with self.manager.lock:
            for scan in sorted(self.manager.scans.values(), key=lambda r: r.get("created", 0)):
                for item in scan.get("items", []):
                    found[item["id"]] = {**deepcopy(item), "source_ref": {"kind": "source", "scan_id": scan["id"], "item_id": item["id"]},
                                          "files": [], "downloaded": False, "added": scan.get("created", 0)}
            paths = set()
            for job in sorted(self.manager.jobs.values(), key=lambda r: r.get("created", 0), reverse=True):
                for item in job.get("items", []):
                    record = found.setdefault(item["id"], {**deepcopy(item), "files": [], "downloaded": False, "added": job.get("created", 0)})
                    for index, name in enumerate(item.get("files", [])):
                        path = (self.manager.download_dir / name.replace("\\", "/")).resolve()
                        if not path.is_relative_to(self.manager.download_dir) or not path.is_file() or str(path) in paths:
                            continue
                        paths.add(str(path))
                        record["files"].append({"kind": "local", "job_id": job["id"], "item_id": item["id"], "index": index,
                                                "name": path.name, "relative": path.relative_to(self.manager.download_dir).as_posix(), "bytes": path.stat().st_size})
                        record["downloaded"] = True
                        record["added"] = max(record["added"], job.get("created", 0))
        result = list(found.values())
        with self.lock:
            self.cached_index, self.index_time = result, now
        return result

    def downloaded_ids(self):
        return {row["id"] for row in self.index() if row["downloaded"]}

    def thumbnail_key(self, path):
        info = path.stat()
        return hashlib.sha256(f"thumb-v1:{path.relative_to(self.manager.download_dir).as_posix()}:{info.st_size}:{info.st_mtime_ns}".encode()).hexdigest()

    def thumbnail(self, ref):
        path = item_media(self.manager, ref["job_id"], ref["item_id"], ref.get("index", 0))
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            return None
        key = self.thumbnail_key(path)
        target = self.thumbnails / (key + ".jpg")
        if target.is_file():
            return key
        with self.lock:
            if not self.closed and key not in self.pending and len(self.pending) < 8 and shutil.which("ffmpeg"):
                self.pending.add(key)
                self.pool.submit(self.make_thumbnail, key, path, self.epoch)
        return None

    def make_thumbnail(self, key, source, epoch):
        target = self.thumbnails / (key + ".jpg")
        temporary = self.thumbnails / (key + ".part.jpg")
        process = None
        acquired = False
        try:
            while not self.closed and epoch == self.epoch:
                acquired = self.manager.media_slots.acquire(timeout=.25)
                if acquired:
                    break
            if not acquired or self.closed or epoch != self.epoch:
                return
            process = subprocess.Popen([shutil.which("ffmpeg"), "-v", "error", "-nostdin", "-y", "-filter_threads", "1", "-threads", "1", "-ss", "0",
                "-i", str(source), "-frames:v", "1", "-an", "-vf", "scale=360:-2", "-threads", "1", str(temporary)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
            with self.lock:
                self.processes[key] = process
                if self.closed or epoch != self.epoch:
                    self.manager.stop_process(process)
            code = process.wait(timeout=120)
            with self.lock:
                if code == 0 and temporary.is_file() and temporary.stat().st_size and not self.closed and epoch == self.epoch:
                    if os.name == "posix":
                        temporary.chmod(0o600)
                    temporary.replace(target)
                    self.revision += 1
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            if process and process.poll() is None:
                self.manager.stop_process(process)
                process.wait()
            temporary.unlink(missing_ok=True)
            if acquired:
                self.manager.media_slots.release()
            with self.lock:
                self.pending.discard(key)
                self.processes.pop(key, None)

    def library(self, query):
        rows = self.index()
        watched = self.watch_summary()
        metas = self.meta_summary()
        text = str(query.get("q", "")).strip().casefold()
        platform, account, downloaded, status = (query.get(k, "") for k in ("platform", "account", "downloaded", "watch"))
        starred_filter = query.get("starred", "")
        tag_filter = str(query.get("tag", "")).strip().casefold()
        dates = date_filters({k: query.get(k, "") for k in ("date_from", "date_to")})
        start, end = dates["date_from"], dates["date_to"]
        try:
            minimum, maximum = float(query.get("min_duration") or 0), float(query.get("max_duration") or 0)
            offset, limit = max(0, int(query.get("offset", 0))), min(100, max(1, int(query.get("limit", 48))))
        except (ValueError, TypeError):
            raise ValueError("Filter perpustakaan tidak valid.")
        finite(minimum, "Durasi minimum", 0, 2592000)
        finite(maximum, "Durasi maksimum", 0, 2592000)
        all_tags = sorted({tag for m in metas.values() for tag in m.get("tags", [])}, key=str.casefold)
        results = []
        for row in rows:
            index = row["files"][0]["index"] if row["files"] else 0
            watch = watched.get(f'{row["id"]}:{index}', {"status": "unwatched", "position": 0, "duration": 0})
            meta = metas.get(row["id"], {"starred": False, "tags": [], "note": ""})
            if text and text not in f"{row.get('title','')} {row.get('caption','')} {row.get('uploader','')} {row.get('platform','')} {' '.join(meta['tags'])} {meta['note']}".casefold():
                continue
            if platform and row.get("platform") != platform or account and row.get("uploader", "") != account:
                continue
            if downloaded in {"yes", "no"} and row["downloaded"] != (downloaded == "yes") or status and watch["status"] != status:
                continue
            if starred_filter == "yes" and not meta["starred"]:
                continue
            if tag_filter and tag_filter not in {t.casefold() for t in meta["tags"]}:
                continue
            day, duration = row.get("upload_date"), row.get("duration")
            if (start or end) and (not day or start and day < start or end and day > end):
                continue
            if (minimum or maximum) and (duration is None or duration < minimum or maximum and duration > maximum):
                continue
            results.append({**row, "watch": watch, "starred": meta["starred"], "tags": meta["tags"], "note": meta["note"]})
        order = query.get("sort", "added")
        if order in {"newest", "oldest"}:
            results.sort(key=lambda r: (not bool(r.get("upload_date")), r.get("upload_date") or ""))
            if order == "newest":
                dated = [r for r in results if r.get("upload_date")]
                results = dated[::-1] + [r for r in results if not r.get("upload_date")]
        elif order == "title":
            results.sort(key=lambda r: r.get("title", "").casefold())
        else:
            results.sort(key=lambda r: r.get("added", 0), reverse=True)
        page = results[offset:offset + limit]
        pending = False
        for row in page:
            row["thumbnail_url"] = None
            if row["files"]:
                try:
                    key = self.thumbnail(row["files"][0])
                    row["thumbnail_url"] = f"/api/library/thumbnails/{key}" if key else None
                    pending = pending or not key
                except ValueError:
                    pass
        return {"items": page, "total": len(results), "offset": offset, "limit": limit, "thumbnails_pending": pending,
                "platforms": sorted({r.get("platform", "") for r in rows if r.get("platform")}),
                "accounts": sorted({r.get("uploader", "") for r in rows if r.get("uploader")}),
                "tags": all_tags, "revision": self.revision}

    def storage(self):
        rows = self.index()
        files = {f["relative"]: f for row in rows for f in row["files"]}
        disk = shutil.disk_usage(self.manager.download_dir)
        def size(folder, pattern):
            total = 0
            for path in folder.glob(pattern):
                try:
                    if path.is_file():
                        total += path.stat().st_size
                except OSError:
                    pass
            return total
        collections = {}
        for row in rows:
            name = row.get("uploader") or row.get("platform") or "Lainnya"
            group = collections.setdefault(name, {"name": name, "bytes": 0, "files": 0})
            group["bytes"] += sum(f["bytes"] for f in row["files"])
            group["files"] += len(row["files"])
        return {"video_bytes": sum(f["bytes"] for f in files.values()), "file_count": len(files), "video_count": sum(r["downloaded"] for r in rows),
                "disk_total": disk.total, "disk_free": disk.free, "playback_bytes": size(self.manager.data_dir / "playback", "*.mp4"),
                "thumbnail_bytes": size(self.thumbnails, "*.jpg"), "backup_bytes": size(self.manager.data_dir / "backups", "*"),
                "cache_limit_bytes": self.preferences["cache_limit_mib"] * 1024 * 1024, "download_dir": str(self.manager.download_dir),
                "collections": sorted((c for c in collections.values() if c["files"]), key=lambda c: c["bytes"], reverse=True)}

    def clear_thumbnails(self):
        with self.lock:
            self.epoch += 1
            for process in self.processes.values():
                self.manager.stop_process(process)
            count = 0
            for path in self.thumbnails.glob("*.jpg"):
                if ".part." not in path.name:
                    path.unlink(missing_ok=True)
                    count += 1
            self.revision += 1
            return count

    def delete_videos(self, refs):
        if not isinstance(refs, list) or not 1 <= len(refs) <= 500:
            raise ValueError("Pilih 1–500 file video untuk dihapus.")
        with self.manager.lock:
            selected = {}
            for ref in refs:
                if not isinstance(ref, dict) or ref.get("kind") != "local":
                    raise ValueError("Pilihan file tidak valid.")
                path = item_media(self.manager, ref.get("job_id"), ref.get("item_id"), ref.get("index", 0))
                if hasattr(self.manager, "localplayback") and self.manager.localplayback.in_use(path):
                    raise ValueError("Video masih diputar atau disiapkan. Tutup pemutar terlebih dahulu.")
                if hasattr(self.manager, "backups") and self.manager.backups.reading(path):
                    raise ValueError("Video sedang disalin ke backup. Tunggu backup selesai.")
                selected[path] = path.stat().st_size
            total = sum(selected.values())
            trash = self.manager.download_dir / (".ambil-delete-" + uuid.uuid4().hex)
            trash.mkdir(mode=0o700)
            moved, updated = {}, {}
            try:
                for index, path in enumerate(selected):
                    target = trash / str(index)
                    path.rename(target)
                    moved[path] = target
                for key, original in self.manager.jobs.items():
                    job = deepcopy(original)
                    changed = False
                    for item in job.get("items", []):
                        removed = [i for i, name in enumerate(item.get("files", [])) if (self.manager.download_dir / name.replace("\\", "/")).resolve() in selected]
                        if removed:
                            # Stable indices keep carousel playlist references intact.
                            item["missing_files"] = sorted(set(item.get("missing_files", [])) | set(removed))
                            if all(not (self.manager.download_dir / name.replace("\\", "/")).is_file() for name in item["files"]):
                                item.update(status="deleted", progress=0, error=None)
                            changed = True
                    if changed:
                        updated[key] = job
                with sqlite3.connect(self.manager.db_path, timeout=15) as db:
                    for job in updated.values():
                        db.execute("UPDATE records SET data=? WHERE id=? AND kind='job'", (json.dumps(job), job["id"]))
            except Exception as error:
                for original, temporary in moved.items():
                    temporary.rename(original)
                trash.rmdir()
                raise ValueError("File belum dapat dihapus. Tutup aplikasi pemutar lain dan coba lagi.") from error
            self.manager.jobs.update(updated)
            shutil.rmtree(trash, ignore_errors=True)
            # Clean up completion markers and empty item folders left behind.
            for folder in {p.parent for p in selected}:
                if folder == self.manager.download_dir or folder.parent == self.manager.download_dir:
                    continue
                if not folder.is_dir():
                    continue
                remaining_media = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS]
                if not remaining_media:
                    (folder / ".complete.json").unlink(missing_ok=True)
                    try:
                        if not any(folder.iterdir()):
                            folder.rmdir()
                            if folder.parent != self.manager.download_dir and not any(folder.parent.iterdir()):
                                folder.parent.rmdir()
                    except OSError:
                        pass
            self.invalidate()
            return {"deleted": len(selected), "bytes": total}

    def close(self):
        with self.lock:
            self.closed = True
            for process in self.processes.values():
                self.manager.stop_process(process)
        self.pool.shutdown(wait=True, cancel_futures=True)

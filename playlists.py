"""Persistent playlists containing validated references to scanned/local videos."""
from copy import deepcopy
import json
import sqlite3
import time
import uuid


class Playlists:
    def __init__(self, manager):
        self.manager = manager
        with sqlite3.connect(manager.db_path, timeout=15) as db:
            db.execute("CREATE TABLE IF NOT EXISTS playlists (id TEXT PRIMARY KEY, data TEXT NOT NULL)")

    def all(self):
        with self.manager.lock, sqlite3.connect(self.manager.db_path, timeout=15) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT data FROM playlists ORDER BY rowid DESC")]

    def get(self, key):
        with sqlite3.connect(self.manager.db_path, timeout=15) as db:
            row = db.execute("SELECT data FROM playlists WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Playlist tidak ditemukan.")
        return json.loads(row[0])

    def save(self, record):
        record["updated"] = time.time()
        with sqlite3.connect(self.manager.db_path, timeout=15) as db:
            db.execute("INSERT OR REPLACE INTO playlists VALUES (?, ?)", (record["id"], json.dumps(record, ensure_ascii=False)))
        return record

    @staticmethod
    def name(value):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100:
            raise ValueError("Nama playlist harus berisi 1–100 karakter.")
        return value.strip()

    def entry(self, ref):
        if not isinstance(ref, dict):
            raise ValueError("Pilihan video playlist tidak valid.")
        kind = ref.get("kind")
        local = kind == "local"
        if kind not in {"local", "source"}:
            raise ValueError("Jenis video playlist tidak valid.")
        field = "job_id" if local else "scan_id"
        key, item_id = ref.get(field), ref.get("item_id")
        if not isinstance(key, str) or not isinstance(item_id, str):
            raise ValueError("Pilihan video playlist tidak valid.")
        record = (self.manager.jobs if local else self.manager.scans).get(key)
        item = next((i for i in record.get("items", []) if i["id"] == item_id), None) if record else None
        if not item or (local and item.get("status") != "completed") or (not local and not item.get("available")):
            raise ValueError("Video belum tersedia. Pilih dari hasil pemindaian atau unduhan selesai.")
        result = {"id": uuid.uuid4().hex[:16], "kind": kind, field: key, "item_id": item_id,
                  "media": {name: deepcopy(item.get(name)) for name in ("id", "title", "url", "platform", "thumbnail", "duration", "available", "upload_date")}}
        if local:
            index = ref.get("index", 0)
            if type(index) is not int or not 0 <= index < len(item.get("files", [])):
                raise ValueError("File video playlist tidak ditemukan.")
            result["index"] = index
        return result

    @staticmethod
    def identity(entry):
        return (entry["kind"], entry.get("job_id", entry.get("scan_id")), entry["item_id"], entry.get("index", 0))

    def change(self, key, payload):
        with self.manager.lock:
            record = self.get(key) if key else {"id": uuid.uuid4().hex[:16], "name": self.name(payload.get("name")), "entries": [], "created": time.time()}
            if not key and len(self.all()) >= 100:
                raise ValueError("Maksimal 100 playlist. Hapus playlist yang tidak diperlukan.")
            if "name" in payload:
                record["name"] = self.name(payload["name"])
            if "entries" in payload:
                refs = payload["entries"]
                if not isinstance(refs, list) or len(refs) > 10000:
                    raise ValueError("Pilih maksimal 10.000 video sekaligus.")
                known = {self.identity(entry) for entry in record["entries"]}
                for ref in refs:
                    entry = self.entry(ref)
                    identity = self.identity(entry)
                    if identity not in known:
                        record["entries"].append(entry)
                        known.add(identity)
                if len(record["entries"]) > 10000:
                    raise ValueError("Playlist maksimal berisi 10.000 video.")
            return self.save(record)

    def order(self, key, ids):
        with self.manager.lock:
            record = self.get(key)
            entries = {entry["id"]: entry for entry in record["entries"]}
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) != len(entries) or set(ids) != set(entries):
                raise ValueError("Urutan playlist berubah. Muat ulang lalu coba lagi.")
            record["entries"] = [entries[i] for i in ids]
            return self.save(record)

    def remove(self, key, entry_id=None):
        with self.manager.lock:
            record = self.get(key)
            if entry_id is None:
                with sqlite3.connect(self.manager.db_path, timeout=15) as db:
                    db.execute("DELETE FROM playlists WHERE id=?", (key,))
            else:
                record["entries"] = [entry for entry in record["entries"] if entry["id"] != entry_id]
                return self.save(record)

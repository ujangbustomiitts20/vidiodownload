"""Short-lived preview resolution and streaming. Signed URLs stay on the server."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urljoin, urlparse
import uuid

from flask import Response, stream_with_context


def validate_media_url(url, resolve=False):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Alamat pratinjau tidak valid.")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or port not in (None, 443):
        raise ValueError("Alamat pratinjau tidak valid.")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or any(c in url for c in "\r\n\x00"):
        raise ValueError("Alamat pratinjau tidak diizinkan.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address and not address.is_global:
        raise ValueError("Alamat pratinjau tidak diizinkan.")
    if resolve:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError("Alamat pratinjau tidak diizinkan.")
    return url


def item_media(manager, job_id, item_id, index=0):
    if not isinstance(job_id, str) or not isinstance(item_id, str) or type(index) is not int or index < 0:
        raise ValueError("Pilihan file video tidak valid.")
    with manager.lock:
        job = manager.jobs.get(job_id)
        item = next((i for i in job.get("items", []) if i["id"] == item_id), None) if job else None
        if not item or item.get("status") != "completed":
            raise ValueError("Video belum selesai diunduh atau tidak ditemukan.")
        files = item.get("files", [])
        if index < 0 or index >= len(files):
            raise ValueError("File video tidak ditemukan.")
        path = (manager.download_dir / files[index].replace("\\", "/")).resolve()
        if not path.is_relative_to(manager.download_dir) or not path.is_file():
            raise ValueError("File video tidak ditemukan. File mungkin sudah dipindahkan.")
        return path


class Playback:
    def __init__(self, manager):
        self.manager = manager
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="preview")
        self.records = {}
        self.processes = {}
        self.closed = False

    @staticmethod
    def public(record):
        return {key: deepcopy(value) for key, value in record.items()
                if key in {"id", "status", "kind", "embed_url", "stream_url", "download_url", "error", "expires"}}

    def local_copy(self, item_id):
        with self.manager.lock:
            for job in sorted(self.manager.jobs.values(), key=lambda j: j["created"], reverse=True):
                item = next((i for i in job.get("items", []) if i["id"] == item_id), None)
                for index in range(len(item.get("files", [])) if item else 0):
                    try:
                        item_media(self.manager, job["id"], item_id, index)
                    except ValueError:
                        continue
                    return f'/api/jobs/{job["id"]}/items/{item_id}/media/{index}'
        return None

    def start(self, payload):
        with self.manager.lock:
            scan = self.manager.scans.get(payload.get("scan_id"))
            item = next((i for i in scan["items"] if i["id"] == payload.get("item_id")), None) if scan else None
            if not item or not item.get("available", True):
                raise ValueError("Video tidak tersedia dalam hasil pemindaian.")
            item = deepcopy(item)
            auth = self.manager.auth(payload) if "browser" in payload else deepcopy(scan["auth"])
        with self.lock:
            if self.closed:
                raise ValueError("Aplikasi sedang ditutup.")
            now = time.time()
            for key, old in list(self.records.items()):
                if old["expires"] < now or old["status"] == "cancelled":
                    self.records.pop(key, None)
            if sum(r["status"] == "resolving" for r in self.records.values()) >= 2:
                raise ValueError("Masih menyiapkan pratinjau lain. Tunggu atau tutup pemutarnya dahulu.")
            if len(self.records) >= 24:
                oldest = min((r for r in self.records.values() if r["status"] != "resolving"), key=lambda r: r["expires"])
                self.records.pop(oldest["id"], None)
            key = uuid.uuid4().hex
            record = {"id": key, "status": "resolving", "kind": "stream", "error": None, "expires": now + 1800}
            local = self.local_copy(item["id"])
            if local:
                record.update(status="ready", kind="local", stream_url=local, download_url=local + "?download=1")
            elif item["platform"] == "YouTube" and re.fullmatch(r"[A-Za-z0-9_-]{11}", item["media_id"]):
                record.update(status="ready", kind="embed", embed_url=f'https://www.youtube-nocookie.com/embed/{item["media_id"]}?autoplay=1&playsinline=1&rel=0')
            self.records[key] = record
            if record["status"] == "resolving":
                self.pool.submit(self.resolve, key, item, auth)
            return self.public(record)

    def get(self, key):
        with self.lock:
            record = self.records.get(key)
            if not record or record["expires"] < time.time() or record["status"] == "cancelled":
                raise ValueError("Sesi pratinjau berakhir. Tekan Play lagi untuk memperbaruinya.")
            return self.public(record)

    def cancel(self, key):
        with self.lock:
            record = self.records.get(key)
            if record:
                record.update(status="cancelled")
                record.pop("media", None)
            process = self.processes.get(key)
            if process:
                self.manager.stop_process(process)

    def resolve(self, key, item, auth):
        process = None
        try:
            with tempfile.TemporaryDirectory(prefix="preview-", dir=self.manager.data_dir) as directory:
                config = {"operation": "preview", "item": item, "auth": auth, "temp_dir": directory}
                with self.lock:
                    record = self.records.get(key)
                    if not record or record["status"] == "cancelled" or self.closed:
                        return
                    process = subprocess.Popen([sys.executable, "-u", str(self.manager.worker_path)],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        text=True, encoding="utf-8", cwd=self.manager.worker_path.parent, start_new_session=os.name == "posix")
                    self.processes[key] = process
                output, _ = process.communicate(json.dumps(config), timeout=90)
                event = None
                error = None
                for line in output.splitlines():
                    try:
                        result = json.loads(line)
                    except ValueError:
                        continue
                    if result.get("event") == "preview":
                        event = result
                    elif result.get("event") == "error":
                        error = result.get("message")
                with self.lock:
                    record = self.records.get(key)
                    if not record or record["status"] == "cancelled" or self.closed:
                        return
                    if not event or process.returncode != 0:
                        record.update(status="failed", error=error or "Pratinjau belum bisa disiapkan. Coba lagi atau buka video sumber.")
                    else:
                        validate_media_url(event["url"])
                        record.update(status="ready", media={"url": event["url"], "headers": event.get("headers", {}),
                                                             "mime": event.get("mime", "video/mp4")},
                                      stream_url=f"/api/previews/{key}/stream")
        except Exception:
            with self.lock:
                record = self.records.get(key)
                if record and record["status"] != "cancelled":
                    record.update(status="failed", error="Pratinjau belum bisa disiapkan. Periksa koneksi dan sesi login, lalu coba lagi.")
        finally:
            if process:
                if process.poll() is None:
                    self.manager.stop_process(process)
                process.wait()
            with self.lock:
                self.processes.pop(key, None)

    def stream(self, key, range_header=None, head=False):
        import requests
        self.get(key)
        with self.lock:
            record = self.records[key]
            if record["status"] != "ready" or "media" not in record:
                raise ValueError("Pratinjau belum siap.")
            media = deepcopy(record["media"])
        if range_header and (not re.fullmatch(r"bytes=(?:\d+-\d*|-\d+)", range_header) or len(range_header) > 80):
            return Response(status=416)
        allowed = {"user-agent", "referer", "origin", "accept", "accept-language", "cookie", "authorization"}
        headers = {k: v for k, v in media["headers"].items() if k.lower() in allowed and isinstance(v, str)
                   and not any(c in v for c in "\r\n\x00")}
        headers["Accept-Encoding"] = "identity"
        if range_header:
            headers["Range"] = range_header
        url = media["url"]
        upstream = None
        try:
            for _ in range(5):
                validate_media_url(url, resolve=True)
                upstream = requests.get(url, headers=headers, stream=True, allow_redirects=False, timeout=(12, 30))
                if upstream.status_code not in {301, 302, 303, 307, 308}:
                    break
                target = urljoin(url, upstream.headers.get("Location", ""))
                upstream.close()
                if urlparse(url).hostname != urlparse(target).hostname:
                    headers = {k: v for k, v in headers.items() if k.lower() not in {"cookie", "authorization"}}
                url = target
            else:
                raise ValueError("Pratinjau terlalu banyak dialihkan.")
            if upstream.status_code == 416:
                response = Response(status=416)
                if upstream.headers.get("Content-Range"):
                    response.headers["Content-Range"] = upstream.headers["Content-Range"]
                upstream.close()
                return response
            if upstream.status_code not in {200, 206}:
                raise ValueError("Sumber menolak pemutaran. Tekan Coba lagi untuk memperbarui pratinjau atau periksa sesi login.")
            mime = upstream.headers.get("Content-Type", media["mime"]).split(";", 1)[0]
            if not (mime.startswith("video/") or mime in {"application/octet-stream", "binary/octet-stream"}):
                raise ValueError("Sumber belum menyediakan video yang dapat diputar. Coba lagi atau buka video sumber.")
            response_headers = {name: upstream.headers[name] for name in (
                "Content-Length", "Content-Range", "Accept-Ranges", "Content-Encoding", "ETag", "Last-Modified") if name in upstream.headers}
            response_headers["Content-Type"] = media["mime"] if "octet-stream" in mime else mime
            response_headers["Content-Disposition"] = "inline"
            if head:
                upstream.close()
                return Response(status=upstream.status_code, headers=response_headers)

            def chunks():
                try:
                    yield from upstream.raw.stream(128 * 1024, decode_content=False)
                finally:
                    upstream.close()

            response = Response(stream_with_context(chunks()), status=upstream.status_code, headers=response_headers)
            response.call_on_close(upstream.close)
            return response
        except (OSError, requests.RequestException):
            if upstream:
                upstream.close()
            raise ValueError("Koneksi pratinjau terputus. Coba lagi untuk memperbarui video.")
        except Exception:
            if upstream is not None:
                upstream.close()
            raise

    def close(self):
        with self.lock:
            self.closed = True
            for process in self.processes.values():
                self.manager.stop_process(process)
            for record in self.records.values():
                record.pop("media", None)
        self.pool.shutdown(wait=True, cancel_futures=True)

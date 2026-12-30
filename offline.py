"""Offline entry point: never installs or updates packages."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parent


def configure_bundle():
    manifest = ROOT / "bundle.json"
    if not manifest.is_file():
        return None
    info = json.loads(manifest.read_text(encoding="utf-8"))
    actual = [platform.system(), platform.machine().lower(), f"{sys.version_info.major}.{sys.version_info.minor}"]
    expected = [info["system"], info["machine"], info["python"]]
    if actual != expected:
        raise SystemExit(f"Paket ini untuk {' / '.join(expected)}; komputer ini memakai {' / '.join(actual)}. Gunakan paket yang sesuai.")
    vendor = str(ROOT / "vendor")
    sys.path.insert(0, vendor)
    # Extractors run in a separate Python process and need the same dependencies.
    os.environ["PYTHONPATH"] = vendor
    os.environ["PYTHONNOUSERSITE"] = "1"
    os.environ["PATH"] = str(ROOT / "tools") + os.pathsep + os.environ.get("PATH", "")
    # The embedded Python's compiled default CA path points at the build machine.
    # urllib previews and worker processes must use the bundled certificates.
    os.environ.setdefault("SSL_CERT_FILE", str(ROOT / "vendor" / "certifi" / "cacert.pem"))
    return info


def verify_bundle(info):
    import hashlib
    if not info:
        raise SystemExit("Verifikasi tersedia pada paket hasil build.")
    for name, expected in info["files"].items():
        path = ROOT / name
        if not path.is_file():
            raise SystemExit(f"Paket tidak lengkap atau berubah: {name}")
        with path.open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
        if actual != expected:
            raise SystemExit(f"Paket tidak lengkap atau berubah: {name}")
    print(f"Integritas {len(info['files'])} file: OK", flush=True)


def check():
    """Exercise packages, native tools, encoding and HTTP ranges without a socket."""
    import shutil
    import sqlite3
    import ssl
    import ctypes
    import yt_dlp
    import yt_dlp_ejs
    import instaloader
    import curl_cffi
    from server import create_app
    from localplayback import browser_compatible, probe_media
    if not ssl.create_default_context().get_ca_certs():
        raise SystemExit("Sertifikat HTTPS belum tersedia dalam paket.")
    server_package = "waitress" if sys.platform == "win32" else "gunicorn"
    __import__(server_package)
    versions = {name: importlib.metadata.version(name) for name in
                ("Flask", "yt-dlp", "yt-dlp-ejs", "instaloader", "curl-cffi", server_package)}
    for tool in ("ffmpeg", "ffprobe", "deno"):
        path = shutil.which(tool)
        if not path:
            raise SystemExit(f"Paket belum lengkap: {tool} tidak ditemukan.")
        result = subprocess.run([path, "--version" if tool == "deno" else "-version"], capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise SystemExit(f"{tool} belum dapat dijalankan: {result.stderr[:500]}")
        versions[tool] = result.stdout.splitlines()[0]
    fixture = ROOT / "tests" / "assets" / "preview-av1.mp4"
    if fixture.is_file():
        with tempfile.TemporaryDirectory(prefix="ambil-check-") as temp:
            root = Path(temp)
            app = create_app(root / "data", root / "downloads")
            manager = app.extensions["manager"]
            try:
                source = manager.download_dir / "check.mp4"
                shutil.copyfile(fixture, source)
                item = {"id": "clip", "title": "Offline fixture", "url": "https://youtu.be/fixture", "platform": "YouTube",
                        "available": True, "status": "completed", "files": [source.name], "duration": 1, "progress": 100}
                manager.scans["scan"] = {"id": "scan", "title": "Offline fixture", "platform": "YouTube", "created": 1,
                                         "status": "completed", "url": "https://youtu.be/fixture", "items": [dict(item)], "auth": {"browser": "none"}}
                manager.jobs["check"] = {"id": "check", "scan_id": "scan", "title": "Offline fixture", "platform": "YouTube",
                                         "created": 1, "quality": "best", "status": "completed", "items": [item], "auth": {"browser": "none"}}
                record = manager.localplayback.prepare("check", "clip", direct=True)
                client = app.test_client()
                response = client.get(record["stream_url"], headers={"Range": "bytes=0-31"})
                assert response.status_code == 206 and len(response.data) == 32, "HTTP Range gagal"
                response.close()
                token = client.get("/api/state").json["token"]
                headers = {"X-App-Token": token}
                reference = {"kind": "local", "job_id": "check", "item_id": "clip", "index": 0}
                assert client.post("/api/watch", json={**reference, "position": .4, "duration": 1}, headers=headers).json["status"] == "in_progress"
                assert client.get("/api/library?downloaded=yes").json["total"] == 1
                assert client.post("/api/preferences", json={"player_rate": 1.5}, headers=headers).status_code == 200
                assert client.post("/api/playlists", json={"name": "Offline test", "entries": [reference]}, headers=headers).status_code == 201
                backup = manager.backups.start(True)
                deadline = time.monotonic() + 30
                while manager.backups.get(backup["id"])["status"] in {"queued", "writing"} and time.monotonic() < deadline:
                    time.sleep(.05)
                assert manager.backups.get(backup["id"])["status"] == "ready", "Backup offline gagal"
                manager.backups.inspect(manager.backups.records[backup["id"]]["path"])
                target = root / "compatible.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-movflags", "+faststart", str(target)], check=True, timeout=60)
                assert browser_compatible(probe_media(target), target), "Konversi pemutar gagal"
            finally:
                manager.close()
    print(json.dumps({"status": "ready", "offline": True, "versions": versions}, indent=2), flush=True)


def protect_access(app, hosts, password):
    from flask import request, Response
    # Run ahead of the application's session/CSRF checks.
    def authenticate():
        if password:
            auth = request.authorization
            if not auth or auth.username != "ambil" or not secrets.compare_digest((auth.password or "").encode("utf-8"), password.encode("utf-8")):
                return Response("Masuk dengan pengguna ambil.", 401, {"WWW-Authenticate": 'Basic realm="Ambil", charset="UTF-8"'})
    app.before_request_funcs.setdefault(None, []).insert(0, authenticate)
    app.config["ALLOWED_HOSTS"] = {"127.0.0.1", "localhost", *hosts}


def main(argv=None):
    info = configure_bundle()
    parser = argparse.ArgumentParser(description="Ambil — jalankan tanpa internet dan tanpa pemasangan paket")
    parser.add_argument("--check", action="store_true", help="Periksa paket dan pemutar tanpa membuka port atau internet")
    parser.add_argument("--verify", action="store_true", help="Periksa checksum seluruh isi paket")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--allow-host", action="append", default=[], help="IP/nama host yang dipakai membuka aplikasi dari LAN")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".local")
    parser.add_argument("--download-dir", type=Path, default=ROOT / "downloads")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.verify:
        verify_bundle(info)
    if args.check:
        check()
        return 0
    if args.verify:
        return 0
    password = os.environ.get("AMBIL_PASSWORD", "")
    if args.host not in {"127.0.0.1", "localhost"} and (not password or not args.allow_host):
        parser.error("Untuk LAN, isi AMBIL_PASSWORD dan --allow-host dengan IP/nama server yang akan dibuka.")
    from server import create_app
    def application():
        app = create_app(args.data_dir, args.download_dir)
        protect_access(app, args.allow_host, password)
        return app
    manager = None
    url = f"http://127.0.0.1:{args.port}"
    print(f"\nAmbil: {url}\nHasil: {args.download_dir.resolve()}\nPaket berjalan offline; unduhan baru memerlukan internet.\n", flush=True)
    if not args.no_browser and args.host in {"127.0.0.1", "localhost"}:
        # Open only after the server is accepting requests.
        def open_when_ready():
            import http.client
            for _ in range(100):
                connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=.5)
                try:
                    connection.request("GET", "/api/health")
                    response = connection.getresponse()
                    if response.status == 200 and json.loads(response.read()).get("app") == "ambil":
                        webbrowser.open(url)
                        return
                except (OSError, ValueError):
                    pass
                finally:
                    connection.close()
                threading.Event().wait(.2)
        threading.Thread(target=open_when_ready, daemon=True).start()
    try:
        if sys.platform == "win32":
            from waitress import create_server
            app = application()
            manager = app.extensions["manager"]
            server = create_server(app, host=args.host, port=args.port, threads=8, max_request_body_size=100 * 1024 ** 3)
            try:
                server.run()
            finally:
                server.close()
        else:
            from gunicorn.app.base import BaseApplication
            def close_worker(server, worker):
                app = getattr(worker, "wsgi", None)
                if app is not None:
                    app.extensions["manager"].close()
            class Application(BaseApplication):
                def load_config(self):
                    for key, value in {"bind": f"{args.host}:{args.port}", "workers": 1, "threads": 8,
                                       "worker_class": "gthread", "timeout": 120, "graceful_timeout": 15,
                                       "accesslog": None, "errorlog": "-", "preload_app": False,
                                       "worker_exit": close_worker}.items():
                        self.cfg.set(key, value)
                def load(self):
                    # Create state in the worker, after fork. A replacement worker
                    # must reload the current database, not an old master snapshot.
                    return application()
            Application().run()
    except KeyboardInterrupt:
        pass
    finally:
        if manager:
            manager.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

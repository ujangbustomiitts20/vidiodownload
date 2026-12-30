"""Start the local UI first; install video engines without blocking its startup."""
import argparse
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import venv
import webbrowser

ROOT = Path(__file__).resolve().parent
PORT = 8765


def private_file(path, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC), 0o600)
    if os.name == "posix":
        os.fchmod(descriptor, 0o600)
    return os.fdopen(descriptor, mode, encoding="utf-8")


def say(message):
    print(message, flush=True)
    with private_file(ROOT / ".local" / "launcher.log", "a") as log:
        log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")


def setup_status(status, message):
    path = ROOT / ".local" / "setup-status.json"
    temporary = path.with_suffix(".tmp")
    with private_file(temporary) as file:
        json.dump({"status": status, "message": message, "updated": time.time()}, file)
    temporary.replace(path)


def healthy(port=PORT):
    # Direct loopback connection: do not send the readiness check through a proxy.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=.75)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        data = json.loads(response.read(4096))
        return response.status == 200 and isinstance(data, dict) and data.get("app") == "ambil" and data.get("status") == "ready"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def check_port(port=PORT):
    if healthy(port):
        return False
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EPERM}:
                raise SystemExit("Server belum berjalan: lingkungan ini menolak pembukaan port lokal. Buka Mulai.command dari aplikasi Terminal Mac Anda.")
            if error.errno == errno.EADDRINUSE:
                raise SystemExit(f"Port {port} dipakai aplikasi lain. Tutup proses tersebut sebelum membuka Ambil.")
            raise SystemExit(f"Server lokal gagal disiapkan: {error}")
    return True


def wait_until_ready(process, port=PORT, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            raise SystemExit(f"Server berhenti sebelum siap (kode {code}). Lihat .local/server.log untuk penyebabnya.")
        if healthy(port):
            return
        time.sleep(.2)
    raise SystemExit("Server belum menjawab setelah 20 detik. Lihat .local/server.log; browser belum dibuka.")


def stop(process, group=False):
    if process is None or process.poll() is not None:
        return
    try:
        if group and os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if group and os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait()
    except ProcessLookupError:
        pass


def engines_needed(executable, signature):
    stamp = ROOT / ".venv" / ".ambil-engines"
    check = subprocess.run([str(executable), "-c",
        "import instaloader, yt_dlp; from yt_dlp.version import __version__; "
        "assert tuple(int(x) for x in __version__.split('.')[:2]) >= (2026, 1)"], capture_output=True)
    return check.returncode != 0 or not stamp.is_file() or stamp.read_text() != signature


def install_engines(executable, signature):
    setup_status("installing", "Mesin unduhan sedang dipasang. Halaman aplikasi sudah bisa dibuka; tunggu pemasangan selesai untuk memindai video.")
    say("Halaman sudah siap. Memasang mesin video; progres tersedia di .local/setup.log …")
    with private_file(ROOT / ".local" / "setup.log") as log:
        try:
            process = subprocess.Popen([str(executable), "-m", "pip", "install", "--upgrade",
                "--disable-pip-version-check", "--retries", "1", "--timeout", "20",
                "-r", str(ROOT / "requirements-engines.txt")], cwd=ROOT,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
        except OSError:
            setup_status("failed", "Pemasangan mesin gagal dimulai. Tutup dan buka kembali Ambil dari Terminal.")
            return None, None

    def watch():
        while True:
            try:
                code = process.wait(timeout=15)
                break
            except subprocess.TimeoutExpired:
                setup_status("installing", "Mesin unduhan masih dipasang. Biarkan Terminal terbuka sampai pemasangan selesai.")
        if code == 0:
            (ROOT / ".venv" / ".ambil-engines").write_text(signature)
            setup_status("ready", "Mesin unduhan siap digunakan.")
            say("Mesin video siap. Anda dapat mulai memindai tautan.")
        else:
            setup_status("failed", "Pemasangan mesin belum berhasil. Halaman tetap terbuka. Periksa koneksi internet lalu tutup dan buka kembali Ambil; detail ada di .local/setup.log.")
            say("Mesin video belum berhasil dipasang. Server tetap berjalan; lihat .local/setup.log.")

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    return process, watcher


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mulai Ambil")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--skip-engine-install", action="store_true", help="Buka antarmuka tanpa mencoba pemasangan mesin video")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        raise SystemExit("Ambil membutuhkan Python 3.11 atau lebih baru. Pasang dari https://www.python.org/downloads/")
    with private_file(ROOT / ".local" / "launcher.log"):
        pass
    url = f"http://127.0.0.1:{PORT}"
    say("Memeriksa server lokal …")
    if not check_port():
        say("Ambil sudah berjalan: " + url)
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    runtime = ROOT / ".venv"
    executable = runtime / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not executable.is_file():
        say("Menyiapkan lingkungan aplikasi …")
        venv.create(runtime, with_pip=True)
    # Only Flask is needed to show the UI. Optional video engines must not block it.
    core = subprocess.run([str(executable), "-c", "import flask"], capture_output=True)
    if core.returncode:
        say("Memasang komponen halaman aplikasi …")
        with private_file(ROOT / ".local" / "setup.log") as log:
            result = subprocess.run([str(executable), "-m", "pip", "install", "--retries", "1", "--timeout", "20", "Flask>=3.1,<4"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            raise SystemExit("Komponen halaman gagal dipasang. Server belum berjalan. Lihat .local/setup.log.")
    signature = hashlib.sha256((ROOT / "requirements-engines.txt").read_bytes()).hexdigest()
    needed = not args.skip_engine_install and engines_needed(executable, signature)
    setup_status("pending" if needed else "idle", "Menyiapkan mesin unduhan…" if needed else "")
    server = installer = watcher = None
    try:
        with private_file(ROOT / ".local" / "server.log") as log:
            server = subprocess.Popen([str(executable), "-u", str(ROOT / "server.py"), "--port", str(PORT)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        wait_until_ready(server)
        say("Ambil sudah menerima koneksi: " + url)
        say("Biarkan Terminal ini tetap terbuka. Tekan Ctrl+C untuk menutup aplikasi.")
        if needed:
            installer, watcher = install_engines(executable, signature)
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except OSError:
                say("Browser tidak terbuka otomatis. Buka alamat di atas secara manual.")
        code = server.wait()
        if code:
            say(f"Server berhenti (kode {code}). Detail tersimpan di .local/server.log.")
        return code
    except KeyboardInterrupt:
        return 0
    finally:
        stop(server)
        stop(installer, group=True)
        if watcher:
            watcher.join(timeout=2)
        if needed and installer is None:
            setup_status("failed", "Pemasangan mesin belum dimulai. Tutup dan buka kembali Ambil dari Terminal.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit as error:
        if error.code and isinstance(error.code, str):
            say(error.code)
            sys.exit(1)
        raise

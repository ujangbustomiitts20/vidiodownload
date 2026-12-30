"""Build a relocatable, native folder from an installed environment. No Docker.

Run separately on each target OS/CPU. Build itself never downloads packages.
"""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ("server.py", "worker.py", "media.py", "playback.py", "localplayback.py", "playlists.py", "collection.py", "backups.py", "offline.py",
          "requirements.txt", "requirements-engines.txt", "requirements-deploy.txt", "README.md")
EXCLUDE = {"__pycache__", "site-packages", "dist-packages", "test", "tests", "ensurepip", "idlelib", "tkinter", "turtledemo"}


def run(command, **kwargs):
    try:
        return subprocess.run([str(c) for c in command], check=True, capture_output=True, text=True, **kwargs).stdout
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"Perintah gagal: {command[0]}\n{error.stdout}\n{error.stderr}") from error


@contextmanager
def staging(output):
    directory = Path(tempfile.mkdtemp(prefix="ambil-build-", dir=output))
    try:
        yield directory
    except BaseException:
        print(f"Folder diagnostik build dipertahankan: {directory}", flush=True)
        raise
    else:
        shutil.rmtree(directory)


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    target.chmod(target.stat().st_mode | stat.S_IWUSR)


def ignore_stdlib(directory, names):
    return [n for n in names if n in EXCLUDE or n.endswith((".pyc", ".a")) or n.startswith(("_tkinter", "_test"))]


def copy_packages(target):
    """Copy distribution payloads, including native libraries, EJS and licenses.

    RECORD paths outside site-packages (CLI wrappers) are intentionally omitted.
    The environment is validated first and package versions are recorded exactly.
    """
    run([sys.executable, "-m", "pip", "check"])
    required = ["Flask", "yt-dlp", "yt-dlp-ejs", "instaloader", "curl-cffi",
                "waitress" if os.name == "nt" else "gunicorn"]
    for name in required:
        metadata.version(name)
    packages = {}
    for distribution in metadata.distributions():
        name = distribution.metadata["Name"]
        if name.lower() in {"pip", "setuptools", "wheel"}:
            continue
        packages[name] = distribution.version
        for relative in distribution.files or []:
            if ".." in relative.parts or "__pycache__" in relative.parts or relative.suffix == ".pyc":
                continue
            source = Path(distribution.locate_file(relative))
            if source.is_file():
                copy(source, target / relative)
    return packages


def copy_runtime(target):
    prefix = Path(sys.base_prefix)
    if os.name == "nt":
        for pattern in ("python*.exe", "python*.dll", "vcruntime*.dll", "LICENSE*", "*.pyd"):
            for path in prefix.glob(pattern):
                copy(path, target / path.name)
        for name in ("Lib", "DLLs"):
            shutil.copytree(prefix / name, target / name, ignore=ignore_stdlib)
        return target / "python.exe"
    executable = target / "bin" / "python3"
    copy(python_source(), executable)
    stdlib = Path(sysconfig.get_path("stdlib"))
    shutil.copytree(stdlib, target / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}", ignore=ignore_stdlib)
    return executable


def python_source():
    # Framework bin/python is a launcher that spawns Python.app. Copy the
    # interpreter itself so it works outside the original framework directory.
    app = Path(sys.base_prefix) / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    return app if sys.platform == "darwin" and app.is_file() else Path(sys._base_executable).resolve()


def native_file(path):
    try:
        with path.open("rb") as file:
            magic = file.read(4)
        return magic in {b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}
    except OSError:
        return False


class NativeLibraries:
    def __init__(self, root):
        self.root = root
        self.library_dir = root / "native"
        self.library_dir.mkdir()
        self.copied = {}
        self.origins = {}
        self.done = set()
        self.native = []

    def library(self, source):
        requested_name = source.name
        source = source.resolve()
        if source not in self.copied:
            # Mach-O references are rewritten; Linux's loader uses the SONAME.
            name = hashlib.sha256(str(source).encode()).hexdigest()[:8] + "-" + source.name if sys.platform == "darwin" else requested_name
            target = self.library_dir / name
            if target in self.origins and self.origins[target] != source:
                raise RuntimeError(f"Dua library berbeda memakai nama {name}. Gunakan lingkungan build bersih.")
            copy(source, target)
            self.copied[source] = target
            self.origins[target] = source
            self.visit(source, target)
        return self.copied[source]

    def macho_dependencies(self, source):
        lines = run(["otool", "-L", source]).splitlines()[1:]
        result = []
        rpaths = re.findall(r"cmd LC_RPATH\s+cmdsize \d+\s+path (.*?) \(offset", run(["otool", "-l", source]))
        for line in lines:
            if not line.startswith("\t"):
                continue
            name = line.strip().split(" (compatibility", 1)[0]
            if name.startswith(("/usr/lib/", "/System/")):
                continue
            expanded = name.replace("@loader_path", str(source.parent)).replace("@executable_path", str(source.parent))
            candidates = [Path(expanded)]
            if name.startswith("@rpath/"):
                candidates = [Path(r.replace("@loader_path", str(source.parent)).replace("@executable_path", str(source.parent))) / name[7:] for r in rpaths]
                candidates += [source.parent / name[7:]]
            dependency = next((p.resolve() for p in candidates if p.is_file()), None)
            if dependency is None:
                raise RuntimeError(f"Library tidak ditemukan: {name} ({source.name})")
            if dependency != source.resolve():
                result.append((name, dependency))
        return result

    def visit(self, source, target):
        if target in self.done:
            return
        self.done.add(target)
        self.native.append(target)
        if sys.platform == "darwin":
            changes = []
            for old, dependency in self.macho_dependencies(source):
                destination = self.library(dependency)
                new = "@loader_path/" + os.path.relpath(destination, target.parent)
                changes.extend(["-change", old, new])
            if target.suffix == ".dylib" or target.parent == self.library_dir:
                changes.extend(["-id", "@loader_path/" + target.name])
            if changes:
                run(["install_name_tool", *changes, target])
        elif sys.platform.startswith("linux"):
            output = subprocess.run(["ldd", str(source)], capture_output=True, text=True)
            if output.returncode and "not a dynamic executable" not in output.stderr + output.stdout and "statically linked" not in output.stdout:
                raise RuntimeError(f"Tidak bisa memeriksa library {source}: {output.stderr}")
            if "not found" in output.stdout:
                raise RuntimeError(f"Dependensi native belum lengkap: {output.stdout}")
            for line in output.stdout.splitlines():
                match = re.search(r"=> (/\S+)", line)
                if not match:
                    continue
                path = Path(match.group(1))
                if re.match(r"^(libc\.|libm\.|libpthread\.|librt\.|libdl\.|ld-linux|libresolv\.|libutil\.)", path.name):
                    continue
                self.library(path)

    def collect(self, paths):
        for source, target in paths:
            if native_file(source):
                self.visit(source, target)
        if sys.platform == "darwin":
            # install_name_tool invalidates existing signatures. Ad-hoc signing
            # is needed for Apple Silicon as well as copied signed executables.
            for path in self.native:
                run(["codesign", "--force", "--sign", "-", path])


def write_launchers(root):
    shell = '''#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PYTHONHOME="$APP_DIR/runtime"
export PYTHONNOUSERSITE=1
export PYTHONPATH="$APP_DIR/vendor"
export PATH="$APP_DIR/tools:$PATH"
export LD_LIBRARY_PATH="$APP_DIR/native${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$APP_DIR/runtime/bin/python3" -s "$APP_DIR/offline.py" "$@"
'''
    for name in ("Mulai.command", "mulai.sh"):
        path = root / name
        path.write_text(shell, encoding="utf-8")
        path.chmod(0o755)
    (root / "Mulai.bat").write_text('@echo off\r\nset "PYTHONHOME=%~dp0runtime"\r\nset "PYTHONNOUSERSITE=1"\r\nset "PYTHONPATH=%~dp0vendor"\r\nset "PATH=%~dp0tools;%PATH%"\r\n"%~dp0runtime\\python.exe" -s "%~dp0offline.py" %*\r\nif errorlevel 1 pause\r\n', encoding="utf-8", newline="")


def build(output):
    if sys.version_info < (3, 11):
        raise RuntimeError("Build membutuhkan Python 3.11+.")
    system, machine = platform.system(), platform.machine().lower()
    label = f"Ambil-{system.lower()}-{machine}"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    destination = output / label
    if destination.exists() or Path(str(destination) + (".zip" if os.name == "nt" else ".tar.gz")).exists():
        raise RuntimeError(f"Paket sudah ada: {destination}. Gunakan --output folder lain agar data tidak tertimpa.")
    tools = {}
    for name in ("ffmpeg", "ffprobe", "deno"):
        path = shutil.which(name)
        if not path:
            raise RuntimeError(f"Pasang {name} pada komputer build dahulu.")
        tools[name] = Path(path).resolve()
    with staging(output) as temporary:
        root = Path(temporary) / label
        root.mkdir()
        for name in SOURCE:
            copy(ROOT / name, root / name)
        shutil.copytree(ROOT / "static", root / "static")
        copy(ROOT / "deploy" / "README.md", root / "BACA-DEPLOY.md")
        for name in ("ambil.service", "install-service.sh"):
            copy(ROOT / "deploy" / name, root / "deploy" / name)
        copy(ROOT / "tests" / "assets" / "preview-av1.mp4", root / "tests" / "assets" / "preview-av1.mp4")
        print("Menyalin paket Python yang sudah terpasang…", flush=True)
        packages = copy_packages(root / "vendor")
        print("Menyertakan Python dan alat video…", flush=True)
        executable = copy_runtime(root / "runtime")
        native = []
        for name, source in tools.items():
            target = root / "tools" / (name + (".exe" if os.name == "nt" else ""))
            copy(source, target)
            native.append((source, target))
            if os.name == "nt":
                for dll in source.parent.glob("*.dll"):
                    copy(dll, target.parent / dll.name)
        if os.name == "nt":
            # Native tools may require the MSVC runtime even when Python itself
            # starts successfully. Include redistributable runtime DLLs too.
            directories = [Path(sys.base_prefix), Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"]
            for directory in directories:
                for pattern in ("vcruntime140*.dll", "msvcp140*.dll", "concrt140*.dll"):
                    for dll in directory.glob(pattern):
                        for folder in (root / "tools", root / "runtime"):
                            copy(dll, folder / dll.name)
        if os.name != "nt":
            # Use each original path to resolve @loader_path/RPATH correctly.
            native.append((python_source(), executable))
            stdlib = Path(sysconfig.get_path("stdlib"))
            runtime_lib = root / "runtime" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
            for path in runtime_lib.rglob("*"):
                if path.is_file() and native_file(path):
                    native.append((stdlib / path.relative_to(runtime_lib), path))
            for distribution in metadata.distributions():
                if distribution.metadata["Name"].lower() in {"pip", "setuptools", "wheel"}:
                    continue
                for relative in distribution.files or []:
                    target = root / "vendor" / relative
                    if ".." not in relative.parts and target.is_file() and native_file(target):
                        native.append((Path(distribution.locate_file(relative)), target))
            print("Menyertakan dan merelokasi library native…", flush=True)
            NativeLibraries(root).collect(native)
        write_launchers(root)
        # Include notices shipped by Python and the system's native packages.
        notices = root / "licenses"
        for path in [Path(sys.base_prefix) / "LICENSE.txt", Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"]:
            if path.is_file():
                copy(path, notices / "Python-LICENSE.txt")
        for name, source in tools.items():
            for directory in [source.parent, source.parent.parent / "share" / "doc" / name, source.parent.parent]:
                for pattern in ("LICENSE*", "COPYING*", "NOTICE*"):
                    for path in directory.glob(pattern):
                        if path.is_file():
                            copy(path, notices / name / path.name)
        info = {"app": "ambil", "system": system, "machine": machine,
                "python": f"{sys.version_info.major}.{sys.version_info.minor}", "build_os": platform.platform(),
                "packages": packages, "files": {}}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                with path.open("rb") as file:
                    info["files"][path.relative_to(root).as_posix()] = hashlib.file_digest(file, "sha256").hexdigest()
        (root / "bundle.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        print("Memeriksa paket tanpa internet…", flush=True)
        environment = dict(os.environ, PYTHONHOME=str(root / "runtime"), PYTHONNOUSERSITE="1", PYTHONPATH=str(root / "vendor"),
                           PATH=str(root / "tools") + os.pathsep + os.environ.get("PATH", ""), LD_LIBRARY_PATH=str(root / "native"),
                           PYTHONDONTWRITEBYTECODE="1")
        result = run([executable, "-s", root / "offline.py", "--check"], env=environment, timeout=420)
        print(result, flush=True)
        root.rename(destination)
    archive = str(destination) + (".zip" if os.name == "nt" else ".tar.gz")
    if os.name == "nt":
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as bundle:
            for path in destination.rglob("*"):
                if path.is_file():
                    bundle.write(path, path.relative_to(output))
    else:
        with tarfile.open(archive, "w:gz", compresslevel=1) as bundle:
            bundle.add(destination, arcname=label)
    checksum = hashlib.sha256(Path(archive).read_bytes()).hexdigest()
    Path(archive + ".sha256").write_text(f"{checksum}  {Path(archive).name}\n", encoding="utf-8")
    print(f"Siap: {archive}\nUkuran: {Path(archive).stat().st_size / 1024 / 1024:.1f} MB\nSHA256: {checksum}", flush=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    try:
        build(parser.parse_args().output)
    except (RuntimeError, metadata.PackageNotFoundError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Build belum berhasil: {error}" + (f"\n{error.stderr}" if isinstance(error, subprocess.CalledProcessError) else ""))

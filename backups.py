"""Portable, streamed backups. Cookies and playback caches are never exported."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile

from media import QUALITY, TERMINAL, source_url

CHUNK = 1024 * 1024
MAX_BYTES = 100 * 1024 ** 3
MAX_META = 32 * 1024 ** 2


def relative(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value or value.startswith('/') or any(p in {'', '.', '..'} for p in value.split('/')):
        raise ValueError('Arsip berisi lokasi file yang tidak aman.')
    return PurePosixPath(value).as_posix()


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(CHUNK):
            result.update(chunk)
    return result.hexdigest()


class Backups:
    def __init__(self, manager):
        self.manager = manager
        self.root = manager.data_dir / 'backups'
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='backup')
        self.lock = threading.RLock()
        self.records = {}
        self.pins = set()
        self.closed = False
        for path in self.root.glob('*.zip'):
            if re.fullmatch('[a-f0-9]{32}', path.stem) and path.is_file() and not path.is_symlink():
                self.records[path.stem] = {'id': path.stem, 'kind': 'export', 'status': 'ready', 'progress': 100,
                                          'created': path.stat().st_mtime, 'bytes': path.stat().st_size, 'path': path,
                                          'download_url': f'/api/backups/{path.stem}/download'}
        # Uploads/partial archives have no valid import preview after a restart.
        for pattern in ('*.upload', '*.part'):
            for path in self.root.glob(pattern):
                if re.fullmatch('[a-f0-9]{32}', path.stem):
                    path.unlink(missing_ok=True)

    def all(self):
        with self.lock:
            return [self.public(r) for r in sorted(self.records.values(), key=lambda r: r['created'], reverse=True) if r['status'] != 'cancelled']

    def reading(self, path):
        with self.lock:
            return path in self.pins

    def public(self, record):
        return {k: v for k, v in record.copy().items() if k not in {'path', 'metadata', 'members'}}

    def get(self, key):
        with self.lock:
            if key not in self.records:
                raise ValueError('Sesi backup tidak ditemukan. Buat atau unggah ulang arsip.')
            return self.public(self.records[key])

    def snapshot(self):
        m = self.manager
        with m.lock, sqlite3.connect(m.db_path, timeout=15) as db:
            records = []
            for kind, values in [('scan', m.scans), ('job', m.jobs)]:
                for value in values.values():
                    record = deepcopy(value)
                    record['auth'] = {'browser': 'none'}
                    if record['status'] not in TERMINAL:
                        record['status'] = 'paused' if kind == 'job' else 'cancelled'
                    for item in record.get('items', []):
                        if item.get('status') in {'queued', 'downloading', 'processing'}:
                            item.update(status='paused', speed=0, eta=None)
                    records.append({'kind': kind, 'record': record})
            return {'format': 'ambil-backup', 'version': 1, 'created': time.time(), 'records': records,
                    'playlists': m.playlists.all(), 'watch_progress': m.collection.rows('watch_progress'),
                    'favorites': m.collection.rows('favorites'), 'video_meta': m.collection.rows('video_meta'),
                    'preferences': dict(m.collection.preferences)}

    def start(self, include_videos=False):
        if type(include_videos) is not bool:
            raise ValueError('Pilihan backup tidak valid.')
        with self.manager.lock, self.lock:
            if any(r['status'] in {'queued', 'writing', 'importing'} for r in self.records.values()):
                raise ValueError('Tunggu backup atau impor yang sedang berjalan.')
            metadata = self.snapshot()
            paths = {}
            if include_videos:
                for row in self.manager.collection.index():
                    for file in row['files']:
                        paths[file['relative']] = self.manager.download_dir / file['relative']
            size = sum(p.stat().st_size for p in paths.values())
            if size + 64 * CHUNK > shutil.disk_usage(self.root).free:
                raise ValueError('Ruang penyimpanan tidak cukup untuk backup video.')
            key = uuid.uuid4().hex
            record = {'id': key, 'kind': 'export', 'status': 'queued', 'progress': 0, 'bytes': size,
                      'include_videos': include_videos, 'created': time.time(), 'path': self.root / (key + '.zip')}
            self.records[key] = record
            self.pins.update(paths.values())
            self.pool.submit(self.write, record, metadata, paths)
            return self.public(record)

    def write(self, record, metadata, paths):
        temporary = record['path'].with_suffix('.part')
        try:
            with self.lock:
                if self.closed or record['status'] == 'cancelled':
                    raise InterruptedError()
                record['status'] = 'writing'
            manifest, done = {}, 0
            with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_STORED, allowZip64=True) as bundle:
                raw = json.dumps(metadata, ensure_ascii=False).encode()
                if len(raw) > MAX_META:
                    raise ValueError('Metadata koleksi terlalu besar untuk satu backup (batas 32 MiB).')
                bundle.writestr('metadata.json', raw)
                manifest['metadata.json'] = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
                for name, path in paths.items():
                    checksum, size = hashlib.sha256(), 0
                    before = path.stat()
                    with path.open('rb') as source, bundle.open('videos/' + relative(name), 'w', force_zip64=True) as target:
                        while chunk := source.read(CHUNK):
                            if self.closed or record['status'] == 'cancelled':
                                raise InterruptedError()
                            target.write(chunk)
                            checksum.update(chunk)
                            size += len(chunk)
                            done += len(chunk)
                            record['progress'] = min(99, int(done / max(1, record['bytes']) * 100))
                    after = path.stat()
                    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                        raise ValueError('File berubah saat backup. Coba lagi setelah unduhan selesai.')
                    manifest['videos/' + name] = {'size': size, 'sha256': checksum.hexdigest()}
                bundle.writestr('manifest.json', json.dumps(manifest))
            with self.lock:
                if self.closed or record['status'] == 'cancelled':
                    raise InterruptedError()
                temporary.replace(record['path'])
                if os.name == 'posix':
                    record['path'].chmod(0o600)
                record.update(status='ready', progress=100, download_url=f"/api/backups/{record['id']}/download")
        except Exception as error:
            record.update(status='cancelled' if isinstance(error, InterruptedError) else 'failed',
                          error=str(error) if isinstance(error, ValueError) else 'Backup terhenti. Periksa ruang penyimpanan.')
        finally:
            temporary.unlink(missing_ok=True)
            with self.lock:
                self.pins.difference_update(paths.values())

    def cancel(self, key):
        with self.lock:
            record = self.records.get(key)
            if not record:
                raise ValueError('Backup tidak ditemukan.')
            if record['status'] == 'importing':
                raise ValueError('Impor sedang diterapkan. Tunggu sampai selesai.')
            try:
                record['path'].unlink(missing_ok=True)
            except OSError as error:
                raise ValueError('Arsip masih digunakan. Tunggu penyimpanan file selesai sebelum menghapusnya.') from error
            record['status'] = 'cancelled'

    def upload(self, stream, length):
        available = min(MAX_BYTES, max(0, shutil.disk_usage(self.root).free - 128 * CHUNK))
        if length and length > available:
            raise ValueError('Arsip terlalu besar atau ruang penyimpanan tidak cukup.')
        key = uuid.uuid4().hex
        path = self.root / (key + '.upload')
        try:
            with path.open('xb') as target:
                if os.name == 'posix':
                    path.chmod(0o600)
                size = 0
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    if size > available:
                        raise ValueError('Arsip terlalu besar atau ruang penyimpanan tidak cukup.')
                    target.write(chunk)
            metadata, members = self.inspect(path)
            record = {'id': key, 'kind': 'import', 'status': 'preview', 'progress': 0, 'created': time.time(),
                      'path': path, 'metadata': metadata, 'members': members,
                      'summary': {'scans': sum(r['kind'] == 'scan' for r in metadata['records']),
                                  'jobs': sum(r['kind'] == 'job' for r in metadata['records']),
                                  'playlists': len(metadata['playlists']), 'videos': len(members) - 1,
                                  'video_bytes': sum(v['size'] for k, v in members.items() if k != 'metadata.json'),
                                  'existing_records': sum(r['record']['id'] in {**self.manager.scans, **self.manager.jobs} for r in metadata['records'])}}
            with self.lock:
                self.records[key] = record
            return self.public(record)
        except Exception as error:
            path.unlink(missing_ok=True)
            if isinstance(error, ValueError):
                raise
            raise ValueError('Arsip ZIP rusak atau format backup tidak valid.') from error

    def inspect(self, path):
        with zipfile.ZipFile(path) as bundle:
            entries = bundle.infolist()
            if len(entries) > 100002:
                raise ValueError('Terlalu banyak file dalam arsip.')
            names, total = set(), 0
            for entry in entries:
                name = relative(entry.filename)
                if name.casefold() in names or entry.is_dir() or entry.flag_bits & 1 or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError('Arsip berisi duplikat, tautan, atau file terenkripsi.')
                names.add(name.casefold())
                total += entry.file_size
            if total > MAX_BYTES or any(bundle.getinfo(n).file_size > MAX_META for n in ('metadata.json', 'manifest.json')):
                raise ValueError('Isi arsip melebihi batas yang diizinkan.')
            members = json.loads(bundle.read('manifest.json'))
            if not isinstance(members, dict) or set(members) != {e.filename for e in entries} - {'manifest.json'} or 'metadata.json' not in members:
                raise ValueError('Daftar file backup tidak sesuai dengan arsip.')
            for name, info in members.items():
                if name != 'metadata.json' and not name.startswith('videos/'):
                    raise ValueError('Arsip berisi file yang tidak didukung.')
                if not isinstance(info, dict) or type(info.get('size')) is not int or info['size'] != bundle.getinfo(name).file_size or not re.fullmatch('[a-f0-9]{64}', str(info.get('sha256', ''))):
                    raise ValueError('Manifest backup tidak valid.')
            raw = bundle.read('metadata.json')
            if hashlib.sha256(raw).hexdigest() != members['metadata.json']['sha256']:
                raise ValueError('Metadata backup rusak.')
            metadata = json.loads(raw)
            self.validate(metadata)
            allowed = {relative(f.replace('\\', '/')) for row in metadata['records'] for item in row['record']['items'] for f in item.get('files', [])}
            if any(name[7:] not in allowed for name in members if name.startswith('videos/')):
                raise ValueError('File video tidak memiliki metadata unduhan.')
            return metadata, members

    def validate(self, data):
        if not isinstance(data, dict) or data.get('format') != 'ambil-backup' or data.get('version') != 1:
            raise ValueError('Gunakan arsip backup yang dibuat oleh Ambil.')
        for key in ('records', 'playlists', 'watch_progress', 'favorites'):
            if not isinstance(data.get(key), list) or len(data[key]) > 100000:
                raise ValueError('Metadata backup tidak valid.')
        def identity(value):
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_:\-]{1,160}', value):
                raise ValueError('Identitas metadata tidak valid.')
        seen = set()
        for row in data['records']:
            if not isinstance(row, dict) or row.get('kind') not in {'scan', 'job'} or not isinstance(row.get('record'), dict):
                raise ValueError('Data antrean tidak valid.')
            r = row['record']
            identity(r.get('id'))
            if r['id'] in seen:
                raise ValueError('Identitas antrean duplikat.')
            seen.add(r['id'])
            if not isinstance(r.get('items'), list) or len(r['items']) > 10000 or r.get('status') not in TERMINAL | {'paused'}:
                raise ValueError('Data antrean tidak valid.')
            if not isinstance(r.get('created'), (int, float)) or not math.isfinite(r['created']) or not isinstance(r.get('title'), str) or not isinstance(r.get('platform'), str):
                raise ValueError('Metadata antrean tidak lengkap.')
            r['auth'] = {'browser': 'none'}
            if row['kind'] == 'scan':
                source_url(r.get('url'))
            else:
                identity(r.get('scan_id'))
                if r.get('quality') not in QUALITY:
                    raise ValueError('Kualitas unduhan tidak valid.')
            ids = set()
            for item in r['items']:
                if not isinstance(item, dict):
                    raise ValueError('Metadata video tidak valid.')
                identity(item.get('id'))
                if item['id'] in ids:
                    raise ValueError('Identitas video duplikat.')
                ids.add(item['id'])
                source_url(item.get('url'))
                if not isinstance(item.get('title'), str) or not isinstance(item.get('files', []), list):
                    raise ValueError('Metadata video tidak lengkap.')
                for name in item.get('files', []):
                    relative(name.replace('\\', '/'))
        scans = {row['record']['id']: row['record'] for row in data['records'] if row['kind'] == 'scan'}
        jobs = {row['record']['id']: row['record'] for row in data['records'] if row['kind'] == 'job'}
        for job in jobs.values():
            if job['scan_id'] not in scans:
                raise ValueError('Sumber untuk antrean backup tidak ditemukan.')
        for key in ('playlists', 'watch_progress', 'favorites'):
            for r in data[key]:
                if not isinstance(r, dict):
                    raise ValueError('Metadata koleksi tidak valid.')
                identity(r.get('id'))
                if key == 'playlists':
                    if not isinstance(r.get('name'), str) or not isinstance(r.get('entries'), list) or len(r['entries']) > 10000:
                        raise ValueError('Playlist backup tidak valid.')
                    for e in r['entries']:
                        if not isinstance(e, dict) or e.get('kind') not in {'source', 'local'} or not isinstance(e.get('media'), dict):
                            raise ValueError('Entri playlist tidak valid.')
                        identity(e.get('id')); identity(e.get('item_id'))
                        identity(e.get('job_id') if e['kind'] == 'local' else e.get('scan_id'))
                        if type(e.get('index', 0)) is not int or e.get('index', 0) < 0:
                            raise ValueError('Indeks playlist tidak valid.')
                        source_url(e['media'].get('url'))
                        parent = (jobs if e['kind'] == 'local' else scans).get(e.get('job_id') if e['kind'] == 'local' else e.get('scan_id'))
                        item = next((i for i in parent['items'] if i['id'] == e['item_id']), None) if parent else None
                        if not item or e['kind'] == 'local' and e.get('index', 0) >= len(item.get('files', [])):
                            raise ValueError('Referensi playlist backup tidak ditemukan.')
                elif key == 'favorites':
                    source_url(r.get('url'))
                    if not isinstance(r.get('name'), str):
                        raise ValueError('Nama favorit tidak valid.')
                elif r.get('status') not in {'unwatched', 'in_progress', 'completed'} or any(not isinstance(r.get(k), (int, float)) or not 0 <= r[k] <= 2592000 for k in ('position', 'duration')):
                    raise ValueError('Progres tontonan tidak valid.')
        # Validate settings without changing the current installation.
        from collection import DEFAULTS, finite
        prefs = data.get('preferences')
        required_prefs = {'download_rate_mib', 'auto_resume', 'preload_next', 'cache_limit_mib', 'conversion_threads', 'player_rate', 'player_volume'}
        if not isinstance(prefs, dict) or set(prefs) - set(DEFAULTS) or not required_prefs.issubset(prefs):
            raise ValueError('Pengaturan backup tidak valid.')
        for k in ('auto_resume', 'preload_next'):
            if type(prefs[k]) is not bool:
                raise ValueError('Pengaturan backup tidak valid.')
        for k, low, high in [('download_rate_mib', 0, 1024), ('cache_limit_mib', 128, 102400), ('conversion_threads', 1, 2), ('player_rate', .5, 2), ('player_volume', 0, 1)]:
            finite(prefs[k], k, low, high)
        if type(prefs['conversion_threads']) is not int:
            raise ValueError('Batas thread tidak valid.')
        if 'max_concurrent_downloads' in prefs:
            finite(prefs['max_concurrent_downloads'], 'max_concurrent_downloads', 1, 3)
            if type(prefs['max_concurrent_downloads']) is not int:
                raise ValueError('Batas unduhan bersamaan tidak valid.')
        if 'folder_by_account' in prefs and type(prefs['folder_by_account']) is not bool:
            raise ValueError('Pengaturan folder backup tidak valid.')
        if 'theme' in prefs and prefs['theme'] not in {'system', 'light', 'dark'}:
            raise ValueError('Pengaturan tema backup tidak valid.')
        if 'video_meta' in data:
            if not isinstance(data['video_meta'], list) or len(data['video_meta']) > 100000:
                raise ValueError('Metadata tag/bintang backup tidak valid.')
            for r in data['video_meta']:
                if not isinstance(r, dict):
                    raise ValueError('Metadata tag/bintang tidak valid.')
                identity(r.get('id'))
                if type(r.get('starred', False)) is not bool or not isinstance(r.get('tags', []), list) or len(r.get('tags', [])) > 20:
                    raise ValueError('Metadata tag/bintang tidak valid.')

    def apply(self, key, restore_preferences=False):
        with self.manager.lock, self.lock:
            r = self.records.get(key)
            if not r or r['kind'] != 'import' or r['status'] != 'preview':
                raise ValueError('Unggah backup dan periksa ringkasannya terlebih dahulu.')
            if any(j['status'] not in TERMINAL | {'paused'} for j in self.manager.jobs.values()) or any(s['status'] not in TERMINAL for s in self.manager.scans.values()):
                raise ValueError('Jeda unduhan dan tunggu pemindaian selesai sebelum impor.')
            if any(x['status'] in {'queued', 'writing', 'importing'} for x in self.records.values()):
                raise ValueError('Tunggu operasi backup sebelumnya.')
            for row in r['metadata']['records']:
                opposite = self.manager.jobs if row['kind'] == 'scan' else self.manager.scans
                if row['record']['id'] in opposite:
                    raise ValueError('Identitas sumber dan antrean bertabrakan dengan data yang sudah ada.')
            needed = r['summary']['video_bytes']
            if needed + 64 * CHUNK > shutil.disk_usage(self.manager.download_dir).free:
                raise ValueError('Ruang folder unduhan tidak cukup untuk memulihkan video.')
            r['status'] = 'importing'
            self.pool.submit(self.restore, r, restore_preferences)
            return self.public(r)

    def restore(self, record, restore_preferences):
        stage = self.manager.download_dir / ('.ambil-import-' + record['id'])
        created = []
        try:
            stage.mkdir(mode=0o700)
            done, total = 0, max(1, record['summary']['video_bytes'])
            with zipfile.ZipFile(record['path']) as bundle:
                for name, info in record['members'].items():
                    if name == 'metadata.json':
                        continue
                    rel = relative(name[7:])
                    target = (self.manager.download_dir / rel).resolve()
                    if not target.is_relative_to(self.manager.download_dir) or target == self.manager.download_dir or any(p.is_symlink() for p in (self.manager.download_dir / rel).parents if p != self.manager.download_dir):
                        raise ValueError('Lokasi pemulihan video tidak aman.')
                    temporary = stage / rel
                    temporary.parent.mkdir(parents=True, exist_ok=True)
                    checksum = hashlib.sha256()
                    with bundle.open(name) as source, temporary.open('xb') as output:
                        while chunk := source.read(CHUNK):
                            if self.closed:
                                raise InterruptedError()
                            checksum.update(chunk)
                            output.write(chunk)
                            done += len(chunk)
                            record['progress'] = min(95, int(done / total * 95))
                    if checksum.hexdigest() != info['sha256']:
                        raise ValueError('Checksum video tidak cocok. Arsip mungkin rusak.')
                    if target.exists() and (not target.is_file() or digest(target) != info['sha256']):
                        raise ValueError('Ada file dengan nama sama tetapi isi berbeda. Impor dibatalkan tanpa menimpa file.')
            m, data = self.manager, record['metadata']
            with m.lock:
                if any(j['status'] not in TERMINAL | {'paused'} for j in m.jobs.values()) or any(s['status'] not in TERMINAL for s in m.scans.values()):
                    raise ValueError('Antrean kembali berjalan. Jeda dahulu, lalu impor ulang.')
                for temporary in stage.rglob('*'):
                    if not temporary.is_file():
                        continue
                    target = m.download_dir / temporary.relative_to(stage)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        # Exclusive creation prevents overwriting an external change.
                        with target.open('xb') as out, temporary.open('rb') as src:
                            created.append(target)
                            shutil.copyfileobj(src, out, CHUNK)
                    elif not target.is_file() or digest(target) != record['members']['videos/' + temporary.relative_to(stage).as_posix()]['sha256']:
                        raise ValueError('File tujuan berubah selama impor. Data yang sudah ada dipertahankan.')
                with sqlite3.connect(m.db_path, timeout=15) as db:
                    for row in data['records']:
                        db.execute('INSERT OR IGNORE INTO records VALUES (?,?,?)', (row['record']['id'], row['kind'], json.dumps(row['record'])))
                    for table in ('playlists', 'watch_progress', 'favorites'):
                        for value in data[table]:
                            db.execute(f'INSERT OR IGNORE INTO {table} VALUES (?,?)', (value['id'], json.dumps(value)))
                    for value in data.get('video_meta', []):
                        db.execute('INSERT OR IGNORE INTO video_meta VALUES (?,?)', (value['id'], json.dumps(value)))
                    if restore_preferences:
                        from collection import DEFAULTS
                        merged_prefs = {**DEFAULTS, **data['preferences']}
                        db.execute("INSERT OR REPLACE INTO preferences VALUES ('app',?)", (json.dumps(merged_prefs),))
                for row in data['records']:
                    (m.scans if row['kind'] == 'scan' else m.jobs).setdefault(row['record']['id'], row['record'])
                if restore_preferences:
                    from collection import DEFAULTS
                    m.collection.preferences = {**DEFAULTS, **data['preferences']}
                m.collection.invalidate()
            record.update(status='completed', progress=100)
            try:
                record['path'].unlink(missing_ok=True)
            except OSError:
                pass
        except Exception as error:
            for path in created:
                path.unlink(missing_ok=True)
            record.update(status='failed', error=str(error) if isinstance(error, ValueError) else 'Impor terhenti. Data yang sudah ada tetap tersimpan.')
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def close(self):
        self.closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)

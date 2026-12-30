from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from server import Manager, create_app
from worker import options

FIXTURE = Path(__file__).parent / 'fixture_worker.py'
VIDEO = Path(__file__).parent / 'assets' / 'preview.mp4'


class CollectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.m = Manager(self.root/'data', self.root/'videos', FIXTURE)
        self.app = create_app(manager=self.m)
        self.client = self.app.test_client()
        self.token = self.client.get('/api/state').json['token']
        self.seed()

    def seed(self):
        item = {'id':'video0','title':'Video contoh','url':'https://youtu.be/example','platform':'YouTube',
                'available':True,'duration':12,'upload_date':'2026-10-10','uploader':'Contoh','thumbnail':None}
        scan = {'id':'scan0','title':'Sumber contoh','platform':'YouTube','url':'https://youtube.com/playlist?list=PLexample',
                'created':1,'status':'completed','items':[deepcopy(item)],'auth':{'browser':'none'},'error':None}
        self.path = self.m.download_dir/'video.mp4'
        shutil.copyfile(VIDEO,self.path)
        local = {**item,'status':'completed','progress':100,'files':['video.mp4'],'error':None}
        job = {'id':'job0','scan_id':'scan0','title':'Sumber contoh','platform':'YouTube','created':2,'status':'completed',
               'items':[local],'auth':{'browser':'file','path':'/secret/cookies','cookie_id':'private-cookie'},'quality':'best','error':None}
        self.m.scans[scan['id']] = scan; self.m.jobs[job['id']] = job
        self.m.persist('scan',scan); self.m.persist('job',job)
        self.ref = {'kind':'local','job_id':'job0','item_id':'video0','index':0}
        self.source = {'kind':'source','scan_id':'scan0','item_id':'video0','index':0}
        self.m.collection.invalidate()

    def tearDown(self):
        self.m.close()
        self.temp.cleanup()

    def post(self,path,value=None):
        return self.client.post(path,json=value or {},headers={'X-App-Token':self.token})

    def wait(self, fn, predicate=lambda r:r['status'] in {'ready','completed','failed','cancelled'}):
        deadline = time.monotonic()+8
        while time.monotonic()<deadline:
            value = fn()
            if predicate(value):return value
            time.sleep(.02)
        self.fail('Background operation timed out')

    def export(self, videos=False):
        r=self.post('/api/backups',{'include_videos':videos})
        self.assertEqual(r.status_code,201,r.json)
        result=self.wait(lambda:self.m.backups.get(r.json['id']))
        self.assertEqual(result['status'],'ready',result)
        return self.m.backups.records[result['id']]['path'].read_bytes()

    def upload(self, raw):
        return self.client.post('/api/backups/import',data=raw,content_type='application/zip',headers={'X-App-Token':self.token})

    def change_zip(self, raw, change):
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            files={n:bundle.read(n) for n in bundle.namelist()}
        change(files)
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as bundle:
            for name,value in files.items():bundle.writestr(name,value)
        return out.getvalue()

    def test_watch_resumes_between_source_local_and_restart(self):
        r=self.post('/api/watch',{**self.source,'position':4,'duration':12,'session':'one','sequence':1})
        self.assertEqual(r.json['status'],'in_progress')
        self.assertEqual(self.post('/api/watch',self.ref).json['position'],4)
        self.m.close(); self.m=Manager(self.root/'data',self.root/'videos',FIXTURE)
        self.assertEqual(self.m.collection.watch(self.ref)['position'],4)
        self.assertEqual(self.m.state()['watch']['video0:0']['status'],'in_progress')

    def test_out_of_order_watch_writes_and_completion(self):
        for position,sequence in [(8,2),(3,1)]:
            self.post('/api/watch',{**self.ref,'position':position,'duration':12,'session':'one','sequence':sequence})
        self.assertEqual(self.post('/api/watch',self.ref).json['position'],8)
        r=self.post('/api/watch',{**self.ref,'position':11.5,'duration':12,'session':'one','sequence':3})
        self.assertEqual(r.json['status'],'completed')
        self.assertEqual(self.post('/api/watch',{**self.ref,'reset':True}).json['status'],'unwatched')
        for value in [-1,float('inf'),True]:
            self.assertEqual(self.post('/api/watch',{**self.ref,'position':value,'duration':12}).status_code,400)

    def test_preferences_persist_and_reject_invalid_limits(self):
        result=self.post('/api/preferences',{'download_rate_mib':2.5,'preload_next':False,'conversion_threads':1})
        self.assertEqual(result.json['download_rate_mib'],2.5)
        self.assertEqual(options({'rate_limit':2621440})['ratelimit'],2621440)
        for payload in [{'download_rate_mib':-1},{'conversion_threads':1.2},{'auto_resume':1},{'cache_limit_mib':1},{'unknown':True}]:
            self.assertEqual(self.post('/api/preferences',payload).status_code,400)
        self.m.close();self.m=Manager(self.root/'data',self.root/'videos',FIXTURE)
        self.assertFalse(self.m.collection.preferences['preload_next'])

    def test_library_filters_owned_missing_file_watch_and_duration(self):
        self.post('/api/watch',{**self.ref,'position':4,'duration':12})
        r=self.client.get('/api/library?downloaded=yes&watch=in_progress&account=Contoh&date_from=2026-10-01&min_duration=10').json
        self.assertEqual(r['total'],1)
        self.assertEqual(r['items'][0]['files'][0]['index'],0)
        self.assertEqual(self.client.get('/api/library?max_duration=5').json['total'],0)
        self.assertEqual(self.client.get('/api/library?min_duration=NaN').status_code,400)
        self.path.unlink();self.m.collection.invalidate()
        self.assertEqual(self.client.get('/api/library?downloaded=no').json['total'],1)
        self.assertEqual(self.m.collection.downloaded_ids(),set())

    def test_thumbnail_is_local_and_does_not_need_network(self):
        if not shutil.which('ffmpeg'): self.skipTest('FFmpeg unavailable')
        self.wait(lambda:self.client.get('/api/library').json['items'][0],lambda r:bool(r.get('thumbnail_url')))
        url=self.client.get('/api/library').json['items'][0]['thumbnail_url']
        result=self.client.get(url)
        self.assertEqual(result.status_code,200);self.assertEqual(result.mimetype,'image/jpeg');result.close()
        self.assertEqual(self.client.get('/api/library/thumbnails/../state.sqlite3').status_code,404)

    def test_favorites_deduplicate_and_delete(self):
        for _ in range(2):self.post('/api/favorites',{'url':'https://instagram.com/mindtrap.id/','name':'Mindtrap'})
        favorites=self.m.collection.rows('favorites')
        self.assertEqual(len(favorites),1)
        self.post(f"/api/favorites/{favorites[0]['id']}/delete")
        self.assertEqual(self.m.collection.rows('favorites'),[])

    def test_delete_keeps_carousel_indices_and_refuses_active_playback(self):
        second=self.m.download_dir/'second.mp4';shutil.copyfile(VIDEO,second)
        self.m.jobs['job0']['items'][0]['files'].append('second.mp4')
        playlist=self.m.playlists.change(None,{'name':'My list','entries':[{**self.ref,'index':1}]})
        playback=self.m.localplayback.prepare('job0','video0',0,direct=True)
        self.assertEqual(self.post('/api/library/delete',{'entries':[self.ref]}).status_code,400)
        self.m.localplayback.cancel(playback['id'])
        r=self.post('/api/library/delete',{'entries':[self.ref]})
        self.assertEqual(r.json['deleted'],1)
        self.assertTrue(second.is_file());self.assertFalse(self.path.exists())
        self.assertEqual(self.m.playlists.get(playlist['id'])['entries'][0]['index'],1)
        self.assertEqual(self.m.jobs['job0']['items'][0]['missing_files'],[0])
        self.assertEqual(self.m.localplayback.prepare('job0','video0',1,direct=True)['status'],'ready')

    def test_cache_cleanup_keeps_active_file_and_evicts_released_copy(self):
        playback=self.m.localplayback.prepare('job0','video0',0,force=True)
        result=self.wait(lambda:self.m.localplayback.get(playback['id']))
        self.assertEqual(result['status'],'ready',result)
        cache=self.m.localplayback.records[playback['id']]['target']
        self.assertTrue(cache.exists())
        self.m.localplayback.prune(clear=True);self.assertTrue(cache.exists())
        self.m.localplayback.cancel(playback['id'])
        self.m.localplayback.prune(clear=True);self.assertFalse(cache.exists())
        # An expired in-memory record must not return a dead stream.
        fresh=self.m.localplayback.prepare('job0','video0',0,direct=True)
        self.assertNotEqual(fresh['id'],playback['id'])

    def test_background_preparation_reused_by_foreground(self):
        first=self.m.localplayback.prepare('job0','video0',0,background=True)
        second=self.m.localplayback.prepare('job0','video0',0,direct=True)
        self.assertEqual(first['id'],second['id'])
        self.assertTrue(self.m.localplayback.records[first['id']]['active'])

    def test_pause_resume_same_job_retains_completed_and_ignores_stale_worker(self):
        job=self.m.jobs['job0'];job['status']='queued'
        job['items'].append({**deepcopy(job['items'][0]),'id':'test0','status':'queued','files':[]})
        job['auth']={'browser':'safari'}
        self.m.submit_job(job)
        self.wait(lambda:job,lambda r:r['items'][1]['status']=='downloading')
        old=self.m.runs[job['id']]
        self.assertEqual(self.post('/api/jobs/job0/pause').json['status'],'paused')
        job['auth']={'browser':'none'}
        self.assertEqual(self.post('/api/jobs/job0/resume').status_code,200)
        self.m.event('job','job0',{'event':'item_error','item_id':'test0','message':'stale'},old)
        result=self.wait(lambda:job,lambda r:r['status']=='completed')
        self.assertEqual(result['items'][0]['files'],['video.mp4'])
        self.assertIsNone(result['items'][1].get('error'))
        self.assertEqual(len(self.m.jobs),1)

    def test_metadata_backup_omits_credentials_and_merges_without_files(self):
        self.post('/api/watch',{**self.ref,'position':4,'duration':12})
        self.m.playlists.change(None,{'name':'My list','entries':[self.ref]})
        self.m.collection.favorite({'url':'https://instagram.com/mindtrap.id/','name':'Mindtrap'})
        raw=self.export()
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            metadata=bundle.read('metadata.json')
            self.assertNotIn(b'private-cookie',metadata);self.assertNotIn(b'/secret',metadata)
            self.assertEqual(bundle.namelist(),['metadata.json','manifest.json'])
        target=Manager(self.root/'destination',self.root/'destination-videos',FIXTURE)
        app=create_app(manager=target);client=app.test_client();token=client.get('/api/state').json['token']
        try:
            uploaded=client.post('/api/backups/import',data=raw,headers={'X-App-Token':token},content_type='application/zip').json
            client.post(f"/api/backups/{uploaded['id']}/apply",json={},headers={'X-App-Token':token})
            result=self.wait(lambda:target.backups.get(uploaded['id']))
            self.assertEqual(result['status'],'completed',result)
            self.assertEqual(len(target.playlists.all()),1)
            self.assertEqual(target.collection.watch(self.ref)['position'],4)
            self.assertEqual(target.collection.downloaded_ids(),set())
            self.assertEqual(target.jobs['job0']['auth'],{'browser':'none'})
        finally:target.close()

    def test_full_backup_roundtrip_verifies_bytes_and_preserves_existing_records(self):
        raw=self.export(True)
        original=self.path.read_bytes();self.path.unlink();self.m.collection.invalidate()
        uploaded=self.upload(raw);self.assertEqual(uploaded.status_code,201,uploaded.json)
        key=uploaded.json['id'];self.assertEqual(uploaded.json['summary']['videos'],1)
        self.m.jobs['job0']['title']='Keep current title'
        self.post(f'/api/backups/{key}/apply')
        result=self.wait(lambda:self.m.backups.get(key))
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(self.path.read_bytes(),original)
        self.assertEqual(self.m.jobs['job0']['title'],'Keep current title')

    def test_corrupt_video_rolls_back_without_changing_metadata(self):
        raw=self.export(True)
        raw=self.change_zip(raw,lambda files:files.__setitem__('videos/video.mp4',b'x'*len(files['videos/video.mp4'])))
        self.path.unlink();self.m.collection.invalidate()
        uploaded=self.upload(raw);self.assertEqual(uploaded.status_code,201,uploaded.json)
        key=uploaded.json['id'];self.post(f'/api/backups/{key}/apply')
        result=self.wait(lambda:self.m.backups.get(key))
        self.assertEqual(result['status'],'failed');self.assertIn('Checksum',result['error'])
        self.assertFalse(self.path.exists());self.assertEqual(len(self.m.jobs),1)

    def test_import_rejects_traversal_symlink_duplicate_and_unlisted_members(self):
        raw=self.export()
        for name in ['../escape','/absolute','C:/windows','videos/../escape','videos\\escape','extra.txt']:
            bad=self.change_zip(raw,lambda files:files.__setitem__(name,b'bad'))
            self.assertEqual(self.upload(bad).status_code,400,name)
        out=io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw)) as source,zipfile.ZipFile(out,'w') as target:
            for name in source.namelist():target.writestr(name,source.read(name))
            entry=zipfile.ZipInfo('videos/link');entry.external_attr=(0o120777 << 16);target.writestr(entry,b'/etc/passwd')
        self.assertEqual(self.upload(out.getvalue()).status_code,400)

    def test_import_conflict_does_not_overwrite_existing_file(self):
        raw=self.export(True);self.path.write_bytes(b'Keep this local file')
        uploaded=self.upload(raw).json;self.post(f"/api/backups/{uploaded['id']}/apply")
        result=self.wait(lambda:self.m.backups.get(uploaded['id']))
        self.assertEqual(result['status'],'failed')
        self.assertEqual(self.path.read_bytes(),b'Keep this local file')

    def test_import_requires_idle_downloads_and_csrf(self):
        uploaded=self.upload(self.export()).json
        self.m.jobs['job0']['status']='downloading'
        self.assertEqual(self.post(f"/api/backups/{uploaded['id']}/apply").status_code,400)
        self.assertEqual(self.client.post('/api/backups/import',data=b'bad').status_code,403)

    def test_failed_delete_rolls_back_already_moved_files(self):
        second=self.m.download_dir/'second.mp4';shutil.copyfile(VIDEO,second)
        self.m.jobs['job0']['items'][0]['files'].append('second.mp4')
        original=Path.rename
        def rename(path,target):
            if path==second:raise PermissionError('File locked by another player')
            return original(path,target)
        with patch.object(Path,'rename',rename):
            response=self.post('/api/library/delete',{'entries':[self.ref,{**self.ref,'index':1}]})
        self.assertEqual(response.status_code,400)
        self.assertTrue(self.path.exists());self.assertTrue(second.exists())
        self.assertNotIn('missing_files',self.m.jobs['job0']['items'][0])

    def test_upload_backup_can_exceed_json_request_limit(self):
        self.path.write_bytes(b'video-test'*(350000))
        self.m.collection.invalidate()
        raw=self.export(True)
        self.assertGreater(len(raw),2*1024*1024)
        response=self.upload(raw)
        self.assertEqual(response.status_code,201,response.json)
        self.assertEqual(self.post('/api/preferences',{'padding':'x'*(3*1024*1024)}).status_code,413)

    def test_ready_backup_survives_restart_and_can_be_deleted(self):
        self.export()
        key=next(iter(self.m.backups.records))
        self.m.close()
        self.m=Manager(self.root/'data',self.root/'videos',FIXTURE)
        create_app(manager=self.m)
        record=self.m.backups.get(key)
        self.assertEqual(record['status'],'ready')
        self.assertEqual(self.m.backups.all()[0]['id'],key)
        self.m.backups.cancel(key)
        self.assertEqual(self.m.backups.all(),[])
        self.assertFalse((self.m.data_dir/'backups'/f'{key}.zip').exists())

    def test_preview_uses_remaining_carousel_file_after_first_is_removed(self):
        second=self.m.download_dir/'second.mp4';shutil.copyfile(VIDEO,second)
        self.m.jobs['job0']['items'][0]['files'].append('second.mp4')
        self.post('/api/library/delete',{'entries':[self.ref]})
        self.assertEqual(self.m.playback.local_copy('video0'),'/api/jobs/job0/items/video0/media/1')

    def test_auto_resume_is_opt_in_and_runs_recovered_job(self):
        job=self.m.jobs['job0'];job['items'][0].update(id='test0',files=[],status='downloading');job['status']='downloading';job['auth']={'browser':'none'}
        self.m.persist('job',job)
        self.m.collection.save_preferences({'auto_resume':True})
        self.m.close();self.m=Manager(self.root/'data',self.root/'videos',FIXTURE)
        self.assertEqual(self.m.jobs['job0']['status'],'paused')
        create_app(manager=self.m)
        result=self.wait(lambda:self.m.jobs['job0'])
        self.assertEqual(result['status'],'completed',result)

    def test_cancel_before_backup_worker_starts_does_not_publish_archive(self):
        with patch.object(self.m.backups.pool,'submit'):
            result=self.m.backups.start(True)
        record=self.m.backups.records[result['id']]
        metadata=self.m.backups.snapshot()
        self.m.backups.cancel(result['id'])
        self.m.backups.write(record,metadata,{'video.mp4':self.path})
        self.assertEqual(record['status'],'cancelled')
        self.assertFalse(record['path'].exists())
        self.assertFalse(self.m.backups.reading(self.path))

    def test_delete_cleans_up_complete_marker_and_empty_item_folder(self):
        folder=self.m.download_dir/'YouTube'/'video1-720'
        folder.mkdir(parents=True)
        media=folder/'clip.mp4'
        shutil.copyfile(VIDEO,media)
        marker=folder/'.complete.json'
        marker.write_text('["clip.mp4"]')
        self.m.jobs['job0']['items'].append({
            'id':'video1','title':'Clip','url':'https://youtu.be/example1','platform':'YouTube',
            'available':True,'status':'completed','progress':100,'files':['YouTube/video1-720/clip.mp4'],'error':None
        })
        self.m.collection.invalidate()
        r=self.post('/api/library/delete',{'entries':[{'kind':'local','job_id':'job0','item_id':'video1','index':0}]})
        self.assertEqual(r.status_code,200)
        self.assertFalse(media.exists())
        self.assertFalse(marker.exists())
        self.assertFalse(folder.exists())

    def test_max_concurrent_downloads_preference_and_sqlite_wal(self):
        res=self.post('/api/preferences',{'max_concurrent_downloads':2})
        self.assertEqual(res.status_code,200)
        self.assertEqual(res.json['max_concurrent_downloads'],2)
        self.assertEqual(self.post('/api/preferences',{'max_concurrent_downloads':5}).status_code,400)
        with sqlite3.connect(self.m.db_path) as db:
            mode=db.execute('PRAGMA journal_mode').fetchone()[0]
        self.assertEqual(mode.lower(),'wal')

    def test_video_meta_star_tags_filter_and_backup_roundtrip(self):
        r=self.post('/api/library/meta',{'item_id':'video0','starred':True,'tags':['Referensi','ide konten','referensi'],'note':'Bagus untuk intro'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json['tags'],['Referensi','ide konten'])
        lib=self.client.get('/api/library?starred=yes&tag=Referensi').json
        self.assertEqual(lib['total'],1)
        self.assertTrue(lib['items'][0]['starred'])
        self.assertEqual(lib['items'][0]['note'],'Bagus untuk intro')
        self.assertEqual(self.client.get('/api/library?tag=tidakada').json['total'],0)
        self.post('/api/preferences',{'folder_by_account':True,'theme':'dark'})
        raw=self.export()
        target=Manager(self.root/'dest-meta',self.root/'dest-meta-videos',FIXTURE)
        app=create_app(manager=target);client=app.test_client();token=client.get('/api/state').json['token']
        try:
            up=client.post('/api/backups/import',data=raw,headers={'X-App-Token':token},content_type='application/zip').json
            client.post(f"/api/backups/{up['id']}/apply",json={'restore_preferences':True},headers={'X-App-Token':token})
            self.wait(lambda:target.backups.get(up['id']))
            self.assertTrue(target.collection.meta_summary()['video0']['starred'])
            self.assertEqual(target.collection.preferences['theme'],'dark')
            self.assertTrue(target.collection.preferences['folder_by_account'])
        finally:
            target.close()

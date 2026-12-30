"""Check a relocated native bundle; optionally exercise its real HTTP server.

python deploy/smoke_offline.py dist/Ambil-<OS>-<CPU> [--no-http]
Runs entirely against a generated local video, without social accounts or internet.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen


def smoke(bundle, no_http=False):
    with tempfile.TemporaryDirectory(prefix='ambil-portable-') as temp:
        root = Path(temp)/'Ambil Offline Test with spaces'
        shutil.copytree(bundle,root)
        executable = root/'runtime'/('python.exe' if os.name=='nt' else 'bin/python3')
        environment = dict(os.environ, PYTHONHOME=str(root/'runtime'), PYTHONPATH=str(root/'vendor'),
                           PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1', LD_LIBRARY_PATH=str(root/'native'),
                           PATH=str(root/'tools')+os.pathsep+(os.environ.get('SystemRoot',r'C:\Windows')+'\\System32' if os.name=='nt' else '/usr/bin:/bin'))
        subprocess.run([str(executable),'-s',str(root/'offline.py'),'--check','--verify'],env=environment,cwd=temp,check=True,timeout=420)
        if no_http:
            print('PASS: relocated bundle, checksums, native tools, codecs, HTTP Range through Flask; HTTP listener not requested.')
            return
        data, videos = root/'smoke-data', root/'smoke-videos'
        data.mkdir();videos.mkdir()
        fixture=root/'tests/assets/preview-av1.mp4'
        shutil.copy2(fixture,videos/'local.mp4')
        item={'id':'clip','title':'Local fixture','url':'https://youtu.be/fixture','platform':'YouTube','available':True,
              'status':'completed','files':['local.mp4'],'duration':1,'progress':100}
        scan={'id':'scan','title':'Offline test','platform':'YouTube','url':'https://youtube.com/playlist?list=PLfixture',
              'status':'completed','created':1,'items':[item],'auth':{'browser':'none'}}
        job={'id':'job','scan_id':'scan','title':'Offline test','platform':'YouTube','status':'completed','created':1,
             'quality':'best','items':[item],'auth':{'browser':'none'}}
        with sqlite3.connect(data/'state.sqlite3') as db:
            db.execute('CREATE TABLE records (id TEXT PRIMARY KEY,kind TEXT,data TEXT)')
            for kind,record in [('scan',scan),('job',job)]:
                db.execute('INSERT INTO records VALUES (?,?,?)',(record['id'],kind,json.dumps(record)))
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
        log_path=root/'smoke-server.log'
        with log_path.open('wb') as log:
            process=subprocess.Popen([str(executable),'-s',str(root/'offline.py'),'--no-browser','--port',str(port),
                '--data-dir',str(data),'--download-dir',str(videos)],env=environment,cwd=temp,stdout=log,stderr=log)
            token=''
            def request(path,payload=None,headers=None):
                raw=json.dumps(payload).encode() if payload is not None else None
                req=Request(f'http://127.0.0.1:{port}'+path,data=raw,headers={'Content-Type':'application/json','X-App-Token':token,**(headers or {})})
                with urlopen(req,timeout=30) as response:
                    value=response.read()
                    return response.status, json.loads(value) if response.headers.get_content_type()=='application/json' else value
            try:
                deadline=time.monotonic()+45
                while time.monotonic()<deadline:
                    if process.poll() is not None:raise AssertionError('Server exited before ready: '+log_path.read_text(errors='replace')[-2000:])
                    try:
                        _,state=request('/api/state');token=state['token'];break
                    except (URLError,OSError):time.sleep(.2)
                else:raise AssertionError('HTTP readiness timed out')
                assert state['api_version']>=3
                request('/api/preferences',{'player_rate':1.5})
                _,watch=request('/api/watch',{'kind':'local','job_id':'job','item_id':'clip','position':.4,'duration':1})
                assert watch['status']=='in_progress'
                _,library=request('/api/library?downloaded=yes');assert library['total']==1
                _,playlist=request('/api/playlists',{'name':'Offline list','entries':[{'kind':'local','job_id':'job','item_id':'clip','index':0}]})
                assert len(playlist['entries'])==1
                _,player=request('/api/jobs/job/items/clip/playback',{'direct':True})
                code,value=request(player['stream_url'],headers={'Range':'bytes=0-31'})
                assert code==206 and value==fixture.read_bytes()[:32]
                _,player=request('/api/jobs/job/items/clip/playback',{'force':True})
                deadline=time.monotonic()+90
                while player['status'] in {'queued','preparing','converting'} and time.monotonic()<deadline:
                    time.sleep(.2);_,player=request('/api/local-playback/'+player['id'])
                assert player['status']=='ready' and player['converted'],player
                code,value=request(player['stream_url'],headers={'Range':'bytes=0-31'});assert code==206 and len(value)==32
                request('/api/local-playback/'+player['id']+'/cancel',{})
                _,backup=request('/api/backups',{'include_videos':True})
                deadline=time.monotonic()+30
                while backup['status'] in {'queued','writing'} and time.monotonic()<deadline:
                    time.sleep(.1);_,backup=request('/api/backups/'+backup['id'])
                assert backup['status']=='ready',backup
                code,value=request(backup['download_url']);assert code==200 and value.startswith(b'PK')
                request('/api/backups/'+backup['id']+'/cancel',{})
                print('PASS: relocated native bundle, real WSGI HTTP, preferences, watch history, library, playlist, Range, AV1 conversion and full backup; no internet used.')
            finally:
                process.terminate()
                try:process.wait(timeout=20)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=10)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle',type=Path)
    parser.add_argument('--no-http',action='store_true',help='For environments that cannot open local sockets')
    args=parser.parse_args()
    smoke(args.bundle.resolve(),args.no_http)

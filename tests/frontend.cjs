// Optional DOM integration check. Install jsdom or set AMBIL_JSDOM to an existing module path.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM, VirtualConsole} = require(process.env.AMBIL_JSDOM || 'jsdom');
const root = path.resolve(__dirname, '..');
const errors = [];
const consoleOutput = new VirtualConsole();
consoleOutput.on('jsdomError', error => errors.push(error.message));
const dom = new JSDOM(fs.readFileSync(path.join(root,'static/index.html'),'utf8'), {
  url:'http://127.0.0.1:8765/',runScripts:'outside-only',pretendToBeVisual:true,virtualConsole:consoleOutput,
});
const {window} = dom;
const youtubeEvents = [];
window.YT = {Player:function(id,options){youtubeEvents.push(options.events);this.destroy=()=>window.document.getElementById(id)?.remove();}};
let pauses=0, rejectNextPlay=false;
window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
window.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new window.Event('close'));};
window.HTMLMediaElement.prototype.pause=function(){pauses++;};
window.HTMLMediaElement.prototype.load=function(){};
window.HTMLMediaElement.prototype.play=function(){if(rejectNextPlay){rejectNextPlay=false;return Promise.reject(Object.assign(new Error('Unsupported codec'),{name:'NotSupportedError'}));}this.dispatchEvent(new window.Event('playing'));return Promise.resolve();};
const server = {
  token:'test-token',scans:[],jobs:[],playlists:[],api_version:4,watch:{},favorites:[],downloaded_ids:[],preferences:{player_rate:1,player_volume:1,preload_next:true},download_dir:'/tmp/ambil-test/downloads',
  engine:{versions:{'yt-dlp':'2026.11.01',instaloader:'4.16'},ffmpeg:true,javascript:true},
};
window.confirm=()=>true;
const calls = [];
let previewNumber=0, failNextJob=false, holdPreview=false, releasePreview;
let localNumber=0, failNextLocal404=false;
window.fetch = async (url, options={}) => {
  const payload = options.body ? JSON.parse(options.body) : undefined;
  calls.push({url,payload,headers:options.headers});
  let result = server;
  if (url === '/api/scans') {
    const scan = {id:'scan1',title:'Playlist uji',platform:'YouTube',url:payload.url,status:'completed',created:Date.now()/1000,date_from:payload.date_from,date_to:payload.date_to,items:[
      {id:'v1',title:'<img src=x onerror=alert(1)>',platform:'YouTube',url:'https://youtu.be/test1',duration:65,available:true},
      {id:'v2',title:'Video kedua',platform:'YouTube',url:'https://youtu.be/test2',duration:120,available:true},
      {id:'v3',title:'Video privat',platform:'YouTube',url:'https://youtu.be/test3',available:false},
    ]};
    server.scans=[scan]; result=scan;
  }
  if (url === '/api/jobs') {
    if (failNextJob) { failNextJob=false; return {ok:false,json:async()=>({error:'Kegagalan antrean uji'})}; }
    const job={id:'job1',scan_id:'scan1',title:'Playlist uji',platform:'YouTube',quality:payload.quality,status:'queued',created:Date.now()/1000,
      items:server.scans[0].items.filter(item=>payload.item_ids.includes(item.id)).map(item=>({...item,status:'queued',progress:0,files:[]}))};
    server.jobs=[job]; result=job;
  }
  if (url === '/api/previews') {
    const id=`preview${++previewNumber}`;
    const existing=server.jobs.find(job=>job.items.some(item=>item.id===payload.item_id && item.status==='completed'));
    result=existing ? {id,status:'ready',kind:'local',stream_url:`/api/jobs/${existing.id}/items/${payload.item_id}/media/0`,download_url:`/api/jobs/${existing.id}/items/${payload.item_id}/media/0?download=1`} : payload.item_id==='v1' ? {id,status:'ready',kind:'embed',embed_url:'https://www.youtube-nocookie.com/embed/M7lc1UVf-VE?autoplay=1'} : {id,status:'ready',kind:'stream',stream_url:`/api/previews/${id}/stream`};
    if (holdPreview) await new Promise(resolve=>{releasePreview=resolve;});
  }
  if (/^\/api\/previews\/.+\/cancel$/.test(url)) result={ok:true};
  if (/^\/api\/jobs\/[^/]+\/items\/[^/]+\/playback$/.test(url)) {
    if(failNextLocal404){failNextLocal404=false;return {ok:false,status:404,json:async()=>({error:'Halaman tidak ditemukan'})};}
    const id=`local${++localNumber}`;
    result={id,status:'ready',progress:100,converted:!!payload.force,stream_url:`/api/local-playback/${id}/stream`};
  }
  if (/^\/api\/local-playback\/.+\/cancel$/.test(url)) result={ok:true};
  if(url==='/api/playlists' || /^\/api\/playlists\/[^/]+\/edit$/.test(url)) {
    const id=url==='/api/playlists' ? `playlist${server.playlists.length+1}` : url.split('/')[3];
    const list=server.playlists.find(p=>p.id===id)||{id,name:payload.name,entries:[]};
    if(payload.name)list.name=payload.name;
    for(const ref of payload.entries||[]) {
      if(list.entries.some(e=>e.kind===ref.kind&&e.item_id===ref.item_id&&e.job_id===ref.job_id&&e.scan_id===ref.scan_id&&e.index===ref.index))continue;
      const record=(ref.kind==='local'?server.jobs:server.scans).find(r=>r.id===(ref.job_id||ref.scan_id));
      list.entries.push({...ref,id:`entry${list.entries.length+1}`,media:record.items.find(i=>i.id===ref.item_id)});
    }
    server.playlists=[list,...server.playlists.filter(p=>p.id!==id)];result=list;
  }
  if(/^\/api\/playlists\/[^/]+\/order$/.test(url)) {const list=server.playlists.find(p=>p.id===url.split('/')[3]);list.entries=payload.ids.map(id=>list.entries.find(e=>e.id===id));result=list;}
  if(/^\/api\/playlists\/[^/]+\/items\/[^/]+\/remove$/.test(url)) {const list=server.playlists.find(p=>p.id===url.split('/')[3]);list.entries=list.entries.filter(e=>e.id!==url.split('/')[5]);result=list;}
  if(/^\/api\/playlists\/[^/]+\/delete$/.test(url)) {server.playlists=server.playlists.filter(p=>p.id!==url.split('/')[3]);result={ok:true};}
  if(url==='/api/preferences'){Object.assign(server.preferences,payload);result=server.preferences;}
  if(url==='/api/watch') {const key=`${payload.item_id}:${payload.index||0}`;if(payload.position!==undefined)server.watch[key]={position:payload.position,duration:payload.duration,status:payload.completed?'completed':'in_progress'};result=server.watch[key]||{position:0,duration:0,status:'unwatched'};}
  if(url==='/api/favorites'){const favorite={id:'fav1',name:payload.name,url:payload.url,platform:'YouTube'};server.favorites=[favorite];result=favorite;}
  if(/^\/api\/favorites\/[^/]+\/delete$/.test(url)){server.favorites=[];result={ok:true};}
  if(/^\/api\/jobs\/[^/]+\/(pause|resume)$/.test(url)){const job=server.jobs.find(j=>j.id===url.split('/')[3]);job.status=url.endsWith('/pause')?'paused':'queued';result=job;}
  if(url.startsWith('/api/library?')) {const params=new URL(url,'http://localhost').searchParams;let items=server.jobs.flatMap(job=>job.items.filter(i=>i.status==='completed').map(item=>({...item,downloaded:true,watch:server.watch[`${item.id}:0`]||{status:'unwatched'},files:item.files.map((name,index)=>({kind:'local',job_id:job.id,item_id:item.id,index,relative:name,name,bytes:1024})),source_ref:{kind:'source',scan_id:'scan1',item_id:item.id}})));if(params.get('q'))items=items.filter(i=>i.title.includes(params.get('q')));result={items,total:items.length,accounts:[],platforms:['YouTube']};}
  if(url==='/api/library/delete'){for(const ref of payload.entries){server.jobs.find(j=>j.id===ref.job_id).items.find(i=>i.id===ref.item_id).status='deleted';}result={deleted:payload.entries.length,bytes:1024};}
  if(url==='/api/storage')result={video_count:2,file_count:2,video_bytes:2048,disk_free:1073741824,disk_total:2147483648,playback_bytes:1024,cache_limit_bytes:2147483648,thumbnail_bytes:64,backup_bytes:0};
  if(url==='/api/storage/clear-cache')result={removed_bytes:1024,remaining_bytes:0,thumbnails:2};
  if(url==='/api/backups')result={id:'backup1',status:'queued'};
  if(url==='/api/backups/backup1')result={id:'backup1',kind:'export',status:'ready',progress:100,download_url:'/api/backups/backup1/download'};
  if(url==='/api/backups/backup1/cancel')result={ok:true};
  return {ok:true,json:async()=>JSON.parse(JSON.stringify(result))};
};
const tick = () => new Promise(resolve=>setImmediate(resolve));
const $ = selector => window.document.querySelector(selector);
const click = selector => {assert.ok($(selector),`Missing ${selector}`);$(selector).click();};

(async()=>{
  try {
    window.eval(fs.readFileSync(path.join(root,'static/app.js'),'utf8') + '\n;globalThis.__testRefresh = refresh;');
    await tick();
    assert.match($('#scan-results').textContent,/Daftar video/);
    assert.equal($('#scan-button').disabled,false);
    server.engine.setup={status:'installing',message:'Mesin unduhan sedang dipasang.'};
    await window.__testRefresh();
    assert.equal($('#scan-button').disabled,true);
    assert.match($('#engine-notice').textContent,/sedang dipasang/);
    server.engine.setup={status:'failed',message:'Pemasangan mesin belum berhasil.'};
    await window.__testRefresh();
    assert.equal($('#connection').textContent.trim(),'Berjalan lokal');
    assert.equal($('#scan-button').disabled,false);
    server.engine.setup={status:'ready',message:'Mesin siap.'};
    await window.__testRefresh();
    $('#source-url').value='https://www.youtube.com/watch?v=test1&list=PLTEST';
    $('#source-url').dispatchEvent(new window.Event('input',{bubbles:true}));
    click('[data-mode="single"]');
    assert.match($('#url-hint').textContent,/playlist diabaikan/);
    $('#scan-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));
    await tick(); await tick();
    const scanCall=calls.find(call=>call.url==='/api/scans');
    assert.equal(scanCall.payload.mode,'single');
    assert.equal(scanCall.headers['X-App-Token'],'test-token');
    assert.equal(window.document.querySelectorAll('[data-item]').length,3);
    assert.equal($('#selection-number').textContent,'2');
    assert.equal(window.document.querySelectorAll('[onerror]').length,0,'Source titles must be escaped');
    assert.match($('#scan-results').textContent,/<img src=x/);
    click('button.preview-button[data-media="v1"]');
    await tick(); await tick();
    assert.equal($('#player-dialog').open,true);
    assert.match($('#source-player').src,/youtube-nocookie\.com\/embed\/M7lc1UVf-VE/);
    assert.equal($('#source-player').getAttribute('referrerpolicy'),'strict-origin-when-cross-origin');
    assert.equal(calls.filter(call=>call.url==='/api/jobs').length,0,'Preview must not start a download');
    click('[data-action="close-player"]');
    assert.equal($('#source-player').getAttribute('src'),null);
    assert.equal($('#player-dialog').open,false);
    click('button.preview-button[data-media="v2"]');
    await tick(); await tick();
    assert.match($('#video-player').getAttribute('src'),/^\/api\/previews\/.+\/stream$/);
    assert.equal($('#video-player').controls,true);
    $('#video-player').dispatchEvent(new window.Event('error'));
    assert.equal($('#player-retry').classList.contains('hidden'),false);
    click('[data-action="retry-preview"]');
    await tick(); await tick();
    assert.equal($('#video-player').classList.contains('hidden'),false);
    click('[data-action="close-player"]');
    assert.equal($('#video-player').getAttribute('src'),null);
    assert.ok(calls.some(call=>/\/api\/previews\/.+\/cancel$/.test(call.url)));
    click('[data-item="v1"]');
    assert.equal($('#selection-number').textContent,'1');
    assert.equal($('#select-all').indeterminate,true);
    click('#select-all');
    assert.equal($('#selection-number').textContent,'2');
    $('#video-filter').value='kedua';
    $('#video-filter').dispatchEvent(new window.Event('input',{bubbles:true}));
    assert.equal(window.document.querySelectorAll('.video-row').length,1);
    $('#quality').value='720';
    click('#download-selected');
    await tick(); await tick();
    const jobCall=calls.find(call=>call.url==='/api/jobs');
    assert.deepEqual(jobCall.payload.item_ids,['v1','v2']);
    assert.equal(jobCall.payload.quality,'720');
    assert.equal($('#view-queue').classList.contains('hidden'),false);
    assert.match($('#queue-list').textContent,/Menunggu/);
    server.jobs[0].status='completed';
    server.jobs[0].items.forEach(item=>Object.assign(item,{status:'completed',progress:100,files:[`${item.id}.mp4`]}));
    await window.__testRefresh();
    assert.equal($('#view-history').classList.contains('hidden'),false);
    assert.ok($('#history-list a[href="/api/jobs/job1/zip"]'));
    assert.equal($('#stat-completed').textContent,'2');
    rejectNextPlay=true;
    click('#history-list button[data-action="play-local"][data-media="v1"]');
    await tick(); await tick();
    assert.equal($('#player-dialog').open,true);
    assert.match($('#video-player').getAttribute('src'),/^\/api\/local-playback\/.+\/stream$/);
    assert.ok(calls.some(call=>/\/playback$/.test(call.url)&&call.payload.force===true),'Unsupported local codec must automatically prepare a compatible copy');
    assert.equal($('#player-save').getAttribute('href'),'/api/jobs/job1/items/v1/media/0?download=1');
    assert.equal($('#player-download').classList.contains('hidden'),true);
    $('#player-speed').value='1.5';
    $('#player-speed').dispatchEvent(new window.Event('change',{bubbles:true}));
    assert.equal($('#video-player').playbackRate,1.5);
    click('[data-action="close-player"]');
    assert.ok(pauses>0,'Closing a player must stop playback');
    server.jobs[0].items[0].files.push('v1-second.mp4');
    await window.__testRefresh();
    click('#history-list button[data-action="play-local"][data-media="v1"]');
    await tick(); await tick();
    assert.equal($('#player-file-field').classList.contains('hidden'),false);
    assert.equal(calls.filter(call=>/\/playback$/.test(call.url)).at(-1).payload.direct,true,'First play must try the local file without transcoding');
    $('#player-file').value='1';
    $('#player-file').dispatchEvent(new window.Event('change',{bubbles:true}));
    await tick(); await tick();
    assert.match($('#video-player').getAttribute('src'),/^\/api\/local-playback\/.+\/stream$/);
    assert.equal(calls.filter(call=>/\/playback$/.test(call.url)).at(-1).payload.index,1);
    click('[data-action="close-player"]');
    click('button.nav-button[data-view="download"]');
    $('#video-filter').value='';
    $('#video-filter').dispatchEvent(new window.Event('input',{bubbles:true}));
    click('button.preview-button[data-media="v1"]');
    await tick(); await tick();
    assert.equal($('#player-mode').textContent,'FILE TERSIMPAN');
    assert.match($('#video-player').getAttribute('src'),/^\/api\/local-playback\/.+\/stream$/);
    click('[data-action="close-player"]');
    failNextLocal404=true;
    click('button.preview-button[data-media="v1"]');
    await tick(); await tick();
    assert.match($('#player-status').textContent,/server.*Ctrl\+C/);
    assert.equal($('#video-player').getAttribute('src'),null,'Old server must show a restart instruction rather than a codec error');
    click('[data-action="close-player"]');
    click('[data-view="settings"]');
    $('#browser-session').value='firefox';
    click('#save-settings');
    assert.equal(JSON.parse(window.localStorage.getItem('ambil-settings')).browser,'firefox');
    click('[data-action="example"]');
    assert.equal($('#source-url').value,'https://www.instagram.com/mindtrap.id/');
    assert.equal($('#view-download').classList.contains('hidden'),false);
    server.jobs=[];
    await window.__testRefresh();
    click('button.preview-button[data-media="v2"]');
    await tick(); await tick();
    failNextJob=true;
    click('#player-download');
    await tick(); await tick();
    assert.equal($('#player-download').disabled,false,'Failed download request must allow retry');
    click('#player-download');
    await tick(); await tick();
    assert.deepEqual(calls.filter(call=>call.url==='/api/jobs').at(-1).payload.item_ids,['v2']);
    assert.equal($('#player-download').disabled,true);
    assert.match($('#player-download').textContent,/Ditambahkan ke antrean/);
    assert.equal($('#player-dialog').open,true,'Adding a download must not stop the preview');
    click('[data-action="close-player"]');
    holdPreview=true;
    click('button.preview-button[data-media="v1"]');
    click('[data-action="close-player"]');
    releasePreview();
    await tick(); await tick();
    holdPreview=false;
    assert.equal($('#player-dialog').open,false);
    assert.equal($('#source-player').getAttribute('src'),null,'Late preview response must not reopen the player');
    click('[data-action="close-player"]');
    server.jobs=[{id:'localjob',title:'Koleksi lokal',platform:'YouTube',quality:'720',status:'completed',created:Date.now()/1000,
      items:server.scans[0].items.slice(0,2).map(item=>({...item,status:'completed',files:[`${item.id}.mp4`]}))}];
    await window.__testRefresh();click('[data-view="history"]');
    click('#history-list [data-action="play-job"]');await tick();await tick();
    assert.equal($('#player-position').textContent,'1 / 2');
    $('#video-player').dispatchEvent(new window.Event('ended'));await tick();await tick();
    assert.equal($('#player-position').textContent,'2 / 2');
    assert.equal($('#player-title').textContent,'Video kedua');
    $('#player-autoplay').checked=false;
    $('#video-player').dispatchEvent(new window.Event('ended'));await tick();
    assert.equal($('#player-position').textContent,'2 / 2','Autoplay can be disabled');
    $('#player-autoplay').checked=true;$('#player-repeat').checked=true;
    $('#video-player').dispatchEvent(new window.Event('ended'));await tick();await tick();
    assert.equal($('#player-position').textContent,'1 / 2','Repeat must wrap to the first local video');
    $('#player-shuffle').checked=true;$('#player-shuffle').dispatchEvent(new window.Event('change'));
    assert.equal($('#player-title').textContent,'<img src=x onerror=alert(1)>','Shuffle must keep current playback');
    $('#player-shuffle').checked=false;$('#player-shuffle').dispatchEvent(new window.Event('change'));
    click('#player-next');await tick();await tick();assert.equal($('#player-position').textContent,'2 / 2');
    click('#player-prev');await tick();await tick();assert.equal($('#player-position').textContent,'1 / 2');
    click('[data-action="close-player"]');server.jobs=[];await window.__testRefresh();click('[data-view="download"]');
    click('[data-action="play-scan"]');await tick();await tick();
    assert.equal($('#player-position').textContent,'1 / 2','Unavailable source videos must not enter the play queue');
    assert.match($('#source-player').src,/enablejsapi=1/);
    const events=youtubeEvents.at(-1);assert.ok(events,'YouTube playlists must use the official player API');
    events.onStateChange({data:0});await tick();await tick();
    assert.equal($('#player-position').textContent,'2 / 2','YouTube ended must advance to the next source');
    click('[data-action="close-player"]');events.onStateChange({data:0});await tick();assert.equal($('#player-dialog').open,false);
    $('#select-all').checked=true;$('#select-all').dispatchEvent(new window.Event('change',{bubbles:true}));
    click('[data-action="add-selected-playlist"]');$('#playlist-name').value='Campuran <aman>';
    $('#playlist-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    assert.equal(server.playlists[0].entries.length,2);assert.equal($('#playlist-dialog').open,false);
    click('[data-view="playlists"]');assert.match($('#playlist-list').textContent,/Campuran <aman>/);
    click('#playlist-list [data-action="move-playlist-entry"][data-index="1"][data-direction="-1"]');await tick();await tick();
    assert.equal(server.playlists[0].entries[0].item_id,'v2');
    click('#playlist-list [data-action="rename-playlist"]');$('#playlist-name').value='Belajar';
    $('#playlist-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    assert.equal(server.playlists[0].name,'Belajar');
    click('#playlist-list [data-action="play-playlist"]');await tick();await tick();
    assert.equal($('#player-title').textContent,'Video kedua');assert.equal($('#player-position').textContent,'1 / 2');
    click('[data-action="close-player"]');
    click('#playlist-list [data-action="remove-playlist-entry"]');await tick();await tick();
    assert.equal(server.playlists[0].entries.length,1);
    server.scans[0].items[0].upload_date='2026-11-03';server.scans[0].items[1].upload_date='2023-03-01';
    await window.__testRefresh();click('[data-view="download"]');
    $('#video-sort').value='oldest';$('#video-sort').dispatchEvent(new window.Event('change',{bubbles:true}));
    assert.deepEqual([...window.document.querySelectorAll('.video-row [data-item]')].map(e=>e.dataset.item),['v2','v1','v3']);
    assert.match($('#scan-results').textContent,/Diunggah.*2023/);
    click('[data-action="play-selected"]');await tick();await tick();
    assert.equal($('#player-title').textContent,'Video kedua','Playback must use the selected date order');
    click('[data-action="close-player"]');click('#download-selected');await tick();await tick();
    assert.deepEqual(calls.filter(call=>call.url==='/api/jobs').at(-1).payload.item_ids,['v2','v1'],'Downloads must use the selected date order');
    click('[data-view="download"]');$('#date-preset').value='old';$('#date-preset').dispatchEvent(new window.Event('change'));
    assert.equal($('#include-dates').checked,true);assert.equal($('#include-dates').disabled,true);assert.equal($('#date-from').value,'');
    assert.match($('#date-to').value,/^\d{4}-\d{2}-\d{2}$/);
    $('#date-preset').value='custom';$('#date-preset').dispatchEvent(new window.Event('change'));
    $('#date-from').value='2024-01-01';$('#date-to').value='2024-12-31';
    $('#scan-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    const datedScan=calls.filter(call=>call.url==='/api/scans').at(-1);
    assert.equal(datedScan.payload.date_from,'2024-01-01');assert.equal(datedScan.payload.date_to,'2024-12-31');assert.equal(datedScan.payload.include_dates,true);
    // New collection, recovery and resume-watching flows.
    server.jobs=[{id:'featurejob',scan_id:'scan1',title:'Koleksi fitur',platform:'YouTube',quality:'720',status:'completed',created:Date.now()/1000,
      items:server.scans[0].items.slice(0,2).map(item=>({...item,status:'completed',files:[`${item.id}.mp4`]}))}];
    server.downloaded_ids=['v1'];server.watch={'v1:0':{position:25,duration:65,status:'in_progress'}};
    await window.__testRefresh();click('[data-view="download"]');click('[data-action="select-new"]');
    assert.equal($('[data-item="v1"]').checked,false);assert.equal($('[data-item="v2"]').checked,true);
    assert.match($('#scan-results').textContent,/Sudah diunduh/);
    click('[data-view="library"]');await tick();await tick();
    assert.equal(window.document.querySelectorAll('.library-card').length,2);assert.match($('#library-list').textContent,/Lanjut 0:25/);
    click('[data-action="library-play"][data-id="v1"]');await tick();await tick();
    const video=$('#video-player');Object.defineProperty(video,'duration',{value:65,configurable:true});
    video.dispatchEvent(new window.Event('loadedmetadata'));assert.equal(video.currentTime,25,'Resume must seek to saved position');
    $('#player-speed').value='1.5';$('#player-speed').dispatchEvent(new window.Event('change'));await tick();
    video.currentTime=35;video.dispatchEvent(new window.Event('pause'));await tick();
    assert.equal(server.watch['v1:0'].position,35);
    click('[data-action="close-player"]');await tick();
    click('[data-action="library-play"][data-id="v2"]');await tick();await tick();
    assert.equal($('#player-speed').value,'1.5','Speed must survive video changes');click('[data-action="close-player"]');
    $('#library-select-all').checked=true;$('#library-select-all').dispatchEvent(new window.Event('change'));
    click('[data-action="library-playlist"]');assert.equal($('#playlist-dialog').open,true);click('[data-action="close-playlist"]');
    click('[data-view="favorites"]');$('#favorite-name').value='Favorit <aman>';$('#favorite-url').value='https://youtube.com/playlist?list=PLtest';
    $('#favorite-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    assert.match($('#favorite-list').textContent,/Favorit <aman>/);click('[data-action="favorite-use"]');assert.equal($('#source-url').value,server.favorites[0].url);
    click('[data-view="settings"]');$('#pref-rate').value='2.5';$('#pref-resume').checked=true;
    $('#preferences-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    assert.equal(server.preferences.download_rate_mib,2.5);assert.equal(server.preferences.auto_resume,true);
    server.jobs[0].status='queued';await window.__testRefresh();click('[data-view="queue"]');click('[data-action="pause-job"]');await tick();await tick();
    assert.match($('#queue-list').textContent,/Dijeda/);click('[data-action="resume-job"]');await tick();await tick();assert.equal(server.jobs[0].status,'queued');
    server.jobs[0].status='completed';await window.__testRefresh();click('[data-view="history"]');
    rejectNextPlay=true;const backgrounds=calls.filter(c=>c.payload?.background).length;click('#history-list [data-action="play-job"]');await tick();await tick();await tick();
    assert.ok(calls.filter(c=>c.payload?.background).length>backgrounds,'A converted playlist video should prepare the next local video');
    click('[data-action="close-player"]');await tick();
    click('[data-view="storage"]');await tick();await tick();assert.match($('#storage-details').textContent,/GiB/);
    click('[data-action="backup-start"]');await tick();await tick();assert.equal($('#backup-save').classList.contains('hidden'),false);assert.match($('#backup-save').href,/backup1\/download/);
    click('[data-action="backup-cancel"]');await tick();await tick();assert.equal($('#backup-save').classList.contains('hidden'),true);
    server.jobs[0].status='completed';await window.__testRefresh();click('[data-view="library"]');await tick();await tick();
    $('#library-select-all').checked=true;$('#library-select-all').dispatchEvent(new window.Event('change'));click('[data-action="library-delete"]');await tick();click('#confirm-ok');await tick();await tick();
    assert.equal(server.jobs[0].items.every(i=>i.status==='deleted'),true);
    // A pasted video-plus-playlist URL must scan the playlist and bulk download it.
    click('[data-view="download"]');click('[data-mode="auto"]');
    $('#date-preset').value='all';$('#date-preset').dispatchEvent(new window.Event('change'));$('#include-dates').checked=false;
    $('#source-url').value='https://www.youtube.com/watch?v=kEYD7_TBmfk&list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG';
    $('#scan-form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();
    const playlistScan=calls.filter(c=>c.url==='/api/scans').at(-1);
    assert.equal(playlistScan.payload.url,'https://www.youtube.com/playlist?list=PLJNnpO9leVc0SabOZa2K7b-K-tY-6_BSG');
    assert.equal(playlistScan.payload.include_dates,false);assert.equal(playlistScan.payload.mode,'auto');
    server.scans[0].status='scanning';server.scans[0].phase='listing';server.scans[0].message='Mengumpulkan daftar video';
    await window.__testRefresh();assert.equal($('[data-action="download-all"]').disabled,true,'Bulk action must wait for the full list');
    server.scans[0].phase='dates';server.scans[0].message='Daftar video siap diunduh. Melengkapi tanggal unggah…';server.scans[0].checked=1;server.scans[0].total=2;
    await window.__testRefresh();assert.equal($('[data-action="download-all"]').disabled,false,'Optional date enrichment must not block bulk download');
    assert.match($('#scan-results').textContent,/Melengkapi tanggal.*1\/2/);
    $('#select-all').checked=false;$('#select-all').dispatchEvent(new window.Event('change',{bubbles:true}));
    click('[data-action="download-all"]');await tick();await tick();
    assert.deepEqual(calls.filter(c=>c.url==='/api/jobs').at(-1).payload.item_ids,['v1','v2'],'Bulk action includes available playlist videos even when unchecked');
    assert.deepEqual(errors,[]);
    console.log('PASS: downloads, previews, fast local playback, playlist autoplay/YouTube/repeat/shuffle, custom playlist CRUD, upload-date filters/order, resume watching, retained speed, library selection/playlists/delete, favorites, pause/resume, preferences, storage, backups, canonical YouTube playlist URLs, fast scans, full-list bulk downloads and player cleanup.');
  } finally { window.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});

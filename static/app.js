'use strict';

const $ = (selector, scope = document) => scope.querySelector(selector);
const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];
const icon = name => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const terminal = new Set(['completed', 'partial', 'failed', 'cancelled']);
const labels = {queued:'Menunggu', scanning:'Memindai', downloading:'Mengunduh', processing:'Menggabungkan', completed:'Selesai', partial:'Selesai sebagian', failed:'Gagal', cancelled:'Dihentikan', paused:'Dijeda', deleted:'File dihapus'};
const state = {token:'', scans:[], jobs:[], playlists:[], currentScan:null, selection:new Set(), manuallySelected:false, mode:'auto', filter:'', visible:60, view:'download', loading:false, connected:false, engine:null};
let settings;
try { settings = JSON.parse(localStorage.getItem('ambil-settings')) || {}; } catch { settings = {}; }
state.sort = ['newest','oldest'].includes(settings.sort) ? settings.sort : 'source';
let scanSignature = '', jobsSignature = '', engineSignature = '', toastTimer, polling = false;
let scanRequestPending = false;

function auth() {
  return {browser: settings.browser || 'none', cookie_id: settings.cookie_id || ''};
}

async function api(path, data) {
  const options = data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json', 'X-App-Token':state.token}, body:JSON.stringify(data)};
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) { const error = new Error(response.status===404 && path.startsWith('/api/playlists') ? 'Fitur playlist memerlukan server baru. Setelah unduhan selesai, tekan Ctrl+C di Terminal, jalankan kembali Mulai.command, lalu muat ulang halaman.' : result.error || 'Permintaan gagal. Coba lagi.'); error.status = response.status; throw error; }
  return result;
}

function toast(message, error = false) {
  const element = $('#toast');
  element.textContent = message;
  element.classList.remove('hidden');
  element.classList.toggle('error', error);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.add('hidden'), error ? 7000 : 4000);
}

function navigate(view) {
  if (!['download','queue','history','playlists','settings','library','favorites','storage'].includes(view)) view = 'download';
  state.view = view;
  $$('.view').forEach(el => el.classList.toggle('hidden', el.id !== `view-${view}`));
  $$('.nav-button').forEach(el => {
    el.classList.toggle('active', el.dataset.view === view);
    if (el.dataset.view === view) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
  $('#breadcrumb-page').textContent = {download:'Pengunduh',queue:'Antrean',history:'Riwayat',playlists:'Playlist saya',settings:'Pengaturan',library:'Perpustakaan',favorites:'Sumber favorit',storage:'Ruang & backup'}[view];
  if (location.hash !== `#${view}`) history.replaceState(null, '', `#${view}`);
  if (view === 'settings') syncSettings();
  collectionNavigate(view);
}

function syncSettings() {
  $('#browser-session').value = settings.browser || 'none';
  $('#cookie-upload').classList.toggle('hidden', $('#browser-session').value !== 'file');
  $('#cookie-status').textContent = settings.cookie_id ? 'File cookies sudah diimpor pada komputer ini.' : 'Belum ada file cookies yang diimpor.';
  const label = settings.browser === 'file' ? 'Menggunakan file cookies' : settings.browser && settings.browser !== 'none' ? `Sesi ${settings.browser[0].toUpperCase() + settings.browser.slice(1)}` : 'Tanpa sesi login';
  $('#session-label').textContent = label;
}

let pollTimer = null, eventSource = null, sseDebounce = null;
let confirmResolver = null, tagTargetItem = null;

function applyTheme(choice) {
  const pref = ['light', 'dark', 'system'].includes(choice) ? choice : (state.preferences?.theme || settings.theme || 'system');
  const dark = pref === 'dark' || (pref === 'system' && window.matchMedia?.('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const btn = $('#theme-toggle');
  if (btn) {
    btn.innerHTML = icon(dark ? 'sun' : 'moon');
    btn.title = dark ? 'Ubah ke tema terang' : 'Ubah ke tema gelap';
  }
  if ($('#pref-theme')) $('#pref-theme').value = pref;
}

function askConfirm(title, message, confirmLabel = 'Ya, lanjutkan') {
  const dialog = $('#confirm-dialog');
  if (!dialog || typeof dialog.showModal !== 'function') return Promise.resolve(confirm(message));
  $('#confirm-dialog-title').textContent = title;
  $('#confirm-dialog-message').textContent = message;
  $('#confirm-ok').textContent = confirmLabel;
  dialog.showModal();
  return new Promise(resolve => { confirmResolver = resolve; });
}

async function copyText(text, okMessage) {
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const box = document.createElement('textarea');
      box.value = text; box.style.position = 'fixed'; box.style.opacity = '0';
      document.body.append(box); box.select(); document.execCommand('copy'); box.remove();
    }
    toast(okMessage);
  } catch { toast('Gagal menyalin ke clipboard.', true); }
}

function sourceHint() {
  if (state.mode === 'batch') {
    const count = ($('#batch-urls')?.value || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean).length;
    $('#url-hint').textContent = count ? `${count} tautan siap diperiksa sekaligus (maks. 50).` : 'Tempel banyak tautan video (1 tautan per baris) untuk dikumpulkan sekaligus.';
    return;
  }
  const value = $('#source-url').value.trim();
  let message = 'YouTube, Instagram, TikTok, Facebook, X, Vimeo, dan lainnya.';
  if (/instagram\.com/i.test(value)) message = /\/(p|reel|tv)\//i.test(value) ? 'Tautan video Instagram · siap dipindai.' : 'Tautan profil Instagram · video akan dikumpulkan dari akun ini.';
  else if (/(youtube\.com|youtu\.be)/i.test(value)) {
    message = /[?&]list=/.test(value) ? (state.mode === 'single' ? 'Hanya video pada tautan ini yang diambil; playlist diabaikan.' : 'Playlist YouTube terdeteksi · daftar dipindai, lalu pilih Unduh semua.') : 'Video atau channel YouTube · siap dipindai.';
  } else if (/tiktok\.com/i.test(value)) message = /\/video\//.test(value) ? 'Tautan video TikTok · siap dipindai.' : 'Profil TikTok · pemindaian tergantung akses platform.';
  $('#url-hint').textContent = message;
}

function scanInputUrl() {
  const raw=$('#source-url').value.trim();
  let parsed;
  try { parsed=new URL(/^https?:\/\//i.test(raw) ? raw : 'https://'+raw); } catch { return raw; }
  if(!['youtube.com','youtu.be'].some(host=>parsed.hostname===host||parsed.hostname.endsWith('.'+host)))return raw;
  const playlist=parsed.searchParams.get('list');
  if(state.mode==='auto'&&playlist&&!playlist.startsWith('RD')) {
    const canonical=new URL('https://www.youtube.com/playlist');canonical.searchParams.set('list',playlist);
    $('#source-url').value=canonical.href;sourceHint();return canonical.href;
  }
  return raw;
}

function duration(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '';
  const seconds = Math.round(Number(value));
  return seconds >= 3600 ? `${Math.floor(seconds/3600)}:${String(Math.floor(seconds/60)%60).padStart(2,'0')}:${String(seconds%60).padStart(2,'0')}` : `${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}`;
}

function dayString(date) {
  return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
}

function syncDateFilter() {
  const preset = $('#date-preset').value, active = preset !== 'all';
  $('#date-range').classList.toggle('hidden',!active);
  $('#include-dates').disabled = active;
  if (active) $('#include-dates').checked = true;
  if (['7','30','90','old'].includes(preset)) {
    const today = new Date(), boundary = new Date(today);
    boundary.setDate(boundary.getDate() - (preset === 'old' ? 91 : Number(preset)-1));
    $('#date-from').value = preset === 'old' ? '' : dayString(boundary);
    $('#date-to').value = preset === 'old' ? dayString(boundary) : dayString(today);
  }
  $('#date-filter-hint').textContent = active ? 'Klik Temukan video untuk mencari unggahan dalam rentang ini. Batas jumlah berlaku untuk video yang cocok.' : 'Untuk mengunduh playlist lebih cepat, biarkan Baca tanggal unggah tidak dicentang. Filter memakai tanggal unggahan asli.';
}

function dateOptions() {
  const active = $('#date-preset').value !== 'all';
  return {date_from:active ? $('#date-from').value : '',date_to:active ? $('#date-to').value : '',include_dates:$('#include-dates').checked || active};
}

function orderedItems(scan) {
  const items = [...(scan?.items || [])];
  if (state.sort === 'source') return items;
  return items.sort((a,b) => {
    if (!a.upload_date || !b.upload_date) return Number(!a.upload_date)-Number(!b.upload_date);
    return state.sort === 'newest' ? b.upload_date.localeCompare(a.upload_date) : a.upload_date.localeCompare(b.upload_date);
  });
}

function uploadLabel(item) {
  return item.upload_date ? `Diunggah ${new Date(item.upload_date+'T12:00:00').toLocaleDateString('id-ID',{day:'numeric',month:'short',year:'numeric'})}` : 'Tanggal belum tersedia';
}

function safeThumbnail(value) {
  try { const url = new URL(value); return url.protocol === 'https:' ? esc(url.href) : ''; } catch { return ''; }
}

function thumb(item, playAttributes = '') {
  const url = safeThumbnail(item.thumbnail);
  const tag = playAttributes ? 'button' : 'span';
  return `<${tag} class="video-thumb${playAttributes ? ' playable-thumb' : ''}" ${playAttributes ? `type="button" ${playAttributes} aria-label="Play ${esc(item.title)}" title="Play video"` : ''}>${icon('play')}${url ? `<img src="${url}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ''}${playAttributes ? `<span class="thumb-play">${icon('play')}</span>` : ''}</${tag}>`;
}

let playerContext = null, playerGeneration = 0, activePreviewId = null;
let activeLocalPlaybackId = null, localPreparationVersion = 0;
let playbackQueue = null, playlistDraft = null, playlistsSignature = '';
let youtubePlayer = null, youtubeApiPromise = null;

function sourceEntries(scan, selected = false) {
  return orderedItems(scan).filter(item => item.available && (!selected || state.selection.has(item.id)))
    .map(item => ({kind:'source',scan_id:scan.id,item_id:item.id,media:item}));
}

function localEntries(job) {
  return (job?.items || []).filter(item => item.status === 'completed').flatMap(item => (item.files || [])
    .map((file,index) => ({kind:'local',job_id:job.id,item_id:item.id,index,media:{...item,title:item.title + (item.files.length > 1 ? ` · ${index+1}` : '')}})).filter(entry=>!item.missing_files?.includes(entry.index)));
}

function renderPlayerQueue() {
  const queue = playbackQueue;
  $('#player-queue-controls').classList.toggle('hidden',!queue);
  $('#player-queue-panel').classList.toggle('hidden',!queue);
  if (!queue) return;
  $('#player-position').textContent = `${queue.index+1} / ${queue.entries.length}`;
  $('#player-queue-name').textContent = `${queue.name} · ${queue.entries.length} video`;
  $('#player-prev').disabled = queue.index === 0 && !$('#player-repeat').checked;
  $('#player-next').disabled = queue.index === queue.entries.length-1 && !$('#player-repeat').checked;
  const start = Math.max(0,queue.index-8), end = Math.min(queue.entries.length,queue.index+12);
  $('#player-queue-list').innerHTML = queue.entries.slice(start,end).map((entry,i) => `<li><button class="queue-track${start+i===queue.index ? ' active' : ''}" data-action="queue-track" data-index="${start+i}"${start+i===queue.index ? ' aria-current="true"' : ''}><span>${start+i+1}</span><span>${esc(entry.media.title)}</span></button></li>`).join('');
}

function playQueue(entries, name, index = 0) {
  if (!entries.length) { toast('Belum ada video yang bisa diputar.',true); return; }
  playbackQueue = {entries:[...entries],original:[...entries],name,index};
  $('#player-shuffle').checked = false;
  playQueueEntry(index);
}

function playQueueEntry(index) {
  if (!playbackQueue || index < 0 || index >= playbackQueue.entries.length) return;
  playbackQueue.index = index;
  const entry = playbackQueue.entries[index];
  if (entry.kind === 'local') openLocalPlayer(entry.job_id,entry.item_id,entry.index || 0,true);
  else openSourcePlayer(entry.scan_id,entry.item_id,true,entry.media);
  renderPlayerQueue();
}

function advanceQueue(direction, automatic = false) {
  if (!playbackQueue || (automatic && !$('#player-autoplay').checked)) return;
  let index = playbackQueue.index + direction;
  if (index < 0 || index >= playbackQueue.entries.length) {
    if (!$('#player-repeat').checked) { if (automatic) playerStatus('Playlist selesai diputar.'); return; }
    index = (index + playbackQueue.entries.length) % playbackQueue.entries.length;
  }
  playQueueEntry(index);
}

function shuffleQueue() {
  if (!playbackQueue) return;
  const current = playbackQueue.entries[playbackQueue.index];
  if ($('#player-shuffle').checked) {
    const rest = playbackQueue.entries.filter(entry => entry !== current);
    for (let i=rest.length-1;i>0;i--) { const j=Math.floor(Math.random()*(i+1)); [rest[i],rest[j]]=[rest[j],rest[i]]; }
    playbackQueue.entries = [current,...rest]; playbackQueue.index = 0;
  } else {
    playbackQueue.entries = [...playbackQueue.original]; playbackQueue.index = playbackQueue.entries.indexOf(current);
  }
  renderPlayerQueue();
}

function loadYoutubeApi() {
  if (window.YT?.Player) return Promise.resolve(window.YT);
  if (!youtubeApiPromise) youtubeApiPromise = new Promise((resolve,reject) => {
    const script = document.createElement('script');
    const timer = setTimeout(() => { script.remove(); youtubeApiPromise=null; reject(new Error('YouTube API tidak menjawab.')); },15000);
    window.onYouTubeIframeAPIReady = () => { clearTimeout(timer); resolve(window.YT); };
    script.onerror = () => { clearTimeout(timer); youtubeApiPromise=null; script.remove(); reject(new Error('YouTube API tidak tersedia.')); };
    script.src = 'https://www.youtube.com/iframe_api'; document.head.append(script);
  });
  return youtubeApiPromise;
}

async function attachYoutubePlayer(generation) {
  try {
    const api = await loadYoutubeApi();
    if (generation !== playerGeneration || !$('#player-dialog').open) return;
    youtubePlayer = new api.Player('source-player',{events:{
      onReady:event => { if(generation===playerGeneration) youtubeReady(event); },
      onStateChange:event => { if(generation!==playerGeneration)return; if(event.data===0){watchSave(true);advanceQueue(1,true);}else if(event.data===2)watchSave(); },
      onAutoplayBlocked:() => { if (generation === playerGeneration) playerStatus('Video siap. Tekan Play untuk melanjutkan playlist.'); },
      onError:() => { if (generation === playerGeneration) playerStatus('YouTube membatasi video ini. Gunakan Berikutnya atau Buka sumber.',true); },
    }});
  } catch { if (generation === playerGeneration && playbackQueue) playerStatus('Video dapat diputar. Gunakan Berikutnya bila lanjut otomatis YouTube belum tersedia.'); }
}

function playerStatus(message, error = false) {
  $('#player-status').textContent = message;
  $('#player-status').classList.toggle('player-error', error);
}

function releasePlayer() {
  releaseCollectionPlayer();
  playerGeneration++;
  localPreparationVersion++;
  if (activePreviewId) api(`/api/previews/${activePreviewId}/cancel`,{}).catch(()=>{});
  if (activeLocalPlaybackId) api(`/api/local-playback/${activeLocalPlaybackId}/cancel`,{}).catch(()=>{});
  activePreviewId = null;
  activeLocalPlaybackId = null;
  const video = $('#video-player');
  video.pause();
  video.querySelectorAll('track').forEach(track => track.remove());
  video.removeAttribute('src');
  video.removeAttribute('poster');
  video.load();
  $('.player-stage')?.classList.remove('audio-mode');
  if (youtubePlayer) {
    const replacement = $('#source-player').cloneNode(false);
    youtubePlayer.destroy(); youtubePlayer = null;
    if (!$('#source-player')) $('.player-stage').insertBefore(replacement,$('#player-placeholder'));
  }
  $('#source-player').removeAttribute('src');
}

function showPlayer(item, context) {
  releasePlayer();
  playerContext = {...context, item};
  watchBegin(context);
  $('#player-title').textContent = item.title;
  $('#player-mode').textContent = context.kind === 'local' ? 'FILE TERSIMPAN' : 'PRATINJAU SUMBER';
  $('#player-source').href = item.url;
  $('#player-copy-caption')?.classList.toggle('hidden', !(item.caption && item.caption.trim()));
  $('#player-reveal')?.classList.toggle('hidden', context.kind !== 'local');
  $('#player-clip-panel')?.classList.toggle('hidden', context.kind !== 'local');
  if ($('#clip-download-link')) $('#clip-download-link').classList.add('hidden');
  if ($('#clip-status')) $('#clip-status').textContent = '';
  $('#video-player').classList.add('hidden');
  $('#source-player').classList.add('hidden');
  $('#player-placeholder').classList.remove('hidden');
  $('#player-placeholder').innerHTML = '<span class="spinner"></span><span>Menyiapkan video…</span>';
  $('#player-retry').classList.add('hidden');
  $('#player-save').classList.add('hidden');
  $('#player-download').classList.toggle('hidden', context.kind !== 'source');
  $('#player-download').disabled = false;
  delete $('#player-download').dataset.queued;
  $('#player-download').innerHTML = `${icon('download')}Unduh video ini`;
  $('#player-speed-field').classList.add('hidden');
  $('#player-file-field').classList.add('hidden');
  $('#player-speed').value = String(state.preferences?.player_rate || 1);
  $('#player-progress').classList.add('hidden');
  $('#player-progress').value = 0;
  playerStatus(context.kind === 'local' ? 'Membuka file dari komputer Anda…' : 'Menyiapkan pratinjau dari sumber…');
  renderPlayerQueue();
  if (!$('#player-dialog').open) $('#player-dialog').showModal();
  return playerGeneration;
}

function playerError(message) {
  if (!$('#player-dialog').open) return;
  playerStatus(message, true);
  $('#player-placeholder').innerHTML = `${icon('info')}<span>Video belum dapat diputar.</span>`;
  $('#player-placeholder').classList.remove('hidden');
  $('#video-player').classList.add('hidden');
  $('#source-player').classList.add('hidden');
  $('#player-progress').classList.add('hidden');
  $('#player-retry').classList.toggle('hidden', !playerContext);
}

async function attachLocalSubtitles(jobId, itemId, index, generation) {
  const video = $('#video-player');
  video.querySelectorAll('track').forEach(track => track.remove());
  try {
    const result = await api(`/api/jobs/${jobId}/items/${itemId}/subtitles/${index}`);
    if (generation !== playerGeneration || !$('#player-dialog').open) return;
    (result.items || []).forEach((sub, idx) => {
      const track = document.createElement('track');
      track.kind = 'subtitles';
      track.label = sub.label;
      track.srclang = sub.lang || 'id';
      track.src = sub.url;
      if (idx === 0) track.default = true;
      video.append(track);
    });
  } catch { /* Subtitle is optional */ }
}

async function prepareLocalMedia(url, force = false) {
  const match = url.match(/^\/api\/jobs\/([A-Za-z0-9_-]+)\/items\/([A-Za-z0-9_-]+)\/media\/(\d+)$/);
  if (!match || !playerContext) { playerError('Alamat file pemutar tidak valid.'); return; }
  const context = playerContext;
  if (context.localMediaUrl !== url) context.compatAttempted = false;
  context.localMediaUrl = url;
  context.localPlayback = true;
  context.jobId = match[1];
  context.itemId = match[2];
  context.localIndex = Number(match[3]);
  $('#player-reveal')?.classList.remove('hidden');
  $('#player-clip-panel')?.classList.remove('hidden');
  const jobItem = state.jobs.find(j => j.id === match[1])?.items.find(i => i.id === match[2]);
  const filePath = jobItem?.files?.[Number(match[3])] || '';
  $('.player-stage')?.classList.toggle('audio-mode', /\.(mp3|m4a|opus|ogg)$/i.test(filePath));
  if(context.kind==='source'&&watchRef?.index!==Number(match[3])) {watchSave();watchBegin(context,Number(match[3]));}
  if (force) context.compatAttempted = true;
  const version = ++localPreparationVersion;
  const generation = playerGeneration;
  if (activeLocalPlaybackId) api(`/api/local-playback/${activeLocalPlaybackId}/cancel`,{}).catch(()=>{});
  activeLocalPlaybackId = null;
  const video = $('#video-player');
  watchSave();
  const savedPosition=video.currentTime;if(watchReady&&Number.isFinite(savedPosition)&&savedPosition>0)watchResume=savedPosition;watchReady=false;
  video.pause(); video.removeAttribute('src'); video.load(); video.classList.add('hidden');
  $('#player-placeholder').innerHTML = '<span class="spinner"></span><span>Menyiapkan video untuk pemutar browser…</span>';
  $('#player-placeholder').classList.remove('hidden');
  $('#player-retry').classList.add('hidden');
  playerStatus('Memeriksa format video yang sudah diunduh…');
  try {
    let record = await api(`/api/jobs/${match[1]}/items/${match[2]}/playback`,{index:Number(match[3]),force,direct:!force});
    if (version !== localPreparationVersion || generation !== playerGeneration) { api(`/api/local-playback/${record.id}/cancel`,{}).catch(()=>{}); return; }
    activeLocalPlaybackId = record.id;
    while (['queued','preparing','converting'].includes(record.status)) {
      if (version !== localPreparationVersion || generation !== playerGeneration) return;
      const progress = Number(record.progress) || 0;
      playerStatus(`${record.message || 'Menyiapkan video…'}${record.status === 'converting' ? ` ${progress}%` : ''}`);
      $('#player-progress').value = progress;
      $('#player-progress').classList.toggle('hidden',record.status !== 'converting');
      await new Promise(resolve => setTimeout(resolve,600));
      if (version !== localPreparationVersion || generation !== playerGeneration) return;
      record = await api(`/api/local-playback/${record.id}`);
    }
    if (version !== localPreparationVersion || generation !== playerGeneration || !$('#player-dialog').open) return;
    if (record.status !== 'ready') throw new Error(record.message || 'Video belum berhasil disiapkan. Tekan Coba lagi.');
    context.compatAttempted = force || !!record.converted;
    $('#player-progress').classList.add('hidden');
    playerStatus(record.converted ? 'Versi yang cocok untuk browser siap diputar.' : 'File tersimpan · siap diputar dari komputer Anda.');
    playMedia(record.stream_url,true,true);
    attachLocalSubtitles(match[1],match[2],Number(match[3]),generation);
    prepareNextVideo();
  } catch (error) {
    if (version !== localPreparationVersion || generation !== playerGeneration) return;
    playerError(error.status === 404 ? 'Pemutar yang baru belum aktif di server. Tutup aplikasi dari Terminal dengan Ctrl+C, jalankan kembali Mulai.command, lalu muat ulang halaman.' : error.message);
  }
}

function mediaPlaybackFailed(message) {
  if (playerContext?.localPlayback && playerContext.localMediaUrl && !playerContext.compatAttempted) {
    playerContext.compatAttempted = true;
    prepareLocalMedia(playerContext.localMediaUrl,true);
    return;
  }
  playerError(message);
}

function playMedia(url, local = false, prepared = false) {
  if (local && !prepared) { prepareLocalMedia(url); return; }
  if (!/^\/api\/(?:jobs|previews|local-playback)\//.test(url)) throw new Error('Alamat pemutar tidak valid.');
  const video = $('#video-player');
  if (playerContext) playerContext.localPlayback = local;
  $('#player-speed-field').classList.remove('hidden');
  $('#source-player').classList.add('hidden');
  video.classList.remove('hidden');
  video.src = url;
  video.playbackRate = Number($('#player-speed').value);
  video.load();
  const generation = playerGeneration;
  const preparation = localPreparationVersion;
  const promise = video.play();
  if (promise) promise.catch(error => {
    if (generation !== playerGeneration || preparation !== localPreparationVersion || !$('#player-dialog').open) return;
    if (error.name === 'NotAllowedError') playerStatus('Video siap. Tekan Play pada pemutar untuk mulai.');
    else if (error.name !== 'AbortError') mediaPlaybackFailed(local ? 'Versi pemutar belum bisa dijalankan. Tekan Coba lagi untuk menyiapkan ulang video.' : 'Pratinjau belum dapat diputar. Coba lagi atau buka video sumber.');
  });
}

async function openSourcePlayer(scanId, itemId, queued = false, snapshot = null) {
  if (!queued) playbackQueue = null;
  const scan = state.scans.find(s => s.id === scanId);
  const item = scan?.items.find(i => i.id === itemId) || snapshot;
  if (!item || !item.available) { toast('Video tidak tersedia untuk pratinjau.',true); return; }
  const generation = showPlayer(item,{kind:'source',scanId,itemId});
  try {
    let preview = await api('/api/previews',{scan_id:scanId,item_id:itemId,...auth()});
    if (generation !== playerGeneration) { api(`/api/previews/${preview.id}/cancel`,{}).catch(()=>{}); return; }
    activePreviewId = preview.id;
    while (preview.status === 'resolving' && generation === playerGeneration) {
      await new Promise(resolve => setTimeout(resolve,600));
      if (generation !== playerGeneration) return;
      preview = await api(`/api/previews/${preview.id}`);
    }
    if (generation !== playerGeneration || !$('#player-dialog').open) return;
    if (preview.status !== 'ready') throw new Error(preview.error || 'Pratinjau belum tersedia. Coba lagi.');
    if (preview.kind === 'embed') {
      const url = new URL(preview.embed_url);
      if (url.origin !== 'https://www.youtube-nocookie.com' || !url.pathname.startsWith('/embed/')) throw new Error('Alamat pemutar tidak valid.');
      const frame = $('#source-player');
      url.searchParams.set('enablejsapi','1');
      url.searchParams.set('origin',location.origin);
      frame.src = url.href;
      frame.classList.remove('hidden');
      $('#player-placeholder').classList.add('hidden');
      playerStatus('Pemutar YouTube · tekan Play bila video belum mulai. Jika sumber membatasi penyematan, gunakan Buka sumber.');
      attachYoutubePlayer(generation);
    } else {
      if (preview.kind === 'local') {
        $('#player-mode').textContent = 'FILE TERSIMPAN';
        $('#player-download').classList.add('hidden');
        $('#player-save').href = preview.download_url;
        $('#player-save').classList.remove('hidden');
      }
      playerStatus(preview.kind === 'local' ? 'Memutar salinan yang sudah tersimpan di komputer.' : 'Pratinjau dari sumber · video belum disimpan ke folder unduhan.');
      playMedia(preview.stream_url,preview.kind === 'local');
    }
  } catch (error) { if (generation === playerGeneration) playerError(error.message); }
}

function openLocalPlayer(jobId, itemId, index = 0, queued = false) {
  if (!queued) playbackQueue = null;
  const job = state.jobs.find(j => j.id === jobId);
  const item = job?.items.find(i => i.id === itemId);
  if (!item?.files?.length) { toast('File video belum tersedia.',true); return; }
  showPlayer(item,{kind:'local',jobId,itemId});
  const select = $('#player-file');
  select.innerHTML = item.files.map((name,i) => item.missing_files?.includes(i) ? '' : `<option value="${i}">${esc(name.split(/[\\/]/).pop())}</option>`).join('');
  select.value = String(index);
  $('#player-file-field').classList.toggle('hidden',item.files.length < 2);
  selectLocalFile(index);
}

function selectLocalFile(index) {
  if (playerContext?.kind !== 'local') return;
  watchSave(); watchBegin(playerContext,index);
  const url = `/api/jobs/${playerContext.jobId}/items/${playerContext.itemId}/media/${index}`;
  $('#player-save').href = `${url}?download=1`;
  $('#player-save').classList.remove('hidden');
  playerStatus('File tersimpan · diputar dari komputer Anda.');
  playMedia(url,true);
}

function badge(status) {
  const color = status === 'completed' ? 'green' : status === 'failed' ? 'red' : status === 'cancelled' || status === 'queued' ? 'gray' : '';
  return `<span class="pill ${color}">${!terminal.has(status) && status !== 'queued' && status !== 'paused' && status !== 'deleted' ? '<span class="spinner"></span>' : ''}${esc(labels[status] || status)}</span>`;
}

function activeScan() { return state.scans.find(s => s.id === state.currentScan); }
function enginesBusy() { return ['pending','installing'].includes(state.engine?.setup?.status); }

function renderRecentScans() {
  const bar = $('#recent-scans-bar'), select = $('#recent-scan-select');
  if (!bar || !select) return;
  bar.classList.toggle('hidden', state.scans.length <= 1);
  if (state.scans.length <= 1) return;
  const html = state.scans.map(s => `<option value="${esc(s.id)}">${esc(s.title || s.platform)} (${s.item_count ?? (s.items || []).length} video · ${esc(labels[s.status] || s.status)})</option>`).join('');
  if (select.dataset.sig !== html) { select.innerHTML = html; select.dataset.sig = html; }
  if (state.currentScan) select.value = state.currentScan;
}

function renderScan(force = false) {
  renderRecentScans();
  const scan = activeScan();
  const signature = JSON.stringify([scan, state.filter, state.visible,state.sort,state.watch,[...(state.downloaded||[])]]);
  if (!force && signature === scanSignature) return;
  scanSignature = signature;
  const root = $('#scan-results');
  if (!scan) {
    root.innerHTML = `<div class="empty-state"><div class="empty-symbol">${icon('queue')}</div><h3>Daftar video Anda akan muncul di sini.</h3><p>Tempel tautan di atas, lalu temukan video.<br>Pilih yang Anda suka, unduh sekaligus.</p><div class="steps-row"><span><b>1</b> Tempel tautan</span><i>→</i><span><b>2</b> Pilih video</span><i>→</i><span><b>3</b> Unduh</span></div></div>`;
    return;
  }
  const scanning = !terminal.has(scan.status);
  const items = orderedItems(scan);
  const available = items.filter(i => i.available);
  if (!state.manuallySelected) available.forEach(i => state.selection.add(i.id));
  const filtered = items.filter(i => `${i.title} ${i.uploader}`.toLowerCase().includes(state.filter.toLowerCase()));
  const selected = available.filter(i => state.selection.has(i.id)).length;
  root.innerHTML = `<div class="result-heading"><div><h2>${esc(scan.title || scan.platform)}</h2><p>${esc(scan.platform)} · ${items.length} video ditemukan${scan.limited ? ' · batas pemindaian tercapai' : ''}</p></div>${badge(scan.status)}</div>
    ${available.length ? `<div class="playlist-tools"><button class="button primary" data-action="download-all" ${scanning && scan.phase!=='dates' ? 'disabled' : ''}>${icon('download')}Unduh semua (${available.length})</button><button class="button secondary" data-action="select-new">Pilih yang belum diunduh</button><button class="button secondary" data-action="play-scan">${icon('play')}Putar semua (${available.length})</button><button class="button secondary" data-action="play-selected">Putar yang dipilih</button><button class="button secondary" data-action="add-selected-playlist">+ Ke playlist</button></div>` : ''}
    ${scanning ? `<div class="scan-spinner"><span class="spinner"></span> <span>${esc(scan.message || 'Sedang membaca daftar video…')}${Number.isInteger(scan.checked) && scan.checked ? ` (${scan.checked}${Number.isInteger(scan.total) && scan.total ? '/'+scan.total : ''})` : ''}</span> <button class="result-cancel" data-action="cancel-scan" data-id="${scan.id}">Hentikan</button></div>` : ''}
    ${scan.error || scan.warning ? `<div class="result-notice">${esc(scan.error || scan.warning)}${scan.status === 'failed' ? ' <button class="text-button" data-view="settings">Atur sesi login ↗</button>' : ''}</div>` : ''}
    ${scan.date_from || scan.date_to ? `<p class="date-note">Filter unggahan: ${esc(scan.date_from || 'awal')} sampai ${esc(scan.date_to || 'sekarang')}</p>` : ''}
    ${items.length ? `<div class="result-sort"><label for="video-sort">Urutan video</label><select id="video-sort"><option value="source" ${state.sort==='source' ? 'selected' : ''}>Urutan sumber / playlist</option><option value="newest" ${state.sort==='newest' ? 'selected' : ''}>Terbaru dahulu</option><option value="oldest" ${state.sort==='oldest' ? 'selected' : ''}>Terlama dahulu</option></select></div>${items.some(item=>!item.upload_date) ? '<p class="date-note">Video tanpa tanggal diletakkan terakhir saat diurutkan. Pilih Baca tanggal unggah lalu pindai ulang untuk melengkapi tanggal yang tersedia dari sumber.</p>' : ''}<div class="result-toolbar"><label class="select-all"><input type="checkbox" id="select-all" ${selected === available.length && available.length ? 'checked' : ''} ${!available.length ? 'disabled' : ''}>Pilih semua (${available.length})</label><input id="video-filter" class="search-filter" aria-label="Cari video dalam hasil" placeholder="Cari judul video…" value="${esc(state.filter)}"></div><div class="video-list">${filtered.length ? filtered.slice(0,state.visible).map(item => `<div class="video-row"><input type="checkbox" data-item="${item.id}" aria-label="Pilih ${esc(item.title)}" ${state.selection.has(item.id) && item.available ? 'checked' : ''} ${item.available ? '' : 'disabled'}>${thumb(item,item.available ? `data-action="play-source" data-scan="${scan.id}" data-media="${item.id}"` : '')}<div class="video-details"><span class="video-title" title="${esc(item.title)}">${esc(item.title)}</span><span class="video-sub">${watchBadge(item)}${esc(item.uploader || item.platform)}${duration(item.duration) ? ` <span>· ${duration(item.duration)}</span>` : ''} · <span class="upload-day">${esc(uploadLabel(item))}</span>${item.available ? '' : '<span>Tidak tersedia</span>'}</span></div>${item.available ? `<button class="preview-button" data-action="play-source" data-scan="${scan.id}" data-media="${item.id}" aria-label="Play ${esc(item.title)}">${icon('play')}<span>Play</span></button><button class="icon-button" data-action="add-source-playlist" data-scan="${scan.id}" data-media="${item.id}" aria-label="Tambah ${esc(item.title)} ke playlist" title="Tambahkan ke playlist">+</button>` : ''}<a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer" class="video-source" aria-label="Buka video sumber">↗</a></div>`).join('') : '<p class="no-match">Tidak ada judul yang cocok.</p>'}</div>${filtered.length > state.visible ? `<button class="button secondary load-more" data-action="load-more">Tampilkan lebih banyak (${filtered.length - state.visible})</button>` : ''}<div class="selection-bar"><span class="selection-count"><strong id="selection-number">${selected}</strong> video dipilih</span><button id="download-selected" class="button primary" data-action="download" ${!selected ? 'disabled' : ''}>${icon('download')} Unduh yang dipilih</button></div>` : !scanning ? `<div class="empty-state"><div class="empty-symbol">${icon('search')}</div><p>Belum ada video yang dapat ditampilkan.</p><button class="button secondary" data-action="rescan">${icon('refresh')}Coba lagi</button></div>` : ''}`;
  if ($('#select-all')) $('#select-all').indeterminate = selected > 0 && selected < available.length;
}

function selectionChanged() {
  const items = (activeScan()?.items || []).filter(i => i.available);
  const count = items.filter(i => state.selection.has(i.id)).length;
  if ($('#selection-number')) $('#selection-number').textContent = count;
  if ($('#download-selected')) $('#download-selected').disabled = !count || enginesBusy();
  $$('[data-action="play-selected"],[data-action="add-selected-playlist"]').forEach(button => { button.disabled = !count; });
  const downloadAll=$('[data-action="download-all"]');
  if(downloadAll)downloadAll.disabled=enginesBusy()||(!terminal.has(activeScan()?.status)&&activeScan()?.phase!=='dates');
  const all = $('#select-all');
  if (all) { all.checked = count === items.length && !!count; all.indeterminate = count > 0 && count < items.length; }
}

const expandedPlaylists = new Set();
function renderPlaylists(force = false) {
  const signature = JSON.stringify([state.playlists,[...expandedPlaylists]]);
  if (!force && signature === playlistsSignature) return;
  playlistsSignature = signature;
  $('#playlist-list').innerHTML = state.playlists.length ? state.playlists.map(list => `<article class="card"><div class="playlist-heading"><div><h2>${esc(list.name)}</h2><p>${list.entries.length} video · urutan tersimpan</p></div><div class="playlist-entry-actions"><button class="text-button" data-action="rename-playlist" data-id="${list.id}">Ubah nama</button><button class="icon-button" data-action="delete-playlist" data-id="${list.id}" aria-label="Hapus playlist ${esc(list.name)}">×</button></div></div><div class="playlist-tools"><button class="button primary" data-action="play-playlist" data-id="${list.id}" ${list.entries.length ? '' : 'disabled'}>${icon('play')}Putar semua</button><span class="field-hint">Tambahkan video lewat tombol + Playlist di hasil atau riwayat.</span></div>${list.entries.length ? list.entries.slice(0,expandedPlaylists.has(list.id) ? list.entries.length : 60).map((entry,index) => `<div class="playlist-item">${thumb(entry.media,`data-action="play-playlist-entry" data-id="${list.id}" data-index="${index}"`)}<div class="video-details"><span class="video-title">${esc(entry.media.title)}</span><span class="video-sub">${index+1}. ${esc(entry.media.platform)} · ${entry.kind === 'local' ? 'File lokal' : 'Sumber / salinan lokal bila tersedia'}</span></div><div class="playlist-entry-actions"><button class="icon-button" data-action="play-playlist-entry" data-id="${list.id}" data-index="${index}" aria-label="Putar ${esc(entry.media.title)}">${icon('play')}</button><button class="icon-button" data-action="move-playlist-entry" data-id="${list.id}" data-index="${index}" data-direction="-1" ${index===0 ? 'disabled' : ''} aria-label="Pindahkan video ke atas">↑</button><button class="icon-button" data-action="move-playlist-entry" data-id="${list.id}" data-index="${index}" data-direction="1" ${index===list.entries.length-1 ? 'disabled' : ''} aria-label="Pindahkan video ke bawah">↓</button><button class="icon-button" data-action="remove-playlist-entry" data-id="${list.id}" data-entry="${entry.id}" aria-label="Hapus video dari playlist">×</button></div></div>`).join('') : '<p class="playlist-empty">Playlist masih kosong. Tambahkan video dari hasil pemindaian atau riwayat unduhan.</p>'}${list.entries.length>60 && !expandedPlaylists.has(list.id) ? `<button class="text-button load-more" data-action="expand-playlist" data-id="${list.id}">Tampilkan semua ${list.entries.length} video</button>` : ''}</article>`).join('') : `<div class="card empty-state large-empty"><div class="empty-symbol">${icon('play')}</div><h3>Susun tontonan Anda sendiri.</h3><p>Buat playlist, lalu tambahkan video dari akun, playlist YouTube, atau file yang sudah diunduh.</p><button class="button primary" data-action="new-playlist">+ Buat playlist</button></div>`;
}

function openPlaylistDialog(entries = [], renameId = null) {
  playlistDraft = {entries,renameId};
  const existing = state.playlists.find(list => list.id === renameId);
  $('#playlist-dialog-title').textContent = renameId ? 'Ubah nama playlist' : entries.length ? 'Tambahkan ke playlist' : 'Buat playlist';
  $('#playlist-dialog-info').textContent = entries.length ? `${entries.length} video akan ditambahkan. File asli tetap di lokasi semula.` : 'Playlist disimpan di komputer/server ini.';
  $('#playlist-target').innerHTML = '<option value="">Buat playlist baru</option>' + state.playlists.map(list => `<option value="${list.id}">${esc(list.name)}</option>`).join('');
  $('#playlist-target').classList.toggle('hidden',!!renameId || !entries.length);
  $('#playlist-target').previousElementSibling.classList.toggle('hidden',!!renameId || !entries.length);
  $('#playlist-name').value = existing?.name || '';
  $('#playlist-name-field').classList.remove('hidden');
  $('#playlist-name').required = true;
  $('#playlist-submit').disabled = false;
  $('#playlist-dialog').showModal();
  $('#playlist-name').focus();
}

function jobProgress(job) {
  return Math.round(job.items.reduce((sum, item) => sum + (item.status === 'completed' ? 100 : item.progress || 0), 0) / Math.max(1, job.items.length));
}

function qualityLabel(quality) {
  if (quality === 'best') return 'Kualitas terbaik';
  if (quality === 'audio_m4a') return 'Audio M4A';
  if (quality === 'audio_mp3') return 'Audio MP3';
  if (quality === '2160') return 'Maks. 4K (2160p)';
  return `Maks. ${quality}p`;
}

function renderJob(job) {
  const done = job.items.filter(i => i.status === 'completed').length;
  const total = job.items.length;
  const finished = terminal.has(job.status);
  const percent = jobProgress(job);
  const date = new Date(job.created * 1000).toLocaleString('id-ID',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
  let fileIndex = 0;
  const items = job.items.map(original => {
    const item={...original,files:original.status==='deleted'?[]:original.files};
    const firstIndex = fileIndex;
    fileIndex += (item.files || []).length;
    const speed = item.speed > 0 ? `${(item.speed / 1048576).toFixed(1)} MB/dtk` : '';
    const eta = item.eta > 0 ? ` · ${duration(item.eta)} tersisa` : '';
    return `<div class="job-item">${thumb(item,item.files?.length ? `data-action="play-local" data-job="${job.id}" data-media="${item.id}"` : '')}<div class="video-details"><span class="video-title">${esc(item.title)}</span><div class="item-meta"><span>${esc(labels[item.status] || item.status)}${item.skipped ? ' · sudah tersimpan' : ''}${speed ? ` · ${speed}${eta}` : ''}</span>${item.files?.length ? `<span class="item-file-actions"><button class="text-button" data-action="play-local" data-job="${job.id}" data-media="${item.id}">${icon('play')}Play</button><button class="text-button" data-action="add-local-playlist" data-job="${job.id}" data-media="${item.id}">+ Playlist</button><a class="text-button" href="/api/jobs/${job.id}/items/${item.id}/media/${(item.files||[]).findIndex((_,i)=>!item.missing_files?.includes(i))}?download=1">Simpan video ↗</a></span>` : ''}</div>${['downloading','processing'].includes(item.status) ? `<progress max="100" value="${Number(item.progress)||0}" aria-label="Progres ${esc(item.title)}"></progress>` : ''}${item.error ? `<p class="item-error">${esc(item.error)}</p>` : ''}</div></div>`;
  });
  const shownItems = job.expanded ? items : items.slice(0,5);
  return `<article class="card job-card"><div class="job-heading"><div><h2>${esc(job.title)}</h2><p>${esc(job.platform)} · ${done} dari ${total} video · ${esc(qualityLabel(job.quality))}${job.subtitles ? ' · + Subtitle' : ''}</p></div>${badge(job.status)}<span class="job-date">${esc(date)}</span></div><div class="job-progress"><progress max="100" value="${percent}" aria-label="Progres antrean"></progress><span>${percent}%</span></div>${job.error ? `<div class="result-notice">${esc(job.error)}</div>` : ''}<div class="job-items">${shownItems.join('')}${items.length > 5 ? `<button class="text-button load-more" data-action="expand-job" data-id="${job.id}">${job.expanded ? 'Tampilkan lebih sedikit' : `Tampilkan semua ${items.length} video`}</button>` : ''}</div><div class="job-actions">${done ? `<button class="button secondary" data-action="play-job" data-id="${job.id}">${icon('play')}Putar semua (${done})</button><button class="button secondary" data-action="add-job-playlist" data-id="${job.id}">+ Ke playlist</button><a class="button primary" href="/api/jobs/${job.id}/zip">${icon('download')}Simpan ZIP (${done})</a><button class="button secondary" data-action="folder">${icon('folder')}Buka folder</button>` : ''}${finished && done < total ? `<button class="button secondary" data-action="retry-job" data-id="${job.id}">${icon('refresh')}Coba lagi (${total - done})</button>` : ''}${finished && !done ? `<button class="text-button" data-action="delete-job" data-id="${job.id}">Hapus riwayat</button>` : ''}${!finished ? `<button class="button secondary" data-action="${job.status==='paused'?'resume-job':'pause-job'}" data-id="${job.id}">${job.status==='paused'?'Lanjutkan unduhan':'Jeda unduhan'}</button><button class="button danger" data-action="cancel-job" data-id="${job.id}">${icon('close')}Hentikan unduhan</button>` : ''}</div></article>`;
}

const expandedJobs = new Set();
function renderJobs(force = false) {
  const signature = JSON.stringify([state.jobs,[...expandedJobs],state.watch]);
  if (!force && signature === jobsSignature) return;
  jobsSignature = signature;
  const active = state.jobs.filter(j => !terminal.has(j.status));
  const historyItems = state.jobs.filter(j => terminal.has(j.status));
  const empty = (title, text, name) => `<div class="card empty-state large-empty"><div class="empty-symbol">${icon(name)}</div><h3>${title}</h3><p>${text}</p><button class="button secondary" data-view="download">${icon('link')}Tambahkan tautan</button></div>`;
  $('#queue-list').innerHTML = active.length ? active.map(j => renderJob({...j,expanded:expandedJobs.has(j.id)})).join('') : empty('Belum ada unduhan dalam antrean.', 'Pilih video dari hasil pemindaian untuk mulai mengunduh.', 'queue');
  $('#history-list').innerHTML = historyItems.length ? historyItems.map(j => renderJob({...j,expanded:expandedJobs.has(j.id)})).join('') : empty('Riwayat Anda masih kosong.', 'Unduhan yang selesai atau dihentikan akan tersimpan di sini.', 'clock');
  const clearBtn = $('#clear-failed-history');
  if (clearBtn) clearBtn.classList.toggle('hidden', !historyItems.some(j => ['failed', 'cancelled'].includes(j.status) && !j.items.some(i => i.status === 'completed')));
  $('#queue-badge').textContent = active.length;
  $('#stat-active').textContent = active.length;
  $('#stat-completed').textContent = new Set(state.jobs.flatMap(j => j.items.filter(i => i.status === 'completed').flatMap(i => i.files))).size;
  if (state.view === 'queue' && !active.length && historyItems.length && state.jobs.some(j => justFinished.has(j.id))) navigate('history');
}

const justFinished = new Set();
function renderEngine() {
  const signature = JSON.stringify([state.engine,state.apiVersion]);
  if (signature === engineSignature) return;
  engineSignature = signature;
  const engine = state.engine;
  if (!engine) return;
  const versions = engine.versions || {};
  const data = [['yt-dlp',versions['yt-dlp']],['Instaloader',versions.instaloader],['FFmpeg',engine.ffmpeg ? 'Tersedia' : null],['Runtime JavaScript',engine.javascript ? 'Tersedia' : null]];
  $('#engine-details').innerHTML = data.map(([name,version])=>`<div class="engine-row"><span>${esc(name)}</span><span class="${version ? 'installed' : 'missing'}">${esc(version || 'Belum terpasang')}</span></div>`).join('');
  const updateButton = $('#update-engine-button');
  if (updateButton) {
    updateButton.classList.toggle('hidden', engine.can_update === false);
    updateButton.disabled = enginesBusy();
    const label = updateButton.querySelector('span');
    if (label) label.textContent = enginesBusy() ? 'Sedang memperbarui mesin…' : 'Perbarui mesin unduhan';
  }
  const updateStatus = $('#engine-update-status');
  if (updateStatus) {
    const setupMessage = engine.setup?.message || '';
    updateStatus.textContent = setupMessage;
    updateStatus.classList.toggle('hidden', !setupMessage || engine.setup?.status === 'idle');
  }
  const messages = [];
  if (state.apiVersion < 4) messages.push('Server masih memakai versi sebelumnya. Setelah unduhan aktif selesai, tekan Ctrl+C di Terminal, jalankan kembali Mulai.command, lalu muat ulang halaman untuk mengaktifkan perbaikan pemindaian playlist YouTube, progres pemindaian, dan batas waktu respons.');
  if (engine.setup?.message && ['pending','installing','failed'].includes(engine.setup.status)) messages.push(engine.setup.message);
  if (!versions['yt-dlp']) messages.push('Mesin unduhan belum terpasang.');
  if (!versions.instaloader) messages.push('Mesin pemindai profil Instagram belum terpasang.');
  if (!engine.ffmpeg) messages.push('FFmpeg belum tersedia; kualitas terbatas pada video yang sudah menyertakan audio.');
  if (!engine.javascript) messages.push('Runtime JavaScript belum tersedia untuk dukungan YouTube penuh.');
  if (versions['yt-dlp']) {
    const parts = versions['yt-dlp'].split('.').map(Number);
    if (Date.now() - Date.UTC(parts[0], parts[1]-1, parts[2]) > 90*86400000) messages.push('Versi yt-dlp sudah lama. Perbarui agar sesuai dengan perubahan platform.');
  }
  const notice = $('#engine-notice');
  notice.classList.toggle('hidden', !messages.length);
  notice.innerHTML = `${messages.map(esc).join(' ')} <button class="text-button" data-view="settings">Lihat pengaturan ↗</button>`;
}

async function refresh() {
  if (polling) return;
  polling = true;
  try {
    const query = state.currentScan ? `?compact=1&scan_id=${encodeURIComponent(state.currentScan)}` : '?compact=1';
    const result = await api('/api/state' + query);
    state.token = result.token;
    state.connected = true;
    state.jobs.forEach(old => { const job = result.jobs.find(j=>j.id===old.id); if (job && !terminal.has(old.status) && terminal.has(job.status)) justFinished.add(job.id); });
    const previousScans = new Map(state.scans.map(s => [s.id, s]));
    state.scans = result.scans.map(s => s.compact && previousScans.get(s.id)?.items?.length ? {...s, items: previousScans.get(s.id).items, compact: false} : s);
    state.jobs = result.jobs;
    state.playlists = result.playlists || [];
    state.engine = result.engine;
    state.apiVersion = result.api_version || 1;
    state.meta = result.meta || {};
    collectionRefresh(result);
    if (!state.currentScan && state.scans.length) state.currentScan = state.scans[0].id;
    $('#download-path').textContent = result.download_dir;
    $('#folder-short').textContent = result.download_dir.replace(/^.*[/\\]([^/\\]+)$/, './$1');
    $('#folder-short').title = result.download_dir;
    renderScan(); renderJobs(); renderEngine(); renderPlaylists();
    selectionChanged();
    $('#connection').innerHTML = '<span class="status-dot"></span> Berjalan lokal';
    $('#connection').classList.remove('offline');
  } catch {
    state.connected = false;
    $('#connection').innerHTML = '<span class="status-dot"></span> Koneksi terputus';
    $('#connection').classList.add('offline');
  } finally {
    polling = false;
    const scanning = activeScan() && !terminal.has(activeScan().status);
    $('#scan-button').disabled = !state.connected || !!scanning || scanRequestPending || enginesBusy();
    $('#scan-button span').textContent = enginesBusy() ? 'Menyiapkan mesin unduhan…' : scanning ? 'Sedang memindai…' : 'Temukan video';
  }
}

function connectEvents() {
  if (typeof EventSource === 'undefined' || eventSource) return;
  try {
    eventSource = new EventSource('/api/events');
    eventSource.onmessage = () => {
      clearTimeout(sseDebounce);
      sseDebounce = setTimeout(() => { refresh(); schedulePoll(); }, 180);
    };
    eventSource.onerror = () => {
      if (eventSource) { eventSource.close(); eventSource = null; }
      setTimeout(connectEvents, 5000);
    };
  } catch { /* Fallback to adaptive polling */ }
}

function hasActiveWork() {
  return enginesBusy() || state.scans.some(s => !terminal.has(s.status)) || state.jobs.some(j => !terminal.has(j.status) && j.status !== 'paused');
}
function schedulePoll() {
  clearTimeout(pollTimer);
  const sseActive = eventSource && eventSource.readyState === 1;
  const delay = hasActiveWork()
    ? (document.hidden ? 4000 : (sseActive ? 3000 : 1300))
    : (document.hidden ? 25000 : (sseActive ? 15000 : 8000));
  pollTimer = setTimeout(poll, delay);
}
async function poll() {
  await refresh();
  schedulePoll();
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) { clearTimeout(pollTimer); poll(); } });

async function startScan() {
  if (enginesBusy()) { toast('Tunggu pemasangan mesin unduhan selesai.',true); return; }
  if (scanRequestPending || (activeScan() && !terminal.has(activeScan().status))) return;
  scanRequestPending = true;
  $('#scan-button').disabled = true;
  try {
    const dates = dateOptions();
    if (state.apiVersion < 2 && (dates.include_dates || dates.date_from || dates.date_to)) throw new Error('Filter tanggal memerlukan server baru. Setelah unduhan selesai, tekan Ctrl+C di Terminal, jalankan kembali Mulai.command, lalu muat ulang halaman.');
    if (dates.date_from && dates.date_to && dates.date_from > dates.date_to) throw new Error('Tanggal awal tidak boleh melewati tanggal akhir.');
    let scan;
    if (state.mode === 'batch') {
      const urls = ($('#batch-urls')?.value || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      if (!urls.length) throw new Error('Masukkan minimal satu tautan (satu per baris).');
      scan = await api('/api/scans/batch', {urls, ...auth(), ...dates});
    } else {
      scan = await api('/api/scans', {url:scanInputUrl(), limit:Number($('#scan-limit').value), mode:state.mode, ...auth(),...dates});
    }
    state.currentScan = scan.id;
    state.scans.unshift(scan);
    state.selection.clear(); state.manuallySelected = false; state.filter = ''; state.visible = 60;
    renderScan(true);
    settings.limit = $('#scan-limit').value;
    settings.quality = $('#quality').value;
    settings.datePreset = $('#date-preset').value; settings.dateFrom = $('#date-from').value; settings.dateTo = $('#date-to').value; settings.includeDates = $('#include-dates').checked;
    localStorage.setItem('ambil-settings', JSON.stringify(settings));
    toast('Pemindaian dimulai. Video akan muncul bertahap.');
  } catch (error) { toast(error.message, true); }
  finally { scanRequestPending = false; await refresh(); schedulePoll(); }
}

$('#scan-form').addEventListener('submit', event => { event.preventDefault(); startScan(); });
$('#player-dialog').addEventListener('close', () => { releasePlayer(); playerContext = null; playbackQueue = null; });
$('#video-player').addEventListener('ended', () => { if ($('#player-dialog').open) { watchSave(true); advanceQueue(1,true); } });
$('#player-repeat').addEventListener('change', renderPlayerQueue);
$('#player-shuffle').addEventListener('change', shuffleQueue);
$('#playlist-target').addEventListener('change', () => { const create = !$('#playlist-target').value; $('#playlist-name-field').classList.toggle('hidden',!create); $('#playlist-name').required = create; });
$('#playlist-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!playlistDraft || $('#playlist-submit').disabled) return;
  $('#playlist-submit').disabled = true;
  try {
    const {entries,renameId} = playlistDraft;
    const target = renameId || $('#playlist-target').value;
    const payload = {entries:entries.map(({media,id,...ref})=>ref)};
    if (!target || renameId) payload.name = $('#playlist-name').value;
    const list = await api(target ? `/api/playlists/${target}/edit` : '/api/playlists',payload);
    state.playlists = [list,...state.playlists.filter(item=>item.id!==list.id)]; renderPlaylists(true);
    $('#playlist-dialog').close(); playlistDraft = null;
    toast(entries.length ? 'Video ditambahkan ke playlist.' : 'Playlist disimpan.');
    if (!entries.length) navigate('playlists');
  } catch (error) { $('#playlist-dialog-info').textContent = error.message; }
  finally { $('#playlist-submit').disabled = false; }
});
$('#player-file').addEventListener('change', event => selectLocalFile(Number(event.target.value)));
$('#player-speed').addEventListener('change', event => { const rate=Number(event.target.value); $('#video-player').playbackRate=rate; youtubePlayer?.setPlaybackRate?.(rate);savePlayerPreferences({player_rate:rate}); });
$('#video-player').addEventListener('loadedmetadata', () => { if ($('#player-dialog').open) $('#player-placeholder').classList.add('hidden'); });
$('#video-player').addEventListener('playing', () => { if ($('#player-dialog').open) { $('#player-placeholder').classList.add('hidden'); playerStatus('Sedang diputar · gunakan kontrol pemutar untuk volume, durasi, dan layar penuh.'); } });
$('#video-player').addEventListener('error', () => { if ($('#player-dialog').open && $('#video-player').getAttribute('src')) mediaPlaybackFailed(playerContext?.localPlayback ? 'Versi pemutar belum bisa dibaca. Tekan Coba lagi untuk menyiapkan ulang atau periksa apakah file telah dipindahkan.' : 'Pratinjau terputus atau dibatasi sumber. Tekan Coba lagi untuk memperbarui pratinjau.'); });
$('#source-url').addEventListener('input', sourceHint);
$('#batch-urls')?.addEventListener('input', sourceHint);
$('#recent-scan-select')?.addEventListener('change', async event => {
  const id = event.target.value;
  if (!id) return;
  state.currentScan = id;
  state.selection.clear(); state.manuallySelected = false; state.filter = ''; state.visible = 60;
  const current = state.scans.find(s => s.id === id);
  if (current?.compact) {
    try {
      const full = await api(`/api/scans/${id}`);
      state.scans = state.scans.map(s => s.id === id ? {...full, item_count: (full.items || []).length} : s);
    } catch (error) { toast(error.message, true); }
  }
  renderScan(true);
  selectionChanged();
});
$('#confirm-dialog')?.addEventListener('close', () => { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); } });
$('#tag-form')?.addEventListener('submit', async event => {
  event.preventDefault();
  if (!tagTargetItem) return;
  try {
    const tags = $('#tag-input').value.split(',').map(s => s.trim()).filter(Boolean);
    const note = $('#note-input').value.trim();
    await api('/api/library/meta', {item_id: tagTargetItem, tags, note});
    $('#tag-dialog').close();
    tagTargetItem = null;
    await refresh();
    if (state.view === 'library') await loadLibrary();
    toast('Tag & catatan video disimpan.');
  } catch (error) { toast(error.message, true); }
});
document.addEventListener('keydown', event => {
  if (!$('#player-dialog')?.open) return;
  if (event.target.closest('input, textarea, select')) return;
  const video = $('#video-player');
  const nativeVisible = video && !video.classList.contains('hidden');
  if (event.key === ' ' || event.key.toLowerCase() === 'k') {
    if (nativeVisible) { event.preventDefault(); if (video.paused) video.play().catch(()=>{}); else video.pause(); }
  } else if (event.key === 'ArrowLeft' && nativeVisible) {
    event.preventDefault(); video.currentTime = Math.max(0, video.currentTime - 5);
  } else if (event.key === 'ArrowRight' && nativeVisible) {
    event.preventDefault(); video.currentTime = Math.min(video.duration || video.currentTime + 5, video.currentTime + 5);
  } else if (event.key === 'ArrowUp' && nativeVisible) {
    event.preventDefault(); video.volume = Math.min(1, Math.round((video.volume + 0.1) * 10) / 10);
  } else if (event.key === 'ArrowDown' && nativeVisible) {
    event.preventDefault(); video.volume = Math.max(0, Math.round((video.volume - 0.1) * 10) / 10);
  } else if (event.key.toLowerCase() === 'm' && nativeVisible) {
    event.preventDefault(); video.muted = !video.muted;
  } else if (event.key.toLowerCase() === 'f' && nativeVisible) {
    event.preventDefault(); if (document.fullscreenElement) document.exitFullscreen?.(); else video.requestFullscreen?.();
  } else if (event.key.toLowerCase() === 'n' && playbackQueue) {
    event.preventDefault(); advanceQueue(1);
  } else if (event.key.toLowerCase() === 'p' && playbackQueue) {
    event.preventDefault(); advanceQueue(-1);
  }
});
$('#date-preset').addEventListener('change',syncDateFilter);
$('#quality').addEventListener('change', () => { settings.quality = $('#quality').value; localStorage.setItem('ambil-settings',JSON.stringify(settings)); });
$('#include-subtitles').addEventListener('change', () => { settings.includeSubtitles = $('#include-subtitles').checked; localStorage.setItem('ambil-settings',JSON.stringify(settings)); });
$('#browser-session').addEventListener('change', () => $('#cookie-upload').classList.toggle('hidden', $('#browser-session').value !== 'file'));
$('#save-settings').addEventListener('click', () => {
  const browser = $('#browser-session').value;
  if (browser === 'file' && !settings.cookie_id) { toast('Impor file cookies terlebih dahulu.', true); return; }
  settings.browser = browser;
  localStorage.setItem('ambil-settings', JSON.stringify(settings));
  syncSettings();
  toast('Pengaturan sesi disimpan. Berlaku untuk pemindaian dan percobaan ulang berikutnya.');
});
$('#cookie-file').addEventListener('change', async event => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 2*1024*1024 - 1000) { toast('File cookies maksimal 2 MB.', true); return; }
  try {
    $('#cookie-status').textContent = 'Mengimpor file cookies…';
    const result = await api('/api/cookies', {content:await file.text()});
    settings.cookie_id = result.cookie_id;
    settings.browser = 'file';
    localStorage.setItem('ambil-settings', JSON.stringify(settings));
    syncSettings(); toast('Cookies diimpor dan sesi file diaktifkan.');
  } catch (error) { $('#cookie-status').textContent = error.message; toast(error.message,true); }
  event.target.value = '';
});

document.addEventListener('error', event => { if (event.target instanceof HTMLImageElement) event.target.classList.add('broken'); }, true);

document.addEventListener('input', event => {
  if (event.target.id === 'video-filter') {
    const position = event.target.selectionStart;
    state.filter = event.target.value;
    state.visible = 60;
    renderScan(true);
    const field = $('#video-filter');
    field.focus(); field.setSelectionRange(position,position);
  }
});

document.addEventListener('change', event => {
  const element = event.target;
  if (element.id === 'video-sort') { state.sort=element.value;settings.sort=state.sort;localStorage.setItem('ambil-settings',JSON.stringify(settings));renderScan(true);selectionChanged(); }
  if (element.matches('[data-item]')) {
    state.manuallySelected = true;
    if (element.checked) state.selection.add(element.dataset.item); else state.selection.delete(element.dataset.item);
    selectionChanged();
  }
  if (element.id === 'select-all') {
    state.manuallySelected = true;
    (activeScan()?.items || []).filter(i => i.available).forEach(item => { if (element.checked) state.selection.add(item.id); else state.selection.delete(item.id); });
    renderScan(true);
  }
});

document.addEventListener('click', async event => {
  const target = event.target.closest('button, a');
  if (!target) return;
  if (target.dataset.view) { navigate(target.dataset.view); return; }
  if (target.dataset.mode) {
    state.mode = target.dataset.mode;
    $$('.mode-button').forEach(el => { el.classList.toggle('active',el===target); el.setAttribute('aria-pressed',String(el===target)); });
    const isBatch = state.mode === 'batch';
    $('#single-url-wrap')?.classList.toggle('hidden', isBatch);
    $('#batch-url-wrap')?.classList.toggle('hidden', !isBatch);
    if ($('#source-url')) $('#source-url').required = !isBatch;
    if ($('#batch-urls')) $('#batch-urls').required = isBatch;
    sourceHint(); return;
  }
  const action = target.dataset.action;
  if (!action || collectionActions.has(action)) return;
  const id = target.dataset.id;
  if (action === 'toggle-theme') {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    settings.theme = next; localStorage.setItem('ambil-settings', JSON.stringify(settings));
    applyTheme(next);
    savePlayerPreferences({theme: next});
    return;
  }
  if (action === 'confirm-ok') { const r = confirmResolver; confirmResolver = null; $('#confirm-dialog').close(); if (r) r(true); return; }
  if (action === 'confirm-cancel') { const r = confirmResolver; confirmResolver = null; $('#confirm-dialog').close(); if (r) r(false); return; }
  if (action === 'close-tag') { $('#tag-dialog').close(); tagTargetItem = null; return; }
  if (action === 'paste-url') {
    try {
      const text = await navigator.clipboard.readText();
      if (!text.trim()) { toast('Clipboard kosong.', true); return; }
      if (state.mode === 'batch') { $('#batch-urls').value = text.trim(); }
      else { $('#source-url').value = text.trim(); $('#source-url').focus(); }
      sourceHint();
    } catch { toast('Izin clipboard ditolak browser. Gunakan Cmd+V / Ctrl+V.', true); }
    return;
  }
  if (action === 'player-copy-link' && playerContext?.item?.url) { await copyText(playerContext.item.url, 'Tautan sumber disalin.'); return; }
  if (action === 'player-copy-caption' && playerContext?.item?.caption) { await copyText(playerContext.item.caption, 'Caption video disalin.'); return; }
  if (action === 'player-reveal' && playerContext?.jobId) {
    try { await api(`/api/jobs/${playerContext.jobId}/items/${playerContext.itemId}/reveal`, {index: playerContext.localIndex || 0}); toast('Membuka lokasi file.'); }
    catch (error) { toast(error.message, true); }
    return;
  }
  if (action === 'clip-set-start') { $('#clip-start').value = Number($('#video-player').currentTime || 0).toFixed(1); return; }
  if (action === 'clip-set-end') { $('#clip-end').value = Number($('#video-player').currentTime || 0).toFixed(1); return; }
  if ((action === 'clip-export-video' || action === 'clip-export-audio') && playerContext?.jobId) {
    target.disabled = true;
    $('#clip-status').textContent = action === 'clip-export-audio' ? 'Mengekstrak audio MP3…' : 'Memotong klip MP4…';
    $('#clip-download-link').classList.add('hidden');
    try {
      const payload = action === 'clip-export-audio'
        ? {index: playerContext.localIndex || 0, mode: 'audio'}
        : {index: playerContext.localIndex || 0, mode: 'clip', start: Number($('#clip-start').value), end: Number($('#clip-end').value)};
      const result = await api(`/api/jobs/${playerContext.jobId}/items/${playerContext.itemId}/clip`, payload);
      $('#clip-download-link').href = result.url;
      $('#clip-download-link').classList.remove('hidden');
      $('#clip-status').textContent = `Selesai: ${result.relative} (${bytes(result.bytes)}).`;
      toast('Klip/audio berhasil dibuat di folder Clips.');
    } catch (error) { $('#clip-status').textContent = error.message; toast(error.message, true); }
    finally { target.disabled = false; }
    return;
  }
  if (action === 'help') { $('#help-dialog').showModal(); return; }
  if (action === 'close-help') { $('#help-dialog').close(); return; }
  if (action === 'close-player') { $('#player-dialog').close(); return; }
  if (action === 'close-playlist') { $('#playlist-dialog').close(); playlistDraft = null; return; }
  if (action === 'player-prev') { advanceQueue(-1); return; }
  if (action === 'player-next') { advanceQueue(1); return; }
  if (action === 'queue-track') { playQueueEntry(Number(target.dataset.index)); return; }
  if (action === 'play-scan' || action === 'play-selected') { const scan=activeScan(); playQueue(sourceEntries(scan,action==='play-selected'),scan?.title || 'Hasil pemindaian'); return; }
  if (action === 'play-job') { const job=state.jobs.find(j=>j.id===id); playQueue(localEntries(job),job?.title || 'Koleksi lokal'); return; }
  if (action === 'play-playlist' || action === 'play-playlist-entry') { const list=state.playlists.find(p=>p.id===id); if(list) playQueue(list.entries,list.name,Number(target.dataset.index)||0); return; }
  if (action === 'new-playlist' || action === 'rename-playlist') { openPlaylistDialog([],action==='rename-playlist' ? id : null); return; }
  if (action === 'add-selected-playlist') { const entries=sourceEntries(activeScan(),true); if(entries.length) openPlaylistDialog(entries); else toast('Pilih video terlebih dahulu.',true); return; }
  if (action === 'add-source-playlist') { const scan=state.scans.find(s=>s.id===target.dataset.scan); openPlaylistDialog(sourceEntries(scan).filter(e=>e.item_id===target.dataset.media)); return; }
  if (action === 'add-job-playlist' || action === 'add-local-playlist') { const job=state.jobs.find(j=>j.id===(target.dataset.job||id)); const entries=localEntries(job).filter(e=>action==='add-job-playlist'||e.item_id===target.dataset.media); if(entries.length) openPlaylistDialog(entries); return; }
  if (action === 'expand-playlist') { expandedPlaylists.add(id); renderPlaylists(true); return; }
  if (action === 'play-source') { openSourcePlayer(target.dataset.scan,target.dataset.media); return; }
  if (action === 'play-local') { const item=state.jobs.find(j=>j.id===target.dataset.job)?.items.find(i=>i.id===target.dataset.media);openLocalPlayer(target.dataset.job,target.dataset.media,(item?.files||[]).findIndex((_,i)=>!item.missing_files?.includes(i))); return; }
  if (action === 'retry-preview') { if (playerContext?.localMediaUrl) prepareLocalMedia(playerContext.localMediaUrl,true); else if (playerContext?.kind === 'source') { if(playbackQueue) playQueueEntry(playbackQueue.index); else openSourcePlayer(playerContext.scanId,playerContext.itemId); } return; }
  if (action === 'clear-url') { $('#source-url').value=''; $('#source-url').focus(); sourceHint(); return; }
  if (action === 'example') {
    navigate('download');
    if (state.mode === 'batch') $('[data-mode="auto"]')?.click();
    $('#source-url').value='https://www.instagram.com/mindtrap.id/'; $('#source-url').focus(); sourceHint(); return;
  }
  if (action === 'load-more') { state.visible += 60; renderScan(true); return; }
  if (action === 'expand-job') { if (expandedJobs.has(id)) expandedJobs.delete(id); else expandedJobs.add(id); renderJobs(true); return; }
  if (action === 'rescan') { startScan(); return; }
  target.disabled = true;
  const actionGeneration = playerGeneration;
  try {
    if (action === 'delete-playlist') { await api(`/api/playlists/${id}/delete`,{}); state.playlists=state.playlists.filter(p=>p.id!==id); renderPlaylists(true); toast('Playlist dihapus. File video tetap tersimpan.'); }
    if (action === 'remove-playlist-entry') { const list=await api(`/api/playlists/${id}/items/${target.dataset.entry}/remove`,{}); state.playlists=state.playlists.map(p=>p.id===id ? list : p); renderPlaylists(true); }
    if (action === 'move-playlist-entry') {
      const list=state.playlists.find(p=>p.id===id), index=Number(target.dataset.index), next=index+Number(target.dataset.direction);
      if(list && next>=0 && next<list.entries.length) { const ids=list.entries.map(e=>e.id); [ids[index],ids[next]]=[ids[next],ids[index]]; const updated=await api(`/api/playlists/${id}/order`,{ids}); state.playlists=state.playlists.map(p=>p.id===id ? updated : p); renderPlaylists(true); }
    }
    if (['download','download-all','retry-job'].includes(action) && enginesBusy()) throw new Error('Tunggu pemasangan mesin unduhan selesai.');
    if (action === 'player-download' && playerContext?.kind === 'source') {
      if (enginesBusy()) throw new Error('Tunggu pemasangan mesin unduhan selesai.');
      const generation = playerGeneration;
      const job = await api('/api/jobs',{scan_id:playerContext.scanId,item_ids:[playerContext.itemId],quality:$('#quality').value,subtitles:$('#include-subtitles').checked,...auth()});
      state.jobs.unshift(job); renderJobs(true);
      if (generation === playerGeneration) { target.innerHTML = `${icon('check')}Ditambahkan ke antrean`; target.dataset.queued = 'true'; }
      toast('Video ditambahkan ke antrean unduhan.');
      await refresh();
      schedulePoll();
      return;
    }
    if (action === 'folder') { await api('/api/folder',{}); toast('Membuka folder unduhan.'); }
    if (action === 'cancel-scan') { await api(`/api/scans/${id}/cancel`,{}); toast('Pemindaian dihentikan. Video yang sudah ditemukan tetap tersedia.'); }
    if (action === 'cancel-job') { await api(`/api/jobs/${id}/cancel`,{}); toast('Unduhan dihentikan. Video yang selesai tetap tersimpan.'); }
    if (action === 'retry-job') { await api(`/api/jobs/${id}/retry`,auth()); navigate('queue'); toast('Video yang belum selesai masuk antrean lagi.'); }
    if (action === 'download' || action === 'download-all') {
      const scan = activeScan();
      if(action==='download-all'&&!terminal.has(scan.status)&&scan.phase!=='dates')throw new Error('Tunggu daftar playlist selesai dikumpulkan sebelum mengunduh semua.');
      const keys = orderedItems(scan).filter(i => i.available && (action==='download-all'||state.selection.has(i.id))).map(i => i.id);
      if (!keys.length) throw new Error('Pilih minimal satu video.');
      const job = await api('/api/jobs',{scan_id:scan.id,item_ids:keys,quality:$('#quality').value,subtitles:$('#include-subtitles').checked,...auth()});
      state.jobs.unshift(job); renderJobs(true); navigate('queue');
      toast(`${keys.length} video ditambahkan ke antrean unduhan.`);
    }
    await refresh();
    schedulePoll();
  } catch (error) { toast(error.message,true); }
  finally { if (target.isConnected && !target.dataset.queued && (action !== 'player-download' || actionGeneration === playerGeneration)) target.disabled = false; }
});

// Collection and player state are persisted on the server for portable backups.
let collectionRows = [], collectionTotal = 0, collectionOffset = 0, collectionBusy = false;
let collectionSelected = new Set(), collectionSignature = '', collectionTimer = null, collectionRequest = 0;
let favoritesSignature = '', preferenceLoaded = false, backupId = null, importId = null;
let watchRef = null, watchResume = 0, watchReady = false, watchSequence = 0;
const watchSession = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
let nextPreparation = null, preparationEpoch = 0;

function collectionNavigate(view) {
  if (view === 'library') loadLibrary();
  if (view === 'storage') loadStorage();
  if (view === 'favorites') renderFavorites();
  if (view === 'settings') syncPreferences();
}
function collectionRefresh(result) {
  state.preferences = result.preferences || {};
  state.watch = result.watch || {};
  state.favorites = result.favorites || [];
  state.downloaded = new Set(result.downloaded_ids || []);
  renderFavorites();
  if(state.view==='library'&&!collectionTimer)loadLibrary();
  if (!preferenceLoaded && result.preferences) { syncPreferences(); preferenceLoaded = true; }
}
function watchBadge(item, index = 0) {
  const progress = state.watch?.[`${item.id}:${index}`];
  const status = progress?.status;
  return `${state.downloaded?.has(item.id) ? '<span class="owned-label">✓ Sudah diunduh</span>' : ''}${status === 'completed' ? '<span class="watch-label">✓ Selesai ditonton</span>' : status === 'in_progress' ? `<span class="watch-label">Lanjut ${duration(progress.position)}</span>` : ''}`;
}
function syncPreferences() {
  const p = state.preferences || {};
  $('#pref-rate').value = p.download_rate_mib ?? 0;
  $('#pref-cache').value = p.cache_limit_mib ?? 2048;
  $('#pref-threads').value = p.conversion_threads ?? 2;
  if ($('#pref-concurrent')) $('#pref-concurrent').value = p.max_concurrent_downloads ?? 1;
  if ($('#pref-folder-account')) $('#pref-folder-account').checked = p.folder_by_account ?? false;
  if ($('#pref-theme')) $('#pref-theme').value = p.theme || 'system';
  $('#pref-resume').checked = p.auto_resume ?? false;
  $('#pref-preload').checked = p.preload_next ?? true;
  applyTheme(p.theme || settings.theme || 'system');
}
async function savePlayerPreferences(values) {
  Object.assign(state.preferences || (state.preferences = {}), values);
  if (state.apiVersion >= 3) {
    try { await api('/api/preferences', values); } catch (error) { toast(error.message, true); }
  }
}
function watchBegin(context, index = 0) {
  watchRef = context.kind === 'local' ? {kind:'local',job_id:context.jobId,item_id:context.itemId,index} : {kind:'source',scan_id:context.scanId,item_id:context.itemId,index};
  const saved = state.watch?.[`${context.itemId}:${index}`];
  watchResume = saved?.status === 'in_progress' ? saved.position : 0;
  watchReady = false;
}
function watchSave(completed = false, keepalive = false) {
  if (!watchRef || state.apiVersion < 3 || !watchReady) return;
  const video = $('#video-player'), isYoutube = youtubePlayer && !$('#source-player').classList.contains('hidden');
  let position, length;
  try {
    position = isYoutube ? youtubePlayer.getCurrentTime?.() : video.currentTime;
    length = isYoutube ? youtubePlayer.getDuration?.() : video.duration;
  } catch { return; }
  if (!Number.isFinite(position) || !Number.isFinite(length) || length <= 0) return;
  const payload = {...watchRef,position,duration:length,completed,session:watchSession,sequence:++watchSequence};
  const status = completed || position/length >= .95 ? 'completed' : position > 0 ? 'in_progress' : 'unwatched';
  (state.watch || (state.watch = {}))[`${watchRef.item_id}:${watchRef.index}`] = {position,duration:length,status};
  fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json','X-App-Token':state.token},body:JSON.stringify(payload),keepalive}).catch(()=>{});
}
function restoreNativePosition() {
  const video = $('#video-player');
  if (!watchRef || !$('#player-dialog').open) return;
  if (watchResume > 0 && Number.isFinite(video.duration)) video.currentTime = Math.min(watchResume,Math.max(0,video.duration-.5));
  watchReady = true;
  video.playbackRate = Number($('#player-speed').value);
  video.volume = state.preferences?.player_volume ?? 1;
}
function youtubeReady(event) {
  if (watchResume > 0) event.target.seekTo?.(watchResume,true);
  event.target.setPlaybackRate?.(state.preferences?.player_rate || 1);
  event.target.setVolume?.(Math.round((state.preferences?.player_volume ?? 1)*100));
  $('#player-speed-field').classList.remove('hidden');
  watchReady = true;
}
function entryKey(entry) { return entry ? `${entry.kind}:${entry.job_id || entry.scan_id}:${entry.item_id}:${entry.index || 0}` : ''; }
function currentQueueEntry() { return playbackQueue?.entries[playbackQueue.index]; }
function releaseCollectionPlayer() {
  watchSave(false,true); watchRef = null; watchReady = false;
  const current=currentQueueEntry();
  if (nextPreparation && !(current && (entryKey(current)===nextPreparation.key || current.kind==='source'&&current.item_id===nextPreparation.item&&Number(current.index||0)===nextPreparation.index))) cancelNextPreparation();
}
function cancelNextPreparation() {
  preparationEpoch++;
  if (nextPreparation?.id) api(`/api/local-playback/${nextPreparation.id}/cancel`,{}).catch(()=>{});
  nextPreparation = null;
}
async function prepareNextVideo() {
  if (state.apiVersion < 3 || !state.preferences?.preload_next || !playbackQueue || !playerContext?.compatAttempted) return;
  let next = playbackQueue.index+1;
  if (next >= playbackQueue.entries.length) { if (!$('#player-repeat').checked) return; next = 0; }
  let entry = playbackQueue.entries[next];
  if(entry.item_id===currentQueueEntry()?.item_id && Number(entry.index||0)===Number(currentQueueEntry()?.index||0))return;
  if (entry.kind === 'source') {
    const local = state.jobs.flatMap(localEntries).find(e=>e.item_id===entry.item_id);
    if (!local) return;
    entry = local;
  }
  if (entryKey(entry) === entryKey(currentQueueEntry()) || nextPreparation?.key === entryKey(entry)) return;
  cancelNextPreparation();
  const epoch = preparationEpoch, key = entryKey(entry);
  nextPreparation = {key,item:entry.item_id,index:entry.index||0};
  try {
    const record = await api(`/api/jobs/${entry.job_id}/items/${entry.item_id}/playback`,{index:entry.index || 0,background:true});
    if (epoch !== preparationEpoch) { api(`/api/local-playback/${record.id}/cancel`,{}).catch(()=>{}); return; }
    nextPreparation = {key,id:record.id,item:entry.item_id,index:entry.index||0};
  } catch { if (epoch === preparationEpoch) nextPreparation = null; }
}
function bytes(value) {
  if (!value) return '0 B';
  const units = ['B','KiB','MiB','GiB','TiB'], power = Math.min(4,Math.floor(Math.log(value)/Math.log(1024)));
  return `${(value/1024**power).toLocaleString('id-ID',{maximumFractionDigits:power ? 1 : 0})} ${units[power]}`;
}
function selectedCollection() { return collectionRows.filter(r=>collectionSelected.has(r.id)); }
function rowEntries(row) {
  return row.files.length ? row.files.map(ref=>({...ref,media:{...row,title:row.title+(row.files.length>1 ? ` · ${ref.index+1}` : '')}})) : row.source_ref ? [{...row.source_ref,media:row}] : [];
}
async function loadLibrary(reset = false) {
  if (reset) { collectionOffset = 0; collectionSelected.clear(); collectionRequest++; }
  if (state.apiVersion < 3) { $('#library-summary').textContent = 'Mulai ulang server untuk mengaktifkan Perpustakaan.'; return; }
  if (collectionBusy) { clearTimeout(collectionTimer);collectionTimer=setTimeout(()=>loadLibrary(),300);return; }
  collectionBusy = true;
  const request = collectionRequest;
  clearTimeout(collectionTimer);
  try {
    const params = new URLSearchParams(new FormData($('#library-form')));
    params.set('offset',collectionOffset); params.set('limit',48);
    const result = await api(`/api/library?${params}`);
    if (request !== collectionRequest) return;
    collectionRows = result.items; collectionTotal = result.total;
    for (const [name,values,label] of [['platform',result.platforms,'Semua platform'],['account',result.accounts,'Semua akun'],['tag',result.tags || [],'Semua tag']]) {
      const select = $(`[name="${name}"]`,$('#library-form'));
      if (!select) continue;
      const value = select.value;
      select.innerHTML = `<option value="">${label}</option>`+values.map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join(''); select.value = value;
    }
    renderLibrary();
  } catch(error) { $('#library-summary').textContent = error.message; }
  finally { collectionBusy = false; if (state.view === 'library') collectionTimer = setTimeout(()=>loadLibrary(),5000); }
}
function renderLibrary() {
  $('#library-summary').textContent = `${collectionTotal} video · ${collectionSelected.size} dipilih${collectionTotal ? ` · ${collectionOffset+1}–${Math.min(collectionOffset+48,collectionTotal)}` : ''}`;
  $('#library-prev').disabled = collectionOffset === 0;
  $('#library-next').disabled = collectionOffset+48 >= collectionTotal;
  $('#library-select-all').checked = collectionRows.length > 0 && collectionRows.every(r=>collectionSelected.has(r.id));
  $('#library-select-all').indeterminate = collectionSelected.size > 0 && !$('#library-select-all').checked;
  const signature = JSON.stringify([collectionRows,[...collectionSelected]]);
  if (signature === collectionSignature) return;
  collectionSignature = signature;
  $('#library-list').innerHTML = collectionRows.length ? collectionRows.map(row=>{
    const watch = row.watch || {}, image = row.thumbnail_url || (row.downloaded ? '' : safeImage(row.thumbnail));
    const tags = (row.tags || []).map(t => `<span class="tag-pill">#${esc(t)}</span>`).join('');
    return `<article class="card library-card"><div class="library-image"><button data-action="library-play" data-id="${esc(row.id)}" aria-label="Play ${esc(row.title)}">${image ? `<img src="${esc(image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : icon('play')}<span class="library-duration">${duration(row.duration)}</span></button><label class="library-check"><input type="checkbox" data-library-item="${esc(row.id)}" aria-label="Pilih ${esc(row.title)}" ${collectionSelected.has(row.id) ? 'checked' : ''}></label><button class="library-star${row.starred ? ' starred' : ''}" data-action="library-star" data-id="${esc(row.id)}" aria-label="${row.starred ? 'Hapus tanda bintang' : 'Tandai bintang'}" title="${row.starred ? 'Ditandai' : 'Tandai video'}">${icon('star')}</button>${watch.duration ? `<progress max="${Number(watch.duration)}" value="${Number(watch.position)||0}" aria-label="Progres tontonan"></progress>` : ''}</div><div class="library-info"><h3>${esc(row.title)}</h3><p>${esc(row.uploader || row.platform)} · ${esc(uploadLabel(row))}</p><div class="library-badges">${row.downloaded ? `<span class="owned-label">Lokal · ${bytes(row.files.reduce((n,f)=>n+f.bytes,0))}</span>` : '<span>Belum diunduh</span>'}<span class="watch-label">${watch.status==='completed' ? '✓ Selesai ditonton' : watch.status==='in_progress' ? `Lanjut ${duration(watch.position)}` : 'Belum ditonton'}</span>${tags}</div><div class="collection-toolbar"><button class="text-button" data-action="library-play" data-id="${esc(row.id)}">${watch.status==='in_progress' ? 'Lanjutkan' : 'Play'}</button><button class="text-button" data-action="library-add" data-id="${esc(row.id)}">+ Playlist</button><button class="text-button" data-action="library-tag" data-id="${esc(row.id)}">Tag</button>${row.caption ? `<button class="text-button" data-action="library-copy-caption" data-id="${esc(row.id)}">Salin caption</button>` : ''}${row.files?.length ? `<button class="text-button" data-action="library-reveal" data-id="${esc(row.id)}">Finder</button>` : ''}<button class="text-button" data-action="watch-reset" data-id="${esc(row.id)}">Reset tontonan</button></div></div></article>`;
  }).join('') : '<div class="card empty-state"><h3>Belum ada video yang cocok.</h3><p>Ubah filter atau mulai dari tautan sumber di Pengunduh.</p></div>';
}
function safeImage(value) { try { const url = new URL(value); return url.protocol==='https:' ? url.href : ''; } catch { return ''; } }
function renderFavorites() {
  const signature = JSON.stringify(state.favorites || []);
  if (signature === favoritesSignature) return;
  favoritesSignature = signature;
  $('#favorite-list').innerHTML = (state.favorites || []).length ? state.favorites.map(f=>`<article class="card favorite-card"><div><h2>${esc(f.name)}</h2><p>${esc(f.platform)} · ${esc(f.url)}</p></div><div class="collection-toolbar"><button class="button primary" data-action="favorite-scan" data-id="${esc(f.id)}">Periksa video baru</button><button class="button secondary" data-action="favorite-use" data-id="${esc(f.id)}">Atur filter & jumlah</button><button class="text-button" data-action="favorite-delete" data-id="${esc(f.id)}">Hapus sumber</button></div></article>`).join('') : '<div class="card empty-state"><h3>Simpan akun yang sering Anda kunjungi.</h3><p>Tambahkan sumber di atas, atau gunakan Simpan sumber di Pengunduh.</p></div>';
}
async function loadStorage() {
  try {
    const data = await api('/api/storage');
    loadArchiveList();
    $('#storage-details').innerHTML = [['Video lokal',`${data.video_count} video / ${data.file_count} file · ${bytes(data.video_bytes)}`],['Ruang disk tersedia',`${bytes(data.disk_free)} / ${bytes(data.disk_total)}`],['Cache pemutar',`${bytes(data.playback_bytes)} / ${bytes(data.cache_limit_bytes)}`],['Thumbnail lokal',bytes(data.thumbnail_bytes)],['Arsip backup',bytes(data.backup_bytes)]].map(([k,v])=>`<div class="engine-row"><span>${k}</span><strong>${esc(v)}</strong></div>`).join('') + (data.collections||[]).map(c=>`<div class="engine-row"><span>${esc(c.name)} · ${c.files} file</span><strong>${bytes(c.bytes)}</strong></div>`).join('');
  } catch(error) { $('#storage-details').textContent = error.message; }
}
async function loadArchiveList() {
  try {
    const result=await api('/api/backups');
    $('#backup-archives').innerHTML=(result.items||[]).filter(r=>r.kind==='export'&&r.status==='ready'&&r.id!==backupId).map(r=>`<div class="collection-toolbar"><a class="text-button" href="${esc(r.download_url)}">Backup ${esc(new Date(r.created*1000).toLocaleString('id-ID'))} ↗</a><button class="text-button" data-action="archive-delete" data-id="${esc(r.id)}">Hapus arsip</button></div>`).join('');
  } catch { /* The main backup status remains available if listing fails. */ }
}
async function monitorArchive(id, importing = false) {
  const prefix = importing ? 'import' : 'backup';
  while ((importing ? importId : backupId) === id) {
    const record = await api(`/api/backups/${id}`);
    $(`#${prefix}-progress`).classList.toggle('hidden',['ready','completed','failed','cancelled'].includes(record.status));
    $(`#${prefix}-progress`).value = record.progress || 0;
    $(`#${prefix}-status`).textContent = record.error || ({queued:'Menunggu…',writing:`Membuat backup… ${record.progress}%`,importing:`Memulihkan koleksi… ${record.progress}%`,ready:'Backup siap disimpan.',completed:'Impor selesai. Koleksi sudah diperbarui.',cancelled:'Arsip dibatalkan.'}[record.status] || record.status);
    if (record.status==='ready' && !importing) { $('#backup-save').href=record.download_url; $('#backup-save').classList.remove('hidden'); loadStorage(); return; }
    if (['completed','failed','cancelled'].includes(record.status)) { if(importing) { $('#import-preview').classList.add('hidden');if(record.status==='completed')$('#import-discard').classList.add('hidden');await refresh(); } loadStorage(); return; }
    await new Promise(resolve=>setTimeout(resolve,800));
  }
}
$('#library-form').addEventListener('submit',event=>{event.preventDefault();loadLibrary(true);});
$('#library-select-all').addEventListener('change',event=>{collectionRows.forEach(row=>{if(event.target.checked)collectionSelected.add(row.id);else collectionSelected.delete(row.id);});renderLibrary();});
document.addEventListener('change',event=>{if(event.target.matches('[data-library-item]')){const id=event.target.dataset.libraryItem;if(event.target.checked)collectionSelected.add(id);else collectionSelected.delete(id);renderLibrary();}});
$('#favorite-form').addEventListener('submit',async event=>{event.preventDefault();try{await api('/api/favorites',{name:$('#favorite-name').value,url:$('#favorite-url').value});$('#favorite-form').reset();await refresh();toast('Sumber favorit disimpan.');}catch(error){toast(error.message,true);}});
$('#preferences-form').addEventListener('submit',async event=>{event.preventDefault();try{const theme=$('#pref-theme')?.value || 'system';state.preferences=await api('/api/preferences',{download_rate_mib:Number($('#pref-rate').value),cache_limit_mib:Number($('#pref-cache').value),conversion_threads:Number($('#pref-threads').value),max_concurrent_downloads:Number($('#pref-concurrent')?.value || 1),folder_by_account:$('#pref-folder-account')?.checked || false,theme,auto_resume:$('#pref-resume').checked,preload_next:$('#pref-preload').checked});settings.theme=theme;localStorage.setItem('ambil-settings',JSON.stringify(settings));applyTheme(theme);if(!state.preferences.preload_next)cancelNextPreparation();toast('Pengaturan aplikasi disimpan.');}catch(error){toast(error.message,true);}});
$('#backup-file').addEventListener('change',async event=>{
  const file = event.target.files[0]; if(!file)return;
  $('#import-status').textContent='Mengunggah arsip ke aplikasi…'; $('#import-preview').classList.add('hidden'); $('#import-progress').classList.remove('hidden');
  event.target.disabled = true;
  try {
    if(importId){await api(`/api/backups/${importId}/cancel`,{});importId=null;}
    const record = await new Promise((resolve,reject)=>{
      const xhr = new XMLHttpRequest(); xhr.open('POST','/api/backups/import');xhr.setRequestHeader('Content-Type','application/zip');xhr.setRequestHeader('X-App-Token',state.token);
      xhr.upload.onprogress=e=>{if(e.lengthComputable)$('#import-progress').value=Math.round(e.loaded/e.total*100);};
      xhr.onload=()=>{try{const r=JSON.parse(xhr.responseText);if(xhr.status>=200&&xhr.status<300)resolve(r);else reject(new Error(r.error||'Impor gagal.'));}catch{reject(new Error('Server menolak arsip backup.'));}};
      xhr.onerror=()=>reject(new Error('Koneksi terputus saat unggah backup.'));xhr.send(file);
    });
    importId=record.id;$('#import-discard').classList.remove('hidden');
    const s=record.summary;
    $('#import-summary').textContent=`${s.scans} sumber, ${s.jobs} antrean, ${s.playlists} playlist, ${s.videos} file video (${bytes(s.video_bytes)}). ${s.existing_records} catatan sudah ada dan akan dipertahankan.`;
    $('#import-status').textContent='Arsip diperiksa. Tinjau ringkasan sebelum menerapkan.';$('#import-preview').classList.remove('hidden');
  } catch(error){$('#import-status').textContent=error.message;}
  finally{$('#import-progress').classList.add('hidden');event.target.disabled=false;event.target.value='';}
});
async function collectionAction(action,target) {
  const id=target.dataset.id, row=collectionRows.find(r=>r.id===id);
  if(action==='library-play'){playQueue(rowEntries(row),row.title);return;}
  if(action==='library-add'){openPlaylistDialog(rowEntries(row));return;}
  if(action==='library-star'){await api('/api/library/meta',{item_id:row.id,starred:!row.starred});await refresh();await loadLibrary();return;}
  if(action==='library-tag'){
    tagTargetItem=row.id;
    $('#tag-dialog-info').textContent=row.title;
    $('#tag-input').value=(row.tags||[]).join(', ');
    $('#note-input').value=row.note||'';
    $('#tag-dialog').showModal();
    $('#tag-input').focus();
    return;
  }
  if(action==='library-copy-caption'){await copyText(row.caption||row.title,'Caption video disalin.');return;}
  if(action==='library-reveal'){
    const file=row.files?.[0];
    if(file){await api(`/api/jobs/${file.job_id}/items/${file.item_id}/reveal`,{index:file.index||0});toast('Membuka lokasi file.');}
    return;
  }
  if(action==='library-play-all'||action==='library-play-selected'){playQueue((action==='library-play-all'?collectionRows:selectedCollection()).flatMap(rowEntries),'Perpustakaan');return;}
  if(action==='library-playlist'){const entries=selectedCollection().flatMap(rowEntries);if(!entries.length)throw new Error('Pilih video terlebih dahulu.');openPlaylistDialog(entries);return;}
  if(action==='library-next'||action==='library-prev'){collectionOffset=Math.max(0,collectionOffset+(action==='library-next'?48:-48));collectionSelected.clear();collectionRequest++;await loadLibrary();return;}
  if(action==='watch-reset'){const ref=rowEntries(row)[0];if(ref){await api('/api/watch',{...ref,media:undefined,reset:true});await refresh();await loadLibrary();}return;}
  if(action==='library-delete'){
    const entries=selectedCollection().flatMap(r=>r.files);if(!entries.length)throw new Error('Pilih video lokal terlebih dahulu.');
    if(!(await askConfirm('Hapus file video?',`Hapus ${entries.length} file video dari disk? File yang dihapus tidak dapat dipulihkan dari aplikasi.`,'Hapus file')))return;
    const result=await api('/api/library/delete',{entries});toast(`${result.deleted} file dihapus (${bytes(result.bytes)}).`);collectionSelected.clear();await refresh();await loadLibrary();return;
  }
  if(action==='library-download'){
    const groups=new Map();for(const r of selectedCollection().filter(r=>!r.downloaded)){if(r.source_ref){const ref=r.source_ref;groups.set(ref.scan_id,[...(groups.get(ref.scan_id)||[]),ref.item_id]);}}
    if(!groups.size)throw new Error('Pilih video yang belum diunduh.');
    for(const [scan_id,item_ids] of groups)await api('/api/jobs',{scan_id,item_ids,quality:$('#quality').value,subtitles:$('#include-subtitles').checked,...auth()});
    await refresh();schedulePoll();navigate('queue');toast('Video pilihan ditambahkan ke antrean.');return;
  }
  if(action==='select-new') {state.manuallySelected=true;state.selection=new Set((activeScan()?.items||[]).filter(i=>i.available&&!state.downloaded?.has(i.id)).map(i=>i.id));renderScan(true);selectionChanged();return;}
  if(action==='pause-job'||action==='resume-job'){await api(`/api/jobs/${id}/${action==='pause-job'?'pause':'resume'}`,{});await refresh();schedulePoll();return;}
  if(action==='delete-job'){await api(`/api/jobs/${id}/delete`,{});await refresh();toast('Riwayat unduhan dihapus.');return;}
  if(action==='clear-failed-history'){
    if(!(await askConfirm('Bersihkan riwayat gagal?','Hapus semua riwayat unduhan dan pemindaian yang gagal atau dihentikan? File video tersimpan tidak akan dihapus.','Bersihkan')))return;
    const result=await api('/api/history/clear-failed',{});await refresh();toast(`${result.deleted_jobs} riwayat unduhan dan ${result.deleted_scans} pemindaian gagal dibersihkan.`);return;
  }
  if(action==='update-engine'){
    await api('/api/engine/update',{});await refresh();schedulePoll();toast('Pembaruan mesin unduhan dimulai di latar belakang.');return;
  }
  if(action==='favorite-current'){const scan=activeScan();await api('/api/favorites',{name:scan?.url===$('#source-url').value ? scan.title : $('#source-url').value,url:$('#source-url').value});await refresh();toast('Sumber disimpan ke favorit.');return;}
  if(action.startsWith('favorite-')){
    const favorite=state.favorites.find(f=>f.id===id);
    if(action==='favorite-delete'){await api(`/api/favorites/${id}/delete`,{});await refresh();return;}
    $('#source-url').value=favorite.url;sourceHint();navigate('download');
    if(action==='favorite-scan'){
      const scan=await api(`/api/favorites/${id}/scan`,{limit:Number($('#scan-limit').value),mode:'auto',...dateOptions(),...auth()});state.currentScan=scan.id;state.selection.clear();state.manuallySelected=false;state.filter='';await refresh();schedulePoll();toast('Memeriksa sumber. Gunakan Pilih yang belum diunduh pada hasil.');
    }
    return;
  }
  if(action==='archive-delete'){await api(`/api/backups/${id}/cancel`,{});await loadStorage();return;}
  if(action==='storage-refresh'){await loadStorage();return;}
  if(action==='clear-cache'){const result=await api('/api/storage/clear-cache',{});toast(`Cache dibersihkan: ${bytes(result.removed_bytes)} dan ${result.thumbnails} thumbnail.`);await loadStorage();return;}
  if(action==='backup-start'){
    if(backupId)throw new Error('Simpan lalu hapus arsip sebelumnya sebelum membuat backup baru.');
    const r=await api('/api/backups',{include_videos:$('#backup-videos').checked});backupId=r.id;$('#backup-cancel').classList.remove('hidden');await monitorArchive(r.id);return;
  }
  if(action==='backup-cancel'){const key=backupId;backupId=null;if(key)await api(`/api/backups/${key}/cancel`,{});$('#backup-save').classList.add('hidden');$('#backup-cancel').classList.add('hidden');$('#backup-status').textContent='Arsip di server dihapus.';$('#backup-progress').classList.add('hidden');await loadStorage();return;}
  if(action==='import-apply'){if(!importId)return;await api(`/api/backups/${importId}/apply`,{restore_preferences:$('#import-preferences').checked});$('#import-preview').classList.add('hidden');$('#backup-file').disabled=true;try{await monitorArchive(importId,true);}finally{$('#backup-file').disabled=false;}return;}
  if(action==='import-cancel'){if(importId)await api(`/api/backups/${importId}/cancel`,{});importId=null;$('#import-discard').classList.add('hidden');$('#import-preview').classList.add('hidden');$('#import-status').textContent='Impor dibatalkan.';}
}
const collectionActions=new Set(['library-play','library-add','library-star','library-tag','library-copy-caption','library-reveal','library-play-all','library-play-selected','library-playlist','library-next','library-prev','watch-reset','library-delete','library-download','select-new','pause-job','resume-job','delete-job','clear-failed-history','update-engine','favorite-current','favorite-delete','favorite-use','favorite-scan','storage-refresh','clear-cache','backup-start','backup-cancel','archive-delete','import-apply','import-cancel']);
document.addEventListener('click',async event=>{const target=event.target.closest('[data-action]');if(!target||!collectionActions.has(target.dataset.action))return;target.disabled=true;try{await collectionAction(target.dataset.action,target);}catch(error){toast(error.message,true);}finally{if(target.isConnected)target.disabled=false;}});
$('#video-player').addEventListener('loadedmetadata',restoreNativePosition);
$('#video-player').addEventListener('pause',()=>watchSave());
$('#video-player').addEventListener('volumechange',()=>{if(watchReady)savePlayerPreferences({player_volume:$('#video-player').volume});});
window.addEventListener('pagehide',()=>watchSave(false,true));
setInterval(()=>{if($('#player-dialog').open)watchSave();},5000);

window.addEventListener('hashchange', () => navigate(location.hash.slice(1)));
if (['50','100','500','0'].includes(String(settings.limit))) $('#scan-limit').value = settings.limit;
if (['best','2160','1440','1080','720','480','audio_m4a','audio_mp3'].includes(settings.quality)) $('#quality').value = settings.quality;
if (['all','7','30','90','old','custom'].includes(settings.datePreset)) $('#date-preset').value = settings.datePreset;
$('#date-from').value = settings.dateFrom || ''; $('#date-to').value = settings.dateTo || '';
$('#include-dates').checked = settings.includeDates === true;
$('#include-subtitles').checked = settings.includeSubtitles === true;
syncDateFilter();
applyTheme(settings.theme || 'system');
window.matchMedia?.('(prefers-color-scheme: dark)').addEventListener?.('change', () => applyTheme());
syncSettings(); sourceHint(); renderScan(); renderJobs(); renderPlaylists(); navigate(location.hash.slice(1)); poll(); connectEvents();

# Ambil

Aplikasi lokal berbahasa Indonesia untuk mengumpulkan video dari satu akun, playlist YouTube, atau tautan video langsung. Hasil disimpan di komputer, bukan di layanan penyimpanan pihak lain.

## Mulai di Mac

1. Pasang **Python 3.11+** jika belum tersedia.
2. Klik dua kali **Mulai.command**. Komponen halaman diperiksa terlebih dahulu; pemasangan pertama membutuhkan internet bila komponen ini belum tersedia.
3. Browser terbuka di **http://127.0.0.1:8765** setelah server benar-benar menjawab. Mesin video yang belum tersedia dipasang di latar belakang ke `.venv`; aplikasi menampilkan status pemasangannya. Biarkan jendela Terminal tetap berjalan.

Alternatif dari Terminal:

```sh
./mulai.sh
```

Jika alamat tidak bisa dibuka, jalankan peluncur terlebih dahulu dari aplikasi **Terminal** di Mac:

```sh
cd /Users/macbookpro/Documents/githubcopilot/vidioposting
./Mulai.command
```

Tunggu pesan **Ambil sudah menerima koneksi: http://127.0.0.1:8765** dan biarkan Terminal tetap terbuka. Gunakan alamat itu pada **Mac yang sama**, tanpa titik di akhir. `127.0.0.1` di HP atau komputer lain menunjuk ke perangkat tersebut. Jika muncul `Operation not permitted` di lingkungan agen, server perlu dijalankan dari Terminal Mac; alamat belum aktif hanya karena kode aplikasi sudah dibuat.

Status pemasangan mesin terlihat di halaman. Kegagalan pemasangan mesin tidak lagi menutup server atau menghalangi halaman dibuka. Pemindaian dan unduhan menunggu pemasangan aktif selesai agar mesin tidak berubah saat digunakan.

Untuk memeriksa halaman tanpa mencoba memasang mesin video:

```sh
./Mulai.command --skip-engine-install
```

Jika masih muncul `ERR_CONNECTION_REFUSED`, periksa `.local/launcher.log` dan `.local/server.log`. Pesan browser menunjukkan server belum menjawab; penyebab startup ada pada log atau jendela Terminal. Peluncur tidak membuka browser sebelum pemeriksaan kesiapan berhasil.

Di Windows, pasang Python 3.11+ lalu buka `Mulai.bat`. Di Linux gunakan `./mulai.sh`.

**FFmpeg** diperlukan untuk menggabungkan video dan audio terpisah, termasuk kualitas tinggi YouTube. **Deno** (direkomendasikan yt-dlp) atau Node.js diperlukan untuk dukungan YouTube penuh. Status keduanya terlihat di Pengaturan. Di Mac dengan Homebrew:

```sh
brew install ffmpeg deno
```

Tanpa FFmpeg, aplikasi memilih format yang sudah memiliki audio dan video. Pilihan resolusi adalah **batas maksimal**; sumber menentukan kualitas yang tersedia. Dengan FFmpeg, hasil digabung/remux ke MP4. Tidak ada pembesaran resolusi atau konversi codec paksa; codec sumber tetap dipertahankan dan kompatibilitas pemutar bisa berbeda.

## Cara menggunakan

1. Tempel tautan sumber. Contoh akun yang diminta: `https://www.instagram.com/mindtrap.id/`.
2. Pilih batas jumlah video: 50, 100, 500, atau **Semua yang tersedia**. “Semua” memindai hingga akhir daftar yang dapat diakses, tanpa batas jumlah buatan. Akun besar membutuhkan waktu lebih lama; pemindaian dibatasi waktu 30 menit dan hasil yang sudah ditemukan tetap tersedia jika terputus.
3. Klik **Temukan video**, lalu pilih semua atau centang video tertentu.
4. Klik **Unduh yang dipilih**. Lihat progres pada **Antrean**.
5. Setelah selesai, buka **Riwayat** untuk mengambil video satuan, ZIP, atau membuka folder hasil.

## Filter video terbaru dan lama

Sebelum **Temukan video**, pilih **Tanggal unggahan**: semua tanggal, 7/30/90 hari terakhir, lebih dari 90 hari, atau rentang tanggal sendiri. Rentang bersifat inklusif. Batas 50/100/500 menghitung video yang cocok dengan rentang, sehingga pencarian video lama dapat membaca melewati unggahan terbaru. Akun besar atau rentang lama bisa membutuhkan waktu lebih panjang.

**Baca tanggal unggah** melengkapi metadata tanggal yang belum ada pada daftar ringkas platform, tanpa mengunduh file video. Aktif otomatis ketika memakai filter tanggal. Jika sumber tidak memberikan tanggal, aplikasi menampilkan **Tanggal belum tersedia**; video tersebut tidak dimasukkan ke hasil filter tanggal. Aplikasi tidak memakai tanggal unduhan atau menebak usia video.

Pada hasil, pilih **Terbaru dahulu**, **Terlama dahulu**, atau **Urutan sumber / playlist**. Urutan dipakai untuk daftar, Putar semua, dan antrean unduhan yang dipilih. Pengurutan berlaku pada video yang sudah ditemukan; pilih **Semua yang tersedia** bila ingin mengurutkan seluruh akun. Perubahan rentang pada formulir diterapkan setelah **Temukan video** ditekan lagi. Hasil pemindaian lama yang belum memiliki tanggal perlu dipindai ulang.

## Putar playlist dan buat playlist sendiri

- Klik **Putar semua** pada hasil pemindaian untuk memutar satu akun/playlist, atau **Putar yang dipilih** untuk video yang dicentang. Pada Riwayat tersedia **Putar semua** untuk satu kelompok unduhan.
- Pemutar menyediakan **Sebelumnya**, **Berikutnya**, **Lanjut otomatis**, **Ulangi playlist**, **Acak**, dan daftar video yang bisa diklik. Matikan Lanjut otomatis untuk berhenti setelah satu video. Jika browser menolak autoplay, tekan Play pada pemutar untuk melanjutkan.
- Klik **+ Ke playlist**, tombol **+** pada hasil, atau **+ Playlist** pada video di Riwayat. Pilih playlist yang sudah ada atau buat nama baru.
- Buka **Playlist saya** untuk memutar, mengganti nama, mengubah urutan dengan panah atas/bawah, menghapus video dari daftar, atau menghapus playlist. Perubahan playlist tidak menghapus file video.

Playlist dapat menggabungkan beberapa sumber dan file lokal. Daftar tersimpan di database aplikasi, tetap ada setelah restart, dan ikut berpindah saat folder data disalin. File lokal bisa diputar berurutan tanpa internet. Sumber yang belum disimpan tetap memerlukan internet serta izin akses/penyematan dari platform. Pergantian otomatis YouTube memakai [IFrame Player API resmi](https://developers.google.com/youtube/iframe_api_reference); jika API diblokir atau sumber menolak penyematan, gunakan Berikutnya/Buka sumber.

## Putar sebelum dan sesudah mengunduh

- **Sebelum diunduh:** klik **Play** atau thumbnail pada hasil pemindaian. Pratinjau dibuka di dalam aplikasi. Video tidak dimasukkan ke antrean unduhan hanya karena diputar. Dari pemutar, tombol **Unduh video ini** dapat mengantrekannya.
- **Sesudah diunduh:** klik **Play** pada video yang sudah selesai di **Antrean** atau **Riwayat**. Pemutar memakai file lokal, mendukung geser durasi, volume, kecepatan, dan layar penuh. Jika satu item menghasilkan beberapa file, pilih file dari menu di pemutar.
- Jika video sudah tersimpan, tombol Play pada hasil pemindaian juga memakai salinan lokal yang tersedia. Menutup pemutar menghentikan pemutaran dan permintaan pratinjau yang masih berjalan.

Pratinjau YouTube memakai [pemutar tertanam resmi](https://developers.google.com/youtube/player_parameters) pada domain `youtube-nocookie.com`. Pemilik video bisa membatasi penyematan, usia, atau akses akun; pada kondisi tersebut gunakan **Buka sumber**. Pratinjau sumber lain memilih aliran HTTPS dengan audio dan video yang tersedia, melalui server lokal. Tautan CDN bertanda tangan dan header sesi hanya berada sementara di memori server, bukan di riwayat atau respons antarmuka.

Pratinjau sebelum unduh membutuhkan internet dan mungkin sesi login. Sumber yang hanya menyediakan aliran terpisah atau format yang tidak didukung dapat menolak pratinjau; unduhan tetap tersedia bila mesin mendukung sumbernya.

Pemutar mencoba **file lokal langsung**, tanpa menunggu pemeriksaan FFmpeg atau konversi penuh. AV1/Opus dapat diputar langsung jika browser mendukungnya. Jika browser menolak format, aplikasi menyiapkan **salinan untuk pemutar browser** dalam MP4 H.264/AAC, maksimal 1280×720 dan 30 fps. Konversi pertama ini dapat memakan waktu sesuai durasi dan kemampuan CPU; progres ditampilkan di pemutar. Salinan disimpan di `.local/playback/` dan langsung digunakan pada pemutaran berikutnya, termasuk setelah aplikasi dibuka kembali. FFmpeg diperlukan hanya ketika salinan kompatibel perlu dibuat. Tombol **Coba lagi** tersedia jika proses terputus.

Unduhan baru mengutamakan H.264/AAC pada resolusi yang dipilih bila sumber menyediakannya; resolusi tetap diprioritaskan. Dengan demikian sumber yang hanya menyediakan AV1/Opus pada resolusi tertinggi tetap dapat diunduh tanpa penurunan resolusi paksa.

File unduhan asli tetap menjadi hasil yang diambil melalui **Simpan video**. Versi pemutar memakai ruang tambahan di cache dan dapat memiliki resolusi lebih rendah. Cache hanya disiapkan untuk file yang diputar; menutup pemutar menghentikan penyiapan yang masih berjalan.

Setelah memperbarui kode aplikasi, hentikan server lama dengan **Ctrl+C** di Terminal lalu jalankan kembali `./Mulai.command`. Muat ulang halaman sesudah server baru siap. Jika halaman sudah diperbarui tetapi server masih memakai kode lama, pemutar menampilkan petunjuk memulai ulang server.

Untuk **playlist YouTube**, gunakan tautan `https://www.youtube.com/playlist?list=ID_PLAYLIST` atau URL video yang menyertakan `&list=ID_PLAYLIST`, dengan mode otomatis. Untuk mengunduh **satu video** dari URL yang juga memiliki playlist, pilih **Satu video saja**. Mode ini juga cocok untuk Shorts, Reel, dan video TikTok langsung. URL playlist tanpa video tetap merupakan playlist: masukkan URL video jika hanya ingin satu.

Unduhan dikerjakan bergantian supaya akun tidak dibanjiri permintaan. **Hentikan** membatalkan proses beserta proses penggabungnya. **Coba lagi** hanya mengantrekan video yang belum selesai. File selesai ditandai berdasarkan identitas video dan pilihan kualitas agar permintaan yang sama tidak mengunduh ulang. File `.part` dipertahankan agar yt-dlp bisa melanjutkan bila sumber mendukung.

## Dukungan sumber

| Sumber | Jenis tautan |
| --- | --- |
| YouTube | Video, Shorts, playlist, channel yang didukung yt-dlp |
| Instagram | Profil: posts + Reels, video dalam carousel; postingan/Reel langsung |
| TikTok | Video dan profil yang didukung extractor yt-dlp |
| Facebook, X/Twitter, Vimeo, Dailymotion, Twitch, Threads | Tautan yang didukung extractor yt-dlp; tidak menjamin seluruh profil pada setiap platform |

Mesin yang digunakan: [yt-dlp](https://github.com/yt-dlp/yt-dlp) dan [Instaloader](https://instaloader.github.io/). Instagram memakai Instaloader untuk daftar profil karena extractor profil Instagram tidak tersedia di yt-dlp saat implementasi. Dukungan platform dapat berubah; aplikasi menampilkan kegagalan akses dan tidak menghasilkan daftar contoh palsu.

## Mengunduh seluruh playlist YouTube

Pilih **Akun / playlist / video**, tempel tautan playlist, lalu pilih jumlah **Semua yang tersedia**. Jika tautan berbentuk `watch?v=...&list=...`, aplikasi mengambil daftar dari tautan playlist langsung. Mode **Satu video saja** mengambil video pada parameter `v` dan mengabaikan playlist; mode ini menolak tautan playlist tanpa video tertentu.

Untuk hasil lebih cepat, gunakan **Semua tanggal** dan biarkan **Baca tanggal unggah** tidak dicentang (bawaan baru). Tekan **Temukan video**, tunggu daftar lengkap, lalu **Unduh semua**. Tombol ini mengambil semua video yang tersedia di hasil pemindaian, termasuk yang tidak dicentang. Bila batas pemindaian dipilih 50/100/500, jumlah unduhan mengikuti batas tersebut. Video privat, dihapus, atau tidak tersedia tetap mengikuti izin dari YouTube dan tidak dapat dipaksakan.

Jika pembacaan tanggal diaktifkan tanpa filter tanggal, daftar ditampilkan dahulu dan sudah bisa diunduh saat tanggal dilengkapi. Jika rentang tanggal dipilih, aplikasi memeriksa tanggal sebelum memasukkan video ke hasil. Playlist publik tanpa sesi login dicoba melalui API playlist yt-dlp terlebih dahulu; jika gagal, aplikasi mencoba halaman YouTube biasa. Jalur awal memakai IPv4, jalur cadangan memakai pemilihan jaringan otomatis, dan pilihan yang berhasil dipakai kembali untuk unduhan. Playlist dengan sesi login tetap memakai pemeriksaan akses melalui halaman. Setiap permintaan saat pemindaian dibatasi sepuluh detik tanpa pengulangan internal sebelum jalur cadangan dicoba. Batas ini tidak mencakup waktu resolusi DNS oleh OS. Progres tahapan ditampilkan tanpa URL bertanda tangan atau data sesi. Pemindaian YouTube yang tidak menghasilkan respons/progres selama dua menit dihentikan dengan pesan; daftar yang sudah ditemukan tetap dapat dipakai. Ini bukan jaminan akses langsung ke semua playlist: koneksi, izin akun, wilayah, dan pembatasan platform tetap berlaku.

## Instagram / TikTok / YouTube meminta login

Instagram sering meminta sesi login atau membatasi permintaan, termasuk untuk akun publik. Aplikasi tidak menjamin akun `mindtrap.id` dapat dipindai tanpa sesi yang valid.

1. Masuk ke platform di browser Anda.
2. Buka **Pengaturan → Sumber sesi**, pilih browser tersebut, lalu **Simpan pengaturan**.
3. Pindai ulang. Bila unduhan gagal karena sesi, perbarui pengaturan lalu gunakan **Coba lagi** pada riwayat unduhan.

Browser dipilih secara eksplisit dan baru dibaca saat tindakan pemindaian/unduhan dijalankan. Browser/OS dapat meminta akses Keychain atau mengunci database cookies. Tutup browser jika perlu. Jika pembacaan browser tidak tersedia, pilih **Impor file cookies.txt** dan unggah ekspor cookies format Netscape. File JSON tidak didukung. Jangan membagikan file cookies karena berisi akses sesi. File disimpan lokal dengan izin terbatas di `.local/cookies`; kontennya tidak dikirim ke antarmuka atau log. Cookies digunakan untuk berkomunikasi dengan platform sumber.

Tidak ada permintaan kata sandi. Konten privat tetap memerlukan izin dari akun yang dipakai. Gunakan untuk konten milik sendiri atau yang diizinkan pemiliknya.

## Penyimpanan dan pembaruan

- `downloads/`: video hasil unduhan, dikelompokkan menurut platform dan identitas/kualitas.
- `.local/state.sqlite3`: daftar hasil pemindaian dan riwayat antrean. Sesi cookie browser tidak disalin ke database; database hanya memuat pilihan sumber sesi dan referensi file cookies lokal.
- `.local/cookies/`: file cookies yang diimpor.
- `.local/launcher.log` dan `.local/server.log`: hasil pemeriksaan startup dan keluaran server.
- `.local/setup.log` dan `.local/setup-status.json`: rincian dan status pemasangan mesin video.
- `.local/playback/`: cache MP4 yang disiapkan khusus untuk pemutar browser; cache dapat dibuat ulang dari unduhan.
- `.local/thumbnails/`: thumbnail dari file lokal.
- `.local/backups/`: arsip ekspor, unggahan impor, dan file sementara backup.
- `.venv/`: lingkungan dependensi aplikasi.

Riwayat tetap ada setelah aplikasi ditutup. Unduhan yang terputus muncul sebagai **Dijeda** saat aplikasi dibuka lagi; gunakan **Lanjutkan unduhan**. Pemindaian yang terputus perlu diulang. Pilihan lanjut otomatis tersedia di Pengaturan dan secara bawaan dimatikan.

Perbarui mesin ketika platform berubah:

```sh
.venv/bin/python -m pip install -U -r requirements.txt
```

Jika versi stabil masih bermasalah, [proyek yt-dlp merekomendasikan mencoba nightly](https://github.com/yt-dlp/yt-dlp#update):

```sh
.venv/bin/python -m pip install -U --pre 'yt-dlp[default,curl-cffi]'
```

## Perpustakaan, progres tontonan, dan antrean

**Perpustakaan** menggabungkan hasil pemindaian dan file lokal. Filter tersedia untuk judul/akun, platform, tanggal unggah, durasi, status unduhan, dan status tontonan. Tanggal yang belum tersedia tidak dimasukkan ke rentang tanggal; aktifkan Baca tanggal unggah saat memindai untuk melengkapinya. Pilih beberapa video untuk diputar, dijadikan playlist, diunduh, atau dihapus. Hapus file meminta konfirmasi dan menolak file yang sedang diputar, disiapkan, atau disalin ke backup. Nomor file carousel tetap stabil setelah penghapusan sehingga playlist tidak berpindah ke video lain.

Posisi tontonan disimpan setiap lima detik dan saat jeda/tutup pemutar, untuk file lokal dan pratinjau sumber. YouTube memakai API pemutar resmi; penyimpanan posisi memerlukan API tersebut tersedia. Video yang mencapai 95% ditandai selesai; pemutaran berikutnya dimulai dari awal. Kecepatan dan volume tersimpan untuk video selanjutnya. Reset tontonan tersedia pada kartu Perpustakaan. Browser yang dihentikan paksa dapat kehilangan beberapa detik terakhir.

**Jeda unduhan / Lanjutkan unduhan** mempertahankan antrean yang sama, melewati item selesai, dan menggunakan file parsial yang masih dapat dilanjutkan oleh platform. Tautan yang kedaluwarsa akan diperiksa ulang oleh mesin unduhan. File yang belum selesai tidak muncul sebagai video lokal. Pengaturan menyediakan batas MiB/detik (0 = tanpa batas), pemulihan antrean otomatis, batas cache, dan 1–2 thread CPU konversi. Mengubah batas kecepatan memulai ulang pekerjaan aktif dengan file parsialnya agar batas baru langsung berlaku.

**Sumber favorit** menyimpan akun atau playlist seperti `mindtrap.id`. Periksa video baru memindai sumber menggunakan batas jumlah dan filter tanggal di Pengunduh; hasil menandai video yang sudah dimiliki. Gunakan **Pilih yang belum diunduh** sebelum mengunduh. Pemeriksaan dilakukan saat diminta dan memerlukan internet serta sesi platform bila diperlukan.

**Ruang & backup** menampilkan ruang disk, ukuran file per akun/platform, cache pemutar, thumbnail, dan arsip backup. Cache lama dibuang ketika melampaui batas; file aktif tetap dilindungi sehingga ukuran sementara bisa melebihi batas. Pembersihan cache tidak menghapus unduhan. Thumbnail dibuat dari file lokal oleh FFmpeg, disimpan di `.local/thumbnails/`, dan bisa dibuat ulang tanpa internet.

Saat playlist lokal memerlukan versi yang dikonversi untuk browser, aplikasi dapat menyiapkan satu video berikutnya di latar belakang. Satu proses FFmpeg bekerja pada satu waktu untuk thumbnail/konversi, dengan CPU yang dibatasi. File asli tetap dipakai langsung bila browser mendukungnya.

## Backup dan impor melalui aplikasi

1. Buka **Ruang & backup**, pilih apakah file video ikut disertakan, lalu **Buat backup**.
2. Tunggu selesai dan **Simpan backup ZIP**. Arsip dibuat di disk dengan pembacaan bertahap; perlu ruang tambahan sebesar file video yang disertakan. Hapus arsip server setelah salinan ZIP tersimpan jika ingin mengosongkan ruang.
3. Di komputer tujuan, jalankan Ambil lalu pilih ZIP pada **Impor backup**. Tinjau jumlah sumber, antrean, playlist, file video, dan data yang sudah ada sebelum **Terapkan impor**. Jeda unduhan dan tunggu pemindaian selesai terlebih dahulu.

Backup menyertakan playlist, hasil pemindaian, riwayat unduhan, progres tontonan, sumber favorit, dan pengaturan. Cookies login, kata sandi server, log, serta cache pemutar tidak disertakan. Backup tanpa video mempertahankan informasi koleksi, tetapi file lokal perlu disalin atau diunduh lagi agar bisa diputar. Video yang disertakan memakai jalur relatif sehingga bisa dipindahkan antar-OS.

Impor menggabungkan data dan mempertahankan catatan yang identitasnya sudah ada. Pemulihan pengaturan bersifat opsional. Arsip diperiksa terhadap jalur keluar folder, symlink, duplikat nama, ukuran isi, dan checksum. Video diverifikasi di folder sementara sebelum diterbitkan; nama file yang sama dengan isi berbeda membatalkan impor tanpa menimpa file lama. Impor video memerlukan ruang untuk arsip, staging, dan salinan akhir. Batas satu arsip adalah 100 GiB, metadata 32 MiB. Arsip yang diunggah/dibuat tersimpan lokal; daftar arsip siap bisa disimpan atau dihapus lewat halaman yang sama, termasuk setelah restart.

## Deployment offline untuk Mac, Windows dan Linux

Gunakan **[panduan paket offline](deploy/README.md)**. Paket berbentuk folder/arsip berisi Python, dependensi Python, FFmpeg, ffprobe, dan Deno. Peluncur paket tidak menjalankan pemasangan atau pembaruan paket; komputer tujuan tidak membutuhkan Docker, Python terpisah, atau internet untuk menjalankan aplikasi dan memutar koleksi lokal.

Build sekali di komputer online yang memiliki OS/CPU sesuai tujuan: `sh deploy/build.sh` pada Mac/Linux, atau `Buat-Paket-Offline.bat` pada Windows. Untuk environment yang sudah lengkap: `python deploy/build_offline.py`. Hasil ada di `dist/`. Mac Intel, Mac Apple Silicon, Windows x64, Linux x86_64, dan Linux ARM64 memiliki paket terpisah. Workflow GitHub Actions dapat membangunnya pada runner masing-masing tanpa Docker.

Paket memakai Gunicorn pada Mac/Linux dan Waitress pada Windows. Service systemd tersedia untuk server Linux. Akses LAN dapat diaktifkan dengan password dan daftar host eksplisit; localhost tetap menjadi bawaan. Pemindaian sumber, pratinjau yang belum tersimpan, dan unduhan baru tetap membutuhkan internet.

Untuk menjalankan server secara manual atau memilih folder/port lain:

```sh
.venv/bin/python server.py --port 8765 --download-dir ./downloads
```

Server hanya menerima akses loopback `127.0.0.1`/`localhost`. Tidak dirancang sebagai server publik. Membuka folder menggunakan aplikasi pengelola file OS. ZIP disusun di disk sementara untuk hasil besar, sehingga perlu ruang tambahan sementara.

## Pengujian

```sh
.venv/bin/python -m unittest discover -s tests -v
node --check static/app.js
```

Pengujian otomatis menggunakan proses worker pengujian terpisah, tanpa login atau jaringan platform. Mencakup antrean, penghentian, kegagalan sebagian, percobaan ulang, pemulihan setelah restart, ZIP, pratinjau sumber, pemutaran file MP4 dengan permintaan byte range untuk geser durasi, penghentian resolver saat pemutar ditutup, validasi URL, dan perlindungan akses lokal. `tests/assets/preview.mp4` adalah video H.264/AAC satu detik yang dibuat untuk pengujian, bukan unduhan akun media sosial. Pengujian ini tidak membuktikan akses langsung ke Instagram/TikTok/YouTube dari koneksi Anda.

Pemeriksaan alur DOM opsional membutuhkan paket Node.js `jsdom` (versi 25 digunakan saat pengujian):

```sh
node tests/frontend.cjs
```

Jika `jsdom` berada di lokasi lain, atur `AMBIL_JSDOM` ke path modul tersebut. Pemeriksaan ini memakai data uji, bukan unduhan nyata, dan mencakup pemilihan mode, pemindaian, pencarian, seleksi, antrean, riwayat, tautan ZIP, penyimpanan pengaturan, lanjut tontonan, kecepatan pemutar yang dipertahankan, Perpustakaan, sumber favorit, jeda/lanjut, dan backup.
# vidiodownload

# Paket offline Ambil tanpa Docker

Paket berisi Python, dependensi Python, FFmpeg, ffprobe, Deno, dan halaman aplikasi. Komputer tujuan tidak perlu memasang Python, pip, Homebrew, Node, atau Docker. Peluncur paket tidak menjalankan pip, pembaruan otomatis, atau pengunduhan dependensi. Satu proses server dengan delapan thread melayani halaman; video diunduh bergantian dan thumbnail/konversi berbagi satu proses FFmpeg aktif dengan 1–2 thread sesuai pengaturan.

Pemutaran file yang sudah tersimpan, playlist lokal, dan riwayat dapat dipakai tanpa internet. Memindai akun/playlist, pratinjau video yang belum tersimpan, mengambil video baru, serta thumbnail untuk video yang belum diunduh memerlukan internet. Thumbnail video lokal dibuat dan disimpan dari file videonya sendiri tanpa internet. Tidak ada aplikasi yang bisa mengambil video baru dari server medsos tanpa koneksi.

## Paket per sistem

| Sistem tujuan | Komputer build | Hasil |
| --- | --- | --- |
| macOS Intel | macOS Intel | `Ambil-darwin-x86_64.tar.gz` |
| macOS Apple Silicon | macOS Apple Silicon | `Ambil-darwin-arm64.tar.gz` |
| Windows 10/11 / Server 64-bit | Windows 64-bit | `Ambil-windows-amd64.zip` |
| Linux x86_64 | Linux x86_64, disarankan Ubuntu 22.04 | `Ambil-linux-x86_64.tar.gz` |
| Linux ARM64 | Linux ARM64 | `Ambil-linux-aarch64.tar.gz` |

Paket native dibuat pada OS dan CPU yang sesuai. Paket Mac tidak berjalan di Windows atau Linux. Untuk Linux, gunakan distribusi dan versi yang sama atau lebih baru dari komputer build karena glibc dan kernel tetap disediakan OS tujuan. macOS juga membutuhkan versi OS yang mendukung library hasil build. Label dan informasi versi build ada di `bundle.json`; paket menolak OS/CPU/Python yang salah.

## Membuat paket sekali pada komputer yang memiliki internet

Pasang Python 3.11+, FFmpeg (termasuk ffprobe) dan Deno pada komputer build. Pastikan `ffmpeg`, `ffprobe`, dan `deno` ada di PATH. Windows memerlukan FFmpeg build statis, atau DLL pendamping di folder yang sama. Builder menyertakan DLL pendamping tersebut. Pada Mac alat Xcode Command Line Tools (`otool`, `install_name_tool`, `codesign`) diperlukan untuk merelokasi library.

Mac/Linux:

```sh
sh deploy/build.sh
```

Jika `python3` lebih lama dari 3.11, misalnya pada Mac:

```sh
AMBIL_BUILD_PYTHON=python3.11 sh deploy/build.sh
```

Windows: buka `Buat-Paket-Offline.bat`. Build menyiapkan environment tersendiri dan mengambil dependensi sekali. Untuk environment yang sudah lengkap, builder sendiri tidak mengakses internet:

```sh
python deploy/build_offline.py
```

Hasil ada di `dist/`, beserta SHA256. Builder menyalin paket yang telah terpasang, termasuk data EJS dan sertifikat; venv tidak disalin karena mengandung referensi mesin asal. Python dan library native disertakan serta direlokasi. `--check` otomatis dijalankan sebelum arsip diterbitkan. Database pribadi, cookies, video pengguna, konfigurasi login, dan log tidak disertakan dalam paket aplikasi.

Workflow `.github/workflows/offline-packages.yml` menyediakan build terpisah untuk Linux x86_64/ARM64, Mac Intel/Apple Silicon, dan Windows x64. Jalankan lewat Actions setelah proyek ditempatkan di repositori GitHub. Workflow ini menggunakan VM runner, tanpa Docker; tidak otomatis memublikasikan aplikasi atau mengirim data pengguna.

## Menjalankan pada komputer tujuan tanpa internet

1. Salin arsip yang cocok lalu ekstrak **seluruh folder** ke lokasi yang dapat ditulis pengguna.
2. Mac: buka `Mulai.command`. Windows: buka `Mulai.bat`. Linux: jalankan `./mulai.sh`.
3. Buka `http://127.0.0.1:8765` pada komputer tersebut. Biarkan terminal tetap berjalan.

Jangan menjalankan `bootstrap.py` dari paket sumber untuk deployment offline; gunakan peluncur di dalam **paket hasil build**. Paket hasil build tidak memuat bootstrap online.

Pemeriksaan tanpa internet dan tanpa membuka port:

```sh
./mulai.sh --check --verify
```

Windows:

```bat
Mulai.bat --check --verify
```

Pada Mac, pemeriksaan pertama alat native dapat lebih lama karena OS memeriksa library yang baru disalin. Pemeriksaan mencakup impor dependensi, alat native, baca AV1/Opus, konversi H.264/AAC dan HTTP Range memakai video uji kecil buatan aplikasi. `--verify` memeriksa checksum semua file yang disertakan.

## Memeriksa paket setelah dipindahkan

Jalankan pada OS/CPU tujuan setelah build:

```sh
python deploy/smoke_offline.py dist/Ambil-darwin-x86_64
```

Sesuaikan nama folder untuk OS tujuan. Pengujian menyalin paket ke folder baru dengan spasi, membatasi PATH ke alat bawaan OS dan paket, memeriksa checksum, menjalankan WSGI pada port localhost sementara, lalu memeriksa progres tontonan, preferensi, perpustakaan, playlist, HTTP Range, konversi AV1 dan backup beserta video. Seluruh data uji dibuat sendiri dan tidak mengakses internet. Pilihan `--no-http` memeriksa paket dengan Flask test client bila lingkungan melarang pembukaan port lokal.

Workflow lintas OS menjalankan pemeriksaan ini sebelum mengunggah artefak. Workflow baru bisa benar-benar dijalankan setelah proyek memiliki repositori GitHub. Tanpa mesin/runner OS lain, build Mac Intel tidak membuktikan Windows, Linux, atau Mac Apple Silicon sudah lulus.

## Server Linux yang tetap hidup setelah SSH ditutup

Ekstrak paket Linux ke `/opt/ambil` lalu jalankan:

```sh
sudo sh /opt/ambil/deploy/install-service.sh
```

Service memakai akun `ambil`, data `/var/lib/ambil/data`, unduhan `/var/lib/ambil/downloads`, dan alamat localhost. Periksa dengan `systemctl status ambil` dan `journalctl -u ambil -n 50`. Skrip tidak memakai package manager atau internet. Pengguna dengan login browser di komputer pribadi sebaiknya memakai impor cookies di server; browser/keychain pribadi tidak ikut dipindahkan.

Akses dari komputer sendiri menggunakan tunnel:

```sh
ssh -L 8765:127.0.0.1:8765 pengguna@alamat-server
```

Lalu buka `http://127.0.0.1:8765` di komputer sendiri. Tunnel memerlukan koneksi ke server, bisa melalui jaringan lokal tanpa internet.

Untuk akses langsung dalam LAN, tentukan IP server dan password melalui environment, misalnya Mac/Linux:

```sh
export AMBIL_PASSWORD='isi-password-anda'
./mulai.sh --no-browser --host 0.0.0.0 --allow-host 192.168.1.20
```

Windows PowerShell:

```powershell
$env:AMBIL_PASSWORD = 'isi-password-anda'
.\Mulai.bat --no-browser --host 0.0.0.0 --allow-host 192.168.1.20
```

Buka `http://192.168.1.20:8765`, masuk dengan pengguna **ambil** dan password tersebut. Gunakan jaringan tepercaya; untuk akses melalui internet gunakan tunnel SSH atau reverse proxy HTTPS. Alamat `--allow-host` harus sama dengan IP/nama yang dipakai di browser. Password tidak ditulis pada argumen proses atau paket.

## Memindahkan koleksi lama

Cara melalui UI: pilih **Ruang & backup → Sertakan file video → Buat backup**, simpan ZIP, lalu unggah melalui **Impor backup** pada komputer tujuan. Tinjau ringkasan dan terapkan saat antrean dijeda. Cara ini mengikutkan playlist, progres tontonan, sumber favorit dan pilihan pengaturan, tanpa cookies. Untuk koleksi besar perlu ruang sementara tambahan di kedua komputer. Login platform dapat diimpor ulang setelah pindah. Backup data saja tidak membawa file video.

Cara salin folder secara manual:

Hentikan aplikasi lama dahulu, lalu salin dengan metadata waktu modifikasi tetap terjaga (misalnya `cp -p`/arsip tar) folder `downloads/` dan `.local/` ke folder paket baru. Jalur media pada riwayat relatif terhadap folder unduhan sehingga video dapat diputar setelah folder dipindahkan. Cache pemutar juga memakai jalur relatif; metadata file yang sama memungkinkan cache dipakai lagi tanpa konversi ulang. Cookies yang diimpor merupakan data pribadi; pindahkan hanya ke mesin yang Anda kelola dan impor ulang jika diperlukan. Untuk service Linux, salin isi `.local/` ke `/var/lib/ambil/data/` dan `downloads/` ke `/var/lib/ambil/downloads/`, lalu sesuaikan pemiliknya ke `ambil:ambil` sebelum memulai service.

Versi mesin dibekukan pada saat build. Bila medsos mengubah API, buat paket baru pada komputer online lalu salin ulang aplikasi. Simpan folder data/unduhan terpisah agar riwayat tetap tersedia. Jangan menimpa folder aplikasi yang sedang berjalan.

Referensi: [pip offline](https://pip.pypa.io/en/stable/user_guide/#installing-from-local-packages), [deployment Flask](https://flask.palletsprojects.com/en/stable/deploying/), [Gunicorn](https://docs.gunicorn.org/en/stable/), [Waitress](https://docs.pylonsproject.org/projects/waitress/en/stable/), [Python runtime](https://docs.python.org/3/using/cmdline.html#envvar-PYTHONHOME).

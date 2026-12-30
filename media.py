"""Shared URL and media rules. No network requests in this module."""
import re
from datetime import date
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

PLATFORMS = {
    "youtube.com": "YouTube", "youtu.be": "YouTube",
    "instagram.com": "Instagram", "tiktok.com": "TikTok",
    "facebook.com": "Facebook", "fb.watch": "Facebook",
    "x.com": "X / Twitter", "twitter.com": "X / Twitter",
    "vimeo.com": "Vimeo", "dailymotion.com": "Dailymotion",
    "dai.ly": "Dailymotion", "twitch.tv": "Twitch",
    "threads.net": "Threads", "threads.com": "Threads",
}
QUALITY = {"best", "2160", "1440", "1080", "720", "480", "audio_m4a", "audio_mp3"}
AUDIO_QUALITIES = {"audio_m4a", "audio_mp3"}
AUDIO_EXTENSIONS = {".m4a", ".mp3", ".opus", ".ogg"}
MEDIA_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", *AUDIO_EXTENSIONS}
BROWSERS = {"none", "chrome", "firefox", "edge", "safari", "brave", "file"}
TERMINAL = {"completed", "partial", "failed", "cancelled"}


def date_filters(payload):
    result = {}
    for key in ("date_from", "date_to"):
        value = payload.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str) or (value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
            raise ValueError("Tanggal harus berformat tahun-bulan-hari.")
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ValueError("Tanggal unggahan tidak valid.")
        result[key] = value
    if result["date_from"] and result["date_to"] and result["date_from"] > result["date_to"]:
        raise ValueError("Tanggal awal tidak boleh melewati tanggal akhir.")
    include_dates = payload.get("include_dates", False)
    if not isinstance(include_dates, bool):
        raise ValueError("Pilihan pembacaan tanggal tidak valid.")
    result["include_dates"] = include_dates or bool(result["date_from"] or result["date_to"])
    return result


def matches_date(item, config):
    start, end = config.get("date_from"), config.get("date_to")
    if not start and not end:
        return True
    day = item.get("upload_date")
    return bool(day and (not start or day >= start) and (not end or day <= end))


def source_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Masukkan tautan akun, playlist, atau video yang valid.")
    value = value.strip()
    if not value.startswith(("https://", "http://")):
        value = "https://" + value
    p = urlparse(value)
    host = (p.hostname or "").lower()
    try:
        valid_port = p.port in (None, 80, 443)
    except ValueError:
        valid_port = False
    platform = next((name for domain, name in PLATFORMS.items()
                     if host == domain or host.endswith("." + domain)), None)
    if not platform or not valid_port or p.username or p.password or p.scheme not in {"http", "https"}:
        raise ValueError("Tautan belum didukung. Gunakan YouTube, Instagram, TikTok, Facebook, X, Vimeo, Dailymotion, Twitch, atau Threads.")
    if any(c in value for c in "\r\n\x00"):
        raise ValueError("Tautan tidak valid.")
    # Strip tracking parameters, keeping selectors used by extractors.
    query = {k: v for k, v in parse_qs(p.query).items()
             if not k.startswith("utm_") and k not in {"si", "igsh", "igshid", "fbclid"}}
    normalized = urlunparse(("https", p.netloc.lower(), p.path or "/", "", urlencode(query, doseq=True), ""))
    return normalized, platform


def scan_url(value, mode="auto"):
    """Choose a stable playlist page without relying on its selected video."""
    url, platform = source_url(value)
    if platform != "YouTube":
        return url, platform
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    playlist = query.get("list", [""])[0]
    video = query.get("v", [""])[0]
    if mode == "single":
        if parsed.path.rstrip("/") == "/playlist" or parsed.path.rstrip("/") == "/watch" and not video:
            raise ValueError("Tautan ini berisi playlist. Pilih mode Akun / playlist / video, atau masukkan tautan satu video.")
        if playlist:
            query.pop("list", None)
            query.pop("index", None)
            url = urlunparse(parsed._replace(query=urlencode(query, doseq=True)))
    elif playlist and not playlist.startswith("RD"):
        # Radio/mix playlists need the seed video; ordinary playlists do not.
        url = "https://www.youtube.com/playlist?" + urlencode({"list": playlist})
    return url, platform


def instagram_profile(url):
    p = urlparse(url)
    if not ((p.hostname or "").endswith(".instagram.com") or p.hostname == "instagram.com"):
        return None
    parts = p.path.strip("/").split("/")
    if parts[0] in {"p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct"}:
        return None
    if len(parts) == 1 or (len(parts) == 2 and parts[1] in {"reels", "tagged"}):
        if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", parts[0]):
            return parts[0]
    return None


def readable_error(error):
    raw = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
    lower = raw.lower()
    if any(s in lower for s in ("proxyerror", "proxy error", "cannot connect to proxy", "tunnel connection failed")):
        return "Koneksi melalui proxy gagal. Periksa pengaturan proxy atau VPN yang dipakai aplikasi, lalu coba lagi."
    if any(s in lower for s in ("name resolution", "name or service not known", "nodename nor servname", "failed to resolve", "getaddrinfo failed")):
        return "Alamat server media tidak dapat ditemukan (DNS). Periksa DNS atau koneksi yang digunakan aplikasi, lalu coba lagi."
    if any(s in lower for s in ("playlist does not exist", "playlist is private", "playlist is unavailable", "playlist not found")):
        return "Playlist YouTube tidak tersedia atau bersifat privat. Periksa tautan playlist; jika privat, pilih sesi browser yang memiliki akses di Pengaturan."
    if any(s in lower for s in ("429", "too many requests", "please wait", "rate limit")):
        return "Platform membatasi permintaan. Tunggu beberapa saat sebelum mencoba lagi; gunakan sesi login jika diperlukan."
    if any(s in lower for s in ("login", "sign in", "401", "403", "checkpoint", "challenge_required", "authentication", "cookies")):
        return "Platform meminta sesi login atau membatasi akses. Masuk ke platform di browser, pilih sesi browser atau impor cookies di Pengaturan, lalu coba lagi."
    if any(s in lower for s in ("private", "not available", "unavailable", "not found", "404", "does not exist")):
        return "Konten tidak tersedia, bersifat privat, atau tidak bisa diakses oleh sesi yang dipilih."
    if any(s in lower for s in ("certificate", "ssl")):
        return "Sertifikat koneksi gagal diverifikasi. Periksa tanggal komputer dan sertifikat Python, lalu coba lagi."
    if any(s in lower for s in ("javascript runtime", "challenge solver", "ejs", "signature extraction failed", "n challenge")):
        return "Mesin JavaScript YouTube belum berhasil memproses video. Periksa Deno dan perbarui yt-dlp beserta yt-dlp-ejs melalui Pengaturan."
    if any(s in lower for s in ("timed out", "timeout", "resolve", "network", "connection", "nodename nor servname", "name or service not known")):
        return "Koneksi ke platform gagal. Periksa internet dan coba lagi."
    if "unsupported url" in lower:
        return "Jenis tautan ini belum didukung oleh mesin unduhan. Coba tautan video langsung."
    # Do not leak cookie values, local paths, or raw extractor responses to the UI.
    return "Video belum berhasil diproses. Coba perbarui mesin unduhan sesuai README, atau gunakan sesi login dari Pengaturan."

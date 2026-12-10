"""Получение списка топ-клипов канала и их скачивание (через yt-dlp, без ключей Twitch)."""
import re
import subprocess
from pathlib import Path

import yt_dlp

from clipper.hls import HLS_IN, hls_segments, sub_playlist

RANGES = {"24hr", "7d", "30d", "all"}


def top_clips(channel: str, range_: str = "24hr", limit: int = 10) -> list[dict]:
    if range_ not in RANGES:
        raise ValueError(f"range должен быть одним из {sorted(RANGES)}")
    url = f"https://www.twitch.tv/{channel}/clips?filter=clips&range={range_}"
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": limit * 3}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    clips = []
    for e in info.get("entries") or []:
        clips.append({
            "id": e.get("id"),
            "url": e.get("url"),
            "title": e.get("title") or "",
            "views": e.get("view_count") or 0,
            "duration": e.get("duration") or 0,
            "thumbnail": e.get("thumbnail") or "",
        })
    clips.sort(key=lambda c: c["views"], reverse=True)
    return clips


def download(url: str, dest_dir: Path, start: float | None = None, end: float | None = None) -> Path:
    """Скачивает видео. Если заданы start/end (секунды), качает только этот кусок (удобно для VOD)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if (start is not None or end is not None) and re.search(r"twitch\.tv/(videos/|[^/]+/v/)\d+", url):
        return download_vod_range(url, dest_dir, start or 0.0, end)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "format": "best[height<=1080]/best",
        "outtmpl": str(dest_dir / "source.%(ext)s"),
    }
    if start is not None or end is not None:
        opts["download_ranges"] = yt_dlp.utils.download_range_func(
            None, [(start or 0, end if end is not None else float("inf"))])
        opts["force_keyframes_at_cuts"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return Path(ydl.prepare_filename(info))


def title_of(url: str) -> str:
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        return ydl.extract_info(url, download=False).get("title") or "clip"


def download_vod_range(url: str, dest_dir: Path, start: float, end: float | None) -> Path:
    """Кусок записи стрима Twitch: качаем только нужные куски видео (yt-dlp для записей это не умеет)."""
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    fmts = [f for f in info.get("formats") or []
            if f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")
            and "m3u8" in (f.get("protocol") or "")]
    if not fmts:
        raise RuntimeError("не нашёл видеопоток записи")
    fit = [f for f in fmts if (f.get("height") or 0) <= 1080] or fmts
    best = max(fit, key=lambda f: ((f.get("height") or 0), f.get("fps") or 0, f.get("tbr") or 0))
    pl = hls_segments(best["url"], best.get("http_headers"))
    end = end if end is not None else min(pl["total"], start + 90)
    m3u8 = dest_dir / "range.m3u8"
    offset = sub_playlist(pl, start, end, m3u8)
    out = dest_dir / "source.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *HLS_IN, "-i", str(m3u8), "-ss", str(offset),
           "-t", str(end - start), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
           "-c:a", "aac", "-b:a", "192k", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out.exists() or out.stat().st_size < 10_000:
        raise RuntimeError("не удалось скачать кусок записи: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    return out

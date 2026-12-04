"""Получение списка топ-клипов канала и их скачивание (через yt-dlp, без ключей Twitch)."""
from pathlib import Path

import yt_dlp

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
        })
    clips.sort(key=lambda c: c["views"], reverse=True)
    return clips


def download(url: str, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "format": "best[height<=1080]/best",
        "outtmpl": str(dest_dir / "source.%(ext)s"),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return Path(ydl.prepare_filename(info))

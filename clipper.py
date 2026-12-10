"""Запуск из командной строки (приложение в браузере: app.py).

    python clipper.py evelone192                         # топ-клипы канала
    python clipper.py https://www.twitch.tv/videos/123 --from 1:23:10 --to 1:23:55
    python clipper.py "C:\\Видео\\стрим.mp4" --from 45:00 --to 45:40
"""
import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

from clipper import pipeline, twitch


def main():
    pipeline.load_env()
    cfg = pipeline.load_config()
    p = argparse.ArgumentParser(description="Twitch / свой файл -> вертикальное видео для TikTok")
    p.add_argument("target", help="ник стримера, ссылка (клип, VOD) или путь к своему видео")
    p.add_argument("--from", dest="start")
    p.add_argument("--to", dest="end")
    p.add_argument("--title")
    p.add_argument("--range", default=cfg.get("range", "24hr"), choices=sorted(twitch.RANGES))
    p.add_argument("--count", type=int, default=cfg.get("count", 5))
    p.add_argument("--layout", choices=["blur", "split", "three", "cam_meme", "meme"])
    p.add_argument("--campaign", help="кампания из настроек, например zloy")
    p.add_argument("--meme", help="файл из папки memes")
    p.add_argument("--video-title", dest="video_title", help="заголовок на видео")
    p.add_argument("--no-subs", action="store_true")
    args = p.parse_args()
    extra = {"layout": args.layout, "campaign": args.campaign, "meme": args.meme,
             "subs": False if args.no_subs else None}
    if args.video_title:
        extra.update({"video_title": args.video_title, "title_on_video": True})
    if not shutil.which("ffmpeg"):
        sys.exit("FFmpeg не найден. Установи его (см. README) и перезапусти терминал.")

    start, end = pipeline.parse_time(args.start), pipeline.parse_time(args.end)
    tag = f"{start}-{end}"
    t = args.target
    if Path(t).exists():
        jobs = [{"id": hashlib.md5(f"{Path(t).resolve()}{tag}".encode()).hexdigest()[:8], "kind": "file",
                 "path": t, "start": start, "end": end, "title": args.title or Path(t).stem,
                 "folder": "my_videos", "source": t}]
    elif t.startswith("http"):
        m = re.search(r"twitch\.tv/([^/?]+)", t)
        ch = m.group(1) if m and m.group(1) != "videos" else None
        jobs = [{"id": hashlib.md5(f"{t}{tag}".encode()).hexdigest()[:8], "kind": "url", "url": t,
                 "start": start, "end": end, "title": args.title or twitch.title_of(t),
                 "folder": ch or "links", "tags": [ch] if ch else [], "source": t}]
    else:
        print(f"Ищу топ-клипы {t} за {args.range}...")
        clips = [c for c in twitch.top_clips(t, args.range, args.count)
                 if c["views"] >= cfg.get("min_views", 0) and c["duration"] <= cfg.get("max_duration", 90)]
        jobs = [{"id": c["id"], "kind": "url", "url": c["url"], "title": c["title"], "folder": t,
                 "tags": [t], "source": c["url"]} for c in clips[: args.count]]
    if not jobs:
        sys.exit("Ничего не найдено. Попробуй --range 7d или проверь ник.")

    for i, job in enumerate(jobs, 1):
        job.update(extra)
        print(f"[{i}/{len(jobs)}] {job['title']!r}")
        try:
            out = pipeline.process(job, cfg, log=lambda m: print("   " + m))
            print(f"   готово -> {out}")
        except Exception as e:
            print(f"   ошибка: {e}")


if __name__ == "__main__":
    main()

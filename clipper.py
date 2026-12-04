"""Нарезчик: Twitch-клипы, кусок стрима или свой файл -> вертикальное видео для TikTok.

Примеры:
    python clipper.py evelone192                         # топ-клипы канала
    python clipper.py https://www.twitch.tv/videos/123 --from 1:23:10 --to 1:23:55
    python clipper.py "C:\\Видео\\момент.mp4"              # свой уже вырезанный момент
    python clipper.py "C:\\Видео\\стрим.mp4" --from 45:00 --to 45:40
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from clipper import render, subtitles, twitch

ROOT = Path(__file__).parent


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def parse_time(t: str | None) -> float | None:
    """'1:23:10', '23:10', '95' или '95.5' -> секунды."""
    if not t:
        return None
    sec = 0.0
    for part in t.strip().split(":"):
        sec = sec * 60 + float(part)
    return sec


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\n\r\t]', "", text).strip()
    return text[:60] or "clip"


def write_info(path: Path, job: dict, tags: list[str]):
    hashtags = " ".join("#" + t for t in [*job.get("tags", []), *tags])
    extra = f"\nИсточник: {job['source']}" + (f"\nПросмотров на Twitch: {job['views']}" if job.get("views") else "")
    path.write_text(f"Описание для TikTok:\n{job['title']} {hashtags}\n{extra}\n", encoding="utf-8")


def cut_local(src: Path, dest: Path, start: float | None, end: float | None) -> Path:
    """Вырезает кусок из своего файла (точно по времени)."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(src)]
    if end is not None:
        cmd += ["-t", str(end - (start or 0))]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-c:a", "aac", "-b:a", "192k", str(dest)]
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True)
    return dest


def build_jobs(args, cfg) -> tuple[list[dict], str]:
    """Определяет, что нам дали: свой файл, ссылку или ник канала."""
    start, end = parse_time(args.start), parse_time(args.end)
    if start is not None and end is not None and end <= start:
        sys.exit("--to должно быть больше --from")
    tag = f"{int(start or 0)}-{int(end) if end is not None else 'end'}"
    target = args.target

    if Path(target).exists():  # свой файл
        p = Path(target)
        jid = hashlib.md5(f"{p.resolve()}{tag}".encode()).hexdigest()[:8]
        return [{"id": jid, "kind": "file", "path": p, "start": start, "end": end,
                 "title": args.title or p.stem, "source": str(p)}], "my_videos"

    if target.startswith("http"):  # ссылка на клип / VOD / YouTube
        jid = hashlib.md5(f"{target}{tag}".encode()).hexdigest()[:8]
        title = args.title or twitch.title_of(target)
        m = re.search(r"twitch\.tv/([^/?]+)", target)
        channel = m.group(1) if m and m.group(1) != "videos" else "links"
        return [{"id": jid, "kind": "url", "url": target, "start": start, "end": end,
                 "title": title, "source": target, "tags": [channel] if channel != "links" else []}], channel

    # иначе это ник стримера
    print(f"Ищу топ-клипы {target} за {args.range}...")
    clips = [c for c in twitch.top_clips(target, args.range, args.count)
             if c["views"] >= cfg.get("min_views", 0) and c["duration"] <= cfg.get("max_duration", 90)]
    jobs = [{"id": c["id"], "kind": "url", "url": c["url"], "start": None, "end": None,
             "title": c["title"], "views": c["views"], "source": c["url"], "tags": [target]}
            for c in clips[: args.count]]
    return jobs, target


def main():
    load_env()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

    p = argparse.ArgumentParser(description="Twitch / свой файл -> вертикальное видео для TikTok")
    p.add_argument("target", help="ник стримера, ссылка (клип, VOD) или путь к своему видео")
    p.add_argument("--from", dest="start", help="начало момента, например 1:23:10")
    p.add_argument("--to", dest="end", help="конец момента, например 1:23:55")
    p.add_argument("--title", help="свой заголовок для описания")
    p.add_argument("--range", default=cfg.get("range", "24hr"), choices=sorted(twitch.RANGES))
    p.add_argument("--count", type=int, default=cfg.get("count", 5))
    p.add_argument("--layout", choices=["blur", "split"], default=cfg.get("layout", "blur"))
    p.add_argument("--no-subs", action="store_true", help="без субтитров")
    p.add_argument("--force", action="store_true", help="переделать уже готовые")
    args = p.parse_args()
    cfg["layout"] = args.layout

    if not shutil.which("ffmpeg"):
        sys.exit("FFmpeg не найден. Установи его (см. README) и перезапусти терминал.")

    banner = ROOT / cfg["banner"]["path"]
    banner = banner if banner.exists() else None
    if not banner:
        print(f"! Баннер не найден ({cfg['banner']['path']}), делаю без него.")

    use_subs = cfg["subtitles"].get("enabled", True) and not args.no_subs
    api_key = os.environ.get("GROQ_API_KEY", "")
    if use_subs and not api_key:
        print("! Нет GROQ_API_KEY в .env, делаю без субтитров.")
        use_subs = False

    jobs, folder = build_jobs(args, cfg)
    if not jobs:
        sys.exit("Клипов не найдено. Попробуй --range 7d или проверь ник.")

    out_dir = ROOT / "output" / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    done = 0
    for i, job in enumerate(jobs, 1):
        name = f"{job['id']}_{safe_name(job['title'])}"
        final = out_dir / f"{name}.mp4"
        print(f"[{i}/{len(jobs)}] {job['title']!r}")
        if final.exists() and not args.force:
            print(f"   уже готово: {final}")
            continue
        work = ROOT / "work" / job["id"]
        try:
            print("   подготовка исходника...")
            if job["kind"] == "file":
                src = cut_local(job["path"], work / "source.mp4", job["start"], job["end"])
            else:
                src = twitch.download(job["url"], work, job["start"], job["end"])
            subs = None
            if use_subs:
                print("   субтитры...")
                audio = subtitles.extract_audio(src, work / "audio.mp3")
                words = subtitles.transcribe(audio, api_key, cfg["subtitles"].get("language", "ru"))
                if words:
                    subs = subtitles.write_ass(words, work / "subs.ass", cfg["subtitles"])
            print("   рендер...")
            render.render(src, final, cfg, banner, subs)
            write_info(out_dir / f"{name}.txt", job, cfg.get("hashtags", []))
            shutil.rmtree(work, ignore_errors=True)
            done += 1
            print(f"   готово -> {final}")
        except Exception as e:  # один сломанный клип не должен останавливать остальные
            print(f"   ошибка: {e}")

    print(f"\nСделано: {done}. Папка: {out_dir}")


if __name__ == "__main__":
    main()

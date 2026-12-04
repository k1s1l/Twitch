"""Нарезчик: топ-клипы Twitch -> вертикальные видео для TikTok.

Пример:
    python clipper.py evelone192
    python clipper.py evelone192 --range 7d --count 10 --layout split
"""
import argparse
import json
import os
import re
import shutil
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


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\n\r\t]', "", text).strip()
    return text[:60] or "clip"


def write_info(path: Path, clip: dict, channel: str, tags: list[str]):
    hashtags = " ".join("#" + t for t in [channel, *tags])
    path.write_text(
        f"Описание для TikTok:\n{clip['title']} {hashtags}\n\n"
        f"Источник: {clip['url']}\nПросмотров на Twitch: {clip['views']}\n",
        encoding="utf-8",
    )


def main():
    load_env()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

    p = argparse.ArgumentParser(description="Twitch-клипы -> вертикальные видео")
    p.add_argument("channel", help="ник стримера на Twitch")
    p.add_argument("--range", default=cfg.get("range", "24hr"), choices=sorted(twitch.RANGES))
    p.add_argument("--count", type=int, default=cfg.get("count", 5))
    p.add_argument("--layout", choices=["blur", "split"], default=cfg.get("layout", "blur"))
    p.add_argument("--no-subs", action="store_true", help="без субтитров")
    p.add_argument("--force", action="store_true", help="переделать уже готовые клипы")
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

    print(f"Ищу топ-клипы {args.channel} за {args.range}...")
    clips = [c for c in twitch.top_clips(args.channel, args.range, args.count)
             if c["views"] >= cfg.get("min_views", 0) and c["duration"] <= cfg.get("max_duration", 90)]
    clips = clips[: args.count]
    if not clips:
        sys.exit("Клипов не найдено. Попробуй --range 7d или проверь ник.")

    out_dir = ROOT / "output" / args.channel
    out_dir.mkdir(parents=True, exist_ok=True)
    done = 0
    for i, clip in enumerate(clips, 1):
        name = f"{clip['id']}_{safe_name(clip['title'])}"
        final = out_dir / f"{name}.mp4"
        print(f"[{i}/{len(clips)}] {clip['title']!r} ({clip['views']} просм., {clip['duration']:.0f}с)")
        if final.exists() and not args.force:
            print("   уже готово, пропускаю")
            continue
        work = ROOT / "work" / clip["id"]
        try:
            src = twitch.download(clip["url"], work)
            subs = None
            if use_subs:
                print("   субтитры...")
                audio = subtitles.extract_audio(src, work / "audio.mp3")
                words = subtitles.transcribe(audio, api_key, cfg["subtitles"].get("language", "ru"))
                if words:
                    subs = subtitles.write_ass(words, work / "subs.ass", cfg["subtitles"])
            print("   рендер...")
            render.render(src, final, cfg, banner, subs)
            write_info(out_dir / f"{name}.txt", clip, args.channel, cfg.get("hashtags", []))
            shutil.rmtree(work, ignore_errors=True)
            done += 1
            print(f"   готово -> {final.relative_to(ROOT)}")
        except Exception as e:  # один сломанный клип не должен останавливать остальные
            print(f"   ошибка: {e}")

    print(f"\nСделано клипов: {done}. Папка: {out_dir}")


if __name__ == "__main__":
    main()

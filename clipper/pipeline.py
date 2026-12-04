"""Общая логика обработки одного видео: используется и командой, и приложением."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from clipper import render, subtitles, twitch

if getattr(sys, "frozen", False):
    # Собранная программа (Clipper.exe): встроенные файлы внутри, данные пользователя рядом с exe
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    ROOT = Path(sys.executable).resolve().parent
else:
    BUNDLE = ROOT = Path(__file__).resolve().parent.parent

# встроенный FFmpeg (в собранной программе лежит в bin/)
if (BUNDLE / "bin").exists():
    os.environ["PATH"] = str(BUNDLE / "bin") + os.pathsep + os.environ.get("PATH", "")

CONFIG = ROOT / "config.json"
OUTPUT = ROOT / "output"
WORK = ROOT / "work"


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()


def save_env_key(name: str, value: str):
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [l for l in lines if not l.strip().startswith(name + "=")]
    lines.append(f"{name}={value.strip()}")
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[name] = value.strip()


def ensure_user_files():
    """При первом запуске exe кладёт рядом с ним настройки и баннер по умолчанию."""
    if BUNDLE == ROOT:
        return
    if not CONFIG.exists() and (BUNDLE / "config.json").exists():
        shutil.copy(BUNDLE / "config.json", CONFIG)
    if not (ROOT / "assets").exists() and (BUNDLE / "assets").exists():
        shutil.copytree(BUNDLE / "assets", ROOT / "assets")


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def save_config(cfg: dict):
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_time(t) -> float | None:
    """'1:23:10', '23:10', '95' -> секунды."""
    if t is None or str(t).strip() == "":
        return None
    sec = 0.0
    for part in str(t).strip().split(":"):
        sec = sec * 60 + float(part)
    return sec


def safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\n\r\t]', "", text).strip()
    return text[:60] or "clip"


def description(job: dict, cfg: dict) -> str:
    tags = [*job.get("tags", []), *cfg.get("hashtags", [])]
    return f"{job['title']} " + " ".join("#" + re.sub(r"\s+", "", t) for t in tags)


def cut_local(src: Path, dest: Path, start, end) -> Path:
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(src)]
    if end is not None:
        cmd += ["-t", str(end - (start or 0))]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-c:a", "aac", "-b:a", "192k", str(dest)]
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True, capture_output=True)
    return dest


def process(job: dict, cfg: dict, log=print) -> Path:
    """job: {id, kind: 'file'|'url', path|url, start, end, title, folder, tags}. Возвращает путь к mp4."""
    out_dir = OUTPUT / job.get("folder", "my_videos")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{job['id']}_{safe_name(job['title'])}"
    final = out_dir / f"{name}.mp4"
    work = WORK / job["id"]

    banner = ROOT / cfg["banner"]["path"]
    banner = banner if (cfg["banner"].get("enabled", True) and banner.exists()) else None

    sub_cfg = cfg["subtitles"]
    api_key = os.environ.get("GROQ_API_KEY", "")
    use_subs = sub_cfg.get("enabled", True) and bool(api_key)
    if sub_cfg.get("enabled", True) and not api_key:
        log("Нет ключа Groq: делаю без субтитров")

    try:
        log("Подготовка исходника")
        if job["kind"] == "file":
            src = cut_local(Path(job["path"]), work / "source.mp4", job.get("start"), job.get("end"))
        else:
            src = twitch.download(job["url"], work, job.get("start"), job.get("end"))
        subs = None
        if use_subs:
            log("Распознаю речь")
            audio = subtitles.extract_audio(src, work / "audio.mp3")
            words = subtitles.transcribe(audio, api_key, sub_cfg.get("language", "ru"))
            if words:
                subs = subtitles.write_ass(words, work / "subs.ass", sub_cfg)
        log("Рендер видео")
        render.render(src, final, cfg, banner, subs)
        text = description(job, cfg)
        (out_dir / f"{name}.txt").write_text(
            f"{text}\n\nИсточник: {job.get('source', '')}\n", encoding="utf-8")
        job["description"] = text
        return final
    finally:
        shutil.rmtree(work, ignore_errors=True)


def frame_from(src: Path, at: float = 1.0) -> bytes:
    """Кадр из видео (jpg) — для разметки вебки."""
    r = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", str(at), "-i", str(src), "-frames:v", "1",
         "-vf", "scale=960:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
        check=True, capture_output=True)
    return r.stdout

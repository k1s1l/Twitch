"""Общая логика обработки одного видео: используется и командой, и приложением."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from clipper import game, overlays, render, subtitles, twitch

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
MEMES = ROOT / "memes"
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov", ".webm", ".mkv"}

DEFAULT_CAMPAIGNS = {
    "zloy": {
        "name": "ZLOY (Злой)",
        "channel": "zloyn",
        "description": "{title} {hashtags}\n\ntwitch: twitch.tv/{channel}",
        "hashtags": ["злой", "zloy", "нарезки"],
        "layout": "split",
        "subtitles": False,
        "title_on_video": True,
        "title_style": "yellow",
        "title_size": 74,
        "webcam": {"x": 0.0, "y": 0.0, "w": 0.3, "h": 0.4},
        "webcam_height_share": 0.5,
        "game_center_x": 0.5,
        "blur_regions": [],
    },
    "default": {
        "name": "Без кампании",
        "channel": "",
        "description": "{title} {hashtags}",
        "hashtags": ["twitch", "стрим", "нарезка", "моменты"],
        "layout": "blur",
        "subtitles": True,
        "title_on_video": False,
        "title_style": "yellow",
        "title_size": 74,
        "webcam": {"x": 0.0, "y": 0.0, "w": 0.25, "h": 0.3},
        "webcam_height_share": 0.4,
        "game_center_x": 0.5,
        "blur_regions": [],
    },
}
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
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if "campaigns" not in cfg:  # обновление со старой версии настроек
        cfg["campaigns"] = json.loads(json.dumps(DEFAULT_CAMPAIGNS))
        old = cfg["campaigns"]["default"]
        old.update({"layout": cfg.get("layout", "blur"), "hashtags": cfg.get("hashtags", old["hashtags"])})
        old.update({k: v for k, v in cfg.get("split", {}).items() if k in old})
        old["subtitles"] = cfg.get("subtitles", {}).get("enabled", True)
        cfg["campaign"] = "zloy"
        cfg.setdefault("banner", {})["enabled"] = False  # кампании просят не добавлять рекламу
        save_config(cfg)
    for cid, camp in DEFAULT_CAMPAIGNS.items():  # новые поля по умолчанию
        if cid in cfg["campaigns"]:
            for k, v in camp.items():
                cfg["campaigns"][cid].setdefault(k, v)
    return cfg


def campaign(cfg: dict, cid: str | None = None) -> dict:
    cid = cid or cfg.get("campaign", "default")
    return cfg["campaigns"].get(cid) or next(iter(cfg["campaigns"].values()))


def effective_config(cfg: dict, job: dict) -> dict:
    """Общие настройки + настройки кампании + выбор в конкретном задании."""
    cfg = json.loads(json.dumps(cfg))
    camp = campaign(cfg, job.get("campaign"))
    cfg["layout"] = job.get("layout") or camp.get("layout", "blur")
    cfg["split"] = {"webcam": camp["webcam"], "webcam_height_share": camp["webcam_height_share"],
                    "game_center_x": camp["game_center_x"]}
    cfg["blur_regions"] = camp.get("blur_regions", [])
    subs = job.get("subs")
    cfg["subtitles"]["enabled"] = camp.get("subtitles", True) if subs is None else bool(subs)
    return cfg


def make_overlay(job: dict, cfg: dict, dest: Path) -> Path | None:
    """Заголовок на видео + сообщение из чата одной картинкой."""
    camp = campaign(cfg, job.get("campaign"))
    show_title = job.get("title_on_video")
    show_title = camp.get("title_on_video", False) if show_title is None else show_title
    title_text = job.get("video_title") or ("" if job.get("no_title") else job.get("title", ""))
    show_title = show_title and bool(title_text.strip())  # без заголовка — не выводим «clip»
    title_img = overlays.render_title(
        title_text, job.get("title_style") or camp.get("title_style", "yellow"),
        max_size=int(camp.get("title_size", 74))) if show_title else None
    chat_img = overlays.render_chat(job.get("chat_nick", ""), job.get("chat_text", ""))
    img = overlays.compose(title_img, chat_img)
    if img is None:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest)
    return dest


def meme_path(name: str | None) -> Path | None:
    if not name:
        return None
    p = MEMES / Path(name).name
    return p if p.exists() else None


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
    camp = campaign(cfg, job.get("campaign"))
    tags = []
    for t in [*camp.get("hashtags", []), *job.get("tags", [])]:
        t = "#" + re.sub(r"[\s#]+", "", t)
        if len(t) > 1 and t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    text = camp.get("description") or "{title} {hashtags}"
    title = "" if job.get("no_title") else job.get("title", "")
    text = text.replace("{title}", title).replace("{hashtags}", " ".join(tags))
    text = text.replace("{channel}", camp.get("channel", ""))
    return re.sub(r"[ \t]+\n", "\n", text).strip()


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

    base_cfg = cfg
    cfg = effective_config(cfg, job)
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
        overlay = make_overlay(job, base_cfg, work / "overlay.png")
        meme = meme_path(job.get("meme"))
        if cfg["layout"] in render.GAME_LAYOUTS:
            log("Рисую залипалку")
            cfg["layout"] = render.GAME_LAYOUTS[cfg["layout"]]
            meme = game.render_video(work / "game.mp4", media_duration(src), base_cfg, seed=_seed(job),
                                     size=game_size(cfg))
        log("Рендер видео")
        render.render(src, final, cfg, banner, subs, meme=meme, overlay=overlay)
        text = description(job, base_cfg)
        (out_dir / f"{name}.txt").write_text(
            f"{text}\n\nИсточник: {job.get('source', '')}\n", encoding="utf-8")
        job["description"] = text
        return final
    finally:
        shutil.rmtree(work, ignore_errors=True)


def preview(job: dict, cfg: dict) -> bytes:
    """Кадр будущего видео в формате jpg — для предпросмотра оформления."""
    import hashlib
    eff = effective_config(cfg, job)
    start = job.get("start") or 0
    key = hashlib.md5(f"{job.get('url') or job.get('path')}|{start}".encode()).hexdigest()[:12]
    work = WORK / "preview" / key
    work.mkdir(parents=True, exist_ok=True)
    if job["kind"] == "file":
        src, at = Path(job["path"]), start + 1
    else:
        cached = list(work.glob("source.*"))
        src = cached[0] if cached else twitch.download(job["url"], work, start, start + 3)
        at = 1
    banner = ROOT / cfg["banner"]["path"]
    banner = banner if (cfg["banner"].get("enabled", True) and banner.exists()) else None
    overlay = make_overlay(job, cfg, work / "overlay.png")
    out = work / "preview.jpg"
    meme = meme_path(job.get("meme"))
    if eff["layout"] in render.GAME_LAYOUTS:
        eff["layout"] = render.GAME_LAYOUTS[eff["layout"]]
        meme = game.render_still(work / "game.png", cfg, seed=_seed(job), size=game_size(eff))
    render.still(src, out, eff, at=at, banner=banner, meme=meme, overlay=overlay)
    return out.read_bytes()


def _seed(job: dict) -> int:
    """У каждого ролика своя игра, но одна и та же при повторе и в предпросмотре."""
    import zlib
    return zlib.crc32(f"{job.get('url') or job.get('path')}|{job.get('start')}".encode())


def game_size(cfg: dict) -> tuple[int, int]:
    """Игра рисуется ровно под свою панель, чтобы кольца не обрезались."""
    h = next((ph for kind, ph in render.panel_plan(cfg["layout"], cfg["split"]) if kind == "meme"), game.H)
    return render.W, h


def media_duration(src: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(src)], capture_output=True, text=True).stdout.strip()
    try:
        return max(1.0, float(out))
    except ValueError:
        return 60.0


def frame_from(src: Path, at: float = 1.0) -> bytes:
    """Кадр из видео (jpg) — для разметки вебки."""
    r = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", str(at), "-i", str(src), "-frames:v", "1",
         "-vf", "scale=960:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
        check=True, capture_output=True)
    return r.stdout

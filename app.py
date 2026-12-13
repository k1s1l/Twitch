"""Приложение Clipper. Запуск: Clipper.exe, или python app.py (откроется своё окно, а если не получится — браузер)."""
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys

if getattr(sys, "frozen", False):
    # В программе без консоли print() и логи некуда писать — пишем в файл рядом с exe.
    if sys.stdout is None or sys.stderr is None:
        _log = open(os.path.join(os.path.dirname(sys.executable), "clipper.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or _log
        sys.stderr = sys.stderr or _log
    if sys.platform == "win32":
        # Чтобы FFmpeg и прочие вызовы не открывали мелькающие чёрные окна.
        _orig_init = subprocess.Popen.__init__

        def _quiet_init(self, *args, **kwargs):
            if len(args) < 13:
                kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x08000000  # CREATE_NO_WINDOW
            _orig_init(self, *args, **kwargs)

        subprocess.Popen.__init__ = _quiet_init
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from clipper import chatlog, game, moments, overlays, pipeline, render, twitch

ROOT = pipeline.ROOT
WEB = pipeline.BUNDLE / "web"
UPLOADS = pipeline.WORK / "uploads"
JOBS_FILE = pipeline.OUTPUT / "jobs.json"
ANALYSES = pipeline.OUTPUT / "analyses"
CHAT_DIR = pipeline.OUTPUT / "chat"
LOCAL_FILES = pipeline.WORK / "local_files.json"  # файлы, выбранные в окне программы (без копирования)
PORT = int(os.environ.get("CLIPPER_PORT", "8765"))
DESKTOP = False
VERSION = "1.7"

pipeline.ensure_user_files()
for d in (pipeline.OUTPUT, UPLOADS, pipeline.MEMES, ANALYSES, CHAT_DIR):
    d.mkdir(parents=True, exist_ok=True)
pipeline.load_env()

app = FastAPI(title="Clipper")
recorder = chatlog.Recorder(CHAT_DIR)
WINDOW = None  # окно pywebview, когда программа открыта как приложение


def local_files() -> dict:
    try:
        return json.loads(LOCAL_FILES.read_text(encoding="utf-8"))
    except Exception:
        return {}


def upload_path(uid: str) -> Path:
    """Загруженный файл или файл, выбранный на компьютере (большие стримы не копируем)."""
    uid = Path(uid or "").name
    loc = local_files().get(uid)
    return Path(loc) if loc else UPLOADS / uid


def chat_channels(cfg: dict) -> list[str]:
    rec = cfg.get("chat_record") or {}
    if not rec.get("enabled", True):
        return []
    chans = rec.get("channels") or [c.get("channel", "") for c in cfg.get("campaigns", {}).values()]
    return [c for c in chans if c]


@app.middleware("http")
async def no_cache(request, call_next):
    # Окно программы (WebView2) запоминает старые файлы интерфейса: после обновления
    # пользователь видел прежнюю версию. Запрещаем кэш для всего, кроме готовых видео.
    resp = await call_next(request)
    if not request.url.path.startswith("/media"):
        resp.headers["Cache-Control"] = "no-store"
    return resp
jobs: dict[str, dict] = {}
lock = threading.Lock()
work_q: "queue.Queue[str]" = queue.Queue()


# ---------- задания ----------

def save_jobs():
    with lock:
        data = list(jobs.values())
    JOBS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load_jobs():
    if not JOBS_FILE.exists():
        return
    for j in json.loads(JOBS_FILE.read_text(encoding="utf-8")):
        if j["status"] in ("queued", "running"):
            j["status"], j["stage"] = "queued", "В очереди"
            work_q.put(j["id"])
        jobs[j["id"]] = j


def worker():
    while True:
        jid = work_q.get()
        job = jobs.get(jid)
        if not job or job["status"] != "queued":
            continue
        job["status"] = "running"

        def log(msg):
            job["stage"] = msg
            save_jobs()

        try:
            out = pipeline.process(job, pipeline.load_config(), log=log)
            job["video"] = out.relative_to(pipeline.OUTPUT).as_posix()
            job["status"], job["stage"] = "done", "Готово"
        except Exception as e:
            job["status"], job["stage"] = "error", f"Ошибка: {e}"
        job["finished"] = time.time()
        save_jobs()


def make_job(item: dict) -> dict:
    """Задание из того, что прислал интерфейс (без постановки в очередь)."""
    job = {
        "id": uuid.uuid4().hex[:8],
        "kind": item["kind"],
        "title": (item.get("title") or "").strip() or "clip",  # для имени файла
        "no_title": not (item.get("title") or "").strip(),
        "start": pipeline.parse_time(item.get("start")),
        "end": pipeline.parse_time(item.get("end")),
        "campaign": item.get("campaign"),
        "layout": item.get("layout") or None,
        "subs": item.get("subs"),
        "title_on_video": item.get("title_on_video"),
        "title_style": item.get("title_style") or None,
        "chat_nick": (item.get("chat_nick") or "").strip(),
        "chat_text": (item.get("chat_text") or "").strip(),
        "meme": item.get("meme") or None,
        "folder": item.get("folder") or "my_videos",
        "tags": item.get("tags") or [],
        "source": item.get("url") or item.get("name") or "",
        "status": "queued",
        "stage": "В очереди",
        "created": time.time(),
    }
    if job["start"] is not None and job["end"] is not None and job["end"] <= job["start"]:
        raise HTTPException(400, "Время «по» должно быть больше, чем «с»")
    if job["kind"] == "url":
        job["url"] = item["url"]
    else:
        path = upload_path(item.get("upload_id") or "")
        if not item.get("upload_id") or not path.exists():
            raise HTTPException(400, "Загруженный файл не найден, загрузи его снова")
        job["path"] = str(path)
    return job


def add_job(item: dict) -> dict:
    job = make_job(item)
    with lock:
        jobs[job["id"]] = job
    save_jobs()
    work_q.put(job["id"])
    return job


# ---------- API ----------

@app.get("/api/status")
def status():
    return {
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "groq": bool(os.environ.get("GROQ_API_KEY")),
        "banner": (ROOT / pipeline.load_config()["banner"]["path"]).exists(),
        "desktop": DESKTOP,
        "version": VERSION,
        "layouts": render.LAYOUTS,
        "title_styles": {k: v["label"] for k, v in overlays.STYLES.items()},
        "games": game.GAMES,
        "chat": recorder.status(),
        "config": pipeline.load_config(),
    }


@app.post("/api/config")
def set_config(cfg: dict):
    pipeline.save_config(cfg)
    recorder.set_channels(chat_channels(cfg))
    return {"ok": True}


@app.get("/api/chat/status")
def chat_status():
    st = recorder.status()
    days = []
    for ch in st["channels"]:
        d = CHAT_DIR / ch
        for f in sorted(d.glob("*.jsonl"))[-7:] if d.exists() else []:
            days.append({"channel": ch, "day": f.stem, "size": f.stat().st_size})
    st["days"] = days
    return st


@app.post("/api/pick-file")
def pick_file():
    """Окно выбора файла (только в приложении): большой стрим не копируется, читается с места."""
    if not WINDOW:
        raise HTTPException(400, "Выбор файла работает в окне программы. В браузере перетащи файл.")
    import webview
    res = WINDOW.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False,
                                    file_types=("Видео (*.mp4;*.mkv;*.ts;*.mov;*.flv;*.webm)", "Все файлы (*.*)"))
    if not res:
        return {"cancelled": True}
    path = Path(res[0] if isinstance(res, (list, tuple)) else res)
    info = moments.file_info(path)
    uid = "L" + info["id"]
    files = local_files()
    files[uid] = str(path)
    LOCAL_FILES.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_FILES.write_text(json.dumps(files, ensure_ascii=False), encoding="utf-8")
    return {"upload_id": uid, "name": path.name, "duration": info["duration"]}


@app.get("/api/video/{uid}")
def video(uid: str):
    """Отдаёт загруженный или выбранный файл для просмотра в плеере (с перемоткой)."""
    p = upload_path(uid)
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.post("/api/key")
def set_key(body: dict):
    pipeline.save_env_key("GROQ_API_KEY", body.get("groq", ""))
    return {"ok": True}


@app.get("/api/banner")
def get_banner():
    p = ROOT / pipeline.load_config()["banner"]["path"]
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "no-store"})


@app.post("/api/banner")
def set_banner(file: UploadFile = File(...)):
    cfg = pipeline.load_config()
    dest = ROOT / cfg["banner"]["path"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = UPLOADS / f"banner_{uuid.uuid4().hex}{Path(file.filename or '').suffix}"
    with open(tmp, "wb") as f:
        shutil.copyfileobj(file.file, f)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp), "-frames:v", "1", str(dest)],
                       capture_output=True, text=True)
    tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        raise HTTPException(400, "Не получилось открыть картинку")
    return {"ok": True}


@app.delete("/api/banner")
def del_banner():
    (ROOT / pipeline.load_config()["banner"]["path"]).unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/clips")
def clips(channel: str, range: str = "24hr", count: int = 20):
    channel = channel.strip().lstrip("@").split("/")[-1]
    try:
        items = twitch.top_clips(channel, range, count)
    except Exception as e:
        raise HTTPException(400, f"Не удалось получить клипы: {e}")
    return {"channel": channel, "clips": items[:count]}


@app.post("/api/upload")
def upload(file: UploadFile = File(...)):
    uid = uuid.uuid4().hex[:10] + Path(file.filename or "video.mp4").suffix.lower()
    with open(UPLOADS / uid, "wb") as f:
        shutil.copyfileobj(file.file, f, length=4 * 1024 * 1024)
    dur = 0.0
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                        str(UPLOADS / uid)], capture_output=True, text=True)
    try:
        dur = float(r.stdout.strip())
    except ValueError:
        (UPLOADS / uid).unlink(missing_ok=True)
        raise HTTPException(400, "Это не похоже на видеофайл")
    return {"upload_id": uid, "name": file.filename, "duration": dur}


@app.get("/api/frame")
def frame(upload_id: str, at: float = 1.0):
    p = upload_path(upload_id)
    if not p.exists():
        raise HTTPException(404)
    try:
        return Response(pipeline.frame_from(p, at), media_type="image/jpeg")
    except Exception:
        raise HTTPException(400, "Не удалось взять кадр")


@app.post("/api/jobs")
def create_jobs(body: dict):
    return {"jobs": [add_job(it) for it in body.get("items", [])]}


@app.get("/api/jobs")
def list_jobs():
    with lock:
        data = sorted(jobs.values(), key=lambda j: j["created"], reverse=True)
    return {"jobs": data}


@app.post("/api/jobs/{jid}/retry")
def retry(jid: str):
    job = jobs.get(jid)
    if not job:
        raise HTTPException(404)
    job["status"], job["stage"] = "queued", "В очереди"
    save_jobs()
    work_q.put(jid)
    return job


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    with lock:
        job = jobs.pop(jid, None)
    if job and job.get("video"):
        mp4 = pipeline.OUTPUT / job["video"]
        mp4.unlink(missing_ok=True)
        mp4.with_suffix(".txt").unlink(missing_ok=True)
    save_jobs()
    return {"ok": True}


@app.post("/api/open-folder")
def open_folder(body: dict):
    p = pipeline.OUTPUT / (body.get("folder") or "")
    p = p if p.exists() else pipeline.OUTPUT
    if sys.platform == "win32":
        os.startfile(p)  # noqa
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


# ---------- ИИ-поиск моментов ----------
analysis = {"status": "idle"}  # текущий/последний анализ
analysis_lock = threading.Lock()


@app.get("/api/vods")
def vods(channel: str):
    channel = channel.strip().lstrip("@").split("/")[-1]
    try:
        return {"channel": channel, "vods": moments.list_vods(channel)}
    except Exception as e:
        raise HTTPException(400, f"Не удалось получить записи: {e}")


def _run_analysis(url: str, count: int, streamer: str, auto: dict | None = None, path: str | None = None,
                  channel: str = "", mode: str = "loud", upload_id: str = "", name: str = ""):
    def stage(text, frac):
        analysis.update({"stage": text, "progress": round(frac, 3)})

    try:
        res = moments.analyze(url, api_key=os.environ.get("GROQ_API_KEY", ""), count=count, streamer=streamer,
                              workdir=pipeline.WORK / "analyze", on_stage=stage, path=path, channel=channel,
                              mode=mode, chat_dir=CHAT_DIR)
        res["streamer"] = streamer
        res["upload_id"] = upload_id
        if path and name:
            res["title"] = Path(name).stem  # имя файла, как его выбрали, а не внутренний номер
        (ANALYSES / f"{res['id']}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        queued = _queue_batch(res, auto) if auto is not None else 0
        analysis.update({"status": "done", "id": res["id"], "progress": 1, "queued": queued,
                         "stage": f"Готово, в очереди {queued} видео" if auto is not None else "Готово"})
    except Exception as e:
        analysis.update({"status": "error", "stage": f"Ошибка: {e}"})
    finally:
        shutil.rmtree(pipeline.WORK / "analyze", ignore_errors=True)


def _queue_batch(res: dict, style: dict) -> int:
    """Пакетный режим: все найденные моменты сразу в очередь на сборку."""
    min_score = int(style.get("min_score") or 1)
    picked = [m for m in res["moments"] if m.get("score", 0) >= min_score]
    picked.sort(key=lambda m: m["start"])  # по порядку стрима — удобнее заливать
    n = 0
    for m in picked:
        item = {k: v for k, v in style.items() if k != "min_score"}
        item.update({"start": m["start"], "end": m["end"], "title": m.get("title") or "",
                     "folder": res.get("channel") or "batch"})
        if res.get("upload_id"):
            item.update({"kind": "file", "upload_id": res["upload_id"]})
        else:
            item.update({"kind": "url", "url": res["url"]})
        if m.get("chat_text"):  # сообщение, которое читал стример, — на плашку чата
            item.update({"chat_nick": m.get("chat_nick") or "", "chat_text": m["chat_text"]})
        try:
            add_job(item)
            n += 1
        except Exception:
            pass
    return n


@app.post("/api/analyze")
def start_analysis(body: dict):
    url = (body.get("url") or "").strip()
    upload_id = (body.get("upload_id") or "").strip()
    path = None
    if upload_id:
        p = upload_path(upload_id)
        if not p.exists():
            raise HTTPException(400, "Файл стрима не найден, выбери его снова")
        path, url = str(p), ""
    elif not re.search(r"twitch\.tv/(videos/|[^/]+/v/)\d+", url):
        raise HTTPException(400, "Нужна ссылка на запись стрима: https://www.twitch.tv/videos/...")
    mode = "chat" if body.get("mode") == "chat" else "loud"
    if mode == "chat" and not os.environ.get("GROQ_API_KEY"):
        raise HTTPException(400, "Для режима «Читает чат» нужен ключ Groq: Настройки → Субтитры")
    with analysis_lock:
        if analysis.get("status") == "running":
            raise HTTPException(409, "Уже идёт анализ другого стрима, дождись окончания")
        analysis.clear()
        analysis.update({"status": "running", "url": url or upload_id, "stage": "Запускаю", "progress": 0,
                         "started": time.time()})
    count = max(4, min(90, int(body.get("count") or 12)))
    auto = body.get("auto") if isinstance(body.get("auto"), dict) else None
    threading.Thread(target=_run_analysis, daemon=True,
                     args=(url, count, body.get("streamer") or "", auto, path, body.get("channel") or "", mode,
                           upload_id, body.get("name") or "")).start()
    return analysis


@app.get("/api/analysis")
def analysis_status():
    return analysis


@app.get("/api/analyses")
def list_analyses():
    out = []
    for p in sorted(ANALYSES.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append({k: d.get(k) for k in ("id", "title", "channel", "duration", "created", "ai")}
                       | {"count": len(d.get("moments", []))})
        except Exception:
            continue
    return {"analyses": out}


@app.get("/api/analyses/{aid}")
def get_analysis(aid: str):
    p = ANALYSES / f"{Path(aid).name}.json"
    if not p.exists():
        raise HTTPException(404)
    return json.loads(p.read_text(encoding="utf-8"))


@app.delete("/api/analyses/{aid}")
def del_analysis(aid: str):
    (ANALYSES / f"{Path(aid).name}.json").unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/open-url")
def open_url(body: dict):
    url = body.get("url", "")
    if not re.match(r"https://(www\.)?twitch\.tv/", url):
        raise HTTPException(400)
    webbrowser.open(url)
    return {"ok": True}


@app.get("/api/memes")
def list_memes():
    items = []
    for p in sorted(pipeline.MEMES.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.suffix.lower() in pipeline.MEDIA_EXT:
            items.append({"name": p.name, "video": p.suffix.lower() not in render.IMAGE_EXT})
    return {"memes": items}


@app.post("/api/memes")
def add_meme(file: UploadFile = File(...)):
    name = Path(file.filename or "meme").name
    stem, ext = Path(name).stem[:40] or "meme", Path(name).suffix.lower()
    if ext not in pipeline.MEDIA_EXT:
        raise HTTPException(400, "Нужна картинка (png, jpg, gif) или видео (mp4, mov, webm)")
    dest = pipeline.MEMES / f"{stem}{ext}"
    i = 2
    while dest.exists():
        dest = pipeline.MEMES / f"{stem}_{i}{ext}"
        i += 1
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"name": dest.name}


@app.delete("/api/memes/{name}")
def del_meme(name: str):
    (pipeline.MEMES / Path(name).name).unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/memes/{name}/thumb")
def meme_thumb(name: str):
    p = pipeline.MEMES / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    if p.suffix.lower() in render.IMAGE_EXT:
        return FileResponse(p)
    try:
        return Response(pipeline.frame_from(p, 0.5), media_type="image/jpeg")
    except Exception:
        raise HTTPException(400)


@app.post("/api/preview")
def preview(item: dict):
    job = make_job(item)
    try:
        return Response(pipeline.preview(job, pipeline.load_config()), media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"Не получилось сделать предпросмотр: {e}")


@app.post("/api/game/preview")
def game_preview(body: dict):
    """Короткое видео залипалки с настройками из формы (ещё не сохранёнными)."""
    seed = int(body.get("seed") or 0) or None
    dest = pipeline.WORK / "game_preview.mp4"
    try:
        game.render_video(dest, 6, {"game": body.get("game") or {}}, seed=seed, size=(540, 480))
    except Exception as e:
        raise HTTPException(400, f"Не получилось нарисовать игру: {e}")
    return Response(dest.read_bytes(), media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/api/game/random")
def game_random():
    return game.randomize()


@app.post("/api/reveal")
def reveal(body: dict):
    """Открывает папку и выделяет в ней готовое видео."""
    p = (pipeline.OUTPUT / body.get("video", "")).resolve()
    if not p.exists() or pipeline.OUTPUT.resolve() not in p.parents:
        raise HTTPException(404)
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(p)])
    else:
        return open_folder({"folder": p.parent.relative_to(pipeline.OUTPUT).as_posix()})
    return {"ok": True}


app.mount("/media", StaticFiles(directory=pipeline.OUTPUT), name="media")
app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


def free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return sock.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("нет свободного порта")


def selftest() -> int:
    """Проверка собранной программы (используется при сборке на GitHub). Пишет selftest.txt рядом с exe."""
    lines, ok = [], True

    def check(name, fn):
        nonlocal ok
        try:
            lines.append(f"OK   {name}: {fn() or ''}")
        except Exception as e:
            ok = False
            lines.append(f"FAIL {name}: {e!r}")

    check("web", lambda: (WEB / "index.html").exists() or (_ for _ in ()).throw(FileNotFoundError(WEB)))
    check("ffmpeg", lambda: shutil.which("ffmpeg") or (_ for _ in ()).throw(FileNotFoundError("ffmpeg")))
    check("ffprobe", lambda: shutil.which("ffprobe") or (_ for _ in ()).throw(FileNotFoundError("ffprobe")))

    def filters():
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
        assert " ass " in out, "нет фильтра ass (субтитры)"
        return "ass ok"
    check("ffmpeg filters", filters)
    check("yt_dlp", lambda: __import__("yt_dlp").version.__version__)
    check("config", lambda: pipeline.load_config()["campaign"])

    def title():
        img = overlays.render_title("Тест заголовка 😭", "green")
        assert img is not None and img.width > 100
        font_ok = (overlays.FONT_DIR / "Montserrat.ttf").exists()
        assert font_ok, f"нет шрифта в {overlays.FONT_DIR}"
        emoji = overlays.emoji_image("😭", 60)
        return "шрифт ok, эмодзи " + ("ok" if emoji is not None else "НЕТ (будут без эмодзи)")
    check("title", title)

    def game_check():  # залипалка: рисуется и кодируется FFmpeg
        out = pipeline.WORK / "selftest_game.mp4"
        game.render_video(out, 1, None, seed=1, size=(270, 240))
        size = out.stat().st_size
        out.unlink()
        return f"видео {size} байт"
    check("game", game_check)

    def window():
        import webview  # noqa
        if sys.platform == "win32":
            import clr  # noqa  (pythonnet, нужен окну на Windows)
            from webview.platforms import winforms  # noqa
        return "ok"
    check("webview", window)
    check("websocket", lambda: __import__("websocket").__version__)

    (ROOT / "selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok else 1


def main():
    global DESKTOP, WINDOW
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    load_jobs()
    threading.Thread(target=worker, daemon=True).start()
    try:
        recorder.set_channels(chat_channels(pipeline.load_config()))
    except Exception as e:
        print("Запись чата не запустилась:", e)
    port = free_port(PORT)
    url = f"http://127.0.0.1:{port}/?v={VERSION}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    print(f"\n  Clipper запущен: {url}\n  Не закрывай это окно, пока работаешь.\n")

    if not os.environ.get("CLIPPER_BROWSER"):
        try:
            import webview  # своё окно программы (на Windows через встроенный Edge WebView2)

            DESKTOP = True
            threading.Thread(target=server.run, daemon=True).start()
            for _ in range(100):  # ждём, пока сервер поднимется
                if server.started:
                    break
                time.sleep(0.05)
            WINDOW = webview.create_window("Clipper", url, width=1400, height=900, min_size=(900, 600),
                                           background_color="#0e0e12")
            webview.start(private_mode=False)
            return  # окно закрыли — программа завершается
        except Exception as e:
            DESKTOP = False
            print(f"Своё окно не открылось ({e}), открываю в браузере.")
            if server.started:  # сервер уже работает в фоне
                webbrowser.open(url)
                threading.Event().wait()
                return

    if not os.environ.get("CLIPPER_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    server.run()


if __name__ == "__main__":
    main()

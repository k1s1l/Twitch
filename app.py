"""Приложение в браузере. Запуск: python app.py (или двойной клик по Запустить.bat)."""
import copy
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from clipper import pipeline, twitch

ROOT = pipeline.ROOT
WEB = ROOT / "web"
UPLOADS = pipeline.WORK / "uploads"
JOBS_FILE = pipeline.OUTPUT / "jobs.json"
PORT = int(os.environ.get("CLIPPER_PORT", "8765"))

for d in (pipeline.OUTPUT, UPLOADS):
    d.mkdir(parents=True, exist_ok=True)
pipeline.load_env()

app = FastAPI(title="Clipper")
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
            cfg = pipeline.load_config()
            cfg["layout"] = job.get("layout") or cfg.get("layout", "blur")
            if job.get("subs") is False:
                cfg["subtitles"]["enabled"] = False
            out = pipeline.process(job, cfg, log=log)
            job["video"] = out.relative_to(pipeline.OUTPUT).as_posix()
            job["status"], job["stage"] = "done", "Готово"
        except Exception as e:
            job["status"], job["stage"] = "error", f"Ошибка: {e}"
        job["finished"] = time.time()
        save_jobs()


def add_job(item: dict) -> dict:
    jid = uuid.uuid4().hex[:8]
    job = {
        "id": jid,
        "kind": item["kind"],
        "title": (item.get("title") or "").strip() or "clip",
        "start": pipeline.parse_time(item.get("start")),
        "end": pipeline.parse_time(item.get("end")),
        "layout": item.get("layout"),
        "subs": item.get("subs", True),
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
        path = UPLOADS / item["upload_id"]
        if not path.exists():
            raise HTTPException(400, "Загруженный файл не найден, загрузи его снова")
        job["path"] = str(path)
    with lock:
        jobs[jid] = job
    save_jobs()
    work_q.put(jid)
    return job


# ---------- API ----------

@app.get("/api/status")
def status():
    return {
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "groq": bool(os.environ.get("GROQ_API_KEY")),
        "banner": (ROOT / pipeline.load_config()["banner"]["path"]).exists(),
        "config": pipeline.load_config(),
    }


@app.post("/api/config")
def set_config(cfg: dict):
    pipeline.save_config(cfg)
    return {"ok": True}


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
    p = UPLOADS / Path(upload_id).name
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


app.mount("/media", StaticFiles(directory=pipeline.OUTPUT), name="media")
app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


def main():
    load_jobs()
    threading.Thread(target=worker, daemon=True).start()
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  Clipper запущен: {url}\n  Не закрывай это окно, пока работаешь.\n")
    if not os.environ.get("CLIPPER_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()

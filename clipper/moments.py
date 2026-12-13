"""ИИ-поиск моментов в записи стрима (VOD).

1. Громкость звука по секундам (звуковая дорожка стрима, параллельно в несколько потоков).
2. Кандидаты: всплески громкости относительно фона (крик, смех, бурная реакция).
3. Если есть ключ Groq: распознаём речь в каждом кандидате, ИИ оценивает момент,
   уточняет границы, придумывает заголовок и помечает рискованные темы.
"""
import array
import json
import math
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
import yt_dlp

from clipper import llm, subtitles
from clipper.hls import HLS_IN, hls_segments, sub_playlist

RATE = 4000  # Гц: для громкости больше не нужно


def list_vods(channel: str, limit: int = 12) -> list[dict]:
    url = f"https://www.twitch.tv/{channel}/videos?filter=archives&sort=time"
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": limit}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    out = []
    for e in info.get("entries") or []:
        vid = str(e.get("id") or "").lstrip("v")
        out.append({
            "id": vid,
            "url": e.get("url") or f"https://www.twitch.tv/videos/{vid}",
            "title": e.get("title") or "",
            "duration": e.get("duration") or 0,
            "timestamp": e.get("timestamp"),
            "thumbnail": e.get("thumbnail") or "",
        })
    return out


def vod_info(url: str) -> dict:
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    fmts = info.get("formats") or []
    audio = [f for f in fmts if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
    pick = audio[0] if audio else sorted(fmts, key=lambda f: f.get("tbr") or 1e9)[0]
    return {
        "id": str(info.get("id") or "").lstrip("v"),
        "title": info.get("title") or "",
        "channel": info.get("uploader_id") or info.get("uploader") or "",
        "duration": float(info.get("duration") or 0),
        "timestamp": info.get("timestamp"),
        "audio_url": pick["url"],
        "http_headers": pick.get("http_headers") or {},
    }


def _loudness_chunk(info: dict, start: float, length: float, progress: list, idx: int) -> list[float]:
    m3u8 = info["workdir"] / f"loud{idx}.m3u8"
    offset = sub_playlist(info["playlist"], start, start + length, m3u8)
    cmd = ["ffmpeg", "-loglevel", "error", *HLS_IN, "-i", str(m3u8), "-ss", str(offset), "-t", str(length),
           "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out = []
    step = RATE * 2
    while True:
        b = p.stdout.read(step)
        if not b:
            break
        a = array.array("h", b[: len(b) // 2 * 2])
        if not a:
            break
        rms = math.sqrt(sum(x * x for x in a) / len(a))
        out.append(20 * math.log10(max(rms, 1.0) / 32768))
        progress[idx] = len(out)
    p.wait()
    return out


def loudness(info: dict, on_progress=None, workers: int = 4) -> list[float]:
    """Громкость (дБ) для каждой секунды стрима."""
    dur = info["duration"]
    n = max(1, min(workers, int(dur // 600) or 1))
    size = math.ceil(dur / n)
    progress = [0] * n
    done = threading.Event()

    def report():
        while not done.wait(1.0):
            if on_progress:
                on_progress(min(0.999, sum(progress) / max(dur, 1)))

    threading.Thread(target=report, daemon=True).start()
    try:
        with ThreadPoolExecutor(n) as ex:
            parts = list(ex.map(lambda i: _loudness_chunk(info, i * size, min(size, dur - i * size), progress, i),
                                range(n)))
    finally:
        done.set()
    series = []
    for i, part in enumerate(parts):  # куски могут быть на секунду длиннее/короче
        series.extend(part[:size] if i < n - 1 else part)
    return series


def _rolling(values: list[float], radius: int, fn) -> list[float]:
    out = []
    for i in range(len(values)):
        lo, hi = max(0, i - radius), min(len(values), i + radius + 1)
        out.append(fn(values[lo:hi]))
    return out


def _median(v):
    s = sorted(v)
    return s[len(s) // 2]


def candidates(db: list[float], count: int = 12, min_gap: int = 60, before: int = 22, after: int = 14,
               min_len: int = 15, max_len: int = 60) -> list[dict]:
    """Ищет всплески громкости относительно фона вокруг."""
    if len(db) < 30:
        return []
    # фон: медиана за ±90 секунд (считаем по 5-секундным блокам — так быстрее)
    blocks = [_median(db[i:i + 5]) for i in range(0, len(db), 5)]
    base_b = _rolling(blocks, 18, _median)
    base = [base_b[min(i // 5, len(base_b) - 1)] for i in range(len(db))]
    # тишину (паузы, AFK) не считаем фоном: иначе любой звук после паузы выглядит как всплеск
    excite = [max(0.0, d - max(b, -50)) for d, b in zip(db, base)]
    smooth = _rolling(excite, 2, lambda v: sum(v) / len(v))
    sustained = _rolling(smooth, 4, lambda v: sum(v) / len(v))
    score = [0.6 * s + 0.4 * t for s, t in zip(smooth, sustained)]

    order = sorted(range(len(score)), key=lambda i: score[i], reverse=True)
    picked: list[int] = []
    for i in order:
        if score[i] <= 0.5:
            break
        if all(abs(i - j) >= min_gap for j in picked):
            picked.append(i)
        if len(picked) >= count:
            break
    top = max((score[i] for i in picked), default=1) or 1
    out = []
    for i in picked:
        # конец — когда громкость спала после пика
        end = i + after
        while end < min(len(db) - 1, i + max_len - before) and smooth[end] > score[i] * 0.35:
            end += 1
        start = max(0, i - before)
        end = min(len(db), max(end, start + min_len))
        out.append({
            "start": float(start), "end": float(end), "peak": float(i),
            "signal": round(score[i] / top * 10, 1),
        })
    return sorted(out, key=lambda c: c["start"])


def _clip_audio(info: dict, start: float, end: float, dest: Path) -> Path:
    m3u8 = dest.with_suffix(".m3u8")
    offset = sub_playlist(info["playlist"], start, end, m3u8)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *HLS_IN, "-i", str(m3u8), "-ss", str(offset), "-t", str(end - start),
           "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(dest)]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest


PROMPT = """Ты помогаешь нарезчику стримов делать вирусные ролики для TikTok/Shorts/Reels.
Стример: {streamer}. Стрим: «{title}».
Ниже кандидаты: отрезки стрима, где резко выросла громкость (крик, смех, бурная реакция).
Для каждого дан текст речи с секундами от начала отрезка.

Оцени каждый кандидат и верни ТОЛЬКО JSON без пояснений вокруг:
{{"moments": [{{"id": <номер>, "score": <1-10, насколько залетит как отдельный ролик>,
  "title": "<короткий цепляющий заголовок на русском, до 60 символов, можно 1-2 эмодзи>",
  "start": <секунда начала внутри отрезка>, "end": <секунда конца внутри отрезка>,
  "why": "<одна короткая фраза, почему смешно/интересно>",
  "risk": "<пусто, или кратко: политика / наркотики / казино-ставки / оскорбления / реклама>"}}]}}

Правила:
- Ролик должен быть понятен без контекста стрима, с сильным началом. 15–45 секунд лучше всего.
- start/end выбирай так, чтобы ролик начинался прямо перед смешным местом и заканчивался после реакции.
- Скучные отрезки (просто громкая музыка, шум, игра без реакции) — score 1-3.
- Заголовок в стиле нарезок: «Злой заказывает еду на инглише 😭», «Про паяльник сильно». Без кликбейта-вранья.

Кандидаты:
{items}
"""


def _format_words(words: list[dict], offset: float) -> str:
    parts, last = [], -10.0
    for w in words:
        t = w["start"] - offset
        if t - last >= 5:
            parts.append(f"[{int(t)}с]")
            last = t
        parts.append(w["word"])
    return " ".join(parts)[:1800]


def analyze(url: str, api_key: str = "", count: int = 12, streamer: str = "", workdir: Path | None = None,
            on_stage=None) -> dict:
    """Полный анализ VOD. on_stage(текст, доля 0..1) — для прогресса."""
    stage = on_stage or (lambda *a: None)
    stage("Получаю информацию о стриме", 0.01)
    info = vod_info(url)
    info["playlist"] = hls_segments(info["audio_url"], info["http_headers"])
    if info["playlist"]["total"]:
        info["duration"] = info["playlist"]["total"]
    workdir = Path(workdir or Path("work") / "analyze")
    workdir.mkdir(parents=True, exist_ok=True)
    info["workdir"] = workdir
    t0 = time.time()
    stage("Слушаю звук стрима", 0.02)
    db = loudness(info, on_progress=lambda f: stage("Слушаю звук стрима", 0.02 + f * 0.6))
    # чем больше роликов просят, тем ближе друг к другу могут стоять моменты
    gap = int(max(25, min(60, len(db) / max(1, count) * 0.7)))
    cands = candidates(db, count=count, min_gap=gap)
    result = {
        "id": info["id"], "url": url, "title": info["title"], "channel": info["channel"],
        "duration": info["duration"], "created": time.time(), "ai": False, "moments": [],
        "loudness": [round(x, 1) for x in db[::5]],  # для графика: каждые 5 секунд
        "analysis_seconds": 0,
    }
    for i, c in enumerate(cands):
        c.update({"id": i + 1, "score": max(1, round(c["signal"])), "title": "", "why": "", "risk": "", "text": ""})

    if api_key and cands:
        items = []
        for i, c in enumerate(cands):
            stage(f"Распознаю речь: момент {i + 1} из {len(cands)}", 0.62 + 0.28 * i / len(cands))
            try:
                audio = _clip_audio(info, c["start"], c["end"], workdir / f"m{i}.mp3")
                words = subtitles.transcribe(audio, api_key, "ru")
                c["text"] = " ".join(w["word"] for w in words)[:600]
                items.append(f"#{c['id']} (длина {int(c['end'] - c['start'])}с, сила всплеска {c['signal']}/10):\n"
                             f"{_format_words(words, 0.0) or '(речи нет)'}")
            except Exception as e:
                items.append(f"#{c['id']}: (не удалось распознать: {e})")
        stage("ИИ выбирает лучшие моменты", 0.92)
        try:
            data = {"moments": []}
            chunk = 15  # по 15 моментов за раз: длинный стрим целиком не влезает в один запрос
            for k in range(0, len(items), chunk):
                stage(f"ИИ оценивает моменты {k + 1}–{min(len(items), k + chunk)} из {len(items)}",
                      0.92 + 0.07 * k / len(items))
                raw = llm.chat(api_key, PROMPT.format(streamer=streamer or info["channel"], title=info["title"],
                                                      items="\n\n".join(items[k:k + chunk])))
                data["moments"] += llm.parse_json(raw).get("moments", [])
            by_id = {c["id"]: c for c in cands}
            for m in data.get("moments", []):
                c = by_id.get(int(m.get("id", -1)))
                if not c:
                    continue
                length = c["end"] - c["start"]
                s = min(max(0.0, float(m.get("start", 0))), length - 5)
                e = min(length, max(s + 8, float(m.get("end", length))))
                base = c["start"]
                c.update({
                    "start": round(base + s, 1), "end": round(base + e, 1),
                    "score": max(1, min(10, int(m.get("score", c["signal"])))),
                    "title": str(m.get("title", ""))[:80], "why": str(m.get("why", ""))[:200],
                    "risk": str(m.get("risk", "") or "")[:80],
                })
            rated = {int(m.get("id", -1)) for m in data.get("moments", [])}
            for c in cands:
                if c["id"] not in rated:  # ИИ пропустил — оцениваем только по громкости, но ниже
                    c["score"] = max(1, round(c["signal"] / 2))
                    c["why"] = c["why"] or "ИИ не оценил этот момент"
            result["ai"] = True
        except Exception as e:
            result["ai_error"] = str(e)[:300]
    result["moments"] = sorted(cands, key=lambda c: c["score"], reverse=True)
    result["analysis_seconds"] = int(time.time() - t0)
    stage("Готово", 1.0)
    return result


def twitch_time(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{s % 3600 // 60}m{s % 60}s"

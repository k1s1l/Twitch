"""ИИ-поиск моментов в записи стрима (VOD с Twitch или скачанный файл).

Режим «яркие моменты»:
1. Громкость звука по секундам (параллельно в несколько потоков).
2. Кандидаты: всплески громкости относительно фона (крик, смех, бурная реакция),
   плюс всплески сообщений в чате, если чат этого стрима был записан.
3. Если есть ключ Groq: распознаём речь в каждом кандидате, ИИ оценивает момент,
   уточняет границы, придумывает заголовок и помечает рискованные темы.

Режим «читает чат»: распознаём речь всего стрима, ИИ ищет места, где стример
зачитывает сообщения или донаты, и восстанавливает ник и текст сообщения.
Если чат записан, текст заменяется точным сообщением из записи.
"""
import array
import difflib
import hashlib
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

from clipper import chatlog, llm, subtitles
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


def file_info(path: Path, channel: str = "") -> dict:
    """Описание скачанного файла стрима — как vod_info, но для файла."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True).stdout.strip()
    try:
        dur = float(out)
    except ValueError:
        raise RuntimeError("Не получилось прочитать файл: это точно видео?")
    st = path.stat()
    uid = "f" + hashlib.md5(f"{path.name}|{st.st_size}".encode()).hexdigest()[:10]
    return {"id": uid, "title": path.stem, "channel": channel, "duration": dur, "timestamp": None,
            "path": str(path)}


def _audio_input(info: dict, start: float, end: float, tmp: Path) -> tuple[list[str], float]:
    """Аргументы ffmpeg для куска звука [start, end] и сдвиг, который ещё нужно пропустить."""
    if info.get("path"):
        return ["-ss", str(start), "-i", info["path"]], 0.0
    offset = sub_playlist(info["playlist"], start, end, tmp)
    return [*HLS_IN, "-i", str(tmp)], offset


def _loudness_chunk(info: dict, start: float, length: float, progress: list, idx: int) -> list[float]:
    inp, offset = _audio_input(info, start, start + length, info["workdir"] / f"loud{idx}.m3u8")
    cmd = ["ffmpeg", "-loglevel", "error", *inp, "-ss", str(offset), "-t", str(length),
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


def _chat_boost(chat: list[int], n: int) -> list[float]:
    """Всплески сообщений в чате -> добавка к оценке. Чат реагирует с опозданием ~6 секунд."""
    lag = 6
    rate = _rolling(chat, 5, sum)
    blocks = [_median(rate[i:i + 5]) for i in range(0, len(rate), 5)] or [0]
    base_b = _rolling(blocks, 36, _median)
    out = [0.0] * n
    for i in range(n):
        j = i + lag
        if j < len(rate):
            b = base_b[min(j // 5, len(base_b) - 1)]
            out[i] = 1.5 * max(0.0, (rate[j] - b) / (b + 3))
    return out


def candidates(db: list[float], count: int = 12, min_gap: int = 60, before: int = 22, after: int = 14,
               min_len: int = 15, max_len: int = 60, chat: list[int] | None = None) -> list[dict]:
    """Ищет всплески громкости (и чата, если он записан) относительно фона вокруг."""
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
    if chat and any(chat):
        score = [a + b for a, b in zip(score, _chat_boost(chat, len(score)))]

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


def _clip_audio(info: dict, start: float, end: float, dest: Path, bitrate: str = "48k") -> Path:
    inp, offset = _audio_input(info, start, end, dest.with_suffix(".m3u8"))
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inp, "-ss", str(offset), "-t", str(end - start),
           "-vn", "-ac", "1", "-ar", "16000", "-b:a", bitrate, str(dest)]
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
            on_stage=None, path: str | None = None, channel: str = "", mode: str = "loud",
            chat_dir: Path | None = None) -> dict:
    """Полный анализ VOD или файла. on_stage(текст, доля 0..1) — для прогресса.
    mode: loud — яркие моменты, chat — где стример читает чат."""
    stage = on_stage or (lambda *a: None)
    stage("Получаю информацию о стриме", 0.01)
    if path:
        info = file_info(Path(path), channel)
    else:
        info = vod_info(url)
        info["playlist"] = hls_segments(info["audio_url"], info["http_headers"])
        if info["playlist"]["total"]:
            info["duration"] = info["playlist"]["total"]
    # записанный чат этого стрима (только для записей с Twitch: у них известно время начала)
    chat_msgs = []
    if chat_dir and info.get("timestamp") and info.get("channel"):
        t0 = float(info["timestamp"])
        chat_msgs = chatlog.messages(chat_dir, info["channel"], t0, t0 + info["duration"])
        for m in chat_msgs:
            m["s"] = round(m["t"] - t0, 1)  # секунда записи стрима
    if mode == "chat":
        return analyze_chat_reads(info, api_key, streamer, workdir, stage, chat_msgs, url)
    workdir = Path(workdir or Path("work") / "analyze")
    workdir.mkdir(parents=True, exist_ok=True)
    info["workdir"] = workdir
    t0 = time.time()
    stage("Слушаю звук стрима", 0.02)
    db = loudness(info, on_progress=lambda f: stage("Слушаю звук стрима", 0.02 + f * 0.6))
    # чем больше роликов просят, тем ближе друг к другу могут стоять моменты
    gap = int(max(25, min(60, len(db) / max(1, count) * 0.7)))
    chat_rate = chatlog.activity([{"t": m["s"]} for m in chat_msgs], 0, len(db)) if chat_msgs else None
    cands = candidates(db, count=count, min_gap=gap, chat=chat_rate)
    result = _result(info, url)
    result["loudness"] = [round(x, 1) for x in db[::5]]  # для графика: каждые 5 секунд
    result["chat_count"] = len(chat_msgs)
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
    for c in cands:  # сообщение из записанного чата, на которое, скорее всего, реакция
        _attach_chat(c, chat_msgs)
    result["moments"] = sorted(cands, key=lambda c: c["score"], reverse=True)
    result["analysis_seconds"] = int(time.time() - t0)
    stage("Готово", 1.0)
    return result


def _result(info: dict, url: str) -> dict:
    return {
        "id": info["id"], "url": url or "", "path": info.get("path", ""), "title": info["title"],
        "channel": info["channel"], "duration": info["duration"], "created": time.time(), "ai": False,
        "moments": [], "loudness": [], "analysis_seconds": 0, "mode": "loud",
    }


def _attach_chat(c: dict, msgs: list[dict]):
    """Сообщения из записанного чата рядом с моментом: из них можно выбрать одно на плашку."""
    if c.get("chat_text") or not msgs:
        return
    peak = c.get("peak", c["start"])
    near = [m for m in msgs if peak - 25 <= m["s"] <= peak + 4 and len(m["text"].strip()) >= 4]
    seen, out = set(), []
    for m in reversed(near):  # от самых близких к пику
        key = m["text"].strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"nick": m["nick"], "text": m["text"][:200], "s": m["s"]})
        if len(out) >= 12:
            break
    c["chat_near"] = out


# ---------------------------------------------------------------- режим «читает чат»

CHAT_PROMPT = """Ты помогаешь нарезчику стримов. Стример: {streamer}. Стрим: «{title}».
Ниже расшифровка речи стримера, в квадратных скобках — секунда от начала стрима.

Найди места, где стример ЗАЧИТЫВАЕТ вслух сообщение из чата или донат (иногда с ником),
и потом реагирует на него. Такие ролики хорошо заходят: на экране показывают сообщение,
а стример смешно читает или отвечает. Пропусти скучные места (просто «спасибо за подписку»).

Верни ТОЛЬКО JSON:
{{"moments": [{{"start": <секунда, за 2-4 с до начала чтения>, "end": <секунда, когда закончилась реакция>,
  "nick": "<ник автора, если он прозвучал, иначе пусто>",
  "message": "<текст сообщения, как он был в чате: восстанови по тому, что прочитал стример, без его реакции>",
  "title": "<короткий цепляющий заголовок на русском, до 60 символов, можно 1-2 эмодзи>",
  "score": <1-10, насколько смешно/вирусно>, "why": "<одна короткая фраза>",
  "risk": "<пусто, или кратко: политика / наркотики / казино-ставки / оскорбления / реклама>"}}]}}
Длина ролика 12-60 секунд. Если подходящих мест нет — {{"moments": []}}.

Расшифровка:
{text}
"""


def transcribe_all(info: dict, api_key: str, workdir: Path, stage, lo: float, hi: float) -> list[dict]:
    """Речь всего стрима кусками по 10 минут. Слова с секундами от начала стрима."""
    piece = 600
    dur = info["duration"]
    n = max(1, math.ceil(dur / piece))
    words: list[dict] = []
    for i in range(n):
        s0 = i * piece
        stage(f"Распознаю речь всего стрима: {i + 1} из {n} кусков по 10 минут", lo + (hi - lo) * i / n)
        audio = _clip_audio(info, s0, min(dur, s0 + piece), workdir / f"full{i}.mp3", bitrate="32k")
        try:
            for w in subtitles.transcribe(audio, api_key, "ru"):
                words.append({"word": w["word"], "start": w["start"] + s0, "end": w["end"] + s0})
        finally:
            audio.unlink(missing_ok=True)
    return words


def _match_chat(m: dict, msgs: list[dict]) -> dict | None:
    """Ищем в записанном чате сообщение, похожее на то, что прочитал стример."""
    said = (m.get("message") or "").lower()
    if len(said) < 4:
        return None
    best, best_r = None, 0.0
    for c in msgs:
        if m["start"] - 240 <= c["s"] <= m["start"] + 15:
            r = difflib.SequenceMatcher(None, said, c["text"].lower()).ratio()
            if r > best_r:
                best, best_r = c, r
    return best if best_r >= 0.55 else None


def analyze_chat_reads(info: dict, api_key: str, streamer: str, workdir, stage, chat_msgs: list[dict],
                       url: str) -> dict:
    if not api_key:
        raise RuntimeError("Для режима «Читает чат» нужен ключ Groq (Настройки → Субтитры)")
    workdir = Path(workdir or Path("work") / "analyze")
    workdir.mkdir(parents=True, exist_ok=True)
    info["workdir"] = workdir
    t0 = time.time()
    words = transcribe_all(info, api_key, workdir, stage, 0.02, 0.7)
    result = _result(info, url)
    result.update({"mode": "chat", "ai": True, "chat_count": len(chat_msgs)})
    window = 300  # по 5 минут речи за запрос
    found: list[dict] = []
    n = max(1, math.ceil(info["duration"] / window))
    for i in range(n):
        a, b = i * window - 20, (i + 1) * window + 20  # с нахлёстом, чтобы не резать момент на стыке
        chunk = [w for w in words if a <= w["start"] < b]
        if len(chunk) < 15:
            continue
        stage(f"ИИ ищет, где читают чат: {i + 1} из {n}", 0.7 + 0.28 * i / n)
        try:
            raw = llm.chat(api_key, CHAT_PROMPT.format(streamer=streamer or info["channel"], title=info["title"],
                                                       text=_format_words(chunk, 0.0)))
            items = llm.parse_json(raw).get("moments", [])
        except Exception as e:
            result["ai_error"] = str(e)[:300]
            continue
        for m in items:
            try:
                s = max(0.0, float(m.get("start", 0)))
                e = min(info["duration"], max(s + 12, float(m.get("end", s + 30))))
            except (TypeError, ValueError):
                continue
            e = min(e, s + 60)
            if any(abs(s - f["start"]) < 15 for f in found):
                continue  # тот же момент из соседнего окна
            found.append({
                "start": round(s, 1), "end": round(e, 1), "peak": s, "signal": 0,
                "score": max(1, min(10, int(m.get("score") or 5))),
                "title": str(m.get("title", ""))[:80], "why": str(m.get("why", ""))[:200],
                "risk": str(m.get("risk", "") or "")[:80],
                "chat_nick": str(m.get("nick", "") or "")[:40], "chat_text": str(m.get("message", "") or "")[:200],
                "chat_exact": False,
                "text": " ".join(w["word"] for w in words if s <= w["start"] <= e)[:600],
            })
    for f in found:
        exact = _match_chat({"start": f["start"], "message": f["chat_text"]}, chat_msgs)
        if exact:
            f["chat_nick"], f["chat_text"], f["chat_exact"] = exact["nick"], exact["text"], True
    found.sort(key=lambda f: f["score"], reverse=True)
    for i, f in enumerate(found):
        f["id"] = i + 1
    result["moments"] = found
    result["analysis_seconds"] = int(time.time() - t0)
    stage("Готово", 1.0)
    return result


def twitch_time(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{s % 3600 // 60}m{s % 60}s"

"""Транскрипция через Groq Whisper и генерация субтитров .ass с подсветкой текущего слова."""
import subprocess
import time
from pathlib import Path

import requests

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"


def extract_audio(video: Path, out: Path) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
         "-ar", "16000", "-b:a", "48k", str(out)],
        check=True,
    )
    return out


def retry_delay(r, attempt: int) -> float:
    try:
        return min(60.0, float(r.headers.get("retry-after", "")) + 1)
    except ValueError:
        return min(60.0, 5.0 * (attempt + 1))


def transcribe(audio: Path, api_key: str, language: str = "ru") -> list[dict]:
    """Возвращает список слов: [{"word": str, "start": float, "end": float}, ...]."""
    for attempt in range(6):
        with open(audio, "rb") as f:
            r = requests.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (audio.name, f, "audio/mpeg")},
                data={
                    "model": "whisper-large-v3-turbo",
                    "language": language,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "word",
                },
                timeout=300,
            )
        if r.status_code != 429:
            break
        time.sleep(retry_delay(r, attempt))  # бесплатный лимит Groq: ждём и пробуем снова
    if r.status_code != 200:
        raise RuntimeError(f"Groq вернул {r.status_code}: {r.text[:300]}")
    words = r.json().get("words") or []
    return [{"word": w["word"].strip(), "start": float(w["start"]), "end": float(w["end"])}
            for w in words if w.get("word", "").strip()]


def _ts(t: float) -> str:
    t = max(t, 0)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _bgr(rgb: str) -> str:
    rgb = rgb.lstrip("#")
    return f"&H00{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}&".upper()


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def write_ass(words: list[dict], out: Path, cfg: dict, width=1080, height=1920) -> Path:
    per_line = max(1, int(cfg.get("words_per_line", 3)))
    upper = cfg.get("uppercase", True)
    base = _bgr(cfg.get("color", "FFFFFF"))
    hl = _bgr(cfg.get("highlight", "FFE500"))
    y = int(height * float(cfg.get("position_y", 0.68)))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{cfg.get("font", "Arial Black")},{cfg.get("size", 84)},{base},{base},&H00000000&,&H80000000&,1,0,0,0,100,100,0,0,1,6,3,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    chunks = [words[i:i + per_line] for i in range(0, len(words), per_line)]
    for ci, chunk in enumerate(chunks):
        chunk_end = chunk[-1]["end"]
        if ci + 1 < len(chunks):  # держим строку до следующей, если пауза короткая
            nxt = chunks[ci + 1][0]["start"]
            if nxt - chunk_end < 0.6:
                chunk_end = nxt
        for wi, w in enumerate(chunk):
            start = w["start"]
            end = chunk[wi + 1]["start"] if wi + 1 < len(chunk) else chunk_end
            parts = []
            for j, other in enumerate(chunk):
                t = _esc(other["word"].upper() if upper else other["word"])
                if j == wi:
                    parts.append(f"{{\\c{hl}\\fscx110\\fscy110}}{t}{{\\c{base}\\fscx100\\fscy100}}")
                else:
                    parts.append(t)
            text = f"{{\\pos({width // 2},{y})}}" + " ".join(parts)
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Main,,0,0,0,,{text}")
    out.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return out

"""Работа с записями Twitch (HLS): берём только нужные 10-секундные куски, а не весь стрим."""
import math
import re
from pathlib import Path

import requests


def hls_segments(url: str, headers: dict | None = None) -> dict:
    """Разбирает HLS-плейлист записи: [(начало, длительность, адрес куска)] + адрес init-файла."""
    text = requests.get(url, headers=headers or {}, timeout=30).text
    base = url.rsplit("/", 1)[0] + "/"
    absu = lambda u: u if re.match(r"https?://", u) else base + u  # noqa: E731
    segs, init, t, dur = [], None, 0.0, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            init = absu(m.group(1)) if m else None
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            segs.append((t, dur, absu(line)))
            t += dur
            dur = None
    return {"segments": segs, "init": init, "total": t}


def sub_playlist(pl: dict, start: float, end: float, dest: Path) -> float:
    """Пишет локальный плейлист только с нужными кусками. Возвращает сдвиг начала внутри него."""
    segs = [s for s in pl["segments"] if s[0] + s[1] > start and s[0] < end]
    if not segs:
        raise RuntimeError("в записи нет такого времени")
    target = max(int(math.ceil(s[1])) for s in segs)
    lines = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{target}", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD"]
    if pl["init"]:
        lines.append(f'#EXT-X-MAP:URI="{pl["init"]}"')
    for _, d, u in segs:
        lines += [f"#EXTINF:{d:.3f},", u]
    lines.append("#EXT-X-ENDLIST")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return max(0.0, start - segs[0][0])


HLS_IN = ["-protocol_whitelist", "file,http,https,tcp,tls,crypto", "-allowed_extensions", "ALL"]

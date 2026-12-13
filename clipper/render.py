"""Сборка вертикального видео 1080x1920 через FFmpeg.

Раскладки (сверху вниз):
  blur      — всё видео по центру на размытом фоне
  split     — вебка / игра
  three     — вебка / игра / мем
  cam_meme  — вебка / мем
  meme      — весь кадр стрима / мем
  game, cam_game, three_game — то же, но вместо мема залипалка (clipper/game.py)
"""
import json
import subprocess
from pathlib import Path

W, H = 1080, 1920
FPS = 30
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

LAYOUTS = {
    "blur": "Видео на размытом фоне",
    "split": "Вебка + игра",
    "three": "Вебка + игра + мем",
    "cam_meme": "Вебка + мем",
    "meme": "Стрим + мем",
    "game": "Стрим + залипалка",
    "cam_game": "Вебка + залипалка",
    "three_game": "Вебка + игра + залипалка",
}
# раскладки с залипалкой: игра рисуется отдельно и подставляется вместо мема
GAME_LAYOUTS = {"game": "meme", "cam_game": "cam_meme", "three_game": "three"}


def probe_size(video: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", str(video)],
        check=True, capture_output=True, text=True,
    ).stdout
    s = json.loads(out)["streams"][0]
    return int(s["width"]), int(s["height"])


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def _cover(w: int, h: int) -> str:
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"


def _rect_px(r: dict, sw: int, sh: int) -> tuple[int, int, int, int]:
    x, y = int(sw * float(r["x"])), int(sh * float(r["y"]))
    w, h = _even(sw * float(r["w"])), _even(sh * float(r["h"]))
    w, h = min(w, _even(sw - x)), min(h, _even(sh - y))
    return x, y, w, h


def panel_plan(layout: str, cfg: dict) -> list[tuple[str, int]]:
    """Список панелей (тип, высота в пикселях) сверху вниз."""
    share = float(cfg.get("webcam_height_share", 0.4))
    plans = {
        "split": [("cam", share), ("game", 1 - share)],
        "three": [("cam", 0.36), ("game", 0.32), ("meme", 0.32)],
        "cam_meme": [("cam", 0.5), ("meme", 0.5)],
        "meme": [("full", 0.5), ("meme", 0.5)],
    }
    plan = plans.get(layout, [])
    heights = [_even(H * p) for _, p in plan]
    if heights:
        heights[-1] = H - sum(heights[:-1])
    return [(kind, h) for (kind, _), h in zip(plan, heights)]


def seam_y(layout: str, cfg: dict) -> int:
    """Где ставить заголовок: на первом стыке панелей (или над видео в blur)."""
    plan = panel_plan(layout, cfg)
    if plan:
        return plan[0][1]
    return int((H - W * 9 / 16) / 2) - 10  # над видео 16:9 в раскладке blur


def _encoder_args(encoder: str) -> list[str]:
    if encoder == "h264_amf":  # видеокарты AMD (например RX 570) на Windows
        return ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def build(src: Path, cfg: dict, meme: Path | None = None, overlay: Path | None = None,
          overlay_y: int | None = None, banner: Path | None = None, subs: Path | None = None,
          still_at: float | None = None):
    """Возвращает (входы ffmpeg, filter_complex, метка выхода)."""
    sw, sh = probe_size(src)
    layout = cfg.get("layout", "blur")
    split_cfg = cfg.get("split", {})
    plan = panel_plan(layout, split_cfg)
    if any(k == "meme" for k, _ in plan) and not meme:
        plan = panel_plan("split", split_cfg)  # мем не выбран — делаем вебку + игру

    inputs: list[str] = []
    if still_at is not None:
        inputs += ["-ss", str(still_at)]
    inputs += ["-i", str(src.resolve())]
    n_in = 1
    f: list[str] = []

    # 1) замазываем рекламу прямо в исходнике
    last = "0:v"
    for i, r in enumerate(cfg.get("blur_regions") or []):
        x, y, w, h = _rect_px(r, sw, sh)
        if w < 8 or h < 8:
            continue
        rad = max(2, min(40, min(w, h) // 4))
        # Радиус для цвета (chroma) обязан быть меньше половины цветовой плоскости,
        # а она вдвое меньше кадра: новые FFmpeg иначе падают на маленьких областях.
        crad = max(0, min(rad, min(w, h) // 4 - 1))
        f.append(f"[{last}]split[bb{i}a][bb{i}b];[bb{i}b]crop={w}:{h}:{x}:{y},"
                 f"boxblur=luma_radius={rad}:luma_power=4:chroma_radius={crad}:chroma_power=4[bb{i}c];"
                 f"[bb{i}a][bb{i}c]overlay={x}:{y}[bb{i}]")
        last = f"bb{i}"
    f.append(f"[{last}]fps={FPS}[srcv]")

    # 2) раскладка
    if not plan:
        f.append("[srcv]split[a][b];"
                 f"[a]{_cover(W, H)},boxblur=25:2,eq=brightness=-0.12[bg];"
                 f"[b]scale={W}:-2,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]")
    else:
        src_uses = [k for k, _ in plan if k != "meme"]
        f.append(f"[srcv]split={len(src_uses)}" + "".join(f"[s{i}]" for i in range(len(src_uses))))
        meme_label = None
        if meme:
            if meme.suffix.lower() in IMAGE_EXT:
                inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(meme.resolve())]
            else:
                inputs += ["-stream_loop", "-1", "-i", str(meme.resolve())]
            meme_label = f"{n_in}:v"
            n_in += 1
        cam = split_cfg.get("webcam", {"x": 0, "y": 0, "w": 0.25, "h": 0.3})
        cx, cy, cw, ch = _rect_px(cam, sw, sh)
        si, labels = 0, []
        for idx, (kind, ph) in enumerate(plan):
            lab = f"p{idx}"
            if kind == "meme":
                f.append(f"[{meme_label}]fps={FPS},{_cover(W, ph)},format=yuv420p[{lab}]")
            else:
                s = f"s{si}"
                si += 1
                if kind == "cam":
                    f.append(f"[{s}]crop={cw}:{ch}:{cx}:{cy},{_cover(W, ph)}[{lab}]")
                elif kind == "game":
                    gw = min(sw, _even(sh * W / ph))
                    gx = int((sw - gw) * float(split_cfg.get("game_center_x", 0.5)))
                    f.append(f"[{s}]crop={gw}:{sh}:{gx}:0,{_cover(W, ph)}[{lab}]")
                else:  # full
                    f.append(f"[{s}]{_cover(W, ph)}[{lab}]")
            labels.append(lab)
        f.append("".join(f"[{l}]" for l in labels) + f"vstack=inputs={len(labels)}:shortest=1[v0]")
    last = "v0"

    # 3) баннер
    if banner:
        b = cfg["banner"]
        margin = int(b.get("margin", 120))
        y = str(margin) if b.get("position", "top") == "top" else f"H-h-{margin}"
        inputs += ["-i", str(banner.resolve())]
        f.append(f"[{n_in}:v]scale={int(b.get('width', 900))}:-1[bn];[{last}][bn]overlay=(W-w)/2:{y}[vb]")
        n_in += 1
        last = "vb"

    # 4) заголовок + сообщение из чата
    if overlay:
        inputs += ["-i", str(overlay.resolve())]
        y = overlay_y if overlay_y is not None else seam_y(layout, split_cfg)
        f.append(f"[{last}][{n_in}:v]overlay=(W-w)/2:'max(0,min(H-h,{y}-h/2))'[vo]")
        n_in += 1
        last = "vo"

    # 5) субтитры (путь относительный — так нет проблем с C:\ на Windows)
    if subs:
        f.append(f"[{last}]ass={subs.name}[vs]")
        last = "vs"
    f.append(f"[{last}]format=yuv420p[vout]")
    return inputs, ";".join(f), "vout"


def _run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        lines = r.stderr.strip().splitlines() or ["неизвестная ошибка"]
        # Последняя строка обычно общая («Nothing was written...»), настоящая причина выше.
        real = next((l for l in lines if any(k in l for k in ("Invalid", "No such", "not found",
                     "Unknown", "Permission", "Error opening", "does not contain"))), lines[-1])
        raise RuntimeError("FFmpeg: " + real)


def render(src: Path, out: Path, cfg: dict, banner: Path | None = None, subs: Path | None = None,
           meme: Path | None = None, overlay: Path | None = None) -> Path:
    inputs, graph, label = build(src, cfg, meme=meme, overlay=overlay, banner=banner, subs=subs)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", *inputs,
        "-filter_complex", graph, "-map", f"[{label}]", "-map", "0:a?",
        *_encoder_args(cfg.get("encoder", "libx264")),
        "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
        str(out.resolve()),
    ]
    _run(cmd, cwd=str(subs.parent) if subs else None)
    return out


def still(src: Path, out: Path, cfg: dict, at: float = 1.0, banner: Path | None = None,
          meme: Path | None = None, overlay: Path | None = None) -> Path:
    """Один кадр результата (для предпросмотра)."""
    inputs, graph, label = build(src, cfg, meme=meme, overlay=overlay, banner=banner, still_at=at)
    _run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", graph, "-map", f"[{label}]",
          "-frames:v", "1", "-q:v", "3", str(out.resolve())])
    return out
